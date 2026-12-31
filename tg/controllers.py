import atexit
import json
import logging
import os
import shlex
import subprocess
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime
from functools import partial, wraps
from queue import Empty, SimpleQueue
from tempfile import NamedTemporaryFile
from threading import Event, Thread, Timer
from types import FunctionType
from typing import Any, Protocol, TypeVar

from telegram.utils import AsyncResult

from tg import colors, commands, config, images, storage, views
from tg.buttons import Button, clean, msg_buttons, picker_rows
from tg.hooks import Hooks
from tg.input import Editor, emojis
from tg.models import Model
from tg.msg import MsgProxy
from tg.player import (
    END_MARGIN,
    Player,
    load_resume,
    load_voice_speed,
    save_state,
    save_voice_speed,
)
from tg.stream import Stream
from tg.tdlib import (
    ChatAction,
    ChatType,
    Tdlib,
    get_chat_type,
    is_group,
    result_update,
    send_error,
    username,
)
from tg.utils import (
    copy_to_clipboard,
    entity_urls,
    fill_title,
    get_duration,
    get_mime,
    get_video_resolution,
    get_waveform,
    humanize_duration,
    is_less,
    is_yes,
    notify,
    parse_size,
    query_background,
    suspend,
    with_scheme,
)
from tg.views import View, parse_content, reaction_label

log = logging.getLogger(__name__)

# start scrolling to next page when number of the msgs left is less than value.
# note, that setting high values could lead to situations when long msgs will
# be removed from the display in order to achive scroll threshold. this could
# cause blan areas on the msg display screen
MSGS_LEFT_SCROLL_THRESHOLD = 2
REPLY_MSG_PREFIX = "# >"
BUTTON_HEADER_LINES = 10
CALLBACK_TIMEOUT = 30
STALE_BUTTON_ERRORS = ("MESSAGE_ID_INVALID", "DATA_INVALID")


class HandlerType(Protocol):
    __name__: str

    def __call__(
        self, controller: "Controller", repeat_factor: int, /
    ) -> str | None: ...


FunT = TypeVar("FunT", bound=FunctionType)

PLAYABLE = ("voice", "audio")
STATUS_SECONDS = 3
HISTORY_SIZE = 50
INFO_MEMBERS = 50
EMOJI_KEYS = "esc:print-query,ctrl-c:print-query,enter:accept-or-print-query"
PLAYER_MENU = (
    "<Space> pause  n/p j/k next/prev  h/l seek  0-9 jump to 0-90%"
    "  -/+ speed  g go to  s stop"
)
SPEED_STEP = 0.1
SPEED_FILE = os.path.join(config.FILES_DIR, "player.json")
RESUME_MENU = "<Space> resume  g go to  s forget"
CACHE_CHECK_SECONDS = 60 * 60
MAX_SIZE = 2**53 - 1
STORAGE_TIMEOUT = 30
UNREAD_DELAY = 0.2
PIN_TIMEOUT = 30
PALETTE_SKIP = (
    "chat_commands",
    "msg_commands",
    "click",
)
HELP_KEY_NAMES = {" ": "<Space>", "^@": "<C-Space>", "^J": "<Enter>", "^[": "<Esc>"}

chat_handler: dict[str, HandlerType] = {}
msg_handler: dict[str, HandlerType] = {}
unbound_msg_commands: dict[str, HandlerType] = {}
unbound_chat_commands: dict[str, HandlerType] = {}


def key_hint(handlers: dict[str, HandlerType], prefix: str) -> str:
    return "  ".join(
        f"{key[len(prefix) :]} {fun.__name__.replace('_', ' ')}"
        for key, fun in handlers.items()
        if key.startswith(prefix) and key != prefix
    )


def bind(
    binding: dict[str, HandlerType],
    keys: list[str],
    repeat_factor: bool = False,
) -> Callable[[FunT], FunT]:
    """bind handlers to given keys"""

    def decorator(fun: FunT) -> FunT:
        @wraps(fun)
        def _no_repeat_factor(self: "Controller", _: int) -> str | None:
            return fun(self)

        for key in keys:
            assert key not in binding, f"Key {key} already binded to {binding[key]}"
            binding[key] = fun if repeat_factor else _no_repeat_factor

        return fun

    return decorator


def command(commands: dict[str, HandlerType]) -> Callable[[FunT], FunT]:
    """register a handler without a key: it is in the palette and MSG_KEYS"""

    def decorator(fun: FunT) -> FunT:
        @wraps(fun)
        def _no_repeat_factor(self: "Controller", _: int) -> str | None:
            return fun(self)

        commands[fun.__name__] = _no_repeat_factor
        return fun

    return decorator


