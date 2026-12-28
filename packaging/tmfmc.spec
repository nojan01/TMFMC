%global debug_package %{nil}
%global _build_id_links none
Name: tmfmc
Version: 1.0.17
Release: 1
Summary: Terminal monitor for many-core and multi-GPU servers
License: BSD-3-Clause AND Apache-2.0 AND MIT AND (GPL-3.0-or-later WITH Font-exception-2.0)
URL: https://github.com/nojan01/TMFMC
Source0: tmfmc-%{version}.tar.gz
Source1: GPL-3
# NVIDIA nvidia-ml-py 13.615.71, original license in file
ExclusiveArch: x86_64
BuildRequires: gcc-toolset-14-gcc-c++, make
Requires: xterm
Requires: (python3 >= 3.11 or python3.11)

%description
Displays CPU cores, GPU telemetry, memory, storage, network and processes.
GPU details use system drivers. The collector includes the NVIDIA Python bindings.

%prep
%setup -q

%build
if [ -f /opt/rh/gcc-toolset-14/enable ]; then . /opt/rh/gcc-toolset-14/enable; fi
make -j4 CXX=g++ CC=gcc GPU_SUPPORT=true INTEL_GPU_SUPPORT=true RSMI_STATIC=false STRIP=true

%install
root=%{buildroot}
data=$root%{_datadir}/tmfmc
doc=$root%{_datadir}/doc/tmfmc
install -Dm755 bin/btop "$root%{_bindir}/tmfmc"
install -d "$data/collector/vendor/gputaskman" "$data/themes" "$doc"
install -m644 collector/*.py collector/*.md collector/requirements.txt "$data/collector/"
install -m644 collector/vendor/gputaskman/*.py "$data/collector/vendor/gputaskman/"
install -m644 collector/vendor/LICENSE-gputaskman "$data/collector/vendor/"
install -m644 collector/vendor/pynvml.py "$data/collector/vendor/pynvml.py"
cat > "$data/collector/python" <<'PYTHON'
#!/bin/sh
if [ -x /usr/bin/python3 ] && /usr/bin/python3 -I -S -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    exec /usr/bin/python3 -B "$@"
fi
exec /usr/bin/python3.11 -B "$@"
PYTHON
chmod 755 "$data/collector/python"
install -m644 themes/*.theme "$data/themes/"
install -m644 LICENSE NOTICE NOTICE-UPSTREAM.txt README.md themes/LICENSE-GPU-Taskmanager.txt collector/vendor/LICENSE-gputaskman %{SOURCE1} "$doc/"
install -m644 include/fmt/LICENSE.rst "$doc/LICENSE-fmt.rst"
install -m644 packaging/freemono/copyright "$doc/FreeMono-copyright"
install -m644 packaging/freemono/source.txt "$doc/FreeMono-source.txt"
install -Dm644 packaging/freemono/FreeMono.ttf "$root%{_datadir}/fonts/tmfmc/FreeMono.ttf"
install -Dm644 packaging/tmfmc.desktop "$root%{_datadir}/applications/tmfmc.desktop"
install -Dm644 packaging/tmfmc.png "$root%{_datadir}/icons/hicolor/48x48/apps/tmfmc.png"

%check
test -s %{buildroot}%{_datadir}/tmfmc/collector/vendor/pynvml.py
bin/btop -V | grep -F '%{version}'

%files
%{_bindir}/tmfmc
%{_datadir}/tmfmc
%{_datadir}/doc/tmfmc
%{_datadir}/fonts/tmfmc
%{_datadir}/applications/tmfmc.desktop
%{_datadir}/icons/hicolor/48x48/apps/tmfmc.png
