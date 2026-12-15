import unittest
from functools import partial
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg.controllers import Controller
from tg.update_handlers import (
    update_chat_unread_reaction_count,
    update_message_unread_reactions,
)
from tg.utils import fill_title, notify
from tg.views import View

BOB = {"@type": "messageSenderUser", "user_id": 5}
ME = {"@type": "messageSenderUser", "user_id": 1}
FMT = "tg • {unread} • {last_event:.10}"


def unread(emoji: str, sender: dict[str, Any] = BOB) -> dict[str, Any]:
    return {
        "@type": "unreadReaction",
        "type": {"@type": "reactionTypeEmoji", "emoji": emoji},
        "sender_id": sender,
        "is_big": False,
    }


def chat(**fields: Any) -> dict[str, Any]:
    return {
        "id": -2,
        "title": "Team",
        "unread_reaction_count": 0,
        "last_read_inbox_message_id": 0,
        **fields,
    }


def controller(chats: list[dict[str, Any]], muted: bool = False) -> Controller:
    model = MagicMock()
    model.chats.chats = chats
    model.chats.is_muted.return_value = muted
    model.is_me.side_effect = lambda user_id: user_id == 1
    model.users.get_user_label.return_value = "Bob"
    model.msgs.get_message.return_value = {
        "@type": "message",
        "id": 7,
        "sender_id": ME,
        "content": {"@type": "messageText", "text": {"text": "Fixed\nthe test"}},
    }
    return make_controller(model=model)


class FillTitleTest(unittest.TestCase):
    def test_empty_fields_drop_their_separator(self) -> None:
        cases = [
            ({"unread": 3, "last_event": "Bob: hi"}, "tg • 3 • Bob: hi"),
            ({"unread": 3, "last_event": ""}, "tg • 3"),
            ({"unread": 0, "last_event": "Bob: hi"}, "tg • Bob: hi"),
            ({"unread": 0, "last_event": ""}, "tg"),
        ]
        for fields, title in cases:
            self.assertEqual(
                fill_title("tg • {unread} • {last_event}", **fields), title
            )

    def test_leading_empty_field_drops_following_separator(self) -> None:
        self.assertEqual(fill_title("{unread} - {last_event}", last_event="x"), "x")

    def test_format_spec_and_unknown_fields(self) -> None:
        self.assertEqual(fill_title(FMT, last_event="0123456789abc"), "tg • 0123456789")
        self.assertEqual(fill_title("tg • {nope}"), "tg")
        self.assertEqual(fill_title("tg {unread:d} {last_event}", unread=0), "tg")

    def test_previous_field_keeps_its_tail(self) -> None:
        fmt = "tg • {last_event} • {unread}"
        self.assertEqual(fill_title(fmt, last_event="Bob 👍 «hi»"), "tg • Bob 👍 «hi»")


class TitleSafetyTest(unittest.TestCase):
    def test_control_chars_never_reach_terminal(self) -> None:
        view = View.__new__(View)
        view.title = ""
        with (
            patch("tg.views.config.TERMINAL_TITLE", "tg"),
            patch("tg.views.os.write") as write,
        ):
            view.set_title("tg • Bob: a\x07\x1b]2;pwn\x9bb\nc")
        self.assertEqual(
            write.call_args.args[1], b"\x1b]2;tg \xe2\x80\xa2 Bob: a  ]2;pwn b c\x07"
        )


class InlineThread:
    def __init__(self, target: Any, args: tuple, daemon: bool) -> None:
        self.run = partial(target, *args)

    def start(self) -> None:
        self.run()


class ReactionNotifyTest(unittest.TestCase):
    @patch("tg.controllers.notify")
    def test_new_reaction_notifies_and_sets_last_event(self, notify: MagicMock) -> None:
        ctrl = controller([chat()])
        ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        notify.assert_called_once_with("reacted 👍 «Fixed the test»", title="Bob")
        self.assertEqual(ctrl.last_event, (-2, 7, True, "Bob 👍 «Fixed the test»"))

    @patch("tg.controllers.notify")
    def test_second_reaction_on_same_message_notifies(self, notify: MagicMock) -> None:
        ctrl = controller([chat(unread_reaction_count=1)])
        ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        ctrl.notify_for_reactions(-2, 7, [unread("👍"), unread("🔥")])
        self.assertEqual(
            [c.args[0] for c in notify.call_args_list],
            ["reacted 👍 «Fixed the test»", "reacted 🔥 «Fixed the test»"],
        )

    @patch("tg.controllers.notify")
    def test_read_reactions_are_forgotten(self, notify: MagicMock) -> None:
        ctrl = controller([chat()])
        ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        ctrl.notify_for_reactions(-2, 7, [])
        self.assertEqual(ctrl.seen_reactions, {})
        ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        self.assertEqual(notify.call_count, 2)

    def test_missing_notifier_keeps_last_event(self) -> None:
        ctrl = controller([chat()])
        ctrl.queue = queue = MagicMock()
        with (
            patch("tg.controllers.notify", partial(notify, cmd="notifier {msg}")),
            patch("tg.utils.subprocess.Popen", side_effect=FileNotFoundError),
            patch("tg.utils.threading.Thread", InlineThread),
            self.assertLogs("tg.utils", "WARNING"),
        ):
            ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        self.assertEqual(ctrl.last_event, (-2, 7, True, "Bob 👍 «Fixed the test»"))
        queue.put.assert_called_once_with(ctrl._render_chats)

    @patch("tg.controllers.notify")
    def test_read_update_fetches_nothing(self, notify: MagicMock) -> None:
        ctrl = controller([chat()])
        ctrl.model.msgs = msgs = MagicMock()
        ctrl.seen_reactions[(-2, 7)] = [unread("👍")]
        ctrl.notify_for_reactions(-2, 7, [unread("👍")])
        ctrl.notify_for_reactions(-2, 7, [])
        msgs.get_message.assert_not_called()
        notify.assert_not_called()

    @patch("tg.controllers.notify")
    def test_muted_chat_and_own_reaction_are_silent(self, notify: MagicMock) -> None:
        controller([chat()], muted=True).notify_for_reactions(-2, 7, [unread("👍")])
        controller([chat()]).notify_for_reactions(-2, 7, [unread("👍", ME)])
        notify.assert_not_called()


