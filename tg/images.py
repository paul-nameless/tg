import base64
import curses
import fcntl
import logging
import math
import os
import shutil
import struct
import subprocess
import sys
import termios
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from queue import SimpleQueue
from typing import Any, NamedTuple

from tg import config, convert, utils
from tg.msg import MsgProxy
from tg.tdlib import Tdlib, result_update

log = logging.getLogger(__name__)

PLACEHOLDER = "\U0010eeee"
MARKS = (
    "\u0305\u030d\u030e\u0310\u0312\u033d\u033e\u033f\u0346\u034a\u034b\u034c"
    "\u0350\u0351\u0352\u0357\u035b\u0363\u0364\u0365\u0366\u0367\u0368\u0369"
    "\u036a\u036b\u036c\u036d\u036e\u036f\u0483\u0484\u0485\u0486\u0487\u0592"
    "\u0593\u0594\u0595\u0597\u0598\u0599\u059c\u059d\u059e\u059f\u05a0\u05a1"
    "\u05a8\u05a9\u05ab\u05ac\u05af\u05c4\u0610\u0611\u0612\u0613\u0614\u0615"
    "\u0616\u0617\u0657\u0658\u0659\u065a\u065b\u065d\u065e\u06d6\u06d7\u06d8"
    "\u06d9\u06da\u06db\u06dc\u06df\u06e0\u06e1\u06e2"
)
IDS = range(16, 56)
PROFILE_ID = 56
PROFILE_SIZE = 640
PROFILE_TIMEOUT = 1
LESS_ENV = (
    "LESSCHARSET=utf-8 LESSUTFCHARDEF=${LESSUTFCHARDEF:+$LESSUTFCHARDEF,}10EEEE:p"
)
TERMINAL_BYTES = 32 * 1024 * 1024
KEEP = 60
CELL = (10, 20)
COLS_PER_ROW = 4
SPARE_ROW = 0.25
CHUNK = 4096
PRIORITY = 24
TDLIB_TIMEOUT = 10
WORKERS = 3
MAX_TRIES = 3
THUMBNAILS = {
    "messageVideo": "video",
    "messageAnimation": "animation",
    "messageVideoNote": "video_note",
}
STILL_FORMATS = (
    "thumbnailFormatJpeg",
    "thumbnailFormatPng",
    "thumbnailFormatWebp",
    "stickerFormatWebp",
)

Size = tuple[int, int]


class Still(NamedTuple):
    file: dict[str, Any]
    width: int
    height: int
    is_round: bool = False


class Thumb(NamedTuple):
    data: bytes
    box: Size
    cell: Size

    @property
    def size(self) -> Size:
        return self.box[0] * self.cell[0], self.box[1] * self.cell[1]

    @property
    def memory(self) -> int:
        return self.size[0] * self.size[1] * 4


@dataclass
class Want:
    path: str
    box: Size
    cell: Size
    is_round: bool
    busy: bool = False
    failed: bool = False


@dataclass
class Slot:
    image_id: int
    memory: int
    thumb: Thumb | None = None
    lost: bool = False


def stills(msg: MsgProxy) -> list[Still]:
    """Pictures of the msg in every size TDLib has, smallest first"""
    content = msg["content"]
    kind = content["@type"]
    if content.get("has_spoiler") or content.get("is_secret"):
        return []
    found: list[tuple[Any, dict[str, Any]]] = []
    if kind == "messagePhoto":
        found = [(size.get("photo"), size) for size in content["photo"]["sizes"]]
    elif kind == "messageText":
        photo = link_photo(content)
        found = [(size.get("photo"), size) for size in photo.get("sizes", [])]
    elif kind == "messageSticker":
        sticker = content.get("sticker") or {}
        if (sticker.get("format") or {}).get("@type") in STILL_FORMATS:
            found = [(sticker.get("sticker"), sticker)]
    elif kind in THUMBNAILS:
        thumbnail = content[THUMBNAILS[kind]].get("thumbnail") or {}
        if (thumbnail.get("format") or {}).get("@type") in STILL_FORMATS:
            found = [(thumbnail.get("file"), thumbnail)]
    sizes = [
        Still(
            file,
            size.get("width", 0),
            size.get("height", 0),
            kind == "messageVideoNote",
        )
        for file, size in found
        if file
    ]
    return sorted(
        (still for still in sizes if still.width > 0 and still.height > 0),
        key=lambda still: still.width,
    )


