import base64
import os
import re
import tempfile
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import msg, msg_view, row_text, text_msg
from tg import config, images, utils
from tg.convert import ConvertError
from tg.images import IDS, PLACEHOLDER, Images, Thumb, fit, stills
from tg.msg import MsgProxy
from tg.update_handlers import update_file
from tg.utils import string_len_dwc
from tg.views import MsgView

CELL = (16, 36)
SIZES = ((320, 240), (800, 600), (1280, 960))


def file(file_id: int, path: str = "") -> dict[str, Any]:
    local = {
        "path": path,
        "is_downloading_completed": bool(path),
        "is_downloading_active": False,
        "downloaded_size": 0,
    }
    return {"id": file_id, "size": 1000, "local": local}


def photo(
    first_id: int = 1,
    sizes: tuple[tuple[int, int], ...] = SIZES,
    caption: str = "",
    **content: Any,
) -> dict[str, Any]:
    variants = [
        {"photo": file(first_id + i), "width": width, "height": height}
        for i, (width, height) in enumerate(sizes)
    ]
    return {
        "@type": "messagePhoto",
        "photo": {"sizes": variants},
        "caption": {"text": caption, "entities": []},
        **content,
    }


def thumbnailed(kind: str, field: str, thumbnail_format: str) -> dict[str, Any]:
    thumbnail = {
        "format": {"@type": thumbnail_format},
        "width": 320,
        "height": 180,
        "file": file(7),
    }
    return {"@type": kind, field: {"thumbnail": thumbnail}}


def ids(content: dict[str, Any]) -> list[int]:
    return [still.file["id"] for still in stills(MsgProxy(msg(content)))]


class StillsTest(unittest.TestCase):
    def test_photo_sizes_smallest_first(self) -> None:
        self.assertEqual(ids(photo(sizes=((800, 600), (90, 60)))), [2, 1])
        self.assertEqual(ids(photo(sizes=((0, 0), (90, 60)))), [2])

    def test_hidden_photos_stay_hidden(self) -> None:
        self.assertEqual(ids(photo(has_spoiler=True)), [])
        self.assertEqual(ids(photo(is_secret=True)), [])

    def test_only_still_previews_of_other_kinds(self) -> None:
        jpeg, moving = "thumbnailFormatJpeg", "thumbnailFormatMpeg4"
        self.assertEqual(ids(thumbnailed("messageVideo", "video", jpeg)), [7])
        self.assertEqual(ids(thumbnailed("messageAnimation", "animation", moving)), [])
        self.assertEqual(ids({"@type": "messageVideo", "video": {}}), [])
        sticker = {"sticker": file(8), "width": 512, "height": 512}
        for kind, found in (("stickerFormatWebp", [8]), ("stickerFormatTgs", [])):
            content = {"sticker": {**sticker, "format": {"@type": kind}}}
            self.assertEqual(ids({"@type": "messageSticker", **content}), found)

    def test_link_previews(self) -> None:
        def link(kind: str, **preview: Any) -> list[int]:
            content = text_msg("see file")["content"]
            return ids(
                {**content, "link_preview": {"type": {"@type": kind, **preview}}}
            )

        picture = {"@type": "photo", "sizes": photo()["photo"]["sizes"]}
        self.assertEqual(link("linkPreviewTypeArticle", photo=picture), [1, 2, 3])
        embedded = "linkPreviewTypeEmbeddedVideoPlayer"
        self.assertEqual(link(embedded, video=None, thumbnail=picture), [1, 2, 3])
        self.assertEqual(link("linkPreviewTypeArticle", photo=None), [])
        avatar = {**picture, "@type": "chatPhoto"}
        self.assertEqual(link("linkPreviewTypeChat", photo=avatar), [])
        self.assertEqual(ids(text_msg("no link")["content"]), [])


