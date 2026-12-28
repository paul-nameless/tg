import base64
import logging
import os
import shutil
import sys
import time
from collections import defaultdict, namedtuple
from collections.abc import Callable, Iterable
from threading import Lock, RLock, Thread, Timer
from typing import Any, ClassVar

from tg import avatar, config
from tg.msg import MsgProxy
from tg.tdlib import (
    ChatAction,
    ChatType,
    SecretChatState,
    Tdlib,
    UserStatus,
    UserType,
    edited_text,
    get_chat_type,
    invite_link,
    is_muted,
    result_update,
    send_error,
    username,
)
from tg.utils import copy_to_clipboard, pretty_ts

log = logging.getLogger(__name__)

SERVER_LOAD_DELAY = 0.3
LOCAL_TIMEOUT = 2
SERVER_TIMEOUT = 30
RETRY_DELAY = 5
OPEN_DELAY = 0.5
KEEP_MSGS = 100
KEEP_OLDER = 50
KEEP_MAX = 1000
WINDOW = 50
PINS_TIMEOUT = 5
UNREAD_TIMEOUT = 5
MEMBERS_TIMEOUT = 5
AVATAR_TIMEOUT = 5
UNREAD_PAGES = 5
PINS_PAGES = 5


def first_unread(msgs: Iterable[dict[str, Any]], mark: int) -> int | None:
    unread = (m["id"] for m in msgs if m["id"] > mark and not m.get("is_outgoing"))
    return min(unread, default=None)