def link_photo(content: dict[str, Any]) -> dict[str, Any]:
    """Picture of the page in the link preview, but not avatars of linked chats"""
    preview = (content.get("link_preview") or {}).get("type") or {}
    pictures = (preview.get(field) or {} for field in ("photo", "cover", "thumbnail"))
    return next((p for p in pictures if p.get("@type") == "photo"), {})


def fit(width: int, height: int, cols: int, rows: int, cell: Size) -> Size:
    """Cells the picture takes: its proportions are kept, it is never enlarged,
    but shrinks a little to not leave the last row almost empty"""
    scale = min(cols * cell[0] / width, rows * cell[1] / height, 1)
    rows = min(rows, max(1, math.ceil(height * scale / cell[1] - SPARE_ROW)))
    scale = min(scale, rows * cell[1] / height)
    return min(cols, max(1, math.ceil(width * scale / cell[0]))), rows


@lru_cache(maxsize=1024)
def cells(row: int, cols: int) -> str:
    return "".join(PLACEHOLDER + MARKS[row] + mark for mark in MARKS[:cols])


def transmit(image_id: int, thumb: Thumb) -> str:
    data = base64.b64encode(thumb.data).decode()
    (cols, rows), (width, height) = thumb.box, thumb.size
    keys = f"a=T,U=1,f=32,o=z,s={width},v={height},i={image_id},c={cols},r={rows},"
    out = []
    for start in range(0, len(data), CHUNK):
        more = int(start + CHUNK < len(data))
        out.append(f"\x1b_G{keys}q=2,m={more};{data[start : start + CHUNK]}\x1b\\")
        keys = ""
    return "".join(out)


def delete(image_id: int) -> str:
    return f"\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\"


def profile_rows(thumb: Thumb) -> str:
    cols, rows = thumb.box
    color = f"\x1b[38;5;{PROFILE_ID}m"
    return "".join(f"{color}{cells(row, cols)}\x1b[m\n" for row in range(rows))


@contextmanager
def profile_screen(thumb: Thumb) -> Generator[None, None, None]:
    """Screen of its own for a pager with this picture: kitty keeps pictures per
    screen and drops them when a program switches to the other one"""
    utils.write_terminal(f"\x1b[?1049h\x1b[2J\x1b[H{transmit(PROFILE_ID, thumb)}")
    try:
        yield
    finally:
        utils.write_terminal(f"{delete(PROFILE_ID)}\x1b[?1049l")


def cell_size() -> Size:
    try:
        size = fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, bytes(8))
    except (OSError, ValueError):
        return CELL
    rows, cols, width, height = struct.unpack("HHHH", size)
    if not rows or not cols or width < cols or height < rows:
        return CELL
    return width // cols, height // rows


def supported() -> bool:
    """Whether there is ffmpeg, and a terminal and curses that draw placeholders"""
    wanted = config.SHOW_IMAGES and config.IMAGE_ROWS
    if not wanted or not utils.IMAGES or curses.COLORS < 256:
        return False
    if not convert.available():
        log.info("No ffmpeg, pictures are not shown")
        return False
    try:
        pad = curses.newpad(1, 4)
        pad.addstr(0, 0, cells(0, 2))
        return pad.getyx() == (0, 2)
    except curses.error:
        return False