class Controller:
    last_event: tuple[int, int, bool, str] | None = None
    last_pin: tuple[int, int] | None = None

    def __init__(self, model: Model, view: View, tg: Tdlib) -> None:
        self.model = model
        self.view = view
        self.queue: SimpleQueue = SimpleQueue()
        self.is_running = True
        self.tg = tg
        self.chat_size = 0.5
        self.chat_list_in_msgs = config.CHAT_LIST_IN_MSGS
        model.on_msgs_loaded = self.render_msgs
        view.msgs.images.on_ready = self.render_msgs
        self.seen_reactions: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self.player = Player(on_change=self.on_player_change)
        self.voice_speed = load_voice_speed(SPEED_FILE, config.VOICE_SPEED)
        self.resume: dict[str, Any] | None = load_resume(SPEED_FILE)
        self.loading_saved = False
        self.unread_loading: set[int] = set()
        self.unread_report: set[int] = set()
        self.mentions: dict[str, int] = {}
        atexit.register(self.remember)
        self.player.on_end = self.auto_next
        self.player.on_error = lambda title: self.present_error(f"Can't play {title}")
        self.stream = Stream(tg)
        self.stream.on_error = self.stream_failed
        self.stream.keep = lambda file_id: file_id not in model.streamed
        self.playing_kind: str | None = None
        self.status_until = 0.0
        self.held_error = ""
        self.shown_error = ""
        self.cache_checked = float("-inf")
        self.menu_open = False
        self.ticker: Thread | None = None
        self.hooks = Hooks(model, self.download, self.render_msgs)
        view.on_scheme_change = self.recheck_background
        view.on_background = self.set_background
        view.status.on_close = lambda: self.queue.put(self._show_held_error)

    def msgs_chat_size(self) -> float:
        if not self.chat_list_in_msgs:
            return 0
        width = config.CHAT_LIST_WIDTH
        if not isinstance(width, (int, float)):
            log.warning("CHAT_LIST_WIDTH must be a number, got %r", width)
            width = 25
        return min(max(width, 0), 80) / 100

    @bind(msg_handler, ["z"])
    def toggle_chat_list(self) -> None:
        """Show or hide the chat list"""
        self.chat_list_in_msgs = not self.chat_list_in_msgs
        self.chat_size = self.msgs_chat_size()
        self.resize()

    @bind(msg_handler, ["c"])
    def show_chat_info(self) -> None:
        """Show chat information"""
        chat = self.model.chats.chats[self.model.current_chat]
        info = self.model.get_chat_info(chat)
        text = "\n".join(f"{k}: {v}" for k, v in info.items() if v)
        if members := self.members(chat, INFO_MEMBERS):
            text += "\nMembers:\n" + "\n".join(
                f"  {name} {handle}".rstrip() for _, name, handle in members
            )
        self.show_info(text, chat["id"])

    def show_info(self, text: str, sender_id: int) -> None:
        cmd = config.VIEW_TEXT_CMD
        thumb = None
        if self.view.msgs.images.enabled and is_less(cmd):
            photo = self.model.profile_photo(sender_id)
            thumb = self.view.msgs.images.profile(photo)
        with suspend(self.view) as s:
            if not thumb:
                s.run_with_input(cmd, text)
                return
            lines = (views.CONTROL_RE.sub(" ", line) for line in text.split("\n"))
            text = images.profile_rows(thumb) + "\n".join(lines)
            less, *options = cmd.split(maxsplit=1)
            cmd = " ".join([images.LESS_ENV, less, "-RX", *options])
            with images.profile_screen(thumb):
                s.run_with_input(cmd, text)

    @bind(msg_handler, ["u"])
    def show_user_info(self) -> None:
        """Show user profile"""
        msg = MsgProxy(self.model.current_msg)
        user_id = msg.sender_id
        info = self.model.get_user_info(user_id)
        text = "\n".join(f"{k}: {v}" for k, v in info.items() if v)
        self.show_info(text, user_id)

    @bind(msg_handler, ["O"])
    def save_file_in_folder(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        msg_ids = self.model.selected[chat_id]
        if not msg_ids:
            msg = self.model.current_msg
            msg_ids = [msg["id"]]
        else:
            self.discard_selected_msgs()
        if self.model.copy_files(chat_id, msg_ids, config.DOWNLOAD_DIR):
            self.present_info(f"Copied files to {config.DOWNLOAD_DIR}")

    @bind(msg_handler, ["o"])
    def open_url(self) -> None:
        msg = MsgProxy(self.model.current_msg)
        content = msg["content"]
        formatted = content.get("text") if msg.is_text else content.get("caption")
        if not formatted:
            return self.present_error("Does not contain urls")
        urls = entity_urls(formatted["text"], formatted.get("entities", []))
        if not urls:
            return self.present_error("No url to open")
        urls = list(dict.fromkeys(with_scheme(url) for url in urls))
        cmd = (
            f"{config.FZF} --delimiter='\t' --with-nth=2 --tiebreak=index"
            " --no-sort --prompt='open › '"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write("\n".join(f"{i}\t{clean(url)}" for i, url in enumerate(urls)))
            src.flush()
            with suspend(self.view) as s:
                picked, code = "0", 0
                if len(urls) > 1:
                    code = s.call(f"{cmd} < {src.name} > {out.name}").returncode
                    picked = out.read().split("\t")[0].strip()
                if picked.isdigit() and int(picked) < len(urls):
                    url = shlex.quote(urls[int(picked)])
                    s.call(config.DEFAULT_OPEN.format(file_path=url))
        if code not in (0, 1, 130):
            self.present_error(f"Url picker failed ({code}), check FZF")

    @staticmethod
    def help_rows(bindings: dict[str, HandlerType]) -> list[tuple[str, str, str]]:
        groups: dict[str, list[str]] = {}
        docs: dict[str, str] = {}
        for key, fun in bindings.items():
            groups.setdefault(fun.__name__, []).append(HELP_KEY_NAMES.get(key, key))
            docs[fun.__name__] = fun.__doc__ or ""
        return sorted(
            ((", ".join(keys), name, docs[name]) for name, keys in groups.items()),
            key=lambda row: row[0],
        )

    def chat_commands(self) -> str | None:
        """Pick a chat command in fzf and run it"""
        return self.run_command(chat_handler, "chat")

    def msg_commands(self) -> str | None:
        """Pick a msg command in fzf and run it"""
        return self.run_command(msg_handler, "msg")

    def run_command(self, bindings: dict[str, HandlerType], prompt: str) -> str | None:
        funs = {fun.__name__: fun for fun in bindings.values()}
        rows = [
            (keys, name, doc)
            for keys, name, doc in self.help_rows(bindings)
            if name not in PALETTE_SKIP
        ]
        unbound = unbound_msg_commands if bindings is msg_handler else None
        unbound = unbound_chat_commands if bindings is chat_handler else unbound
        if unbound is not None:
            extra = {n: f for n, f in unbound.items() if n not in funs}
            rows += [("", name, fun.__doc__ or "") for name, fun in extra.items()]
            funs.update(extra)
        rows.sort(key=lambda row: row[1])
        name_width = max(len(name) for _, name, _ in rows)
        keys_width = max(len(keys) for keys, _, _ in rows)
        lines = "\n".join(
            f"{name}\t{name.replace('_', ' '):<{name_width}}  "
            f"\x1b[33m{keys:<{keys_width}}\x1b[0m  \x1b[2m{doc}\x1b[0m"
            for keys, name, doc in rows
        )
        cmd = (
            f"{config.FZF} --ansi --delimiter='\t' --with-nth=2 --tiebreak=begin"
            f" --prompt='{prompt} › '"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write(lines)
            src.flush()
            with suspend(self.view) as s:
                s.call(f"{cmd} < {src.name} > {out.name}")
            picked = out.read().split("\t")[0].strip()
        if fun := funs.get(picked):
            return fun(self, 1)
        return None

    @command(unbound_chat_commands)
    @command(unbound_msg_commands)
    def storage_usage(self) -> None:
        """Show what the cache holds by type, pick one to clear it"""
        result = self.tg.get_storage_statistics()
        try:
            result.wait(timeout=STORAGE_TIMEOUT)
        except TimeoutError:
            return self.present_error("Cache usage took too long")
        stats = result_update(result)
        if not stats:
            return self.present_error("Can't read cache usage")
        rows = storage.usage(stats)
        total = storage.size_label(stats.get("size", 0))
        size_limit = cache_limit()
        limit = f" of {storage.size_label(size_limit)} max" if size_limit else ""
        lines = storage.usage_lines(rows)
        lines.append(f"all\t\x1b[1mClear entire cache\x1b[0m  {total}")
        cmd = (
            f"{config.FZF} --ansi --delimiter='\t' --with-nth=2.. --no-sort"
            f" --header='Cache {total}{limit} · enter clears' --prompt='storage › '"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write("\n".join(lines))
            src.flush()
            with suspend(self.view) as s:
                s.call(f"{cmd} < {src.name} > {out.name}")
            picked = out.read().split("\t")[0].strip()
        label, types, size = "entire cache", [t for r in rows for t in r[2]], total
        for name, _, row_types, row_size in rows:
            if name == picked:
                label, types, size = name, row_types, storage.size_label(row_size)
        if picked != "all" and label == "entire cache" or not types:
            return None
        resp = self.view.status.get_input(f"Clear {label} ({size})?[y/N]")
        if not resp or not is_yes(resp):
            return self.present_info("Cache kept")
        self.tg.optimize_storage(0, ttl=0, count=0, immunity_delay=0, file_types=types)
        return self.present_info(f"Clearing {label}…")

    def limit_cache(self) -> None:
        now = time.monotonic()
        if now - self.cache_checked < CACHE_CHECK_SECONDS:
            return
        self.cache_checked = now
        if size := cache_limit():
            self.tg.optimize_storage(size)

    @bind(chat_handler, ["q"])
    @bind(msg_handler, ["q"])
    def quit(self) -> str:
        return "QUIT"

    @bind(msg_handler, ["h", "<Left>"])
    def back(self) -> str:
        return "BACK"

    @bind(msg_handler, ["m"])
    def jump_to_reply_msg(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        msg = MsgProxy(self.model.current_msg)
        if not msg.reply_msg_id:
            return self.present_error("This msg does not reply")
        if not self.model.msgs.jump_to_msg_by_id(chat_id, msg.reply_msg_id):
            return self.present_error(
                "Can't jump to reply msg: it's not preloaded or deleted"
            )
        return self.render_msgs()

    @command(unbound_msg_commands)
    def forward_msgs(self) -> None:
        """Forward (paste) yanked msgs to this chat"""
        if not self.model.forward_msgs():
            self.present_error("Can't forward msg(s)")
            return
        self.present_info("Forwarded msg(s)")

    @bind(msg_handler, ["F"])
    def forward_to_chat(self) -> None:
        """Forward selected msgs (or the current one) to a chat picked in fzf"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        msg_ids = sorted(self.model.selected[chat_id]) or [self.model.current_msg_id]
        if not all(
            self.model.msg_properties(chat_id, msg_id).get("can_be_forwarded")
            for msg_id in msg_ids
        ):
            return self.present_error("Can't forward msg(s)")
        to_chat_id = self.pick_chat("forward to › ")
        if to_chat_id is None:
            return
        result = self.tg.forward_messages(to_chat_id, chat_id, msg_ids)
        result.wait()
        if result.error:
            error = (result.error_info or {}).get("message", "")
            return self.present_error(f"Can't forward msg(s): {error}")
        self.model.selected[chat_id] = []
        self.render_msgs()
        title = self.model.chats.title_of(to_chat_id)
        self.present_info(f"Forwarded {len(msg_ids)} msg(s) to {title}")

    @bind(msg_handler, ["P"])
    def jump_to_pinned_msg(self) -> None:
        """Jump to a pinned msg, pick one in fzf when there are several"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return None
        pins = self.model.fetch_pins(chat_id)
        if pins is None:
            return self.present_error("Pinned msgs didn't load, try again")
        if not pins:
            return self.present_info("No pinned msg")
        pin = pins[0] if len(pins) == 1 else self.pick_pin(pins)
        if pin is None:
            return None
        self.present_info("Loading pinned msg…")
        label = f"Pinned msg {pins.index(pin) + 1}/{len(pins)}"
        Thread(
            target=self._jump_to_pin, args=(chat_id, pin["id"], label), daemon=True
        ).start()
        return None

    @bind(msg_handler, ["p"])
    def next_pinned_msg(self) -> None:
        """Jump to the newest pinned msg, then to older ones on each run"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return None
        pins = self.model.fetch_pins(chat_id)
        if pins is None:
            return self.present_error("Pinned msgs didn't load, try again")
        if not pins:
            return self.present_info("No pinned msg")
        ids = [pin["id"] for pin in pins]
        last_chat, last_id = self.last_pin or (0, 0)
        index = 0
        if last_chat == chat_id and last_id in ids:
            index = (ids.index(last_id) + 1) % len(ids)
        label = f"Pinned msg {index + 1}/{len(ids)}"
        Thread(
            target=self._jump_to_pin, args=(chat_id, ids[index], label), daemon=True
        ).start()
        return None

    @command(unbound_msg_commands)
    def pin_msg(self) -> None:
        """Pin the msg for everyone in the chat, or unpin it when it's pinned"""
        self._toggle_pin_msg(only_for_self=False)

    @command(unbound_msg_commands)
    def pin_msg_for_me(self) -> None:
        """Pin the msg only for you (private chats only)"""
        self._toggle_pin_msg(only_for_self=True)

    def _toggle_pin_msg(self, only_for_self: bool) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        msg = self.model.current_msg
        if not chat_id or not msg:
            return
        unpin = bool(msg.get("is_pinned"))
        if unpin and only_for_self:
            return self.present_info("Already pinned, unpin it with pin msg")
        Thread(
            target=self._pin_msg,
            args=(chat_id, msg["id"], unpin, only_for_self),
            daemon=True,
        ).start()

    def _pin_msg(
        self, chat_id: int, msg_id: int, unpin: bool, only_for_self: bool
    ) -> None:
        action = "unpin" if unpin else "pin"
        if unpin:
            result = self.tg.unpin_chat_message(chat_id, msg_id)
        else:
            result = self.tg.pin_chat_message(chat_id, msg_id, only_for_self)
        try:
            result.wait(timeout=PIN_TIMEOUT)
        except TimeoutError:
            return self.present_error(f"Can't {action} msg: no answer")
        if result.error:
            error = (result.error_info or {}).get("message", "")
            return self.present_error(f"Can't {action} msg: {error}")
        if unpin:
            return self.present_info("Unpinned msg")
        self.present_info("Pinned msg for you" if only_for_self else "Pinned msg")

    @command(unbound_msg_commands)
    def toggle_msg_scroll(self) -> None:
        """Switch msgs scrolling between smooth and centered"""
        config.MSG_SCROLL = "smooth" if config.MSG_SCROLL == "center" else "center"
        self.present_info(f"Scroll: {config.MSG_SCROLL}")
        self.render_msgs()

    def run_custom(self, spec: dict[str, Any]) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        chat = self.chat_by_id(chat_id) if chat_id else None
        data = commands.payload(self.model, chat) if chat else None
        if data is None:
            return self.present_error("No msg to run the command on")
        stdin = json.dumps(data)
        env = commands.env(data)
        if spec.get("background", True) is not False:
            self.present_info(f"Running {spec['name']}…")
            Thread(
                target=self._run_custom, args=(spec, stdin, env, data), daemon=True
            ).start()
            return None
        with NamedTemporaryFile("w", suffix=".json") as f, suspend(self.view) as s:
            f.write(stdin)
            f.flush()
            run_env = {**env, "TG_JSON": f.name}
            proc = subprocess.run(spec["cmd"], shell=True, env=run_env, check=False)
            if proc.returncode:
                s.call("printf 'Press Enter to go back to tg'; read _")
        return None

    def _run_custom(
        self, spec: dict[str, Any], stdin: str, env: dict[str, str], data: dict
    ) -> None:
        name = spec["name"]
        try:
            code, out, err = commands.run(spec, stdin, env)
        except subprocess.TimeoutExpired:
            return self.present_error(f"{name} timed out")
        except (OSError, ValueError) as error:
            return self.present_error(f"{name} failed: {error}")
        notes = []
        for line in out.split("\n"):
            if not (action := commands.parse_action(line)):
                continue
            kind, msg_id, text = action
            if kind == "note":
                notes.append((msg_id or data["msg"]["id"], text))
            elif kind == "error":
                self.present_error(text)
            else:
                self.present_info(text)
        if notes:
            self.hooks.add_notes(data["chat"]["id"], notes)
        if code:
            reason = [commands.clean(x) for x in err.split("\n") if commands.clean(x)]
            return self.present_error(
                f"{name} failed: {(reason or [f'exit {code}'])[-1]}"
            )
        if not out.strip():
            self.present_info(f"{name} done")
        return None

    def pick_pin(self, pins: list[dict[str, Any]]) -> dict[str, Any] | None:
        chat = self.model.chats.chats[self.model.current_chat]
        rows = []
        for i, pin in enumerate(pins):
            msg = MsgProxy(pin)
            sender = self.sender_label(chat, pin["sender_id"]) or "You"
            date = f"{msg.date:%d.%m.%Y}"
            text = " ".join(parse_content(msg, self.model.users).split())
            rows.append(f"{i}\t{date}  {clean(sender)}: {clean(text)}")
        cmd = (
            f"{config.FZF} --delimiter='\t' --with-nth=2 --tiebreak=index"
            " --no-sort --prompt='pinned › '"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write("\n".join(rows))
            src.flush()
            with suspend(self.view) as s:
                s.call(f"{cmd} < {src.name} > {out.name}")
            picked = out.read().split("\t")[0].strip()
        return pins[int(picked)] if picked.isdigit() else None

    def _jump_to_pin(self, chat_id: int, msg_id: int, label: str) -> None:
        if chat_id != self.model.current_chat_id:
            return None
        if not self.model.jump_to_msg(chat_id, msg_id):
            if chat_id != self.model.current_chat_id:
                return None
            if self.model.is_playing(chat_id):
                return self.present_error("Stop the player to jump to the pinned msg")
            return self.present_error("Can't load the pinned msg")
        self.last_pin = (chat_id, msg_id)
        self.present_info(label)
        return self.render_msgs()

    @bind(msg_handler, ["y"])
    def yank_msgs(self) -> None:
        """Copy msgs to clipboard and internal buffer to forward"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        msg_ids = self.model.selected[chat_id]
        if not msg_ids:
            msg = self.model.current_msg
            msg_ids = [msg["id"]]
        self.model.copied_msgs = (chat_id, msg_ids)
        self.discard_selected_msgs()
        self.model.copy_msgs_text()
        self.present_info(f"Copied {len(msg_ids)} msg(s)")

    def _toggle_select_msg(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        msg = MsgProxy(self.model.current_msg)

        if msg.msg_id in self.model.selected[chat_id]:
            self.model.selected[chat_id].remove(msg.msg_id)
        else:
            self.model.selected[chat_id].append(msg.msg_id)

    @bind(msg_handler, [" "])
    def toggle_select_msg_down(self) -> None:
        """Select and jump to next msg with <space>"""
        self._toggle_select_msg()
        self.model.next_msg()
        self.render_msgs()

    @bind(msg_handler, ["^@"])
    def toggle_select_msg_up(self) -> None:
        """Select and jump to previous msg with ctrl+<space>"""
        self._toggle_select_msg()
        self.model.prev_msg()
        self.render_msgs()

    @bind(msg_handler, ["^G", "^["])
    def discard_selected_msgs(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        self.model.selected[chat_id] = []
        self.render_msgs()
        self.present_info("Discarded selected messages")

    @bind(msg_handler, ["G"])
    def bottom_msg(self) -> None:
        if self.model.jump_bottom():
            self.render_msgs()

    @bind(msg_handler, ["j", "<Down>", "^N"], repeat_factor=True)
    def next_msg(self, repeat_factor: int = 1) -> None:
        if self.model.next_msg(repeat_factor):
            self.render_msgs()

    @bind(msg_handler, ["J"])
    def jump_10_msgs_down(self) -> None:
        self.next_msg(10)

    @bind(msg_handler, ["k", "<Up>", "^P"], repeat_factor=True)
    def prev_msg(self, repeat_factor: int = 1) -> None:
        self.model.prev_msg(repeat_factor)
        self.render_msgs()

    @bind(msg_handler, ["K"])
    def jump_10_msgs_up(self) -> None:
        self.prev_msg(10)

    @bind(msg_handler, ["r"])
    def reply_message(self) -> None:
        if not self.can_send_msg():
            self.present_info("Can't send msg in this chat")
            return
        chat_id = self.model.current_chat_id
        if chat_id is None:
            return
        reply_to_msg = self.model.current_msg_id
        if msg := self.type_msg(chat_id):
            self.model.view_all_msgs()
            result = self.tg.reply_message(chat_id, reply_to_msg, msg, self.mentions)
            self.present_sent(send_error(result), "Message reply sent")
        else:
            self.present_info("Message reply wasn't sent")

    @bind(msg_handler, ["R"])
    def reply_with_long_message(self) -> None:
        if not self.can_send_msg():
            self.present_info("Can't send msg in this chat")
            return
        chat_id = self.model.current_chat_id
        if chat_id is None:
            return
        reply_to_msg = self.model.current_msg_id
        msg = MsgProxy(self.model.current_msg)
        with NamedTemporaryFile("w+", suffix=".txt") as f, suspend(self.view) as s:
            f.write(insert_replied_msg(msg))
            f.seek(0)
            s.call(config.LONG_MSG_CMD.format(file_path=shlex.quote(f.name)))
            # Use a different variable name to avoid overwriting the NamedTemporaryFile
            with open(f.name) as input_file:
                if replied_msg := strip_replied_msg(input_file.read().strip()):
                    self.model.view_all_msgs()
                    result = self.tg.reply_message(chat_id, reply_to_msg, replied_msg)
                    self.present_sent(send_error(result))
                else:
                    self.present_info("Message wasn't sent")

    @bind(msg_handler, ["a"])
    def append_msgs(self) -> None:
        """Type messages one after another, Esc or empty Enter to stop"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not self.can_send_msg() or chat_id is None:
            self.present_info("Can't send msg in this chat")
            return
        sent = 0
        while msg := self.type_msg(chat_id, "» "):
            if error := self.model.send_message(msg, self.mentions):
                return self.present_sent(error)
            sent += 1
        self.present_info(f"Sent {sent} message(s)" if sent else "Message wasn't sent")

    @bind(msg_handler, ["i"])
    def write_short_msg(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not self.can_send_msg() or chat_id is None:
            self.present_info("Can't send msg in this chat")
            return
        if msg := self.type_msg(chat_id):
            self.present_sent(self.model.send_message(msg, self.mentions))
        else:
            self.present_info("Message wasn't sent")

    def present_sent(self, error: str, done: str = "Message sent") -> None:
        if error:
            return self.present_error(f"Message wasn't sent: {error}")
        self.present_info(done)

    def type_msg(self, chat_id: int, prefix: str = "❯ ") -> str | None:
        self.tg.send_chat_action(chat_id, ChatAction.chatActionTyping)
        editor = Editor(self.sent_texts(chat_id))
        self.mentions = {}
        chat = self.model.chats.chats[self.model.current_chat]
        pick_member = self.pick_member if is_group(get_chat_type(chat) or "") else None
        msg = self.view.status.get_input(prefix, editor, self.pick_emoji, pick_member)
        if msg := (msg or "").strip():
            return msg
        self.tg.send_chat_action(chat_id, ChatAction.chatActionCancel)
        return None

    def members(
        self, chat: dict[str, Any], limit: int | None = None
    ) -> list[tuple[int, str, str]]:
        found = []
        for user_id in self.model.group_members(chat)[:limit]:
            user = self.model.users.get_user(user_id)
            name = " ".join(
                f"{user.get('first_name', '')} {user.get('last_name', '')}".split()
            )
            handle = username(user)
            if name or handle:
                found.append((user_id, name, f"@{handle}" if handle else ""))
        return found

    def pick_member(self) -> str:
        chat = self.model.chats.chats[self.model.current_chat]
        rows = [
            f"{user_id}\t{name}\t{handle}"
            for user_id, name, handle in self.members(chat)
        ]
        if not rows:
            return ""
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write("\n".join(rows))
            src.flush()
            with suspend(self.view) as s:
                s.call(
                    f"{config.FZF} --prompt '@ ' --delimiter '\t' --with-nth 2.."
                    f" --bind {EMOJI_KEYS} < {src.name} > {out.name}"
                )
            picked = out.read().rstrip("\n")
        user_id, tab, rest = picked.partition("\t")
        if not tab:
            return f"@{picked}" if picked else ""
        name, _, handle = rest.partition("\t")
        if handle:
            return f"{handle} "
        self.mentions[name] = int(user_id)
        return f"{name} "

    def pick_emoji(self) -> str:
        rows = "\n".join(f"{emoji}\t{emoji_name(emoji)}" for emoji in emojis())
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write(rows)
            src.flush()
            with suspend(self.view) as s:
                s.call(
                    f"{config.FZF} --prompt ': ' --bind {EMOJI_KEYS}"
                    f" < {src.name} > {out.name}"
                )
            picked = out.read().rstrip("\n")
        emoji, tab, _ = picked.partition("\t")
        return emoji if tab else f":{picked}" if picked else ""

    def sent_texts(self, chat_id: int) -> list[str]:
        with self.model.msgs.lock:
            msgs = sorted(self.model.msgs.msgs.get(chat_id, {}).items())
        return [
            msg["content"]["text"]["text"]
            for _, msg in msgs
            if msg["content"]["@type"] == "messageText"
            and self.model.is_me(msg["sender_id"].get("user_id"))
        ][-HISTORY_SIZE:]

    @bind(msg_handler, ["A", "I"])
    def write_long_msg(self) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not self.can_send_msg() or chat_id is None:
            self.present_info("Can't send msg in this chat")
            return
        with NamedTemporaryFile("r+", suffix=".txt") as f, suspend(self.view) as s:
            self.tg.send_chat_action(chat_id, ChatAction.chatActionTyping)
            s.call(config.LONG_MSG_CMD.format(file_path=shlex.quote(f.name)))
            with open(f.name) as input_file:
                if msg := input_file.read().strip():
                    self.present_sent(self.model.send_message(text=msg))
                else:
                    self.tg.send_chat_action(chat_id, ChatAction.chatActionCancel)
                    self.present_info("Message wasn't sent")

    @bind(msg_handler, ["dd"])
    def delete_msgs(self) -> None:
        is_deleted = self.model.delete_msgs()
        self.discard_selected_msgs()
        if not is_deleted:
            return self.present_error("Can't delete msg(s)")
        self.present_info("Message deleted")

    def pick_files(self) -> list[str]:
        if not config.FILE_PICKER_CMD:
            path = self.view.status.get_input("File path: ")
            return [os.path.expanduser(path)] if path else []
        try:
            with NamedTemporaryFile("w") as f, suspend(self.view) as s:
                s.call(config.FILE_PICKER_CMD.format(file_path=shlex.quote(f.name)))
                with open(f.name) as chosen:
                    lines = chosen.read().split("\n")
        except FileNotFoundError:
            return []
        return [line for line in lines if line.strip()]

    def chosen_files(self) -> list[str]:
        paths = self.pick_files()
        if not paths:
            self.present_info("No file was selected")
            return []
        if missing := [path for path in paths if not os.path.isfile(path)]:
            self.present_error(f"Not a file: {missing[0]}")
            return []
        return paths

    @bind(msg_handler, ["S"])
    def choose_and_send_file(self) -> None:
        """Pick files and send them based on mimetype"""
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return self.present_error("No chat selected")
        paths = self.chosen_files()
        if not paths:
            return
        mime_map = {
            "animation": self.tg.send_animation,
            "image": self.tg.send_photo,
            "audio": self.tg.send_audio,
            "video": self._send_video,
        }
        mimes = [get_mime(path) for path in paths]
        compress = True
        if any(mime in ("image", "video", "animation") for mime in mimes):
            name = (
                os.path.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} files"
            )
            resp = self.view.status.get_input(f"Upload <{name}> compressed?[Y/n]")
            self.render_status()
            if resp is None:
                return self.present_info("Uploading cancelled")
            compress = is_yes(resp)
        for path, mime in zip(paths, mimes):
            if not compress and mime in ("image", "video", "animation"):
                mime = ""
            if not self.upload(mime_map.get(mime, self.tg.send_doc), path, chat_id):
                return

    @bind(msg_handler, ["sd"])
    def send_document(self) -> None:
        """Pick files and send uncompressed"""
        self.send_file(self.tg.send_doc)

    @bind(msg_handler, ["sp"])
    def send_picture(self) -> None:
        """Pick files and send compressed image"""
        self.send_file(self.tg.send_photo)

    @bind(msg_handler, ["sa"])
    def send_audio(self) -> None:
        """Pick files and send as audio"""
        self.send_file(self.tg.send_audio)

    @bind(msg_handler, ["sn"])
    def send_animation(self) -> None:
        """Pick files and send as animation"""
        self.send_file(self.tg.send_animation)

    @bind(msg_handler, ["sv"])
    def send_video(self) -> None:
        """Pick files and send compressed video"""
        self.send_file(self._send_video)

    def upload(
        self, send: Callable[[str, int], AsyncResult], path: str, chat_id: int
    ) -> bool:
        error = send_error(send(path, chat_id))
        if error:
            self.present_error(f"{os.path.basename(path)} wasn't sent: {error}")
        return not error

    def _send_video(self, file_path: str, chat_id: int) -> AsyncResult:
        width, height = get_video_resolution(file_path)
        duration = get_duration(file_path)
        return self.tg.send_video(file_path, chat_id, width, height, duration)

    def send_file(
        self,
        send_file_fun: Callable[[str, int], AsyncResult],
    ) -> None:
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return self.present_error("No chat selected")
        paths = self.chosen_files()
        for path in paths:
            if not self.upload(send_file_fun, path, chat_id):
                return
        if paths:
            self.present_info(
                "File sent" if len(paths) == 1 else f"{len(paths)} files sent"
            )

    @bind(msg_handler, ["v"])
    def record_voice(self) -> None:
        file_path = f"/tmp/voice-{datetime.now()}.oga"
        playing = self.player.playing and self.player.paused_at is None
        if playing:
            self.player.toggle_pause()
        with suspend(self.view) as s:
            s.call(config.VOICE_RECORD_CMD.format(file_path=shlex.quote(file_path)))
        if playing:
            self.player.toggle_pause()
        resp = self.view.status.get_input(
            f"Do you want to send recording: {file_path}? [Y/n]"
        )
        if resp is None or not is_yes(resp):
            return self.present_info("Voice message discarded")

        if not os.path.isfile(file_path):
            return self.present_info(f"Can't load recording file {file_path}")

        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        duration = get_duration(file_path)
        waveform = get_waveform(file_path)
        result = self.tg.send_voice(file_path, chat_id, duration, waveform)
        self.present_sent(send_error(result), f"Sent voice msg: {file_path}")

    @bind(msg_handler, ["D"])
    def download_current_file(self) -> None:
        msg = MsgProxy(self.model.current_msg)
        log.debug("Downloading msg: %s", msg.msg)
        file_id = msg.file_id
        if not file_id:
            self.present_info("File can't be downloaded")
            return
        self.download(file_id, msg["chat_id"], msg["id"])
        self.present_info("File started downloading")

    def download(self, file_id: int, chat_id: int, msg_id: int) -> None:
        log.info("Downloading file: file_id=%s", file_id)
        self.model.downloads[file_id] = (chat_id, msg_id)
        self.model.streamed.discard(file_id)
        self.tg.download_file(file_id=file_id)
        log.info("Downloaded: file_id=%s", file_id)

    def can_send_msg(self) -> bool:
        chat = self.model.chats.chats[self.model.current_chat]
        if get_chat_type(chat) == ChatType.channel:
            return self.model.can_post_in_channel(chat)
        return chat["permissions"]["can_send_basic_messages"]

    def _open_msg(self, msg: MsgProxy, cmd: str | None = None) -> None:
        if msg.is_text:
            with NamedTemporaryFile("w", suffix=".txt") as f:
                f.write(msg.text_content)
                f.flush()
                with suspend(self.view) as s:
                    s.open_file(f.name, cmd)
            return

        path = msg.local_path
        if not path or not msg.is_downloaded:
            self.present_info("File should be downloaded first")
            return
        chat_id = self.model.chats.id_by_index(self.model.current_chat)
        if not chat_id:
            return
        self.tg.open_message_content(chat_id, msg.msg_id)
        with suspend(self.view) as s:
            s.open_file(path, cmd)

    @bind(msg_handler, ["!"])
    def open_msg_with_cmd(self) -> None:
        """Open msg or file with cmd: less %s"""
        msg = MsgProxy(self.model.current_msg)
        cmd = self.view.status.get_input()
        if not cmd:
            return
        if "%s" not in cmd:
            return self.present_error(
                "command should contain <%s> which will be replaced by file path"
            )
        return self._open_msg(msg, cmd)

    @bind(msg_handler, ["N"])
    def show_hook_notes(self) -> None:
        """Show hook notes of this chat in a pager"""
        chat_id = self.model.current_chat_id
        notes = self.hooks.note(chat_id) if chat_id else []
        if not notes:
            return self.present_info("No hook notes")
        with suspend(self.view) as s:
            s.run_with_input(config.VIEW_TEXT_CMD, "\n\n".join(t for _, t in notes))

    @bind(msg_handler, ["l", "^J"])
    def open_current_msg(self) -> None:
        """Open msg or file with cmd in mailcap, play voice and audio"""
        msg = MsgProxy(self.model.current_msg)
        playable = msg.content_type in PLAYABLE and config.BACKGROUND_AUDIO
        if playable and self.player.available():
            return self.play_msg(msg)
        self._open_msg(msg)

    def play_msg(self, msg: MsgProxy) -> None:
        key = (msg.chat_id, msg.msg_id)
        if key == self.player.key and self.player.playing:
            return self.player.toggle_pause()
        file_id = msg.file_id
        if not msg.is_downloaded:
            if not file_id:
                return self.present_error("Can't play this msg")
            if file_id not in self.model.downloads:
                self.model.downloads[file_id] = key
                self.model.streamed.add(file_id)
        self.playing_kind = msg.content_type
        speed = self.voice_speed if msg.content_type == "voice" else 1.0
        sender = self.model.users.get_user_label(msg.sender_id)
        title = " · ".join(
            part for part in (sender, msg.file_name or msg.content_type) if part
        )
        chat_msgs = self.model.msgs.msgs[msg.chat_id]

        def source() -> str:
            current = MsgProxy(chat_msgs.get(msg.msg_id, msg.msg))
            if current.is_downloaded or not file_id:
                return current.local_path or ""
            return self.stream.url(file_id)

        start, resume = 0.0, self.resume
        if resume and (resume["chat_id"], resume["msg_id"]) == key:
            start = float(resume["position"])
            if msg.duration_seconds and start > msg.duration_seconds - END_MARGIN:
                start = 0.0
        log.info("Playing %s, streaming: %s", title, not msg.is_downloaded)
        self.stream.stop()
        self.player.play(title, msg.duration_seconds, key, speed, source, start)
        self.tg.open_message_content(*key)
        self._start_ticker()

    def stream_failed(self) -> None:
        self.player.stalled = True

    def auto_next(self, finished: tuple[int, int]) -> None:
        resume = self.resume
        if resume and (resume["chat_id"], resume["msg_id"]) == finished:
            self.forget_resume()
        if self.player.key == finished and not self.player.playing:
            self.play_neighbour(1, quiet=True)

    def on_player_change(self) -> None:
        previous = self.model.playing
        self.model.playing = self.player.key if self.player.playing else None
        self.model.paused = self.player.paused_at is not None
        with self.player.lock:
            if not self.player.playing:
                self.stream.stop()
        self.remember()
        self.render_player()
        for key in (previous, self.model.playing):
            if key:
                self.render_msgs_of(key[0])

    def change_speed(self, delta: float) -> None:
        self.player.change_speed(delta)
        if self.playing_kind == "voice":
            self.voice_speed = self.player.speed
            save_voice_speed(SPEED_FILE, self.voice_speed)

    def play_neighbour(self, step: int, quiet: bool = False) -> None:
        if not self.player.key:
            return
        chat_id, msg_id = self.player.key
        ids = self.model.msgs.msg_ids[chat_id]
        index = ids.index(msg_id) - step if msg_id in ids else -1
        while 0 <= index < len(ids):
            msg = MsgProxy(self.model.msgs.msgs[chat_id][ids[index]])
            if msg.content_type == self.playing_kind:
                return self.play_msg(msg)
            index -= step
        if not quiet:
            self.present_info(
                f"No {'next' if step > 0 else 'previous'} {self.playing_kind}"
            )

    def _start_ticker(self) -> None:
        if self.ticker is None or not self.ticker.is_alive():
            self.ticker = Thread(target=self._tick, daemon=True)
            self.ticker.start()

    def _tick(self) -> None:
        while self.is_running and self.player.key:
            time.sleep(1)
            self.render_player()

    def remember(self) -> None:
        player = self.player
        with player.lock:
            if not player.playing or not player.key:
                return
            chat_id, msg_id = player.key
            self.resume = {
                "chat_id": chat_id,
                "msg_id": msg_id,
                "position": round(player.position(), 1),
                "duration": player.duration,
                "title": player.title,
            }
            resume = self.resume
        save_state(SPEED_FILE, resume=resume)

    def forget_resume(self) -> None:
        self.resume = None
        save_state(SPEED_FILE, resume=None)

    def resume_status(self) -> str:
        resume = self.resume
        if not resume or self.player.key:
            return ""
        position = humanize_duration(int(resume["position"]))
        duration = resume.get("duration")
        valid = isinstance(duration, int) and duration > 0
        total = humanize_duration(duration) if valid else "?"
        return f"⏸ {position} / {total} · {resume.get('title', '')}"

    def play_saved(self) -> None:
        if not self.player.available():
            return self.present_error("ffplay is not installed")
        self.go_to_saved(play=True)

    def go_to_saved(self, play: bool = False) -> None:
        resume = self.resume
        if not resume or self.loading_saved:
            return
        chat_id, msg_id = resume["chat_id"], resume["msg_id"]
        if not self.model.set_current_chat_by_id(chat_id):
            return self.present_error("The saved chat isn't loaded yet")
        self.render()
        self.present_info("Loading the saved msg…")
        self.loading_saved = True
        Thread(
            target=self._open_saved, args=(chat_id, msg_id, play), daemon=True
        ).start()

    def _open_saved(self, chat_id: int, msg_id: int, play: bool) -> None:
        try:
            loaded = self.model.jump_to_msg(chat_id, msg_id)
            msg = self.model.msgs.msgs[chat_id].get(msg_id) if loaded else None
        finally:
            self.loading_saved = False
        if chat_id != self.model.current_chat_id:
            return None
        if not msg:
            return self.present_error("Can't load the saved msg")
        self.status_until = 0
        self.render()
        if play and self.resume:
            self.play_msg(MsgProxy(msg))
        return self.render_player()

    def render_player(self) -> None:
        self.queue.put(self._draw_player)

    def _draw_player(self) -> None:
        if (
            self.menu_open
            or self.view.status.busy
            or time.monotonic() < self.status_until
        ):
            return
        self.view.status.draw(self.player.status() or self.resume_status(), clear=False)

    def player_menu(self) -> None:
        """Player: pause, next/prev, seek, speed, stop"""
        if not self.player.playing and not self.resume:
            return self.present_info("Nothing is playing")
        playing = self.player.playing
        self.menu_open = True
        self.queue.put(
            partial(self.view.status.draw, PLAYER_MENU if playing else RESUME_MENU)
        )
        try:
            key = self.view.get_key()
        finally:
            self.menu_open = False
        if not playing:
            saved: dict[str, Callable[[], Any]] = {
                " ": self.play_saved,
                "g": self.go_to_saved,
                "s": self.forget_resume,
            }
            if action := saved.get(key):
                action()
            return self.render_player()
        actions: dict[str, Callable[[], None]] = {
            " ": self.player.toggle_pause,
            "n": lambda: self.play_neighbour(1),
            "j": lambda: self.play_neighbour(1),
            "p": lambda: self.play_neighbour(-1),
            "k": lambda: self.play_neighbour(-1),
            "l": lambda: self.player.seek(10),
            "<Right>": lambda: self.player.seek(10),
            "h": lambda: self.player.seek(-10),
            "<Left>": lambda: self.player.seek(-10),
            "+": lambda: self.change_speed(SPEED_STEP),
            "=": lambda: self.change_speed(SPEED_STEP),
            "-": lambda: self.change_speed(-SPEED_STEP),
            "g": self.go_to_playing,
            "s": self.stop_player,
        }
        for digit in "0123456789":
            actions[digit] = partial(self.jump_to, int(digit) / 10)
        if action := actions.get(key):
            action()
        self.render_player()

    def jump_to(self, share: float) -> None:
        player = self.player
        if share and player.duration <= 0:
            return self.present_info("Unknown length, can't jump")
        player.seek(player.duration * share - player.position())

    def show_key_hint(self, handlers: dict[str, HandlerType], prefix: str) -> None:
        hint = key_hint(handlers, prefix)
        if hint:
            self.menu_open = True
            self.queue.put(partial(self._draw_key_hint, hint))

    def _draw_key_hint(self, hint: str) -> None:
        self.status_until = 0
        self.view.status.draw(hint)

    def _clear_key_hint(self) -> None:
        if self.view.status.busy or time.monotonic() < self.status_until:
            return
        self.view.status.draw()
        self._draw_player()

    def stop_player(self) -> None:
        self.remember()
        self.player.stop()

    def go_to_playing(self) -> None:
        if not self.player.key:
            return
        chat_id, msg_id = self.player.key
        if self.model.set_current_chat_by_id(chat_id):
            self.model.msgs.jump_to_msg_by_id(chat_id, msg_id)
            self.render()

    @bind(msg_handler, ["x"])
    def press_button(self) -> None:
        """Press a bot button of the msg, choose it in fzf"""
        msg = MsgProxy(self.model.current_msg)
        buttons = msg_buttons(msg)
        if not buttons:
            return self.present_error("No buttons in this msg")
        user = self.model.users.get_user_label(msg.sender_id)
        text = msg.text_content if msg.is_text else msg.caption or ""
        lines = [f"{clean(user)} · {msg.date:%H:%M}", ""] if user else []
        lines += [clean(line) for line in text.splitlines()[:BUTTON_HEADER_LINES]]
        header = shlex.quote("\n".join(lines))
        cmd = (
            f"{config.FZF} {config.BUTTON_FZF_OPTS} --ansi --delimiter='\t'"
            f" --with-nth=2,3 --nth=1 --tiebreak=begin,index --header={header}"
            " --sort --no-tac --no-select-1 --no-print-query"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write(picker_rows(buttons))
            src.flush()
            with suspend(self.view) as s:
                proc = s.call(f"{cmd} < {src.name} > {out.name}")
            picked = out.read().split("\t")[0].strip()
        if proc.returncode not in (0, 1, 130):
            return self.present_error(
                f"Button picker failed ({proc.returncode}), check BUTTON_FZF_OPTS"
            )
        if proc.returncode == 0 and picked.isdigit() and int(picked) < len(buttons):
            self._press(msg, buttons[int(picked)])

    def _press(self, msg: MsgProxy, button: Button) -> None:
        if button.kind == "callback":
            self.present_info(f"Pressed {button.label}…")
            Thread(
                target=self._answer_callback, args=(msg, button), daemon=True
            ).start()
        elif button.kind == "url":
            with suspend(self.view) as s:
                s.call(config.DEFAULT_OPEN.format(file_path=shlex.quote(button.value)))
        elif button.kind == "copy":
            copy_to_clipboard(button.value)
            self.present_info(f"Copied {button.value}")
        elif button.kind == "send":
            error = self.model.send_message(button.value)
            self.present_sent(error, f"Sent {button.value}")
        else:
            self.present_error(f"{button.label}: {button.hint}")

    def _answer_callback(self, msg: MsgProxy, button: Button) -> None:
        result = self.tg.get_callback_query_answer(
            msg.chat_id, msg.msg_id, button.value
        )
        try:
            result.wait(timeout=CALLBACK_TIMEOUT)
        except TimeoutError:
            return self.present_info(f"{button.label}: the bot did not answer")
        if result.error:
            error = (result.error_info or {}).get("message", "")
            if "TIMEOUT" in error.upper():
                return self.present_info(f"{button.label}: the bot did not answer")
            if error in STALE_BUTTON_ERRORS:
                return self.present_info(f"{button.label}: the bot no longer takes it")
            return self.present_error(f"{button.label}: {error}")
        answer = result_update(result)
        reply = " ".join(
            part for part in (clean(answer.get("text", "")), answer.get("url")) if part
        )
        self.present_info(reply or f"Pressed {button.label}")

    @bind(msg_handler, ["+"])
    def react(self) -> None:
        """React to msg with an emoji chosen in fzf, choose yours again to remove"""
        msg = MsgProxy(self.model.current_msg)
        result = self.tg.get_message_available_reactions(msg.chat_id, msg.msg_id)
        result.wait()
        chosen = [
            emoji
            for reaction in msg.reactions
            if reaction.get("is_chosen")
            and (emoji := (reaction.get("type") or {}).get("emoji"))
        ]
        premium = bool(self.model.get_me().get("is_premium"))
        emojis = reaction_choices(result_update(result), chosen, premium)
        if not emojis:
            return self.present_info("No reactions available")
        labels = {
            reaction_label({"@type": "reactionTypeEmoji", "emoji": e}): e
            for e in emojis
        }
        rows = "\n".join(
            f"{label}\t{emoji_name(emoji)}{' (remove)' if emoji in chosen else ''}"
            for label, emoji in labels.items()
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write(rows)
            src.flush()
            with suspend(self.view) as s:
                s.call(f"{config.FZF} < {src.name} > {out.name}")
            with open(out.name) as f:
                picked = labels.get(f.read().split("\t")[0].strip(), "")
        if not picked:
            return
        add = picked not in chosen
        result = self.tg.set_message_reaction(msg.chat_id, msg.msg_id, picked, add)
        result.wait()
        if result.error:
            error = (result.error_info or {}).get("message", "")
            return self.present_error(f"Reaction failed: {error}")
        self.present_info(f"Reacted {picked}" if add else f"Removed {picked}")

    @bind(msg_handler, ["w"])
    def show_reactions(self) -> None:
        """Show who reacted to the msg"""
        msg = MsgProxy(self.model.current_msg)
        total = sum(reaction.get("total_count", 0) for reaction in msg.reactions)
        if not total:
            return self.present_info("No reactions")
        rows = [self.reactor(added) for added in self.model.added_reactions(msg)]
        if not rows:
            return self.present_info("Telegram doesn't tell who reacted here")
        if total > len(rows):
            rows.append(f"… and {total - len(rows)} more")
        with suspend(self.view) as s:
            s.run_with_input(config.VIEW_TEXT_CMD, "\n".join(rows))

    def reactor(self, added: dict[str, Any]) -> str:
        """Reaction with the name and the username of who added it"""
        sender = added.get("sender_id") or {}
        user_id = sender.get("user_id", 0)
        name = handle = ""
        if added.get("is_outgoing") or self.model.is_me(user_id):
            name = "You"
        elif user_id:
            user = self.model.users.get_user(user_id)
            names = (user.get("first_name", ""), user.get("last_name", ""))
            name = " ".join(" ".join(names).split())
            handle = username(user)
            if not name and not handle:
                name = self.model.users.get_user_label(user_id)
        elif chat_id := sender.get("chat_id"):
            name = self.model.chats.title_of(chat_id)
        label = reaction_label(added.get("type") or {})
        parts = (label, clean(name), f"@{handle}" if handle else "")
        return " ".join(part for part in parts if part)

    @bind(msg_handler, ["e"])
    def edit_msg(self) -> None:
        """Edit your msg in the input line (multi-line msgs open in EDITOR)"""
        msg = self.editable_msg()
        if msg is None:
            return
        formatted = msg["content"]["text"]
        old = formatted["text"]
        editor = Editor()
        editor.insert(old)
        if editor.text != old:
            return self.edit_in_editor(msg)
        text = (self.view.status.get_input("✎ ", editor, self.pick_emoji) or "").strip()
        if text and text != old:
            self.save_edit(msg, formatted, text)

    @bind(msg_handler, ["E"])
    def edit_msg_in_editor(self) -> None:
        """Edit your msg in EDITOR"""
        if msg := self.editable_msg():
            self.edit_in_editor(msg)

    def editable_msg(self) -> MsgProxy | None:
        msg = MsgProxy(self.model.current_msg)
        if not self.model.is_me(msg.sender_id):
            self.present_error("You can edit only your messages!")
        elif not msg.is_text:
            self.present_error("You can edit text messages only!")
        elif not self.model.msg_properties(msg.chat_id, msg.msg_id).get(
            "can_be_edited"
        ):
            self.present_error("Message can't be edited!")
        else:
            return msg
        return None

    def edit_in_editor(self, msg: MsgProxy) -> None:
        formatted = msg["content"]["text"]
        old = formatted["text"]
        with NamedTemporaryFile("r+", suffix=".txt") as f, suspend(self.view) as s:
            f.write(old)
            f.flush()
            s.call(f"{config.EDITOR} {f.name}")
            with open(f.name) as input_file:
                text = input_file.read().strip()
        if text and text != old:
            self.save_edit(msg, formatted, text)

    def save_edit(self, msg: MsgProxy, old: dict[str, Any], text: str) -> None:
        error = self.model.msgs.edit_message(msg.chat_id, msg.msg_id, old, text)
        if error:
            return self.present_error(f"Message wasn't edited: {error}")
        self.present_info("Message edited")

    def _get_user_ids(self, is_multiple: bool = False) -> list[int]:
        users = self.model.users.get_users()
        if not users:
            self.present_error("No contacts found")
            return []
        _, cols = self.view.stdscr.getmaxyx()
        limit = min(
            int(cols / 2),
            max(len(user.name) for user in users),
        )
        users_out = "\n".join(
            f"{user.id}\t{user.name:<{limit}} | {user.status}"
            for user in sorted(users, key=lambda user: user.order)
        )
        cmd = config.FZF + " -n 2"
        if is_multiple:
            cmd += " -m"

        with NamedTemporaryFile("r+") as tmp, suspend(self.view) as s:
            s.run_with_input(f"{cmd} > {tmp.name}", users_out)
            with open(tmp.name) as f:
                return [int(line.split()[0]) for line in f]

    @bind(chat_handler, ["Cs"])
    def new_secret(self) -> None:
        """Create new secret chat"""
        user_ids = self._get_user_ids()
        if not user_ids:
            return
        self.tg.create_new_secret_chat(user_ids[0])

    @bind(chat_handler, ["Cg"])
    def new_group(self) -> None:
        """Create new group"""
        user_ids = self._get_user_ids(is_multiple=True)
        if not user_ids:
            return
        title = self.view.status.get_input("Group name: ")
        if title is None:
            return self.present_info("Cancelling creating group")
        if not title:
            return self.present_error("Group name should not be empty")

        self.tg.create_new_basic_group_chat(user_ids, title)

    @bind(chat_handler, ["dd"])
    def delete_chat(self) -> None:
        """Leave group/channel or delete private/secret chats"""

        chat = self.model.chats.chats[self.model.current_chat]
        chat_type = get_chat_type(chat)
        if chat_type in (
            ChatType.chatTypeSupergroup,
            ChatType.chatTypeBasicGroup,
            ChatType.channel,
        ):
            resp = self.view.status.get_input(
                "Are you sure you want to leave this group/channel?[y/N]"
            )
            if not resp or not is_yes(resp):
                return self.present_info("Not leaving group/channel")
            self.tg.leave_chat(chat["id"])
            self.tg.delete_chat_history(
                chat["id"], remove_from_chat_list=True, revoke=False
            )
            return

        resp = self.view.status.get_input(
            "Are you sure you want to delete the chat?[y/N]"
        )
        if not resp or not is_yes(resp):
            return self.present_info("Not deleting chat")

        is_revoke = False
        if chat["can_be_deleted_for_all_users"]:
            resp = self.view.status.get_input("Delete for all users?[y/N]")
            if resp is None:
                return self.present_info("Not deleting chat")
            self.render_status()
            is_revoke = bool(resp.strip()) and is_yes(resp)

        self.tg.delete_chat_history(
            chat["id"], remove_from_chat_list=True, revoke=is_revoke
        )
        if chat_type == ChatType.chatTypeSecret:
            self.tg.close_secret_chat(chat["type"]["secret_chat_id"])

        self.present_info("Chat was deleted")

    @bind(chat_handler, ["n"])
    def next_found_chat(self) -> None:
        """Go to next found chat"""
        if self.model.set_current_chat_by_id(self.model.chats.next_found_chat()):
            self.show_chat()

    @bind(chat_handler, ["N"])
    def prev_found_chat(self) -> None:
        """Go to previous found chat"""
        if self.model.set_current_chat_by_id(self.model.chats.next_found_chat(True)):
            self.show_chat()

    @bind(chat_handler, ["/"])
    def search_contacts(self) -> None:
        """Search contacts and set jumps to it if found"""
        msg = self.view.status.get_input("/")
        if not msg:
            return self.present_info("Search discarded")

        rv = self.tg.search_contacts(msg)
        rv.wait()
        if rv.error:
            return self.present_info("Search error")
        chat_ids = result_update(rv).get("chat_ids", [])
        if not chat_ids:
            return self.present_info("Chat not found")

        chat_id = chat_ids[0]
        if chat_id not in self.model.chats.chat_ids:
            self.present_info("Chat not loaded")
            return

        self.model.chats.found_chats = chat_ids

        if self.model.set_current_chat_by_id(chat_id):
            self.show_chat()

    @bind(chat_handler, ["f"])
    @bind(msg_handler, ["f"])
    def find_chat(self) -> None:
        """Find a loaded chat by name in fzf and go to it"""
        if (chat_id := self.pick_chat("chat › ")) and self.model.set_current_chat_by_id(
            chat_id
        ):
            self.show_chat()

    def pick_chat(self, prompt: str) -> int | None:
        rows = "\n".join(
            f"{chat['id']}\t{clean(self.model.chat_title(chat))}"
            for chat in self.model.chats.chats
        )
        cmd = (
            f"{config.FZF} --delimiter='\t' --with-nth=2 --tiebreak=index"
            f" --no-tac --prompt={shlex.quote(prompt)}"
        )
        with NamedTemporaryFile("w") as src, NamedTemporaryFile("r") as out:
            src.write(rows)
            src.flush()
            with suspend(self.view) as s:
                s.call(f"{cmd} < {src.name} > {out.name}")
            picked = out.read().split("\t")[0].strip()
        return int(picked) if picked.lstrip("-").isdigit() else None

    @bind(chat_handler, ["c"])
    def view_contacts(self) -> None:
        self._get_user_ids()

    @bind(chat_handler, ["i"])
    def open_and_write(self) -> str | None:
        """Open the chat and write a msg"""
        return self.handle_msgs("i")

    @bind(chat_handler, ["a"])
    def open_and_append(self) -> str | None:
        """Open the chat and type msgs one after another"""
        return self.handle_msgs("a")

    @bind(chat_handler, ["l", "^J", "<Right>"])
    def handle_msgs(self, first: str = "") -> str | None:
        chats = self.model.chats.chats
        if self.model.current_chat < len(chats):
            chat = chats[self.model.current_chat]
            if chat.get("is_marked_as_unread"):
                self.tg.toggle_chat_is_marked_as_unread(chat["id"], False)
            if chat.get("unread_reaction_count"):
                self.tg.read_all_chat_reactions(chat["id"])
        self.jump_to_unread(report=True)
        rc = self.handle(msg_handler, self.msgs_chat_size(), first)
        if rc == "QUIT":
            return rc
        self.chat_size = 0.5
        self.resize()

    def jump_to_unread(self, report: bool = False) -> None:
        chats = self.model.chats.chats
        if not config.OPEN_AT_UNREAD or self.model.current_chat >= len(chats):
            return
        chat = chats[self.model.current_chat]
        if self.model.is_playing(chat["id"]):
            return
        if not chat.get("unread_count"):
            if chat["id"] in self.model.unread_windows:
                self.model.reattach(chat["id"])
            return
        if chat["id"] in self.unread_loading:
            if report:
                self.unread_report.add(chat["id"])
            return
        if self.model.scrolled_back(chat["id"]) or self.model.jump_to_loaded_unread(
            chat
        ):
            return
        self.unread_loading.add(chat["id"])
        start = (
            self.model.msgs.current_msgs.get(chat["id"], 0),
            self.read_mark(chat["id"]),
        )
        Thread(
            target=self._load_unread, args=(chat, start, report), daemon=True
        ).start()

    def _load_unread(
        self, chat: dict[str, Any], start: tuple[int, int], report: bool
    ) -> None:
        chat_id = chat["id"]

        def unchanged() -> bool:
            cursor = self.model.msgs.current_msgs.get(chat_id, 0)
            return (cursor, self.read_mark(chat_id)) == start

        try:
            time.sleep(UNREAD_DELAY)
            if chat_id != self.model.current_chat_id:
                return
            if self.model.load_unread(chat, unchanged):
                self.render_msgs()
            elif (
                chat_id == self.model.current_chat_id
                and unchanged()
                and (report or chat_id in self.unread_report)
            ):
                self.present_error("Can't load the first unread msg")
        finally:
            self.unread_loading.discard(chat_id)
            self.unread_report.discard(chat_id)

    def read_mark(self, chat_id: int) -> int:
        chat = next((c for c in self.model.chats.chats if c["id"] == chat_id), {})
        return chat.get("last_read_inbox_message_id", 0)

    def show_chat(self) -> None:
        self.jump_to_unread()
        self.render()

    @bind(chat_handler, ["<Mouse>"])
    @bind(msg_handler, ["<Mouse>"])
    def click(self) -> None:
        """Switch to the clicked chat"""
        slot = self.view.chats.slot_at(*self.view.mouse)
        if slot is None:
            return
        index = self.model.chats_top + slot
        if index != self.model.current_chat and self.model.set_current_chat(index):
            self.show_chat()

    @bind(chat_handler, ["g"])
    def top_chat(self) -> None:
        if self.model.first_chat():
            self.show_chat()

    @bind(chat_handler, ["j", "<Down>", "^N"], repeat_factor=True)
    @bind(msg_handler, ["]"])
    def next_chat(self, repeat_factor: int = 1) -> None:
        if self.model.next_chat(repeat_factor):
            self.show_chat()

    @bind(chat_handler, ["k", "<Up>", "^P"], repeat_factor=True)
    @bind(msg_handler, ["["])
    def prev_chat(self, repeat_factor: int = 1) -> None:
        if self.model.prev_chat(repeat_factor):
            self.show_chat()

    @bind(chat_handler, ["J"])
    def jump_10_chats_down(self) -> None:
        self.next_chat(10)

    @bind(chat_handler, ["K"])
    def jump_10_chats_up(self) -> None:
        self.prev_chat(10)

    @bind(chat_handler, ["u"])
    def toggle_unread(self) -> None:
        chat = self.model.chats.chats[self.model.current_chat]
        chat_id = chat["id"]
        toggle = not chat["is_marked_as_unread"]
        self.tg.toggle_chat_is_marked_as_unread(chat_id, toggle)
        self.render()

    @bind(chat_handler, ["r"])
    def read_msgs(self) -> None:
        self.model.view_all_msgs()
        chat = self.model.chats.chats[self.model.current_chat]
        if chat.get("unread_reaction_count"):
            self.tg.read_all_chat_reactions(chat["id"])
        playing = self.model.is_playing(chat["id"])
        if chat["id"] in self.model.detached and not playing:
            self.model.reattach(chat["id"])
        elif not playing:
            self.model.msgs.jump_bottom(chat["id"])
        self.render()

    @bind(chat_handler, ["m"])
    def toggle_mute(self) -> None:
        # TODO: if it's msg to yourself, do not change its
        # notification setting, because we can't by documentation,
        # instead write about it in status
        chat = self.model.chats.chats[self.model.current_chat]
        chat_id = chat["id"]
        if self.model.is_me(chat_id):
            self.present_error(f"You can't mute {config.SAVED_MESSAGES}")
            return
        notification_settings = chat["notification_settings"]
        if notification_settings["mute_for"]:
            notification_settings["mute_for"] = 0
        else:
            notification_settings["mute_for"] = 2147483647
        self.tg.set_chat_nottification_settings(chat_id, notification_settings)
        self.render()

    @bind(chat_handler, ["p"])
    def toggle_pin(self) -> None:
        chat = self.model.chats.chats[self.model.current_chat]
        chat_id = chat["id"]
        toggle = not chat["is_pinned"]
        self.tg.toggle_chat_is_pinned(chat_id, toggle)
        self.render()

    def run(self) -> None:
        self.limit_cache()
        self.render_player()
        self.redraw_screen()
        try:
            self.handle(chat_handler, 0.5)
            self.queue.put(self.close)
        except Exception:
            log.exception("Error happened in main loop")

    def close(self) -> None:
        self.is_running = False

    def handle(
        self, handlers: dict[str, HandlerType], size: float, first: str = ""
    ) -> str:
        self.chat_size = size
        self.resize()
        if first in handlers:
            drawn = Event()
            self.queue.put(drawn.set)
            drawn.wait(1)
            try:
                handlers[first](self, 1)
            except Exception:
                log.exception("Error happend in %s", first)

        while True:
            try:
                repeat_factor, keys = self.view.get_keys(
                    partial(self.show_key_hint, handlers)
                )
                if self.menu_open:
                    self.menu_open = False
                    self.queue.put(self._clear_key_hint)
                fun = handlers.get(keys, lambda *_: None)
                res = fun(self, repeat_factor)
                if res == "QUIT" or res == "BACK":
                    return res
            except Exception:
                log.exception("Error happend in key handle loop")

    def resize_handler(self, signum: int, frame: Any) -> None:
        self.queue.put(self._resize_terminal)

    def _resize_terminal(self) -> None:
        with self.view.screen_lock:
            self.view.resize_handler()
        self.view.msgs.images.resend()
        self._resize()

    def resize(self) -> None:
        self.queue.put(self._resize)

    @bind(chat_handler, ["^L"])
    @bind(msg_handler, ["^L"])
    def redraw_screen(self) -> None:
        """Clear the screen and draw it again"""
        self.queue.put(self.view.clear_on_next_draw)
        self.view.msgs.images.retry()
        self.view.msgs.images.resend()
        self.resize()

    def _resize(self) -> None:
        with self.view.screen_lock:
            rows, cols = self.view.stdscr.getmaxyx()
            # If we didn't clear the screen before doing this,
            # the original window contents would remain on the screen
            # and we would see the window text twice.
            self.view.chats.win.drop_all_stamps()
            self.view.msgs.win.drop_all_stamps()
            if not self.view.status.busy:
                self.view.status.win.drop_all_stamps()
            self.view.stdscr.erase()
            self.view.stdscr.noutrefresh()

            chat_width = round(cols * self.chat_size)
            msg_width = cols - chat_width
            self.view.chats.resize(rows, cols, chat_width)
            self.view.msgs.resize(rows, cols, msg_width)
            self.view.status.resize(rows, cols)
        self._render()
        self._draw_player()

    def recheck_background(self) -> None:
        """Re-read the background once the terminal has applied the new theme"""
        for delay in (0.3, 1.0):
            timer = Timer(delay, self.queue.put, [query_background])
            timer.daemon = True
            timer.start()

    def set_background(self, light: bool) -> None:
        self.queue.put(partial(self._set_background, light))

    def _set_background(self, light: bool) -> None:
        if colors.set_light(light):
            self._resize()

    def draw(self) -> None:
        while self.is_running:
            tasks: list[Callable[[], Any]] = []
            try:
                tasks.append(self.queue.get())
                while True:
                    tasks.append(self.queue.get_nowait())
            except Empty:
                pass
            except Exception:
                log.exception("Error happened in draw loop")
            for i, fun in enumerate(tasks):
                if not self.is_running:
                    break
                later = tasks[i + 1 :]
                renders = (self._render, self._render_chats, self._render_msgs)
                if fun in later or (fun in renders and self._resize in later):
                    continue
                try:
                    fun()
                except Exception:
                    log.exception("Error happened in draw loop")

    def present_error(self, msg: str) -> None:
        return self.update_status("Error", msg)

    def present_info(self, msg: str) -> None:
        return self.update_status("", msg)

    def update_status(self, level: str, msg: str) -> None:
        self.queue.put(partial(self._update_status, level, msg))

    def _show_held_error(self) -> None:
        if self.held_error and not self.view.status.busy:
            self.shown_error, self.held_error = self.held_error, ""
            self.status_until = time.monotonic() + STATUS_SECONDS
            self.view.status.draw(f"Error: {self.shown_error}")

    def _update_status(self, level: str, msg: str) -> None:
        if self.view.status.busy:
            if level:
                self.held_error = msg
            return
        text = f"{level}: {msg}" if level else msg
        recent = self.shown_error if time.monotonic() < self.status_until else ""
        if earlier := self.held_error or recent:
            text = f"{text} · Earlier error: {earlier}"
        self.held_error = self.shown_error = ""
        self.status_until = time.monotonic() + STATUS_SECONDS
        self.view.status.draw(text)
        if self.resume and not self.player.key:
            timer = Timer(STATUS_SECONDS + 0.1, self.render_player)
            timer.daemon = True
            timer.start()

    def render(self) -> None:
        self.queue.put(self._render)

    def _render(self) -> None:
        self._render_chats()
        self._render_msgs()

    def render_status(self) -> None:
        self.view.status.draw()

    def render_chats(self) -> None:
        self.queue.put(self._render_chats)

    def _render_chats(self) -> None:
        page_size = self.view.chats.page_size()
        chats = self.model.get_chats(page_size, MSGS_LEFT_SCROLL_THRESHOLD)
        selected_chat = self.model.current_chat - self.model.chats_top
        title = self.model.chats.title
        unread = self.tg.unread_chat_count
        event = self.last_event_label()
        self.view.set_title(
            fill_title(config.TERMINAL_TITLE_UNREAD, unread=unread, last_event=event)
            if unread or event
            else config.TERMINAL_TITLE or ""
        )
        if unread:
            full = f"{title} ({unread} unread)"
            title = full if len(full) < self.view.chats.w else f"{title} ({unread})"
        self.view.chats.draw(selected_chat, chats, title)

    def render_msgs(self) -> None:
        self.queue.put(self._render_msgs)

    def _render_msgs(self) -> None:
        current_msg_idx = self.model.get_current_chat_msg_idx()
        if current_msg_idx is None:
            return
        page = self.view.msgs.h - 1
        self.model.min_keep = 2 * page + 2
        msgs = self.model.fetch_msgs(
            current_position=current_msg_idx,
            page_size=2 * page,
            msgs_left_scroll_threshold=page,
        )
        chat = self.model.chats.chats[self.model.current_chat]
        self.hooks.request(chat)
        notes = self.hooks.note(chat["id"])
        pinned_msg = self.model.pinned_msg(chat["id"])
        pinned = ""
        if pinned_msg:
            pinned = parse_content(MsgProxy(pinned_msg), self.model.users)
            pinned = " ".join(pinned.split())
        self.view.msgs.draw(current_msg_idx, msgs, chat, notes, pinned)

    def chat_by_id(self, chat_id: int) -> dict[str, Any] | None:
        return next((c for c in self.model.chats.chats if c["id"] == chat_id), None)

    def sender_label(self, chat: dict[str, Any], sender: dict[str, Any]) -> str | None:
        if user_id := sender.get("user_id"):
            if self.model.is_me(user_id):
                return None
            return self.model.users.get_user_label(user_id)
        sender_chat = sender.get("chat_id", chat["id"])
        if sender_chat == chat["id"]:
            return chat["title"]
        return self.model.chats.title_of(sender_chat)

    def last_event_label(self) -> str:
        if not self.last_event:
            return ""
        chat_id, msg_id, is_reaction, text = self.last_event
        chat = self.chat_by_id(chat_id)
        if chat and is_reaction and chat.get("unread_reaction_count"):
            return text
        if chat and not is_reaction and msg_id > chat["last_read_inbox_message_id"]:
            return text
        self.last_event = None
        return ""

    def notify_for_message(self, chat_id: int, msg: MsgProxy) -> None:
        chat = self.chat_by_id(chat_id)
        if not chat or self.model.chats.is_muted(chat):
            return
        name = self.sender_label(chat, msg["sender_id"])
        if name is None:
            return

        text = msg.text_content if msg.is_text else msg.content_type
        if text and not msg.is_text and (caption := (msg.caption or "").strip()):
            text = f"{text} · {caption}"
        if text:
            preview = text.replace("\n", " ")
            self.last_event = (chat_id, msg["id"], False, f"{name}: {preview}")
            notify(text, title=name)

    def notify_for_reactions(
        self, chat_id: int, msg_id: int, reactions: list[dict[str, Any]]
    ) -> None:
        key = (chat_id, msg_id)
        seen = self.seen_reactions.pop(key, [])
        if reactions:
            self.seen_reactions[key] = reactions
        new = [reaction for reaction in reactions if reaction not in seen]
        chat = self.chat_by_id(chat_id)
        if not new or not chat or self.model.chats.is_muted(chat):
            return
        msg = self.model.msgs.get_message(chat_id, msg_id)
        preview = parse_content(MsgProxy(msg), self.model.users)[:60] if msg else ""
        quote = f" «{preview}»" if preview else ""
        for reaction in new:
            name = self.sender_label(chat, reaction.get("sender_id") or {})
            if name is None:
                continue
            emoji = reaction_label(reaction.get("type") or {})
            self.last_event = (chat_id, msg_id, True, f"{name} {emoji}{quote}")
            notify(f"reacted {emoji}{quote}", title=name)
        self.render_chats()

    def forget_reactions(self, chat_id: int) -> None:
        for key in [key for key in self.seen_reactions if key[0] == chat_id]:
            del self.seen_reactions[key]

    def refresh_current_chat(self, current_chat_id: int | None, chat_id: int) -> None:
        if current_chat_id is None:
            self.render_chats()
            return
        index = self.model.current_chat
        chats = self.model.chats.chats
        for i, chat in enumerate(chats):
            if chat["id"] == current_chat_id:
                self.model.current_chat = i
                break
        else:
            self.model.current_chat = min(index, max(len(chats) - 1, 0))
        self.render_chats()
        moved = index != self.model.current_chat
        gone = self.model.current_chat_id != current_chat_id
        if moved or gone or chat_id == current_chat_id:
            self.render_msgs()

    def render_chat(self, chat_id: int) -> None:
        page_size = self.view.chats.page_size()
        if self.model.is_chat_visible(chat_id, page_size):
            self.render_chats()
        self.render_msgs_of(chat_id)

    def render_msgs_of(self, chat_id: int | None) -> None:
        if chat_id is not None and chat_id == self.model.current_chat_id:
            self.render_msgs()


def is_free(key: str) -> bool:
    bound = (*chat_handler, *msg_handler)
    return (
        len(key) == 1
        and not key.isdigit()
        and not any(k.startswith(key) for k in bound)
    )


def free_key(name: str, default: str) -> str | None:
    key = getattr(config, name)
    if is_free(key):
        return key
    if is_free(default):
        log.warning("%s %r is taken or invalid, using %r", name, key, default)
        return default
    log.warning("%s %r and default %r are taken, %s is off", name, key, default, name)
    return None


bind(chat_handler, ["?"])(Controller.chat_commands)
bind(msg_handler, ["?"])(Controller.msg_commands)
PLAYER_KEY = free_key("PLAYER_KEY", ".")
if PLAYER_KEY:
    bind(chat_handler, [PLAYER_KEY])(Controller.player_menu)
    bind(msg_handler, [PLAYER_KEY])(Controller.player_menu)
PALETTE_KEY = free_key("PALETTE_KEY", ";")
if PALETTE_KEY:
    bind(chat_handler, [PALETTE_KEY])(Controller.chat_commands)
    bind(msg_handler, [PALETTE_KEY])(Controller.msg_commands)


def bind_msg_keys(keys: dict[str, str], setting: str = "MSG_KEYS") -> None:
    named = {f.__name__: f for f in msg_handler.values()} | unbound_msg_commands
    for key, name in (keys if isinstance(keys, dict) else {}).items():
        fun = named.get(name.replace(" ", "_")) if isinstance(name, str) else None
        valid = (
            isinstance(key, str)
            and 0 < len(key) <= views.MAX_KEYBINDING_LENGTH
            and not any(c.isdigit() for c in key)
        )
        taken = [k for k in msg_handler if k != key]
        taken += [k for k in views.MULTICHAR_KEYBINDINGS if k != key]
        if valid and len(key) > 1:
            taken += [k for k in chat_handler if k != key]
        clash = valid and any(k.startswith(key) or key.startswith(k) for k in taken)
        if fun is None or not valid or clash:
            log.warning("%s: can't bind %r to %r", setting, key, name)
            continue
        if old := msg_handler.get(key):
            unbound_msg_commands.setdefault(old.__name__, old)
        msg_handler[key] = fun
        if len(key) > 1 and key not in views.MULTICHAR_KEYBINDINGS:
            views.MULTICHAR_KEYBINDINGS.append(key)


def register_commands(specs: list[dict[str, Any]]) -> None:
    for spec in specs if isinstance(specs, list) else []:
        name = commands.spec_name(spec)
        taken = {f.__name__ for f in msg_handler.values()} | set(unbound_msg_commands)
        if name is None or name in taken:
            log.warning("COMMANDS: skipping %r", spec)
            continue

        def run(self: "Controller", _: int, spec: dict[str, Any] = spec) -> None:
            self.run_custom(spec)

        run.__name__ = name
        doc = spec.get("description") or spec["cmd"]
        run.__doc__ = " ".join(str(doc).split())
        unbound_msg_commands[name] = run
        if isinstance(key := spec.get("key"), str):
            bind_msg_keys({key: name}, "COMMANDS")


register_commands(config.COMMANDS)
bind_msg_keys(config.MSG_KEYS)


def insert_replied_msg(msg: MsgProxy) -> str:
    text = msg.text_content if msg.is_text else msg.content_type
    if not text:
        return ""
    return (
        "\n".join([f"{REPLY_MSG_PREFIX} {line}" for line in text.split("\n")])
        # adding line with whitespace so text editor could start editing from last line
        + "\n "
    )


def strip_replied_msg(msg: str) -> str:
    return "\n".join(
        [line for line in msg.split("\n") if not line.startswith(REPLY_MSG_PREFIX)]
    )


def reaction_choices(
    available: dict[str, Any], chosen: list[str], premium: bool
) -> list[str]:
    emojis = list(chosen)
    for key in ("top_reactions", "recent_reactions", "popular_reactions"):
        for item in available.get(key) or []:
            kind = item.get("type") or {}
            if kind.get("@type") != "reactionTypeEmoji":
                continue
            if item.get("needs_premium") and not premium:
                continue
            emoji = kind.get("emoji")
            if emoji and emoji not in emojis:
                emojis.append(emoji)
    return emojis


def emoji_name(emoji: str) -> str:
    names = (unicodedata.name(char, "").lower() for char in emoji)
    return " ".join(
        name for name in names if name and not name.startswith(("variation", "zero"))
    )


def cache_limit() -> int:
    if config.CACHE_SIZE is None:
        return 0
    try:
        size = parse_size(str(config.CACHE_SIZE))
    except (ValueError, KeyError, IndexError, OverflowError):
        size = 0
    if not 0 < size <= MAX_SIZE:
        log.warning("CACHE_SIZE must be like 5GB, got %r", config.CACHE_SIZE)
        return 0
    return size
