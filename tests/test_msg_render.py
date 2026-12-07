import unittest
from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.msg import MsgProxy
from tg.utils import entity_urls, string_len_dwc, wrap_spans
from tg.views import BOLD, DIM, FLAGS, MSG_INDENT, UNDERLINE, MsgView, format_text

IND = " " * MSG_INDENT
LOCAL = {"is_downloading_completed": True, "is_downloading_active": False}


def row_text(row: list[tuple[str, int]]) -> str:
    return "".join(text for text, _ in row)


def text_msg(text: str, entities: list[dict[str, Any]] | None = None) -> MsgProxy:
    return MsgProxy(
        {
            "@type": "message",
            "id": 1,
            "chat_id": 1,
            "date": int(datetime(2026, 12, 1, 21, 58, 23).timestamp()),
            "sender_id": {},
            "content": {
                "@type": "messageText",
                "text": {"text": text, "entities": entities or []},
            },
        }
    )


def entity(kind: str, offset: int, length: int, **extra: Any) -> dict[str, Any]:
    return {"offset": offset, "length": length, "type": {"@type": kind, **extra}}


class WrapSpansTest(unittest.TestCase):
    def test_breaks_at_spaces(self) -> None:
        rows = wrap_spans([("one two three", 0)], 8)
        self.assertEqual([row_text(r) for r in rows], ["one two", "three"])

    def test_hard_breaks_long_words(self) -> None:
        rows = wrap_spans([("abcdefghij", 0)], 4)
        self.assertEqual([row_text(r) for r in rows], ["abcd", "efgh", "ij"])

    def test_wide_chars_never_exceed_width(self) -> None:
        rows = wrap_spans([("日本語 日本語", 0)], 5)
        self.assertTrue(all(string_len_dwc(row_text(r)) <= 5 for r in rows))
        self.assertEqual("".join(row_text(r) for r in rows), "日本語日本語")

    def test_keeps_styles_across_break(self) -> None:
        rows = wrap_spans([("plain ", 0), ("bold words", BOLD)], 10)
        self.assertEqual(rows, [[("plain ", 0), ("bold", BOLD)], [("words", BOLD)]])

    def test_no_blank_rows_from_extra_spaces(self) -> None:
        for text, width in (("a  b", 1), ("ab  cd", 2), ("x     y", 3)):
            rows = wrap_spans([(text, 0)], width)
            self.assertTrue(all(row_text(r).strip() for r in rows), (text, rows))

    def test_keeps_leading_indent(self) -> None:
        rows = wrap_spans([("    code", 0)], 20)
        self.assertEqual([row_text(r) for r in rows], ["    code"])

    def test_empty_line_is_one_row(self) -> None:
        self.assertEqual(wrap_spans([], 10), [[]])


class EntityUrlsTest(unittest.TestCase):
    def test_url_after_emoji(self) -> None:
        text = "🔥🔥 see https://example.com/a ok"
        offset = len(text[: text.index("https")].encode("utf-16-le")) // 2
        urls = entity_urls(text, [entity("textEntityTypeUrl", offset, 21)])
        self.assertEqual(urls, ["https://example.com/a"])

    def test_text_url_and_other_entities(self) -> None:
        entities = [
            entity("textEntityTypeBold", 0, 3),
            entity("textEntityTypeTextUrl", 4, 4, url="https://example.com"),
        ]
        self.assertEqual(entity_urls("see docs", entities), ["https://example.com"])


