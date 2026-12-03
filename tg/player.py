import atexit
import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from typing import IO, BinaryIO

from tg.utils import humanize_duration

log = logging.getLogger(__name__)

MIN_SPEED = 0.5
MAX_SPEED = 3.0
CHUNK = 64 * 1024
STALL_SECONDS = 60
EARLY_EXIT = 1.0
END_MARGIN = 2.0

Source = Callable[[], tuple[str, int, bool]]


class Player:
    def __init__(self, on_change: Callable[[], None]) -> None:
        self.on_change = on_change
        self.on_end: Callable[[tuple[int, int]], None] = lambda key: None
        self.on_error: Callable[[str], None] = lambda title: None
        self.proc: subprocess.Popen | None = None
        self.title = ""
        self.duration = 0
        self.speed = 1.0
        self.offset = 0.0
        self.started = 0.0
        self.paused_at: float | None = None
        self.key: tuple[int, int] | None = None
        self.source: Source = lambda: ("", 0, True)
        self.stalled = False
        self.lock = threading.RLock()
        atexit.register(self.stop)

    @staticmethod
    def available() -> bool:
        return shutil.which("ffplay") is not None

    @property
    def playing(self) -> bool:
        return self.proc is not None

    def play(
        self,
        title: str,
        duration: int,
        key: tuple[int, int],
        speed: float,
        source: Source,
    ) -> None:
        with self.lock:
            self._kill()
            self.title, self.duration, self.key = title, duration, key
            self.speed, self.source = clamp_speed(speed), source
            self._spawn(0.0)
        self.on_change()

    def _spawn(self, start: float, paused: bool = False) -> None:
        path, _, complete = self.source()
        tempo = f"atempo={self.speed}"
        cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]
        if complete:
            cmd += ["-ss", f"{start:.2f}", "-af", tempo, "-i", path]
        else:
            trim = f"atrim=start={start:.2f},asetpts=PTS-STARTPTS," if start else ""
            cmd += ["-af", trim + tempo, "-i", "pipe:0"]
        proc = subprocess.Popen(
            cmd,
            bufsize=0,
            stdin=subprocess.DEVNULL if complete else subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.proc, self.offset, self.stalled = proc, start, False
        self.started, self.paused_at = time.monotonic(), None
        if paused:
            self._signal(proc, signal.SIGSTOP)
            self.paused_at = self.started
        threading.Thread(target=self._wait, args=(proc,), daemon=True).start()
        if not complete:
            threading.Thread(target=self._feed, args=(proc, path), daemon=True).start()

    def _feed(self, proc: subprocess.Popen, path: str) -> None:
        assert proc.stdin is not None
        sent = 0
        idle_since = time.monotonic()
        try:
            with open_current(path, self.source) as f:
                while proc.poll() is None:
                    _, prefix, complete = self.source()
                    if sent < prefix:
                        chunk = f.read(min(CHUNK, prefix - sent))
                        if not chunk:
                            break
                        write_all(proc.stdin, chunk)
                        sent += len(chunk)
                        idle_since = time.monotonic()
                    elif complete:
                        break
                    elif time.monotonic() - idle_since > STALL_SECONDS:
                        self.stalled = True
                        break
                    else:
                        time.sleep(0.1)
        except (OSError, ValueError):
            log.debug("Stopped feeding %s", path)
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _wait(self, proc: subprocess.Popen) -> None:
        code = proc.wait()
        with self.lock:
            if proc is not self.proc:
                return
            finished = self.reached_end() and not self.stalled
            self.proc = None
            key, title = self.key, self.title
        if code or not finished:
            log.warning("ffplay stopped early (%s) for %s", code, title)
            self.on_error(title)
        elif key:
            self.on_end(key)
        with self.lock:
            if self.proc is None:
                self.key = None
        self.on_change()

    def _kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.terminate()
        if self.paused_at is not None:
            self._signal(proc, signal.SIGCONT)

    @staticmethod
    def _signal(proc: subprocess.Popen, sig: int) -> None:
        if proc.poll() is None:
            try:
                os.kill(proc.pid, sig)
            except ProcessLookupError:
                pass

    def reached_end(self) -> bool:
        position = self.position()
        if self.duration <= 0:
            return (position - self.offset) / self.speed >= EARLY_EXIT
        return position >= self.duration - max(END_MARGIN, self.duration * 0.1)

    def position(self) -> float:
        if self.proc is None:
            return 0.0
        now = self.paused_at or time.monotonic()
        position = self.offset + (now - self.started) * self.speed
        return min(position, self.duration) if self.duration > 0 else position

    def toggle_pause(self) -> None:
        with self.lock:
            if self.proc is None:
                return
            if self.paused_at is None:
                self._signal(self.proc, signal.SIGSTOP)
                self.paused_at = time.monotonic()
            else:
                self._signal(self.proc, signal.SIGCONT)
                self.started += time.monotonic() - self.paused_at
                self.paused_at = None
        self.on_change()

    def seek(self, delta: float) -> None:
        with self.lock:
            if self.proc is None:
                return
            target = max(0.0, self.position() + delta)
            if self.duration > 0:
                target = min(target, max(self.duration - 1.0, 0.0))
            self._restart(target)
        self.on_change()

    def change_speed(self, delta: float) -> None:
        with self.lock:
            if self.proc is None:
                return
            speed = clamp_speed(self.speed + delta)
            if speed == self.speed:
                return
            position = self.position()
            self.speed = speed
            self._restart(position)
        self.on_change()

    def _restart(self, position: float) -> None:
        paused = self.paused_at is not None
        self._kill()
        self._spawn(position, paused)

    def stop(self) -> None:
        with self.lock:
            self._kill()
            self.key = None
        self.on_change()

    def status(self) -> str:
        if self.proc is None:
            return ""
        state = "⏸" if self.paused_at is not None else "▶"
        position = humanize_duration(int(self.position()))
        total = humanize_duration(self.duration) if self.duration > 0 else "?"
        return f"{state} {position} / {total} · {self.title} · {self.speed:g}×"


def write_all(stream: IO[bytes], data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise OSError("ffplay stopped reading")
        view = view[written:]


def open_current(path: str, source: Source) -> BinaryIO:
    try:
        return open(path, "rb")
    except FileNotFoundError:
        return open(source()[0], "rb")


def clamp_speed(speed: float) -> float:
    return round(max(MIN_SPEED, min(speed, MAX_SPEED)), 1)


def load_voice_speed(path: str, default: float) -> float:
    try:
        with open(path) as f:
            return clamp_speed(float(json.load(f)["voice_speed"]))
    except (OSError, ValueError, KeyError, TypeError):
        return clamp_speed(default)


def save_voice_speed(path: str, speed: float) -> None:
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w") as f:
            json.dump({"voice_speed": speed}, f)
        os.replace(tmp, path)
    except OSError:
        log.exception("Can't save voice speed to %s", path)
