import base64
import curses
import hashlib
import logging
import mailcap
import math
import mimetypes
import os
import random
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import unicodedata
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from string import Formatter
from subprocess import CompletedProcess
from types import TracebackType
from typing import Any

from tg import config

log = logging.getLogger(__name__)


class TitleCmd:
    def __init__(self, cmd: str) -> None:
        self.cmd = cmd
        self.pending: str | None = None
        self.closed = False
        self.cond = threading.Condition()
        self.running = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def set(self, title: str) -> None:
        with self.cond:
            self.pending = title
            self.cond.notify()

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.pending = None
        with self.running:
            self._run("")

    def _loop(self) -> None:
        while True:
            with self.cond:
                while self.pending is None:
                    self.cond.wait()
                title, self.pending = self.pending, None
            with self.running:
                if not self.closed:
                    self._run(title)

    def _run(self, title: str) -> None:
        try:
            subprocess.run(
                ["/bin/sh", "-c", self.cmd, "tg", title],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            log.exception("TERMINAL_TITLE_CMD failed")


units = {"B": 1, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}

# RTL characters: Right-to-Left (R), Arabic Letter (AL), Arabic Number (AN)
_RTL_BIDIR_CATS = frozenset(("R", "AL", "AN"))


def _has_rtl(text: str) -> bool:
    return any(unicodedata.bidirectional(c) in _RTL_BIDIR_CATS for c in text)


@lru_cache(maxsize=1)
def _rtl_backend() -> Any | None:
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
    except ImportError:
        log.warning(
            "RTL_RESHAPE is enabled but arabic-reshaper/python-bidi are not "
            'installed; install them with: pip install "tg[rtl]"'
        )
        return None
    return lambda line: get_display(arabic_reshaper.reshape(line))


def reshape_rtl(text: str) -> str:
    """
    Reshape Arabic/Persian letters and reorder RTL runs into visual order
    for terminals that render strictly left-to-right.

    Off by default (RTL_RESHAPE = False): terminals with native BiDi support
    would reverse the text a second time. Lines without RTL characters are
    returned unchanged.
    """
    if not config.RTL_RESHAPE or not _has_rtl(text):
        return text
    backend = _rtl_backend()
    if backend is None:
        return text
    return "\n".join(
        backend(line) if _has_rtl(line) else line for line in text.split("\n")
    )


class LogWriter:
    def __init__(self, level: Any) -> None:
        self.level = level

    def write(self, message: str) -> None:
        if message != "\n":
            self.level(message)

    def flush(self) -> None:
        pass


def setup_log() -> None:
    os.makedirs(config.LOG_PATH, exist_ok=True)

    handlers = []

    for level, filename in (
        (config.LOG_LEVEL, "all.log"),
        (logging.ERROR, "error.log"),
    ):
        handler = RotatingFileHandler(
            os.path.join(config.LOG_PATH, filename),
            maxBytes=parse_size("10MB"),
            backupCount=1,
        )
        handler.setLevel(level)
        handlers.append(handler)

    logging.basicConfig(
        format="%(levelname)s [%(asctime)s] %(filename)s:%(lineno)s - %(funcName)s | %(message)s",
        handlers=handlers,
    )
    logging.getLogger().setLevel(config.LOG_LEVEL)
    for name in ("telegram.client", "telegram.utils", "telegram.worker"):
        logging.getLogger(name).setLevel(max(logging.INFO, logging.getLogger().level))
    logging.raiseExceptions = False
    sys.stderr = LogWriter(log.error)
    logging.captureWarnings(True)


def get_mime(file_path: str) -> str:
    mtype, _ = mimetypes.guess_type(file_path)
    if not mtype:
        return ""
    if mtype == "image/gif":
        return "animation"
    return mtype.split("/")[0]


def get_mailcap() -> dict:
    if config.MAILCAP_FILE:
        with open(config.MAILCAP_FILE) as f:
            return mailcap.readmailcapfile(f)  # ty: ignore[missing-attribute]
    return mailcap.getcaps()


UNSAFE_NAME = re.compile(r"[^\xa1-\U0010FFFF\w@+=:,./-]")


def mailcap_safe_path(file_path: str) -> str | None:
    if not UNSAFE_NAME.search(file_path):
        return file_path
    folder = os.path.join(config.FILES_DIR, "open")
    digest = hashlib.sha1(file_path.encode(errors="surrogateescape")).hexdigest()[:8]
    name = UNSAFE_NAME.sub("_", os.path.basename(file_path))
    link = os.path.join(folder, f"{digest}-{name}")
    if UNSAFE_NAME.search(link):
        return None
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.islink(link):
            os.remove(link)
        os.symlink(os.path.abspath(file_path), link)
    except OSError as error:
        log.warning("Can't link %s for mailcap: %s", file_path, error)
        return None
    return link


def get_file_handler(file_path: str) -> str:
    default = config.DEFAULT_OPEN.format(file_path=shlex.quote(file_path))
    mtype, _ = mimetypes.guess_type(file_path)
    safe_path = mailcap_safe_path(file_path) if mtype else None
    if not mtype or not safe_path:
        return default
    handler, _view = mailcap.findmatch(get_mailcap(), mtype, filename=safe_path)
    return handler or default


def parse_size(size: str) -> int:
    if size[-2].isalpha():
        number, unit = size[:-2], size[-2:]
    else:
        number, unit = size[:-1], size[-1:]
    return int(float(number) * units[unit])


def humanize_size(
    num: int,
    suffix: str = "B",
    suffixes: tuple[str, ...] = (
        "",
        "K",
        "M",
        "G",
        "T",
        "P",
        "E",
        "Z",
    ),
) -> str:
    magnitude = math.floor(math.log(num, 1024))
    val = num / math.pow(1024, magnitude)
    if magnitude > 7:
        return "{:.1f}{}{}".format(val, "Yi", suffix)
    return f"{val:3.1f}{suffixes[magnitude]}{suffix}"


def humanize_duration(seconds: int) -> str:
    dt = datetime.fromtimestamp(seconds, timezone.utc)
    fmt = "%-M:%S"
    if seconds >= 3600:
        fmt = "%-H:%M:%S"
    return dt.strftime(fmt)


def num(value: str, default: int | None = None) -> int | None:
    try:
        return int(value)
    except ValueError:
        return default


def _answer(resp: str) -> str:
    resp = resp.strip()
    if resp.lower() in ("y", "n"):
        return resp.lower()
    return config.KEY_ALIASES.get(resp, resp).lower()


def is_yes(resp: str) -> bool:
    return not resp or _answer(resp) in ("y", "yes")


def get_duration(file_path: str) -> int:
    cmd = ["ffprobe", "-v", "error", "-i", file_path, "-show_format"]
    stdout = subprocess.check_output(cmd, stderr=subprocess.PIPE).decode().splitlines()
    line = next((line for line in stdout if "duration" in line), None)
    if line:
        _, duration = line.split("=")
        log.info("duration: %s", duration)
        return int(float(duration))
    return 0


def get_video_resolution(file_path: str) -> tuple[int, int]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=width,height",
        "-of",
        "default=noprint_wrappers=1",
        file_path,
    ]
    lines = subprocess.check_output(cmd, stderr=subprocess.PIPE).decode().splitlines()
    info = {line.split("=")[0]: line.split("=")[1] for line in lines}
    return int(str(info.get("width"))), int(str(info.get("height")))


