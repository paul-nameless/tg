import os
import shlex
import shutil
import subprocess
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.buttons import Button, msg_buttons, picker_rows
from tg.controllers import Controller
from tg.msg import MsgProxy
from tg.update_handlers import update_message_edited
from tg.views import REACTION, MsgView, buttons_rows

NB = "\xa0"


def inline(label: str, kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "text": label,
        "type": {"@type": f"inlineKeyboardButtonType{kind}", **fields},
    }


def bot_msg(markup: dict[str, Any] | None, text: str = "Pick one") -> MsgProxy:
    return MsgProxy(
        {
            "@type": "message",
            "id": 9,
            "chat_id": 5,
            "date": 0,
            "sender_id": {},
            "content": {"@type": "messageText", "text": {"text": text}},
            "reply_markup": markup,
        }
    )


INLINE = {
    "@type": "replyMarkupInlineKeyboard",
    "rows": [
        [inline("Yes", "Callback", data="eWVz"), inline("No", "Callback", data="bm8=")],
        [inline("Site", "Url", url="https://example.com/a")],
        [inline("Code", "CopyText", text="1042"), inline("\x1bBad\tname\n", "Buy")],
        [inline("", "Callback", data="")],
    ],
}


class MsgButtonsTest(unittest.TestCase):
    def test_kinds_rows_and_clean_labels(self) -> None:
        buttons = msg_buttons(bot_msg(INLINE))
        self.assertEqual(
            [(b.row, b.label, b.kind, b.value) for b in buttons],
            [
                (0, "Yes", "callback", "eWVz"),
                (0, "No", "callback", "bm8="),
                (1, "Site", "url", "https://example.com/a"),
                (2, "Code", "copy", "1042"),
                (2, "Bad name", "unsupported", ""),
            ],
        )
        self.assertEqual(buttons[4].hint, "payment, not supported")

    def test_reply_keyboard_sends_text(self) -> None:
        markup = {
            "@type": "replyMarkupShowKeyboard",
            "rows": [
                [{"text": " Menu ", "type": {"@type": "keyboardButtonTypeText"}}],
                [
                    {
                        "text": "Phone",
                        "type": {"@type": "keyboardButtonTypeRequestPhoneNumber"},
                    }
                ],
            ],
        }
        buttons = msg_buttons(bot_msg(markup))
        self.assertEqual(
            [(b.kind, b.value) for b in buttons],
            [("send", " Menu "), ("unsupported", "")],
        )

    def test_no_markup_or_rows(self) -> None:
        self.assertEqual(msg_buttons(bot_msg(None)), [])
        self.assertEqual(msg_buttons(bot_msg({"@type": "replyMarkupForceReply"})), [])

    def test_picker_rows_keep_index_first(self) -> None:
        rows = picker_rows(msg_buttons(bot_msg(INLINE))).split("\n")
        self.assertEqual(rows[2].split("\t")[0], "2")
        self.assertTrue(rows[2].split("\t")[1].startswith("\x1b[1m3\x1b[0m  Site  "))
        self.assertIn("https://example.com/a", rows[2].split("\t")[2])

    @unittest.skipUnless(shutil.which("fzf"), "needs fzf")
    def test_typed_number_ranks_its_button_first(self) -> None:
        labels = ["« 1", "‹ 4", "· 5 ·", "6 ›", "20 »", "a", "b", "c", "d", "e", "f"]
        buttons = [Button(0, label, "callback", "", "copy 1042") for label in labels]
        rows = picker_rows(buttons)
        for query in ("1", "2", "4", "5", "10", "11"):
            out = subprocess.run(
                ["fzf", "--ansi", "--delimiter=\t", "--with-nth=2,3", "--nth=1"]
                + ["--tiebreak=begin,index", "--sort", "--no-tac"]
                + [f"--filter={query}"],
                input=rows,
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "FZF_DEFAULT_OPTS": "--tac --no-sort"},
            ).stdout
            self.assertEqual(out.split("\t")[0], str(int(query) - 1), query)


class ButtonsRowsTest(unittest.TestCase):
    def test_one_line_per_bot_row(self) -> None:
        rows = buttons_rows(msg_buttons(bot_msg(INLINE)), 40)
        self.assertEqual(
            rows[0], [(f"{NB}Yes{NB}", REACTION), (" ", 0), (f"{NB}No{NB}", REACTION)]
        )
        self.assertEqual(len(rows), 3)

    def test_labels_with_spaces_stay_whole_when_wrapped(self) -> None:
        buttons = [Button(0, "Track my parcel", "url", "u", "u")] * 3
        for row in buttons_rows(buttons, 20):
            self.assertTrue(all(t == " " or t.startswith(NB) for t, _ in row))

    def test_buttons_survive_collapse(self) -> None:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 30, 60
        view.model = MagicMock()
        view.model.users.get_user_label.return_value = "Bot"
        view._get_flags = lambda msg_proxy: ""
        msg = bot_msg(INLINE, "\n".join(str(i) for i in range(20)))
        with patch.object(config, "MSG_MAX_LINES", 5):
            rows, _ = view._msg_rows(msg, False)
        texts = ["".join(text for text, _ in row) for row in rows]
        self.assertIn("… +16 lines", texts[4])
        self.assertIn(f"{NB}Yes{NB}", texts[5])
        self.assertEqual(len(rows), 8)


