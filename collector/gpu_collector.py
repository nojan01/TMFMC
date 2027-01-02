#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Read-only Linux adapter for the MIT gputaskman 0.9.0 telemetry backends."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import math
import os
from pathlib import Path
import re
import signal
import sys
import time

if sys.version_info < (3, 11):
    sys.exit("GPU detail collector requires Python 3.11 or newer.")

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
from gputaskman import drm, nvml  # noqa: E402
from gputaskman.linux import LinuxCounters, pci_key  # noqa: E402
from gputaskman.telemetry import DeviceTelemetry  # noqa: E402

METRICS = ("util_gpu", "vram", "temp", "power_w", "sm_clock", "util_mem",
           "enc", "dec", "video")
NVML_QUERIES = {
    "nvmlDeviceGetUtilizationRates": ("util_gpu", "util_mem"),
    "nvmlDeviceGetMemoryInfo": ("vram",),
    "nvmlDeviceGetTemperature": ("temp",),
    "nvmlDeviceGetPowerUsage": ("power_w",),
    "nvmlDeviceGetClockInfo": ("sm_clock",),
    "nvmlDeviceGetEncoderUtilization": ("enc",),
    "nvmlDeviceGetDecoderUtilization": ("dec",),
}
# NVML reports 0xFFFFFFFF or similar placeholders for values it does not know.
# These limits are far above real hardware and match the dashboard.
LIMITS = {
    "util_gpu": 100, "util_mem": 100, "enc": 100, "dec": 100, "video": 100,
    "fan": 1000, "temp": 200, "power_w": 10_000, "power_limit_w": 10_000,
    "sm_clock": 99_999, "sm_clock_max": 99_999, "gfx_clock": 99_999,
    "mem_clock": 99_999, "video_clock": 99_999,
    "pcie_rx_kbs": 1_000_000_000, "pcie_tx_kbs": 1_000_000_000,
}
PCIE_BUDGET = 0.25  # seconds per sample; NVML measures each direction for about 20 ms
MAX_DEVICES = 128  # limit of the display


def drop_placeholders(device):
    for key, limit in LIMITS.items():
        value = getattr(device, key, None)
        if value is not None and (number(value) == "?" or value > limit):
            setattr(device, key, None)
    return device


