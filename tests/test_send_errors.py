import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller, text_msg
from tg.controllers import Controller
from tg.models import Model
from tg.tdlib import ChatType, Tdlib
from tg.update_handlers import handlers

TOO_LONG = "Message is too long"


def answer(error: str = "") -> MagicMock:
    return MagicMock(error=bool(error), error_info={"message": error})


def controller(**attrs: Any) -> Controller:
    return make_controller(present_info=MagicMock(), present_error=MagicMock(), **attrs)


class SendErrorTest(unittest.TestCase):
    def test_rejected_msgs_are_not_reported_as_sent(self) -> None:
        for name in ("write_short_msg", "append_msgs"):
            for error in ("", TOO_LONG):
                with self.subTest(name, error=error):
                    ctrl: Any = controller()
                    ctrl.model.send_message.return_value = error
                    with (
                        patch.object(Controller, "can_send_msg", return_value=True),
                        patch.object(Controller, "type_msg", side_effect=["hi", None]),
                    ):
                        getattr(ctrl, name)()
                    self.assertEqual(ctrl.present_error.called, bool(error))
                    self.assertEqual(ctrl.present_info.called, not error)

    def test_rejected_reply(self) -> None:
        ctrl: Any = controller()
        ctrl.tg.reply_message.return_value = answer(TOO_LONG)
        with (
            patch.object(Controller, "can_send_msg", return_value=True),
            patch.object(Controller, "type_msg", return_value="hi"),
        ):
            ctrl.reply_message()
        ctrl.present_error.assert_called_once_with(f"Message wasn't sent: {TOO_LONG}")
        ctrl.present_info.assert_not_called()

    def test_rejected_file_stops_the_rest(self) -> None:
        ctrl: Any = controller()
        send = MagicMock(side_effect=[answer(), answer("Too big"), answer()])
        paths = ["/a/1.txt", "/a/2.txt", "/a/3.txt"]
        with patch.object(Controller, "chosen_files", return_value=paths):
            ctrl.send_file(send)
        self.assertEqual(send.call_count, 2)
        ctrl.present_error.assert_called_once_with("2.txt wasn't sent: Too big")
        ctrl.present_info.assert_not_called()

    def test_failed_delivery_replaces_the_pending_msg(self) -> None:
        ctrl: Any = controller()
        ctrl.model.current_chat_id = 7
        failed = text_msg("hi", id=9, chat_id=7)
        handlers["updateMessageSendFailed"](
            ctrl,
            {"message": failed, "old_message_id": 5, "error": {"message": "FLOOD"}},
        )
        ctrl.model.add_new_msg.assert_called_once_with(7, failed)
        ctrl.model.msgs.remove_messages.assert_called_once_with(7, [5])
        ctrl.present_error.assert_called_once_with("Message wasn't sent: FLOOD")

    def test_model_passes_the_answer_on(self) -> None:
        tg = Tdlib.__new__(Tdlib)
        old = text_msg("hi bob")["content"]["text"]
        old["entities"] = [
            {"offset": 3, "length": 3, "type": {"@type": "textEntityTypeBold"}}
        ]
        for error in ("", TOO_LONG):
            with (
                self.subTest(error=error),
                patch.object(Tdlib, "_send_data", return_value=answer(error)) as send,
            ):
                model = Model(tg)
                with (
                    patch.object(model.chats, "id_by_index", return_value=7),
                    patch.object(Model, "view_all_msgs"),
                ):
                    self.assertEqual(model.send_message("hi"), error)
                self.assertEqual(model.msgs.edit_message(7, 5, old, "oh hi bob"), error)
            content = send.call_args.args[0]["input_message_content"]
            self.assertEqual(content["text"]["text"], "oh hi bob")
            self.assertEqual(content["text"]["entities"][0]["offset"], 6)

    def test_error_during_a_prompt_is_shown_after_it(self) -> None:
        ctrl: Any = make_controller()
        ctrl.view.status.busy = True
        ctrl._update_status("Error", "FLOOD")
        ctrl.view.status.draw.assert_not_called()
        ctrl.view.status.busy = False
        ctrl._show_held_error()
        ctrl._update_status("", "Message sent")
        ctrl._update_status("", "Copied")
        self.assertEqual(
            [call.args[0] for call in ctrl.view.status.draw.call_args_list],
            ["Error: FLOOD", "Message sent · Earlier error: FLOOD", "Copied"],
        )

    def test_old_error_is_not_added_to_a_later_status(self) -> None:
        ctrl: Any = make_controller(shown_error="FLOOD")
        ctrl.view.status.busy = False
        ctrl._show_held_error()
        ctrl._update_status("", "Copied")
        ctrl.view.status.draw.assert_called_once_with("Copied")


class DeletePromptTest(unittest.TestCase):
    def test_only_yes_deletes(self) -> None:
        for chat_type in (ChatType.chatTypePrivate, ChatType.chatTypeSupergroup):
            for typed, deleted in (
                (None, False),
                ("", False),
                ("n", False),
                ("no", False),
                ("cancel", False),
                ("y", True),
                ("yes", True),
            ):
                with self.subTest(chat_type=chat_type, typed=typed):
                    ctrl: Any = controller()
                    ctrl.model.current_chat = 0
                    ctrl.model.chats.chats = [
                        {
                            "id": 7,
                            "type": {"@type": chat_type.name, "is_channel": False},
                            "can_be_deleted_for_all_users": False,
                        }
                    ]
                    ctrl.view.status.get_input.return_value = typed
                    ctrl.delete_chat()
                    self.assertEqual(ctrl.tg.delete_chat_history.called, deleted)
                    is_group = chat_type == ChatType.chatTypeSupergroup
                    self.assertEqual(ctrl.tg.leave_chat.called, deleted and is_group)


if __name__ == "__main__":
    unittest.main()
