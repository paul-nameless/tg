import unittest
from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.msg import MsgProxy
from tg.utils import entity_urls, string_len_dwc, wrap_spans
from tg.views import BOLD, FLAGS, UNDERLINE, MsgView, format_text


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
        view._get_flags = lambda msg_proxy: ""  # type: ignore[method-assign]
        return view

    def rows(
        self, view: MsgView, msg: MsgProxy, selected: bool = False
    ) -> list[list[tuple[str, int]]]:
        rows, _ = view._msg_rows(msg, selected)
        return rows

    def test_time_gutter_aligns_all_lines(self) -> None:
        texts = [row_text(r) for r in self.rows(self.view(), text_msg("hello\nworld"))]
        self.assertEqual(texts, [" 21:58 ┊ hello", "       ┊ world"])

    def test_edited_mark_between_time_and_gutter(self) -> None:
        msg = text_msg("hi\nthere")
        msg.msg["edit_date"] = 1
        with patch.object(config, "MSG_FLAGS", {}):
            texts = [row_text(r) for r in self.rows(self.view(), msg)]
        self.assertEqual(texts, [" 21:58✱┊ hi", "       ┊ there"])
        with patch.object(config, "MSG_FLAGS", {"edited": "✏️"}):
            self.assertEqual(row_text(self.rows(self.view(), msg)[0]), " 21:58✏┊ hi")
        with patch.object(config, "MSG_FLAGS", {"edited": "📝"}):
            self.assertEqual(row_text(self.rows(self.view(), msg)[0]), " 21:58✱┊ hi")
        with patch.object(config, "MSG_FLAGS", {"edited": "E"}):
            self.assertEqual(row_text(self.rows(self.view(), msg)[0]), " 21:58E┊ hi")

    def test_flags_follow_first_line(self) -> None:
        view = self.view()
        view._get_flags = lambda msg_proxy: "E"  # type: ignore[method-assign]
        rows = self.rows(view, text_msg("hi\nthere"))
        self.assertEqual(rows[0][-1], (" E", FLAGS))

    def test_flags_skip_reply_quote(self) -> None:
        view = self.view(width=30)
        view._get_flags = lambda msg_proxy: "✓✓"  # type: ignore[method-assign]
        view._reply_line = lambda msg_proxy, width: [("> " + "q" * (width - 2), 0)]  # type: ignore[method-assign]
        texts = [row_text(r) for r in self.rows(view, text_msg("hi"))]
        self.assertEqual(len(texts), 2)
        self.assertTrue(texts[1].endswith("hi ✓✓"))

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
        items = view._collect_msgs_to_draw(0, [(0, msg.msg)], 0)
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
            self.lines(preview), [" | YouTube: Almost Nothing", " | Death Stranding"]
        )

    def test_old_web_page_shape(self) -> None:
        page = {"type": "article", "site_name": "GitHub", "title": "tg"}
        self.assertEqual(self.lines(page, "web_page"), [" | GitHub: tg"])

    def test_photo_shows_title_only(self) -> None:
        photo = {"title": "repo", "type": {"@type": "linkPreviewTypePhoto"}}
        self.assertEqual(self.lines(photo), [" | repo"])
        self.assertEqual(self.lines({"type": {"@type": "linkPreviewTypePhoto"}}), [])

    def test_long_title_and_description_fit_their_rows(self) -> None:
        words = " ".join(["a" * 30, "b" * 30, "c" * 30, "d" * 30])
        preview = {"title": "title " * 30, "description": {"text": words}}
        lines = self.lines(preview)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].endswith("...") and lines[2].endswith("..."))
        self.assertTrue(all(line.startswith(" | ") for line in lines))
        self.assertTrue(all(len(line) <= 40 for line in lines))

    def test_wide_pane_caps_characters(self) -> None:
        msg = text_msg("https://x")
        long = {"title": "t" * 200, "description": {"text": "d" * 400}}
        msg.msg["content"]["link_preview"] = long
        title, description = [row_text(r) for r in MsgView._link_preview(msg, 500)]
        self.assertEqual(len(title), 3 + 80)
        self.assertEqual(len(description), 3 + 160)

    def test_title_without_spaces_keeps_its_text(self) -> None:
        lines = self.lines({"site_name": "YouTube", "title": "日本語のタイトル" * 5})
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith(" | YouTube: 日本語"))
        self.assertLessEqual(string_len_dwc(lines[0]), 40)

    def test_null_description_text(self) -> None:
        self.assertEqual(
            self.lines({"title": "t", "description": {"text": None}}), [" | t"]
        )


class CollectTest(unittest.TestCase):
    def collect(
        self, days_ago: list[int], senders: list[int], height: int = 20
    ) -> list[tuple[str, int]]:
        view = MsgView.__new__(MsgView)
        view.h, view.w = height, 60
        view.model = MagicMock()
        view.model.users.get_user_label.side_effect = lambda s: f"U{s}"
        view._get_flags = lambda msg_proxy: ""  # type: ignore[method-assign]
        noon = datetime.combine(date.today(), datetime.min.time()).replace(hour=12)
        msgs = []
        for i, (ago, sender) in enumerate(zip(days_ago, senders)):
            msg = text_msg(f"m{i}").msg
            msg["date"] = int((noon - timedelta(days=ago)).timestamp())
            msg["sender_id"] = {"user_id": sender}
            msgs.append((i, msg))
        with patch.object(config, "TODAY_LABEL", "Today"):
            items = view._collect_msgs_to_draw(0, msgs, 0)
        lines = []
        for rows, _, line, _ in sorted(items, key=lambda item: item[2]):
            lines += [(row_text(row).strip(), line + i) for i, row in enumerate(rows)]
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
                "12:00 ┊ m3",
                "12:00 ┊ m2",
                "U2",
                "12:00 ┊ m1",
                "12:00 ┊ m0",
            ],
        )

    def test_day_separator_and_name_after_it(self) -> None:
        older = (date.today() - timedelta(days=2)).strftime(config.DATE_FORMAT)
        screen = self.screen([0, 2], [1, 1])
        self.assertEqual(
            screen, [older, "U1", "12:00 ┊ m1", "Today", "U1", "12:00 ┊ m0"]
        )

    def test_top_message_gets_name_when_it_fits(self) -> None:
        screen = self.screen([0] * 10, [1] * 10, height=5)
        self.assertEqual(screen, ["U1", "12:00 ┊ m2", "12:00 ┊ m1", "12:00 ┊ m0"])

    def test_rows_are_unique_and_below_title(self) -> None:
        lines = [line for _, line in self.collect([0, 1, 2, 3], [1, 2, 1, 2], height=7)]
        self.assertTrue(all(line >= 1 for line in lines))
        self.assertEqual(len(lines), len(set(lines)))


if __name__ == "__main__":
    unittest.main()
