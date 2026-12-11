"""Command line:

    python -m ytuploader login               connects your YouTube channel (once)
    python -m ytuploader check               tests the connection
    python -m ytuploader upload [FILE|DIR]   uploads the videos in the upload folder (or the one given)
    python -m ytuploader upload --dry-run    only shows what would be uploaded
    python -m ytuploader tiktok-login        connects your TikTok account (once)
    python -m ytuploader tiktok-check        tests the TikTok connection
    python -m ytuploader tiktok-upload       posts the long SupoClip clips (1:30 or more) on TikTok
    python -m ytuploader skip-existing       marks the LongCut cuts and SupoClip clips that exist today as done
    python -m ytuploader captions [VIDEO_ID] checks the subtitles (and video language) of uploaded videos
    python -m ytuploader playlists           puts the videos already on the channel in their thinker's playlist
    python -m ytuploader instagram-check     tests the Instagram connection and shows the Reels waiting
    python -m ytuploader instagram-post      posts the Reels whose YouTube time has come
    python -m ytuploader instagram-queue-existing  queues the Shorts already scheduled on YouTube
    python -m ytuploader instagram-schedule  creates the Windows task that runs instagram-post every 15 min
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from . import cover, instagram_queue, playlists, supoclip, tiktok, youtube
from .config import Config, update_env_file
from .instagram import Instagram, InstagramError

ROOT = Path(__file__).resolve().parents[2]  # the yt-uploader folder (holds .env)


def make_logger(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    log_file = data_dir / "yt-uploader.log"

    def log(message: str) -> None:
        line = f"[{datetime.now():%d/%m %H:%M}] {message}"
        print(line, flush=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    return log


class State:
    """Small JSON file in data/ that remembers the last scheduled publishing time."""

    def __init__(self, path: Path):
        self.path = path
        self.values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def get(self, key: str) -> str:
        return self.values.get(key, "")

    def set(self, key: str, value: str) -> None:
        self.values[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.values, indent=2), encoding="utf-8")


def _client_secret(config: Config, log) -> Path | None:
    path = youtube.find_client_secret(config.root, config.client_secret)
    if not path:
        log("MISSING: the Google OAuth file (client_secret_....json). Put it in the yt-uploader folder "
            "(see step 1 of the README).")
    return path


def _token_file(config: Config) -> Path:
    return config.data_dir / "youtube_token.json"


def cmd_login(config: Config, log) -> int:
    secret = _client_secret(config, log)
    if not secret:
        return 1
    token = _token_file(config)
    new_token = token.with_name(token.stem + ".new.json")
    try:
        youtube.login(secret, new_token, log=log)
        channel = youtube.YouTube(secret, new_token).my_channel()
    except Exception as error:
        new_token.unlink(missing_ok=True)
        log(f"YouTube sign-in failed: {error}")
        return 1
    name = channel["snippet"]["title"]
    if config.channel_id and channel["id"] != config.channel_id:
        new_token.unlink(missing_ok=True)  # the old sign-in (if any) stays as it was
        log(f"WRONG CHANNEL: you picked '{name}' ({channel['id']}), but this program only works with "
            f"{config.channel_id} (CHANNEL_ID in .env). The sign-in was NOT saved.")
        log("Run login.bat again and, when Google asks which channel to use, pick the right one.")
        return 1
    new_token.replace(token)
    if not config.channel_id:
        update_env_file(config.env_path, "CHANNEL_ID", channel["id"])
        config.channel_id = channel["id"]
        log(f"Locked to the channel '{name}' ({channel['id']}): CHANNEL_ID saved in .env.")
    log("YouTube connected. Checking...")
    return cmd_check(config, log)


def cmd_check(config: Config, log) -> int:
    secret = _client_secret(config, log)
    if not secret:
        return 1
    try:
        channel = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id).my_channel()
    except Exception as error:
        log(f"YouTube problem: {error}")
        return 1
    log(f"YouTube OK: channel '{channel['snippet']['title']}' ({channel['id']})."
        + (" Locked to this channel (CHANNEL_ID)." if config.channel_id else
           " Not locked: put CHANNEL_ID in .env to allow only this channel."))
    if not youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id).can_upload_captions():
        log("   Note: run login.bat again once, so the program can also add subtitles (captions).")
    yt_index, index = channel_index(config, log)
    state = State(config.data_dir / "state.json")
    if index and yt_index:
        _forget_deleted(state, index, yt_index, log)

    def on_channel(title: str, seconds: float | None) -> bool:
        return bool(index and title and index.find(title, seconds))

    folder = config.upload_folder
    count = len(youtube.find_videos(folder)) if folder.exists() else 0
    log(f"   Upload folder: {folder} ({count} video(s) waiting).")
    if config.longcut_folder:
        done = state.values.get("longcut_uploaded", {})
        cuts = youtube.longcut_cuts(config.longcut_folder)
        new = [c for c in cuts if youtube.longcut_key(c, config.longcut_folder) not in done]
        posted = [c for c in new if on_channel(youtube.read_item(c, []).title, youtube.longcut_seconds(c))]
        log(f"   LongCut folder: {config.longcut_folder} ({len(new) - len(posted)} to upload; "
            f"{len(posted)} already on the channel; {len(cuts) - len(new)} uploaded or skipped before; "
            f"{len(cuts)} in all).")
    if config.supoclip_url:
        try:
            sc = supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key)
            clips = supoclip.all_clips(sc)
            marked, low = supoclip.blocked(sc, config.min_score)
        except supoclip.SupoClipError as error:
            log(f"   SupoClip problem: {error}")
            return 1
        done = state.values.get("supoclip_uploaded", {})
        limit = config.shorts_max_seconds
        kept = [c for c in clips if c[0] not in marked and c[0] not in low]
        tiktok = [c for c in kept if limit and c[2] is not None and c[2] >= limit]
        shorts = [c for c in kept if c not in tiktok]
        new = [c for c in shorts if c[0] not in done]
        posted = [c for c in new if on_channel(c[1], c[2])]
        log(f"   SupoClip: {config.supoclip_url} ({len(new) - len(posted)} to upload; "
            f"{len(posted)} already on the channel; {len(shorts) - len(new)} uploaded or skipped before; "
            f"{len(tiktok)} for TikTok ({limit // 60}:{limit % 60:02d} or longer); "
            f"{len(marked)} marked \"Don't post\"; "
            + (f"{len(low)} with a score under {config.min_score}; " if config.min_score else "")
            + f"{len(clips)} in all).")
    log(f"   Privacy: {config.privacy}. Short videos publish at: {', '.join(config.publish_times) or 'no schedule'}.")
    if config.long_publish_time:
        log(f"   Long videos (LongCut) publish at {config.long_publish_time}, one every {config.long_every_days} day(s).")
    return 0


def _record(state: State, key: str, video_id: str) -> None:
    name = "supoclip_uploaded" if key.startswith("supoclip/") else "longcut_uploaded"
    done = dict(state.values.get(name, {}))
    done[key] = video_id
    state.set(name, done)


def _forget_deleted(state: State, index: "youtube.ChannelIndex", yt: "youtube.YouTube", log) -> None:
    """Keeps the memory in line with the channel: cuts whose video was deleted go back to the queue,
    a channel video counts for one cut only, and the videos still remembered are claimed in the index."""
    for name in ("longcut_uploaded", "supoclip_uploaded"):
        done = dict(state.values.get(name, {}))

        def video_of(value: str) -> str:
            if not value or value == "skipped":
                return ""
            return value.split(":", 1)[1] if value.startswith("on-channel:") else value

        missing = sorted({video_of(v) for v in done.values()} - index.ids - {""})
        still_there: set[str] = set()
        if missing:
            try:
                still_there = set(yt.videos_info(missing))  # double check one by one before forgetting
            except youtube.YouTubeError:
                still_there = set(missing)
        seen: set[str] = set()
        changed = False
        for key, value in list(done.items()):
            vid = video_of(value)
            if not vid:
                continue
            if vid in missing and vid not in still_there:
                log(f"https://youtu.be/{vid} is no longer on the channel: '{key.rsplit('/', 1)[-1]}' goes back to the queue.")
                del done[key]
                changed = True
            elif vid in seen and value.startswith("on-channel:"):
                log(f"https://youtu.be/{vid} was counted for two cuts; '{key.rsplit('/', 1)[-1]}' goes back to the queue.")
                del done[key]
                changed = True
            else:
                seen.add(vid)
                index.claim(vid)
        if changed:
            state.set(name, done)


def channel_index(config: Config, log) -> tuple["youtube.YouTube | None", "youtube.ChannelIndex | None"]:
    """Connects to YouTube and lists what is already on the channel (to skip videos posted before)."""
    secret = youtube.find_client_secret(config.root, config.client_secret)
    if not secret or not _token_file(config).exists():
        return None, None
    try:
        yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id)
        if not config.skip_posted:
            return yt, None
        videos = yt.channel_videos()
    except Exception as error:
        log(f"Could not list the videos already on the channel ({error}).")
        return None, None
    log(f"The channel already has {len(videos)} video(s); those are skipped.")
    return yt, youtube.ChannelIndex(videos)


def collect(config: Config, target: str | None, state: State, log,
            index: "youtube.ChannelIndex | None" = None) -> tuple[list[Path], Path | None, dict[Path, str]]:
    """Videos to upload: the upload folder (or the path given), new LongCut cuts and new SupoClip clips.
    Also returns {video: key} for the SupoClip ones."""
    videos: list[Path] = []
    supoclip_keys: dict[Path, str] = {}
    folder = Path(target) if target else config.upload_folder
    if folder.exists():
        videos += youtube.find_videos(folder)
    elif target:
        log(f"Not found: {folder}")
    else:
        folder.mkdir(parents=True, exist_ok=True)
        log(f"Created the upload folder: {folder}")
    if config.longcut_folder and not target:
        if not config.longcut_folder.exists():
            log(f"LONGCUT_FOLDER not found: {config.longcut_folder}")
        else:
            uploaded = state.values.get("longcut_uploaded", {})
            for video in youtube.longcut_cuts(config.longcut_folder):
                if youtube.longcut_key(video, config.longcut_folder) not in uploaded:
                    videos.append(video)
    if config.supoclip_url and not target:
        try:
            sc = supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key)
            done = state.values.get("supoclip_uploaded", {})
            found = supoclip.fetch_new(
                sc, config.data_dir / "supoclip", done, log=log,
                already_posted=index.find if index else None,
                mark_posted=lambda key, video_id: _record(state, key, f"on-channel:{video_id}"),
                max_seconds=config.shorts_max_seconds, min_score=config.min_score)
            for video, key in found:
                videos.append(video)
                supoclip_keys[video] = key
        except supoclip.SupoClipError as error:
            log(f"SupoClip problem: {error}")
    done_dir = (folder if folder.is_dir() else folder.parent) / "done" if folder.exists() else None
    return videos, done_dir, supoclip_keys


def cmd_upload(config: Config, log, target: str | None, dry_run: bool) -> int:
    if config.privacy not in youtube.PRIVACY:
        log("PRIVACY must be private, unlisted or public.")
        return 1
    state = State(config.data_dir / "state.json")
    yt, index = channel_index(config, log)
    if index and yt:
        _forget_deleted(state, index, yt, log)
    videos, done_dir, supoclip_keys = collect(config, target, state, log, index)
    if not videos:
        log("No new videos to upload.")
        return 0
    settings = youtube.UploadSettings(
        privacy=config.privacy, publish_times=config.publish_times, category=config.category,
        made_for_kids=config.made_for_kids, default_tags=config.tags, caps_words=config.caps_words,
        long_time=config.long_publish_time, long_every_days=config.long_every_days,
        caption_language=config.caption_language, caption_name=config.caption_name)
    last = state.get("last_slot")
    last_long = state.get("last_long_slot")
    if index:
        # The channel is the truth: videos deleted there go back to the queue, and the schedule
        # continues after what is really scheduled on YouTube.
        now = datetime.now().astimezone()
        real = index.last_scheduled(False, now)
        real_long = index.last_scheduled(True, now)
        last = real.isoformat() if real else ""
        last_long = real_long.isoformat() if real_long else ""
    root = config.longcut_folder

    def is_long(video: Path) -> bool:
        return bool(root) and video.is_relative_to(root)

    try:
        items = youtube.plan(videos, settings, datetime.fromisoformat(last) if last else None,
                             is_long=is_long, last_long=datetime.fromisoformat(last_long) if last_long else None)
    except Exception as error:
        log(f"Problem reading the video details: {error}")
        return 1
    for item in items:
        if root and item.video.is_relative_to(root):
            item.key = youtube.longcut_key(item.video, root)
            item.move_when_done = False  # LongCut keeps its files; we remember them instead
        elif item.video in supoclip_keys:
            item.key = supoclip_keys[item.video]
            item.move_when_done = False  # cached copy, deleted after the upload
    if index:
        waiting = []
        for item in items:
            seconds = youtube.longcut_seconds(item.video) if item.key and not item.key.startswith("supoclip/") else None
            found_id = index.find(item.title, seconds)
            if not found_id:
                waiting.append(item)
                continue
            log(f"Already on the channel: '{item.title}' (https://youtu.be/{found_id}). Skipped.")
            if item.key:
                _record(state, item.key, f"on-channel:{found_id}")
            if item.key.startswith("supoclip/"):
                supoclip.remove_cached(item.video)
        if not waiting:
            log("No new videos to upload.")
            return 0
        if len(waiting) < len(items):  # give the freed times to the videos that are left
            waiting = youtube.schedule(waiting, settings, datetime.fromisoformat(last) if last else None,
                                       is_long=is_long,
                                       last_long=datetime.fromisoformat(last_long) if last_long else None)
        items = waiting
    if dry_run:
        log("Upload order (generations interleaved):")
        for item in items:
            when = f"public on {item.publish_at:%d/%m/%Y %H:%M}" if item.publish_at else (item.privacy or settings.privacy)
            where = item.key or item.video.name
            log(f"{where}")
            log(f"   title: {item.title}")
            log(f"   {when}; thumbnail: {item.thumbnail.name if item.thumbnail else 'none'}; "
                f"subtitles: {item.captions.name if item.captions else 'none'}; "
                f"description: {len(item.description)} characters; tags: {', '.join(item.tags) or '-'}")
            if config.playlists_on:
                people = playlists.people_in(playlists.parse_people(config.playlist_people), item.title, item.description)
                log(f"   playlists: {', '.join(p.name for p in people) or 'none (no known person found)'}")
        log(f"Dry run: nothing was uploaded ({len(items)} video(s) waiting).")
        return 0
    if yt is None:
        secret = _client_secret(config, log)
        if not secret:
            return 1
        try:
            yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id)
        except Exception as error:
            log(f"YouTube problem: {error}")
            return 1

    def remember(moment: datetime) -> None:
        pass  # saved per kind (short or long) in uploaded() below

    lists = _playlists(config, yt, log)

    def uploaded(item: youtube.Item, video_id: str) -> None:
        if item.publish_at:
            name = "last_long_slot" if is_long(item.video) else "last_slot"
            saved = state.get(name)
            if not saved or item.publish_at > datetime.fromisoformat(saved):
                state.set(name, item.publish_at.isoformat())
        if item.key:
            _record(state, item.key, video_id)
        if lists:
            for name in lists.add(video_id, item.title, item.description):
                log(f"   Added to the playlist '{name}'.")
        if config.instagram_on and not is_long(item.video):
            try:
                instagram_queue.enqueue(_ig_queue(config), item.key or f"upload/{item.video.name}", item.video,
                                        item.title, item.description, item.publish_at, video_id, item.thumbnail)
                when = f"{item.publish_at:%d/%m %H:%M}" if item.publish_at else "on the next Instagram run"
                log(f"   Instagram: queued, goes out {when}.")
            except OSError as error:
                log(f"   Instagram: could not keep a copy ({error}).")
        if item.key.startswith("supoclip/"):
            supoclip.remove_cached(item.video)

    ok = youtube.run_uploads(yt, items, settings, done_dir, remember, log=log, on_uploaded=uploaded)
    log(f"{ok} of {len(items)} video(s) uploaded.")
    return 0 if ok == len(items) else 1


def cmd_skip_existing(config: Config, log) -> int:
    """Marks every LongCut cut and SupoClip clip that exists today as already uploaded."""
    if not config.longcut_folder and not config.supoclip_url:
        log("Set LONGCUT_FOLDER and/or SUPOCLIP_URL in .env first.")
        return 1
    state = State(config.data_dir / "state.json")
    if config.longcut_folder:
        if not config.longcut_folder.exists():
            log(f"LONGCUT_FOLDER not found: {config.longcut_folder}")
            return 1
        done = dict(state.values.get("longcut_uploaded", {}))
        cuts = youtube.longcut_cuts(config.longcut_folder)
        for video in cuts:
            done.setdefault(youtube.longcut_key(video, config.longcut_folder), "skipped")
        state.set("longcut_uploaded", done)
        log(f"{len(cuts)} existing LongCut cut(s) marked as done.")
    if config.supoclip_url:
        try:
            keys = supoclip.task_keys(supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key))
        except supoclip.SupoClipError as error:
            log(f"SupoClip problem: {error}")
            return 1
        done = dict(state.values.get("supoclip_uploaded", {}))
        for key in keys:
            done.setdefault(key, "skipped")
        state.set("supoclip_uploaded", done)
        log(f"{len(keys)} existing SupoClip clip(s) marked as done.")
    log("From now on only new ones will be uploaded.")
    return 0


# -- TikTok ----------------------------------------------------------------------------
def _tiktok_token(config: Config) -> Path:
    return config.data_dir / "tiktok_token.json"


def _tiktok_ready(config: Config, log) -> bool:
    if not config.tiktok_client_key or not config.tiktok_client_secret:
        log("MISSING: TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET in .env (see 'TikTok' in the README).")
        return False
    return True


def cmd_tiktok_login(config: Config, log) -> int:
    if not _tiktok_ready(config, log):
        return 1
    try:
        tiktok.login(config.tiktok_client_key, config.tiktok_client_secret, _tiktok_token(config), log=log)
    except Exception as error:
        log(f"TikTok sign-in failed: {error}")
        return 1
    log("TikTok connected. Checking...")
    return cmd_tiktok_check(config, log)


def cmd_tiktok_check(config: Config, log) -> int:
    if not _tiktok_ready(config, log):
        return 1
    try:
        creator = tiktok.TikTok(config.tiktok_client_key, config.tiktok_client_secret, _tiktok_token(config)).creator()
    except Exception as error:
        log(f"TikTok problem: {error}")
        return 1
    privacy = tiktok.pick_privacy(config.tiktok_privacy, creator.privacy_options)
    log(f"TikTok OK: @{creator.username} ({creator.nickname}). Longest video allowed: {creator.max_seconds // 60} min.")
    if config.tiktok_mode == "draft":
        log("   Mode: draft (videos go to your TikTok inbox; you finish the post in the app).")
    else:
        log(f"   Mode: direct. Privacy used: {privacy}"
            + (" (TikTok allows only this until the app is audited; change it to Everyone in the TikTok app)."
               if privacy == "SELF_ONLY" and config.tiktok_privacy != "SELF_ONLY" else "."))
    if config.supoclip_url:
        try:
            clips = supoclip.all_clips(supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key))
        except supoclip.SupoClipError as error:
            log(f"   SupoClip problem: {error}")
            return 1
        limit = config.shorts_max_seconds
        long_ones = [c for c in clips if c[2] is not None and c[2] >= limit] if limit else []
        done = State(config.data_dir / "state.json").values.get("tiktok_uploaded", {})
        new = [c for c in long_ones if c[0] not in done]
        log(f"   SupoClip clips for TikTok ({limit // 60}:{limit % 60:02d} or longer): {len(new)} to post, "
            f"{len(long_ones) - len(new)} posted or skipped before, {len(long_ones)} in all.")
    return 0


def cmd_tiktok_upload(config: Config, log, dry_run: bool, scheduled: bool = False) -> int:
    if not config.supoclip_url:
        log("Set SUPOCLIP_URL and SUPOCLIP_API_KEY in .env first.")
        return 1
    if not config.shorts_max_seconds:
        log("SHORTS_MAX_SECONDS is 0, so no SupoClip clip counts as a TikTok clip.")
        return 1
    if not dry_run and not _tiktok_ready(config, log):
        return 1
    draft = config.tiktok_mode == "draft"
    tk = creator = None
    if not dry_run:
        try:
            tk = tiktok.TikTok(config.tiktok_client_key, config.tiktok_client_secret, _tiktok_token(config))
            creator = tk.creator()
        except Exception as error:
            log(f"TikTok problem: {error}")
            return 1
    state = State(config.data_dir / "state.json")
    try:
        found = supoclip.fetch_new(
            supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key), config.data_dir / "tiktok",
            state.values.get("tiktok_uploaded", {}), log=log, min_seconds=config.shorts_max_seconds,
            min_score=config.min_score, limit=config.tiktok_per_run if scheduled else 0)
    except supoclip.SupoClipError as error:
        log(f"SupoClip problem: {error}")
        return 1
    if not found:
        log("No new TikTok clips.")
        return 0
    captions_dir = config.data_dir / "tiktok-captions"
    ok = 0
    for number, (video, key) in enumerate(found, 1):
        item = youtube.read_item(video, [])
        text = tiktok.caption(item.title, item.description, config.caps_words)
        first_line = text.splitlines()[0]
        log(f"[{number}/{len(found)}] {first_line}")
        if dry_run:
            log(f"   caption: {len(text)} characters; {'draft' if draft else 'direct'}")
            continue
        privacy = tiktok.pick_privacy(config.tiktok_privacy, creator.privacy_options)
        # TikTok takes the cover as a time in the video (only for direct posts; drafts pick it in the app)
        cover_ms = None if draft else cover.best_cover_ms(video, item.thumbnail, log)
        try:
            try:
                publish_id = tk.post(video, text, privacy, creator, draft=draft, log=log, cover_ms=cover_ms)
            except tiktok.TikTokError as error:
                if error.code != "unaudited_client_can_only_post_to_private_accounts" or privacy == "SELF_ONLY":
                    raise
                # an app not audited by TikTok may only post with "Only me" (SELF_ONLY)
                log("   TikTok only accepts 'Only me' while the app is not audited. Trying again with SELF_ONLY.")
                privacy = "SELF_ONLY"
                config.tiktok_privacy = "SELF_ONLY"
                publish_id = tk.post(video, text, privacy, creator, draft=draft, log=log, cover_ms=cover_ms)
            status = tk.wait(publish_id)
        except tiktok.TikTokError as error:
            log(f"   FAILED: {error}")
            if error.code in {"spam_risk_too_many_pending_share", "spam_risk_too_many_posts",
                              "reached_active_user_cap", "unaudited_client_can_only_post_to_private_accounts",
                              "access_token_invalid", "scope_not_authorized"}:
                log("   Stopping here. The rest will go next time.")
                break
            continue
        done = dict(state.values.get("tiktok_uploaded", {}))
        done[key] = publish_id
        state.set("tiktok_uploaded", done)
        ok += 1
        if draft:
            captions_dir.mkdir(parents=True, exist_ok=True)
            note = captions_dir / f"{video.stem}.txt"
            note.write_text(text, encoding="utf-8")
            log(f"   In your TikTok inbox. Open the notification in the app to post it. "
                f"Caption to paste: {note}")
        else:
            where = "only you can see it for now" if privacy == "SELF_ONLY" else privacy
            log(f"   Posted on TikTok ({where}). Status: {status.get('status', '?')}.")
        supoclip.remove_cached(video)
        if number < len(found):
            time.sleep(11)  # TikTok allows 6 posts a minute
    if not dry_run:
        log(f"{ok} of {len(found)} clip(s) sent to TikTok.")
    else:
        log(f"Dry run: nothing was posted ({len(found)} clip(s) waiting). They were downloaded to data\\tiktok.")
    return 0


def _describe_track(track: dict) -> str:
    parts = [track.get("language") or "?", f"'{track.get('name')}'" if track.get("name") else "no name",
             f"status {track.get('status') or '?'}"]
    if track.get("isDraft"):
        parts.append("DRAFT (hidden from viewers)")
    if track.get("trackKind") and track.get("trackKind") != "standard":
        parts.append(f"kind {track['trackKind']}")
    if track.get("failureReason"):
        parts.append(f"FAILED: {track['failureReason']}")
    return ", ".join(parts)


def cmd_captions(config: Config, log, video_id: str | None) -> int:
    """Shows the subtitle tracks of the LongCut videos uploaded by this program (or of one video id)
    and sends the .srt again to those that have none."""
    secret = _client_secret(config, log)
    if not secret:
        return 1
    yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id)
    if not yt.can_upload_captions():
        log("This sign-in has no permission for subtitles. Run login.bat again, then this again.")
        return 1
    state = State(config.data_dir / "state.json")
    videos: list[tuple[str, Path | None]] = []
    if video_id:
        videos.append((video_id, None))
    else:
        for key, value in state.values.get("longcut_uploaded", {}).items():
            if value and ":" not in value and config.longcut_folder:
                videos.append((value, (config.longcut_folder / key).with_suffix(".srt")))
    if not video_id:  # Shorts have no subtitle file, but get their language set too
        for key, value in state.values.get("supoclip_uploaded", {}).items():
            if value and ":" not in value:
                try:
                    if yt.ensure_language(value, config.caption_language):
                        log(f"https://youtu.be/{value}: video language set to {config.caption_language}.")
                except youtube.YouTubeError as error:
                    log(f"https://youtu.be/{value}: could not set the language: {error}")
    if not videos:
        log("No uploaded LongCut videos to check.")
        return 0
    problems = 0
    for vid, srt in videos:
        log(f"https://youtu.be/{vid}" + (f"  ({srt.parent.name}/{srt.name})" if srt else ""))
        try:
            if yt.ensure_language(vid, config.caption_language):
                log(f"   Video language set to {config.caption_language} (Studio needs it for subtitles).")
        except youtube.YouTubeError as error:
            log(f"   Could not set the video language: {error}")
        try:
            tracks = yt.list_captions(vid)
        except youtube.YouTubeError as error:
            log(f"   Could not read the subtitles: {error}")
            problems += 1
            continue
        ours = [t for t in tracks if t.get("trackKind") != "asr"]
        for track in tracks:
            log(f"   track: {_describe_track(track)}")
        if not tracks:
            log("   no subtitle track")
        if ours and not any(t.get("isDraft") or t.get("failureReason") for t in ours):
            continue
        problems += 1
        if not srt or not srt.exists():
            continue
        try:
            new_id = yt.insert_captions(vid, srt, config.caption_language, config.caption_name)
            log(f"   Sent {srt.name} again (track {new_id}). YouTube shows it once the video is processed.")
        except youtube.YouTubeError as error:
            log(f"   Could not send {srt.name}: {error}")
    log("All videos have their subtitles." if not problems else f"{problems} video(s) had a problem (see above).")
    return 0


# -- playlists --------------------------------------------------------------------------
def _playlists(config: Config, yt, log) -> "playlists.Playlists | None":
    if not config.playlists_on or yt is None:
        return None
    return playlists.Playlists(yt, playlists.parse_people(config.playlist_people), config.playlist_title,
                               config.playlist_privacy, log)


def cmd_playlists(config: Config, log) -> int:
    """Puts the videos already on the channel in their thinker's playlist."""
    secret = _client_secret(config, log)
    if not secret:
        return 1
    yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id)
    lists = _playlists(config, yt, log)
    if not lists:
        log("Playlists are off (PLAYLISTS=false in .env).")
        return 0
    try:
        videos = yt.channel_videos()
        info = yt.videos_info([v["id"] for v in videos])
    except youtube.YouTubeError as error:
        log(f"YouTube problem: {error}")
        return 1
    added = 0
    for video in videos:
        details = info.get(video["id"], {})
        names = lists.add(video["id"], details.get("title") or video["title"], details.get("description", ""))
        for name in names:
            log(f"'{video['title']}' -> playlist '{name}'")
        added += len(names)
    log(f"{added} video(s) added to playlists ({len(videos)} on the channel).")
    return 0