def get_waveform(file_path: str) -> str:
    # stub for now
    waveform = (random.randint(0, 255) for _ in range(100))
    packed = struct.pack("100B", *waveform)
    return base64.b64encode(packed).decode()


def notify(
    msg: str,
    subtitle: str = "",
    title: str = "tg",
    cmd: str = config.NOTIFY_CMD,
) -> None:
    if not cmd:
        return
    args = [
        arg.format(
            icon_path=config.ICON_PATH,
            title=title,
            subtitle=subtitle,
            msg=msg,
        )
        for arg in shlex.split(cmd)
    ]
    threading.Thread(target=run_quietly, args=(args, "NOTIFY_CMD"), daemon=True).start()


def run_quietly(
    args: str | list[str],
    name: str,
    text: str | None = None,
    shell: bool = False,
    detach: bool = True,
) -> None:
    try:
        with tempfile.TemporaryFile("w+", errors="replace") as err:
            proc = subprocess.run(
                args,
                input=text,
                stdin=None if text is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                text=True,
                shell=shell,
                start_new_session=detach,
                check=False,
            )
            if proc.returncode:
                err.seek(0)
                log.warning("%s failed: %s", name, err.read(2000).strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        log.warning("%s failed", name, exc_info=True)


def fill_title(fmt: str, **fields: Any) -> str:
    title, strip_next = "", False
    for literal, field, spec, _ in Formatter().parse(fmt):
        if strip_next:
            literal, strip_next = re.sub(r"^\W+", "", literal), False
        if field is None:
            title += literal
        elif value := fields.get(field):
            title += literal + format(value, spec or "")
        else:
            title += re.sub(r"\W+$", "", literal)
            strip_next = not title
    return title


EMOJI_CLUSTERS: bool = False
IMAGES: bool = False
CLUSTER_RE = re.compile(
    "[\U0001f1e6-\U0001f1ff]{2}"
    "|.(?:[\ufe0e\ufe0f\u20e3\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]"
    "|\u200d[\u2000-\U0010ffff])*",
    re.DOTALL,
)


def clusters(text: str) -> list[str]:
    return CLUSTER_RE.findall(text) if EMOJI_CLUSTERS else list(text)


def is_emoji_cluster(cluster: str) -> bool:
    return (
        EMOJI_CLUSTERS
        and len(cluster) > 1
        and "\ufe0e" not in cluster
        and (ord(cluster[0]) >= 0x2000 or cluster[0] in "©®" or "\u20e3" in cluster)
    )


def char_width(char: str) -> int:
    if is_emoji_cluster(char):
        return 2
    if len(char) > 1:
        return sum(char_width(c) for c in char)
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    if 0x1F3FB <= ord(char) <= 0x1F3FF:
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def string_len_dwc(string: str) -> int:
    """Returns string len including count for double width characters"""
    return sum(char_width(c) for c in clusters(string))


def is_light(osc_reply: bytes) -> bool | None:
    match = re.search(
        rb"\]11;rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", osc_reply
    )
    if not match:
        return None
    r, g, b = (int(h, 16) / (16 ** len(h) - 1) for h in match.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5


def draws_images(version_reply: bytes) -> bool:
    """Whether the terminal is one that draws kitty image placeholders"""
    match = re.search(rb"\x1bP>\|([^\x1b]*)", version_reply)
    name = match.group(1).lower() if match else b""
    if kitty := re.match(rb"kitty\((\d+)\.(\d+)", name):
        return (int(kitty.group(1)), int(kitty.group(2))) >= (0, 28)
    return b"kitty" in name or b"ghostty" in name


def probe_terminal() -> tuple[bool, bool | None, bool]:
    """Ask the terminal whether it draws emoji sequences in one 2-column cell,
    whether its background is light and whether it draws images"""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return False, None, False
    try:
        old = termios.tcgetattr(fd)
    except termios.error:
        os.close(fd)
        return False, None, False
    resp = b""
    try:
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ICANON | termios.ECHO)
        termios.tcsetattr(fd, termios.TCSANOW, new)
        query = "\x1b[>0q" if config.SHOW_IMAGES else ""
        query += "\x1b]11;?\x1b\\\r\u26a0\ufe0f\U0001f468\u200d\U0001f469\x1b[6n"
        os.write(fd, query.encode())
        while not re.search(rb"\x1b\[\d+;\d+R", resp):
            if not select.select([fd], [], [], 0.5)[0]:
                termios.tcflush(fd, termios.TCIFLUSH)
                return False, is_light(resp), draws_images(resp)
            chunk = os.read(fd, 64)
            if not chunk:
                return False, is_light(resp), draws_images(resp)
            resp += chunk
        match = re.search(rb"\x1b\[\d+;(\d+)R", resp)
        emoji = match is not None and int(match.group(1)) == 5
        return emoji, is_light(resp), draws_images(resp)
    except (OSError, termios.error):
        return False, is_light(resp), draws_images(resp)
    finally:
        try:
            os.write(fd, b"\r\x1b[2K")
        except OSError:
            pass
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except termios.error:
            pass
        os.close(fd)


def truncate_to_len(string: str, width: int) -> str:
    if string_len_dwc(string) <= width:
        return string

    cur_len = 0
    out_string = ""

    for char in clusters(string):
        char_len = char_width(char)
        if cur_len + char_len > width:
            break
        cur_len += char_len
        out_string += char
    return out_string


def entity_ranges(
    text: str, entities: list[dict[str, Any]]
) -> list[tuple[int, int, dict[str, Any]]]:
    """Convert TDLib entity offsets (UTF-16 code units) to python string indices"""
    positions = [
        i
        for i, char in enumerate(text)
        for _ in range(len(char.encode("utf-16-le")) // 2)
    ]
    positions.append(len(text))
    last = len(positions) - 1
    ranges = []
    for entity in entities:
        offset = entity.get("offset", 0)
        start = positions[min(offset, last)]
        end = positions[min(offset + entity.get("length", 0), last)]
        ranges.append((start, end, entity.get("type", {})))
    return ranges


def with_scheme(url: str) -> str:
    if re.match(r"(?i)((https?|ftp|tg|ton|tonsite)://|mailto:)", url):
        return url
    return f"https://{url}"


def entity_urls(text: str, entities: list[dict[str, Any]]) -> list[str]:
    urls = []
    for start, end, _type in entity_ranges(text, entities):
        kind = _type.get("@type")
        if kind == "textEntityTypeUrl":
            urls.append(text[start:end])
        elif kind == "textEntityTypeTextUrl" and _type.get("url"):
            urls.append(_type["url"])
        elif kind == "textEntityTypeEmailAddress":
            urls.append(f"mailto:{text[start:end]}")
    return urls


Span = tuple[str, int]


def _join_spans(chars: list[tuple[str, int]]) -> list[Span]:
    spans: list[Span] = []
    for char, style in chars:
        if spans and spans[-1][1] == style:
            spans[-1] = (spans[-1][0] + char, style)
        else:
            spans.append((char, style))
    return spans


def wrap_spans(spans: list[Span], width: int) -> list[list[Span]]:
    """Word-wrap one line of styled spans into rows of at most `width` columns"""
    width = max(width, 1)
    chars = [(char, style) for text, style in spans for char in clusters(text)]
    rows: list[list[tuple[str, int]]] = []
    row: list[tuple[str, int]] = []
    row_width = 0
    space = -1
    for char, style in chars:
        char_len = char_width(char)
        if row and row_width + char_len > width:
            if char == " ":
                rows.append(row)
                row, row_width, space = [], 0, -1
                continue
            if space >= 0:
                rows.append(row[:space])
                row = row[space + 1 :]
            else:
                rows.append(row)
                row = []
            row_width = sum(char_width(c) for c, _ in row)
            space = -1
            if row and row_width + char_len > width:
                rows.append(row)
                row, row_width = [], 0
        if char == " ":
            if not row and rows:
                continue
            if any(c != " " for c, _ in row):
                space = len(row)
        row.append((char, style))
        row_width += char_len
    rows.append(row)
    return [_join_spans(r) for r in rows]


def is_less(cmd: str) -> bool:
    path = shutil.which(cmd.split()[0]) if cmd.strip() else None
    return path is not None and os.path.basename(os.path.realpath(path)) == "less"


def copy_to_clipboard(text: str) -> None:
    run_quietly(config.COPY_CMD, "COPY_CMD", text=text, shell=True, detach=False)


SCREEN_LOCK = threading.RLock()
UNPROTECT = '\x1b[1"q\x1b[0"q'
MOUSE_ON = False


def write_terminal(text: str) -> None:
    with SCREEN_LOCK:
        sys.stdout.write(text)
        sys.stdout.flush()


OUTPUT_DEPTH = 0


@contextmanager
def whole_output() -> Generator[None, None, None]:
    """Ctrl-Z waits for the end of this output; call it under SCREEN_LOCK"""
    global OUTPUT_DEPTH
    OUTPUT_DEPTH += 1
    try:
        yield
    finally:
        OUTPUT_DEPTH -= 1


@contextmanager
def one_frame() -> Generator[None, None, None]:
    """Terminals with images draw what is written meanwhile at once (DEC mode 2026),
    so a picture never moves in parts"""
    if not IMAGES:
        yield
        return
    with whole_output():
        write_terminal("\x1b[?2026h")
        try:
            yield
        finally:
            write_terminal("\x1b[?2026l")


def show_cursor(on: bool) -> None:
    with SCREEN_LOCK:
        curses.curs_set(int(on))


def mouse(on: bool) -> bool:
    global MOUSE_ON
    was_on, MOUSE_ON = MOUSE_ON, on and config.MOUSE
    if config.MOUSE:
        write_terminal("\x1b[?1000h\x1b[?1006h" if on else "\x1b[?1006l\x1b[?1000l")
    return was_on


def theme_reports(on: bool) -> None:
    """Ask the terminal to report light/dark switches (DEC mode 2031)"""
    write_terminal("\x1b[?2031h" if on else "\x1b[?2031l")


def query_background() -> None:
    with SCREEN_LOCK:
        if not curses.isendwin():
            write_terminal("\x1b]11;?\x1b\\")


class suspend:
    # FIXME: can't explicitly set type "View" due to circular import
    def __init__(self, view: Any) -> None:
        self.view = view

    def call(self, cmd: str) -> CompletedProcess:
        return subprocess.run(cmd, shell=True, check=False)

    def run_with_input(self, cmd: str, text: str) -> None:
        proc = subprocess.run(cmd, text=True, input=text, shell=True, check=False)
        if proc.returncode:
            input(f"Command <{cmd}> failed: press <enter> to continue")

    def open_file(self, file_path: str, cmd: str | None = None) -> None:
        if cmd:
            cmd = cmd % shlex.quote(file_path)
        else:
            cmd = get_file_handler(file_path)

        proc = self.call(cmd)
        if proc.returncode:
            input(f"Command <{cmd}> failed: press <enter> to continue")

    def __enter__(self) -> "suspend":  # noqa: PYI034
        for view in (self.view.chats, self.view.msgs, self.view.status):
            view._refresh = view.win.noutrefresh
        with self.view.screen_lock:
            self.view.resize_handler = self.view.resize_stub
            curses.echo()
            curses.nocbreak()
            self.view.stdscr.keypad(False)
            curses.curs_set(1)
            theme_reports(False)
            if mouse(False):
                curses.flushinp()
            curses.endwin()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for view in (self.view.chats, self.view.msgs, self.view.status):
            view._refresh = view.win.refresh
        with self.view.screen_lock:
            self.view.resize_handler = self.view.resize
            curses.noecho()
            curses.cbreak()
            self.view.stdscr.keypad(True)
            curses.curs_set(0)
            curses.doupdate()
        self.view.draw_stamps()
        self.view.msgs.images.resend()
        mouse(True)
        theme_reports(True)
        self.view.on_scheme_change()
        title, self.view.title = self.view.title, ""
        if title:
            self.view.set_title(title)


def set_shorter_esc_delay(delay: int = 25) -> None:
    os.environ.setdefault("ESCDELAY", str(delay))


def pretty_ts(ts: int) -> str:
    now = datetime.now(timezone.utc)
    diff = now - datetime.fromtimestamp(ts, timezone.utc)
    second_diff = diff.seconds
    day_diff = diff.days

    if day_diff < 0:
        return ""

    if day_diff == 0:
        if second_diff < 10:
            return "just now"
        if second_diff < 60:
            return f"{second_diff} seconds ago"
        if second_diff < 120:
            return "a minute ago"
        if second_diff < 3600:
            return f"{int(second_diff / 60)} minutes ago"
        if second_diff < 7200:
            return "an hour ago"
        if second_diff < 86400:
            return f"{int(second_diff / 3600)} hours ago"
    if day_diff == 1:
        return "yesterday"
    if day_diff < 7:
        return f"{day_diff} days ago"
    if day_diff < 31:
        return f"{int(day_diff / 7)} weeks ago"
    if day_diff < 365:
        return f"{int(day_diff / 30)} months ago"
    return f"{int(day_diff / 365)} years ago"


NAME_COLOR = 12


@lru_cache(maxsize=256)
def get_color_by_str(user: str) -> int:
    palette = config.USERS_COLORS or (NAME_COLOR,)
    return palette[int(hashlib.sha1(user.encode()).hexdigest(), 16) % len(palette)]