class FormatTextTest(unittest.TestCase):
    def test_keeps_newlines_and_blank_lines(self) -> None:
        lines = format_text("a\n\nb", [])
        self.assertEqual([row_text(line) for line in lines], ["a", "", "b"])

    def test_entity_offsets_are_utf16(self) -> None:
        lines = format_text("👍 hi", [entity("textEntityTypeBold", 3, 2)])
        self.assertEqual(lines, [[("👍 ", 0), ("hi", BOLD)]])

    def test_text_url_is_underlined_without_target(self) -> None:
        lines = format_text(
            "see docs\nok",
            [entity("textEntityTypeTextUrl", 4, 4, url="https://example.com")],
        )
        self.assertEqual(lines, [[("see ", 0), ("docs", UNDERLINE)], [("ok", 0)]])

    def test_tabs_and_carriage_returns(self) -> None:
        lines = format_text("a\tb\r\nc", [])
        self.assertEqual([row_text(line) for line in lines], ["a    b", "c"])


class MsgRowsTest(unittest.TestCase):
    def view(self, width: int = 80, height: int = 20) -> MsgView:
        view = MsgView.__new__(MsgView)
        view.h, view.w = height, width
        view.model = MagicMock()
        view.model.users.get_user_label.return_value = "Bro"
        view._get_flags = lambda msg_proxy: ""
        return view

    def rows(
        self, view: MsgView, msg: MsgProxy, selected: bool = False
    ) -> list[list[tuple[str, int]]]:
        rows, _ = view._msg_rows(msg, selected)
        return rows

    def test_time_on_first_line_at_right_edge(self) -> None:
        rows = self.rows(self.view(width=30), text_msg("hello\nworld"))
        texts = [row_text(r) for r in rows]
        self.assertEqual(texts, [f"{IND}hello" + " " * 16 + "21:58", f"{IND}world"])
        self.assertEqual(string_len_dwc(texts[0]), 29)

    def test_media_time_lines_up_with_text_time(self) -> None:
        view = self.view(width=40)
        voice = MsgProxy(
            {
                **text_msg("").msg,
                "content": {
                    "@type": "messageVoiceNote",
                    "voice_note": {
                        "duration": 39,
                        "voice": {"size": 100, "local": LOCAL},
                    },
                    "is_listened": True,
                },
            }
        )
        with patch.object(config, "MSG_KIND_GLYPHS", {}):
            media = row_text(self.rows(view, voice)[0])
        text = row_text(self.rows(view, text_msg("hello"))[0])
        self.assertEqual(string_len_dwc(media), string_len_dwc(text))
        self.assertTrue(media.endswith("21:58"))
        self.assertTrue(media.startswith("🎤 voice 0:39"))

    def test_flags_and_edited_mark_before_time(self) -> None:
        view = self.view(width=30)
        view._get_flags = lambda msg_proxy: "✓✓"
        msg = text_msg("hi\nthere")
        msg.msg["edit_date"] = 1
        with patch.object(config, "MSG_FLAGS", {}):
            rows = self.rows(view, msg)
        self.assertEqual(rows[0][-3:], [("✓✓ ", FLAGS), ("✎ ", FLAGS), ("21:58", DIM)])
        self.assertEqual(row_text(rows[1]), f"{IND}there")
        with patch.object(config, "MSG_FLAGS", {"edited": "E"}):
            self.assertTrue(row_text(self.rows(view, msg)[0]).endswith("✓✓ E 21:58"))

    def test_selected_mark_right_before_time(self) -> None:
        view = self.view(width=30)
        view._get_flags = lambda msg_proxy: "✓✓"
        view._is_marked = lambda msg_proxy: True
        with patch.object(config, "MSG_FLAGS", {}):
            row = row_text(self.rows(view, text_msg("hi"))[0])
        self.assertTrue(row.endswith("✓✓ ▣ 21:58"))
        self.assertEqual(string_len_dwc(row), 29)

    def test_text_wraps_before_time(self) -> None:
        rows = self.rows(self.view(width=30), text_msg("word " * 10))
        self.assertTrue(row_text(rows[0]).endswith(" 21:58"))
        self.assertEqual(row_text(rows[0]), f"{IND}word word word word  21:58")

    def test_reply_quote_shows_sender_and_one_line(self) -> None:
        view = self.view(width=30)
        model = MagicMock()
        model.users.get_user_label.return_value = "Bro"
        model.msgs.reply_message.return_value = text_msg("q " * 40).msg
        view.model = model
        msg = text_msg("hi")
        msg.msg["reply_to"] = {
            "@type": "messageReplyToMessage",
            "chat_id": 1,
            "message_id": 7,
        }
        with patch("tg.views.parse_content", lambda msg, users: "q " * 40):
            texts = [row_text(r) for r in self.rows(view, msg)]
        self.assertEqual(len(texts), 3)
        self.assertTrue(
            texts[0].startswith(f"{IND}▎Bro ") and texts[0].endswith("21:58")
        )
        self.assertTrue(texts[1].startswith(f"{IND}▎q q") and texts[1].endswith("…"))
        self.assertEqual(texts[2], f"{IND}hi")
        self.assertTrue(all(string_len_dwc(text) < 30 for text in texts))

    def test_flags_default_to_glyphs(self) -> None:
        view = self.view()
        del view._get_flags
        chat = {
            "id": 1,
            "last_read_inbox_message_id": 0,
            "last_read_outbox_message_id": 5,
        }
        view.model.chats.chats = [chat]
        view.model.current_chat = 0
        view.model.selected = {1: []}
        view.model.is_me = lambda user_id: True
        with patch.object(config, "MSG_FLAGS", {}):
            self.assertEqual(view._get_flags(text_msg("hi")), "✓✓")
        with patch.object(config, "MSG_FLAGS", {"seen": "read"}):
            self.assertEqual(view._get_flags(text_msg("hi")), "read")

    def test_rows_fit_pane(self) -> None:
        for width in (20, 50, 80):
            rows = self.rows(self.view(width=width), text_msg("word " * 40))
            self.assertTrue(all(string_len_dwc(row_text(r)) < width for r in rows))

    def test_long_msg_collapses_unless_selected(self) -> None:
        msg = text_msg("\n".join(str(i) for i in range(15)))
        view = self.view()
        with patch.object(config, "MSG_MAX_LINES", 5):
            rows = self.rows(view, msg)
            self.assertEqual(len(rows), 5)
            self.assertTrue(row_text(rows[-1]).endswith("… +11 lines"))
            self.assertEqual(len(self.rows(view, msg, selected=True)), 15)

    def test_selected_msg_and_name_fit_pane(self) -> None:
        msg = text_msg("\n".join(str(i) for i in range(50)))
        view = self.view(height=10)
        self.assertEqual(len(self.rows(view, msg, selected=True)), 8)
        items = view._place_msgs(0, [(0, msg.msg)], 0)
        self.assertEqual([(len(r), line) for r, _, line, _ in items], [(9, 1)])