def clean(value, limit=320) -> str:
    # Protocol fields and terminal strings cannot contain control/escape sequences.
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = "".join(c if 32 <= ord(c) < 127 else " " for c in str(value))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def process_name(pid, proc_root=Path("/proc")):
    # Linux comm is a byte string and can end in a truncated UTF-8 character.
    try:
        return (proc_root / str(pid) / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except PermissionError:
        return "n/a - permission"
    except OSError:
        return "exited"


def number(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "?"
    try:
        return str(value) if math.isfinite(value) and value >= 0 else "?"
    except OverflowError:
        return "?"


def pci(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="replace")
    if not isinstance(value, str):
        return ""
    match = re.fullmatch(r"([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])", value)
    if not match:
        return ""
    domain, bus, slot, function = (int(x, 16) for x in match.groups())
    return f"{domain:04x}:{bus:02x}:{slot:02x}.{function:x}"


def gpu_pci_inventory(path=Path("/sys/bus/pci/devices")):
    """Find PCI GPUs and distinguish an unbound device from an unreadable one."""
    try:
        entries = list(path.iterdir())
    except OSError as error:
        return set(), [], f"PCI GPU inventory unavailable: {type(error).__name__}: {error}"
    nvidia_pci = set()
    incomplete = False
    unbound = []
    for entry in entries:
        try:
            vendor = int((entry / "vendor").read_text().strip(), 16)
            device_class = int((entry / "class").read_text().strip(), 16) >> 16
            gpu = device_class == 0x03 or (device_class == 0x12 and vendor in (0x10de, 0x1002, 0x8086))
            if not gpu:
                continue
            if vendor == 0x10de:
                nvidia_pci.add(entry.name)
            try:
                (entry / "driver").lstat()
            except FileNotFoundError:
                if entry.exists():
                    unbound.append((entry.name, vendor))
                else:
                    incomplete = True
        except FileNotFoundError:
            if entry.exists():
                incomplete = True
        except (OSError, ValueError):
            incomplete = True
    return nvidia_pci, unbound, "PCI GPU inventory incomplete; some devices could not be checked." if incomplete else ""


def nvidia_status(present, init_error, binding_available):
    if not present:
        return ""
    if not binding_available:
        return "NVIDIA GPU detected; python3-pynvml / nvidia-ml-py is required for NVIDIA telemetry."
    return init_error


class Nvidia(nvml.Nvml):
    """Keep upstream reads, but preserve explicit per-query permission failures."""
    pcie_due = None  # NVML indices to measure in this sample, None without taking turns
    pcie_now = True
    pcie_spent = 0.0
    pcie_note = ""
    pcie_cost = 0.045  # seconds per GPU, replaced by measured values
    gpu_lost = False
    session_lost = False
    next_restart = 0.0
    restart_interval = 30

    def __init__(self):
        self.denied = set()
        self.failures = set()
        self.init_error = ""
        self.pcie_measured = {}  # NVML index: time of the last measurement
        self.pcie_cache = {}  # PCI address: (time, rx, tx, denied, failures)
        super().__init__()

    def plan_pcie(self):
        """Take turns measuring PCIe rates so many GPUs do not stretch the sample interval."""
        if len(self.handles) < 2:
            self.pcie_due = None
            return
        indices = [index for index, _ in self.handles]
        self.pcie_measured = {i: t for i, t in self.pcie_measured.items() if i in indices}
        count = max(1, int(PCIE_BUDGET / max(self.pcie_cost, 0.001)))
        self.pcie_due = set(sorted(indices, key=lambda i: self.pcie_measured.get(i, 0.0))[:count])

    def note_error(self, code):
        self.gpu_lost |= code in (15, 16)  # GPU is lost, GPU requires reset
        self.session_lost |= code in (1, 9)  # uninitialized, driver not loaded

    def refresh(self):
        """Renew the NVML session after a GPU was lost, or it could stay missing after its reset."""
        now = time.monotonic()
        restart = self.gpu_lost and now >= self.next_restart
        if restart:
            self.next_restart = now + self.restart_interval
            self.restart_interval = min(300, 2 * self.restart_interval)
        elif not self.gpu_lost:
            self.restart_interval = 30
        self.needs_reset = restart or self.session_lost
        self.gpu_lost = self.session_lost = False
        super().refresh()
        if not self.ok:
            self.handles = []
        for code, _ in self.handle_errors.values():
            self.note_error(code)
        self.init_error = ""
        if nvml.N is not None and not self.ok:
            try:
                nvml.N.nvmlInit()
            except Exception as error:
                hint = " (sudo / elevated access required)" if getattr(error, "value", None) == 4 else ""
                self.init_error = f"NVML initialization failed{hint}: {type(error).__name__}: {error}"
            else:
                nvml.N.nvmlShutdown()
                self.init_error = "NVML device enumeration failed; retrying."

    def _read(self, fn, *args, default=None):
        name = getattr(fn, "__name__", "")
        pcie = name == "nvmlDeviceGetPcieThroughput"
        if pcie and not self.pcie_now:
            return default

        def checked(*values):
            started = time.monotonic()
            try:
                return fn(*values)
            except Exception as error:
                self.note_error(getattr(error, "value", None))
                # Older drivers reject the versioned query; upstream then uses the plain one.
                if name == "nvmlDeviceGetMemoryInfo" and len(values) > 1:
                    raise
                # Optional NVML fields can be absent on server cards. Keep their
                # unknown values without turning them into a GPU-wide error.
                if getattr(error, "value", None) == 3:  # NVML_ERROR_NOT_SUPPORTED
                    return default
                self.failures.add(f"{fn.__name__}: {type(error).__name__}: {error}")
                if getattr(error, "value", None) == 4:  # NVML_ERROR_NO_PERMISSION
                    # The same API also queries memory/video clocks.
                    if fn.__name__ != "nvmlDeviceGetClockInfo" or args[1] == nvml.N.NVML_CLOCK_SM:
                        self.denied.update(NVML_QUERIES.get(fn.__name__, (fn.__name__,)))
                    else:
                        self.denied.add("non-SM clock")
                raise
            finally:
                if pcie:
                    self.pcie_spent += time.monotonic() - started
        return super()._read(checked, *args, default=default)

    def one(self, index, handle):
        saved = self.handles
        self.denied = set()
        self.failures = set()
        self.handles = [(index, handle)]
        taking_turns = self.pcie_due is not None
        self.pcie_now = not taking_turns or index in self.pcie_due
        self.pcie_spent = 0.0
        self.pcie_note = ""
        try:
            samples = self.sample()
            device = drop_placeholders(samples[0]) if samples else None
            if taking_turns and self.pcie_now:
                self.pcie_measured[index] = time.monotonic()
                self.pcie_cost = self.pcie_spent
            if taking_turns and device and device.pci_bus:
                self._share_pcie(device)
            return device, set(self.denied)
        finally:
            self.handles = saved

    def _share_pcie(self, device):
        """Remember a new PCIe measurement, or show the last one together with its age."""
        name = "nvmlDeviceGetPcieThroughput"
        if self.pcie_now:
            self.pcie_cache[device.pci_bus] = (
                time.monotonic(), device.pcie_rx_kbs, device.pcie_tx_kbs,
                self.denied & {name}, {f for f in self.failures if f.startswith(name)})
            return
        if device.pci_bus not in self.pcie_cache:
            self.pcie_note = "not measured yet"
            return
        measured, device.pcie_rx_kbs, device.pcie_tx_kbs, denied, failures = self.pcie_cache[device.pci_bus]
        self.denied |= denied
        self.failures |= failures
        self.pcie_note = f"measured {time.monotonic() - measured:.1f} s ago, GPUs take turns"


def readings(device, denied):
    values = asdict(device)
    used, total = device.mem_used, device.mem_total
    percent = number(total) != "?" and total > 0
    values["vram"] = 100 * used / total if percent and number(used) != "?" else used
    # AMD reports gfx_clock; Intel/NVIDIA expose sm_clock (zero is a valid clock).
    if values["sm_clock"] is None:
        values["sm_clock"] = values["gfx_clock"]
    out = []
    for key in METRICS:
        value = number(values[key])
        reason = "permission" if value == "?" and key in denied else "unavailable"
        unit = "%" if key in ("util_gpu", "util_mem", "enc", "dec", "video") else {
            "temp": "C", "power_w": "W", "sm_clock": "MHz", "vram": "%" if percent else "MiB"}[key]
        if key == "vram" and not percent and value != "?":
            value = number(used / 1048576)
        out.append((key, value, "" if value != "?" else reason, unit))
    return out


class DeviceCounters(drm.DrmCounters):
    def _estimate_mapped(self, wanted):
        # This adapter only displays measured counters, never mapped-memory estimates.
        return


_denied_paths = set()


def _read_sysfs(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read().strip()
    except PermissionError:
        _denied_paths.add(os.fspath(path))
        return None
    except OSError:
        return None  # upstream semantics: missing/disconnected sensor


# Preserve upstream sources unchanged while retaining permission provenance.
drm._read = _read_sysfs


def sysfs_denied(card):
    fields = {
        "gpu_busy_percent": "util_gpu", "mem_busy_percent": "util_mem",
        "mem_info_vram_used": "vram", "mem_info_vram_total": "vram",
        "temp1_input": "temp", "power1_average": "power_w", "power1_input": "power_w",
        "freq1_input": "sm_clock", "pp_dpm_sclk": "sm_clock",
        "gt_cur_freq_mhz": "sm_clock", "rps_cur_freq_mhz": "sm_clock",
    }
    return {fields[Path(path).name] for path in _denied_paths
            if path.startswith(os.fspath(card.sysfs) + "/") and Path(path).name in fields}


class Sampler:
    def __init__(self):
        self.nvidia = Nvidia()
        self.counters = LinuxCounters(enable_wsl_amd=False)
        # Share the session of self.nvidia. NVML only restarts once all sessions are closed.
        if self.counters._nvml_ok:
            nvml.N.nvmlShutdown()
            self.counters._nvml_ok = False
        self.found = []
        self.next_discovery = 0.0
        self.status = ""
        self.nvidia_pci = set()
        self.unbound_gpus = []
        self.inventory_status = ""

    def discover(self):
        self.nvidia_pci, self.unbound_gpus, self.inventory_status = gpu_pci_inventory()
        self.nvidia.refresh()
        # Use the same backend objects for discovery and sampling. No name/index joins.
        found = [] if self.counters.wsl else [
            c for c in drm.cards() if c.driver in ("amdgpu", "radeon", "i915", "xe")]
        previous = {(c.pdev, os.fspath(c.sysfs)): c for c in self.found}
        identities = {(c.pdev, os.fspath(c.sysfs)) for c in found}
        if not self.counters.wsl and (identities != set(previous) or not isinstance(self.counters.drm, DeviceCounters)):
            if self.counters.drm:
                self.counters.drm.close()
            self.found = found
            self.counters.drm = DeviceCounters(found)
            self.counters.drm.scan_budget = 0.15
            self.counters.drm.maps_budget = 0
            # Arm rates, without start()'s unbudgeted process scan. A shared
            # package PMU must never be shown as an individual GPU's activity.
            paths = [drm._intel_pmu_path(c) for c in found if c.intel]
            for card in found:
                if card.intel:
                    path = drm._intel_pmu_path(card)
                    if path is not None and paths.count(path) > 1:
                        card.pmu_state.update(fds={}, prev={}, fail="shared")
                    else:
                        drm._intel_pmu_rates(card)
                    if card.integrated:
                        drm._intel_rapl_w()
        # Keep stateful card/counter objects when inventory is unchanged.
        self.counters._devices = []
        if nvml.N is not None and self.nvidia.ok:
            for _, handle in self.nvidia.handles:
                info = self.nvidia._read(nvml.N.nvmlDeviceGetPciInfo, handle)
                identity = pci(info.busId) if info is not None else ""
                if identity:
                    self.counters._devices.append((pci_key(identity), handle))
        self.next_discovery = time.monotonic() + 5

    def sample(self):
        if time.monotonic() >= self.next_discovery:
            self.discover()
        _denied_paths.clear()
        procs, _ = self.counters.sample()
        devices = []
        failures = []
        for index, (code, message) in self.nvidia.handle_errors.items():
            hint = " (permission denied, elevated access may be required)" if code == 4 else ""
            failures.append(f"NVML device {index}: nvmlDeviceGetHandleByIndex failed{hint}: {message}")
        if self.nvidia.handles:
            self.nvidia.plan_pcie()
        pcie_notes = {}
        for index, handle in self.nvidia.handles:
            try:
                device, denied = self.nvidia.one(index, handle)
            except Exception as error:
                failures.append(f"NVML device {index}: {type(error).__name__}: {error}")
                continue
            if device and pci(device.pci_bus):
                pcie_notes[device.pci_bus] = self.nvidia.pcie_note
                devices.append((device, denied, None, "; ".join(sorted(self.nvidia.failures))))
            else:
                failures.append(f"NVML device {index}: " + (
                    "; ".join(sorted(self.nvidia.failures)) or "No valid device sample / PCI identity."))
        for index, card in enumerate(self.found):
            device_error = ""
            try:
                device = drm.read_device(card, index)
            except Exception as error:
                device = DeviceTelemetry(index=index, name=card.name, source="DRM")
                device_error = f"Device sample failed: {type(error).__name__}: {error}"
            drop_placeholders(device)
            device.pci_bus = card.pdev
            denied = sysfs_denied(card)
            if card.pmu_state.get("fail") == "denied":
                denied.update(("util_gpu", "video"))
            if card.intel and card.integrated and device.power_w is None and drm._INTEL_RAPL_FAIL == "denied":
                denied.add("power_w")
            devices.append((device, denied, card, device_error))
        records = []
        for device, denied, card, device_error in devices:
            identity = pci(device.pci_bus)
            if not identity:  # a non-PCI device still has a stable backend/sysfs identity
                identity = "drm:" + os.fspath(card.sysfs)
            status = self.counters.process_status.get(pci_key(device.pci_bus), "") if not card else self.counters.drm.status
            if card:
                status = "; ".join(filter(None, (drm.intel_counter_status(card, device), status)))
            status = "; ".join(filter(None, (device_error, status)))
            info = {key: value for key, value in asdict(device).items()
                    if key not in METRICS and key != "index"}
            info["memory_note"] = (
                "Visible DRM client sum, may overlap; capacity may be estimated; not device-wide VRAM."
                if card and card.intel else "Driver-reported device memory.")
            if not card and pcie_notes.get(device.pci_bus):
                info["pcie_note"] = pcie_notes[device.pci_bus]
            if denied:
                info["permission_note"] = "sudo / elevated access needed for: " + ", ".join(sorted(denied))
            if card and card.intel and device.video is not None:
                info["video_note"] = "Unified video engine; not separate encoder/decoder counters."
            rows = []
            for pid, proc in sorted(procs.get(pci_key(device.pci_bus), {}).items()):
                if getattr(proc, "inferred_by", ""):
                    continue  # never present guessed local ownership as measured
                name = process_name(pid)
                memory = number(proc.dedicated) if proc.attributed and "dedicated" in proc.available else "?"
                engines = ", ".join(
                    f"{key}={value:.1f}%" if number(value) != "?" else f"{key}=n/a"
                    for key, value in proc.engines.items()
                ) if "engine" in proc.available else proc.engine_reason or "n/a"
                rows.append((pid, name, memory, engines))
            for pid, proc in sorted(self.counters.host_procs.get(pci_key(device.pci_bus), {}).items()):
                memory = number(proc.dedicated) if proc.attributed and "dedicated" in proc.available else "?"
                rows.append((pid, "host PID (owner unresolved)", memory,
                             "host namespace; not looked up in local /proc"))
            records.append((identity, device.name, device.source, status, readings(device, denied), info, rows))
        existing = {record[0] for record in records}
        for address, vendor in self.unbound_gpus:
            identity = pci(address)
            if not identity or identity in existing:
                continue
            name = {0x10de: "NVIDIA GPU", 0x1002: "AMD GPU", 0x8086: "Intel GPU"}.get(vendor, "PCI GPU")
            device = DeviceTelemetry(index=0, name=name, source="PCI")
            records.append((identity, name, "PCI",
                            "Kein Kernel-Treiber gebunden; passenden GPU-Treiber installieren.",
                            readings(device, set()), {}, []))
            existing.add(identity)
        # PCI addresses identify missing GPUs. An NVML index alone cannot
        # identify which PCI device failed, so keep its error in global status.
        for address in sorted(self.nvidia_pci):
            identity = pci(address)
            if not identity or identity in existing:
                continue
            device = DeviceTelemetry(index=0, name="NVIDIA GPU", source="PCI")
            records.append((identity, device.name, device.source,
                            "PCI GPU detected, NVML telemetry unavailable.",
                            readings(device, set()), {"pci_bus": identity}, []))
        # The display rejects frames with repeated identities or too many devices.
        unique = {}
        for record in records:
            unique.setdefault(record[0], record)
        if len(unique) < len(records):
            failures.append(f"{len(records) - len(unique)} device(s) with an already listed PCI address hidden.")
        if len(unique) > MAX_DEVICES:
            failures.append(f"{len(unique) - MAX_DEVICES} more device(s) not shown.")
        records = list(unique.values())[:MAX_DEVICES]
        self.status = "; ".join(filter(None, (
            self.inventory_status,
            "WSL: NVIDIA via NVML only. AMD SMI and native DRM are disabled." if self.counters.wsl else "",
            nvidia_status(bool(self.nvidia_pci), self.nvidia.init_error, nvml.N is not None),
            *failures)))
        return records

    def close(self):
        self.counters.close()
        self.nvidia.close()


def emit(records, status=""):
    print("T\t1")
    for identity, name, source, device_status, metrics, info, processes in records:
        print("\t".join((*map(clean, ("G", identity, name, source)), clean(device_status, 4096))))
        for metric in metrics:
            print("\t".join(map(clean, ("M", *metric))))
        for key, value in info.items():
            if isinstance(value, (list, tuple)):
                value = ", ".join(map(str, value)) or "none"
            print("\t".join(map(clean, ("I", key, "n/a" if value is None else value))))
        for row in processes[:1024]:
            print("\t".join(map(clean, ("P", *row))))
        print("E")
    print("S\t" + clean(status, 4096))
    print("Z", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--parent-pid", type=int)
    args = parser.parse_args()
    if args.parent_pid is not None:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot set collector parent-death signal")
        if os.getppid() != args.parent_pid:
            return
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sampler = Sampler()
    try:
        while running:
            started = time.monotonic()
            emit(sampler.sample(), sampler.status)
            if args.once:
                break
            time.sleep(max(0.1, 1 - (time.monotonic() - started)))
    finally:
        sampler.close()


if __name__ == "__main__":
    main()
