import ctypes
import getpass
import logging
import os
import queue
import re
from collections import Counter
from collections.abc import Callable
from difflib import SequenceMatcher
from enum import Enum
from itertools import accumulate
from typing import Any

import qrcode
from telegram.client import AsyncResult, AuthorizationState, Telegram

log = logging.getLogger(__name__)

WAIT_OTHER_DEVICE = "authorizationStateWaitOtherDeviceConfirmation"
UNSPACED = "\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff"
WORDS = re.compile(rf"[{UNSPACED}]|[^\W{UNSPACED}]+|\s+|[^\w\s]+")
MAX_DIFF_PAIRS = 50_000
FIXED_ENTITIES = ("textEntityTypeMentionName", "textEntityTypeCustomEmoji")


def quiet_tdlib(library_path: str | None, verbosity: int) -> None:
    if not library_path:
        return
    try:
        lib = ctypes.CDLL(library_path)
        lib.td_set_log_verbosity_level(ctypes.c_int(verbosity))
    except (OSError, AttributeError):
        pass


def print_qr(link: str) -> None:
    qr = qrcode.QRCode(border=2)
    qr.add_data(link)
    print(
        "\nScan in Telegram on your phone: Settings > Devices > Link Desktop Device\n"
    )
    qr.print_ascii(invert=True)
    print("Waiting for scan, the code refreshes automatically...")


class ChatAction(Enum):
    chatActionTyping = "typing"
    chatActionCancel = "cancel"
    chatActionRecordingVideo = "recording video"
    chatActionUploadingVideo = "uploading video"
    chatActionRecordingVoiceNote = "recording voice"
    chatActionUploadingVoiceNote = "uploading voice"
    chatActionUploadingPhoto = "uploading photo"
    chatActionUploadingDocument = "uploading document"
    chatActionChoosingLocation = "choosing location"
    chatActionChoosingContact = "choosing contact"
    chatActionStartPlayingGame = "start playing game"
    chatActionRecordingVideoNote = "recording video note"
    chatActionUploadingVideoNote = "uploading video note"


class ChatType(Enum):
    chatTypePrivate = "private"
    chatTypeBasicGroup = "group"
    chatTypeSupergroup = "supergroup"
    channel = "channel"
    chatTypeSecret = "secret"


class UserStatus(Enum):
    userStatusEmpty = ""
    userStatusOnline = "online"
    userStatusOffline = "offline"
    userStatusRecently = "recently"
    userStatusLastWeek = "last week"
    userStatusLastMonth = "last month"


class UserType(Enum):
    userTypeRegular = ""
    userTypeDeleted = "deleted"
    userTypeBot = "bot"
    userTypeUnknown = "unknownn"


class TextParseModeInput(Enum):
    textParseModeMarkdown = "markdown"
    textParseModeHTML = "html"


class SecretChatState(Enum):
    secretChatStatePending = "pending"
    secretChatStateReady = "ready"
    secretChatStateClosed = "closed"


def document_message_content(
    file_path: str, *, force_document: bool = False
) -> dict[str, Any]:
    return {
        "@type": "inputMessageDocument",
        "document": {
            "@type": "inputDocument",
            "document": {"@type": "inputFileLocal", "path": file_path},
            "disable_content_type_detection": force_document,
        },
    }


def photo_message_content(file_path: str) -> dict[str, Any]:
    return {
        "@type": "inputMessagePhoto",
        "photo": {
            "@type": "inputPhoto",
            "photo": {"@type": "inputFileLocal", "path": file_path},
        },
    }


def audio_message_content(file_path: str) -> dict[str, Any]:
    return {
        "@type": "inputMessageAudio",
        "audio": {
            "@type": "inputAudio",
            "audio": {"@type": "inputFileLocal", "path": file_path},
        },
    }


def animation_message_content(file_path: str) -> dict[str, Any]:
    return {
        "@type": "inputMessageAnimation",
        "animation": {
            "@type": "inputAnimation",
            "animation": {"@type": "inputFileLocal", "path": file_path},
        },
    }