class LinkPreviewTest(unittest.TestCase):
    def lines(self, preview: dict[str, Any], key: str = "link_preview") -> list[str]:
        msg = text_msg("https://youtu.be/x")
        msg.msg["content"][key] = preview
        return [row_text(line) for line in MsgView._link_preview(msg, 40)]

    def test_link_preview(self) -> None:
        preview = {
            "@type": "linkPreview",
            "url": "https://youtu.be/x",
            "site_name": "YouTube",
            "title": "Almost Nothing",
            "description": {"@type": "formattedText", "text": "Death\nStranding"},
            "type": {"@type": "linkPreviewTypeEmbeddedVideoPlayer"},
        }
        self.assertEqual(
            self.lines(preview), ["▎YouTube: Almost Nothing", "▎Death Stranding"]
        )

    def test_old_web_page_shape(self) -> None:
        page = {"type": "article", "site_name": "GitHub", "title": "tg"}
        self.assertEqual(self.lines(page, "web_page"), ["▎GitHub: tg"])

    def test_photo_shows_title_only(self) -> None:
        photo = {"title": "repo", "type": {"@type": "linkPreviewTypePhoto"}}
        self.assertEqual(self.lines(photo), ["▎repo"])
        self.assertEqual(self.lines({"type": {"@type": "linkPreviewTypePhoto"}}), [])

    def test_long_title_and_description_fit_their_rows(self) -> None:
        words = " ".join(["a" * 30, "b" * 30, "c" * 30, "d" * 30])
        preview = {"title": "title " * 30, "description": {"text": words}}
        lines = self.lines(preview)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].endswith("...") and lines[2].endswith("..."))
        self.assertTrue(all(line.startswith("▎") for line in lines))
        self.assertTrue(all(len(line) <= 40 for line in lines))

    def test_wide_pane_caps_characters(self) -> None:
        msg = text_msg("https://x")
        long = {"title": "t" * 200, "description": {"text": "d" * 400}}
        msg.msg["content"]["link_preview"] = long
        title, description = [row_text(r) for r in MsgView._link_preview(msg, 500)]
        self.assertEqual(len(title), 1 + 80)
        self.assertEqual(len(description), 1 + 160)

    def test_title_without_spaces_keeps_its_text(self) -> None:
        lines = self.lines({"site_name": "YouTube", "title": "日本語のタイトル" * 5})
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("▎YouTube: 日本語"))
        self.assertLessEqual(string_len_dwc(lines[0]), 40)

    def test_null_description_text(self) -> None:
        self.assertEqual(
            self.lines({"title": "t", "description": {"text": None}}), ["▎t"]
        )


