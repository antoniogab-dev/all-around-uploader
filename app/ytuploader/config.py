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
    caption_name: str = ""
    long_publish_time: str = ""
    long_every_days: int = 3
    longcut_folder: Path | None = None
    caps_words: int = 2
    skip_posted: bool = True
    shorts_max_seconds: int = 90
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_mode: str = "direct"
    tiktok_privacy: str = "PUBLIC_TO_EVERYONE"
    supoclip_url: str = ""
    supoclip_api_key: str = ""
    data_dir: Path = field(default_factory=lambda: Path("data"))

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
            caption_name=get("CAPTION_NAME").strip(),
            long_publish_time=get("LONG_PUBLISH_TIME").strip(),
            long_every_days=max(1, _int(get("LONG_EVERY_DAYS"), 3)),
            longcut_folder=Path(get("LONGCUT_FOLDER")) if get("LONGCUT_FOLDER").strip() else None,
            caps_words=_int(get("CAPS_WORDS"), 2),
            skip_posted=_bool(get("SKIP_ALREADY_POSTED"), True),
            shorts_max_seconds=_int(get("SHORTS_MAX_SECONDS"), 90),
            tiktok_client_key=get("TIKTOK_CLIENT_KEY").strip(),
            tiktok_client_secret=get("TIKTOK_CLIENT_SECRET").strip(),
            tiktok_mode=get("TIKTOK_MODE", "direct").strip().lower(),
            tiktok_privacy=get("TIKTOK_PRIVACY", "PUBLIC_TO_EVERYONE").strip().upper(),
            supoclip_url=get("SUPOCLIP_URL").strip(),
            supoclip_api_key=get("SUPOCLIP_API_KEY").strip(),
            data_dir=Path(get("DATA_DIR") or str(root / "data")),
        )
