import shutil
import subprocess
import threading
import zlib

TIMEOUT = 10
MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 10_000_000
MAX_JPEG_PIXELS = 50_000_000
FORMATS = {
    b"\xff\xd8\xff": "jpeg_pipe",
    b"\x89PNG": "png_pipe",
    b"RIFF": "webp_pipe",
}
CIRCLE = (
    "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)'"
    ":a='255*clip(W*31/64-hypot(X-W/2+0.5,Y-H/2+0.5)+0.5,0,1)'"
)


class ConvertError(Exception):
    pass


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def command(demuxer: str, width: int, height: int, is_round: bool) -> list[str]:
    """Picture in stdin to RGBA pixels in stdout: shrunk to fit, in the top left
    corner of a transparent canvas"""
    scale = (
        f"scale=w='min(iw,{width})':h='min(ih,{height})'"
        ":force_original_aspect_ratio=decrease"
    )
    max_pixels = MAX_PIXELS
    if demuxer == "jpeg_pipe":
        max_pixels = MAX_JPEG_PIXELS
        filters = [scale, "format=gbrap"]
    else:
        filters = ["format=gbrap", "premultiply=inplace=1", scale]
        filters.append("unpremultiply=inplace=1")
    if is_round:
        filters.append(CIRCLE)
    filters += ["format=rgba", f"pad={width}:{height}:0:0:color=black@0"]
    return [
        *("ffmpeg", "-v", "error", "-nostdin", "-threads", "1"),
        *("-protocol_whitelist", "pipe", "-max_pixels", str(max_pixels)),
        *("-f", demuxer, "-i", "pipe:0", "-vf", ",".join(filters)),
        *("-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"),
    ]


class Converter:
    """Runs ffmpeg on pictures from Telegram, which can be broken on purpose: it gets
    only their bytes, no file names or network, and is killed when it hangs"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running: set[subprocess.Popen] = set()
        self.closed = False

    def convert(
        self,
        path: str,
        width: int,
        height: int,
        is_round: bool,
        timeout: float | None = None,
    ) -> bytes:
        """zlib-compressed RGBA pixels of a canvas of this size"""
        with open(path, "rb") as f:
            picture = f.read(MAX_BYTES + 1)
        demuxer = next((d for m, d in FORMATS.items() if picture.startswith(m)), None)
        if demuxer is None or len(picture) > MAX_BYTES:
            raise ConvertError("not a JPEG, PNG or WebP, or too big")
        proc = self._start(command(demuxer, width, height, is_round))
        with proc:
            try:
                pixels, errors = proc.communicate(picture, timeout=timeout or TIMEOUT)
            finally:
                proc.kill()
                with self.lock:
                    self.running.discard(proc)
        if proc.returncode or len(pixels) != width * height * 4:
            reason = errors[-500:].decode(errors="replace").strip()
            raise ConvertError(f"ffmpeg failed ({proc.returncode}): {reason}")
        return zlib.compress(pixels, 1)

    def _start(self, args: list[str]) -> subprocess.Popen:
        with self.lock:
            if self.closed:
                raise ConvertError("tg is quitting")
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            self.running.add(proc)
            return proc

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for proc in self.running:
                proc.kill()
