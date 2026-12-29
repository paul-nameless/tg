import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest.mock import patch

from tg import convert
from tg.convert import Converter, ConvertError, command

ECHO = "import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(bytes({}))"
HANG = "import time; time.sleep(60)"
FAIL = "import sys; sys.stderr.write('bad picture'); sys.exit(1)"


def png(width: int, height: int, pixels: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = width * 4
    rows = b"".join(
        b"\0" + pixels[start : start + row] for start in range(0, len(pixels), row)
    )
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    parts = chunk(b"IHDR", header), chunk(b"IDAT", zlib.compress(rows))
    return b"\x89PNG\r\n\x1a\n" + b"".join(parts) + chunk(b"IEND", b"")


class ConvertCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "picture")
        self.converter = Converter()
        self.addCleanup(self.converter.close)

    def convert(
        self, picture: bytes, width: int, height: int, is_round: bool = False
    ) -> bytes:
        with open(self.path, "wb") as f:
            f.write(picture)
        return zlib.decompress(
            self.converter.convert(self.path, width, height, is_round)
        )


class ProcessTest(ConvertCase):
    def run_code(self, code: str, picture: bytes = b"\xff\xd8\xff") -> bytes:
        args = [sys.executable, "-S", "-c", code]
        with patch.object(convert, "command", return_value=args):
            return self.convert(picture, 4, 3)

    def test_gives_the_pixels(self) -> None:
        self.assertEqual(self.run_code(ECHO.format(4 * 3 * 4)), bytes(48))
        self.assertEqual(self.converter.running, set())

    def test_errors_and_short_output_are_failures(self) -> None:
        with self.assertRaisesRegex(ConvertError, "bad picture"):
            self.run_code(FAIL)
        with self.assertRaises(ConvertError):
            self.run_code(ECHO.format(47))

    def test_only_known_formats_reach_ffmpeg(self) -> None:
        with patch.object(convert.subprocess, "Popen") as popen:
            for picture in (b"", b"#EXTM3U\nhttp://example.com/", b"<svg/>"):
                with self.assertRaises(ConvertError):
                    self.convert(picture, 4, 3)
            with (
                patch.object(convert, "MAX_BYTES", 5),
                self.assertRaises(ConvertError),
            ):
                self.convert(b"\xff\xd8\xff123", 4, 3)
            popen.assert_not_called()

    def test_hung_process_is_killed(self) -> None:
        started = time.monotonic()
        with (
            patch.object(convert, "TIMEOUT", 0.02),
            self.assertRaises(convert.subprocess.TimeoutExpired),
        ):
            self.run_code(HANG)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.converter.running, set())

    def test_quit_kills_what_runs_and_starts_nothing(self) -> None:
        def close() -> None:
            while not self.converter.running:
                time.sleep(0.005)
            self.converter.close()

        threading.Thread(target=close, daemon=True).start()
        with self.assertRaises(ConvertError):
            self.run_code(HANG)
        with self.assertRaisesRegex(ConvertError, "quitting"):
            self.run_code(ECHO.format(48))

    def test_ffmpeg_gets_no_files_and_no_network(self) -> None:
        args = command("jpeg_pipe", 40, 30, False)
        self.assertEqual(args[args.index("-i") + 1], "pipe:0")
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "pipe")
        self.assertEqual(args[args.index("-f") + 1], "jpeg_pipe")


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class FfmpegTest(ConvertCase):
    def alpha(self, pixels: bytes, width: int, x: int, y: int) -> int:
        return pixels[(y * width + x) * 4 + 3]

    def test_shrinks_into_the_corner_and_never_enlarges(self) -> None:
        red = png(80, 40, b"\xff\0\0\xff" * 3200)
        pixels = self.convert(red, 40, 30)
        self.assertGreater(pixels[0], 250)
        self.assertEqual(self.alpha(pixels, 40, 39, 19), 255)
        self.assertEqual(self.alpha(pixels, 40, 0, 20), 0)
        pixels = self.convert(red, 200, 100)
        self.assertEqual(self.alpha(pixels, 200, 79, 39), 255)
        self.assertEqual(self.alpha(pixels, 200, 80, 0), 0)

    def test_circle_has_a_smooth_edge_and_clear_corners(self) -> None:
        pixels = self.convert(png(64, 64, b"\0\0\xff\xff" * 4096), 64, 64, True)
        row = [self.alpha(pixels, 64, x, 10) for x in range(32)]
        self.assertEqual((row[0], row[31]), (0, 255))
        self.assertTrue(any(0 < value < 255 for value in row))
        self.assertEqual(self.alpha(pixels, 64, 0, 32), 0)

    def test_clear_parts_do_not_bleed_into_the_edge(self) -> None:
        white, red = b"\xff\xff\xff\0", b"\xff\0\0\xff"
        pixels = self.convert(png(80, 40, (white * 41 + red * 39) * 40), 40, 20)
        edge = pixels[20 * 4 : 21 * 4]
        self.assertTrue(0 < edge[3] < 255, edge)
        self.assertLess(max(edge[1:3]), 12)

    def test_broken_picture_fails(self) -> None:
        with self.assertRaises(ConvertError):
            self.convert(png(80, 40, b"\xff\0\0\xff" * 3200)[:60], 40, 20)
