# TMFMC

Terminal monitor for many-core and multi-GPU servers. Based on
[btop++ 1.4.8](https://github.com/aristocratos/btop/tree/v1.4.8).

## Product lines

- **Enterprise 1.1.x** (`main`): terminal application for servers, including AlmaLinux 9. Based on 1.0.16.
- **Desktop 1.0.x** (`aphenaris`): desktop edition with automatic window sizing, from 1.0.17. Its published 1.0.17 RPM requires glibc 2.38+ and does not run on AlmaLinux 9.

## Features

- CPU-only view allocates more width to the CPU columns. On Linux, press `Shift+T` to switch between logical threads and physical cores. Use `v` / `V` to page through the active view. Physical core load is averaged across active sibling threads.
- GPU-only view shows up to four detailed GPU panels per page, depending on terminal height. Use `y` / `Y` to change pages.
- Press `5` or click `5 gpu` to toggle the GPU view. GPU detection depends on the driver and available metrics.
- Click a GPU label/panel title or press `g` / `G` for GPUTaskman GPU details.
  In Vim mode, use Home/End instead of `g` / `G` to navigate the process list.
  The read-only Linux collector uses the relevant upstream 0.9.0 telemetry
  modules, not Qt or the full GPUTaskman application. Use Tab/Shift+Tab to
  select a GPU (or click its PCI address), `c` for charts, `i` for device/provenance, `p` for GPU processes,
  left/right for pages, and Esc to return.
- All detail histories use Braille, including GPU activity, memory occupancy,
  temperature, power, clock, memory activity, encoder/decoder and Intel unified
  video where supported. Unknown samples are gaps, not zeros. Memory uses MiB
  when capacity is unknown; Intel client sums/estimated capacity and CPU-package
  temperatures remain explicitly labelled. Charts retain up to 2000 samples and scale the available history to the terminal width.
  Each full-width filled graph has a value scale, grid and sample axis
  (approximately one sample per second), with height-based colors from the
  active theme; its height adapts to the available terminal space, and unknown
  samples leave gaps.
- Permission failures show a sudo/elevated-access hint and
  `n/a - fehlende Berechtigung` for affected readings; unsupported sensors
  remain `n/a - unavailable`. There is no automatic sudo/pkexec and TMFMC does
  not need to run as root. Visible telemetry remains usable.
- NVIDIA driver and binding warnings are shown when an NVIDIA PCI graphics or
  compute device is detected; systems without one do not need an NVIDIA driver.
- PCI graphics devices without a bound kernel driver appear in the detail view
  with a driver hint. Permission hints are shown for actual access failures,
  not merely because TMFMC is running without sudo.
- GPU and collector status messages wrap to the terminal width. Longer messages
  remain readable under `i` (Device), using left/right to change pages.
- If no supported GPU can be sampled, the detail view explains that no GPU may
  be present or its GPU/driver may be unsupported rather than loading indefinitely.
- GPU panels of different heights (the first panel takes spare terminal rows) now draw the mirrored GPU graph at their own height; no stale rows remain at the bottom of gpu0.
- Open **License** from the main menu for attribution and licensing information,
  including Scott Hanselman's MIT-licensed gputaskman telemetry.

Install the AMD64 Debian package using `sudo apt install ./tmfmc_1.1.1-2_amd64.deb` and launch with `tmfmc`.
Configuration is stored in `${XDG_CONFIG_HOME:-~/.config}/tmfmc/tmfmc.conf`.
CPU, GPU, memory and network graphs use Braille by default. The xterm desktop launcher uses the bundled FreeMono font at 13 points in UTF-8 mode and requests an initial size of 112 columns × 34 rows. For other terminal emulators, select a monospace font with Braille coverage.
The GPU Taskmanager color scheme is used for new configurations.

Build on Linux with GCC 14, make and pkg-config.
GPU details use Python 3.11+. The DEB, RPM and portable packages include
NVIDIA's Python binding nvidia-ml-py 13.615.71 in the private collector directory.
No extra pip installation is required. The host must provide the NVIDIA
driver and libnvidia-ml.so.1. The portable archive includes a Python fallback.
Installations with an older system Python can provide a `collector/python`
symlink to a compatible interpreter without changing the system default.
On WSL the bundled collector supports NVIDIA through NVML only. AMD SMI
is not bundled. Native Linux uses DRM for supported Intel and AMD devices.

GPU details refresh at least once per second even with a longer dashboard
interval. When a GPU goes offline, its process list and live readings are
cleared. Its chart history is retained with gaps until it reconnects.
NVIDIA devices visible on PCI remain listed when NVML cannot open them.
Handle errors report the NVML index separately because the index alone
cannot identify a PCI address.

Readings that fail or that the driver reports as a placeholder are shown as
`n/a` in the dashboard and in the detail view, never as the last or an
impossible value. With several GPUs the PCIe rates are measured in turns,
because NVML needs about 20 ms per direction; the device page names the age of
the shown rate. The chart footer names the actual sample rate if GPUs answer
slowly. After a GPU was lost, TMFMC renews its NVML session every 30 to 300
seconds so the GPU can return after a reset. If a driver call hangs, `q` still ends TMFMC.
With MIG, process memory is the sum over the GPU instances of a device;
the instances are not listed separately.

```sh
make -j4 CXX=g++-14 CC=gcc-14 GPU_SUPPORT=true INTEL_GPU_SUPPORT=true RSMI_STATIC=false
./bin/btop --version
./package-deb.sh
```

Alternatively, build with CMake 3.25+ and run the test suite. Install
GoogleTest locally or allow CMake to fetch it during configuration.

```sh
cmake -S . -B build -DCMAKE_C_COMPILER=gcc-14 -DCMAKE_CXX_COMPILER=g++-14 -DBUILD_TESTING=ON
cmake --build build -j4
ctest --test-dir build --output-on-failure
./package-deb.sh build/btop
(cd dist && sha256sum -c SHA256SUMS)
```

TMFMC changes © 2026 Norbert Jander. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [upstream documentation](README.upstream.md).
