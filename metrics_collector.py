
import math
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Response

from config import METRIC_NAMES, TARGET_URL


API_PREFIX = (
    "/api/v1/insights/graphs/data/droplet_metrics/"
)
PROM_API_PREFIX = "/api/v2/insights/prom/"
PROM_REQUIRED_METRICS = {
    "cpu_utilization",
    "memory_utilization",
    "load_avg_1m",
    "load_avg_5m",
    "load_avg_15m",
    "filesystem_free",
    "filesystem_size",
    "disk_read",
    "disk_write",
    "public_network_rx",
    "private_network_rx",
    "public_network_tx",
    "private_network_tx",
}

COLLECTION_TIMEOUT_MS = 30_000


def _parse_prometheus_response(
    payload: Any,
    query: str,
) -> dict[str, list[dict[str, Any]]]:
    """Ubah respons Prometheus DigitalOcean ke format metrik dashboard."""

    if not isinstance(payload, dict) or payload.get("status") != "success":
        return {}

    data = payload.get("data")
    if not isinstance(data, dict):
        return {}

    results = data.get("result")
    if not isinstance(results, list):
        return {}

    query_metrics = set(
        re.findall(r"do\.droplets\.([A-Za-z0-9_]+)", query)
    )
    parsed: dict[str, list[dict[str, Any]]] = {}

    for result in results:
        if not isinstance(result, dict):
            continue

        labels = result.get("metric")
        if not isinstance(labels, dict):
            continue

        metric_name = labels.get("__name__")
        if isinstance(metric_name, str) and metric_name.startswith(
            "do.droplets."
        ):
            metric_name = metric_name.removeprefix("do.droplets.")
        elif {
            "filesystem_free",
            "filesystem_size",
        }.issubset(query_metrics):
            metric_name = "filesystem_usage"
        elif len(query_metrics) == 1:
            metric_name = next(iter(query_metrics))
        else:
            continue

        if metric_name in ("cpu_utilization", "memory_utilization"):
            chart_name = (
                "cpu_usage"
                if metric_name == "cpu_utilization"
                else "memory"
            )
            series_name = (
                "CPU" if chart_name == "cpu_usage" else "Memory"
            )
        elif metric_name.startswith("load_avg_"):
            chart_name = "cpu_load"
            series_name = metric_name.removeprefix(
                "load_avg_"
            ).removesuffix("m")
        elif metric_name == "filesystem_usage":
            chart_name = "disk_usage"
            device = labels.get("filesystem.device")
            mountpoint = labels.get("filesystem.mountpoint")
            if isinstance(device, str) and isinstance(mountpoint, str):
                series_name = f"{device} {mountpoint}"
            elif isinstance(mountpoint, str):
                series_name = mountpoint
            elif isinstance(device, str):
                series_name = device
            else:
                series_name = "disk total"
        elif metric_name in ("disk_read", "disk_write"):
            chart_name = "disk_io"
            operation = "read" if metric_name == "disk_read" else "write"
            device = labels.get("disk.device")
            series_name = (
                f"{operation} - {device}"
                if isinstance(device, str)
                else operation
            )
        elif metric_name in (
            "public_network_rx",
            "public_network_tx",
            "private_network_rx",
            "private_network_tx",
        ):
            chart_name = "bandwidth"
            network, direction = metric_name.split("_network_")
            direction_name = "inbound" if direction == "rx" else "outbound"
            series_name = f"{network} - {direction_name}"
        else:
            continue

        raw_points = result.get("values")
        if raw_points is None and "value" in result:
            raw_points = [result["value"]]
        if not isinstance(raw_points, list):
            continue

        points = []
        for point in raw_points:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue

            try:
                timestamp_ms = int(float(point[0]) * 1000)
                value = float(point[1])
            except (TypeError, ValueError, OverflowError):
                continue

            if math.isfinite(value):
                points.append([timestamp_ms, value])

        if points:
            parsed.setdefault(chart_name, []).append({
                "name": series_name,
                "values": points,
            })

    return parsed