class EditedUpdateTest(unittest.TestCase):
    def test_stores_new_and_removed_buttons(self) -> None:
        for markup in (INLINE, None):
            controller = MagicMock()
            controller.model.current_chat_id = 5
            update = {"chat_id": 5, "message_id": 9, "edit_date": 3}
            if markup:
                update["reply_markup"] = markup
            update_message_edited(controller, update)
            controller.model.msgs.update_msg.assert_called_once_with(
                5, 9, edit_date=3, reply_markup=markup
            )


def controller_for(msg: MsgProxy) -> tuple[Controller, MagicMock]:
    mocks = MagicMock()
    mocks.model.current_msg = msg.msg
    mocks.model.users.get_user_label.return_value = "Bot\x1b[31m"
    controller = Controller.__new__(Controller)
    controller.model = mocks.model
    controller.view = mocks.view
    controller.tg = mocks.tg
    controller.present_info = mocks.info
    controller.present_error = mocks.error
    return controller, mocks


class PressTest(unittest.TestCase):
    cmd = ""

    def pick(self, picked: str, returncode: int = 0) -> tuple[MagicMock, MagicMock]:
        controller, mocks = controller_for(bot_msg(INLINE))

        def run(cmd: str) -> MagicMock:
            self.cmd = cmd
            with open(cmd.rsplit("> ", 1)[1], "w") as out:
                out.write(picked)
            return MagicMock(returncode=returncode)

        with (
            patch("tg.controllers.suspend") as suspend,
            patch.object(Controller, "_press") as press,
        ):
            suspend.return_value.__enter__.return_value.call.side_effect = run
            controller.press_button()
        return mocks, press

    def test_picks_by_index(self) -> None:
        _, press = self.pick("1\tNo\t· bot action\n")
        button = press.call_args.args[1]
        self.assertEqual((button.label, button.value), ("No", "bm8="))

    def test_command_is_valid_shell(self) -> None:
        self.pick("")
        args = shlex.split(self.cmd)
        header = next(a for a in args if a.startswith("--header="))
        self.assertIn("Pick one", header)
        self.assertNotIn("\x1b", header)

    def test_cancel_does_nothing(self) -> None:
        mocks, press = self.pick("", returncode=130)
        press.assert_not_called()
        mocks.error.assert_not_called()

    def test_no_match_with_query_printed_does_nothing(self) -> None:
        mocks, press = self.pick("0\n", returncode=1)
        press.assert_not_called()
        mocks.error.assert_not_called()

    def test_broken_picker_is_reported(self) -> None:
        mocks, press = self.pick("", returncode=2)
        press.assert_not_called()
        mocks.error.assert_called_once()

    def test_no_buttons(self) -> None:
        controller, mocks = controller_for(bot_msg(None))
        controller.press_button()
        mocks.error.assert_called_once_with("No buttons in this msg")

    def answer(self, error: dict[str, Any] | None, update: dict[str, Any]) -> MagicMock:
        msg = bot_msg(INLINE)
        controller, mocks = controller_for(msg)
        result = mocks.tg.get_callback_query_answer.return_value
        result.error, result.error_info, result.update = bool(error), error, update
        controller._answer_callback(msg, msg_buttons(msg)[0])
        mocks.tg.get_callback_query_answer.assert_called_once_with(5, 9, "eWVz")
        return mocks

    def test_callback_answer_text_and_url(self) -> None:
        mocks = self.answer(None, {"text": "Saved", "url": "https://x.y"})
        mocks.info.assert_called_once_with("Saved https://x.y")

    def test_callback_without_answer_text(self) -> None:
        mocks = self.answer(None, {"@type": "callbackQueryAnswer", "text": ""})
        mocks.info.assert_called_once_with("Pressed Yes")

    def test_bot_timeout_is_not_an_error(self) -> None:
        mocks = self.answer({"message": "BOT_RESPONSE_TIMEOUT"}, {})
        mocks.info.assert_called_once_with("Yes: the bot did not answer")
        mocks.error.assert_not_called()

    def test_button_removed_by_bot_is_not_an_error(self) -> None:
        mocks = self.answer({"message": "MESSAGE_ID_INVALID"}, {})
        mocks.info.assert_called_once_with("Yes: the bot no longer takes it")
        mocks.error.assert_not_called()

    def test_other_errors(self) -> None:
        mocks = self.answer({"message": "BOT_INVALID"}, {})
        mocks.error.assert_called_once_with("Yes: BOT_INVALID")

    def test_press_kinds(self) -> None:
        msg = bot_msg(INLINE)
        buttons = msg_buttons(msg)
        controller, mocks = controller_for(msg)
        with patch("tg.controllers.copy_to_clipboard") as copy:
            controller._press(msg, buttons[3])
        copy.assert_called_once_with("1042")
        controller._press(msg, buttons[4])
        mocks.error.assert_called_once_with("Bad name: payment, not supported")
        controller._press(msg, Button(0, "Menu", "send", "Menu", ""))
        mocks.model.send_message.assert_called_once_with("Menu")


if __name__ == "__main__":
    unittest.main()
