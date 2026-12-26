import os
import tempfile
import unittest
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

from tg.controllers import Controller

DATE = int(datetime(2026, 12, 1, 21, 58, 23).timestamp())


def make_controller(**attrs: Any) -> Controller:
    ctrl = Controller.__new__(Controller)
    player = MagicMock()
    player.key = None
    player.playing = False
    defaults: dict[str, Any] = {
        "model": MagicMock(),
        "view": MagicMock(),
        "queue": MagicMock(),
        "is_running": True,
        "tg": MagicMock(),
        "chat_size": 0.5,
        "chat_list_in_msgs": True,
        "seen_reactions": {},
        "player": player,
        "voice_speed": 1.5,
        "resume": None,
        "loading_saved": False,
        "unread_loading": set(),
        "unread_report": set(),
        "mentions": {},
        "stream": MagicMock(),
        "playing_kind": None,
        "status_until": 0.0,
        "held_error": "",
        "shown_error": "",
        "cache_checked": float("-inf"),
        "menu_open": False,
        "ticker": MagicMock(),
        "hooks": MagicMock(),
    }
    for name, value in {**defaults, **attrs}.items():
        setattr(ctrl, name, value)
    return ctrl


def temp_speed_file(test: unittest.TestCase) -> str:
    folder = tempfile.TemporaryDirectory()
    path = os.path.join(folder.name, "player.json")
    patcher = patch("tg.controllers.SPEED_FILE", path)
    patcher.start()
    test.addCleanup(patcher.stop)
    test.addCleanup(folder.cleanup)
    return path


def msg(content: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {
        "@type": "message",
        "id": 1,
        "chat_id": 1,
        "date": DATE,
        "sender_id": {},
        "content": content,
        **fields,
    }


def text_msg(text: str, **fields: Any) -> dict[str, Any]:
    content = {"@type": "messageText", "text": {"text": text, "entities": []}}
    return msg(content, **fields)


def voice(
    msg_id: int,
    downloaded: bool = True,
    kind: str = "messageVoiceNote",
    prefix: int = 0,
) -> dict[str, Any]:
    file = {
        "id": msg_id * 10,
        "size": 10**6,
        "local": {
            "path": f"/tmp/{msg_id}.oga" if downloaded or prefix else "",
            "is_downloading_completed": downloaded,
            "downloaded_prefix_size": prefix,
        },
    }
    content: dict[str, Any] = {"@type": kind, "is_listened": True}
    if kind == "messageVoiceNote":
        content["voice_note"] = {
            "duration": 30,
            "voice": file,
            "mime_type": "audio/ogg",
        }
    else:
        content["text"] = {"text": "hi"}
    return msg(content, id=msg_id, chat_id=5, date=0, sender_id={"user_id": 1})


def row_text(row: list[tuple[str, int]]) -> str:
    return "".join(text for text, _ in row)


class Mocks:
    def __init__(self) -> None:
        self.player = MagicMock()
        self.player.key = None
        self.player.playing = False
        self.tg = MagicMock()
        self.download = MagicMock()
        self.info = MagicMock()
        self.error = MagicMock()
        self.stream = MagicMock()
        self.stream.url.return_value = "http://127.0.0.1:5/t/30"


def player_controller(msgs: list[dict[str, Any]]) -> tuple[Controller, Mocks]:
    m = Mocks()
    model = MagicMock()
    model.msgs.msgs = {5: {item["id"]: item for item in msgs}}
    model.msgs.msg_ids = {5: [item["id"] for item in msgs]}
    model.users.get_user_label.return_value = "Bob"
    model.downloads = {}
    ctrl = make_controller(
        model=model,
        tg=m.tg,
        player=m.player,
        stream=m.stream,
        download=m.download,
        present_info=m.info,
        present_error=m.error,
    )
    return ctrl, m