# -- Instagram --------------------------------------------------------------------------
def _ig_queue(config: Config) -> Path:
    return config.data_dir / "instagram"


def _yt2insta_db(config: Config) -> Path | None:
    """yt2insta's list of Reels it posted (next to this folder), so nothing is posted twice."""
    path = Path(config.yt2insta_db) if config.yt2insta_db else config.root.parent / "yt2insta" / "data" / "yt2insta.db"
    return path if path.exists() else None


def _instagram(config: Config, log) -> Instagram | None:
    """Connects to Instagram; saves the Page token / account id to .env when found, renews IG tokens weekly."""
    if not config.instagram_on:
        log("Instagram is off: put IG_ACCESS_TOKEN (and IG_USER_ID) in .env.")
        return None
    ig = Instagram(config.ig_access_token, config.ig_user_id)
    try:
        account = ig.account()
    except InstagramError as error:
        log(f"Instagram problem: {error}")
        return None
    if config.env_path and ig.page_token_found:
        update_env_file(config.env_path, "IG_ACCESS_TOKEN", ig.token)
    if config.env_path and not config.ig_user_id:
        update_env_file(config.env_path, "IG_USER_ID", account.user_id)
    if not ig.facebook:
        state = State(config.data_dir / "state.json")
        last = state.get("ig_token_refreshed_at")
        if not last or datetime.now().astimezone() - datetime.fromisoformat(last) >= instagram_queue.TOKEN_REFRESH_EVERY:
            try:
                token, expires_in = ig.refresh_token()
                if config.env_path:
                    update_env_file(config.env_path, "IG_ACCESS_TOKEN", token)
                state.set("ig_token_refreshed_at", datetime.now().astimezone().isoformat())
                log(f"Instagram token renewed (valid for {expires_in // 86400} more days).")
            except InstagramError as error:
                log(f"Note: could not renew the Instagram token now ({error}). Will try again later.")
    log(f"Instagram OK: @{account.username}" + (f" (Page '{account.page_name}')" if account.page_name else ""))
    return ig


