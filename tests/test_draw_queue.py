import unittest
from queue import Queue
from unittest import mock

from tg.controllers import Controller


class DrawQueueTest(unittest.TestCase):
    def test_queued_duplicates_run_once_in_last_position(self) -> None:
        ctrl = Controller.__new__(Controller)
        ctrl.queue = Queue()
        ctrl.is_running = True
        calls: list[str] = []
        render = mock.Mock(side_effect=lambda: calls.append("render"))
        status = mock.Mock(side_effect=lambda: calls.append("status"))

        def close() -> None:
            calls.append("close")
            ctrl.is_running = False

        for fun in [render, status, render, render, close, render]:
            ctrl.queue.put(fun)
        ctrl.draw()
        self.assertEqual(calls, ["status", "close"])

    def test_renders_before_a_resize_are_skipped(self) -> None:
        ctrl = Controller.__new__(Controller)
        ctrl.queue = Queue()
        ctrl.is_running = True
        calls: list[str] = []
        for name in ("_render", "_render_chats", "_render_msgs", "_resize"):
            setattr(ctrl, name, mock.Mock(side_effect=lambda n=name: calls.append(n)))

        def close() -> None:
            ctrl.is_running = False

        for fun in [ctrl._resize, ctrl._render, ctrl._render_msgs, ctrl._resize]:
            ctrl.queue.put(fun)
        ctrl.queue.put(ctrl._render_chats)
        ctrl.queue.put(close)
        ctrl.draw()
        self.assertEqual(calls, ["_resize", "_render_chats"])

    def test_failing_task_does_not_stop_the_rest(self) -> None:
        ctrl = Controller.__new__(Controller)
        ctrl.queue = Queue()
        ctrl.is_running = True
        done = mock.Mock(side_effect=lambda: setattr(ctrl, "is_running", False))
        ctrl.queue.put(mock.Mock(side_effect=RuntimeError))
        ctrl.queue.put(done)
        with self.assertLogs("tg.controllers", level="ERROR"):
            ctrl.draw()
        done.assert_called_once()


if __name__ == "__main__":
    unittest.main()
