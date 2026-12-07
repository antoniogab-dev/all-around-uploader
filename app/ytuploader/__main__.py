"""Command line:

    python -m ytuploader login               connects your YouTube channel (once)
    python -m ytuploader check               tests the connection
    python -m ytuploader upload [FILE|DIR]   uploads the videos in the upload folder (or the one given)
    python -m ytuploader upload --dry-run    only shows what would be uploaded
    python -m ytuploader tiktok-login        connects your TikTok account (once)
    python -m ytuploader tiktok-check        tests the TikTok connection
    python -m ytuploader tiktok-upload       posts the long SupoClip clips (1:30 or more) on TikTok
    python -m ytuploader skip-existing       marks the LongCut cuts and SupoClip clips that exist today as done
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from . import supoclip, tiktok, youtube
from .config import Config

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
    try:
        youtube.login(secret, _token_file(config), log=log)
    except Exception as error:
        log(f"YouTube sign-in failed: {error}")
        return 1
    log("YouTube connected. Checking...")
    return cmd_check(config, log)


def cmd_check(config: Config, log) -> int:
    secret = _client_secret(config, log)
    if not secret:
        return 1
    try:
        channel = youtube.YouTube(secret, _token_file(config)).my_channel()
    except Exception as error:
        log(f"YouTube problem: {error}")
        return 1
    log(f"YouTube OK: channel '{channel['snippet']['title']}' ({channel['id']}).")
    if not youtube.YouTube(secret, _token_file(config)).can_upload_captions():
        log("   Note: run login.bat again once, so the program can also add subtitles (captions).")
    _, index = channel_index(config, log)
    state = State(config.data_dir / "state.json")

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
            clips = supoclip.all_clips(supoclip.SupoClip(config.supoclip_url, config.supoclip_api_key))
        except supoclip.SupoClipError as error:
            log(f"   SupoClip problem: {error}")
            return 1
        done = state.values.get("supoclip_uploaded", {})
        limit = config.shorts_max_seconds
        tiktok = [c for c in clips if limit and c[2] is not None and c[2] >= limit]
        shorts = [c for c in clips if c not in tiktok]
        new = [c for c in shorts if c[0] not in done]
        posted = [c for c in new if on_channel(c[1], c[2])]
        log(f"   SupoClip: {config.supoclip_url} ({len(new) - len(posted)} to upload; "
            f"{len(posted)} already on the channel; {len(shorts) - len(new)} uploaded or skipped before; "
            f"{len(tiktok)} for TikTok ({limit // 60}:{limit % 60:02d} or longer); {len(clips)} in all).")
    log(f"   Privacy: {config.privacy}. Short videos publish at: {', '.join(config.publish_times) or 'no schedule'}.")
    if config.long_publish_time:
        log(f"   Long videos (LongCut) publish at {config.long_publish_time}, one every {config.long_every_days} day(s).")
    return 0


def _record(state: State, key: str, video_id: str) -> None:
    name = "supoclip_uploaded" if key.startswith("supoclip/") else "longcut_uploaded"
    done = dict(state.values.get(name, {}))
    done[key] = video_id
    state.set(name, done)


def channel_index(config: Config, log) -> tuple["youtube.YouTube | None", "youtube.ChannelIndex | None"]:
    """Connects to YouTube and lists what is already on the channel (to skip videos posted before)."""
    secret = youtube.find_client_secret(config.root, config.client_secret)
    if not secret or not _token_file(config).exists():
        return None, None
    try:
        yt = youtube.YouTube(secret, _token_file(config))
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
                max_seconds=config.shorts_max_seconds)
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
        log(f"Dry run: nothing was uploaded ({len(items)} video(s) waiting).")
        return 0
    if yt is None:
        secret = _client_secret(config, log)
        if not secret:
            return 1
        try:
            yt = youtube.YouTube(secret, _token_file(config))
        except Exception as error:
            log(f"YouTube problem: {error}")
            return 1

    def remember(moment: datetime) -> None:
        pass  # saved per kind (short or long) in uploaded() below

    def uploaded(item: youtube.Item, video_id: str) -> None:
        if item.publish_at:
            name = "last_long_slot" if is_long(item.video) else "last_slot"
            saved = state.get(name)
            if not saved or item.publish_at > datetime.fromisoformat(saved):
                state.set(name, item.publish_at.isoformat())
        if item.key:
            _record(state, item.key, video_id)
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


def cmd_tiktok_upload(config: Config, log, dry_run: bool) -> int:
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
            state.values.get("tiktok_uploaded", {}), log=log, min_seconds=config.shorts_max_seconds)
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
        try:
            publish_id = tk.post(video, text, privacy, creator, draft=draft, log=log)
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
    yt = youtube.YouTube(secret, _token_file(config))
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yt-uploader", description="Uploads videos to your YouTube channel.")
    parser.add_argument("command", nargs="?", default="upload", choices=["login", "check", "upload", "skip-existing",
                                 "tiktok-login", "tiktok-check", "tiktok-upload", "captions"])
    parser.add_argument("path", nargs="?", help="video file or folder (for 'upload'), or a YouTube video id (for 'captions')")
    parser.add_argument("--dry-run", action="store_true", help="only for 'upload': show what would happen")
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
        return cmd_tiktok_upload(config, log, args.dry_run)
    if args.command == "captions":
        return cmd_captions(config, log, args.path)
    if args.command == "skip-existing":
        return cmd_skip_existing(config, log)
    return cmd_upload(config, log, args.path, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