def cmd_instagram_check(config: Config, log) -> int:
    ig = _instagram(config, log)
    if not ig:
        return 1
    try:
        quota = ig.publishing_quota()
        log(f"   Posts in the last 24 h: {quota.get('quota_usage', '?')} of "
            f"{(quota.get('config') or {}).get('quota_total', 50)}.")
    except InstagramError:
        pass
    last_run = _ig_queue(config) / "last-run.txt"
    if last_run.exists():
        log(f"   Automatic check last ran at {datetime.fromisoformat(last_run.read_text().strip()):%d/%m %H:%M}"
            " (it should run every 15 minutes).")
    else:
        log("   The automatic check has never run. Run instagram-schedule.bat.")
    queued = instagram_queue.waiting(_ig_queue(config))
    log(f"   Reels waiting: {len(queued)}")
    for _, data in queued[:10]:
        when = datetime.fromisoformat(data["publish_at"]).strftime("%d/%m %H:%M") if data.get("publish_at") else "now"
        extra = f" (failed {data['attempts']}x: {data.get('last_error', '')[:120]})" if data.get("attempts") else ""
        log(f"   {when}  {data.get('title')}{extra}")
    return 0


def cmd_instagram_post(config: Config, log) -> int:
    """Run every 15 minutes: posts on Instagram each Short that is public on YouTube and not on Instagram yet.
    Shorts come from the queue (kept when uploaded) or, for Shorts released by hand, again from SupoClip."""
    if not config.instagram_on:
        return 0
    queue = _ig_queue(config)
    now = datetime.now().astimezone()
    queue.mkdir(parents=True, exist_ok=True)
    (queue / "last-run.txt").write_text(now.isoformat(), encoding="utf-8")  # shown by instagram-check
    with instagram_queue.Lock(queue / ".lock") as free:
        if not free:
            log("Instagram: another run is still posting. Skipped.")
            return 0
        state = State(config.data_dir / "state.json")
        done = state.values.get("instagram_posted", {})
        secret = youtube.find_client_secret(config.root, config.client_secret)
        yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id) if secret and _token_file(config).exists() else None
        public_ids: set[str] | None = None
        new_public: list[tuple[str, str]] = []  # (key, video id) public on YouTube, not on Instagram, not queued
        if yt:
            try:
                videos = yt.channel_videos()
            except youtube.YouTubeError as error:
                log(f"Instagram: could not read the YouTube channel ({error}).")
                videos = []
            public_ids = {v["id"] for v in videos if v.get("privacy") == "public"}
            shorts = {v["id"] for v in videos if v["id"] in public_ids and (v.get("seconds") or 999) <= 180}
            queued = {data.get("key") for _, data in instagram_queue.waiting(queue)}
            for key, value in state.values.get("supoclip_uploaded", {}).items():
                vid = value.split(":", 1)[1] if value.startswith("on-channel:") else value
                if vid in shorts and key not in done and key not in queued:
                    new_public.append((key, vid))
        ready = [d for _, d in instagram_queue.due(queue, now)
                 if public_ids is None or not d.get("youtube_id") or d["youtube_id"] in public_ids]
        if not ready and not new_public:
            return 0  # nothing to post: stay quiet (this runs every 15 minutes)
        ig = _instagram(config, log)
        if not ig:
            return 1
        already = instagram_queue.posted_index(ig, _yt2insta_db(config), log)

        def posted(key: str, media_id: str) -> None:
            marks = dict(state.values.get("instagram_posted", {}))
            marks[key] = media_id
            state.set("instagram_posted", marks)

        if config.supoclip_url:  # never post a clip marked "Don't post" or under MIN_SCORE
            sc = supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key)
            try:
                marked, low = supoclip.blocked(sc, config.min_score)
            except supoclip.SupoClipError as error:
                log(f"Instagram: nothing posted this time: {error}")
                return 1
            stop = marked | low
            new_public = [(k, v) for k, v in new_public if k not in stop]
            for folder, data in instagram_queue.waiting(queue):
                if data.get("key") in stop:
                    log(f"Instagram: '{data.get('title')}' is marked \"Don't post\" or under the score; removed from the queue.")
                    shutil.rmtree(folder, ignore_errors=True)
        if new_public and config.supoclip_url:
            info = yt.videos_info([vid for _, vid in new_public]) if new_public else {}
            for key, vid in new_public:
                details = info.get(vid, {})
                data = {"key": key, "title": details.get("title", ""), "youtube_id": vid}
                found = already.find(data)
                if found:
                    posted(key, f"already:{found}")
                    continue
                _, task_id, clip_id = key.split("/", 2)
                folder = config.data_dir / "supoclip" / task_id
                folder.mkdir(parents=True, exist_ok=True)
                file, cover = folder / f"ig_{clip_id[:8]}.mp4", folder / f"ig_{clip_id[:8]}.jpg"
                try:
                    sc.download(f"/tasks/{task_id}/clips/{clip_id}/file", file)
                    try:
                        sc.download(f"/tasks/{task_id}/clips/{clip_id}/thumbnail", cover)
                    except supoclip.SupoClipError:
                        cover = None
                except supoclip.SupoClipError as error:
                    log(f"Instagram: '{data['title']}' is public on YouTube, but SupoClip did not give the video "
                        f"({error}). Will try again.")
                    continue
                instagram_queue.enqueue(queue, key, file, data["title"], details.get("description", ""), None, vid, cover)
                supoclip.remove_cached(file)
                log(f"Instagram: '{data['title']}' was released on YouTube; posting it.")
        elif new_public:
            log(f"Instagram: {len(new_public)} Short(s) public on YouTube need SupoClip (SUPOCLIP_URL) to be posted.")

        poster = instagram_queue.Poster(ig, config.ig_hosting, config.data_dir / "bin", log,
                                        config.ig_share_to_feed, config.ig_caption_as_comment, config.ig_plain_mentions)
        public = (lambda vid: vid in public_ids) if public_ids is not None else None
        instagram_queue.post_due(poster, queue, now, log, posted, already, public)
    return 0