class FitTest(unittest.TestCase):
    def test_keeps_proportions_inside_the_box(self) -> None:
        self.assertEqual(fit(1280, 720, 40, 10, CELL), (40, 10))
        self.assertEqual(fit(720, 1280, 40, 10, CELL), (13, 10))
        self.assertEqual(fit(3000, 180, 40, 10, CELL), (38, 1))
        self.assertEqual(fit(100, 9000, 40, 10, CELL), (1, 10))

    def test_never_enlarges(self) -> None:
        self.assertEqual(fit(60, 40, 40, 10, CELL), (4, 1))

    def test_last_row_is_not_left_almost_empty(self) -> None:
        self.assertEqual(fit(400, 36 * 5 + 4, 40, 10, CELL)[1], 5)


class ImagesCase(unittest.TestCase):
    def setUp(self) -> None:
        self.written: list[str] = []
        self.suspended = False
        for target, name, value in (
            (images, "cell_size", lambda: CELL),
            (images.curses, "isendwin", lambda: self.suspended),
            (utils, "write_terminal", self.written.append),
            (config, "IMAGE_ROWS", 10),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "photo.jpg")
        open(self.path, "w").close()
        self.images = self.make_images()

    def make_images(self) -> Images:
        self.ready = MagicMock()
        answer = MagicMock(error=False, update=file(2))
        self.download = MagicMock(return_value=answer)
        made = Images(MagicMock(download_file=self.download), {})
        made.enabled = True
        made.workers = [MagicMock()] * images.WORKERS
        self.convert = MagicMock(return_value=b"pixels")
        made.converter = MagicMock(convert=self.convert, closed=False)
        made.on_ready = self.ready
        made.begin()
        return made

    def find(self, content: dict[str, Any]) -> tuple[int, tuple[int, int]] | None:
        return self.images.find(MsgProxy(msg(content)), 100, 40)

    def work(self) -> None:
        while not self.images.jobs.empty():
            self.images._make(self.images.jobs.get())

    def add_thumb(self, file_id: int, side: int = 1) -> None:
        self.images.thumbs[file_id] = Thumb(b"pixels", (side, side), CELL)

    def sent(self) -> list[int]:
        found = re.findall(r"a=T,U=1,.*?,i=(\d+),", "".join(self.written))
        self.written.clear()
        return [int(image_id) for image_id in found]