class Model:
    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.chats = ChatModel(tg)
        self.msgs = MsgModel(tg)
        self.users = UserModel(tg)
        self.current_chat = 0
        self.chats_top = 0
        self.playing: tuple[int, int] | None = None
        self.paused = False
        self.downloads: dict[int, tuple[int, int]] = {}
        self.streamed: set[int] = set()
        self.selected: dict[int, list[int]] = defaultdict(list)
        self.copied_msgs: tuple[int, list[int]] = (0, [])
        self.min_keep = 0
        self.pinned: dict[int, dict[str, Any] | None] = {}
        self.pinned_gen: dict[int, int] = defaultdict(int)
        self.detached: set[int] = set()
        self.unread_windows: set[int] = set()
        self.unread_jumps: dict[int, int] = {}
        self.held: dict[int, dict[int, dict[str, Any]]] = defaultdict(dict)
        self.loading: set[int] = set()
        self.history_end: set[int] = set()
        self.local_end: dict[int, int] = {}
        self.retry_at: dict[int, float] = {}
        self.shown_chat: int | None = None
        self.opened: int | None = None
        self.open_lock = Lock()
        self.stale: dict[int, set[int]] = defaultdict(set)
        self.on_msgs_loaded: Callable[[], None] = lambda: None
        self.msgs.on_loaded = lambda: self.on_msgs_loaded()
        self.users.chat_title = self.chats.title_of

    def pinned_msg(self, chat_id: int) -> dict[str, Any] | None:
        if chat_id in self.pinned:
            return self.pinned[chat_id]
        self.pinned[chat_id] = None
        gen = self.pinned_gen[chat_id]
        Thread(target=self._load_pinned, args=(chat_id, gen), daemon=True).start()
        return None

    def fetch_pinned(self, chat_id: int) -> dict[str, Any] | None:
        result = self.tg.get_chat_pinned_message(chat_id)
        try:
            result.wait(timeout=SERVER_TIMEOUT)
        except TimeoutError:
            return None
        return result_update(result) or None

    def fetch_pins(self, chat_id: int) -> list[dict[str, Any]] | None:
        pins: list[dict[str, Any]] = []
        from_id = 0
        for _ in range(PINS_PAGES):
            result = self.tg.search_pinned_messages(chat_id, from_id)
            try:
                result.wait(timeout=PINS_TIMEOUT)
            except TimeoutError:
                return pins or None
            if result.error:
                return pins or None
            found = result_update(result)
            pins += found.get("messages") or []
            from_id = found.get("next_from_message_id") or 0
            if not from_id:
                break
        return pins

    def _load_pinned(self, chat_id: int, gen: int) -> None:
        msg = self.fetch_pinned(chat_id)
        if msg and self.pinned_gen[chat_id] == gen:
            self.pinned[chat_id] = msg
            self.on_msgs_loaded()

    def forget_pinned(self, chat_id: int, msg_id: int | None = None) -> None:
        pinned = self.pinned.get(chat_id)
        if msg_id is None or (pinned and pinned["id"] == msg_id):
            self.pinned_gen[chat_id] += 1
            self.pinned.pop(chat_id, None)

    def is_playing(self, chat_id: int) -> bool:
        return self.playing is not None and self.playing[0] == chat_id

    def jump_to_msg(self, chat_id: int, msg_id: int) -> bool:
        if self.msgs.jump_to_msg_by_id(chat_id, msg_id):
            return True
        msgs = self._load_window(chat_id, msg_id)
        if not msgs or not any(msg["id"] == msg_id for msg in msgs):
            return False
        return self._show_window(chat_id, msgs, msg_id)

    def scrolled_back(self, chat_id: int) -> bool:
        with self.msgs.lock:
            ids = self.msgs.msg_ids[chat_id]
            if not ids:
                return False
            index = self.msgs.current_msgs.get(chat_id, 0)
            if ids[min(index, len(ids) - 1)] == self.unread_jumps.get(chat_id):
                return False
            return bool(index) or chat_id in self.detached

    def jump_to_loaded_unread(self, chat: dict[str, Any]) -> bool:
        chat_id, mark = chat["id"], chat["last_read_inbox_message_id"]
        with self.msgs.lock:
            ids = self.msgs.msg_ids[chat_id]
            loaded = self.msgs.msgs[chat_id].values()
            if ids and ids[-1] <= mark and (first := first_unread(loaded, mark)):
                self.unread_jumps[chat_id] = first
                return self.msgs.jump_to_msg_by_id(chat_id, first)
        return False

    def load_unread(
        self, chat: dict[str, Any], unchanged: Callable[[], bool] = lambda: True
    ) -> bool:
        chat_id, mark = chat["id"], chat["last_read_inbox_message_id"]
        msgs = self._load_from_mark(chat_id, mark)
        first = first_unread(msgs, mark)
        if first is None or not self._show_window(chat_id, msgs, first, unchanged):
            return False
        with self.msgs.lock:
            self.unread_jumps[chat_id] = first
            if chat_id in self.detached:
                self.unread_windows.add(chat_id)
        return True

    def _load_from_mark(self, chat_id: int, mark: int) -> list[dict[str, Any]]:
        """Load msgs around the read mark, or none when the first unread may be missing"""
        deadline = time.monotonic() + UNREAD_TIMEOUT
        # the mark is 0 in a chat that was never read, but TDLib takes 0 as the newest msg
        msgs = self._load_window(chat_id, mark or 1, UNREAD_TIMEOUT) or []
        for _ in range(UNREAD_PAGES):
            if chat_id != self.current_chat_id:
                return []
            if not msgs or msgs[-1]["id"] <= mark:
                return msgs
            oldest = msgs[-1]["id"]
            left = max(deadline - time.monotonic(), 0)
            page = self._load_window(chat_id, oldest, left, newer=0)
            if page is None:
                return []
            if not page:
                return msgs
            msgs += [msg for msg in page if msg["id"] < oldest]
        return msgs if msgs[-1]["id"] <= mark else []

    def _load_window(
        self,
        chat_id: int,
        msg_id: int,
        timeout: float = SERVER_TIMEOUT,
        newer: int = WINDOW // 2,
    ) -> list[dict[str, Any]] | None:
        if self.is_playing(chat_id):
            return None
        try:
            return self.msgs._history(
                chat_id,
                False,
                timeout=timeout,
                from_message_id=msg_id,
                offset=-newer,
                limit=WINDOW,
            )
        except (TimeoutError, RuntimeError):
            log.exception("Loading msgs around %s in chat %s failed", msg_id, chat_id)
            return None

    def _show_window(
        self,
        chat_id: int,
        msgs: list[dict[str, Any]],
        msg_id: int,
        unchanged: Callable[[], bool] = lambda: True,
    ) -> bool:
        with self.msgs.lock:
            if (
                chat_id != self.current_chat_id
                or self.is_playing(chat_id)
                or not unchanged()
            ):
                return False
            self.msgs.replace(chat_id, msgs, msg_id)
            self.unread_windows.discard(chat_id)
            self.history_end.discard(chat_id)
            self.local_end.pop(chat_id, None)
            self.held.pop(chat_id, None)
            if self._has_newest(chat_id):
                self.detached.discard(chat_id)
            else:
                self.detached.add(chat_id)
        return True

    def _has_newest(self, chat_id: int) -> bool:
        chat = next((c for c in self.chats.chats if c["id"] == chat_id), None)
        last = (chat or {}).get("last_message") or {}
        ids = self.msgs.msg_ids[chat_id]
        return bool(ids) and last.get("id", 0) <= ids[0]

    def reattach(self, chat_id: int) -> None:
        self.unread_windows.discard(chat_id)
        if chat_id in self.detached:
            self.detached.discard(chat_id)
            self.held.pop(chat_id, None)
            self.msgs.drop(chat_id)
            self.history_end.discard(chat_id)
            self.local_end.pop(chat_id, None)

    def _load_newer(self, chat_id: int) -> None:
        try:
            with self.msgs.lock:
                ids = self.msgs.msg_ids[chat_id]
                newest = ids[0] if ids else 0
                epoch = self.msgs.epoch[chat_id]
            if not newest:
                self.detached.discard(chat_id)
                return
            msgs = self.msgs._history(
                chat_id, False, from_message_id=newest, offset=-WINDOW, limit=WINDOW + 1
            )
            newer = [msg for msg in msgs if msg["id"] > newest]
            with self.msgs.lock:
                if self.msgs.epoch[chat_id] != epoch:
                    return
                self.msgs.add_newer(chat_id, newer)
                if not newer or self._has_newest(chat_id):
                    self.detached.discard(chat_id)
                    held = self.held.pop(chat_id, {})
                    loaded = self.msgs.msgs[chat_id]
                    fresh = [msg for i, msg in held.items() if i not in loaded]
                    self.msgs.add_newer(chat_id, fresh)
        except Exception:
            log.exception("Loading newer messages of chat %s failed", chat_id)
            self.retry_at[chat_id] = time.monotonic() + RETRY_DELAY
            retry = Timer(RETRY_DELAY, self.on_msgs_loaded)
            retry.daemon = True
            retry.start()
        finally:
            self.loading.discard(chat_id)
            self.on_msgs_loaded()

    def show_chat(self, chat_id: int) -> None:
        with self.open_lock:
            if self.opened is not None and self.opened != chat_id:
                self.tg.close_chat(self.opened)
                self.opened = None
        timer = Timer(OPEN_DELAY, self.open_chat, args=(chat_id,))
        timer.daemon = True
        timer.start()

    def open_chat(self, chat_id: int) -> None:
        try:
            with self.open_lock:
                if self.shown_chat != chat_id or self.opened == chat_id:
                    return
                if self.opened is not None:
                    self.tg.close_chat(self.opened)
                self.tg.open_chat(chat_id)
                self.opened = chat_id
            self.refresh_stale(chat_id)
        except Exception:
            log.exception("Opening chat %s failed", chat_id)

    def on_unloaded(self, chat_id: int, msg_ids: list[int]) -> None:
        with self.msgs.lock:
            self.stale[chat_id].update(
                i for i in msg_ids if self.msgs.is_cached(chat_id, i)
            )
        if chat_id == self.opened:
            self.refresh_stale(chat_id)

    def refresh_stale(self, chat_id: int) -> None:
        with self.msgs.lock:
            stale = self.stale.pop(chat_id, set())
            ids = sorted(i for i in stale if self.msgs.is_cached(chat_id, i))
            epoch = self.msgs.epoch[chat_id]
        if ids:
            Thread(
                target=self._refresh, args=(chat_id, ids, epoch), daemon=True
            ).start()

    def _refresh(self, chat_id: int, ids: list[int], epoch: int) -> None:
        try:
            result = self.tg.get_messages(chat_id, ids)
            result.wait(timeout=SERVER_TIMEOUT)
            if result.error:
                raise RuntimeError(f"getMessages: {result.error_info}")
            msgs = result_update(result).get("messages") or []
            if len(msgs) != len(ids):
                raise RuntimeError(f"getMessages returned {len(msgs)} msgs")
        except Exception:
            log.exception("Refreshing msgs %s of chat %s failed", ids, chat_id)
            with self.msgs.lock:
                self.stale[chat_id].update(ids)
            retry = Timer(RETRY_DELAY, self._retry_refresh, args=(chat_id,))
            retry.daemon = True
            retry.start()
            return
        with self.msgs.lock:
            if self.msgs.epoch[chat_id] != epoch:
                return
            for msg in msgs:
                if msg:
                    self.msgs.refresh_msg(chat_id, msg)
            gone = [i for i, msg in zip(ids, msgs) if not msg]
            if gone:
                self.msgs.remove_messages(chat_id, gone)
        self.on_msgs_loaded()

    def _retry_refresh(self, chat_id: int) -> None:
        if chat_id == self.opened:
            self.refresh_stale(chat_id)

    def get_me(self) -> dict[str, Any]:
        return self.users.get_me()

    def is_me(self, user_id: int) -> bool:
        return self.get_me()["id"] == user_id

    def chat_title(self, chat: dict[str, Any]) -> str:
        if self.is_me(chat["id"]):
            return config.SAVED_MESSAGES or chat["title"]
        return chat["title"]

    @property
    def current_chat_id(self) -> int | None:
        return self.chats.id_by_index(self.current_chat)

    def get_current_chat_msg_idx(self) -> int | None:
        chat_id = self.chats.id_by_index(self.current_chat)
        if chat_id is None:
            return None
        return self.msgs.current_msgs[chat_id]

    def fetch_msgs(
        self,
        current_position: int = 0,
        page_size: int = 10,
        msgs_left_scroll_threshold: int = 10,
    ) -> list[tuple[int, dict[str, Any]]]:
        chat_id = self.chats.id_by_index(self.current_chat)
        if chat_id is None:
            return []
        left, self.shown_chat = self.shown_chat, chat_id
        if left != chat_id:
            self.show_chat(chat_id)
        if left is not None and left != chat_id:
            if left in self.unread_windows:
                self.held.pop(left, None)
            else:
                self.reattach(left)
            self.trim_msgs(left)
        msgs_left = page_size - 1 - current_position
        offset = max(msgs_left_scroll_threshold - msgs_left, 0)
        limit = offset + page_size

        known = len(self.msgs.msg_ids[chat_id])
        if (
            chat_id in self.loading
            or chat_id in self.history_end
            or self.local_end.get(chat_id) == known
        ):
            msgs = self.msgs.local_msgs(chat_id, offset, limit)
        else:
            self.loading.add(chat_id)
            try:
                msgs = self.msgs.fetch_msgs(
                    chat_id, offset=offset, limit=limit, only_local=True
                )
            finally:
                self.loading.discard(chat_id)
            grew = len(self.msgs.msg_ids[chat_id]) > known
            if offset + limit > known and not grew:
                self.local_end[chat_id] = known
        short = offset + limit > len(self.msgs.msg_ids[chat_id])
        waiting = time.monotonic() < self.retry_at.get(chat_id, 0)
        idle = chat_id not in self.loading and chat_id not in self.history_end
        near_newest = current_position < msgs_left_scroll_threshold
        if chat_id in self.detached and near_newest and not waiting:
            if chat_id not in self.loading:
                self.loading.add(chat_id)
                Thread(target=self._load_newer, args=(chat_id,), daemon=True).start()
        elif short and idle and not waiting:
            self.loading.add(chat_id)
            Thread(
                target=self._load_from_server,
                args=(chat_id, offset, limit),
                daemon=True,
            ).start()
        return msgs

    def trim_msgs(self, chat_id: int, slack: int = 0, cap: int | None = None) -> None:
        if chat_id in self.loading or self.is_playing(chat_id):
            return
        cursor = self.msgs.current_msgs.get(chat_id, 0)
        keep = max(KEEP_MSGS, self.min_keep, cursor + KEEP_OLDER)
        if cap is not None and keep > cap:
            keep = KEEP_MSGS
        if self.msgs.trim(chat_id, keep, slack):
            self.history_end.discard(chat_id)
            self.local_end.pop(chat_id, None)

    def add_new_msg(self, chat_id: int, msg: dict[str, Any]) -> None:
        with self.msgs.lock:
            if chat_id in self.detached and msg.get("is_outgoing"):
                self.reattach(chat_id)
            if chat_id in self.detached:
                if (
                    chat_id in self.unread_windows
                    and chat_id != self.shown_chat
                    and chat_id not in self.loading
                ):
                    return
                self.held[chat_id][msg["id"]] = msg
                return
        shown = chat_id in (self.current_chat_id, self.shown_chat)
        if shown or chat_id in self.loading or self.msgs.msg_ids.get(chat_id):
            self.msgs.add_message(chat_id, msg)
            if not shown:
                self.trim_msgs(chat_id, slack=KEEP_MSGS, cap=KEEP_MAX)
            elif self.msgs.current_msgs.get(chat_id, 0) < KEEP_OLDER:
                self.trim_msgs(chat_id, slack=KEEP_MSGS)
        else:
            self.history_end.discard(chat_id)
            self.local_end.pop(chat_id, None)

    def _load_from_server(self, chat_id: int, offset: int, limit: int) -> None:
        added = False
        try:
            time.sleep(SERVER_LOAD_DELAY)
            if chat_id != self.current_chat_id:
                return
            msgs = self.msgs.load_more(chat_id, offset, limit)
            added = msgs != [] or chat_id not in self.history_end
            if msgs == []:
                self.history_end.add(chat_id)
        except Exception:
            log.exception("Loading messages of chat %s failed", chat_id)
            self.retry_at[chat_id] = time.monotonic() + RETRY_DELAY
            retry = Timer(RETRY_DELAY, self.on_msgs_loaded)
            retry.daemon = True
            retry.start()
        finally:
            self.loading.discard(chat_id)
            if chat_id != self.current_chat_id:
                self.trim_msgs(chat_id)
        if added:
            self.on_msgs_loaded()

    @property
    def current_msg(self) -> dict[str, Any]:
        chat_id = self.chats.id_by_index(self.current_chat)
        if chat_id is None:
            return {}
        current_msg = self.msgs.current_msgs[chat_id]
        log.debug("current-msg: %s", current_msg)
        msg_id = self.msgs.msg_ids[chat_id][current_msg]
        return self.msgs.msgs[chat_id][msg_id]

    @property
    def current_msg_id(self) -> int:
        return self.current_msg["id"]

    def jump_bottom(self) -> bool:
        res = False
        if chat_id := self.chats.id_by_index(self.current_chat):
            if chat_id in self.detached:
                self.reattach(chat_id)
                self.view_all_msgs()
                return True
            res = self.msgs.jump_bottom(chat_id)
        self.view_current_msg()
        return res

    def set_current_chat_by_id(self, chat_id: int) -> bool:
        idx = next(
            (i for i, chat in enumerate(self.chats.chats) if chat["id"] == chat_id),
            None,
        )
        return idx is not None and self.set_current_chat(idx)

    def set_current_chat(self, chat_idx: int) -> bool:
        if 0 <= chat_idx < len(self.chats.chats):
            self.current_chat = chat_idx
            return True
        return False

    def next_chat(self, step: int = 1) -> bool:
        new_idx = self.current_chat + step
        if new_idx < len(self.chats.chats):
            self.current_chat = new_idx
            return True
        return False

    def prev_chat(self, step: int = 1) -> bool:
        if self.current_chat == 0:
            return False
        self.current_chat = max(0, self.current_chat - step)
        return True

    def first_chat(self) -> bool:
        if self.current_chat != 0:
            self.current_chat = 0
            return True
        return False

    def view_current_msg(self) -> None:
        msg = MsgProxy(self.current_msg)
        msg_id = msg["id"]
        if chat_id := self.chats.id_by_index(self.current_chat):
            self.tg.view_messages(chat_id, [msg_id])

    def view_all_msgs(self) -> None:
        chat = self.chats.chats[self.current_chat]
        chat_id = chat["id"]
        # Handle case where chat might not have last_message
        if "last_message" in chat and chat["last_message"] is not None:
            msg_id = chat["last_message"]["id"]
            self.tg.view_messages(chat_id, [msg_id])

    def next_msg(self, step: int = 1) -> bool:
        chat_id = self.chats.id_by_index(self.current_chat)
        if not chat_id:
            return False
        is_next = self.msgs.next_msg(chat_id, step)
        self.view_current_msg()
        return is_next

    def prev_msg(self, step: int = 1) -> bool:
        chat_id = self.chats.id_by_index(self.current_chat)
        if not chat_id:
            return False
        is_prev = self.msgs.prev_msg(chat_id, step)
        if is_prev:
            self.view_current_msg()
        return is_prev

    def get_chats(self, page_size: int, threshold: int) -> list[dict[str, Any]]:
        last_row = max(page_size - threshold, 0)
        current, top = self.current_chat, self.chats_top
        if current < top:
            top = 0 if top - current > 1 and current <= last_row else current
        end = max(len(self.chats.chats) - 1 - last_row, 0)
        self.chats_top = max(min(top, end), current - last_row, 0)
        offset = self.chats_top
        return self.chats.fetch_chats(offset=offset, limit=offset + page_size)

    def is_chat_visible(self, chat_id: int, page_size: int) -> bool:
        shown = self.chats.chats[self.chats_top : self.chats_top + page_size]
        return any(chat["id"] == chat_id for chat in shown)

    def send_message(self, text: str, mentions: dict[str, int] | None = None) -> str:
        chat_id = self.chats.id_by_index(self.current_chat)
        if chat_id is None:
            return "no chat selected"
        # order is matter: this should be before send_message
        # otherwise it will view message that was sent
        self.view_all_msgs()
        return send_error(self.tg.send_message(chat_id, text, mentions=mentions))

    def group_members(self, chat: dict[str, Any]) -> list[int]:
        chat_type = get_chat_type(chat)
        if chat_type == ChatType.chatTypeBasicGroup:
            result = self.tg.get_basic_group_full_info(chat["type"]["basic_group_id"])
        elif chat_type == ChatType.chatTypeSupergroup:
            result = self.tg.get_supergroup_members(chat["type"]["supergroup_id"])
        else:
            return []
        try:
            result.wait(timeout=MEMBERS_TIMEOUT)
        except TimeoutError:
            return []
        members = result_update(result).get("members") or []
        return [
            sender["user_id"]
            for member in members
            if (sender := member.get("member_id") or {}).get("@type")
            == "messageSenderUser"
            and not self.is_me(sender["user_id"])
        ]

    def can_post_in_channel(self, chat: dict[str, Any]) -> bool:
        result = self.tg.get_supergroup(chat["type"]["supergroup_id"])
        result.wait()
        if result.error or not result.update:
            log.error("get supergroup error: %s", result.error_info)
            return False
        status = result.update.get("status", {})
        if status.get("@type") == "chatMemberStatusCreator":
            return True
        if status.get("@type") == "chatMemberStatusAdministrator":
            return bool(status.get("rights", {}).get("can_post_messages"))
        return False

    def msg_properties(self, chat_id: int, msg_id: int) -> dict[str, Any]:
        result = self.tg.get_message_properties(chat_id, msg_id)
        result.wait()
        if result.error or not result.update:
            log.error("get message properties error: %s", result.error_info)
            return {}
        return result.update

    def delete_msgs(self) -> bool:
        chat_id = self.chats.id_by_index(self.current_chat)
        if not chat_id:
            return False
        message_ids = list(self.selected[chat_id])
        if not message_ids:
            selected_msg = self.msgs.current_msgs[chat_id]
            message_ids = [self.msgs.msg_ids[chat_id][selected_msg]]

        revoke = True
        for msg_id in message_ids:
            props = self.msg_properties(chat_id, msg_id)
            if not props.get("can_be_deleted_for_all_users"):
                revoke = False
                if not props.get("can_be_deleted_only_for_self"):
                    return False

        log.info(f"Deleting msg from the chat {chat_id}: {message_ids}")
        self.tg.delete_messages(chat_id, message_ids, revoke=revoke)
        return True

    def forward_msgs(self) -> bool:
        chat_id = self.chats.id_by_index(self.current_chat)
        if not chat_id:
            return False
        from_chat_id, msg_ids = self.copied_msgs
        if not msg_ids:
            return False
        for msg_id in msg_ids:
            props = self.msg_properties(from_chat_id, msg_id)
            if not props.get("can_be_forwarded"):
                return False

        self.tg.forward_messages(chat_id, from_chat_id, msg_ids)
        self.copied_msgs = (0, [])
        return True

    def copy_msgs_text(self) -> bool:
        """Copies current msg text or path to file if it's file"""
        buffer = []

        from_chat_id, msg_ids = self.copied_msgs
        if not msg_ids:
            return False
        for msg_id in msg_ids:
            _msg = self.msgs.get_message(from_chat_id, msg_id)
            if not _msg:
                return False
            msg = MsgProxy(_msg)
            if msg.file_id and msg.local_path and msg.is_downloaded:
                buffer.append(msg.local_path)
            elif msg.is_text:
                buffer.append(msg.text_content)
        copy_to_clipboard("\n".join(buffer))
        return True

    def copy_files(self, chat_id: int, msg_ids: list[int], dest_dir: str) -> bool:
        is_copied = False
        for msg_id in msg_ids:
            _msg = self.msgs.get_message(chat_id, msg_id)
            if not _msg:
                return False
            msg = MsgProxy(_msg)
            if msg.file_id and msg.local_path and msg.is_downloaded:
                file_path = msg.local_path
                shutil.copy2(file_path, dest_dir)
                is_copied = True
        return is_copied

    def get_private_chat_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        user_id = chat["id"]
        user = self.users.get_user(user_id)
        user_info = self.users.get_user_full_info(user_id)
        status = self.users.get_status(user_id)
        return {
            chat["title"]: status,
            "Username": username(user),
            "Phone": user.get("phone_number", ""),
            "Bio": (user_info.get("bio") or {}).get("text", ""),
        }

    def get_basic_group_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        group_id = chat["type"]["basic_group_id"]
        result = self.tg.get_basic_group_full_info(group_id)
        result.wait()
        chat_info = result_update(result)
        basic = self.tg.get_basic_group(group_id)
        basic.wait()
        basic_info = result_update(basic)
        return {
            chat["title"]: f"{basic_info.get('member_count', 0)} members",
            "Info": chat_info.get("description", ""),
            "Share link": invite_link(chat_info),
        }

    def get_supergroup_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        result = self.tg.get_supergroup_full_info(chat["type"]["supergroup_id"])
        result.wait()
        chat_info = result_update(result)
        return {
            chat["title"]: f"{chat_info.get('member_count', 0)} members",
            "Info": chat_info.get("description", ""),
            "Share link": invite_link(chat_info),
        }

    def get_channel_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        result = self.tg.get_supergroup_full_info(chat["type"]["supergroup_id"])
        result.wait()
        chat_info = result_update(result)
        return {
            chat["title"]: f"{chat_info.get('member_count', 0)} subscribers",
            "Info": chat_info.get("description", ""),
            "Share link": invite_link(chat_info),
        }

    def get_secret_chat_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        result = self.tg.get_secret_chat(chat["type"]["secret_chat_id"])
        result.wait()
        chat_info = result_update(result)
        enc_key = base64.b64decode(chat_info.get("key_hash", ""))[:32].hex()
        hex_key = " ".join([enc_key[i : i + 2] for i in range(0, len(enc_key), 2)])

        state = "Unknown"
        try:
            state = SecretChatState[chat_info["state"]["@type"]].value
        except KeyError:
            pass

        user_id = chat_info["user_id"]
        user_info = self.get_user_info(user_id)

        return {**user_info, "State": state, "Encryption Key": hex_key}

    def sender_photo(self, sender_id: int) -> dict[str, Any] | None:
        """Photo of a msg sender, who is a user or a chat"""
        if sender_id > 0:
            return self.users.get_user(sender_id).get("profile_photo")
        chats = [*self.chats.chats, *self.chats.inactive_chats.values()]
        return next((c.get("photo") for c in chats if c["id"] == sender_id), None)

    def photo_path(self, photo: dict[str, Any] | None) -> str:
        """Path of a user's or chat's photo, downloaded if it is not there yet"""
        file = avatar.photo_file(photo)
        local = file.get("local") or {}
        path = local.get("path") or ""
        if local.get("is_downloading_completed") and os.path.isfile(path):
            return path
        if not file.get("id"):
            return ""
        result = self.tg.download_file(file["id"], priority=32, synchronous=True)
        try:
            result.wait(timeout=AVATAR_TIMEOUT)
        except TimeoutError:
            return ""
        local = result_update(result).get("local") or {}
        if not local.get("is_downloading_completed"):
            return ""
        return local.get("path") or ""

    def get_chat_info(self, chat: dict[str, Any]) -> dict[str, Any]:
        chat_type = get_chat_type(chat)
        if chat_type is None:
            return {}

        handlers = {
            ChatType.chatTypePrivate: self.get_private_chat_info,
            ChatType.chatTypeBasicGroup: self.get_basic_group_info,
            ChatType.chatTypeSupergroup: self.get_supergroup_info,
            ChatType.channel: self.get_channel_info,
            ChatType.chatTypeSecret: self.get_secret_chat_info,
        }

        info = handlers.get(chat_type, lambda _: {})(chat)

        info.update({"Type": chat_type.value, "Chat Id": chat["id"]})
        return info

    def get_user_info(self, user_id: int) -> dict[str, Any]:
        name = self.users.get_user_label(user_id)
        status = self.users.get_status(user_id)
        user = self.users.get_user(user_id)
        user_info = self.users.get_user_full_info(user_id)
        user_type = "Unknown"
        try:
            user_type = UserType[user["type"]["@type"]].value
        except KeyError:
            pass
        info = {
            name: status,
            "Username": username(user),
            "Bio": (user_info.get("bio") or {}).get("text", ""),
            "Phone": user.get("phone_number", ""),
            "User Id": user_id,
            "Type": user_type,
        }
        return info


