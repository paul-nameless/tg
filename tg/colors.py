import curses

DEFAULT_FG = curses.COLOR_WHITE
DEFAULT_BG = curses.COLOR_BLACK
COLOR_PAIRS: dict[tuple[int, int], int] = {}
LIGHT: bool = False
CUBE_LEVELS = (0, 95, 135, 175, 215, 255)

# colors
black = curses.COLOR_BLACK
blue = curses.COLOR_BLUE
cyan = curses.COLOR_CYAN
green = curses.COLOR_GREEN
magenta = curses.COLOR_MAGENTA
red = curses.COLOR_RED
white = curses.COLOR_WHITE
yellow = curses.COLOR_YELLOW
default = -1

# modes
normal = curses.A_NORMAL
bold = curses.A_BOLD
blink = curses.A_BLINK
reverse = curses.A_REVERSE
underline = curses.A_UNDERLINE
invisible = curses.A_INVIS
dim = curses.A_DIM

STYLES = {
    "reverse": reverse,
    "bold": bold,
    "underline": underline,
    "dim": dim,
    "standout": curses.A_STANDOUT,
}


def _style_names(style: str) -> list[str]:
    return style.lower().replace(" ", "").split("+")


def parse_style(style: str) -> int:
    attr = 0
    for name in _style_names(style):
        if name.startswith("bg:"):
            continue
        if name not in STYLES:
            return reverse
        attr |= STYLES[name]
    return attr


def parse_bg(style: str) -> int | None:
    for name in _style_names(style):
        if name.startswith("bg:") and name[3:].isdigit():
            return int(name[3:])
    return None


def themed(color: int) -> int:
    """Background color for the current theme: dark greys and colors turn light"""
    if not LIGHT or color < 16:
        return color
    if color >= 232:
        return 255 - (color - 232) // 2 if color < 244 else color
    rgb = ((color - 16) // 36, (color - 16) // 6 % 6, (color - 16) % 6)
    if len(set(rgb)) == 1:
        return themed(min(255, 232 + max(0, CUBE_LEVELS[rgb[0]] - 3) // 10))
    if _luminance(rgb) > 128:
        return color
    rgb = tuple(c + 5 - max(rgb) for c in rgb)
    if _luminance(rgb) <= 128:
        rgb = tuple(c + (5 - c) // 2 for c in rgb)
    r, g, b = rgb
    return 16 + 36 * r + 6 * g + b


def _luminance(rgb: tuple[int, ...]) -> float:
    r, g, b = (CUBE_LEVELS[c] for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


LIGHT_FG = {
    1: 124,
    2: 22,
    3: 94,
    4: 25,
    5: 90,
    6: 24,
    8: 241,
    9: 160,
    10: 28,
    11: 130,
    12: 26,
    13: 127,
    14: 30,
}


def themed_fg(fg: int) -> int:
    """In a light theme white text uses the terminal's own text color
    and the pale basic colors turn into darker shades of the same hue"""
    if 8 <= fg < 16 and getattr(curses, "COLORS", 0) < 16:
        fg -= 8
    if not LIGHT:
        return fg
    if fg in (white, 15):
        return -1
    if getattr(curses, "COLORS", 0) < 256:
        return fg
    return LIGHT_FG.get(fg, fg)


def _init_pair(pair: int, fg: int, bg: int) -> bool:
    try:
        curses.init_pair(pair, themed_fg(fg), themed(bg))
    except (curses.error, ValueError):
        # If curses.use_default_colors() failed during the initialization
        # of curses, then using -1 as fg or bg will fail as well, which
        # we need to handle with fallback-defaults:
        fg = DEFAULT_FG if fg == -1 else fg
        bg = DEFAULT_BG if bg == -1 else bg
        try:
            curses.init_pair(pair, themed_fg(fg), themed(bg))
        except (curses.error, ValueError):
            return False
    return True


def get_color(fg: int, bg: int) -> int:
    """Returns the curses color pair for the given fg/bg combination."""

    key = (fg, bg)
    if key not in COLOR_PAIRS:
        size = len(COLOR_PAIRS)
        COLOR_PAIRS[key] = size if _init_pair(size, fg, bg) else 0
    return curses.color_pair(COLOR_PAIRS[key])


def set_light(light: bool) -> bool:
    """Switch the theme and recolor every pair in use; False if unchanged"""
    global LIGHT
    if light == LIGHT:
        return False
    LIGHT = light
    for (fg, bg), pair in COLOR_PAIRS.items():
        if pair:
            _init_pair(pair, fg, bg)
    return True
