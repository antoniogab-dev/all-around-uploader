"""Picks the best frame of a clip to be its cover (TikTok takes a time in the video, not an image).

1. If the clip has a thumbnail (SupoClip makes one), the frame that looks most like it.
2. Otherwise a sharp, steady frame (not blurred, not in the middle of a cut), away from the
   first and last second.

Uses ffmpeg (the one on PATH, or the copy that comes with the imageio-ffmpeg package)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

W, H = 36, 64  # small grey frames are enough to compare pictures
STEP_MS = 500  # one frame every half second
SIMILAR = 28.0  # mean difference (0-255) under which a frame "is" the thumbnail


def ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def _grey(args: list[str], exe: str, fps: str = "") -> bytes:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run([exe, "-v", "error", *args, "-fps_mode", "passthrough", "-vf", f"{fps}scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
                            capture_output=True, timeout=600, creationflags=flags)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode(errors="replace")[:300])
    return result.stdout


def frames(video: Path, exe: str) -> list[bytes]:
    data = _grey(["-i", str(video)], exe, fps=f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{STEP_MS / 1000 - 0.001})',")
    size = W * H
    return [data[i:i + size] for i in range(0, len(data) - size + 1, size)]


def difference(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def sharpness(frame: bytes) -> float:
    total = 0
    for y in range(H - 1):
        row = y * W
        for x in range(W - 1):
            p = frame[row + x]
            total += abs(p - frame[row + x + 1]) + abs(p - frame[row + W + x])
    return total / (W * H)


def choose(video_frames: list[bytes], thumbnail: bytes | None = None) -> tuple[int, str]:
    """(index of the chosen frame, why)."""
    count = len(video_frames)
    edge = 2 if count > 6 else 0  # skip the first and last second
    candidates = list(range(edge, count - edge)) or list(range(count))
    if thumbnail:
        best = min(candidates, key=lambda i: difference(video_frames[i], thumbnail))
        if difference(video_frames[best], thumbnail) <= SIMILAR:
            return best, "the frame that matches the SupoClip thumbnail"

    def steady(i: int) -> float:  # how much the picture changes around this frame (cuts, fades)
        near = [video_frames[j] for j in (i - 1, i + 1) if 0 <= j < count]
        return max((difference(video_frames[i], n) for n in near), default=0.0)

    calm = [i for i in candidates if steady(i) < 12] or candidates
    best = max(calm, key=lambda i: sharpness(video_frames[i]))
    return best, "the sharpest steady frame"


def best_cover_ms(video: Path, thumbnail: Path | None = None, log=print) -> int | None:
    """Time in milliseconds of the best cover frame, or None when it cannot be worked out."""
    exe = ffmpeg()
    if not exe:
        log("   Cover: ffmpeg not found, so TikTok picks the cover.")
        return None
    try:
        video_frames = frames(video, exe)
        thumb = None
        if thumbnail and thumbnail.exists():
            data = _grey(["-i", str(thumbnail), "-frames:v", "1"], exe)
            thumb = data[:W * H] if len(data) >= W * H else None
    except Exception as error:  # noqa: BLE001
        log(f"   Cover: could not read the video ({error}); TikTok picks the cover.")
        return None
    if not video_frames:
        return None
    index, why = choose(video_frames, thumb)
    ms = index * STEP_MS
    log(f"   Cover: {ms / 1000:.1f} s ({why}).")
    return ms