CHATS_PAGE_SIZE = 100


def is_main_list(position: dict[str, Any]) -> bool:
    return position.get("list", {}).get("@type", "chatListMain") == "chatListMain"


def main_list_order(positions: list[dict[str, Any]]) -> str:
    for position in positions:
        if is_main_list(position):
            return str(position["order"])
    return "0"


class ChatModel:
    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.chats: list[dict[str, Any]] = []
        self.inactive_chats: dict[int, dict[str, Any]] = {}
        self.other_titles: dict[int, str] = {}
        self.chat_ids: set[int] = set()
        self.have_full_chat_list = False
        self.chats_limit = 0
        self.title: str = "Chats"
        self.found_chats: list[int] = []
        self.found_chat_idx: int = 0
        self.scopes_muted: dict[str, bool] = {}

    def is_muted(self, chat: dict[str, Any]) -> bool:
        return is_muted(chat, self.scope_muted)

    def scope_muted(self, scope: str) -> bool:
        if scope not in self.scopes_muted:
            result = self.tg.get_scope_notification_settings(scope)
            result.wait()
            self.scopes_muted[scope] = result_update(result).get("mute_for", 0) > 0
        return self.scopes_muted[scope]

    def next_found_chat(self, backwards: bool = False) -> int:
        new_idx = self.found_chat_idx + (-1 if backwards else 1)
        new_idx %= len(self.found_chats)

        self.found_chat_idx = new_idx

        return self.found_chats[new_idx]

    def id_by_index(self, index: int) -> int | None:
        if index >= len(self.chats):
            return None
        return self.chats[index]["id"]

    def fetch_chats(self, offset: int = 0, limit: int = 10) -> list[dict[str, Any]]:
        if offset + limit > len(self.chats):
            self._load_next_chats()

        return self.chats[offset:limit]

    def _load_next_chats(self) -> None:
        """
        https://core.telegram.org/tdlib/getting-started#getting-the-lists-of-chats
        """
        if self.have_full_chat_list:
            return
        self.chats_limit += CHATS_PAGE_SIZE
        result = self.tg.get_chats(limit=self.chats_limit)

        result.wait()
        if result.error:
            log.error(f"get chat ids error: {result.error_info}")
            return

        chat_ids = result_update(result).get("chat_ids", [])
        if len(chat_ids) < self.chats_limit:
            self.have_full_chat_list = True

        pending = [
            self.tg.get_chat(chat_id)
            for chat_id in chat_ids
            if chat_id not in self.chat_ids and chat_id not in self.inactive_chats
        ]
        for result in pending:
            result.wait()
            if result.error:
                log.error(f"get chat error: {result.error_info}")
            elif chat := result_update(result):
                self.add_chat(chat)

    def add_chat(self, chat: dict[str, Any]) -> None:
        chat_id = chat["id"]
        if chat_id in self.chat_ids:
            return

        if "order" not in chat:
            chat["order"] = main_list_order(chat.get("positions", []))

        if int(chat["order"]) == 0:
            self.inactive_chats[chat_id] = chat
            return
        self.chat_ids.add(chat_id)
        self.chats.append(chat)
        self._sort_chats()

    def _sort_chats(self) -> None:
        self.chats = sorted(
            self.chats,
            # recommended chat order, for more info see
            # https://core.telegram.org/tdlib/getting-started#getting-the-lists-of-chats
            key=lambda it: (int(it["order"]), it["id"]),
            reverse=True,
        )

    def title_of(self, chat_id: int) -> str:
        for chat in self.chats:
            if chat["id"] == chat_id:
                return chat["title"]
        if chat := self.inactive_chats.get(chat_id):
            return chat["title"]
        if chat_id not in self.other_titles:
            result = self.tg.get_chat(chat_id)
            try:
                result.wait(timeout=LOCAL_TIMEOUT)
            except TimeoutError:
                log.warning("getChat of chat %s timed out", chat_id)
            self.other_titles[chat_id] = result_update(result).get("title", "")
        return self.other_titles[chat_id]

    def update_chat(self, chat_id: int, **updates: Any) -> bool:
        for i, chat in enumerate(self.chats):
            if chat["id"] != chat_id:
                continue
            chat.update(updates)
            if int(chat["order"]) == 0:
                self.inactive_chats[chat_id] = chat
                self.chat_ids.discard(chat_id)
                self.chats = [_chat for _chat in self.chats if _chat["id"] != chat_id]
                log.info(f"Removing chat '{chat['title']}'")
            else:
                self._sort_chats()
                log.debug("Updated chat with keys %s", list(updates))
            return True

        if _chat := self.inactive_chats.get(chat_id):
            _chat.update(updates)
            if int(_chat["order"]) != 0:
                del self.inactive_chats[chat_id]
                self.add_chat(_chat)
                log.debug(f"Marked chat '{_chat['title']}' as active")
                return True
            return False

        log.warning(f"Can't find chat {chat_id} in existing chats")
        return False


