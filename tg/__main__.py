import curses
import logging.handlers
import os
import signal
import sys
import threading
from curses import window
from functools import partial
from types import FrameType
from typing import TYPE_CHECKING

from tg import colors, config
from tg.tdlib import Tdlib, quiet_tdlib

if TYPE_CHECKING:
    from tg.utils import TitleCmd

log = logging.getLogger(__name__)


def run(tg: Tdlib, title_cmd: "TitleCmd | None", stdscr: window) -> None:
    from tg import update_handlers, utils
    from tg.controllers import Controller
    from tg.models import Model
    from tg.views import ChatView, MsgView, StatusView, View

    # handle ctrl+c, to avoid interrupting tg when subprocess is called
    def interrupt_signal_handler(sig: int, frame: FrameType | None) -> None:
        # TODO: draw on status pane: to quite press <q>
        log.info("Interrupt signal is handled and ignored on purpose.")

    signal.signal(signal.SIGINT, interrupt_signal_handler)

    model = Model(tg)
    status_view = StatusView(stdscr)
    msg_view = MsgView(stdscr, model)
    chat_view = ChatView(stdscr, model)
    view = View(stdscr, chat_view, msg_view, status_view, title_cmd)
    controller = Controller(model, view, tg)

    # hanlde resize of terminal correctly
    signal.signal(signal.SIGWINCH, controller.resize_handler)

    def stop_signal_handler(sig: int, frame: FrameType | None) -> None:
        if utils.OUTPUT_DEPTH:
            controller.queue.put(stop_later)
            return
        with utils.SCREEN_LOCK:
            stop()

    def stop_later() -> None:
        with utils.SCREEN_LOCK:
            stop_signal_handler(signal.SIGTSTP, None)

    def stop() -> None:
        suspended = curses.isendwin()
        was_on = utils.mouse(False)
        utils.theme_reports(False)
        if not suspended:
            curses.endwin()
        signal.signal(signal.SIGTSTP, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTSTP)
        signal.signal(signal.SIGTSTP, stop_signal_handler)
        if suspended:
            return
        utils.mouse(was_on)
        utils.theme_reports(True)
        stdscr.refresh()
        msg_view.images.resend()
        controller.resize()
        controller.recheck_background()

    signal.signal(signal.SIGTSTP, stop_signal_handler)

    def exit_signal_handler(sig: int, frame: FrameType | None) -> None:
        sys.exit(0)

    signal.signal(signal.SIGHUP, exit_signal_handler)
    signal.signal(signal.SIGTERM, exit_signal_handler)

    for msg_type, handler in update_handlers.handlers.items():
        tg.add_update_handler(msg_type, partial(handler, controller))

    thread = threading.Thread(target=controller.run)
    thread.daemon = True
    thread.start()

    try:
        controller.draw()
    finally:
        msg_view.images.close()


def run_tui() -> None:
    from curses import wrapper

    from tg import utils

    quiet_tdlib(config.TDLIB_PATH, config.TDLIB_VERBOSITY)
    tg = Tdlib(
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        phone=config.ensure_phone(),
        database_encryption_key=config.ENC_KEY,
        files_directory=config.FILES_DIR,
        tdlib_verbosity=config.TDLIB_VERBOSITY,
        library_path=config.TDLIB_PATH,
    )
    tg.add_update_handler("updateUnreadChatCount", tg.remember_unread_chat_count)
    tg.login_interactive()

    utils.setup_log()
    utils.set_shorter_esc_delay()
    utils.EMOJI_CLUSTERS, light, utils.IMAGES = utils.probe_terminal()
    colors.LIGHT = bool(light)

    title_cmd = None
    if config.TERMINAL_TITLE and config.TERMINAL_TITLE_CMD:
        title_cmd = utils.TitleCmd(config.TERMINAL_TITLE_CMD)
    elif config.TERMINAL_TITLE:
        sys.stdout.write("\x1b[22;0t")
        sys.stdout.flush()
    try:
        wrapper(partial(run, tg, title_cmd))
    finally:
        utils.mouse(False)
        utils.theme_reports(False)
        if title_cmd:
            title_cmd.close()
        elif config.TERMINAL_TITLE:
            sys.stdout.write("\x1b[23;0t")
            sys.stdout.flush()


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in ("-v", "--version"):
        import tg

        print("Terminal Telegram client")
        print("Version:", tg.__version__)
        sys.exit(0)
    if args:
        from tg.cli import main as cli_main

        sys.exit(cli_main(args))
    run_tui()


if __name__ == "__main__":
    main()
