#!/bin/bash
# Test the installed collector including the real Python bindings, without a GPU.
set -euo pipefail
collector=$(realpath "${1:-/usr/share/tmfmc/collector}")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cc -shared -fPIC -x c -o "$tmp/libnvidia-ml.so.1" - <<'C'
#include <stdint.h>
int nvmlInitWithFlags(unsigned flags) { return 0; }
int nvmlDeviceGetDriverModel_v2(void *h, unsigned *current, unsigned *pending) { return 3; }
int nvmlDeviceGetFanSpeed(void *h, unsigned *speed) { if ((uintptr_t)h <= 4) return 3; *speed=40; return 0; }
int nvmlDeviceGetEncoderUtilization(void *h, unsigned *u, unsigned *period) { return 3; }
int nvmlDeviceGetClockInfo(void *h, unsigned type, unsigned *clock) { return 3; }
int nvmlShutdown(void) { return 0; }
int nvmlDeviceGetCount_v2(unsigned *count) { *count=8; return 0; }
int nvmlDeviceGetHandleByIndex_v2(unsigned i, void **h) { *h=(void*)(uintptr_t)(i+1); return 0; }
int nvmlDeviceGetUtilizationRates(void *h, unsigned *u) { u[0]=50+(uintptr_t)h; u[1]=27; return 0; }
int nvmlDeviceGetTemperature(void *h, unsigned type, unsigned *t) { *t=62; return 0; }
int nvmlDeviceGetPowerUsage(void *h, unsigned *p) { *p=321000; return 0; }
int nvmlDeviceGetMemoryInfo(void *h, uint64_t *m) { m[0]=8ULL<<30; m[1]=5ULL<<30; m[2]=3ULL<<30; return 0; }
C
python_cmd="$collector/python"
if [[ ! -x "$python_cmd" ]]; then python_cmd=python3; fi
LD_LIBRARY_PATH="$tmp" "$python_cmd" -I -S - "$collector" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import gpu_collector as gpu
from gputaskman import linux
assert gpu.nvml.N and gpu.nvml.N is linux.N
assert Path(linux.N.__file__) == Path(sys.argv[1]) / "vendor/pynvml.py"
api = gpu.Nvidia()
assert api.ok, api.init_error
samples = []
for index, handle in api.handles:
    device, denied = api.one(index, handle)
    assert device.fan == (None if index < 4 else 40) and not device.driver_model
    assert not denied
    assert not any("NVMLError_NotSupported" in e for e in api.failures), sorted(
        e for e in api.failures if "NVMLError_NotSupported" in e)
    samples.append(device)
assert [d.util_gpu for d in samples] == list(range(51,59))
assert all(d.temp == 62 and d.power_w == 321 and d.mem_used == 3<<30 for d in samples)
api.close()
print("TMFMC NVML OK: 8 simulated GPUs")
PY