class PrepareTest(ImagesCase):
    def test_downloads_the_smallest_sharp_size_then_draws_it(self) -> None:
        self.assertIsNone(self.find(photo()))
        self.work()
        self.assertEqual(self.download.call_args.kwargs["file_id"], 2)
        self.assertIsNone(self.find(photo()))
        self.images.on_file(file(2, self.path))
        self.work()
        self.assertEqual(self.find(photo()), (2, (30, 10)))
        self.ready.assert_called_once_with()
        self.download.assert_called_once()

    def test_uses_a_bigger_size_that_is_already_here(self) -> None:
        content = photo()
        content["photo"]["sizes"][2]["photo"] = file(3, self.path)
        self.find(content)
        self.work()
        self.assertEqual(self.find(content), (3, (30, 10)))
        self.download.assert_not_called()

    def test_converts_to_the_size_of_the_cells(self) -> None:
        content = photo(sizes=((800, 600),))
        content["photo"]["sizes"][0]["photo"] = file(2, self.path)
        self.find(content)
        self.work()
        self.convert.assert_called_once_with(self.path, 480, 360, False)

    def test_video_notes_are_round(self) -> None:
        content = thumbnailed("messageVideoNote", "video_note", "thumbnailFormatJpeg")
        self.assertTrue(stills(MsgProxy(msg(content)))[0].is_round)
        content = thumbnailed("messageVideo", "video", "thumbnailFormatJpeg")
        self.assertFalse(stills(MsgProxy(msg(content)))[0].is_round)

    def test_deleted_file_is_downloaded_again(self) -> None:
        self.find(photo(sizes=((800, 600),)) | {"photo": self.gone()})
        self.work()
        self.download.assert_called_once()

    @staticmethod
    def gone() -> dict[str, Any]:
        size = {"photo": file(2, "/no/such/file.jpg"), "width": 800, "height": 600}
        return {"sizes": [size]}

    def run_worker(self) -> None:
        jobs = [self.images.jobs.get(), SystemExit]
        with (
            patch.object(self.images, "jobs", MagicMock()) as queue,
            self.assertLogs("tg.images", "WARNING"),
            self.assertRaises(SystemExit),
        ):
            queue.get.side_effect = jobs
            self.images._work()

    def test_broken_pictures_are_given_up(self) -> None:
        here = photo(sizes=((800, 600),))
        here["photo"]["sizes"][0]["photo"] = file(1, self.path)
        self.convert.side_effect = ConvertError("broken")
        for _ in range(images.MAX_TRIES):
            self.find(here)
            self.run_worker()
        self.assertIsNone(self.find(here))
        self.assertTrue(self.images.jobs.empty())

    def test_failed_downloads_are_given_up(self) -> None:
        content = photo(sizes=((800, 600),))
        for _ in range(images.MAX_TRIES + 2):
            self.find(content)
            self.work()
            self.images.on_file(file(1))
        self.assertEqual(self.download.call_count, images.MAX_TRIES)
        self.assertEqual(self.images.downloads, {})

    def test_download_of_the_user_stays_registered(self) -> None:
        self.images.downloads[1] = (1, 1)
        self.find(photo(sizes=((800, 600),)))
        self.work()
        self.images.on_file(file(1))
        self.assertEqual(self.images.downloads, {1: (1, 1)})

    def test_failure_that_ends_before_the_answer(self) -> None:
        def download(**_: Any) -> MagicMock:
            self.images.on_file(file(2))
            return MagicMock(error=False, update=file(2))

        self.download.side_effect = download
        self.find(photo())
        self.work()
        self.assertEqual(self.images.wanted, {})

    def test_one_picture_is_converted_once_at_a_time(self) -> None:
        content = photo(sizes=((800, 600),))
        self.find(content)
        self.work()

        def convert(*_: Any) -> bytes:
            self.images.on_file(file(1, self.path))
            self.images._make(self.images.jobs.get())
            return b"pixels"

        self.convert.side_effect = convert
        self.images.on_file(file(1, self.path))
        self.work()
        self.convert.assert_called_once()

    def test_download_that_ends_before_the_answer(self) -> None:
        def download(**_: Any) -> MagicMock:
            self.images.on_file(file(2, self.path))
            return MagicMock(error=False, update=file(2))

        self.download.side_effect = download
        self.find(photo())
        self.work()
        self.assertEqual(self.find(photo()), (2, (30, 10)))

    def test_photos_scrolled_away_are_not_downloaded(self) -> None:
        self.find(photo())
        self.images.begin()
        self.images.begin()
        self.work()
        self.download.assert_not_called()
        self.assertEqual(self.images.wanted, {})

    def test_old_picture_stays_until_the_resized_one_is_ready(self) -> None:
        content = photo(sizes=((800, 600),))
        content["photo"]["sizes"][0]["photo"] = file(2, self.path)
        self.find(content)
        self.work()
        with patch.object(config, "IMAGE_ROWS", 5):
            self.assertEqual(self.find(content), (2, (30, 10)))
            self.work()
            self.assertEqual(self.find(content), (2, (15, 5)))

    def test_small_picture_stays_until_the_bigger_file_is_here(self) -> None:
        self.images.on_file(file(2, self.path))
        self.find(photo())
        self.images.on_file(file(2, self.path))
        self.work()
        with patch.object(images, "cell_size", lambda: (32, 72)):
            self.images.begin()
            self.assertEqual(self.find(photo()), (2, (30, 10)))
            self.assertIn(3, self.images.wanted)

    def test_only_the_main_file_updates_the_msg(self) -> None:
        self.find(photo())
        self.work()
        self.assertEqual(self.images.downloads, {})
        self.find(photo(first_id=10, sizes=((800, 600),)))
        self.work()
        self.assertEqual(self.images.downloads, {10: (1, 1)})

    def test_link_picture_is_not_the_file_of_the_msg(self) -> None:
        item = text_msg("file https://example.com")
        sizes = photo(sizes=((800, 600),))["photo"]["sizes"]
        preview = {"type": {"photo": {"@type": "photo", "sizes": sizes}}}
        item["content"]["link_preview"] = preview
        self.images.find(MsgProxy(item), 100, 40)
        self.work()
        self.download.assert_called_once()
        self.assertEqual(self.images.downloads, {})

    def test_unused_thumbnails_are_dropped(self) -> None:
        for file_id in range(images.KEEP + 20):
            self.add_thumb(file_id)
        self.images.begin()
        self.assertEqual(len(self.images.thumbs), images.KEEP)

    def test_old_download_does_not_touch_an_edited_msg(self) -> None:
        controller = MagicMock()
        edited = msg(photo(first_id=20, sizes=((800, 600),)))
        controller.model.msgs.msgs = {1: {1: edited}}
        controller.model.downloads = {2: (1, 1)}
        update_file(controller, {"file": file(2, self.path)})
        self.assertEqual(edited["content"]["photo"]["sizes"][0]["photo"], file(20))
        self.assertEqual(controller.model.downloads, {})

    def test_file_updates_reach_the_pictures(self) -> None:
        controller = MagicMock()
        controller.model.downloads = {}
        done = file(2, self.path)
        update_file(controller, {"file": done})
        controller.view.msgs.images.on_file.assert_called_once_with(done)