class Images:
    """Thumbnails of the open chat: downloads and converts them in the background
    and keeps the ones on screen in the terminal"""

    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.enabled = False
        self.on_ready: Callable[[], None] = lambda: None
        self.lock = threading.RLock()
        self.cell = CELL
        self.thumbs: OrderedDict[int, Thumb] = OrderedDict()
        self.wanted: dict[int, Want] = {}
        self.failures: Counter[int] = Counter()
        self.downloaded: dict[int, dict[str, Any]] = {}
        self.marked = False
        self.frame: set[int] = set()
        self.last_frame: set[int] = set()
        self.shown: set[int] = set()
        self.slots: OrderedDict[int, Slot] = OrderedDict()
        self.later: list[tuple[Slot, Thumb]] = []
        self.jobs: SimpleQueue[int] = SimpleQueue()
        self.workers: list[threading.Thread] = []
        self.converter = convert.Converter()

    def begin(self) -> None:
        """Start a new frame, dropping thumbnails that weren't used for long"""
        if not self.enabled:
            return
        with self.lock:
            self.cell = cell_size()
            while len(self.thumbs) > KEEP and next(iter(self.thumbs)) not in self.frame:
                self.thumbs.popitem(last=False)
            self.last_frame, self.frame = self.frame, set()
            self.shown = set()
            self.later = []

    def end(self) -> None:
        """Send again what the terminal may have lost, once the frame is drawn:
        if it still has the pictures, nothing blinks"""
        with self.lock:
            for slot, thumb in self.later:
                self._send(slot, thumb)
            self.later = []
            if self.marked:
                self.marked = False
                self.on_ready()

    def find(self, msg: MsgProxy, width: int, height: int) -> tuple[int, Size] | None:
        """File id and cells of the picture to draw in a pane of this size,
        None until it is ready"""
        if not self.enabled:
            return None
        rows = min(config.IMAGE_ROWS, height // 2, len(MARKS))
        cols = min(config.IMAGE_ROWS * COLS_PER_ROW, width * 3 // 4, len(MARKS))
        found = stills(msg)
        if not found or rows < 1 or cols < 1:
            return None
        with self.lock:
            for still in found:
                local = self.downloaded.get(still.file["id"])
                if local and not downloaded_path(still.file):
                    still.file["local"] = local
                    self.marked = True
            options = [s for s in found if self.failures[s.file["id"]] < MAX_TRIES]
            if options:
                still = self._pick(options, cols, rows)
                file_id = still.file["id"]
                box = fit(still.width, still.height, cols, rows, self.cell)
                self.frame.add(file_id)
                thumb = self.thumbs.get(file_id)
                if not thumb or (thumb.box, thumb.cell) != (box, self.cell):
                    self._want(still, box)
                found = [still, *found]
            for ready in found:
                file_id = ready.file["id"]
                thumb = self.thumbs.get(file_id)
                if thumb and thumb.box[0] <= width:
                    self.frame.add(file_id)
                    self.thumbs.move_to_end(file_id)
                    return file_id, thumb.box
            return None

    def profile(self, photo: dict[str, Any] | None) -> Thumb | None:
        """Photo of a user or chat, None if there is none or it takes too long"""
        size = shutil.get_terminal_size()
        rows = min(config.IMAGE_ROWS, size.lines // 2, len(MARKS))
        cols = min(size.columns * 3 // 4, len(MARKS))
        if not self.enabled or not photo or rows < 1 or cols < 1:
            return None
        cell = cell_size()
        thumb = Thumb(b"", fit(PROFILE_SIZE, PROFILE_SIZE, cols, rows, cell), cell)
        result = self.tg.download_file(photo["big"]["id"], PRIORITY, synchronous=True)
        try:
            result.wait(PROFILE_TIMEOUT)
            path = downloaded_path(result_update(result))
            data = self.converter.convert(path, *thumb.size, False, PROFILE_TIMEOUT)
        except (OSError, convert.ConvertError, subprocess.TimeoutExpired):
            log.warning("No profile photo", exc_info=True)
            return None
        return thumb._replace(data=data)

    def _pick(self, options: list[Still], cols: int, rows: int) -> Still:
        largest = options[-1]
        scale = min(
            cols * self.cell[0] / largest.width, rows * self.cell[1] / largest.height, 1
        )
        sharp = [s for s in options if s.width >= int(largest.width * scale)]
        for known in (self.thumbs, self.wanted):
            for still in sharp:
                if still.file["id"] in known:
                    return still
        return next((s for s in sharp if downloaded_path(s.file)), sharp[0])

    def _want(self, still: Still, box: Size) -> None:
        file_id = still.file["id"]
        if want := self.wanted.get(file_id):
            want.box, want.cell = box, self.cell
            return
        path = downloaded_path(still.file)
        self.wanted[file_id] = Want(path, box, self.cell, still.is_round)
        self.jobs.put(file_id)
        if len(self.workers) < WORKERS:
            worker = threading.Thread(target=self._work, daemon=True)
            self.workers.append(worker)
            worker.start()

    def on_file(self, file: dict[str, Any]) -> None:
        path = downloaded_path(file)
        with self.lock:
            if path:
                self.failures.pop(file["id"], None)
            else:
                self.downloaded.pop(file["id"], None)
            want = self.wanted.get(file["id"])
            if want is None:
                return
            if path:
                self.downloaded[file["id"]] = file["local"]
                want.path = path
                self.jobs.put(file["id"])
            elif not file["local"].get("is_downloading_active"):
                want.failed = True
                if not want.busy:
                    self._fail(file["id"])

    def _fail(self, file_id: int) -> None:
        """Stop trying until the msg is drawn again; after MAX_TRIES until Ctrl-L"""
        with self.lock:
            self.failures[file_id] += 1
            self.wanted.pop(file_id, None)
        self.on_ready()

    def _work(self) -> None:
        while True:
            file_id = self.jobs.get()
            try:
                self._make(file_id)
            except Exception:
                if self.converter.closed:
                    return
                log.warning("No thumbnail for file_id=%s", file_id, exc_info=True)
                self._fail(file_id)

    def _make(self, file_id: int) -> None:
        with self.lock:
            want = self.wanted.get(file_id)
            if want is None or want.busy:
                return
            if file_id not in self.frame and file_id not in self.last_frame:
                del self.wanted[file_id]
                return
            want.busy = True
            path = want.path
        if not os.path.isfile(path):
            path = self._download(file_id, want)
            if not path:
                return
        with self.lock:
            thumb = Thumb(b"", want.box, want.cell)
        data = self.converter.convert(path, *thumb.size, want.is_round)
        with self.lock:
            want.busy = False
            self.failures.pop(file_id, None)
            self.thumbs[file_id] = thumb._replace(data=data)
            self.thumbs.move_to_end(file_id)
            if (want.box, want.cell) == (thumb.box, thumb.cell):
                self.wanted.pop(file_id, None)
            else:
                want.path = path
                self.jobs.put(file_id)
        self.on_ready()

    def _download(self, file_id: int, want: Want) -> str:
        with self.lock:
            want.path, want.failed = "", False
            self.downloaded.pop(file_id, None)
        result = self.tg.download_file(file_id=file_id, priority=PRIORITY)
        try:
            result.wait(TDLIB_TIMEOUT)
        except TimeoutError:
            log.warning("TDLib didn't answer downloadFile for file_id=%s", file_id)
            self._fail(file_id)
            return ""
        file = result_update(result)
        if not file:
            raise OSError("TDLib can't download the file")
        with self.lock:
            if downloaded_path(file):
                self.downloaded[file_id] = file["local"]
            path = downloaded_path(file) or want.path
            want.busy = bool(path)
            if want.failed and not path:
                self._fail(file_id)
        return path

    def show(self, file_id: int) -> int:
        """Id of the picture in the terminal, which gets it if it isn't there yet;
        0 if it can't be shown"""
        with self.lock:
            thumb = self.thumbs.get(file_id)
            if thumb is None:
                return 0
            self.shown.add(file_id)
            slot = self.slots.get(file_id)
            if slot is None or slot.memory != thumb.memory:
                slot = self._take_slot(file_id, thumb)
            if slot is None:
                return 0
            self.slots.move_to_end(file_id)
            if slot.lost:
                self.later.append((slot, thumb))
            elif slot.thumb is not thumb:
                self._send(slot, thumb)
            return slot.image_id

    def _send(self, slot: Slot, thumb: Thumb) -> None:
        if slot.thumb is not thumb and self._write(transmit(slot.image_id, thumb)):
            slot.thumb, slot.lost = thumb, False

    def _write(self, text: str) -> bool:
        with utils.SCREEN_LOCK:
            if curses.isendwin():
                return False
            with utils.whole_output():
                utils.write_terminal(text)
            return True

    def _take_slot(self, file_id: int, thumb: Thumb) -> Slot | None:
        slot = self.slots.pop(file_id, None)
        used = thumb.memory + sum(s.memory for s in self.slots.values())
        for old in [f for f in self.slots if f not in self.shown]:
            if len(self.slots) < len(IDS) and used <= TERMINAL_BYTES:
                break
            used -= self.slots[old].memory
            self._write(delete(self.slots.pop(old).image_id))
        taken = {s.image_id for s in self.slots.values()}
        image_id = (
            slot.image_id if slot else next((i for i in IDS if i not in taken), 0)
        )
        if not image_id:
            return None
        self.slots[file_id] = Slot(image_id, thumb.memory)
        return self.slots[file_id]

    def resend(self) -> None:
        """Send the pictures on screen again: the terminal may have lost them"""
        if not self.enabled:
            return
        with self.lock:
            for slot in self.slots.values():
                slot.lost = slot.thumb is not None or slot.lost
                slot.thumb = None
        self.on_ready()

    def retry(self) -> None:
        with self.lock:
            self.failures.clear()

    def close(self) -> None:
        self.converter.close()
        with self.lock:
            for slot in self.slots.values():
                self._write(delete(slot.image_id))
            self.slots.clear()


def downloaded_path(file: dict[str, Any]) -> str:
    local = file.get("local") or {}
    return local.get("path", "") if local.get("is_downloading_completed") else ""
