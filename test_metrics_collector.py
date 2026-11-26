import unittest

from metrics_collector import _parse_prometheus_response


class PrometheusResponseTests(unittest.TestCase):
    def test_maps_cpu_memory_and_load_series_to_milliseconds(self) -> None:
        payload = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {
                            "__name__": "do.droplets.cpu_utilization",
                        },
                        "values": [[1_700_000_000, "12.5"]],
                    },
                    {
                        "metric": {
                            "__name__": "do.droplets.memory_utilization",
                        },
                        "values": [[1_700_000_000, "63"]],
                    },
                    {
                        "metric": {
                            "__name__": "do.droplets.load_avg_5m",
                        },
                        "values": [[1_700_000_000, "0.75"]],
                    },
                ],
            },
        }

        parsed = _parse_prometheus_response(payload, "")

        self.assertEqual(
            parsed["cpu_usage"][0],
            {
                "name": "CPU",
                "values": [[1_700_000_000_000, 12.5]],
            },
        )
        self.assertEqual(
            parsed["memory"][0]["name"],
            "Memory",
        )
        self.assertEqual(
            parsed["cpu_load"][0]["name"],
            "5",
        )

    def test_maps_filesystem_disk_io_and_bandwidth_series(self) -> None:
        filesystem = _parse_prometheus_response(
            {
                "status": "success",
                "data": {
                    "result": [
                        {
                            "metric": {
                                "filesystem.device": "vda1",
                                "filesystem.mountpoint": "/",
                            },
                            "values": [[1_700_000_000, "42"]],
                        },
                    ],
                },
            },
            (
                "do.droplets.filesystem_free / "
                "do.droplets.filesystem_size"
            ),
        )
        disk_io = _parse_prometheus_response(
            {
                "status": "success",
                "data": {
                    "result": [
                        {
                            "metric": {"disk.device": "vda"},
                            "values": [[1_700_000_000, "128"]],
                        },
                    ],
                },
            },
            "do.droplets.disk_read",
        )
        bandwidth = _parse_prometheus_response(
            {
                "status": "success",
                "data": {
                    "result": [
                        {
                            "metric": {"network.device": "public"},
                            "values": [[1_700_000_000, "256"]],
                        },
                    ],
                },
            },
            "do.droplets.public_network_rx",
        )

        self.assertEqual(
            filesystem["disk_usage"][0]["name"],
            "vda1 /",
        )
        self.assertEqual(
            disk_io["disk_io"][0]["name"],
            "read - vda",
        )
        self.assertEqual(
            bandwidth["bandwidth"][0]["name"],
            "public - inbound",
        )

    def test_ignores_unsuccessful_or_non_numeric_responses(self) -> None:
        self.assertEqual(
            _parse_prometheus_response(
                {"status": "error", "data": {"result": []}},
                "",
            ),
            {},
        )

        payload = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {
                            "__name__": "do.droplets.cpu_utilization",
                        },
                        "values": [[1_700_000_000, "NaN"]],
                    },
                ],
            },
        }
        self.assertEqual(_parse_prometheus_response(payload, ""), {})


if __name__ == "__main__":
    unittest.main()