def cmd_instagram_queue_existing(config: Config, log) -> int:
    """Shorts uploaded to YouTube before Instagram was set up, still scheduled for later: downloads them
    again from SupoClip and queues them for their YouTube time."""
    if not config.instagram_on:
        log("Put IG_ACCESS_TOKEN in .env first.")
        return 1
    secret = _client_secret(config, log)
    if not secret or not config.supoclip_url:
        log("Needs the YouTube sign-in and SUPOCLIP_URL.")
        return 1
    yt = youtube.YouTube(secret, _token_file(config), channel_id=config.channel_id)
    sc = supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key)
    state = State(config.data_dir / "state.json")
    queue = _ig_queue(config)
    posted = state.values.get("instagram_posted", {})
    queued = {data.get("key") for _, data in instagram_queue.waiting(queue)}
    todo = {key: vid for key, vid in state.values.get("supoclip_uploaded", {}).items()
            if vid and ":" not in vid and key not in posted and key not in queued}
    if not todo:
        log("No Shorts to queue.")
        return 0
    info = yt.videos_info(list(todo.values()))
    now = datetime.now().astimezone()
    count = 0
    for key, vid in todo.items():
        video = info.get(vid)
        if not video:
            log(f"https://youtu.be/{vid}: YouTube does not return this video (deleted, or removed by YouTube?). "
                "Skipped. Open the link in YouTube Studio to see what happened to it.")
            continue
        publish = video.get("publishAt")
        when = datetime.fromisoformat(publish.replace("Z", "+00:00")).astimezone() if publish else None
        if not when or when <= now:
            log(f"'{video['title']}' is already public on YouTube. Not queued (post it by hand if you want).")
            continue
        _, task_id, clip_id = key.split("/", 2)
        folder = config.data_dir / "supoclip" / task_id
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"ig_{clip_id[:8]}.mp4"
        cover = folder / f"ig_{clip_id[:8]}.jpg"
        try:
            sc.download(f"/tasks/{task_id}/clips/{clip_id}/file", file)
            try:
                sc.download(f"/tasks/{task_id}/clips/{clip_id}/thumbnail", cover)
            except supoclip.SupoClipError:
                cover = None
        except supoclip.SupoClipError as error:
            log(f"'{video['title']}': {error}")
            continue
        instagram_queue.enqueue(queue, key, file, video["title"], video.get("description", ""), when, vid, cover)
        supoclip.remove_cached(file)
        log(f"Queued for Instagram {when:%d/%m %H:%M}: '{video['title']}'")
        count += 1
    log(f"{count} Short(s) queued for Instagram.")
    return 0


