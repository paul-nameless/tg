import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg.controllers import Controller

PUT_FROM_SIGNALS = """
import random, signal
from unittest.mock import MagicMock
from tg.controllers import Controller

queue = Controller(MagicMock(), MagicMock(), MagicMock()).queue
left = 2000

def on_signal(*_):
    global left
    left -= 1
    queue.put(None)
    if left:
        signal.setitimer(signal.ITIMER_REAL, random.uniform(0.00002, 0.0002))

signal.signal(signal.SIGALRM, on_signal)
signal.setitimer(signal.ITIMER_REAL, 0.0001)
while left:
    queue.put(None)
    queue.get()
"""


class ResizeTest(unittest.TestCase):
    def test_signal_during_a_queue_read_does_not_hang(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(f"{home}/.config/tg")
            with open(f"{home}/.config/tg/conf.py", "w") as f:
                f.write("PHONE = '+0'\n")
            subprocess.run(
                [sys.executable, "-c", PUT_FROM_SIGNALS],
                env={**os.environ, "HOME": home},
                check=True,
                timeout=3,
            )

    def test_signal_handler_leaves_curses_to_the_draw_loop(self) -> None:
        view, queue = MagicMock(), MagicMock()
        ctrl = make_controller(view=view, queue=queue)
        with patch.object(Controller, "_resize") as resize:
            ctrl.resize_handler(0, None)
            view.resize_handler.assert_not_called()
            queue.put.call_args.args[0]()
            view.resize_handler.assert_called_once_with()
            resize.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
