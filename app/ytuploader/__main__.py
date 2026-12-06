"""Command line:

    python -m ytuploader login               connects your YouTube channel (once)
    python -m ytuploader check               tests the connection
    python -m ytuploader upload [FILE|DIR]   uploads the videos in the upload folder (or the one given)
    python -m ytuploader upload --dry-run    only shows what would be uploaded
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import youtube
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
    folder = config.upload_folder
    count = len(youtube.find_videos(folder)) if folder.exists() else 0
    log(f"   Upload folder: {folder} ({count} video(s) waiting).")
    log(f"   Privacy: {config.privacy}. Publishing times: {', '.join(config.publish_times) or 'none'}.")
    return 0


def cmd_upload(config: Config, log, target: str | None, dry_run: bool) -> int:
    if config.privacy not in youtube.PRIVACY:
        log("PRIVACY must be private, unlisted or public.")
        return 1
    folder = Path(target) if target else config.upload_folder
    if not folder.exists():
        if target:
            log(f"Not found: {folder}")
            return 1
        folder.mkdir(parents=True, exist_ok=True)
        log(f"Created the upload folder: {folder}. Put your videos there and run upload again.")
        return 0
    videos = youtube.find_videos(folder)
    if not videos:
        log(f"No videos in {folder}.")
        return 0
    settings = youtube.UploadSettings(
        privacy=config.privacy, publish_times=config.publish_times, category=config.category,
        made_for_kids=config.made_for_kids, default_tags=config.tags)
    state = State(config.data_dir / "state.json")
    last = state.get("last_slot")
    try:
        items = youtube.plan(videos, settings, datetime.fromisoformat(last) if last else None)
    except Exception as error:
        log(f"Problem reading the video details: {error}")
        return 1
    if dry_run:
        for item in items:
            when = f"public on {item.publish_at:%d/%m/%Y %H:%M}" if item.publish_at else (item.privacy or settings.privacy)
            thumb = f", thumbnail {item.thumbnail.name}" if item.thumbnail else ""
            log(f"{item.video.name}: '{item.title}' ({when}{thumb}), {len(item.description)} chars of description, "
                f"tags: {', '.join(item.tags) or '-'}")
        log("Dry run: nothing was uploaded.")
        return 0
    secret = _client_secret(config, log)
    if not secret:
        return 1
    try:
        yt = youtube.YouTube(secret, _token_file(config))
    except Exception as error:
        log(f"YouTube problem: {error}")
        return 1
    done_dir = (folder if folder.is_dir() else folder.parent) / "done"

    def remember(moment: datetime) -> None:
        saved = state.get("last_slot")
        if not saved or moment > datetime.fromisoformat(saved):
            state.set("last_slot", moment.isoformat())

    ok = youtube.run_uploads(yt, items, settings, done_dir, remember, log=log)
    log(f"{ok} of {len(items)} video(s) uploaded. Uploaded files were moved to {done_dir}.")
    return 0 if ok == len(items) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yt-uploader", description="Uploads videos to your YouTube channel.")
    parser.add_argument("command", nargs="?", default="upload", choices=["login", "check", "upload"])
    parser.add_argument("path", nargs="?", help="video file or folder (only for 'upload')")
    parser.add_argument("--dry-run", action="store_true", help="only for 'upload': show what would happen")
    parser.add_argument("--env", default=str(ROOT / ".env"), help="settings file")
    args = parser.parse_args(argv)

    config = Config.load(Path(args.env))
    log = make_logger(config.data_dir)
    if args.command == "login":
        return cmd_login(config, log)
    if args.command == "check":
        return cmd_check(config, log)
    return cmd_upload(config, log, args.path, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
