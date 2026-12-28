"""Check startup geometry, including the row reserved for key hints."""
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import sys
import tempfile
import termios
import time


def check(size, request=None, fallback=False):
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home, TERM="xterm-256color")
        for key in ("DISPLAY", "SSH_CONNECTION", "SSH_TTY", "TMUX", "STY", "XTERM_VERSION"):
            env.pop(key, None)
        if fallback:
            stub = Path(home, "xterm")
            stub.write_text('#!/bin/sh\necho "$@" > "$HOME/args"\n')
            stub.chmod(0o755)
            env.update(DISPLAY=":99", PATH=home + ":" + env["PATH"])
        master, slave = pty.openpty()
        try:
            termios.tcsetwinsize(slave, size)
            with subprocess.Popen([sys.argv[1], "--force-utf"], env=env,
                                  stdin=slave, stdout=slave, stderr=slave) as app:
                try:
                    output = bytearray()
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        if select.select([master], [], [], .05)[0]:
                            output.extend(os.read(master, 65536))
                        if request and request in output and not fallback:
                            termios.tcsetwinsize(slave, (25, size[1]))
                        if fallback and Path(home, "args").exists():
                            app.wait(timeout=3)
                            assert "-geometry 112x34" in Path(home, "args").read_text()
                            break
                        if b"\x1b[?2026l" in output and not fallback:
                            os.write(master, b"q")
                            app.wait(timeout=3)
                            break
                    assert app.returncode == 0, output[-300:]
                    assert b"Terminal size too small" not in output
                    assert len(re.findall(rb"\x1b\[8;[0-9]+;[0-9]+t", output)) == int(bool(request))
                    assert not request or request in output
                finally:
                    if app.poll() is None:
                        app.kill()
        finally:
            os.close(master)
            os.close(slave)


check((24, 80), b"\x1b[8;25;80t")
check((24, 100), b"\x1b[8;25;100t")
check((25, 80))
if sys.platform == "linux":
    check((24, 80), b"\x1b[8;25;80t", fallback=True)