class MsgModel:
    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.msgs: dict[int, dict[int, dict]] = defaultdict(dict)
        self.current_msgs: dict[int, int] = defaultdict(int)
        self.not_found: set[tuple[int, int]] = set()
        self.msg_ids: dict[int, list[int]] = defaultdict(list)
        self.lock = RLock()
        self.replies: dict[tuple[int, int], dict[str, Any]] = {}
        self.fetching: set[tuple[int, int]] = set()
        self.on_loaded: Callable[[], None] = lambda: None
        self.epoch: dict[int, int] = defaultdict(int)

    def replace(self, chat_id: int, msgs: list[dict[str, Any]], current: int) -> None:
        with self.lock:
            self.drop(chat_id)
            for msg in msgs:
                self.msgs[chat_id][msg["id"]] = msg
            ids = sorted(self.msgs[chat_id], reverse=True)
            self.msg_ids[chat_id] = ids
            self.current_msgs[chat_id] = ids.index(current) if current in ids else 0

    def drop(self, chat_id: int) -> None:
        with self.lock:
            self.epoch[chat_id] += 1
            self.msgs[chat_id] = {}
            self.msg_ids[chat_id] = []
            self.current_msgs[chat_id] = 0
            for key in [key for key in list(self.replies) if key[0] == chat_id]:
                self.replies.pop(key, None)

    def add_newer(self, chat_id: int, msgs: list[dict[str, Any]]) -> None:
        if not msgs:
            return
        with self.lock:
            ids = self.msg_ids[chat_id]
            selected = ids[self.current_msgs[chat_id]] if ids else None
            for msg in msgs:
                self.msgs[chat_id][msg["id"]] = msg
            self.msg_ids[chat_id] = sorted(self.msgs[chat_id], reverse=True)
            if selected is not None:
                self.current_msgs[chat_id] = self.msg_ids[chat_id].index(selected)

    def jump_to_msg_by_id(self, chat_id: int, msg_id: int) -> bool:
        ids = self.msg_ids[chat_id]
        if msg_id not in ids:
            return False
        self.current_msgs[chat_id] = ids.index(msg_id)
        return True

    def next_msg(self, chat_id: int, step: int = 1) -> bool:
        current_msg = self.current_msgs[chat_id]
        if current_msg == 0:
            return False
        self.current_msgs[chat_id] = max(0, current_msg - step)
        return True

    def jump_bottom(self, chat_id: int) -> bool:
        if self.current_msgs[chat_id] == 0:
            return False
        self.current_msgs[chat_id] = 0
        return True

    def prev_msg(self, chat_id: int, step: int = 1) -> bool:
        new_idx = self.current_msgs[chat_id] + step
        if new_idx < len(self.msg_ids[chat_id]):
            self.current_msgs[chat_id] = new_idx
            return True
        return False

    def get_message(self, chat_id: int, msg_id: int) -> dict | None:
        if (chat_id, msg_id) in self.not_found:
            return None
        if msg := self.msgs[chat_id].get(msg_id):
            return msg
        result = self.tg.get_message(chat_id, msg_id)
        result.wait()
        if result.error:
            self.not_found.add((chat_id, msg_id))
            return None
        return result.update

    def reply_message(self, chat_id: int, msg_id: int) -> dict[str, Any] | None:
        key = (chat_id, msg_id)
        if msg := self.msgs[chat_id].get(msg_id) or self.replies.get(key):
            return msg
        if key in self.not_found or key in self.fetching:
            return None
        self.fetching.add(key)
        Thread(target=self._fetch_reply, args=key, daemon=True).start()
        return None

    def _fetch_reply(self, chat_id: int, msg_id: int) -> None:
        found = False
        try:
            result = self.tg.get_message(chat_id, msg_id)
            result.wait(timeout=SERVER_TIMEOUT)
            if result.error:
                self.not_found.add((chat_id, msg_id))
            else:
                self.replies[(chat_id, msg_id)] = result_update(result)
                found = True
        except Exception:
            log.exception("Loading reply %s of chat %s failed", msg_id, chat_id)
        finally:
            self.fetching.discard((chat_id, msg_id))
        if found:
            self.on_loaded()

    def _selected_id(self, chat_id: int) -> int | None:
        ids = self.msg_ids[chat_id]
        index = self.current_msgs[chat_id]
        return ids[index] if 0 < index < len(ids) else None

    def _reselect(self, chat_id: int, selected: int | None) -> None:
        if selected is None:
            return
        ids = self.msg_ids[chat_id]
        if selected in ids:
            self.current_msgs[chat_id] = ids.index(selected)
        else:
            newer = sum(1 for msg_id in ids if msg_id > selected)
            self.current_msgs[chat_id] = max(min(newer, len(ids) - 1), 0)

    def remove_messages(self, chat_id: int, msg_ids: list[int]) -> None:
        log.debug("removing msgs %s", msg_ids)
        with self.lock:
            selected = self._selected_id(chat_id)
            for msg_id in msg_ids:
                try:
                    self.msg_ids[chat_id].remove(msg_id)
                except ValueError:
                    pass
                self.msgs[chat_id].pop(msg_id, None)
                self.replies.pop((chat_id, msg_id), None)
            self._reselect(chat_id, selected)

    def add_message(self, chat_id: int, msg: dict[str, Any]) -> None:
        msg_id = msg["id"]
        with self.lock:
            if msg_id in self.msgs[chat_id]:
                self.msgs[chat_id][msg_id] = msg
                return
            ids = self.msg_ids[chat_id]
            selected = self._selected_id(chat_id)
            self.msgs[chat_id][msg_id] = msg
            ids.insert(0, msg_id)
            if len(ids) >= 2 and msg_id < ids[1]:
                self.msg_ids[chat_id].sort(reverse=True)
            self._reselect(chat_id, selected)

    def trim(self, chat_id: int, keep: int, slack: int = 0) -> bool:
        with self.lock:
            ids = self.msg_ids.get(chat_id)
            if not ids or len(ids) <= keep + slack:
                return False
            for key in [key for key in list(self.replies) if key[0] == chat_id]:
                self.replies.pop(key, None)
            chat_msgs = self.msgs[chat_id]
            for msg_id in ids[keep:]:
                chat_msgs.pop(msg_id, None)
            del ids[keep:]
            if self.current_msgs.get(chat_id, 0) >= keep:
                self.current_msgs[chat_id] = 0
            return True

    def update_msg_content_opened(self, chat_id: int, msg_id: int) -> None:
        msg = self.msgs[chat_id].get(msg_id)
        if not msg:
            return
        msg_proxy = MsgProxy(msg)
        if msg_proxy.content_type == "voice":
            msg_proxy.is_listened = True
        elif msg_proxy.content_type == "recording":
            msg_proxy.is_viewed = True
        # TODO: start the TTL timer for self-destructing messages
        # that is the last case to implement
        # https://core.telegram.org/tdlib/docs/classtd_1_1td__api_1_1update_message_content_opened.html

    def is_cached(self, chat_id: int, msg_id: int) -> bool:
        return msg_id in self.msgs.get(chat_id, {}) or (chat_id, msg_id) in self.replies

    def refresh_msg(self, chat_id: int, msg: dict[str, Any]) -> None:
        msg_id = msg["id"]
        for old in (
            self.msgs[chat_id].get(msg_id),
            self.replies.get((chat_id, msg_id)),
        ):
            if old is not None:
                old.update(msg)
                for key in old.keys() - msg.keys():
                    del old[key]

    def update_msg(self, chat_id: int, msg_id: int, **fields: Any) -> None:
        msg = self.msgs[chat_id].get(msg_id) or self.replies.get((chat_id, msg_id))
        if not msg:
            return
        msg.update(fields)

    def _history(
        self,
        chat_id: int,
        only_local: bool,
        timeout: float = SERVER_TIMEOUT,
        **params: Any,
    ) -> list[dict]:
        result = self.tg.get_chat_history(chat_id, only_local=only_local, **params)
        try:
            result.wait(timeout=LOCAL_TIMEOUT if only_local else timeout)
        except TimeoutError:
            log.warning("getChatHistory of chat %s timed out", chat_id)
            if only_local:
                return []
            raise
        if result.error and not only_local:
            raise RuntimeError(f"getChatHistory: {result.error_info}")
        return result_update(result).get("messages") or []

    def _fetch_msgs_until_limit(
        self, chat_id: int, offset: int = 0, limit: int = 10, only_local: bool = False
    ) -> list[dict[str, Any]]:
        if self.msgs[chat_id]:
            messages = self._history(
                chat_id,
                only_local,
                from_message_id=self.msg_ids[chat_id][-1],
                limit=len(self.msg_ids[chat_id]) + limit,
            )
        else:
            messages = self._history(
                chat_id,
                only_local,
                offset=len(self.msg_ids[chat_id]),
                limit=len(self.msg_ids[chat_id]) + limit,
            )
        if not messages:
            return []

        # tdlib could doesn't guarantee number of messages, so we need to
        # send another request on demand
        # see https://github.com/tdlib/td/issues/168
        for _ in range(3):
            if len(messages) >= limit + offset:
                break
            try:
                more = self._history(
                    chat_id,
                    only_local,
                    from_message_id=messages[-1]["id"],
                    limit=len(self.msg_ids[chat_id]) + limit,
                )
            except (TimeoutError, RuntimeError):
                break
            if not more:
                break
            messages += more

        return messages

    def fetch_msgs(
        self, chat_id: int, offset: int = 0, limit: int = 10, only_local: bool = False
    ) -> list[tuple[int, dict[str, Any]]]:
        self.load_more(chat_id, offset, limit, only_local)
        return self.local_msgs(chat_id, offset, limit)

    def load_more(
        self, chat_id: int, offset: int, limit: int, only_local: bool = False
    ) -> list[dict[str, Any]] | None:
        if offset + limit <= len(self.msg_ids[chat_id]):
            return None
        epoch = self.epoch[chat_id]
        msgs = self._fetch_msgs_until_limit(chat_id, offset, offset + limit, only_local)
        with self.lock:
            if self.epoch[chat_id] != epoch:
                return None
            for msg in msgs:
                self.add_message(chat_id, msg)
        return msgs

    def local_msgs(
        self, chat_id: int, offset: int, limit: int
    ) -> list[tuple[int, dict[str, Any]]]:
        with self.lock:
            ids = self.msg_ids[chat_id][offset : offset + limit]
            return [
                (i + offset, self.msgs[chat_id][msg_id]) for i, msg_id in enumerate(ids)
            ]

    def edit_message(
        self, chat_id: int, message_id: int, old: dict[str, Any], text: str
    ) -> str:
        log.info("Editing msg")
        return send_error(
            self.tg.edit_message_text(chat_id, message_id, edited_text(old, text))
        )