def video_message_content(
    file_path: str, width: int, height: int, duration: int
) -> dict[str, Any]:
    return {
        "@type": "inputMessageVideo",
        "video": {
            "@type": "inputVideo",
            "video": {"@type": "inputFileLocal", "path": file_path},
            "width": width,
            "height": height,
            "duration": duration,
        },
    }


def voice_message_content(
    file_path: str, duration: int, waveform: str
) -> dict[str, Any]:
    return {
        "@type": "inputMessageVoiceNote",
        "voice_note": {
            "@type": "inputVoiceNote",
            "voice_note": {"@type": "inputFileLocal", "path": file_path},
            "duration": duration,
            "waveform": waveform,
        },
    }


class Tdlib(Telegram):
    unread_chat_count = 0

    def remember_unread_chat_count(self, update: dict[str, Any]) -> None:
        if update["chat_list"].get("@type") == "chatListMain":
            self.unread_chat_count = update["unread_unmuted_count"]

    def login_interactive(self) -> None:
        state = self._login_state()
        while state != AuthorizationState.READY:
            try:
                state = self._login_step(state)
            except RuntimeError as e:
                if "lock" in str(e).lower():
                    raise SystemExit(
                        "tg is already running (TUI or a tg command such as"
                        " tg watch), close it first"
                    )
                print(f"Login failed: {e}")
                state = self._login_state()

    def _login_state(self) -> AuthorizationState:
        try:
            self.authorization_state = self.login(blocking=False)
        except RuntimeError:
            result = self.get_authorization_state()
            self.authorization_state = self._wait_authorization_result(result)
        return self.authorization_state

    def _login_step(self, state: AuthorizationState) -> AuthorizationState:
        if state == AuthorizationState.WAIT_CODE:
            code = input("Enter code (or press Enter to log in with QR code): ")
            if code.strip():
                return self.send_code(code.strip())
            return self.login_with_qr(request=True)
        if state == AuthorizationState.WAIT_PASSWORD:
            return self.send_password(getpass.getpass("Password: "))
        if state == AuthorizationState.WAIT_OTHER_DEVICE_CONFIRMATION:
            return self.login_with_qr(request=False)
        return self.login()

    def login_with_qr(self, request: bool) -> AuthorizationState:
        states: queue.Queue[dict[str, Any]] = queue.Queue()

        def on_state(update: dict[str, Any]) -> None:
            states.put(update["authorization_state"])

        self.add_update_handler("updateAuthorizationState", on_state)
        try:
            if request:
                print("Requesting QR code...")
                result = self._send_data(
                    {"@type": "requestQrCodeAuthentication", "other_user_ids": []}
                )
            else:
                result = self.get_authorization_state()
            result.wait(raise_exc=True)
            if not request and result.update:
                states.put(result.update)
            while True:
                state = states.get()
                if state["@type"] != WAIT_OTHER_DEVICE:
                    self.authorization_state = AuthorizationState(state["@type"])
                    return self.authorization_state
                print_qr(state["link"])
        finally:
            self.remove_update_handler("updateAuthorizationState", on_state)

    def parse_text_entities(
        self,
        text: str,
        parse_mode: TextParseModeInput | str = TextParseModeInput.textParseModeMarkdown,
        version: int = 2,
    ) -> AsyncResult:
        """Offline synchronous method which returns parsed entities"""
        data = {
            "@type": "parseTextEntities",
            "text": text,
            "parse_mode": {
                "@type": parse_mode.name if hasattr(parse_mode, "name") else parse_mode,
                "version": version,
            },
        }

        return self._send_data(data)

    def send_message(  # ty: ignore[incompatible-method-override]
        self,
        chat_id: int,
        text: str,
        reply_to: int | None = None,
        mentions: dict[str, int] | None = None,
    ) -> AsyncResult:
        result = self.parse_text_entities(escape_usernames(text))
        result.wait()
        formatted_text = result_update(result) or {
            "@type": "formattedText",
            "text": text,
        }
        add_mentions(formatted_text, mentions or {})

        data: dict[str, Any] = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": {
                "@type": "inputMessageText",
                "text": formatted_text,
            },
        }
        if reply_to:
            data["reply_to"] = {
                "@type": "inputMessageReplyToMessage",
                "message_id": reply_to,
            }

        return self._send_data(data)

    def download_file(
        self,
        file_id: int,
        priority: int = 16,
        offset: int = 0,
        limit: int = 0,
        synchronous: bool = False,
    ) -> AsyncResult:
        data = {
            "@type": "downloadFile",
            "file_id": file_id,
            "priority": priority,
            "offset": offset,
            "limit": limit,
            "synchronous": synchronous,
        }
        return self._send_data(data)

    def get_storage_statistics(self) -> AsyncResult:
        return self._send_data({"@type": "getStorageStatistics", "chat_limit": 1})

    def optimize_storage(
        self,
        size: int,
        ttl: int = 2**31 - 1,
        count: int = 2**31 - 1,
        immunity_delay: int = 60 * 60,
        file_types: list[str] | None = None,
    ) -> AsyncResult:
        data = {
            "@type": "optimizeStorage",
            "size": size,
            "ttl": ttl,
            "count": count,
            "immunity_delay": immunity_delay,
            "file_types": [{"@type": name} for name in file_types or []],
            "chat_ids": [],
            "exclude_chat_ids": [],
            "return_deleted_file_statistics": False,
            "chat_limit": 0,
        }
        return self._send_data(data)

    def cancel_download_file(self, file_id: int) -> AsyncResult:
        data = {
            "@type": "cancelDownloadFile",
            "file_id": file_id,
            "only_if_pending": False,
        }
        return self._send_data(data)

    def reply_message(
        self,
        chat_id: int,
        reply_to_message_id: int,
        text: str,
        mentions: dict[str, int] | None = None,
    ) -> AsyncResult:
        return self.send_message(chat_id, text, reply_to_message_id, mentions)

    def search_contacts(self, target: str, limit: int = 10) -> AsyncResult:
        data = {"@type": "searchChats", "query": target, "limit": limit}
        return self._send_data(data, block=True)

    def send_doc(self, file_path: str, chat_id: int) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": document_message_content(file_path),
        }
        return self._send_data(data)

    def send_audio(self, file_path: str, chat_id: int) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": audio_message_content(file_path),
        }
        return self._send_data(data)

    def send_animation(self, file_path: str, chat_id: int) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": animation_message_content(file_path),
        }
        return self._send_data(data)

    def send_photo(self, file_path: str, chat_id: int) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": photo_message_content(file_path),
        }
        return self._send_data(data)

    def send_video(
        self,
        file_path: str,
        chat_id: int,
        width: int,
        height: int,
        duration: int,
    ) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": video_message_content(
                file_path, width, height, duration
            ),
        }
        return self._send_data(data)

    def send_voice(
        self, file_path: str, chat_id: int, duration: int, waveform: str
    ) -> AsyncResult:
        data = {
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": voice_message_content(
                file_path, duration, waveform
            ),
        }
        return self._send_data(data)

    def edit_message_text(
        self, chat_id: int, message_id: int, text: dict[str, Any]
    ) -> AsyncResult:
        data = {
            "@type": "editMessageText",
            "message_id": message_id,
            "chat_id": chat_id,
            "input_message_content": {
                "@type": "inputMessageText",
                "text": text,
            },
        }
        return self._send_data(data)

    def toggle_chat_is_marked_as_unread(
        self, chat_id: int, is_marked_as_unread: bool
    ) -> AsyncResult:
        data = {
            "@type": "toggleChatIsMarkedAsUnread",
            "chat_id": chat_id,
            "is_marked_as_unread": is_marked_as_unread,
        }
        return self._send_data(data)

    def read_all_chat_reactions(self, chat_id: int) -> AsyncResult:
        data = {"@type": "readAllChatReactions", "chat_id": chat_id}
        return self._send_data(data)

    def toggle_chat_is_pinned(self, chat_id: int, is_pinned: bool) -> AsyncResult:
        data = {
            "@type": "toggleChatIsPinned",
            "chat_list": {"@type": "chatListMain"},
            "chat_id": chat_id,
            "is_pinned": is_pinned,
        }
        return self._send_data(data)

    def set_chat_nottification_settings(
        self, chat_id: int, notification_settings: dict
    ) -> AsyncResult:
        data = {
            "@type": "setChatNotificationSettings",
            "chat_id": chat_id,
            "notification_settings": notification_settings,
        }
        return self._send_data(data)

    def open_chat(self, chat_id: int) -> AsyncResult:
        return self._send_data({"@type": "openChat", "chat_id": chat_id})

    def close_chat(self, chat_id: int) -> AsyncResult:
        return self._send_data({"@type": "closeChat", "chat_id": chat_id})

    def get_messages(self, chat_id: int, message_ids: list[int]) -> AsyncResult:
        data = {"@type": "getMessages", "chat_id": chat_id, "message_ids": message_ids}
        return self._send_data(data)

    def view_messages(
        self, chat_id: int, message_ids: list, force_read: bool = True
    ) -> AsyncResult:
        data = {
            "@type": "viewMessages",
            "chat_id": chat_id,
            "message_ids": message_ids,
            "force_read": force_read,
        }
        return self._send_data(data)

    def get_message_available_reactions(
        self, chat_id: int, message_id: int
    ) -> AsyncResult:
        data = {
            "@type": "getMessageAvailableReactions",
            "chat_id": chat_id,
            "message_id": message_id,
            "row_size": 8,
        }
        return self._send_data(data)

    def get_callback_query_answer(
        self, chat_id: int, message_id: int, data: str
    ) -> AsyncResult:
        payload = {"@type": "callbackQueryPayloadData", "data": data}
        return self._send_data(
            {
                "@type": "getCallbackQueryAnswer",
                "chat_id": chat_id,
                "message_id": message_id,
                "payload": payload,
            }
        )

    def set_message_reaction(
        self, chat_id: int, message_id: int, emoji: str, add: bool
    ) -> AsyncResult:
        data: dict[str, Any] = {
            "@type": "addMessageReaction" if add else "removeMessageReaction",
            "chat_id": chat_id,
            "message_id": message_id,
            "reaction_type": {"@type": "reactionTypeEmoji", "emoji": emoji},
        }
        if add:
            data.update(is_big=False, update_recent_reactions=True)
        return self._send_data(data)

    def get_message_added_reactions(
        self, chat_id: int, message_id: int, limit: int = 100
    ) -> AsyncResult:
        data = {
            "@type": "getMessageAddedReactions",
            "chat_id": chat_id,
            "message_id": message_id,
            "offset": "",
            "limit": limit,
        }
        return self._send_data(data)

    def get_message_properties(self, chat_id: int, message_id: int) -> AsyncResult:
        data = {
            "@type": "getMessageProperties",
            "chat_id": chat_id,
            "message_id": message_id,
        }
        return self._send_data(data)

    def open_message_content(self, chat_id: int, message_id: int) -> AsyncResult:
        data = {
            "@type": "openMessageContent",
            "chat_id": chat_id,
            "message_id": message_id,
        }
        return self._send_data(data)

    def search_pinned_messages(
        self, chat_id: int, from_message_id: int = 0, limit: int = 100
    ) -> AsyncResult:
        data = {
            "@type": "searchChatMessages",
            "chat_id": chat_id,
            "query": "",
            "from_message_id": from_message_id,
            "offset": 0,
            "limit": limit,
            "filter": {"@type": "searchMessagesFilterPinned"},
        }
        return self._send_data(data)

    def pin_chat_message(
        self, chat_id: int, message_id: int, only_for_self: bool = False
    ) -> AsyncResult:
        return self._send_data(
            {
                "@type": "pinChatMessage",
                "chat_id": chat_id,
                "message_id": message_id,
                "disable_notification": True,
                "only_for_self": only_for_self,
            }
        )

    def unpin_chat_message(self, chat_id: int, message_id: int) -> AsyncResult:
        return self._send_data(
            {"@type": "unpinChatMessage", "chat_id": chat_id, "message_id": message_id}
        )

    def get_chat_pinned_message(self, chat_id: int) -> AsyncResult:
        return self._send_data({"@type": "getChatPinnedMessage", "chat_id": chat_id})

    def forward_messages(
        self,
        chat_id: int,
        from_chat_id: int,
        message_ids: list[int],
        as_album: bool = False,
        send_copy: bool = False,
        remove_caption: bool = False,
        options: dict[str, Any] | None = None,
    ) -> AsyncResult:
        data = {
            "@type": "forwardMessages",
            "chat_id": chat_id,
            "from_chat_id": from_chat_id,
            "message_ids": message_ids,
            "as_album": as_album,
            "send_copy": send_copy,
            "remove_caption": remove_caption,
            "options": options or {},
        }
        return self._send_data(data)

    def get_basic_group(
        self,
        basic_group_id: int,
    ) -> AsyncResult:
        data = {
            "@type": "getBasicGroup",
            "basic_group_id": basic_group_id,
        }
        return self._send_data(data)

    def get_basic_group_full_info(
        self,
        basic_group_id: int,
    ) -> AsyncResult:
        data = {
            "@type": "getBasicGroupFullInfo",
            "basic_group_id": basic_group_id,
        }
        return self._send_data(data)

    def get_supergroup(
        self,
        supergroup_id: int,
    ) -> AsyncResult:
        data = {
            "@type": "getSupergroup",
            "supergroup_id": supergroup_id,
        }
        return self._send_data(data)

    def get_supergroup_members(
        self, supergroup_id: int, limit: int = 200
    ) -> AsyncResult:
        data = {
            "@type": "getSupergroupMembers",
            "supergroup_id": supergroup_id,
            "filter": {"@type": "supergroupMembersFilterRecent"},
            "offset": 0,
            "limit": limit,
        }
        return self._send_data(data)

    def get_supergroup_full_info(
        self,
        supergroup_id: int,
    ) -> AsyncResult:
        data = {
            "@type": "getSupergroupFullInfo",
            "supergroup_id": supergroup_id,
        }
        return self._send_data(data)

    def get_secret_chat(
        self,
        secret_chat_id: int,
    ) -> AsyncResult:
        data = {
            "@type": "getSecretChat",
            "secret_chat_id": secret_chat_id,
        }
        return self._send_data(data)

    def send_chat_action(
        self, chat_id: int, action: ChatAction, progress: int | None = None
    ) -> AsyncResult:
        data = {
            "@type": "sendChatAction",
            "chat_id": chat_id,
            "action": {"@type": action.name, "progress": progress},
        }
        return self._send_data(data)

    def get_contacts(self) -> AsyncResult:
        data = {
            "@type": "getContacts",
        }
        return self._send_data(data)

    def get_scope_notification_settings(self, scope: str) -> AsyncResult:
        data = {
            "@type": "getScopeNotificationSettings",
            "scope": {"@type": scope},
        }
        return self._send_data(data)

    def leave_chat(self, chat_id: int) -> AsyncResult:
        data = {
            "@type": "leaveChat",
            "chat_id": chat_id,
        }
        return self._send_data(data)

    def join_chat(self, chat_id: int) -> AsyncResult:
        data = {
            "@type": "joinChat",
            "chat_id": chat_id,
        }
        return self._send_data(data)

    def close_secret_chat(self, secret_chat_id: int) -> AsyncResult:
        data = {
            "@type": "closeSecretChat",
            "secret_chat_id": secret_chat_id,
        }
        return self._send_data(data)

    def create_new_secret_chat(self, user_id: int) -> AsyncResult:
        data = {
            "@type": "createNewSecretChat",
            "user_id": user_id,
        }
        return self._send_data(data)

    def create_new_basic_group_chat(
        self, user_ids: list[int], title: str
    ) -> AsyncResult:
        data = {
            "@type": "createNewBasicGroupChat",
            "user_ids": user_ids,
            "title": title,
        }
        return self._send_data(data)

    def delete_chat_history(
        self, chat_id: int, remove_from_chat_list: bool, revoke: bool = False
    ) -> AsyncResult:
        """
        revoke: Pass true to try to delete chat history for all users
        """
        data = {
            "@type": "deleteChatHistory",
            "chat_id": chat_id,
            "remove_from_chat_list": remove_from_chat_list,
            "revoke": revoke,
        }
        return self._send_data(data)

    def get_user(self, user_id: int) -> AsyncResult:
        data = {
            "@type": "getUser",
            "user_id": user_id,
        }
        return self._send_data(data)

    def get_user_full_info(self, user_id: int) -> AsyncResult:
        data = {
            "@type": "getUserFullInfo",
            "user_id": user_id,
        }
        return self._send_data(data)


