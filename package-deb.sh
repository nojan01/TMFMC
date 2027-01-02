#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
version=1.0.17-3
binary=${1:-bin/btop}
if [[ $# == 0 && ! -x "$binary" && -x build/btop ]]; then
    binary=build/btop
fi
if [[ $# -gt 1 || ! -x "$binary" || ! -f "$binary" ]]; then
    echo "Build TMFMC first, then run $0 [path/to/btop]" >&2
    exit 1
fi
deb="tmfmc_${version}_amd64.deb"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
doc="$stage/usr/share/doc/tmfmc"
themes="$stage/usr/share/tmfmc/themes"
install -Dm755 "$binary" "$stage/usr/bin/tmfmc"
reported=$("$stage/usr/bin/tmfmc" -V | sed -E 's/\x1b\[[0-9;]*m//g; s/\+.*$//')
if [[ "$reported" != "TMFMC version: ${version%-*}" ]]; then
    echo "Expected TMFMC ${version%-*} in $binary, got $reported. Rebuild before packaging." >&2
    exit 1
fi
install -d "$stage/usr/share/tmfmc/collector/vendor/gputaskman"
install -m644 collector/*.py collector/*.md collector/requirements.txt "$stage/usr/share/tmfmc/collector/"
install -m644 collector/vendor/gputaskman/*.py "$stage/usr/share/tmfmc/collector/vendor/gputaskman/"
install -m644 collector/vendor/pynvml.py "$stage/usr/share/tmfmc/collector/vendor/"
install -m644 collector/vendor/LICENSE-gputaskman "$stage/usr/share/tmfmc/collector/vendor/"
install -d "$doc" "$themes" "$stage/DEBIAN"
install -m644 LICENSE NOTICE NOTICE-UPSTREAM.txt README.md themes/LICENSE-GPU-Taskmanager.txt "$doc"
install -m644 collector/vendor/LICENSE-gputaskman "$doc"
install -m644 include/fmt/LICENSE.rst "$doc/LICENSE-fmt.rst"
install -m644 themes/*.theme "$themes"
install -Dm644 packaging/freemono/FreeMono.ttf "$stage/usr/share/fonts/truetype/tmfmc/FreeMono.ttf"
install -Dm644 packaging/freemono/copyright "$doc/FreeMono-copyright"
install -Dm644 packaging/freemono/source.txt "$doc/FreeMono-source.txt"
install -Dm644 packaging/tmfmc.desktop "$stage/usr/share/applications/tmfmc.desktop"
install -Dm644 packaging/tmfmc.png "$stage/usr/share/icons/hicolor/48x48/apps/tmfmc.png"
install -Dm644 "metadata/catalog.xml" "$stage/usr/share/swcatalog/xml/tmfmc.xml"
install -Dm644 "metadata/metainfo.xml" "$stage/usr/share/metainfo/tmfmc.metainfo.xml"
cat NOTICE LICENSE > "$doc/copyright"
cat > "$stage/DEBIAN/control" <<CONTROL
Package: tmfmc
Version: $version
Section: utils
License: Apache-2.0
Priority: optional
Architecture: amd64
Maintainer: Norbert Jander <36399468+nojan01@users.noreply.github.com>
Depends: libc6 (>= 2.38), libgcc-s1 (>= 3.0), libstdc++6 (>= 14), xterm, python3 (>= 3.11)
Description: Terminal monitor for many-core and multi-GPU servers
 Displays CPU cores, GPU telemetry, memory, storage, network and processes.
CONTROL
mkdir -p dist
dpkg-deb --root-owner-group --build "$stage" "dist/$deb"
(cd dist && sha256sum "$deb" > SHA256SUMS)
