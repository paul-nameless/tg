import unicodedata
from collections.abc import Sequence

from tg.utils import CLUSTER_RE, string_len_dwc

EMOJI_RANGES = (
    (0x1F600, 0x1F650),
    (0x1F900, 0x1FB00),
    (0x1F300, 0x1F600),
    (0x1F650, 0x1F900),
    (0x2300, 0x2C00),
)
TEXT_EMOJIS = "❤☺☹☝✌✍☀☁☂☃☄☎☑☘☠☢☣☦☪☮☯☸♀♂♟♠♣♥♦♨♻♾⚒⚔⚕⚖⚗⚙⚛⚜⚠⚧⚰⚱✂✈✉✏✒✔✖✝✡✳✴❄❇❣➡"


def _wide(start: int, end: int) -> list[str]:
    return [
        chr(cp)
        for cp in range(start, end)
        if unicodedata.category(chr(cp)) == "So"
        and unicodedata.east_asian_width(chr(cp)) == "W"
    ]


def emojis() -> list[str]:
    faces, *rest = (_wide(start, end) for start, end in EMOJI_RANGES)
    texts = [f"{ch}\ufe0f" for ch in TEXT_EMOJIS]
    return [*faces, *texts, *(emoji for group in rest for emoji in group)]


def _bounds(text: str) -> list[int]:
    return [0, *(match.end() for match in CLUSTER_RE.finditer(text))]


def is_control(ch: str) -> bool:
    return unicodedata.category(ch) == "Cc"


def _is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


class Editor:
    def __init__(self, history: Sequence[str] = ()) -> None:
        self.text = ""
        self.pos = 0
        self.history = [" ".join(entry.split()) for entry in history if entry.strip()]
        self.hist_idx = len(self.history)
        self.stash = ""

    def _set(self, text: str, pos: int) -> None:
        self.text, self.pos = text, pos

    def insert(self, chunk: str) -> None:
        chunk = " ".join(chunk.replace("\t", " ").splitlines())
        chunk = "".join(c for c in chunk if not is_control(c))
        self._set(
            self.text[: self.pos] + chunk + self.text[self.pos :], self.pos + len(chunk)
        )

    def _prev_bound(self) -> int:
        return max((b for b in _bounds(self.text) if b < self.pos), default=0)

    def _next_bound(self) -> int:
        return min(
            (b for b in _bounds(self.text) if b > self.pos), default=len(self.text)
        )

    def left(self) -> None:
        self.pos = self._prev_bound()

    def right(self) -> None:
        self.pos = self._next_bound()

    def home(self) -> None:
        self.pos = 0

    def end(self) -> None:
        self.pos = len(self.text)

    def backspace(self) -> None:
        start = self._prev_bound()
        self._set(self.text[:start] + self.text[self.pos :], start)

    def delete(self) -> None:
        self._set(self.text[: self.pos] + self.text[self._next_bound() :], self.pos)

    def _word_left(self) -> int:
        pos = self.pos
        while pos > 0 and not _is_word(self.text[pos - 1]):
            pos -= 1
        while pos > 0 and _is_word(self.text[pos - 1]):
            pos -= 1
        return pos

    def _word_right(self) -> int:
        pos, size = self.pos, len(self.text)
        while pos < size and not _is_word(self.text[pos]):
            pos += 1
        while pos < size and _is_word(self.text[pos]):
            pos += 1
        return pos

    def word_left(self) -> None:
        self.pos = self._word_left()

    def word_right(self) -> None:
        self.pos = self._word_right()

    def kill_word(self) -> None:
        start = self.pos
        while start > 0 and self.text[start - 1].isspace():
            start -= 1
        while start > 0 and not self.text[start - 1].isspace():
            start -= 1
        self._set(self.text[:start] + self.text[self.pos :], start)

    def kill_word_forward(self) -> None:
        self._set(self.text[: self.pos] + self.text[self._word_right() :], self.pos)

    def kill_start(self) -> None:
        self._set(self.text[self.pos :], 0)

    def kill_end(self) -> None:
        self._set(self.text[: self.pos], self.pos)

    def up(self) -> None:
        self._history(-1)

    def down(self) -> None:
        self._history(1)

    def _history(self, delta: int) -> None:
        idx = self.hist_idx + delta
        if not 0 <= idx <= len(self.history):
            return
        if self.hist_idx == len(self.history):
            self.stash = self.text
        self.hist_idx = idx
        text = self.stash if idx == len(self.history) else self.history[idx]
        self._set(text, len(text))


def scroll_line(editor: Editor, prefix: str, width: int) -> tuple[str, int]:
    avail = max(1, width - 1 - string_len_dwc(prefix))
    clusters = CLUSTER_RE.findall(editor.text)
    start = sum(1 for bound in _bounds(editor.text)[1:] if bound <= editor.pos)
    used = 0
    while start and used + string_len_dwc(clusters[start - 1]) <= avail:
        start -= 1
        used += string_len_dwc(clusters[start])
    shown, size = "", 0
    for cluster in clusters[start:]:
        size += string_len_dwc(cluster)
        if size > avail:
            break
        shown += cluster
    return f"{prefix}{shown}", string_len_dwc(prefix) + used
