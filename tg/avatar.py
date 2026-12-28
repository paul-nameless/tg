"""Draw a user's or chat's photo in the terminal above its info"""

import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import termios
from typing import Any

from tg import config
from tg.utils import wrap_spans

log = logging.getLogger(__name__)

ALT_SCREEN = "\x1b[?1049h"
MAIN_SCREEN = "\x1b[?1049l"
CLEAR = "\x1b[2J\x1b[H"
QUIT_KEYS = ("q", "Q", "\x1b", "")
MORE = " more: any key, q to close "
CLOSE = " any key to close "
# anything but a newline that a terminal could take for a command
CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def photo_file(photo: dict[str, Any] | None) -> dict[str, Any]:
    """The biggest file of a user's `profile_photo` or a chat's `photo`"""
    photo = photo or {}
    return photo.get("big") or photo.get("small") or {}


def image_rows(lines: int) -> int:
    """Screen rows for the photo: AVATAR_ROWS, at most half of the screen"""
    return max(min(config.AVATAR_ROWS, lines // 2), 0)


def split_text(text: str, cols: int, rows: int) -> tuple[list[str], list[str]]:
    """Screen rows of the lines that fit in `rows`, and the lines left over"""
    shown: list[str] = []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        wrapped = ["".join(t for t, _ in row) for row in wrap_spans([(line, 0)], cols)]
        if len(shown) + len(wrapped) > rows:
            return shown, lines[i:]
        shown += wrapped
    return shown, []


def read_key() -> str:
    """Wait for one key, without echo and without waiting for enter"""
    try:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
    except (termios.error, OSError, ValueError):
        return ""
    try:
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ICANON | termios.ECHO)
        new[6][termios.VMIN], new[6][termios.VTIME] = 1, 0
        termios.tcsetattr(fd, termios.TCSAFLUSH, new)
        key = os.read(fd, 16)
        termios.tcflush(fd, termios.TCIFLUSH)
        return key.decode(errors="replace")
    except (OSError, termios.error, KeyboardInterrupt):
        return ""
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except termios.error:
            pass


def show(file_path: str, text: str) -> str:
    """Draw the photo with the text that fits below it and wait for a key.
    Returns the text that is left for the pager, to be called while suspended"""
    size = shutil.get_terminal_size()
    rows = image_rows(size.lines)
    if rows < 1 or size.columns < 2 or not config.AVATAR_CMD:
        return text
    try:
        cmd = config.AVATAR_CMD.format(
            file_path=shlex.quote(file_path), cols=size.columns, rows=rows
        )
    except (KeyError, IndexError, ValueError):
        log.error("AVATAR_CMD has an unknown field: %s", config.AVATAR_CMD)
        return text
    text = CONTROL_RE.sub(" ", text)
    shown, rest = split_text(text, size.columns - 1, size.lines - rows - 1)
    hint = (MORE if rest else CLOSE)[: size.columns - 1]
    out = sys.stdout
    out.write(ALT_SCREEN + CLEAR)
    out.flush()
    try:
        proc = subprocess.run(cmd, shell=True, check=False)
        if proc.returncode:
            log.error("AVATAR_CMD failed with %s: %s", proc.returncode, cmd)
            input(f"\nCommand <{cmd}> failed: press <enter> to continue")
            return text
        out.write(f"\x1b[{rows + 1};1H" + "\r\n".join(shown))
        out.write(f"\x1b[{size.lines};1H\x1b[7m{hint}\x1b[m")
        out.flush()
        key = read_key()
    finally:
        out.write(CLEAR + MAIN_SCREEN)
        out.flush()
    return "" if key in QUIT_KEYS else "\n".join(rest)