class CollectTest(unittest.TestCase):
    def collect(
        self, days_ago: list[int], senders: list[int], height: int = 20
    ) -> list[tuple[str, int]]:
        view = MsgView.__new__(MsgView)
        view.h, view.w = height, 60
        view.model = MagicMock()
        view.model.users.get_user_label.side_effect = lambda s: f"U{s}"
        view._get_flags = lambda msg_proxy: ""
        noon = datetime.combine(date.today(), datetime.min.time()).replace(hour=12)
        msgs = []
        for i, (ago, sender) in enumerate(zip(days_ago, senders)):
            msg = text_msg(f"m{i}").msg
            msg["date"] = int((noon - timedelta(days=ago)).timestamp())
            msg["sender_id"] = {"user_id": sender}
            msgs.append((i, msg))
        with patch.object(config, "TODAY_LABEL", "Today"):
            items = view._place_msgs(0, msgs, 0)
        lines = []
        for rows, _, line, _ in sorted(items, key=lambda item: item[2]):
            lines += [
                (" ".join(row_text(row).split()), line + i)
                for i, row in enumerate(rows)
            ]
        return lines

    def screen(self, *args: Any, **kwargs: Any) -> list[str]:
        return [text for text, _ in self.collect(*args, **kwargs)]

    def test_name_line_only_when_sender_changes(self) -> None:
        screen = self.screen([0, 0, 0, 0], [2, 2, 1, 1])
        self.assertEqual(
            screen,
            [
                "Today",
                "U1",
                "m3 12:00",
                "m2 12:00",
                "U2",
                "m1 12:00",
                "m0 12:00",
            ],
        )

    def test_day_separator_and_name_after_it(self) -> None:
        older = (date.today() - timedelta(days=2)).strftime(config.DATE_FORMAT)
        screen = self.screen([0, 2], [1, 1])
        self.assertEqual(screen, [older, "U1", "m1 12:00", "Today", "U1", "m0 12:00"])

    def test_top_message_gets_name_when_it_fits(self) -> None:
        screen = self.screen([0] * 10, [1] * 10, height=5)
        self.assertEqual(screen, ["U1", "m2 12:00", "m1 12:00", "m0 12:00"])

    def test_rows_are_unique_and_below_title(self) -> None:
        lines = [line for _, line in self.collect([0, 1, 2, 3], [1, 2, 1, 2], height=7)]
        self.assertTrue(all(line >= 1 for line in lines))
        self.assertEqual(len(lines), len(set(lines)))


