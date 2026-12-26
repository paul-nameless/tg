import time
import unittest
from typing import Any
from unittest import mock

from tests.helpers import make_controller, text_msg
from tg.controllers import Controller
from tg.input import Editor
from tg.tdlib import edited_text

ME = {"user_id": 1}


class EditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.is_me.return_value = True
        self.model.msg_properties.return_value = {"can_be_edited": True}
        self.model.msgs.edit_message.return_value = ""
        self.view = mock.Mock()
        self.ctrl = make_controller(model=self.model, view=self.view)
        self.shown: list[str] = []

    def edit(self, text: str, typed: str | None) -> None:
        self.model.current_msg = text_msg(text, id=5, chat_id=7, sender_id=ME)

        def get_input(prefix: str, editor: Editor, _: Any) -> str | None:
            self.shown.append(f"{prefix}{editor.text}")
            self.model.current_msg = text_msg("new", id=6, chat_id=7, sender_id=ME)
            return typed

        self.view.status.get_input.side_effect = get_input
        self.ctrl.edit_msg()

    def test_edits_in_input_line(self) -> None:
        self.edit("hello", "hello there ")
        self.assertEqual(self.shown, ["✎ hello"])
        self.model.msgs.edit_message.assert_called_once_with(
            7, 5, {"text": "hello", "entities": []}, "hello there"
        )

    def test_unchanged_or_cancelled_is_not_saved(self) -> None:
        self.edit("hello", "hello")
        self.edit("hello", None)
        self.model.msgs.edit_message.assert_not_called()

    def test_multiline_opens_editor(self) -> None:
        with mock.patch.object(Controller, "edit_in_editor") as editor:
            self.edit("one\ntwo", "x")
        self.assertEqual(editor.call_args.args[0].text_content, "one\ntwo")
        self.assertEqual(self.shown, [])

    def test_only_my_msgs(self) -> None:
        self.model.is_me.return_value = False
        with mock.patch.object(Controller, "present_error") as error:
            self.edit("hello", "x")
        error.assert_called_once()
        self.assertEqual(self.shown, [])


class EditedTextTest(unittest.TestCase):
    def spans(self, old: str, styled: str, new: str) -> list[str]:
        def units(text: str) -> bytes:
            return text.encode("utf-16-le")

        entity = {
            "offset": len(units(old[: old.index(styled)])) // 2,
            "length": len(units(styled)) // 2,
            "type": {"@type": "textEntityTypeBold"},
        }
        edited = edited_text({"text": old, "entities": [entity]}, new)
        self.assertEqual(edited["text"], new)
        return [
            units(new)[e["offset"] * 2 : (e["offset"] + e["length"]) * 2].decode(
                "utf-16-le"
            )
            for e in edited["entities"]
        ]

    def test_long_msg_keeps_formatting_of_other_words(self) -> None:
        words = [("the", "a", "of", "to")[i % 4] + f" word{i}" for i in range(150)]
        old = " ".join(words)
        for changed in range(0, 150, 10):
            new = " ".join([*words[:changed], "other", *words[changed + 1 :]])
            for styled in ("word5", "word77", "word149"):
                self.assertEqual(self.spans(old, styled, new), [styled])

    def test_changes_in_every_line_are_fast(self) -> None:
        for old, new in (
            (("." * 60 + "\n") * 60, ("." * 59 + "!\n") * 60),
            ("a.b," * 1000, "b.a;" * 1000),
        ):
            start = time.monotonic()
            spans = self.spans("docs\n" + old, "docs", "docs\n" + new)
            self.assertLess(time.monotonic() - start, 1)
            self.assertEqual(spans, ["docs"])

    def test_replaced_name_is_not_a_mention_of_the_old_user(self) -> None:
        kind = {"@type": "textEntityTypeMentionName", "user_id": 5}
        old = {
            "text": "Bob look",
            "entities": [{"offset": 0, "length": 3, "type": kind}],
        }
        self.assertEqual(edited_text(old, "Ann look")["entities"], [])
        self.assertEqual(
            edited_text(old, "hi Bob look")["entities"],
            [{"offset": 3, "length": 3, "type": kind}],
        )

    def test_formatting_follows_its_text(self) -> None:
        for old, styled, new, expected in (
            ("see docs now", "docs", "please see docs now", ["docs"]),
            ("👍 see docs", "docs", "👍👍 so see docs!", ["docs"]),
            ("teh docs here", "docs", "the docs there", ["docs"]),
            ("read the dosc now", "the dosc", "read the docs now", ["the docs"]),
            ("done see docs", "done", "finished see docs", ["finished"]),
            ("see docs", "docs", "see docs please", ["docs"]),
            ("see docs now", "docs", "see now", []),
            ("foobar", "bar", "xfoobar", ["bar"]),
            ("我喜欢文档", "文档", "我很喜欢文档", ["文档"]),
            (
                "我喜欢这个文档因为它很好",
                "文档",
                "我们喜欢这个文档因为它真的很好",
                ["文档"],
            ),
            ("Wrng, yes", "Wrng", "Wrong. yes", ["Wrong"]),
            ("ab", "a", "👍", []),
            ("read doc now", "doc", "read docs now", ["docs"]),
            ("call Ann Lee now", "Ann", "call Alexander the Great now", []),
            ("meet Monday morning", "Monday", "meet on Wednesday evening", []),
            ("see docs", "see docs", "see the docs", ["see the docs"]),
            ("Title\n" + "a b " * 700, "Title", "Titles\n" + "b a " * 700, []),
        ):
            with self.subTest(old=old, new=new):
                self.assertEqual(self.spans(old, styled, new), expected)


if __name__ == "__main__":
    unittest.main()