def result_update(result: AsyncResult) -> dict[str, Any]:
    if result.error or not result.update:
        return {}
    return result.update


def send_error(result: AsyncResult) -> str:
    result.wait()
    if not result.error:
        return ""
    return error_message(result.error_info)


def error_message(error: dict[str, Any] | None) -> str:
    log.error("TDLib error: %s", error)
    return (error or {}).get("message") or "unknown error"


def edited_text(old: dict[str, Any], text: str) -> dict[str, Any]:
    before = old["text"]
    index = {at: i for i, at in enumerate(utf16_offsets(before))}
    offsets = utf16_offsets(text)
    starts, ends = moved_edges(before, text) if old.get("entities") else ({}, {})
    entities = []
    for entity in old.get("entities") or []:
        first = index.get(entity["offset"])
        last = index.get(entity["offset"] + entity["length"])
        start, end = starts.get(first), ends.get(last)
        if start is None or end is None or start >= end:
            continue
        same = before[first:last] == text[start:end]
        if not same and entity["type"]["@type"] in FIXED_ENTITIES:
            continue
        length = offsets[end] - offsets[start]
        entities.append({**entity, "offset": offsets[start], "length": length})
    return {"@type": "formattedText", "text": text, "entities": entities}


def utf16_offsets(text: str) -> list[int]:
    return list(accumulate((1 + (ord(c) > 0xFFFF) for c in text), initial=0))


