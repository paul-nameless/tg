"""
Every parameter (except for CONFIG_FILE) can be
overwritten by external config file
"""

import importlib.resources
import os
import platform
import runpy
import shutil

from tg import keymaps

_os_name = platform.system()
_darwin = "Darwin"
_linux = "Linux"


CONFIG_DIR = os.path.expanduser("~/.config/tg/")
CONFIG_FILE = os.path.join(CONFIG_DIR, "conf.py")
FILES_DIR = os.path.expanduser("~/.cache/tg/")
MAILCAP_FILE: str | None = None

LOG_LEVEL = "INFO"
LOG_PATH = os.path.expanduser("~/.local/share/tg/")

API_ID = 559815
API_HASH = "fd121358f59d764c57c55871aa0807ca"

PHONE: str | None = None
ENC_KEY = ""


def _bundled_tdlib_path() -> str | None:
    name = "libtdjson.dylib" if _os_name == _darwin else "libtdjson.so"
    path = importlib.resources.files("telegram").joinpath(f"lib/{name}")
    return str(path) if path.is_file() else None


TDLIB_PATH = os.environ.get("PYTHON_TELEGRAM_TDLIB_PATH") or _bundled_tdlib_path()

TDLIB_VERBOSITY = 0

MAX_DOWNLOAD_SIZE = "10MB"
CACHE_SIZE: str | None = "5GB"

# TODO: check platform
NOTIFY_CMD = "terminal-notifier -title {title} -subtitle {subtitle} -message {msg} -appIcon {icon_path}"

VIEW_TEXT_CMD = "less"
AVATAR_CMD: str | None = None
AVATAR_ROWS = 12
FZF = "fzf --layout=reverse"
BUTTON_FZF_OPTS = (
    "--layout=reverse --border=rounded --prompt='number or search, Enter › '"
)

if _os_name == _linux:
    # for more info see https://trac.ffmpeg.org/wiki/Capture/ALSA
    VOICE_RECORD_CMD = "ffmpeg -f alsa -i hw:0 -c:a libopus -b:a 32k {file_path}"
else:
    VOICE_RECORD_CMD = (
        "ffmpeg -f avfoundation -i ':default' -c:a libopus -b:a 32k {file_path}"
    )

# TODO: use mailcap instead of editor
LONG_MSG_CMD = "vim + -c 'startinsert' {file_path}"
EDITOR = os.environ.get("EDITOR", "vi")

if _os_name == _linux:
    DEFAULT_OPEN = "xdg-open {file_path}"
else:
    DEFAULT_OPEN = "open {file_path}"

if _os_name == _linux:
    if os.environ.get("WAYLAND_DISPLAY"):
        COPY_CMD = "wl-copy"
    else:
        COPY_CMD = "xclip -selection c"
else:
    COPY_CMD = "pbcopy"

CHAT_FLAGS: dict[str, str] = {}
MSG_KIND_GLYPHS: dict[str, str] = {}
MOUSE = True
BACKGROUND_AUDIO = True
VOICE_SPEED = 1.5
PLAYER_KEY = "."
PALETTE_KEY = ";"

MSG_FLAGS: dict[str, str] = {}

# Reshape and reorder Arabic/Persian text for terminals without BiDi support.
# Requires optional deps: pip install "tg[rtl]"
RTL_RESHAPE = False

ICON_PATH = os.path.join(os.path.dirname(__file__), "resources", "tg.png")


USERS_COLORS: tuple[int, ...] | None = None
MY_COLOR: int | None = 10
CHAT_TYPE_COLORS: dict[str, int] = {"group": 13, "channel": 11, "secret": 9, "bot": 14}


_file_pickers = {
    "yazi": "yazi --chooser-file={file_path}",
    "ranger": "ranger --choosefiles={file_path}",
    "nnn": "nnn -p {file_path}",
}
FILE_PICKER_CMD: str | None = next(
    (cmd for name, cmd in _file_pickers.items() if shutil.which(name)), None
)

DOWNLOAD_DIR = os.path.expanduser("~/Downloads/")

CHAT_LIST_IN_MSGS = True

CHAT_LIST_WIDTH = 25
MSG_SCROLL: str = "smooth"
UNREAD_LABEL: str = "Unread"
UNREAD_COLOR: int | None = None
OPEN_AT_UNREAD = False

CHAT_ROWS = 2

SELECTED_STYLE = "reverse"

MSG_MAX_LINES: int | None = 10
REACTION_BG: int | None = 238
REACTION_MINE_BG: int | None = 24

DATE_FORMAT = "%d.%m.%Y"
TODAY_LABEL = "Today"
SAVED_MESSAGES = "Saved Messages"
TERMINAL_TITLE: str | None = "tg"
TERMINAL_TITLE_UNREAD = "tg • {unread} • {last_event:.40}"
TERMINAL_TITLE_CMD: str | None = None

CLI_SEND = False
CLI_SEND_ALLOWLIST: list[int | str] = []
KEY_ALIASES: dict[str, str] = keymaps.RU
MSG_KEYS: dict[str, str] = {}
COMMANDS: list[dict] = []

HOOKS: list[dict] = []
HOOK_MSGS = 50
HOOK_NOTE_MAX_LINES = 12

if os.path.isfile(CONFIG_FILE):
    config_params = runpy.run_path(CONFIG_FILE)
    for param, value in config_params.items():
        if param.isupper():
            globals()[param] = value

if os.environ.get("TG_API_ID"):
    API_ID = int(os.environ["TG_API_ID"])
if os.environ.get("TG_API_HASH"):
    API_HASH = os.environ["TG_API_HASH"]


def ensure_phone() -> str:
    global PHONE
    if PHONE:
        return PHONE
    print("Enter your phone number in international format (including country code)")
    phone = input("phone> ").strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    PHONE = phone
    if not os.path.isfile(CONFIG_FILE):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w") as f:
            f.write(f"PHONE = '{phone}'\n")
    return phone
