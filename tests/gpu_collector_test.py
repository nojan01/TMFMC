#!/usr/bin/env python3
"""Backend adapter regression tests; no GPU or elevated privileges required."""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location(
    "gpu_collector", Path(__file__).resolve().parents[1] / "collector/gpu_collector.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class AdapterTests(unittest.TestCase):
    def test_container_requires_evidence_for_all_nvml_pids(self):
        from gputaskman import linux

        with patch.object(linux, "has_cuda", side_effect=lambda pid: pid == 41):
            local = linux._nvml_pids_are_local
            self.assertTrue(local({41, 42}, {41}, {41, 42}, 99))
            self.assertFalse(local({41, 42}, {41}, {41}, 99))
            self.assertFalse(local({41, 42}, {41, 42}, {41, 42}, 99))
            self.assertFalse(local({41, 42}, {41}, {41, 42}, 42))

    def test_invalid_nvml_readings_are_unavailable(self):
        from gputaskman import linux

        gib = 1 << 30
        unavailable = (1 << 64) - 1
        api = MagicMock()
        api.nvmlDeviceGetMemoryInfo.return_value = SimpleNamespace(
            total=8 * gib, used=unavailable, free=-1, reserved=None)
        nvidia = collector.Nvidia.__new__(collector.Nvidia)
        nvidia.ok, nvidia.handles = True, []
        with patch.object(collector.nvml, "N", api):
            device, denied = nvidia.one(0, "gpu")
        metrics = {row[0]: row[1:] for row in collector.readings(device, denied)}
        self.assertEqual(metrics["vram"], ("?", "unavailable", "%"))
        self.assertIsNone(device.mem_free)
        for value in (0xFFFFFFFF, -1, 101, float("nan"), True):
            self.assertIsNone(linux._util_pct(value))
        self.assertEqual(linux._util_pct(0), 0)
        self.assertIsNone(collector.drm.parse_fdinfo(
            "drm-driver: i915\ndrm-client-id: 7\ndrm-engine-render: -5 ns\n"
            "drm-engine-video: 9 ns\n")["engines"])

    def test_partial_utf8_in_process_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "42").mkdir()
            (root / "42/comm").write_bytes(b"worker\xc3\n")
            self.assertEqual(collector.clean(collector.process_name(42, root)), "worker ")
            self.assertEqual(collector.process_name(43, root), "exited")

    def test_unavailable_memory_with_known_capacity_keeps_percent(self):
        device = collector.DeviceTelemetry(index=0, mem_total=100, mem_used=None)
        metrics = {row[0]: row[1:] for row in collector.readings(device, {"vram"})}
        self.assertEqual(metrics["vram"], ("?", "permission", "%"))

    def test_handle_denied_preserves_pci_inventory_and_healthy_peer(self):
        import gputaskman.linux as linux

        class NoPermission(Exception):
            value = 4

        def handle(index):
            if index == 0:
                raise NoPermission("restricted")
            return "good"

        api = MagicMock()
        api.nvmlDeviceGetCount.return_value = 2
        api.nvmlDeviceGetHandleByIndex.side_effect = handle
        api.nvmlDeviceGetPciInfo.return_value = SimpleNamespace(busId="00000000:02:00.0")
        api.nvmlSystemGetCudaDriverVersion_v2.return_value = 12010

        addresses = {"0000:01:00.0", "0000:02:00.0"}
        peer = collector.DeviceTelemetry(index=1, name="GPU 2", pci_bus="0000:02:00.0", util_gpu=42)
        with patch.object(collector.nvml, "N", api), patch.object(linux, "N", None), \
                patch.object(linux, "is_wsl", return_value=False), \
                patch.object(collector.drm, "cards", return_value=[]), \
                patch.object(collector, "gpu_pci_inventory", return_value=(addresses, [], "")):
            sampler = collector.Sampler()
            with patch.object(sampler.counters, "sample", return_value=({}, {})), \
                    patch.object(sampler.nvidia, "one", return_value=(peer, set())):
                records = {record[0]: record for record in sampler.sample()}
            self.assertEqual(set(records), addresses)
            self.assertEqual(records["0000:01:00.0"][2], "PCI")
            self.assertEqual(records["0000:02:00.0"][4][0][1], "42")
            self.assertIn("permission denied", sampler.status)
            self.assertIn("NoPermission: restricted", sampler.status)
            api.nvmlDeviceGetHandleByIndex.side_effect = None
            sampler.nvidia.refresh()
            self.assertEqual(sampler.nvidia.handle_errors, {})
            sampler.close()

    def test_wsl_does_not_import_optional_amd_backend(self):
        import gputaskman.linux as linux
        with patch.object(linux, "is_wsl", return_value=True), patch.object(linux, "N", None), \
                patch.object(collector.nvml, "N", None), patch.object(linux, "_amdsmi_adapters") as amd, \
                patch.object(collector.drm, "cards") as cards, \
                patch.object(collector, "gpu_pci_inventory", return_value=(set(), [], "")):
            sampler = collector.Sampler()
            self.assertEqual(sampler.sample(), [])
            self.assertIn("WSL", sampler.status)
            amd.assert_not_called()
            cards.assert_not_called()
            sampler.close()

    def test_unknown_zero_and_permission_are_distinct(self):
        device = collector.DeviceTelemetry(index=0, util_gpu=0, temp=None, power_w=None)
        metrics = {row[0]: row[1:] for row in collector.readings(device, {"power_w"})}
        self.assertEqual(metrics["util_gpu"], ("0", "", "%"))
        self.assertEqual(metrics["temp"], ("?", "unavailable", "C"))
        self.assertEqual(metrics["power_w"], ("?", "permission", "W"))

    def test_memory_and_unified_video(self):
        device = collector.DeviceTelemetry(index=0, mem_used=1048576, video=12.5, gfx_clock=900)
        metrics = {row[0]: row[1:] for row in collector.readings(device, set())}
        self.assertEqual(metrics["vram"], ("1.0", "", "MiB"))
        self.assertEqual(metrics["video"], ("12.5", "", "%"))
        self.assertEqual(metrics["enc"][0], "?")
        self.assertEqual(metrics["sm_clock"][0], "900")
        device.mem_total = 2097152
        self.assertEqual(dict((r[0], r[1:]) for r in collector.readings(device, set()))["vram"],
                         ("50.0", "", "%"))

    def test_protocol_sanitization_and_invalid_numbers(self):
        self.assertEqual(collector.clean(b"GPU\x1b\n\tX"), "GPU   X")
        self.assertEqual(collector.pci(b"00000000:0A:01.2"), "0000:0a:01.2")
        for value in (True, float("nan"), float("inf"), -1, 10 ** 400, None):
            self.assertEqual(collector.number(value), "?")

    def test_optional_nvml_fields_do_not_mask_other_errors(self):
        with patch.object(collector.nvml, "N", None):
            reader = collector.Nvidia()
        def query(name, code):
            def call():
                error = RuntimeError("NVML")
                error.value = code
                raise error
            call.__name__ = name
            return reader._read(call)
        for name in ("nvmlDeviceGetDriverModel", "nvmlDeviceGetFanSpeed",
                     "nvmlDeviceGetTemperature", "nvmlDeviceGetPowerUsage",
                     "nvmlDeviceGetEncoderUtilization", "nvmlDeviceGetClockInfo"):
            self.assertIsNone(query(name, 3))
        self.assertFalse(reader.failures)
        query("nvmlDeviceGetTemperature", 999)
        query("nvmlDeviceGetFanSpeed", 4)
        query("nvmlDeviceGetDriverModel", 15)
        self.assertEqual(len(reader.failures), 3)
        self.assertIn("nvmlDeviceGetFanSpeed", reader.denied)
        self.assertTrue(reader.needs_reset)

    def test_query_permission_does_not_bleed_into_other_clocks(self):
        class NoPermission(Exception):
            value = 4

        def nvmlDeviceGetClockInfo(*_):
            raise NoPermission("denied")

        with patch.object(collector.nvml, "N", None):
            reader = collector.Nvidia()
        with patch.object(collector.nvml, "N", SimpleNamespace(NVML_CLOCK_SM=1)):
            self.assertIsNone(reader._read(nvmlDeviceGetClockInfo, "handle", 2))
            self.assertNotIn("sm_clock", reader.denied)
            self.assertIsNone(reader._read(nvmlDeviceGetClockInfo, "handle", 1))
            self.assertIn("sm_clock", reader.denied)
            self.assertTrue(reader.failures)

    def test_discovery_keeps_rate_baselines_and_reads_pci_once(self):
        card = SimpleNamespace(pdev="0000:01:00.0", sysfs="/sys/fake/card/device",
                               driver="amdgpu", intel=False)
        sampler = collector.Sampler.__new__(collector.Sampler)
        sampler.nvidia = SimpleNamespace(refresh=lambda: None, ok=True, handles=[(0, "handle")])
        calls = []

        def read(fn, handle):
            calls.append(handle)
            return SimpleNamespace(busId=b"00000000:02:00.0")

        sampler.nvidia._read = read
        sampler.counters = SimpleNamespace(wsl=False, drm=None, _devices=[])
        sampler.found = []
        with patch.object(collector.drm, "cards", return_value=[card]), \
                patch.object(collector.nvml, "N", SimpleNamespace(nvmlDeviceGetPciInfo=object())):
            sampler.discover()
            counters = sampler.counters.drm
            counters._prev["retained"] = ({"3d": 123}, 42)
            sampler.discover()
        self.assertIs(sampler.counters.drm, counters)
        self.assertIn("retained", counters._prev)
        self.assertEqual(calls, ["handle", "handle"])
        self.assertEqual(sampler.counters._devices[0][0], collector.pci_key("0000:02:00.0"))

    def test_shared_intel_pmu_is_not_assigned_to_both_cards(self):
        cards = [SimpleNamespace(pdev=f"0000:0{i}:00.0", sysfs=f"/sys/gpu{i}",
                                 driver="i915", intel=True, integrated=True, pmu_state={})
                 for i in (1, 2)]
        sampler = collector.Sampler.__new__(collector.Sampler)
        sampler.nvidia = SimpleNamespace(refresh=lambda: None, ok=False)
        sampler.counters = SimpleNamespace(wsl=False, drm=None, _devices=[])
        sampler.found = []
        with patch.object(collector.drm, "cards", return_value=cards), \
                patch.object(collector.drm, "_intel_pmu_path", return_value="/sys/shared"), \
                patch.object(collector.drm, "_intel_pmu_rates") as rates, \
                patch.object(collector.drm, "_intel_rapl_w"):
            sampler.discover()
        rates.assert_not_called()
        self.assertTrue(all(c.pmu_state["fail"] == "shared" for c in cards))

    def test_sysfs_permission_matches_the_affected_card(self):
        collector._denied_paths.clear()
        with patch("builtins.open", side_effect=PermissionError()):
            collector._read_sysfs("/sys/card0/device/hwmon/hwmon1/temp1_input")
        card0 = SimpleNamespace(sysfs="/sys/card0/device")
        card1 = SimpleNamespace(sysfs="/sys/card1/device")
        self.assertEqual(collector.sysfs_denied(card0), {"temp"})
        self.assertEqual(collector.sysfs_denied(card1), set())

    def test_global_status_is_not_overwritten_by_last_gpu(self):
        record = ("0000:01:00.0", "GPU", "test", "device-specific status",
                  collector.readings(collector.DeviceTelemetry(index=0), set()), {}, [])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            collector.emit([record], "global failure")
        self.assertIn("S\tglobal failure", output.getvalue())
        self.assertNotIn("S\tdevice-specific", output.getvalue())

    def test_long_status_survives_protocol_and_excess_is_marked(self):
        long_status = "NotSupported " * 50 + "END-OF-STATUS"
        record = ("0000:01:00.0", "GPU", "test", long_status,
                  collector.readings(collector.DeviceTelemetry(index=0), set()), {}, [])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            collector.emit([record], long_status)
        self.assertEqual(sum("END-OF-STATUS" in line for line in output.getvalue().splitlines()), 2)
        self.assertEqual(collector.clean("x" * 5000, 4096), "x" * 4093 + "...")

    def test_nvidia_detection_and_diagnostics_follow_pci_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def device(name, vendor, device_class):
                path = root / name
                path.mkdir()
                (path / "vendor").write_text(vendor)
                (path / "class").write_text(device_class)

            device("intel", "0x8086", "0x030000")
            (root / "intel" / "driver").symlink_to("/drivers/i915")
            device("nvidia-audio", "0x10de", "0x040300")
            self.assertEqual(collector.gpu_pci_inventory(root), (set(), [], ""))
            self.assertEqual(collector.nvidia_status(False, "Driver Not Loaded", True), "")
            self.assertEqual(collector.nvidia_status(False, "", False), "")
            device("0000:01:00.0", "0x10de", "0x030200")
            self.assertEqual(collector.gpu_pci_inventory(root), ({"0000:01:00.0"}, [("0000:01:00.0", 0x10de)], ""))
            self.assertEqual(collector.nvidia_status(True, "Driver Not Loaded", True), "Driver Not Loaded")
            self.assertIn("pynvml", collector.nvidia_status(True, "", False))
            self.assertEqual(collector.nvidia_status(True, "", True), "")

    def test_accelerator_class_and_inaccessible_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "accelerator"
            path.mkdir()
            (path / "vendor").write_text("0x10de")
            (path / "class").write_text("0x120000")
            self.assertEqual(collector.gpu_pci_inventory(root), ({"accelerator"}, [("accelerator", 0x10de)], ""))
            (path / "class").unlink()
            present, unbound, status = collector.gpu_pci_inventory(root)
            self.assertFalse(present)
            self.assertEqual(unbound, [])
            self.assertIn("incomplete", status)
            self.assertIn("unavailable", collector.gpu_pci_inventory(root / "absent")[2])

    def test_sampler_only_reports_nvidia_init_error_with_detected_gpu(self):
        sampler = collector.Sampler.__new__(collector.Sampler)
        sampler.next_discovery = float("inf")
        sampler.nvidia = SimpleNamespace(handles=[], handle_errors={}, init_error="Driver Not Loaded")
        sampler.nvidia_pci = set()
        sampler.unbound_gpus = []
        sampler.inventory_status = ""
        sampler.found = []
        sampler.counters = SimpleNamespace(wsl=False, sample=lambda: ({}, {}))
        with patch.object(collector.nvml, "N", object()):
            sampler.sample()
            self.assertEqual(sampler.status, "")
            sampler.nvidia_pci = {"0000:01:00.0"}
            sampler.sample()
            self.assertIn("Driver Not Loaded", sampler.status)
        with patch.object(collector.nvml, "N", None):
            sampler.sample()
            self.assertIn("pynvml", sampler.status)

    def test_device_failure_isolated_and_host_pids_never_read_locally(self):
        cards = [SimpleNamespace(pdev=f"0000:0{i}:00.0", sysfs=f"/sys/gpu{i}",
                                 name=f"GPU {i}", intel=False, pmu_state={})
                 for i in (1, 2)]
        key = collector.pci_key(cards[1].pdev)
        proxy = SimpleNamespace(inferred_by="order")
        host = SimpleNamespace(attributed=True, dedicated=1048576, available={"dedicated"})
        sampler = collector.Sampler.__new__(collector.Sampler)
        sampler.next_discovery = float("inf")
        sampler.nvidia = SimpleNamespace(handles=[], handle_errors={}, init_error="")
        sampler.nvidia_pci = set()
        sampler.unbound_gpus = []
        sampler.inventory_status = ""
        sampler.found = cards
        sampler.counters = SimpleNamespace(
            wsl=False, sample=lambda: ({key: {1234: proxy}}, {}),
            process_status={}, drm=SimpleNamespace(status=""),
            host_procs={key: {5678: host}})
        good = collector.DeviceTelemetry(index=1, name="GPU 2", util_gpu=0)
        with patch.object(collector.drm, "read_device", side_effect=[RuntimeError("gone"), good]), \
                patch.object(Path, "read_text") as read_text:
            records = sampler.sample()
        read_text.assert_not_called()
        self.assertEqual(len(records), 2)
        self.assertIn("Device sample failed: RuntimeError: gone", records[0][3])
        self.assertEqual(records[1][4][0][1], "0")
        self.assertEqual(records[1][6][0][0:3], (5678, "host PID (owner unresolved)", "1048576"))

    def test_unbound_gpus_are_individually_visible_without_inventing_permission_errors(self):
        sampler = collector.Sampler.__new__(collector.Sampler)
        sampler.next_discovery = float("inf")
        sampler.nvidia = SimpleNamespace(handles=[], handle_errors={}, init_error="")
        sampler.nvidia_pci = {"0000:01:00.0"}
        sampler.inventory_status = ""
        sampler.unbound_gpus = [("0000:01:00.0", 0x10de), ("0000:02:00.0", 0x1002)]
        sampler.found = []
        sampler.counters = SimpleNamespace(wsl=False, sample=lambda: ({}, {}))
        with patch.object(collector.nvml, "N", None):
            records = sampler.sample()
        self.assertEqual([record[0] for record in records], ["0000:01:00.0", "0000:02:00.0"])
        for record in records:
            self.assertIn("Kein Kernel-Treiber", record[3])
            self.assertTrue(all(row[1:3] == ("?", "unavailable") for row in record[4]))
            self.assertNotIn("permission_note", record[5])

    def test_unreadable_driver_is_not_reported_as_unbound(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / "0000:01:00.0"
            entry.mkdir()
            (entry / "vendor").write_text("0x8086")
            (entry / "class").write_text("0x030000")
            with patch.object(Path, "lstat", side_effect=PermissionError()):
                _, unbound, status = collector.gpu_pci_inventory(root)
            self.assertEqual(unbound, [])
            self.assertIn("incomplete", status)


if __name__ == "__main__":
    unittest.main()
