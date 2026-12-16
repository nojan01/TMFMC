# TMFMC

Terminal monitor for many-core and multi-GPU servers. Based on
[btop++ 1.4.8](https://github.com/aristocratos/btop/tree/v1.4.8).

- CPU-only view allocates more width to the CPU columns. On Linux, press `Shift+T` to switch between logical threads and physical cores. Use `v` / `V` to page through the active view. Physical core load is averaged across active sibling threads.
- GPU-only view shows up to four detailed GPU panels per page, depending on terminal height. Use `y` / `Y` to change pages.
- Press `5` or click `5 gpu` to toggle the GPU view. GPU detection depends on the driver and available metrics.
- GPU panels of different heights (the first panel takes spare terminal rows) now draw the mirrored GPU graph at their own height; no stale rows remain at the bottom of gpu0.
- Open **License** from the main menu for attribution and licensing information.

Install the AMD64 Debian package using `sudo apt install ./tmfmc_1.0.6-1_amd64.deb` and launch with `tmfmc`.
Configuration is stored in `${XDG_CONFIG_HOME:-~/.config}/tmfmc/tmfmc.conf`.
CPU, GPU, memory and network graphs use Braille by default. The xterm desktop launcher uses the bundled FreeMono font at 13 points in UTF-8 mode and requests an initial size of 112 columns × 34 rows. For other terminal emulators, select a monospace font with Braille coverage.
The GPU Taskmanager color scheme is used for new configurations.

Build on Linux with GCC 14, make and pkg-config.

```sh
make -j4 CXX=g++-14 CC=gcc-14 GPU_SUPPORT=true INTEL_GPU_SUPPORT=true RSMI_STATIC=false
./bin/btop --version
./package-deb.sh
```

TMFMC changes © 2026 Norbert Jander. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [upstream documentation](README.upstream.md).
