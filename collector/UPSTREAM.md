# GPU telemetry subset

Source: https://github.com/shanselman/gputaskman/tree/v0.8.0
Commit: `214eb9303f60e5474348d2c56edc645befc524ce`
License: MIT, copyright Scott Hanselman; see `vendor/LICENSE-gputaskman`.

The files in `vendor/gputaskman/` provide Linux NVML, DRM/sysfs/perf telemetry
and the data types they import. TMFMC adds per-index handle error reporting in
`nvml.py` and an option to skip the unbundled WSL AMD SMI backend in `linux.py`.
The upstream Grace C2C module is included because LinuxCounters references it. Its import is deferred until the optional topology query so the existing collector does not require psutil. The other files are unmodified. `dxgi.py` and `pdh.py`
are included for their shared adapter/process types, not to query Windows.
No Qt, Textual, stress tests, model inspection, local server probes or recordings
are included. The adapter `gpu_collector.py` emits only read-only device and
process telemetry. Driver libraries are never bundled.

The eight primary charts follow the Qt6 frontend's `METRICS` table at
`nojan01/gputaskman-qt6`, commit `2cbf34a`. Intel unified video is a separate
chart: it is not mislabelled as separate encoder/decoder activity.

Python 3.11+ is required; NVIDIA additionally uses `nvidia-ml-py`. Missing
dependencies are reported in the detail view. TMFMC never invokes sudo or pkexec.
Permission failures refer to the specific query, not the GPU model. Process
inspection is budgeted; missing/uninspectable processes are explicitly reported.

The collector includes NVIDIA nvidia-ml-py 13.615.71 (BSD-3-Clause).
Copyright and license are reproduced in collector/vendor/pynvml.py.
