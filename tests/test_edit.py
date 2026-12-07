import unittest
from typing import Any
from unittest import mock

from tg.controllers import Controller
from tg.input import Editor


def text_msg(text: str) -> dict[str, Any]:
    return {
        "id": 5,
        "chat_id": 7,
        "sender_id": {"user_id": 1},
        "content": {"@type": "messageText", "text": {"text": text}},
    }


class EditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.is_me.return_value = True
        self.model.msg_properties.return_value = {"can_be_edited": True}
        self.model.msgs.edit_message.return_value = True
        self.view = mock.Mock()
        self.ctrl = Controller.__new__(Controller)
        self.ctrl.model = self.model
        self.ctrl.view = self.view
        self.ctrl.queue = mock.Mock()
        self.shown: list[str] = []

    def edit(self, text: str, typed: str | None) -> None:
        self.model.current_msg = text_msg(text)

        def get_input(prefix: str, editor: Editor, _: Any) -> str | None:
            self.shown.append(f"{prefix}{editor.text}")
            self.model.current_msg = {**text_msg("new"), "id": 6}
            return typed

        self.view.status.get_input.side_effect = get_input
        self.ctrl.edit_msg()

    def test_edits_in_input_line(self) -> None:
        self.edit("hello", "hello there ")
        self.assertEqual(self.shown, ["✎ hello"])
        self.model.msgs.edit_message.assert_called_once_with(7, 5, "hello there")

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


if __name__ == "__main__":
    unittest.main()