def is_gap(token: str) -> bool:
    return not (token[0].isalnum() or token[0] == "_")


def token_changes(
    old: list[str], new: list[str]
) -> list[tuple[str, int, int, int, int]]:
    head = len(os.path.commonprefix([old, new]))
    tail = len(os.path.commonprefix([old[head:][::-1], new[head:][::-1]]))
    old_end, new_end = len(old) - tail, len(new) - tail
    before, after = old[head:old_end], new[head:new_end]
    counts = Counter(after)
    if sum(counts[token] for token in before if not is_gap(token)) > MAX_DIFF_PAIRS:
        middle = []
    else:
        matcher = SequenceMatcher(is_gap, before, after, autojunk=False)
        middle = [
            (tag, a + head, b + head, c + head, d + head)
            for tag, a, b, c, d in matcher.get_opcodes()
        ]
    return [
        ("equal", 0, head, 0, head),
        *middle,
        ("equal", old_end, len(old), new_end, len(new)),
    ]


def moved_edges(old: str, new: str) -> tuple[dict[int, int], dict[int, int]]:
    before, after = (WORDS.findall(text) for text in (old, new))
    old_at, new_at = (
        list(accumulate(map(len, tokens), initial=0)) for tokens in (before, after)
    )
    starts: dict[int, int] = {}
    ends: dict[int, int] = {}
    for tag, a, b, c, d in token_changes(before, after):
        pairs = [(a, b, c, d)] if a < b else []
        if tag == "replace" and b - a == d - c:
            pairs = [(a + i, a + i + 1, c + i, c + i + 1) for i in range(b - a)]
        for a, b, c, d in pairs:
            w, x, y, z = old_at[a], old_at[b], new_at[c], new_at[d]
            head = len(os.path.commonprefix([old[w:x], new[y:z]]))
            tail = len(
                os.path.commonprefix([old[w + head : x][::-1], new[y + head : z][::-1]])
            )
            moved = {w + i: y + i for i in range(head + 1)}
            moved |= {x - i: z - i for i in range(tail + 1)}
            if y == z:
                moved = dict.fromkeys(range(w, x + 1), y)
            starts |= {at: to for at, to in moved.items() if w < at < x} | {w: y}
            ends |= {at: to for at, to in moved.items() if w < at < x} | {x: z}
    return starts, ends


