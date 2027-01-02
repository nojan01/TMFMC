#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the dashboard in a pseudo-terminal with simulated NVIDIA GPUs (fake_nvml.c)."""
import contextlib
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest

BINARY, LIBRARY = (Path(path).resolve() for path in sys.argv[1:3])

COLLECTOR = r"""
import os, sys, time
assert sys.flags.dont_write_bytecode, "would write bytecode below /usr/share"
if os.environ.get("FAKE_COLLECTOR") == "killed":
    os.kill(os.getpid(), 9)
print("T\t1")
for bus in (1, 2):
    print(f"G\t0000:0{bus}:00.0\tFixture{bus}\tDRM\t")
    for key in "util_gpu vram temp power_w sm_clock util_mem enc dec video".split():
        print(f"M\t{key}\t20\t\t%")
    print("E")
print("Z", flush=True)
time.sleep(30)
"""


class Terminal:
    """The few escape sequences TMFMC uses, enough to read the visible text."""
    SEQUENCE = re.compile(r"\x1b\[([?<>=]?)([0-9;]*)([A-Za-z])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()].|\x1b[=>78]")

    def __init__(self, app, master, rows, columns):
        self.app, self.master, self.rows, self.columns = app, master, rows, columns
        self.pending, self.row, self.column = b"", 0, 0
        self.clear()

    def clear(self):
        self.cells = [[" "] * self.columns for _ in range(self.rows)]

    def feed(self, data):
        self.pending += data
        # Keep an incomplete escape sequence or UTF-8 character for the next read.
        end = len(self.pending)
        escape = self.pending.rfind(b"\x1b")
        if escape >= 0 and not self.SEQUENCE.match(self.pending[escape:].decode(errors="replace")):
            end = escape
        else:
            while end and len(self.pending) - end < 4:
                try:
                    self.pending[:end].decode()
                    break
                except UnicodeDecodeError:
                    end -= 1
        text, self.pending = self.pending[:end].decode(errors="replace"), self.pending[end:]
        position = 0
        while position < len(text):
            match = self.SEQUENCE.match(text, position)
            if match:
                position = match.end()
                if match[3] and not match[1]:
                    self.control(match[3], [int(n or 0) for n in match[2].split(";")])
                continue
            char = text[position]
            position += 1
            if char == "\n":
                self.row = min(self.row + 1, self.rows - 1)
            elif char == "\r":
                self.column = 0
            elif char >= " ":
                if self.column < self.columns:
                    self.cells[self.row][self.column] = char
                self.column += 1

    def control(self, name, values):
        count = max(1, values[0])
        if name in "Hf":
            self.row = min(count, self.rows) - 1
            self.column = max(1, values[1] if len(values) > 1 else 1) - 1
        elif name == "A": self.row = max(0, self.row - count)
        elif name == "B": self.row = min(self.rows - 1, self.row + count)
        elif name == "C": self.column += count
        elif name == "D": self.column = max(0, self.column - count)
        elif name == "J": self.clear()
        elif name == "K": self.cells[self.row][self.column:] = [" "] * (self.columns - self.column)

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.cells)

    def wait(self, condition, timeout=10):
        """Read output until the visible text contains a string or satisfies a function."""
        found = condition if callable(condition) else lambda text: condition in text
        deadline = time.monotonic() + timeout
        while not found(self.text()):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                raise AssertionError(f"{condition!r} not shown:\n{self.text()}")
            try:
                self.feed(os.read(self.master, 65536))
            except OSError as error:  # closed, TMFMC has ended
                raise AssertionError(f"TMFMC ended with {self.app.wait(5)}:\n{self.text()}") from error
        return self.text()

    def press(self, key):
        os.write(self.master, key.encode())

    def resize(self, rows, columns):
        self.rows, self.columns = rows, columns
        self.row, self.column, self.pending = 0, 0, b""
        self.clear()
        termios.tcsetwinsize(self.master, (rows, columns))
        self.app.send_signal(signal.SIGWINCH)  # the pseudo-terminal is not the controlling one

    def quit(self, timeout):
        """Press q and return the exit status. Keeps reading, or the terminal would block."""
        self.press("q")
        deadline = time.monotonic() + timeout
        while self.app.poll() is None and time.monotonic() < deadline:
            if select.select([self.master], [], [], 0.05)[0]:
                with contextlib.suppress(OSError):
                    os.read(self.master, 65536)
        return self.app.poll()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ("bin", "collector", "tmfmc"):
            (self.root / name).mkdir()
        shutil.copy(BINARY, self.root / "bin/tmfmc")
        shutil.copy(LIBRARY, self.root / "libnvidia-ml.so.1")
        (self.root / "collector/gpu_collector.py").write_text(COLLECTOR)
        self.gpus()

    def gpus(self, **settings):
        control = self.root / "control"
        new = self.root / "control.new"
        new.write_text("".join(f"{key}={value}\n" for key, value in settings.items()))
        new.replace(control)

    @contextlib.contextmanager
    def start(self, rows=40, columns=140, config="", **env):
        (self.root / "tmfmc/tmfmc.conf").write_text(
            '#? Config\nupdate_ms = 300\n' + config)
        master, slave = pty.openpty()
        termios.tcsetwinsize(slave, (rows, columns))
        env = dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root), TERM="xterm-256color",
                   LD_LIBRARY_PATH=str(self.root), FAKE_NVML=str(self.root / "control"), **env)
        app = subprocess.Popen([self.root / "bin/tmfmc", "--force-utf"], env=env, cwd=self.root,
                               stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        try:
            yield Terminal(app, master, rows, columns)
        finally:
            if app.poll() is None:
                app.kill()
            app.wait()
            os.close(master)

    def assert_frames(self, text, boxes):
        """Every frame is closed, none is overwritten or cut off, and the last line has the key hints."""
        lines = text.split("\n")
        for box in boxes:
            self.assertIn(box, text)
        cell = lambda row, column: lines[row][column] if row < len(lines) and column < len(lines[row]) else ""
        corners = [(row, column) for row, line in enumerate(lines) for column, char in enumerate(line) if char == "╭"]
        for corner in "╮╰╯":
            self.assertEqual(text.count(corner), len(corners), text)
        for row, left in corners:
            right = lines[row].index("╮", left)
            bottom = row + 1
            while cell(bottom, left) in ("│", "├", "┤"):
                bottom += 1
            self.assertEqual((cell(bottom, left), cell(bottom, right)), ("╰", "╯"), text)
            for line in range(row + 1, bottom):
                self.assertIn(cell(line, right), ("│", "├", "┤"), text)
        self.assert_hints(text)

    def assert_hints(self, text):
        last = text.split("\n")[-1]
        self.assertRegex(last, r"\? help q quit$|q Quit$")
        self.assertNotRegex(last, "[│╰╯]")

    DEFAULT = ("¹cpu", "²mem", "³net", "⁴proc")

    def wait_hints(self, terminal, *shown):
        return terminal.wait(lambda text: all(word in text for word in shown)
                             and re.search("q [qQ]uit$", text.split("\n")[-1]))

    def test_standard_terminal_size_shows_all_boxes_and_key_hints(self):
        for rows, columns in ((24, 80), (25, 80), (34, 112)):
            with self.subTest(rows=rows, columns=columns), self.start(rows, columns) as terminal:
                self.assert_frames(self.wait_hints(terminal, "Pid", "Total:", "▼"), self.DEFAULT)
                terminal.press("h")
                terminal.wait("Description:")
                terminal.press("\x1b")
                terminal.wait(lambda text: "Description:" not in text and "Pid" in text)
                self.assertEqual(terminal.quit(5), 0)

    def test_key_hints_follow_a_resize(self):
        with self.start(24, 80) as terminal:
            self.wait_hints(terminal, "Pid")
            for rows, columns in ((34, 112), (25, 80), (24, 80), (23, 80), (24, 80)):
                with self.subTest(rows=rows, columns=columns):
                    terminal.resize(rows, columns)
                    if rows < 24:
                        terminal.wait("Terminal size too small")
                    else:
                        self.assert_frames(self.wait_hints(terminal, "Pid", "Total:", "▼"), self.DEFAULT)

    def test_gpu_boxes_and_key_hints_at_the_minimum_size(self):
        # The minimum height depends on the GPU, so look for it from below.
        for boxes, shown in (("cpu mem net proc gpu0", (*self.DEFAULT, "⁵gpu0")),
                             ("cpu mem net proc gpu0 gpu1", (*self.DEFAULT, "⁵gpu0", "⁶gpu1")),
                             ("mem net gpu0", ("²mem", "³net", "⁵gpu0")),
                             ("cpu mem gpu0", ("¹cpu", "²mem", "⁵gpu0"))):
            with self.subTest(boxes), self.start(20, 80, f'shown_boxes = "{boxes}"\n') as terminal:
                sizes = r"Height = (\d+)[\s\S]*Height = (\d+)"
                needed = int(re.search(sizes, terminal.wait(lambda text: re.search(sizes, text)))[2])
                for rows in (needed, needed + 1, needed + 2):
                    terminal.resize(rows, 80)
                    self.assert_frames(self.wait_hints(terminal, "51%", "Total:"), shown)

    def test_narrow_terminal_keeps_help_and_quit(self):
        for columns, boxes in ((60, "cpu"), (64, "cpu"), (70, "cpu mem"), (36, "mem net")):
            with self.subTest(columns), self.start(24, columns, f'shown_boxes = "{boxes}"\n') as terminal:
                self.assert_frames(self.wait_hints(terminal, "g/G detail", "╰"), ())

    def test_gpu_detail_view_and_its_key_hints_fit(self):
        for rows, columns in ((24, 80), (25, 80), (34, 112)):
            with self.subTest(rows=rows, columns=columns), self.start(rows, columns) as terminal:
                last = self.wait_hints(terminal, "Pid").split("\n")[-1]
                # A click on the hint has to open the view: the mouse area matches the visible text.
                column = last.index("g/G detail") + 10
                terminal.press(f"\x1b[<0;{column};{rows}M\x1b[<0;{column};{rows}m")
                self.assert_hints(self.wait_hints(terminal, "GPU activity"))
                terminal.press("\x1b")
                self.assert_frames(self.wait_hints(terminal, "Pid", "Total:", "▼"), self.DEFAULT)

    def test_lost_gpu_does_not_keep_its_last_readings(self):
        with self.start(config='shown_boxes = "cpu gpu1"\nshow_gpu_info = "On"\n') as terminal:
            terminal.wait(lambda text: text.count("52%") >= 2 and text.count("321W") >= 1)
            self.gpus(lost=2)
            shown = terminal.wait(lambda text: "52%" not in text, timeout=5)
            self.assertIn("n/a", shown)
            self.assertIn("51%", shown)
            self.gpus()
            terminal.wait(lambda text: text.count("52%") >= 2, timeout=5)

    def test_gpu_returns_after_a_reset(self):
        # The first restart is immediate, GPU 1 is reset before it. GPU 2 never worked.
        self.gpus(gpus=3, absent=4)
        with self.start(config='shown_boxes = "cpu gpu0 gpu1"\nshow_gpu_info = "Off"\nupdate_ms = 1500\n') as terminal:
            terminal.wait("52%")
            self.gpus(gpus=3, absent=4, reset=1, lost=2)
            terminal.wait("n/a", timeout=5)
            self.gpus(gpus=3, absent=4, reset=1)
            shown = terminal.wait(lambda text: "52%" in text and "n/a" not in text, timeout=5)
            self.assertIn("51%", shown)

    def test_other_gpus_keep_their_readings_while_one_is_lost(self):
        with self.start(config='shown_boxes = "cpu gpu0 gpu1"\nupdate_ms = 300\n') as terminal:
            terminal.wait("52%")
            self.gpus(reset=1, lost=2)
            terminal.wait("n/a", timeout=5)
            with self.assertRaisesRegex(AssertionError, "not shown"):
                terminal.wait(lambda text: "51%" not in text, timeout=2)
            # A GPU that recovers on its own does not have to wait for the next restart.
            self.gpus()
            terminal.wait(lambda text: "n/a" not in text, timeout=5)

    def test_placeholder_values_are_not_shown_as_readings(self):
        self.gpus(invalid=1)
        with self.start(config='shown_boxes = "cpu gpu0"\nshow_gpu_info = "On"\n') as terminal:
            shown = terminal.wait(lambda text: text.count("n/a") >= 3)
            self.assertNotRegex(shown, r"42949|4294967|100%.*FakeGPU0")

    def test_implausible_memory_does_not_end_the_application(self):
        for setting in ("total0", "over"):
            with self.subTest(setting), self.start(config='shown_boxes = "cpu"\nshow_gpu_info = "On"\n') as terminal:
                terminal.wait("51%")
                self.gpus(**{setting: 1})
                with self.assertRaisesRegex(AssertionError, "not shown"):
                    terminal.wait(lambda text: False, timeout=1.5)
                self.assertEqual(terminal.quit(5), 0)
                self.gpus()

    def test_quit_while_the_driver_hangs(self):
        with self.start(config='shown_boxes = "cpu gpu0"\n') as terminal:
            terminal.wait("51%")
            self.gpus(delay=60000)
            time.sleep(1)
            started = time.monotonic()
            self.assertEqual(terminal.quit(12), 0)
            self.assertLess(time.monotonic() - started, 8)

    def test_g_opens_the_first_gpu_of_the_dashboard(self):
        with self.start(config='shown_boxes = "cpu gpu1"\n') as terminal:
            terminal.wait("52%")
            terminal.press("g")
            self.assertIn("Fixture2", terminal.wait("GPU activity"))

    def test_detail_view_closes_while_the_collector_is_blocked(self):
        with self.start(LD_PRELOAD=str(self.root / "libnvidia-ml.so.1"), FAKE_BLOCKED_PROCESS="1") as terminal:
            terminal.wait("51%")
            terminal.press("g")
            terminal.wait("GPU activity")
            started = time.monotonic()
            terminal.press("\x1b")
            terminal.wait("Pid", timeout=8)
            self.assertLess(time.monotonic() - started, 5)

    def test_signal_that_ended_the_collector_is_named(self):
        with self.start(FAKE_COLLECTOR="killed") as terminal:
            terminal.wait("51%")
            terminal.press("g")
            terminal.wait("signal 9")

    def test_signal_does_not_reach_a_process_that_reused_the_pid(self):
        if "TMFMC_PID_NAMESPACE" not in os.environ:
            # A new PID namespace allows choosing the next PID without privileges.
            namespace = ["unshare", "-Urpm", "--fork", "--mount-proc"]
            if not shutil.which("unshare") or subprocess.run([*namespace, "true"], capture_output=True).returncode:
                self.skipTest("unprivileged PID namespaces are unavailable")
            result = subprocess.run(
                [*namespace, sys.executable, __file__, BINARY, LIBRARY], capture_output=True, text=True,
                env=dict(os.environ, TMFMC_PID_NAMESPACE="DashboardTests." + self._testMethodName))
            self.assertEqual(result.returncode, 0, result.stderr)
            return
        with subprocess.Popen(["sleep", "1111"]) as first, \
                self.start(config='shown_boxes = "proc"\nproc_sorting = "pid"\nproc_reversed = True\n') as terminal:
            self.addCleanup(first.kill)
            terminal.wait("sleep 1111")
            # PID 1 is this script, the next row is the first process.
            for _ in range(2):
                terminal.press("\x1b[B")
                with contextlib.suppress(AssertionError):
                    terminal.wait(lambda text: False, timeout=0.8)
            terminal.press("k")
            terminal.wait(f"PID: {first.pid} (sleep)")
            first.kill()
            first.wait()
            Path("/proc/sys/kernel/ns_last_pid").write_text(str(first.pid - 1))
            with subprocess.Popen(["sleep", "2222"]) as second:
                try:
                    self.assertEqual(second.pid, first.pid)
                    terminal.press("\r")
                    terminal.wait("Process not found")
                    self.assertIsNone(second.poll())
                finally:
                    second.kill()


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], defaultTest=os.environ.get("TMFMC_PID_NAMESPACE"), verbosity=2)
