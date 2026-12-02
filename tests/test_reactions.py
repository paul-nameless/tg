import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.controllers import emoji_name, reaction_choices
from tg.msg import MsgProxy
from tg.update_handlers import update_message_interaction_info
from tg.utils import wrap_spans
from tg.views import BOLD, FLAGS, HEART, REACTION, MsgView, reactions_line


def emoji(char: str, premium: bool = False) -> dict[str, Any]:
    return {
        "type": {"@type": "reactionTypeEmoji", "emoji": char},
        "needs_premium": premium,
    }


def reaction(kind: dict[str, Any], count: int, chosen: bool = False) -> dict[str, Any]:
    return {"type": kind, "total_count": count, "is_chosen": chosen}


class ReactionsLineTest(unittest.TestCase):
    def test_counts_and_own_reaction(self) -> None:
        line = reactions_line(
            [
                reaction({"@type": "reactionTypeEmoji", "emoji": "👍"}, 3, chosen=True),
                reaction({"@type": "reactionTypeCustomEmoji", "custom_emoji_id": 1}, 1),
                reaction({"@type": "reactionTypePaid"}, 2),
            ]
        )
        nb = "\xa0"
        self.assertEqual(
            line,
            [
                (f"{nb}👍{nb}3{nb}", REACTION | FLAGS | BOLD),
                (" ", 0),
                (f"{nb}◆{nb}", REACTION),
                (" ", 0),
                (f"{nb}⭐{nb}2{nb}", REACTION),
            ],
        )

    def test_pills_are_not_split_by_wrap(self) -> None:
        line = reactions_line([reaction({"@type": "reactionTypePaid"}, 10)] * 6)
        for row in wrap_spans(line, 20):
            texts = [text for text, _ in row]
            self.assertTrue(all(t == " " or t.startswith("\xa0") for t in texts))

    def test_heart_is_text_style_and_red(self) -> None:
        line = reactions_line(
            [reaction({"@type": "reactionTypeEmoji", "emoji": "❤\ufe0f"}, 1)]
        )
        self.assertEqual(line, [("\xa0❤\xa0", REACTION | HEART)])

    def test_no_reactions(self) -> None:
        self.assertEqual(reactions_line([]), [])

    def test_msg_without_interaction_info(self) -> None:
        self.assertEqual(MsgProxy({"interaction_info": None}).reactions, [])


def long_msg_view(h: int, reactions: list[dict[str, Any]]) -> tuple[MsgView, MsgProxy]:
    view = MsgView.__new__(MsgView)
    view.h, view.w = h, 60
    view.model = MagicMock()
    view.model.users.get_user_label.return_value = "Bro"
    view._get_flags = lambda msg_proxy: ""  # type: ignore[method-assign]
    msg = MsgProxy(
        {
            "@type": "message",
            "id": 1,
            "chat_id": 1,
            "date": 0,
            "sender_id": {},
            "content": {
                "@type": "messageText",
                "text": {"text": "\n".join(str(i) for i in range(20))},
            },
            "interaction_info": {"reactions": {"reactions": reactions}},
        }
    )
    return view, msg


class ReactionsInLongMsgTest(unittest.TestCase):
    def test_reactions_survive_collapse(self) -> None:
        view, msg = long_msg_view(30, [reaction({}, 2)])
        with patch.object(config, "MSG_MAX_LINES", 5):
            rows, _ = view._msg_rows(msg, False)
        texts = ["".join(text for text, _ in row) for row in rows]
        self.assertEqual(len(rows), 6)
        self.assertIn("… +16 lines", texts[4])
        self.assertIn("? 2", texts[5].replace("\xa0", " "))

    def test_selected_msg_fits_short_pane_with_many_reactions(self) -> None:
        view, msg = long_msg_view(6, [reaction({}, 10)] * 60)
        rows, _ = view._msg_rows(msg, True)
        self.assertLessEqual(len(rows), view.h - 2)


class ReactionChoicesTest(unittest.TestCase):
    def test_order_dedupe_and_premium(self) -> None:
        available = {
            "top_reactions": [emoji("👍"), emoji("🔥")],
            "recent_reactions": [emoji("👍"), {"type": {"@type": "reactionTypePaid"}}],
            "popular_reactions": [emoji("🦄", premium=True), emoji("❤️")],
        }
        self.assertEqual(
            reaction_choices(available, ["🎉"], premium=False), ["🎉", "👍", "🔥", "❤️"]
        )
        self.assertIn("🦄", reaction_choices(available, [], premium=True))

    def test_nothing_available(self) -> None:
        self.assertEqual(reaction_choices({}, [], premium=False), [])

    def test_emoji_name(self) -> None:
        self.assertEqual(emoji_name("👍"), "thumbs up sign")
        self.assertEqual(emoji_name("❤️"), "heavy black heart")


class InteractionUpdateTest(unittest.TestCase):
    def test_stores_reactions_and_redraws_current_chat(self) -> None:
        controller = MagicMock()
        controller.model.current_chat_id = 5
        info = {"reactions": {"reactions": [reaction({}, 1)]}}
        update_message_interaction_info(
            controller, {"chat_id": 5, "message_id": 7, "interaction_info": info}
        )
        controller.model.msgs.update_msg.assert_called_once_with(
            5, 7, interaction_info=info
        )
        controller.render_msgs.assert_called_once()


if __name__ == "__main__":
    unittest.main()