class TerminalTest(ImagesCase):
    def test_sent_once_in_valid_pieces(self) -> None:
        data = bytes(range(256)) * 40
        self.images.thumbs[5] = Thumb(data, (30, 10), CELL)
        self.assertEqual(self.images.show(5), IDS[0])
        pieces = re.findall(r"\x1b_G([^;]*);([^\x1b]*)\x1b\\", self.written[0])
        keys = f"a=T,U=1,f=32,o=z,s=480,v=360,i={IDS[0]},c=30,r=10,q=2,m=1"
        self.assertEqual(pieces[0][0], keys)
        self.assertEqual([k for k, _ in pieces[1:]], ["q=2,m=1", "q=2,m=1", "q=2,m=0"])
        self.assertEqual(base64.b64decode("".join(d for _, d in pieces)), data)
        self.images.show(5)
        self.assertEqual(len(self.written), 1)

    def test_lost_pictures_are_sent_again_after_the_frame(self) -> None:
        self.add_thumb(5)
        self.images.show(5)
        self.images.resend()
        self.written.clear()
        self.images.begin()
        self.images.show(5)
        self.assertEqual(self.sent(), [])
        self.images.end()
        self.assertEqual(self.sent(), [IDS[0]])
        self.ready.assert_called_once_with()

    def test_nothing_is_sent_while_suspended(self) -> None:
        self.add_thumb(5)
        self.suspended = True
        self.images.show(5)
        self.images.close()
        self.assertEqual(self.written, [])
        self.suspended = False
        self.images.show(5)
        self.assertEqual(self.sent(), [IDS[0]])

    def test_oldest_make_room_for_new_ones(self) -> None:
        for file_id in range(len(IDS) + 1):
            self.add_thumb(file_id)
            self.images.begin()
            self.images.show(file_id)
        self.assertIn(images.delete(IDS[0]), self.written)
        self.assertEqual(self.images.show(len(IDS)), IDS[0])
        self.assertEqual(len(self.images.slots), len(IDS))

    def test_memory_in_the_terminal_is_limited(self) -> None:
        self.add_thumb(1, side=60)
        self.add_thumb(2, side=60)
        with patch.object(images, "TERMINAL_BYTES", self.images.thumbs[1].memory):
            self.images.show(1)
            self.images.begin()
            self.images.show(2)
        self.assertEqual(list(self.images.slots), [2])

    def test_pictures_on_screen_are_never_replaced(self) -> None:
        for file_id in range(len(IDS) + 1):
            self.add_thumb(file_id)
        shown = [self.images.show(file_id) for file_id in range(len(IDS) + 1)]
        self.assertEqual(shown, [*IDS, 0])

    def test_ctrl_z_waits_only_while_sending(self) -> None:
        during: list[bool] = []
        self.add_thumb(5)
        with patch.object(
            utils, "write_terminal", lambda _: during.append(self.images.sending)
        ):
            self.images.show(5)
        self.assertEqual((during, self.images.sending), ([True], False))

    def test_quit_frees_them(self) -> None:
        self.add_thumb(5)
        self.images.show(5)
        self.images.close()
        self.assertEqual(self.written[-1], images.delete(IDS[0]))
        self.assertEqual(self.images.slots, {})


