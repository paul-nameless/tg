from typing import Any

from tg.utils import humanize_size

GROUPS: list[tuple[str, int, tuple[str, ...]]] = [
    ("Videos", 33, ("fileTypeVideo", "fileTypeVideoStory", "fileTypeLivePhotoVideo")),
    ("Video msgs", 75, ("fileTypeVideoNote",)),
    ("Photos", 117, ("fileTypePhoto", "fileTypePhotoStory")),
    ("Music", 203, ("fileTypeAudio",)),
    ("Voice msgs", 170, ("fileTypeVoiceNote",)),
    ("Files", 71, ("fileTypeDocument",)),
    ("GIFs", 134, ("fileTypeAnimation",)),
    ("Stickers", 180, ("fileTypeSticker",)),
]
OTHER = ("Other", 245)
BAR_WIDTH = 20


def size_label(size: int) -> str:
    return humanize_size(size) if size > 0 else "0B"


def usage(stats: dict[str, Any]) -> list[tuple[str, int, list[str], int]]:
    by_type: dict[str, int] = {}
    for chat in stats.get("by_chat") or []:
        for item in chat.get("by_file_type") or []:
            name = item["file_type"]["@type"]
            by_type[name] = by_type.get(name, 0) + item["size"]
    rows = []
    known = set()
    for label, color, types in GROUPS:
        known.update(types)
        present = [t for t in types if by_type.get(t)]
        if present:
            rows.append((label, color, present, sum(by_type[t] for t in present)))
    rest = [t for t, size in by_type.items() if t not in known and size]
    if rest:
        rows.append((*OTHER, rest, sum(by_type[t] for t in rest)))
    return sorted(rows, key=lambda row: -row[3])


def usage_lines(rows: list[tuple[str, int, list[str], int]]) -> list[str]:
    total = sum(row[3] for row in rows) or 1
    lines = []
    for label, color, _, size in rows:
        filled = max(round(BAR_WIDTH * size / total), 1)
        bar = f"\x1b[38;5;{color}m{'█' * filled}\x1b[2m{'░' * (BAR_WIDTH - filled)}"
        lines.append(
            f"{label}\t{label:<11} {size_label(size):>8}  {bar}\x1b[0m"
            f"  {100 * size / total:4.1f}%"
        )
    return lines
