"""Short clips from SupoClip, through its own API (the clips live inside Docker, not in a folder).

For each finished task it takes every clip with the title (hook title), the description
SupoClip writes for social posts and SupoClip's thumbnail, and saves them in data/supoclip/
as clip.mp4 + clip.txt + clip.jpg, the same layout the rest of the program reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

Log = Callable[[str], None]


class SupoClipError(RuntimeError):
    pass


@dataclass
class Clip:
    task_id: str
    clip_id: str
    order: int
    title: str
    video_url: str

    @property
    def key(self) -> str:
        return f"supoclip/{self.task_id}/{self.clip_id}"


def clip_title(clip: dict, summary: str = "", fallback: str = "") -> str:
    """The clip's hook title; else the first sentence of its description; else the task title."""
    title = " ".join(str(clip.get("hook_title") or "").split())
    if not title and summary:
        title = re.split(r"(?<=[.!?])\s", summary.strip(), maxsplit=1)[0]
    return title or fallback or "Clip"


class SupoClip:
    def __init__(self, base_url: str, api_key: str, client: httpx.Client | None = None):
        self.base = base_url.rstrip("/")
        self.http = client or httpx.Client(timeout=httpx.Timeout(60, read=600), follow_redirects=True)
        self.headers = {"x-api-key": api_key} if api_key else {}

    def _get(self, path: str, **params) -> dict:
        try:
            response = self.http.get(self.base + path, params=params, headers=self.headers)
        except httpx.TransportError as error:
            raise SupoClipError(f"Could not reach SupoClip at {self.base} ({error}). Is SupoClip running?")
        if response.status_code in (401, 403):
            raise SupoClipError("SupoClip refused the API key. Create one in SupoClip: Settings -> API keys, "
                                "and paste it in SUPOCLIP_API_KEY in .env.")
        if response.status_code >= 400:
            raise SupoClipError(f"SupoClip said {response.status_code} for {path}: {response.text[:300]}")
        return response.json()

    def finished_tasks(self) -> list[dict]:
        """Every completed task, oldest first."""
        tasks: list[dict] = []
        offset = 0
        while True:
            page = self._get("/tasks/", limit=50, offset=offset)
            tasks += page.get("tasks") or []
            if page.get("next_offset") is None:
                break
            offset = page["next_offset"]
        done = [t for t in tasks if t.get("status") == "completed"]
        return sorted(done, key=lambda t: str(t.get("created_at") or ""))

    def clips(self, task_id: str) -> list[dict]:
        clips = self._get(f"/tasks/{task_id}/clips").get("clips") or []
        return sorted(clips, key=lambda c: c.get("clip_order") or 0)

    def skipped(self, task_id: str) -> set[str]:
        """Ids of the clips marked "Don't post" in SupoClip (empty for a SupoClip without that button)."""
        try:
            response = self.http.get(f"{self.base}/tasks/{task_id}/post-skips", headers=self.headers)
        except httpx.TransportError as error:
            raise SupoClipError(f"Could not reach SupoClip at {self.base} ({error}). Is SupoClip running?")
        if response.status_code in (404, 405):
            raise SupoClipError("SupoClip has no \"Don't post\" list (404). Rebuild it with "
                                "'docker-compose up -d --build' in the SupoClip folder. Nothing from SupoClip "
                                "is posted until then.")
        if response.status_code >= 400:
            raise SupoClipError(f"SupoClip said {response.status_code} for the 'Don't post' list: {response.text[:300]}")
        return {str(i) for i in response.json().get("clip_ids") or []}

    def descriptions(self, task_id: str) -> dict:
        """{clip id: {"summary", "hashtags", "description"}}. SupoClip writes the missing ones first."""
        return self._get(f"/tasks/{task_id}/clip-descriptions").get("clips") or {}

    def download(self, path: str, target: Path) -> None:
        part = target.with_suffix(target.suffix + ".part")
        try:
            with self.http.stream("GET", self.base + path, headers=self.headers) as response:
                if response.status_code >= 400:
                    raise SupoClipError(f"SupoClip said {response.status_code} when downloading {path}")
                with part.open("wb") as f:
                    for chunk in response.iter_bytes(1024 * 1024):
                        f.write(chunk)
        except httpx.TransportError as error:
            part.unlink(missing_ok=True)
            raise SupoClipError(f"Download from SupoClip failed: {error}")
        part.replace(target)


def all_clips(sc: SupoClip) -> list[tuple[str, str, float | None]]:
    """(key, hook title, seconds) of every clip of every finished task, TikTok-length ones included."""
    found = []
    for task in sc.finished_tasks():
        for clip in sc.clips(str(task["id"])):
            seconds = clip.get("duration")
            found.append((f"supoclip/{task['id']}/{clip['id']}", " ".join(str(clip.get("hook_title") or "").split()),
                          float(seconds) if seconds is not None else None))
    return found


def blocked(sc: SupoClip, min_score: float = 0) -> tuple[set[str], set[str]]:
    """Keys that must not be posted anywhere: (marked "Don't post", score under min_score)."""
    marked, low = set(), set()
    for task in sc.finished_tasks():
        task_id = str(task["id"])
        skips = sc.skipped(task_id)
        for clip in sc.clips(task_id):
            key = f"supoclip/{task_id}/{clip['id']}"
            if str(clip["id"]) in skips:
                marked.add(key)
            elif not score_ok(clip, min_score):
                low.add(key)
    return marked, low


def task_keys(sc: SupoClip) -> list[str]:
    """Keys of every clip of every finished task (for skip-existing)."""
    return [key for key, _, _ in all_clips(sc)]