class MsgRowsTest(ImagesCase):
    def view(self, height: int = 40) -> MsgView:
        view = msg_view(height)
        view.images = self.images
        view.model.selected = {}
        view._is_marked = lambda msg_proxy: False
        return view

    def rows(self, view: MsgView, caption: str = "", selected: bool = False) -> list:
        item = MsgProxy(msg(photo(caption=caption)))
        rows = [row_text(row) for row in view._msg_rows(item, selected)[0]]
        return ["<image>" if PLACEHOLDER in row else row.strip() for row in rows]

    def test_picture_is_between_the_caption_and_the_notes(self) -> None:
        view = self.view()
        view.msg_notes = {1: ["note"]}
        before = self.rows(view, "Hi")
        self.assertEqual(before[1:], ["Hi", "▎ note"])
        self.images.thumbs[2] = Thumb(b"", (30, 3), CELL)
        after = self.rows(view, "Hi")
        self.assertEqual(after, before[:2] + ["<image>"] * 3 + before[2:])

    def test_rows_are_as_wide_as_the_picture(self) -> None:
        self.assertEqual(string_len_dwc(images.cells(2, 30)), 30)
        self.assertNotEqual(images.cells(1, 5), images.cells(2, 5))

    def test_long_caption_collapses_without_the_picture(self) -> None:
        self.images.thumbs[2] = Thumb(b"", (30, 10), CELL)
        caption = "\n".join("abcdefghijklmnop")
        rows = self.rows(self.view(), caption)
        self.assertEqual(rows[9], "… +8 lines")
        self.assertEqual(rows[10:], ["<image>"] * 10)
        rows = self.rows(self.view(), caption, selected=True)
        self.assertEqual(rows[16:], ["p"] + ["<image>"] * 10)

    def test_no_picture_where_it_does_not_fit(self) -> None:
        self.images.thumbs[2] = Thumb(b"", (30, 10), CELL)
        self.assertNotIn("<image>", self.rows(self.view(height=12)))

    def test_disabled_changes_nothing(self) -> None:
        self.images.enabled = False
        self.images.thumbs[2] = Thumb(b"", (30, 3), CELL)
        self.assertEqual(len(self.rows(self.view(), "Hi")), 2)
        self.assertEqual(self.images.wanted, {})


class SupportTest(unittest.TestCase):
    def test_only_terminals_known_to_draw_placeholders(self) -> None:
        for name in ("gatito 0.1 kitty-graphics", "kitty(0.28.0)", "ghostty 1.2"):
            self.assertTrue(utils.draws_images(f"\x1bP>|{name}\x1b\\".encode()))
        for name in ("tmux 3.5a", "WezTerm 2026", "kitty(0.26.5)"):
            self.assertFalse(utils.draws_images(f"\x1bP>|{name}\x1b\\".encode()))
        self.assertFalse(utils.draws_images(b""))

    def test_needs_the_setting_the_terminal_and_ffmpeg(self) -> None:
        pad = MagicMock()
        pad.getyx.return_value = (0, 2)
        for shown, rows, terminal, ffmpeg, expected in (
            (True, 10, True, "/bin/ffmpeg", True),
            (False, 10, True, "/bin/ffmpeg", False),
            (True, 0, True, "/bin/ffmpeg", False),
            (True, 10, False, "/bin/ffmpeg", False),
            (True, 10, True, None, False),
        ):
            with (
                patch.multiple(config, SHOW_IMAGES=shown, IMAGE_ROWS=rows),
                patch.object(utils, "IMAGES", terminal),
                patch.object(images, "curses", MagicMock(COLORS=256)) as curses,
                patch("tg.convert.shutil.which", return_value=ffmpeg),
            ):
                curses.newpad.return_value = pad
                self.assertEqual(images.supported(), expected)

    def test_frames_are_marked_only_with_images(self) -> None:
        for enabled, marks in ((True, ["\x1b[?2026h", "\x1b[?2026l"]), (False, [])):
            written: list[str] = []
            with (
                patch.object(utils, "IMAGES", enabled),
                patch.object(utils, "write_terminal", written.append),
                utils.one_frame(),
            ):
                pass
            self.assertEqual(written, marks)
