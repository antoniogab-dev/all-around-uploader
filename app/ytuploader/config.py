"""Settings, read from a simple `.env` file next to the program (KEY=value per line)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def parse_env_file(path: Path) -> dict[str, str]:
    """Reads KEY=value lines. Ignores blank lines and lines starting with #."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _int(value: str, default: int) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _list(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


@dataclass
class Config:
    root: Path = field(default_factory=Path)
    client_secret: str = ""
    upload_folder: Path = field(default_factory=lambda: Path("upload"))
    privacy: str = "private"
    publish_times: list[str] = field(default_factory=list)
    category: str = "27"
    tags: list[str] = field(default_factory=list)
    made_for_kids: bool = False
    caption_language: str = "pt-BR"
    channel_id: str = ""
    caption_name: str = ""
    long_publish_time: str = ""
    long_every_days: int = 3
    longcut_folder: Path | None = None
    caps_words: int = 2
    skip_posted: bool = True
    shorts_max_seconds: int = 90
    min_score: int = 0
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_mode: str = "direct"
    tiktok_privacy: str = "PUBLIC_TO_EVERYONE"
    tiktok_times: list[str] = field(default_factory=list)
    tiktok_per_run: int = 1
    supoclip_url: str = ""
    supoclip_api_key: str = ""
    ig_access_token: str = ""
    ig_user_id: str = ""
    ig_hosting: str = "cloudflared"
    ig_share_to_feed: bool = True
    ig_caption_as_comment: bool = True
    ig_plain_mentions: bool = True
    yt2insta_db: str = ""
    playlists_on: bool = True
    playlist_people: str = ""
    playlist_title: str = "Cortes de {person}"
    playlist_privacy: str = "public"
    env_path: Path | None = None
    data_dir: Path = field(default_factory=lambda: Path("data"))

    @property
    def instagram_on(self) -> bool:
        return bool(self.ig_access_token)

    @classmethod
    def load(cls, env_path: Path) -> "Config":
        values = parse_env_file(env_path)
        root = env_path.parent

        def get(key: str, default: str = "") -> str:
            return os.environ.get(key) or values.get(key) or default

        return cls(
            root=root,
            client_secret=get("CLIENT_SECRET").strip(),
            upload_folder=Path(get("UPLOAD_FOLDER") or str(root / "upload")),
            privacy=get("PRIVACY", "private").strip().lower(),
            publish_times=_list(get("PUBLISH_TIMES")),
            category=get("CATEGORY", "27").strip(),
            tags=_list(get("TAGS")),
            made_for_kids=_bool(get("MADE_FOR_KIDS"), False),
            caption_language=get("CAPTION_LANGUAGE", "pt-BR").strip(),
            channel_id=get("CHANNEL_ID", "").strip(),
            caption_name=get("CAPTION_NAME").strip(),
            long_publish_time=get("LONG_PUBLISH_TIME").strip(),
            long_every_days=max(1, _int(get("LONG_EVERY_DAYS"), 3)),
            longcut_folder=Path(get("LONGCUT_FOLDER")) if get("LONGCUT_FOLDER").strip() else None,
            caps_words=_int(get("CAPS_WORDS"), 2),
            skip_posted=_bool(get("SKIP_ALREADY_POSTED"), True),
            shorts_max_seconds=_int(get("SHORTS_MAX_SECONDS"), 90),
            min_score=_int(get("MIN_SCORE"), 0),
            tiktok_client_key=get("TIKTOK_CLIENT_KEY").strip(),
            tiktok_client_secret=get("TIKTOK_CLIENT_SECRET").strip(),
            tiktok_mode=get("TIKTOK_MODE", "direct").strip().lower(),
            tiktok_privacy=get("TIKTOK_PRIVACY", "PUBLIC_TO_EVERYONE").strip().upper(),
            tiktok_times=[t.strip() for t in get("TIKTOK_TIMES", "10:30,17:30").split(",") if t.strip()],
            tiktok_per_run=_int(get("TIKTOK_PER_RUN"), 1),
            supoclip_url=get("SUPOCLIP_URL").strip(),
            supoclip_api_key=get("SUPOCLIP_API_KEY").strip(),
            ig_access_token=get("IG_ACCESS_TOKEN").strip(),
            ig_user_id=get("IG_USER_ID").strip(),
            ig_hosting=get("IG_HOSTING", "cloudflared").strip().lower(),
            ig_share_to_feed=_bool(get("IG_SHARE_TO_FEED"), True),
            ig_caption_as_comment=_bool(get("IG_CAPTION_AS_COMMENT"), True),
            ig_plain_mentions=_bool(get("IG_PLAIN_MENTIONS"), True),
            yt2insta_db=get("YT2INSTA_DB").strip(),
            playlists_on=_bool(get("PLAYLISTS"), True),
            playlist_people=get("PLAYLIST_PEOPLE"),
            playlist_title=get("PLAYLIST_TITLE", "Cortes de {person}").strip(),
            playlist_privacy=get("PLAYLIST_PRIVACY", "public").strip().lower(),
            env_path=env_path,
            data_dir=Path(get("DATA_DIR") or str(root / "data")),
        )


def update_env_file(path: Path, key: str, value: str) -> None:
    """Sets one key in the .env file, keeping every other line as it was."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    for i, raw in enumerate(lines):
        if raw.strip().startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
