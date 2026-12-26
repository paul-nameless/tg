import fcntl
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

TWO_THREADS = """
import curses, threading, time
from tg import utils
from tg.views import StatusView, Win

def main(stdscr):
    curses.use_default_colors()
    rows, cols = stdscr.getmaxyx()
    status = StatusView(stdscr)
    pane = Win(stdscr.subwin(rows - 1, cols, 0, 0), stdscr)
    for i in range(1, 8):
        curses.init_pair(i, 230 + i, -1)
    typing = threading.Thread(target=status.get_input, daemon=True)
    typing.start()
    frame = 0
    while typing.is_alive():
        frame += 1
        pane.erase()
        for y in range(rows - 1):
            color = curses.color_pair(1 + (y + frame) % 7)
            pane.addstr(y, (frame * 7 + y) % 40, f"Vera View {frame} " * 4, color)
        pane.refresh()
        time.sleep(0.002)

curses.wrapper(main)
"""
READ = 1024
KEYS = 300
BROKEN = re.compile(rb"\x1b[^\[\]()=>78M]")


class TerminalWritesTest(unittest.TestCase):
    def test_typing_during_redraws_keeps_escape_sequences_whole(self) -> None:
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(f"{home}/.config/tg")
            with open(f"{home}/.config/tg/conf.py", "w") as f:
                f.write("PHONE = '+0'\n")
            env = {**os.environ, "HOME": home, "TERM": "xterm-256color"}
            proc = subprocess.Popen(
                [sys.executable, "-c", TWO_THREADS],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
            )
            os.close(slave)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            out = self.type_keys(master, proc)
        self.assertEqual(proc.returncode, 0, out[-2000:])
        self.assertIn(b"Vera", out)
        self.assertEqual(BROKEN.findall(out), [])

    def type_keys(self, master: int, proc: subprocess.Popen) -> bytes:
        out = b""
        keys = [b"a"] * KEYS + [b"\r"]
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.05)[0]:
                try:
                    chunk = os.read(master, READ)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if keys and b"Vera" in out:
                os.write(master, keys.pop(0))
        proc.wait(2)
        return out


if __name__ == "__main__":
    unittest.main()
