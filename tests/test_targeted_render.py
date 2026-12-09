import unittest
from typing import Any
from unittest.mock import MagicMock

from tests.helpers import make_controller
from tg.controllers import Controller
from tg.models import Model
from tg.update_handlers import handlers

OPEN = 1
SHOWN = 2
HIDDEN = 99


def chat(chat_id: int, **chat_type: Any) -> dict[str, Any]:
    return {"id": chat_id, "type": {"@type": "chatTypePrivate", **chat_type}}


def controller() -> Controller:
    view = MagicMock()
    view.chats.page_size.return_value = 20
    ctrl = make_controller(
        model=Model(MagicMock()),
        view=view,
        render=MagicMock(),
        render_chats=MagicMock(),
        render_msgs=MagicMock(),
    )
    ctrl.model.chats.chats = [chat(OPEN, supergroup_id=7), chat(SHOWN)]
    ctrl.model.chats.chats += [chat(100 + i) for i in range(30)] + [chat(HIDDEN)]
    ctrl.model.current_chat = 0
    return ctrl


def status(user_id: int) -> dict[str, Any]:
    return {"user_id": user_id, "status": {"@type": "userStatusOnline"}}


def action(chat_id: int) -> dict[str, Any]:
    return {"chat_id": chat_id, "action": {"@type": "chatActionTyping"}}


class TargetedRenderTest(unittest.TestCase):
    def renders(self, update_type: str, update: dict[str, Any]) -> list[str]:
        ctrl = controller()
        ctrl.model.users.set_status = MagicMock()
        handlers[update_type](ctrl, update)
        names = ("render", "render_chats", "render_msgs")
        return [name for name in names if getattr(ctrl, name).called]

    def test_user_status(self) -> None:
        self.assertEqual(self.renders("updateUserStatus", status(HIDDEN)), [])
        self.assertEqual(
            self.renders("updateUserStatus", status(SHOWN)), ["render_chats"]
        )
        self.assertEqual(
            self.renders("updateUserStatus", status(OPEN)),
            ["render_chats", "render_msgs"],
        )

    def test_chat_action(self) -> None:
        self.assertEqual(self.renders("updateChatAction", action(HIDDEN)), [])
        self.assertEqual(
            self.renders("updateChatAction", action(SHOWN)), ["render_chats"]
        )

    def test_deleted_messages_of_other_chat(self) -> None:
        update = {"chat_id": SHOWN, "message_ids": [1], "is_permanent": True}
        self.assertEqual(self.renders("updateDeleteMessages", update), [])
        update["chat_id"] = OPEN
        self.assertEqual(self.renders("updateDeleteMessages", update), ["render_msgs"])

    def test_supergroup_of_open_chat(self) -> None:
        update = {"supergroup": {"id": 8}}
        self.assertEqual(self.renders("updateSupergroup", update), [])
        update["supergroup"]["id"] = 7
        self.assertEqual(self.renders("updateSupergroup", update), ["render_msgs"])

    def test_chat_update_redraws_messages_only_for_open_chat(self) -> None:
        ctrl = controller()
        chats, msgs = MagicMock(), MagicMock()
        ctrl.render_chats, ctrl.render_msgs = chats, msgs
        ctrl.refresh_current_chat(OPEN, SHOWN)
        chats.assert_called_once()
        msgs.assert_not_called()
        ctrl.refresh_current_chat(OPEN, OPEN)
        msgs.assert_called_once()

    def test_removed_open_chat_redraws_messages(self) -> None:
        ctrl = controller()
        msgs = MagicMock()
        ctrl.render_msgs = msgs
        ctrl.model.chats.chats = ctrl.model.chats.chats[1:]
        ctrl.refresh_current_chat(OPEN, OPEN + 1000)
        msgs.assert_called_once()

    def test_moved_open_chat_redraws_messages(self) -> None:
        ctrl = controller()
        msgs = MagicMock()
        ctrl.render_msgs = msgs
        chats = ctrl.model.chats.chats
        ctrl.model.chats.chats = [chats[1], chats[0], *chats[2:]]
        ctrl.refresh_current_chat(OPEN, SHOWN)
        self.assertEqual(ctrl.model.current_chat, 1)
        msgs.assert_called_once()

    def test_removed_last_open_chat_selects_new_last(self) -> None:
        ctrl = controller()
        chats = ctrl.model.chats.chats
        ctrl.model.current_chat = len(chats) - 1
        ctrl.model.chats.chats = chats[:-1]
        msgs = MagicMock()
        ctrl.render_msgs = msgs
        ctrl.refresh_current_chat(HIDDEN, HIDDEN)
        self.assertEqual(ctrl.model.current_chat_id, chats[-2]["id"])
        msgs.assert_called_once()

    def test_chat_list_redraws_without_open_chat(self) -> None:
        ctrl = controller()
        chats = MagicMock()
        ctrl.render_chats = chats
        ctrl.refresh_current_chat(None, SHOWN)
        chats.assert_called_once()
