#!/usr/bin/env python3
"""Exercise real terminal input and refresh with deterministic GPU frames."""
import os
from pathlib import Path
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import time

# Leave the process tab visible while the selected GPU disappears.
COLLECTOR = r"""
from pathlib import Path
import time
offline = Path(__file__).with_name("offline")
sample = 0
while True:
    sample += 1
    print("T\t1")
    for bus in (1, 2):
        if bus == 2 and offline.exists():
            continue
        print(f"G\t0000:0{bus}:00.0\tFixture{bus}\tDRM\t")
        for key in "util_gpu vram temp power_w sm_clock util_mem enc dec video".split():
            print(f"M\t{key}\t{20 if sample % 2 else 80}\t\t%")
        print(f"I\tmem_used\t1234567{bus}")
        print(f"P\t123\tJob{bus}\t1048576\t3d=88.0%")
        print("E")
    print("Z", flush=True)
    time.sleep(0.2)
"""


def expect(fd, marker, timeout=4):
    deadline = time.monotonic() + timeout
    output = bytearray()
    # Wait for the end of synchronized output, including any row erasures.
    while marker not in output or not output.endswith(b"\x1b[?2026l"):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise AssertionError(f"Missing {marker!r}, terminal tail {output[-400:]!r}")
        output.extend(os.read(fd, 65536))
    return output


def test_terminal(binary, library, root):
    (root / "bin").mkdir()
    (root / "collector").mkdir()
    exe = root / "bin/tmfmc"
    shutil.copy(binary, exe)
    (root / "collector/gpu_collector.py").write_text(COLLECTOR)
    # "g" opens the first GPU of the dashboard, so that has to be Fixture1 on every host.
    shutil.copy(library, root / "libnvidia-ml.so.1")
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root), TERM="xterm-256color",
               LD_LIBRARY_PATH=str(root))
    master, slave = pty.openpty()
    try:
        termios.tcsetwinsize(slave, (34, 112))
        with subprocess.Popen([exe, "--force-utf", "-u", "15000"], env=env, cwd=root,
                              stdin=slave, stdout=slave, stderr=slave) as app:
            try:
                expect(master, b"g/G", timeout=8)
                os.write(master, b"g")
                # This must update without keyboard input despite the 15 s interval.
                first = expect(master, b"Fixture1")
                assert b"GPU activity" in first
                for _ in range(2):
                    frame = expect(master, b"")
                    assert b"\x1b[2J" not in frame and b"No boxes shown" not in frame
                    assert b"GPU detail /" not in frame
                    assert b" samples" in frame or any("\u2801" <= ch <= "\u28ff" for ch in frame.decode()), "history stopped"
                os.write(master, b"\x1b[C")
                expect(master, b"Charts 2/")
                os.write(master, b"\x1b[D")
                expect(master, b"Charts 1/")
                termios.tcsetwinsize(slave, (40, 125))
                resized = expect(master, b"GPU detail /")
                assert b"GPU activity" in resized and b" samples" in resized
                assert b"\x1b[2J" not in expect(master, b"")
                os.write(master, b"\x1b[<0;36;3M")
                expect(master, b"Fixture2")
                os.write(master, b"p")
                processes = expect(master, b"Job2")
                assert b"\x1b[K" in processes and b"\x1b[2J" not in processes
                (root / "collector/offline").touch()
                expect(master, b"GPU disconnected")
                for key in (b"i", b"p"):
                    os.write(master, key)
                    # The offline message stays on screen without being reprinted.
                    frame = expect(master, b"")
                    assert b"No boxes shown" not in frame and b"\x1b[2J" not in frame
                    assert b"Job2" not in frame and b"12345672" not in frame
                os.write(master, b"\x1b")
                expect(master, b"g/G")
                os.write(master, b"g")
                expect(master, b"GPU detail /")
                expect(master, b"Fixture1")
                os.write(master, b"q")
                assert app.wait(timeout=4) == 0
            finally:
                if app.poll() is None:
                    app.kill()
    finally:
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test_terminal(sys.argv[1], sys.argv[2], Path(directory))