def collect_metrics(page: Page) -> dict[str, Any]:
    """Tangkap data metrik dari respons API halaman DigitalOcean."""

    metrics: dict[str, Any] = {}
    errors: list[str] = []
    received_prom_metrics: set[str] = set()

    def handle_response(response: Response) -> None:
        url = response.url

        if API_PREFIX in url:
            metric_name = url.split(API_PREFIX, 1)[1].split("?", 1)[0]
            metric_name = metric_name.rstrip("/")

            if metric_name not in METRIC_NAMES:
                return

            if not response.ok:
                errors.append(
                    f"{metric_name}: HTTP {response.status}"
                )
                return

            try:
                payload = response.json()
            except (ValueError, PlaywrightError) as error:
                errors.append(
                    f"{metric_name}: gagal membaca JSON ({error})"
                )
                return

            if isinstance(payload, dict) and "series" in payload:
                metrics[metric_name] = payload
            return

        if PROM_API_PREFIX not in url:
            return

        query = parse_qs(urlsplit(url).query).get("query", [""])[0]
        query_metrics = set(
            re.findall(r"do\.droplets\.([A-Za-z0-9_]+)", query)
        )
        if not query_metrics.intersection(PROM_REQUIRED_METRICS):
            return

        if not response.ok:
            errors.append(
                f"API Prometheus: HTTP {response.status}"
            )
            return

        try:
            payload = response.json()
        except (ValueError, PlaywrightError) as error:
            errors.append(
                f"API Prometheus: gagal membaca JSON ({error})"
            )
            return

        if isinstance(payload, dict) and payload.get("status") == "success":
            received_prom_metrics.update(
                query_metrics.intersection(PROM_REQUIRED_METRICS)
            )

        parsed = _parse_prometheus_response(payload, query)
        if not parsed:
            errors.append(
                "API Prometheus: respons tidak berisi series metrik yang valid."
            )
            return

        for metric_name, series in parsed.items():
            existing = metrics.setdefault(metric_name, {"series": []})
            series_by_name = {
                item["name"]: item
                for item in existing["series"]
            }
            series_by_name.update({
                item["name"]: item
                for item in series
            })
            existing["series"] = list(series_by_name.values())

    # Listener harus dipasang sebelum halaman dimuat ulang.
    page.on("response", handle_response)
    initial_scroll_y = 0

    try:
        page.goto(
            TARGET_URL,
            wait_until="domcontentloaded",
            timeout=60_000,
        )

        # Tunggu aplikasi selesai merender grafik sebelum menggulir.
        page.wait_for_function(
            "document.querySelectorAll("
            "'h1, h2, h3, [role=heading]'"
            ").length >= 5",
            timeout=20_000,
        )
        page.wait_for_timeout(500)

        # Grafik DigitalOcean dimuat saat bagian halaman terlihat.
        viewport = page.evaluate(
            "({width: window.innerWidth, height: window.innerHeight})"
        )
        viewport_height = max(1, int(viewport["height"]))
        initial_scroll_y = int(page.evaluate("window.scrollY"))
        scroll_height = page.evaluate(
            "document.documentElement.scrollHeight"
        )
        scroll_steps = max(
            1,
            min(12, math.ceil(scroll_height / viewport_height)),
        )
        page.mouse.move(
            int(viewport["width"] * 0.75),
            int(viewport_height * 0.5),
        )
        for _ in range(scroll_steps):
            page.mouse.wheel(0, int(viewport_height * 0.8))
            page.wait_for_timeout(1_000)

        # Tunggu data metrik dari semua grafik.
        deadline = time.monotonic() + (
            COLLECTION_TIMEOUT_MS / 1000
        )

        while time.monotonic() < deadline:
            legacy_complete = all(
                name in metrics for name in METRIC_NAMES
            )
            prometheus_complete = (
                PROM_REQUIRED_METRICS.issubset(received_prom_metrics)
                and legacy_complete
            )
            if legacy_complete or prometheus_complete:
                break

            page.wait_for_timeout(250)

        page.evaluate(
            "(scrollY) => window.scrollTo(0, scrollY)",
            initial_scroll_y,
        )

    finally:
        page.remove_listener("response", handle_response)

    missing = [
        name for name in METRIC_NAMES
        if name not in metrics
    ]
    missing_queries = PROM_REQUIRED_METRICS - received_prom_metrics

    if missing or (
        received_prom_metrics and missing_queries
    ):
        details = errors.copy()
        if received_prom_metrics and missing_queries:
            details.append(
                "Respons kueri belum diterima: "
                + ", ".join(sorted(missing_queries))
            )
        if not details:
            details.append("Tidak ada respons API metrik yang cocok.")
        missing_description = ", ".join(missing) or "series pendukung"
        raise RuntimeError(
            f"Metrik belum lengkap: {missing_description}. "
            f"Detail: {'; '.join(details)} "
            "Pastikan sesi DigitalOcean aktif dan semua grafik Insights tersedia."
        )

    return {
        "droplet_id": "578500091",
        "url": TARGET_URL,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "metrics": metrics,
    }




def latest_value(
    metric_payload: dict,
    series_name: str,
) -> dict | None:
    """Ambil titik data numerik terakhir yang valid."""

    for series in metric_payload.get("series", []):
        if series.get("name") != series_name:
            continue

        values = series.get("values", [])

        for point in reversed(values):
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue

            timestamp, value = point[0], point[1]

            if (
                isinstance(timestamp, (int, float))
                and isinstance(value, (int, float))
            ):
                return {
                    "timestamp": timestamp,
                    "value": float(value),
                }

        return None

    return None