def username(user: dict[str, Any]) -> str:
    active = (user.get("usernames") or {}).get("active_usernames") or []
    return active[0] if active else ""


def invite_link(full_info: dict[str, Any]) -> str:
    return (full_info.get("invite_link") or {}).get("invite_link", "")


def notification_scope(chat: dict[str, Any]) -> str | None:
    chat_type = get_chat_type(chat)
    if chat_type in (ChatType.chatTypePrivate, ChatType.chatTypeSecret):
        return "notificationSettingsScopePrivateChats"
    if chat_type in (ChatType.chatTypeBasicGroup, ChatType.chatTypeSupergroup):
        return "notificationSettingsScopeGroupChats"
    if chat_type == ChatType.channel:
        return "notificationSettingsScopeChannelChats"
    return None


def is_muted(chat: dict[str, Any], scope_muted: Callable[[str], bool]) -> bool:
    settings = chat.get("notification_settings", {})
    if not settings.get("use_default_mute_for"):
        return settings.get("mute_for", 0) > 0
    scope = notification_scope(chat)
    return scope is not None and scope_muted(scope)


def escape_usernames(text: str) -> str:
    return re.sub(
        r"@[A-Za-z0-9_]*[A-Za-z0-9]", lambda m: m.group().replace("_", "\\_"), text
    )


