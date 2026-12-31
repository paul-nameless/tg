import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller, msg, text_msg
from tg import config, controllers, utils
from tg.models import Model
from tg.msg import MsgProxy
from tg.tdlib import Tdlib

LIKE = {"@type": "reactionTypeEmoji", "emoji": "👍"}
FIRE = {"@type": "reactionTypeEmoji", "emoji": "🔥"}
USERS = {
    1: {"first_name": "Me"},
    2: {
        "first_name": "Alice",
        "last_name": "A",
        "usernames": {"active_usernames": ["alice"]},
    },
    3: {"first_name": "Bob"},
    4: {},
}


def user(user_id: int) -> dict[str, Any]:
    return {"@type": "messageSenderUser", "user_id": user_id}


def reaction(kind: dict[str, Any], count: int, *recent: int) -> dict[str, Any]:
    return {
        "type": kind,
        "total_count": count,
        "recent_sender_ids": [user(user_id) for user_id in recent],
    }


def reacted(*reactions: dict[str, Any]) -> dict[str, Any]:
    info = {"reactions": {"reactions": list(reactions)}}
    return msg(text_msg("hi")["content"], chat_id=7, interaction_info=info)


class RequestTest(unittest.TestCase):
    def test_asks_for_the_first_reactions_of_any_type(self) -> None:
        tg = Tdlib.__new__(Tdlib)
        with patch.object(Tdlib, "_send_data") as send:
            tg.get_message_added_reactions(7, 9)
        send.assert_called_once_with(
            {
                "@type": "getMessageAddedReactions",
                "chat_id": 7,
                "message_id": 9,
                "offset": "",
                "limit": 100,
            }
        )


class ModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = Model.__new__(Model)
        self.tg = MagicMock()
        self.model.tg = self.tg
        self.result = self.tg.get_message_added_reactions.return_value
        self.result.error = False
        self.msg = MsgProxy(reacted(reaction(LIKE, 5, 2, 3), reaction(FIRE, 1, 1)))

    def test_all_that_telegram_tells(self) -> None:
        added = [{"type": LIKE, "sender_id": user(2), "is_outgoing": False}]
        self.result.update = {"total_count": 1, "reactions": added}
        self.assertEqual(self.model.added_reactions(self.msg), added)
        self.tg.get_message_added_reactions.assert_called_once_with(7, self.msg.msg_id)

    def test_last_senders_of_the_msg_when_telegram_tells_nothing(self) -> None:
        last = [
            {"type": LIKE, "sender_id": user(2)},
            {"type": LIKE, "sender_id": user(3)},
            {"type": FIRE, "sender_id": user(1)},
        ]
        self.result.update = {"total_count": 0, "reactions": []}
        self.assertEqual(self.model.added_reactions(self.msg), last)
        self.result.error = True
        self.assertEqual(self.model.added_reactions(self.msg), last)
        self.result.wait.side_effect = TimeoutError
        self.assertEqual(self.model.added_reactions(self.msg), last)

    def test_nobody_in_a_channel(self) -> None:
        self.result.error = True
        post = MsgProxy(reacted(reaction(LIKE, 50)))
        self.assertEqual(self.model.added_reactions(post), [])


class ShowTest(unittest.TestCase):
    def show(
        self, message: dict[str, Any], added: list[dict[str, Any]]
    ) -> tuple[str | None, list[str]]:
        model = MagicMock()
        model.current_msg = message
        model.is_me.side_effect = lambda user_id: user_id == 1
        model.users.get_user.side_effect = lambda user_id: USERS.get(user_id, {})
        model.users.get_user_label.return_value = "<Unknown>"
        model.chats.title_of.return_value = "News"
        model.added_reactions.return_value = added
        ctrl = make_controller(model=model)
        said: list[str] = []
        with (
            patch.object(controllers, "suspend") as suspend,
            patch.object(controllers.Controller, "present_info", said.append),
            patch.object(utils, "EMOJI_CLUSTERS", False),
        ):
            run = suspend.return_value.__enter__.return_value.run_with_input
            ctrl.show_reactions()
        if not run.called:
            return None, said
        cmd, text = run.call_args[0]
        self.assertEqual(cmd, config.VIEW_TEXT_CMD)
        return text, said

    def test_one_row_for_each_who_reacted(self) -> None:
        added = [
            {"type": FIRE, "sender_id": user(3)},
            {"type": LIKE, "sender_id": user(2)},
            {"type": LIKE, "sender_id": user(1), "is_outgoing": True},
        ]
        message = reacted(reaction(LIKE, 2), reaction(FIRE, 1))
        text, said = self.show(message, added)
        self.assertEqual(text, "🔥 Bob\n👍 Alice A @alice\n👍 You")
        self.assertEqual(said, [])

    def test_the_rest_is_counted(self) -> None:
        added = [{"type": LIKE, "sender_id": user(2)}]
        text, _ = self.show(reacted(reaction(LIKE, 4), reaction(FIRE, 2)), added)
        self.assertEqual(text, "👍 Alice A @alice\n… and 5 more")

    def test_chats_and_users_without_names(self) -> None:
        added = [
            {"type": LIKE, "sender_id": {"@type": "messageSenderChat", "chat_id": -5}},
            {"type": LIKE, "sender_id": user(4)},
            {"type": {"@type": "reactionTypeCustomEmoji"}, "sender_id": user(3)},
        ]
        text, _ = self.show(reacted(reaction(LIKE, 3)), added)
        self.assertEqual(text, "👍 News\n👍 <Unknown>\n◆ Bob")

    def test_my_reaction_among_the_last_senders_of_the_msg(self) -> None:
        text, _ = self.show(
            reacted(reaction(LIKE, 1)), [{"type": LIKE, "sender_id": user(1)}]
        )
        self.assertEqual(text, "👍 You")

    def test_says_when_there_are_no_reactions(self) -> None:
        self.assertEqual(self.show(reacted(), []), (None, ["No reactions"]))
        plain = msg(text_msg("hi")["content"], chat_id=7)
        self.assertEqual(self.show(plain, []), (None, ["No reactions"]))

    def test_says_when_telegram_does_not_tell(self) -> None:
        text, said = self.show(reacted(reaction(LIKE, 50)), [])
        self.assertIsNone(text)
        self.assertEqual(said, ["Telegram doesn't tell who reacted here"])

    def test_it_is_on_w(self) -> None:
        self.assertEqual(controllers.msg_handler["w"].__name__, "show_reactions")
