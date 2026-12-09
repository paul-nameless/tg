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
from typing import Any

from tg.utils import humanize_duration

log = logging.getLogger(__name__)

MIN_SPEED = 0.5
MAX_SPEED = 3.0
EARLY_EXIT = 1.0
END_MARGIN = 2.0

STATE_LOCK = threading.Lock()
Source = Callable[[], str]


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
        self.source: Source = lambda: ""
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
        start: float = 0.0,
    ) -> None:
        with self.lock:
            self._kill()
            self.title, self.duration, self.key = title, duration, key
            self.speed, self.source = clamp_speed(speed), source
            self._spawn(start)
        self.on_change()

    def _spawn(self, start: float, paused: bool = False) -> None:
        source = self.source()
        cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]
        if source.startswith("http"):
            cmd += ["-fflags", "+fastseek"]
        if start:
            cmd += ["-ss", f"{start:.2f}"]
        cmd += ["-af", f"atempo={self.speed}", "-i", source]
        env = {k: v for k, v in os.environ.items() if k.lower() != "http_proxy"}
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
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


def clamp_speed(speed: float) -> float:
    return round(max(MIN_SPEED, min(speed, MAX_SPEED)), 1)


def load_state(path: str) -> dict[str, Any]:
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path: str, **changes: Any) -> None:
    with STATE_LOCK:
        state = load_state(path) | changes
        tmp = f"{path}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w") as f:
                json.dump(state, f)
            os.replace(tmp, path)
        except OSError:
            log.exception("Can't save player state to %s", path)


def load_voice_speed(path: str, default: float) -> float:
    try:
        return clamp_speed(float(load_state(path)["voice_speed"]))
    except (ValueError, KeyError, TypeError):
        return clamp_speed(default)


def save_voice_speed(path: str, speed: float) -> None:
    save_state(path, voice_speed=speed)


def load_resume(path: str) -> dict[str, Any] | None:
    resume = load_state(path).get("resume")
    keys = {"chat_id": int, "msg_id": int, "position": (int, float)}
    if not isinstance(resume, dict):
        return None
    if not all(isinstance(resume.get(k), t) for k, t in keys.items()):
        return None
    if not 0 <= resume["position"] < float("inf"):
        return None
    return resume