def add_mentions(formatted_text: dict[str, Any], mentions: dict[str, int]) -> None:
    text = formatted_text["text"]
    taken: list[range] = []
    for name, user_id in sorted(mentions.items(), key=lambda m: -len(m[0])):
        spans = [
            found.span()
            for found in re.finditer(rf"(?<![\w@]){re.escape(name)}(?!\w)", text)
            if not any(found.start() in span for span in taken)
        ]
        if not spans:
            continue
        start, end = spans[-1]
        taken.append(range(start, end))
        formatted_text.setdefault("entities", []).append(
            {
                "@type": "textEntity",
                "offset": len(text[:start].encode("utf-16-le")) // 2,
                "length": len(name.encode("utf-16-le")) // 2,
                "type": {"@type": "textEntityTypeMentionName", "user_id": user_id},
            }
        )


def get_chat_type(chat: dict[str, Any]) -> ChatType | None:
    try:
        chat_type = ChatType[chat["type"]["@type"]]
        if chat_type == ChatType.chatTypeSupergroup and chat["type"]["is_channel"]:
            chat_type = ChatType.channel
        return chat_type
    except KeyError:
        pass
    return None


def is_group(chat_type: str | ChatType) -> bool:
    return chat_type in (
        ChatType.chatTypeSupergroup,
        ChatType.chatTypeBasicGroup,
    )