class LastEventTest(unittest.TestCase):
    def test_reaction_event_clears_when_reactions_read(self) -> None:
        team = chat(unread_reaction_count=1)
        ctrl = controller([team])
        ctrl.last_event = (-2, 7, True, "Bob 👍")
        self.assertEqual(ctrl.last_event_label(), "Bob 👍")
        team["unread_reaction_count"] = 0
        self.assertEqual(ctrl.last_event_label(), "")
        self.assertIsNone(ctrl.last_event)

    def test_message_event_clears_when_read(self) -> None:
        team = chat(last_read_inbox_message_id=6)
        ctrl = controller([team])
        ctrl.last_event = (-2, 7, False, "Bob: hi")
        self.assertEqual(ctrl.last_event_label(), "Bob: hi")
        team["last_read_inbox_message_id"] = 7
        self.assertEqual(ctrl.last_event_label(), "")

    def test_terminal_title_shows_event_without_unread(self) -> None:
        ctrl = controller([chat(unread_reaction_count=1)])
        ctrl.view = MagicMock()
        ctrl.view.chats.w = 40
        ctrl.tg = MagicMock(unread_chat_count=0)
        ctrl.model.current_chat = 0
        ctrl.model.chats.title = "Chats"
        ctrl.last_event = (-2, 7, True, "Bob 👍")
        with patch("tg.controllers.config.TERMINAL_TITLE_UNREAD", FMT):
            ctrl._render_chats()
        ctrl.view.set_title.assert_called_once_with("tg • Bob 👍")


class ReactionUpdatesTest(unittest.TestCase):
    def test_message_update_stores_count_before_notifying(self) -> None:
        ctrl = MagicMock()
        update = {
            "chat_id": -2,
            "message_id": 7,
            "unread_reactions": [unread("👍")],
            "unread_reaction_count": 1,
        }
        update_message_unread_reactions(ctrl, update)
        calls = [c[0] for c in ctrl.mock_calls if not c[0].startswith("model.current")]
        self.assertLess(
            calls.index("model.chats.update_chat"),
            calls.index("notify_for_reactions"),
        )
        ctrl.model.chats.update_chat.assert_called_once_with(
            -2, unread_reaction_count=1
        )
        ctrl.refresh_current_chat.assert_called_once()

    def test_chat_count_update(self) -> None:
        ctrl = MagicMock()
        update_chat_unread_reaction_count(
            ctrl, {"chat_id": -2, "unread_reaction_count": 0}
        )
        ctrl.model.chats.update_chat.assert_called_once_with(
            -2, unread_reaction_count=0
        )
        ctrl.forget_reactions.assert_called_once_with(-2)

    def test_forget_reactions_drops_only_that_chat(self) -> None:
        ctrl = controller([chat()])
        ctrl.seen_reactions = {(-2, 7): [unread("👍")], (-3, 7): [unread("👍")]}
        ctrl.forget_reactions(-2)
        self.assertEqual(list(ctrl.seen_reactions), [(-3, 7)])


class ReadReactionsTest(unittest.TestCase):
    def test_r_reads_reactions(self) -> None:
        for count, calls in ((2, 1), (0, 0)):
            tg, model = MagicMock(), MagicMock()
            ctrl = make_controller(tg=tg, model=model)
            model.chats.chats = [chat(unread_reaction_count=count)]
            model.current_chat = 0
            with patch.object(Controller, "render"):
                ctrl.read_msgs()
            model.view_all_msgs.assert_called_once()
            self.assertEqual(tg.read_all_chat_reactions.call_count, calls)

    def test_opening_chat_reads_reactions(self) -> None:
        ctrl = controller([chat(unread_reaction_count=1, is_marked_as_unread=False)])
        ctrl.tg = MagicMock()
        ctrl.model.current_chat = 0
        with (
            patch.object(Controller, "handle", return_value="QUIT"),
            patch.object(Controller, "msgs_chat_size", return_value=0.2),
        ):
            ctrl.handle_msgs()
        ctrl.tg.read_all_chat_reactions.assert_called_once_with(-2)


if __name__ == "__main__":
    unittest.main()
