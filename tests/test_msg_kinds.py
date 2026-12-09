import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config, icons
from tg.msg import MsgProxy
from tg.utils import string_len_dwc
from tg.views import (
    FLAGS,
    MSG_INDENT,
    ChatView,
    MsgView,
    gutter,
    is_service,
    media_line,
    parse_content,
    service_text,
)


def message(content: dict[str, Any], sender: int = 1, **extra: Any) -> MsgProxy:
    return MsgProxy(
        {
            "@type": "message",
            "id": 1,
            "chat_id": 1,
            "date": 0,
            "sender_id": {"user_id": sender},
            "content": content,
            **extra,
        }
    )


def users() -> MagicMock:
    users = MagicMock()
    users.get_user_label.side_effect = {1: "Paul", 2: "Bob"}.get
    return users


def text(line: list[tuple[str, int]]) -> str:
    return "".join(part for part, _ in line)


class MsgKindsTest(unittest.TestCase):
    def test_animated_emoji_is_text_not_service(self) -> None:
        msg = message({"@type": "messageAnimatedEmoji", "emoji": "👍"})
        self.assertFalse(is_service(msg))
        self.assertEqual(parse_content(msg, users()), "👍")

    def test_service_messages_name_who_did_it(self) -> None:
        pin = message({"@type": "messagePinMessage", "message_id": 5})
        self.assertEqual(service_text(pin, users()), "Paul pinned a message")
        left = message({"@type": "messageChatDeleteMember", "user_id": 1})
        self.assertEqual(service_text(left, users()), "Paul left")
        other = message({"@type": "messageChatSetBackground"})
        self.assertEqual(service_text(other, users()), "Paul chat set background")

    def test_calls(self) -> None:
        missed = {"@type": "callDiscardReasonMissed"}
        hung_up = {"@type": "callDiscardReasonHungUp"}
        call = {"@type": "messageCall", "is_video": False, "duration": 0}
        with patch.object(config, "MSG_KIND_GLYPHS", {}):
            line = media_line(message({**call, "discard_reason": missed}))
            self.assertEqual(text(line), "📞 missed call")
            out = message(
                {**call, "duration": 151, "discard_reason": hung_up}, is_outgoing=True
            )
            self.assertEqual(text(media_line(out)), "📞 outgoing call 2:31")

    def test_expired_and_unsupported_are_media(self) -> None:
        with patch.object(config, "MSG_KIND_GLYPHS", {}):
            expired = message({"@type": "messageExpiredPhoto"})
            self.assertEqual(text(media_line(expired)), "⌛ expired photo")
        unsupported = message({"@type": "messageUnsupported"})
        self.assertFalse(is_service(unsupported))

    def test_unplayed_voice_is_colored(self) -> None:
        voice = {
            "@type": "messageVoiceNote",
            "voice_note": {"duration": 3, "voice": {"size": 0, "local": {}}},
        }
        unplayed = media_line(message({**voice, "is_listened": False}))
        played = media_line(message({**voice, "is_listened": True}))
        self.assertTrue(all(style & FLAGS for _, style in unplayed))
        self.assertFalse(any(style & FLAGS for _, style in played))
        self.assertNotIn("new", text(unplayed))

    def test_glyph_override_and_hidden(self) -> None:
        voice = message(
            {
                "@type": "messageVoiceNote",
                "voice_note": {"duration": 3, "voice": {"size": 0, "local": {}}},
                "is_listened": True,
            }
        )
        with patch.object(config, "MSG_KIND_GLYPHS", {"voice": "V"}):
            self.assertEqual(text(media_line(voice)), "V voice 0:03")
        with patch.object(config, "MSG_KIND_GLYPHS", {"voice": ""}):
            self.assertEqual(text(media_line(voice)), "voice 0:03")