TASK_NAME = "All-Around Uploader - Instagram"


def cmd_instagram_schedule(config: Config, log) -> int:
    """Creates (or replaces) the Windows task that runs instagram-post every 15 minutes, hidden."""
    import subprocess

    runner = config.root / "instagram-auto.vbs"
    bat = config.root / "instagram-auto.bat"
    if not bat.exists():
        log(f"Missing {bat.name}.")
        return 1
    runner.write_text(f'CreateObject("WScript.Shell").Run """{bat}""", 0, False\r\n', encoding="utf-8")
    command = ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", "15", "/TN", TASK_NAME,
               "/TR", f'wscript.exe "{runner}"']
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError:
        log("This only works on Windows (schtasks was not found).")
        return 1
    if result.returncode != 0:
        log(f"Could not create the task: {result.stderr or result.stdout}")
        return 1
    log(f"Windows task '{TASK_NAME}' created: every 15 minutes it posts the Reels whose time has come "
        "(only while you are signed in to Windows). To remove it: instagram-unschedule.bat.")
    return 0


TIKTOK_TASK = "All-Around Uploader - TikTok"


def cmd_tiktok_schedule(config: Config, log) -> int:
    """Windows tasks that post TIKTOK_PER_RUN clip(s) on TikTok at each time of TIKTOK_TIMES, hidden.
    (TikTok's API has no scheduled posts, so the post goes out when the task runs.)"""
    import re
    import subprocess

    times = [t for t in config.tiktok_times if re.fullmatch(r"\d{1,2}:\d{2}", t)]
    if not times:
        log("Put the times in TIKTOK_TIMES in .env, for example TIKTOK_TIMES=10:30,17:30.")
        return 1
    bat = config.root / "tiktok-auto.bat"
    if not bat.exists():
        log(f"Missing {bat.name}.")
        return 1
    runner = config.root / "tiktok-auto.vbs"
    runner.write_text(f'CreateObject("WScript.Shell").Run """{bat}""", 0, False\r\n', encoding="utf-8")
    try:
        old = subprocess.run(["schtasks", "/Query", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    except FileNotFoundError:
        log("This only works on Windows (schtasks was not found).")
        return 1
    for line in old.stdout.splitlines():  # remove the times that are no longer wanted
        name = line.split(",")[0].strip('"').lstrip("\\")
        if name.startswith(TIKTOK_TASK + " "):
            subprocess.run(["schtasks", "/Delete", "/F", "/TN", name], capture_output=True, text=True)
    for at in times:
        hh, mm = at.split(":")
        at = f"{int(hh):02d}:{mm}"
        name = f"{TIKTOK_TASK} {at.replace(':', 'h')}"
        result = subprocess.run(["schtasks", "/Create", "/F", "/SC", "DAILY", "/ST", at, "/TN", name,
                                 "/TR", f'wscript.exe "{runner}"'], capture_output=True, text=True)
        if result.returncode != 0:
            log(f"Could not create the task for {at}: {result.stderr or result.stdout}")
            return 1
    mode = "sends it to your TikTok inbox (draft)" if config.tiktok_mode == "draft" else "posts it"
    log(f"Windows tasks created: every day at {', '.join(times)} the program takes {config.tiktok_per_run} new "
        f"TikTok clip(s) and {mode} (only while the PC is on and you are signed in to Windows). "
        "To remove them: tiktok-unschedule.bat.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yt-uploader", description="Uploads videos to your YouTube channel.")
    parser.add_argument("command", nargs="?", default="upload", choices=["login", "check", "upload", "skip-existing",
                                 "tiktok-login", "tiktok-check", "tiktok-upload", "captions",
                                 "instagram-check", "instagram-post", "instagram-queue-existing",
                                 "instagram-schedule", "playlists", "tiktok-schedule"])
    parser.add_argument("path", nargs="?", help="video file or folder (for 'upload'), or a YouTube video id (for 'captions')")
    parser.add_argument("--dry-run", action="store_true", help="only for 'upload': show what would happen")
    parser.add_argument("--scheduled", action="store_true", help="for 'tiktok-upload': post only TIKTOK_PER_RUN clip(s)")
    parser.add_argument("--env", default=str(ROOT / ".env"), help="settings file")
    args = parser.parse_args(argv)

    config = Config.load(Path(args.env))
    log = make_logger(config.data_dir)
    if args.command == "login":
        return cmd_login(config, log)
    if args.command == "check":
        return cmd_check(config, log)
    if args.command == "tiktok-login":
        return cmd_tiktok_login(config, log)
    if args.command == "tiktok-check":
        return cmd_tiktok_check(config, log)
    if args.command == "tiktok-upload":
        return cmd_tiktok_upload(config, log, args.dry_run, args.scheduled)
    if args.command == "tiktok-schedule":
        return cmd_tiktok_schedule(config, log)
    if args.command == "playlists":
        return cmd_playlists(config, log)
    if args.command == "instagram-check":
        return cmd_instagram_check(config, log)
    if args.command == "instagram-post":
        return cmd_instagram_post(config, log)
    if args.command == "instagram-queue-existing":
        return cmd_instagram_queue_existing(config, log)
    if args.command == "instagram-schedule":
        return cmd_instagram_schedule(config, log)
    if args.command == "captions":
        return cmd_captions(config, log, args.path)
    if args.command == "skip-existing":
        return cmd_skip_existing(config, log)
    return cmd_upload(config, log, args.path, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