class CollectOnceTest(unittest.TestCase):
    def test_each_message_laid_out_once(self) -> None:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 20, 60
        view.model = MagicMock()
        view.model.users.get_user_label.side_effect = lambda s: f"U{s}"
        view._get_flags = lambda msg_proxy: ""
        msgs = []
        for i in range(30):
            msg = text_msg("word " * 40).msg
            msg["id"] = i
            msgs.append((i, msg))
        calls: list[int] = []
        rows = view._msg_rows

        def counted(msg_proxy: MsgProxy, is_selected: bool) -> Any:
            calls.append(msg_proxy.msg_id)
            return rows(msg_proxy, is_selected)

        view._msg_rows = counted
        items = view._place_msgs(20, msgs, 0)
        self.assertTrue(any(selected for _, selected, _, _ in items))
        self.assertEqual(len(calls), len(set(calls)))


class ScrollTest(unittest.TestCase):
    def view(self) -> MsgView:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 12, 60
        view.model = MagicMock()
        view.model.users.get_user_label.side_effect = lambda s: f"U{s}"
        view._get_flags = lambda msg_proxy: ""
        return view

    def msgs(self, count: int, lines: int = 1) -> list[tuple[int, dict[str, Any]]]:
        result = []
        for i in range(count):
            msg = text_msg("\n".join(f"m{i}.{j}" for j in range(lines))).msg
            msg["id"] = 1000 - i
            msg["sender_id"] = {"user_id": i % 2}
            result.append((i, msg))
        return result

    def screen(self, items: list[tuple[list[Any], bool, int, int]]) -> list[str]:
        lines = []
        for rows, _, line, _ in sorted(items, key=lambda item: item[2]):
            lines += [" ".join(row_text(row).split()) for row in rows]
        return lines

    def test_smooth_keeps_the_view_until_the_margin(self) -> None:
        view, msgs = self.view(), self.msgs(40)
        first = self.screen(view._place_msgs(0, msgs, 7))
        self.assertEqual(self.screen(view._place_msgs(1, msgs, 7)), first)
        for i in range(2, 8):
            view._place_msgs(i, msgs, 7)
        self.assertGreaterEqual(view.last_y[msgs[7][1]["id"]], view.top + 3)

    def test_new_msg_shows_when_the_newest_was_visible(self) -> None:
        view, msgs = self.view(), self.msgs(40)
        view._place_msgs(2, msgs, 7)
        newer = self.msgs(41)
        newer[0][1]["id"] = 2000
        shifted = [(i + 1, msg) for i, msg in msgs]
        screen = self.screen(view._place_msgs(3, [(0, newer[0][1]), *shifted], 7))
        self.assertTrue(any("m0.0" in line for line in screen[-2:]))

    def test_jump_from_the_bottom_lands_in_the_middle(self) -> None:
        view, msgs = self.view(), self.msgs(40)
        view._place_msgs(0, msgs, 7)
        view._place_msgs(20, msgs, 7)
        area = view.body_h - view.top
        middle = view.top + (area - 2) // 2
        self.assertEqual(view.last_y[msgs[20][1]["id"]], middle)

    def test_top_msg_keeps_its_name_when_cut(self) -> None:
        view, msgs = self.view(), self.msgs(40, lines=4)
        items = view._place_msgs(6, msgs, 7)
        top_rows = min(items, key=lambda item: item[2])[0]
        self.assertTrue(row_text(top_rows[0]).strip().startswith("U"))

    def test_renders_only_what_fits(self) -> None:
        view, msgs = self.view(), self.msgs(300)
        calls: list[int] = []
        rows = view._msg_rows

        def counted(msg_proxy: MsgProxy, is_selected: bool) -> Any:
            calls.append(msg_proxy.msg_id)
            return rows(msg_proxy, is_selected)

        view._msg_rows = counted
        view._place_msgs(150, msgs, 7)
        self.assertLess(len(calls), 40)


if __name__ == "__main__":
    unittest.main()