User = namedtuple("User", ["id", "name", "status", "order"])


class UserModel:
    types: ClassVar[dict[str, str]] = {
        "userTypeUnknown": "unknown",
        "userTypeBot": "bot",
        "userTypeDeleted": "deleted",
        "userTypeRegular": "regular",
    }

    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.me: dict[str, Any] = {}
        self.users: dict[int, dict] = {}
        self.groups: dict[int, dict] = {}
        self.supergroups: dict[int, dict] = {}
        self.actions: dict[int, dict] = {}
        self.not_found: set[int] = set()
        self.contacts: dict[str, Any] = {}
        self.chat_title: Callable[[int], str] = lambda chat_id: ""

    def get_me(self) -> dict[str, Any]:
        if self.me:
            return self.me
        result = self.tg.get_me()
        result.wait()
        if result.error:
            log.error(f"get myself error: {result.error_info}")
            return {}
        self.me = result_update(result)
        return self.me

    def get_user_action(self, chat_id: int) -> tuple[int | None, str | None]:
        action = self.actions.get(chat_id)
        if action is None:
            return None, None
        action_type = action["action"]["@type"]
        user_id = action["sender_id"].get("user_id")
        try:
            return user_id, ChatAction[action_type].value
        except KeyError:
            log.error(f"ChatAction type {action_type} not implemented")
        return None, None

    def set_status(self, user_id: int, status: dict[str, Any]) -> None:
        if user := self.users.get(user_id):
            user["status"] = status

    def update_user(self, user: dict[str, Any]) -> None:
        if full_info := self.users.get(user["id"], {}).get("full_info"):
            user = {**user, "full_info": full_info}
        self.users[user["id"]] = user
        self.not_found.discard(user["id"])

    def get_status(self, user_id: int) -> str:
        if user_id not in self.users:
            return ""
        if self.is_bot(user_id):
            return "bot"
        user_status = self.users[user_id]["status"]

        try:
            status = UserStatus[user_status["@type"]]
        except KeyError:
            log.error(f"UserStatus type {user_status} not implemented")
            return ""

        if status == UserStatus.userStatusEmpty:
            return ""
        elif status == UserStatus.userStatusOnline:
            expires = user_status["expires"]
            if expires < time.time():
                return ""
            return status.value
        elif status == UserStatus.userStatusOffline:
            was_online = user_status["was_online"]
            ago = pretty_ts(was_online)
            return f"last seen {ago}"
        return f"last seen {status.value}"

    def get_user_status_order(self, user_id: int) -> int:
        if user_id not in self.users:
            return sys.maxsize
        user_status = self.users[user_id]["status"]

        try:
            status = UserStatus[user_status["@type"]]
        except KeyError:
            log.error(f"UserStatus type {user_status} not implemented")
            return sys.maxsize
        if status == UserStatus.userStatusOnline:
            return 0
        elif status == UserStatus.userStatusOffline:
            was_online = user_status["was_online"]
            return time.time() - was_online
        order = {
            UserStatus.userStatusRecently: 1,
            UserStatus.userStatusLastWeek: 2,
            UserStatus.userStatusLastMonth: 3,
        }
        return order.get(status, sys.maxsize)

    def is_bot(self, user_id: int) -> bool:
        user = self.get_user(user_id)
        return bool(user) and user["type"]["@type"] == "userTypeBot"

    def is_online(self, user_id: int) -> bool:
        user = self.get_user(user_id)
        return (
            bool(user)
            and user["type"]["@type"] != "userTypeBot"
            and user["status"]["@type"] == "userStatusOnline"
            and user["status"]["expires"] > time.time()
        )

    def get_user_full_info(self, user_id: int) -> dict[str, Any]:
        user = self.get_user(user_id)
        if not user:
            return user
        if user.get("full_info"):
            return user["full_info"]

        result = self.tg.get_user_full_info(user_id)
        result.wait()
        if result.error:
            log.warning(f"get user full info error: {result.error_info}")
            return {}
        user["full_info"] = result_update(result)
        return user["full_info"]

    def get_user(self, user_id: int) -> dict[str, Any]:
        if user_id in self.not_found:
            return {}
        if user_id in self.users:
            return self.users[user_id]
        result = self.tg.get_user(user_id)
        result.wait()
        if result.error:
            log.warning(f"get user error: {result.error_info}")
            self.not_found.add(user_id)
            return {}
        self.users[user_id] = result_update(result)
        return self.users[user_id]

    def get_group_info(self, group_id: int) -> dict[str, Any] | None:
        if group_id in self.groups:
            return self.groups[group_id]
        self.tg.get_basic_group(group_id)
        return None

    def get_supergroup_info(self, supergroup_id: int) -> dict[str, Any] | None:
        if supergroup_id in self.supergroups:
            return self.supergroups[supergroup_id]
        self.tg.get_supergroup(supergroup_id)
        return None

    def get_contacts(self) -> dict[str, Any] | None:
        if self.contacts:
            return self.contacts

        result = self.tg.get_contacts()
        result.wait()

        if result.error:
            log.error("get contacts error: %s", result.error_info)
            return None
        self.contacts = result_update(result)
        return self.contacts

    def get_user_label(self, user_id: int) -> str:
        if not user_id:
            return ""
        if user_id < 0:
            return self.chat_title(user_id)[:20] or "<Unknown>"
        user = self.get_user(user_id)
        if user.get("first_name") and user.get("last_name"):
            return f"{user['first_name']} {user['last_name']}"[:20]

        if user.get("first_name"):
            return f"{user['first_name']}"[:20]

        if name := username(user):
            return "@" + name
        return "<Unknown>"

    def get_users(self) -> list[User]:
        contacts = self.get_contacts()
        if contacts is None:
            return []
        users = []
        for user_id in contacts["user_ids"]:
            user_name = self.get_user_label(user_id)
            status = self.get_status(user_id)
            order = self.get_user_status_order(user_id)
            users.append(User(user_id, user_name, status, order))
        return users