class ReviewFixesTest(unittest.TestCase):
    def test_poll_with_formatted_text(self) -> None:
        poll = message(
            {
                "@type": "messagePoll",
                "poll": {
                    "question": {"@type": "formattedText", "text": "Lunch?"},
                    "is_closed": False,
                    "options": [
                        {
                            "text": {"@type": "formattedText", "text": "Pizza"},
                            "voter_count": 3,
                            "vote_percentage": 60,
                        }
                    ],
                },
            }
        )
        with patch.object(config, "MSG_KIND_GLYPHS", {}):
            self.assertEqual(
                parse_content(poll, users()), "📊 poll Lunch?\n * 3 (60%) | Pizza"
            )

    def test_line_breaks_in_poll_and_service_text_are_flattened(self) -> None:
        poll = message(
            {
                "@type": "messagePoll",
                "poll": {"question": "Two\nlines?", "is_closed": False, "options": []},
            }
        )
        self.assertNotIn("\n", text(media_line(poll)))
        custom = message({"@type": "messageCustomServiceAction", "text": "a\nb"})
        self.assertEqual(service_text(custom, users()), "a b")
        empty = message({"@type": "messageCustomServiceAction", "text": ""})
        self.assertEqual(service_text(empty, users()), "service message")

    def test_open_call_has_no_local_path(self) -> None:
        call = message({"@type": "messageCall", "duration": 3})
        self.assertIsNone(call.local_path)

    def test_group_preview_of_service_message_has_no_sender_prefix(self) -> None:
        view = ChatView.__new__(ChatView)
        view.model = MagicMock()
        view.model.users = users()
        joined = {"@type": "messageChatJoinByLink"}
        chat = {
            "type": {"@type": "chatTypeBasicGroup"},
            "last_message": message(joined, sender=2).msg,
        }
        self.assertEqual(
            view._get_last_msg_data(chat), (None, "Bob joined via invite link")
        )

    def test_marked_service_message_shows_mark(self) -> None:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 20, 60
        view.model = MagicMock()
        view.model.users = users()
        view._is_marked = lambda msg_proxy: True
        pin = message({"@type": "messagePinMessage", "message_id": 5})
        with patch.object(config, "MSG_FLAGS", {"selected": "X"}):
            rows, _ = view._msg_rows(pin, False)
        self.assertIn("X Paul pinned a message", text(rows[0]))

    def test_wide_glyph_keeps_gutter_width(self) -> None:
        row = gutter([("voice", 0)], "VOICE")
        self.assertEqual(string_len_dwc(text(row[:3])), MSG_INDENT)


class MediaPreviewTest(unittest.TestCase):
    def media(self, caption: str) -> MsgProxy:
        file = {
            "id": 7,
            "size": 120_000,
            "local": {
                "is_downloading_completed": False,
                "is_downloading_active": False,
                "downloaded_size": 0,
            },
        }
        content = {
            "@type": "messageVideo",
            "video": {"video": file, "duration": 12, "file_name": "a.mp4"},
            "caption": {"text": caption, "entities": []},
        }
        return message(content)

    def test_caption_follows_the_type(self) -> None:
        with patch.object(config, "MSG_KIND_GLYPHS", {"video": ""}):
            preview = parse_content(self.media("Look\nat this"), users())
        self.assertEqual(preview, "video · Look at this")

    def test_photo_shows_glyph_type_and_caption(self) -> None:
        file = {"id": 8, "size": 10, "local": {"is_downloading_completed": True}}
        photo = message(
            {
                "@type": "messagePhoto",
                "photo": {"sizes": [{"photo": file}]},
                "caption": {"text": "Sunset", "entities": []},
            }
        )
        with patch.object(config, "MSG_KIND_GLYPHS", {"photo": "📷"}):
            self.assertEqual(parse_content(photo, users()), "📷 photo · Sunset")

    def test_blank_caption_is_ignored(self) -> None:
        with patch.object(config, "MSG_KIND_GLYPHS", {"video": ""}):
            preview = parse_content(self.media(" \n "), users())
        self.assertEqual(preview, "video a.mp4 · 0:12")

    def test_no_caption_keeps_details_without_size(self) -> None:
        with patch.object(config, "MSG_KIND_GLYPHS", {"video": ""}):
            preview = parse_content(self.media(""), users())
        self.assertEqual(preview, "video a.mp4 · 0:12")

    def test_msgs_pane_keeps_size_and_download_mark(self) -> None:
        with patch.object(config, "MSG_KIND_GLYPHS", {"video": ""}):
            line = text(media_line(self.media("hi")))
        self.assertIn("117.2KB", line)
        self.assertIn("↓", line)


class FlagGlyphTest(unittest.TestCase):
    def test_empty_glyph_hides_flag(self) -> None:
        with patch.object(config, "CHAT_FLAGS", {"pinned": "P", "muted": ""}):
            self.assertEqual(ChatView._flags_label(["pinned", "muted"]), "P")


class NerdIconsTest(unittest.TestCase):
    def test_nerd_sets_cover_defaults_with_one_cell_icons(self) -> None:
        pairs = (
            (icons.CHAT_FLAGS, icons.NERD_CHAT_FLAGS),
            (icons.MSG_FLAGS, icons.NERD_MSG_FLAGS),
            (icons.MSG_KIND_GLYPHS, icons.NERD_MSG_KIND_GLYPHS),
        )
        for default, nerd in pairs:
            self.assertLessEqual(set(default), set(nerd))
            self.assertTrue(all(string_len_dwc(icon) == 1 for icon in nerd.values()))


if __name__ == "__main__":
    unittest.main()