def score_ok(clip: dict, min_score: float) -> bool:
    return not min_score or float(clip.get("virality_score") or 0) >= min_score


def for_tiktok(clip: dict, max_seconds: float) -> bool:
    """Clips this long or longer are for TikTok, not YouTube Shorts (0 = no limit)."""
    seconds = clip.get("duration")
    return bool(max_seconds) and seconds is not None and float(seconds) >= max_seconds


def fetch_new(sc: SupoClip, cache_dir: Path, done: set[str] | dict, log: Log = print,
              already_posted: Callable[[str, float | None], str | None] | None = None,
              mark_posted: Callable[[str, str], None] | None = None,
              max_seconds: float = 0, min_seconds: float = 0, min_score: float = 0,
              limit: int = 0) -> list[tuple[Path, str]]:
    """Downloads the clips not uploaded yet. Returns (video path, key) pairs in upload order.

    `already_posted(title, seconds)` returns the YouTube id of a video already on the channel;
    those clips are not downloaded and `mark_posted(key, video_id)` records them."""
    found: list[tuple[Path, str]] = []
    for task in sc.finished_tasks():
        task_id = str(task["id"])
        clips = [c for c in sc.clips(task_id) if f"supoclip/{task_id}/{c['id']}" not in done]
        if clips:
            skipped = sc.skipped(task_id)
            if skipped and any(str(c["id"]) in skipped for c in clips):
                marked = [c for c in clips if str(c["id"]) in skipped]
                log(f"SupoClip: {len(marked)} clip(s) in '{task.get('source_title') or task_id}' are marked "
                    f"\"Don't post\". Skipped.")
                clips = [c for c in clips if str(c["id"]) not in skipped]
        if min_score and clips:
            low = [c for c in clips if not score_ok(c, min_score)]
            if low:
                log(f"SupoClip: {len(low)} clip(s) in '{task.get('source_title') or task_id}' have a score "
                    f"under {int(min_score)}. Not posted.")
                clips = [c for c in clips if c not in low]
        if min_seconds:  # TikTok run: only the long clips
            clips = [c for c in clips if for_tiktok(c, min_seconds)]
        long_ones = [c for c in clips if for_tiktok(c, max_seconds)]
        if long_ones:
            log(f"SupoClip: {len(long_ones)} clip(s) in '{task.get('source_title') or task_id}' are "
                f"{int(max_seconds) // 60}:{int(max_seconds) % 60:02d} or longer (TikTok). Not sent to YouTube.")
            clips = [c for c in clips if not for_tiktok(c, max_seconds)]
        if already_posted:  # check by hook title first, so posted clips cost nothing
            waiting = []
            for clip in clips:
                hook = " ".join(str(clip.get("hook_title") or "").split())
                seconds = clip.get("duration")
                found_id = already_posted(hook, float(seconds) if seconds is not None else None) if hook else None
                if found_id:
                    log(f"SupoClip clip '{hook}' is already on the channel (https://youtu.be/{found_id}). Skipped.")
                    if mark_posted:
                        mark_posted(f"supoclip/{task_id}/{clip['id']}", found_id)
                else:
                    waiting.append(clip)
            clips = waiting
        if not clips:
            continue
        log(f"SupoClip: {len(clips)} new clip(s) in '{task.get('source_title') or task_id}'.")
        try:
            texts = sc.descriptions(task_id)
        except SupoClipError as error:
            log(f"   Could not get the descriptions ({error}). These clips wait for the next run.")
            continue
        folder = cache_dir / task_id
        folder.mkdir(parents=True, exist_ok=True)
        for clip in clips:
            clip_id = str(clip["id"])
            key = f"supoclip/{task_id}/{clip_id}"
            text = texts.get(clip_id)
            if not text or not text.get("description"):
                log(f"   Clip {clip.get('clip_order')}: SupoClip has no description for it yet; it waits for the next run.")
                continue
            stem = f"clip_{int(clip.get('clip_order') or 0):02d}_{clip_id[:8]}"
            video = folder / f"{stem}.mp4"
            title = clip_title(clip, text.get("summary", ""), task.get("source_title") or "")
            if already_posted:
                seconds = clip.get("duration")
                found_id = already_posted(title, float(seconds) if seconds is not None else None)
                if found_id:
                    log(f"   Clip {clip.get('clip_order')} '{title}' is already on the channel "
                        f"(https://youtu.be/{found_id}). Skipped.")
                    if mark_posted:
                        mark_posted(key, found_id)
                    continue
            (folder / f"{stem}.txt").write_text(f"TITLE\n{title}\n\nDESCRIPTION\n{text['description']}\n",
                                                encoding="utf-8")
            try:
                if not video.exists():
                    sc.download(clip.get("video_url") or f"/tasks/{task_id}/clips/{clip_id}/file", video)
                thumb = folder / f"{stem}.jpg"
                if not thumb.exists():
                    try:
                        sc.download(f"/tasks/{task_id}/clips/{clip_id}/thumbnail", thumb)
                    except SupoClipError as error:
                        log(f"   Clip {clip.get('clip_order')}: no thumbnail ({error}).")
            except SupoClipError as error:
                log(f"   Clip {clip.get('clip_order')}: {error}")
                continue
            found.append((video, key))
            if limit and len(found) >= limit:
                return found  # enough for this run: the rest is not downloaded
    return found


def remove_cached(video: Path) -> None:
    for path in (video, video.with_suffix(".txt"), video.with_suffix(".jpg")):
        path.unlink(missing_ok=True)
