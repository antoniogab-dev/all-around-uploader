"""Instagram Reels that go out at the same time as their YouTube Short.

Instagram's API cannot schedule a post, so each Short sent to YouTube is copied into
data/instagram/<name>/ (video.mp4, cover.jpg, item.json with the YouTube publish time).
`instagram-post` (run every 15 minutes by a Windows scheduled task) posts the ones whose
time has come and deletes their copy.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import hosting
from .caption import build_caption
from .instagram import Instagram, InstagramError

Log = Callable[[str], None]
MAX_ATTEMPTS = 5
TOKEN_REFRESH_EVERY = timedelta(days=7)
LOCK_STALE = timedelta(minutes=45)


def folder_name(key: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", key)[-40:].strip("_")
    return f"{stem}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"


def enqueue(queue_dir: Path, key: str, video: Path, title: str, description: str,
            publish_at: datetime | None, youtube_id: str = "", cover: Path | None = None) -> Path:
    """Keeps a copy of the Short (the original may be deleted after the YouTube upload)."""
    folder = queue_dir / folder_name(key)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "video.mp4"
    if not target.exists():
        try:
            os.link(video, target)  # same disk: no extra space
        except OSError:
            shutil.copy2(video, target)
    if cover and cover.exists():
        shutil.copy2(cover, folder / "cover.jpg")
    data = {"key": key, "title": title, "description": description, "youtube_id": youtube_id,
            "publish_at": publish_at.isoformat() if publish_at else None, "attempts": 0}
    (folder / "item.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return folder


def waiting(queue_dir: Path) -> list[tuple[Path, dict]]:
    """Every queued Reel, earliest time first."""
    found = []
    if not queue_dir.exists():
        return found
    for meta in queue_dir.glob("*/item.json"):
        try:
            found.append((meta.parent, json.loads(meta.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    far = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(found, key=lambda f: datetime.fromisoformat(f[1]["publish_at"]) if f[1].get("publish_at") else far)


def due(queue_dir: Path, now: datetime) -> list[tuple[Path, dict]]:
    return [(folder, data) for folder, data in waiting(queue_dir)
            if data.get("attempts", 0) < MAX_ATTEMPTS
            and (not data.get("publish_at") or datetime.fromisoformat(data["publish_at"]) <= now)]


class Lock:
    """Stops two runs (the scheduled task and a manual one) from posting the same Reel."""

    def __init__(self, path: Path):
        self.path = path
        self.taken = False

    def __enter__(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and time.time() - self.path.stat().st_mtime < LOCK_STALE.total_seconds():
            return False
        self.path.write_text(str(os.getpid()))
        self.taken = True
        return True

    def __exit__(self, *exc) -> None:
        if self.taken:
            self.path.unlink(missing_ok=True)


class Poster:
    def __init__(self, instagram: Instagram, hosting_method: str, bin_dir: Path, log: Log = print,
                 share_to_feed: bool = True, caption_as_comment: bool = True, plain_mentions: bool = True):
        self.ig = instagram
        self.hosting = hosting_method
        self.bin_dir = bin_dir
        self.log = log
        self.share_to_feed = share_to_feed
        self.caption_as_comment = caption_as_comment
        self.plain_mentions = plain_mentions

    def caption(self, data: dict) -> str:
        return build_caption("{title}\n\n{description}", data.get("title", ""), data.get("description", ""),
                             plain_mentions=self.plain_mentions)

    def post(self, folder: Path, data: dict) -> tuple[str, str]:
        """Publishes one Reel. Returns (media id, link)."""
        video = folder / "video.mp4"
        cover = folder / "cover.jpg"
        covers = [cover] if cover.exists() else []
        caption = self.caption(data)
        if data.get("container") and self.ig.container_status(data["container"]) == "PUBLISHED":
            # an earlier try did publish it (the answer was lost): never post it twice
            self.log("   An earlier try already published this Reel. Not posted again.")
            return f"already:{data['container']}", ""
        container = None
        if self.ig.uploads_directly:
            try:
                with hosting.public_urls(covers, self.hosting, self.bin_dir, self.log) as urls:
                    container = self.ig.upload_reel(video, caption, self.share_to_feed, urls[0] if urls else "")
                    self.ig.wait_until_ready(container, log=self.log)
            except InstagramError as error:
                self.log(f"   Direct upload did not work ({error}). Trying with a temporary address...")
                container = None
        if container is None:
            with hosting.public_urls([video, *covers], self.hosting, self.bin_dir, self.log) as urls:
                container = self.ig.create_reel(urls[0], caption, self.share_to_feed, urls[1] if len(urls) > 1 else "")
                self.ig.wait_until_ready(container, log=self.log)
        data["container"] = container  # remembered before publishing, so a retry can tell it went out
        (folder / "item.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        media_id = self.ig.publish(container)
        posted = self.ig.media_info(media_id)
        issue = getattr(self.ig, "last_publish_issue", "")
        if caption and (issue == "CAPTION_NOT_ATTACHED" or (posted and not posted.get("caption"))):
            self.log("   Instagram published the Reel without the caption (it failed Instagram's own check).")
            if self.caption_as_comment:
                try:
                    self.ig.comment(media_id, caption)
                    self.log("   Posted the caption as the first comment instead.")
                except Exception as error:  # noqa: BLE001
                    self.log(f"   Could not post the caption as a comment either: {error}")
        return media_id, posted.get("permalink", "")


class PostedIndex:
    """What is already on Instagram: recent Reels (by caption) and what yt2insta posted (by YouTube id)."""

    def __init__(self, captions: list[tuple[str, str]], youtube_ids: dict[str, str]):
        from .youtube import ChannelIndex
        # first line of each caption = the title
        self.titles = ChannelIndex([{"title": (caption or "").strip().split("\n")[0], "id": ref}
                                    for caption, ref in captions])
        self.youtube_ids = youtube_ids

    def find(self, data: dict) -> str | None:
        if data.get("youtube_id") and data["youtube_id"] in self.youtube_ids:
            return self.youtube_ids[data["youtube_id"]]
        return self.titles.find(data.get("title", ""))


def posted_index(ig: Instagram, yt2insta_db: Path | None, log: Log = print) -> PostedIndex:
    captions: list[tuple[str, str]] = []
    try:
        for media in ig.recent_media(limit=100):
            caption = media.get("caption") or ""
            if not caption.strip() and media.get("id"):
                # Instagram dropped the caption: the program posted it as the first comment
                try:
                    caption = ig.first_comment(media["id"])
                except InstagramError:
                    caption = ""
            captions.append((caption, media.get("permalink") or media.get("id", "")))
    except InstagramError as error:
        log(f"Note: could not read your recent Instagram posts ({error}).")
    ids: dict[str, str] = {}
    if yt2insta_db and yt2insta_db.exists():
        import sqlite3
        try:
            db = sqlite3.connect(f"file:{yt2insta_db}?mode=ro", uri=True)
            for video_id, title, permalink in db.execute(
                    "SELECT video_id, title, permalink FROM videos WHERE status = 'posted'"):
                ids[video_id] = permalink or "posted by yt2insta"
                captions.append((title, permalink or "posted by yt2insta"))
            db.close()
        except sqlite3.Error as error:
            log(f"Note: could not read yt2insta's list ({error}).")
    return PostedIndex(captions, ids)


def post_due(poster: Poster, queue_dir: Path, now: datetime, log: Log,
             on_posted: Callable[[str, str], None], already: PostedIndex | None = None,
             public: Callable[[str], bool] | None = None) -> int:
    """Posts every Reel whose time has come and whose YouTube video is really public (when `public`
    is given), except the ones already on Instagram. Returns how many."""
    posted = 0
    for folder, data in due(queue_dir, now):
        if public and data.get("youtube_id") and not public(data["youtube_id"]):
            continue  # still private on YouTube: waits until it is released there
        log(f"Instagram: '{data.get('title')}'" + (f" (YouTube https://youtu.be/{data['youtube_id']})"
                                                   if data.get("youtube_id") else ""))
        found = already.find(data) if already else None
        if found:
            log(f"   Already on Instagram ({found}). Not posted again.")
            on_posted(data["key"], f"already:{found}")
            shutil.rmtree(folder, ignore_errors=True)
            continue
        try:
            media_id, link = poster.post(folder, data)
        except Exception as error:  # noqa: BLE001
            data["attempts"] = data.get("attempts", 0) + 1
            data["last_error"] = str(error)[:500]
            (folder / "item.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            left = MAX_ATTEMPTS - data["attempts"]
            log(f"   FAILED: {error}" + (f" Will try again next time ({left} more)." if left else
                                         " Giving up on this one; its files stay in data/instagram."))
            if "limit" in str(error).lower():
                log("   Instagram's daily limit was reached. The rest will go next time.")
                break
            continue
        on_posted(data["key"], media_id)
        shutil.rmtree(folder, ignore_errors=True)
        if media_id.startswith("already:"):
            continue
        log(f"   Posted on Instagram: {link or media_id}")
        posted += 1
    return posted
