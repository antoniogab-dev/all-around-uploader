"""Uploads videos to YouTube with the official YouTube Data API v3.

No Google libraries: plain httpx, so it can move into CutForge later. Part of yt-uploader.
Sign-in is the "desktop app" OAuth flow: the browser opens, you allow access once,
and the refresh token is kept in data/youtube_token.json (never commit it).
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

Log = Callable[[str], None]

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # needed by captions.insert
]
CAPTION_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
CAPTION_EXTENSIONS = [".srt", ".vtt"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KB
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png"]
PRIVACY = {"private", "unlisted", "public"}
THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024


class YouTubeError(RuntimeError):
    pass


class WrongChannel(YouTubeError):
    """The sign-in belongs to a different channel than CHANNEL_ID in .env."""


def find_client_secret(folder: Path, configured: str = "") -> Path | None:
    """The JSON downloaded from Google Cloud (Credentials -> OAuth client ID -> Desktop app)."""
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            path = folder / path
        return path if path.exists() else None
    found = sorted(folder.glob("client_secret*.json"))
    return found[0] if found else None


def read_client(path: Path) -> tuple[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    section = data.get("installed") or data.get("web")
    if not section:
        raise YouTubeError(f"{path.name} is not an OAuth client file. Download it again from Google Cloud "
                           "(Credentials -> OAuth client ID -> Desktop app).")
    if "installed" not in data:
        raise YouTubeError("This OAuth client is of type 'Web application'. Create one of type 'Desktop app'.")
    return section["client_id"], section["client_secret"]


# -- sign in ---------------------------------------------------------------------------
def _wait_for_code(port_holder: list[int], state: str, timeout: float) -> str:
    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            query = parse_qs(urlparse(self.path).query)
            if "code" not in query and "error" not in query:
                self.send_response(404)
                self.end_headers()
                return
            if query.get("state", [""])[0] != state:
                result["error"] = "state did not match (try again)"
            elif "error" in query:
                result["error"] = query["error"][0]
            else:
                result["code"] = query["code"][0]
            ok = "code" in result
            body = ("<h2>yt-uploader: YouTube connected. You can close this tab.</h2>" if ok else
                    f"<h2>yt-uploader: sign-in failed ({result.get('error')}). Close this tab and try again.</h2>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port_holder.append(server.server_address[1])
    server.timeout = 1
    deadline = time.time() + timeout
    while not result and time.time() < deadline:
        server.handle_request()
    server.server_close()
    if "code" not in result:
        raise YouTubeError(f"Sign-in did not finish: {result.get('error', 'timed out')}")
    return result["code"]


def login(client_file: Path, token_file: Path, log: Log = print, open_browser: bool = True,
          timeout: float = 300, client: httpx.Client | None = None) -> dict:
    """Opens Google's sign-in page and saves the refresh token. Run once."""
    client_id, client_secret = read_client(client_file)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)

    port: list[int] = []
    codes: list[str] = []
    errors: list[Exception] = []

    def serve():
        try:
            codes.append(_wait_for_code(port, state, timeout))
        except Exception as error:  # reported below
            errors.append(error)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    while not port and thread.is_alive():
        time.sleep(0.05)
    redirect_uri = f"http://127.0.0.1:{port[0]}"
    url = AUTH_URL + "?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    log("Opening Google sign-in in your browser. Choose the account of your YouTube channel.")
    log("If you see 'Google hasn't verified this app', click Advanced -> Go to ... (unsafe). It is your own app.")
    log(f"If the browser does not open, copy this link into it:\n{url}")
    if open_browser:
        webbrowser.open(url)
    thread.join(timeout + 5)
    if errors or not codes:
        raise errors[0] if errors else YouTubeError("Sign-in timed out.")

    http = client or httpx.Client(timeout=60)
    response = http.post(TOKEN_URL, data={
        "code": codes[0], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier,
    })
    data = response.json()
    if response.status_code != 200 or "refresh_token" not in data:
        raise YouTubeError(f"Google did not give a token: {data}")
    token = {
        "refresh_token": data["refresh_token"],
        "access_token": data["access_token"],
        "expires_at": time.time() + int(data.get("expires_in", 3600)),
        "scope": data.get("scope", ""),
    }
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(json.dumps(token, indent=2), encoding="utf-8")
    return token


# -- API client ------------------------------------------------------------------------
class YouTube:
    def __init__(self, client_file: Path, token_file: Path, client: httpx.Client | None = None,
                 channel_id: str = ""):
        self.channel_id = channel_id.strip()  # when set, nothing is done on any other channel
        self._channel_checked = False
        self.client_id, self.client_secret = read_client(client_file)
        self.token_file = token_file
        if not token_file.exists():
            raise YouTubeError("YouTube is not connected yet. Run login.bat first.")
        self.token = json.loads(token_file.read_text(encoding="utf-8"))
        self.http = client or httpx.Client(timeout=httpx.Timeout(60, write=300))

    def access_token(self) -> str:
        if self.token.get("access_token") and self.token.get("expires_at", 0) > time.time() + 60:
            return self.token["access_token"]
        response = self.http.post(TOKEN_URL, data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.token["refresh_token"], "grant_type": "refresh_token",
        })
        data = response.json()
        if response.status_code != 200:
            if data.get("error") == "invalid_grant":
                raise YouTubeError("The YouTube sign-in expired or was removed. Run login.bat again. "
                                   "(Tip: in Google Cloud, set the OAuth app to 'In production', otherwise "
                                   "Google ends the sign-in after 7 days.)")
            raise YouTubeError(f"Could not renew the YouTube sign-in: {data}")
        self.token["access_token"] = data["access_token"]
        self.token["expires_at"] = time.time() + int(data.get("expires_in", 3600))
        self.token_file.write_text(json.dumps(self.token, indent=2), encoding="utf-8")
        return self.token["access_token"]

    def _headers(self, **extra: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.access_token()}", **extra}
        if self.channel_id and not self._channel_checked:
            self._channel_checked = True  # first, so my_channel() below can call _headers
            channel = self.my_channel()
            if channel["id"] != self.channel_id:
                self._channel_checked = False
                raise WrongChannel(
                    f"This sign-in is for the channel '{channel['snippet']['title']}' ({channel['id']}), but the "
                    f"program is locked to {self.channel_id} (CHANNEL_ID in .env). Nothing was done. "
                    "Run login.bat again and pick the right channel.")
        return headers

    @staticmethod
    def _error(response: httpx.Response) -> YouTubeError:
        try:
            error = response.json().get("error", {})
            reason = (error.get("errors") or [{}])[0].get("reason", "")
            message = error.get("message", response.text)
        except ValueError:
            reason, message = "", response.text
        hints = {
            "quotaExceeded": " (daily YouTube API limit reached; it resets at midnight Pacific time)",
            "uploadLimitExceeded": " (YouTube's daily upload limit for this channel was reached)",
        }
        return YouTubeError(f"YouTube said {response.status_code} {reason}: {message}{hints.get(reason, '')}")

    def my_channel(self) -> dict:
        response = self.http.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                                 headers=self._headers())
        if response.status_code != 200:
            raise self._error(response)
        items = response.json().get("items") or []
        if not items:
            raise YouTubeError("This Google account has no YouTube channel.")
        return items[0]

    def _api(self, path: str, **params) -> dict:
        response = self.http.get(f"{API}/{path}", params=params, headers=self._headers())
        if response.status_code != 200:
            raise self._error(response)
        return response.json()

    def channel_videos(self) -> list[dict]:
        """Every video on the channel (any privacy): [{"id", "title", "seconds"}]. About 1 quota unit per 50."""
        channel = (self._api("channels", part="contentDetails", mine="true").get("items") or [{}])[0]
        uploads = ((channel.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not uploads:
            return []
        ids: list[str] = []
        titles: dict[str, str] = {}
        token = ""
        while True:
            params = {"part": "snippet", "playlistId": uploads, "maxResults": 50}
            if token:
                params["pageToken"] = token
            page = self._api("playlistItems", **params)
            for entry in page.get("items") or []:
                snippet = entry.get("snippet") or {}
                video_id = (snippet.get("resourceId") or {}).get("videoId")
                if video_id:
                    ids.append(video_id)
                    titles[video_id] = snippet.get("title", "")
            token = page.get("nextPageToken") or ""
            if not token:
                break
        seconds: dict[str, float] = {}
        publish: dict[str, str] = {}
        privacy: dict[str, str] = {}
        for start in range(0, len(ids), 50):
            page = self._api("videos", part="contentDetails,status", id=",".join(ids[start:start + 50]))
            for entry in page.get("items") or []:
                seconds[entry["id"]] = iso_seconds((entry.get("contentDetails") or {}).get("duration", ""))
                publish[entry["id"]] = (entry.get("status") or {}).get("publishAt", "")
                privacy[entry["id"]] = (entry.get("status") or {}).get("privacyStatus", "")
        return [{"id": i, "title": titles[i], "seconds": seconds.get(i), "publish_at": publish.get(i, ""),
                 "privacy": privacy.get(i, "")} for i in ids]

    def upload(self, video: Path, body: dict, log: Log = print) -> str:
        """Resumable upload. Returns the new video id."""
        size = video.stat().st_size
        mime = mimetypes.guess_type(video.name)[0] or "video/*"
        response = self.http.post(
            f"{UPLOAD_API}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
            headers=self._headers(**{"Content-Type": "application/json; charset=UTF-8",
                                     "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime}),
            content=json.dumps(body).encode("utf-8"))
        if response.status_code != 200:
            raise self._error(response)
        session = response.headers["Location"]

        sent = 0
        failures = 0
        last_percent = -1
        with video.open("rb") as f:
            while True:
                f.seek(sent)
                chunk = f.read(CHUNK)
                end = sent + len(chunk) - 1
                try:
                    response = self.http.put(session, content=chunk, headers=self._headers(**{
                        "Content-Length": str(len(chunk)), "Content-Range": f"bytes {sent}-{end}/{size}"}))
                except httpx.TransportError as error:
                    failures += 1
                    if failures > 5:
                        raise YouTubeError(f"Upload kept failing: {error}")
                    time.sleep(2 ** failures)
                    sent = self._ask_progress(session, size)
                    continue
                if response.status_code in (200, 201):
                    log("   upload 100%")
                    return response.json()["id"]
                if response.status_code == 308:
                    received = response.headers.get("Range")
                    sent = int(received.split("-")[1]) + 1 if received else 0
                    failures = 0
                    percent = sent * 100 // size
                    if percent // 10 != last_percent // 10:
                        log(f"   upload {percent}%")
                        last_percent = percent
                    continue
                if response.status_code >= 500:
                    failures += 1
                    if failures > 5:
                        raise self._error(response)
                    time.sleep(2 ** failures)
                    sent = self._ask_progress(session, size)
                    continue
                raise self._error(response)

    def _ask_progress(self, session: str, size: int) -> int:
        response = self.http.put(session, headers=self._headers(**{
            "Content-Length": "0", "Content-Range": f"bytes */{size}"}))
        received = response.headers.get("Range")
        return int(received.split("-")[1]) + 1 if received else 0

    def can_upload_captions(self) -> bool:
        """Sign-ins made before captions were added lack the youtube.force-ssl permission."""
        scope = self.token.get("scope", "")
        return not scope or CAPTION_SCOPE in scope.split()

    def insert_captions(self, video_id: str, file: Path, language: str, name: str = "") -> str:
        """captions.insert: adds a subtitle track (.srt/.vtt) to the video. Returns the caption id."""
        boundary = "ytuploader" + secrets.token_hex(8)
        meta = {"snippet": {"videoId": video_id, "language": language, "name": name, "isDraft": False}}
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode("utf-8")
        body += file.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
        response = self.http.post(f"{UPLOAD_API}/captions", params={"uploadType": "multipart", "part": "snippet"},
                                  headers=self._headers(**{"Content-Type": f"multipart/related; boundary={boundary}"}),
                                  content=body)
        if response.status_code == 403 and "insufficient" in response.text.lower():
            raise YouTubeError("The YouTube sign-in has no permission for subtitles yet. Run login.bat again.")
        if response.status_code != 200:
            raise self._error(response)
        return response.json().get("id", "")

    def ensure_language(self, video_id: str, language: str) -> bool:
        """videos.update: sets the video's language (title/description and audio) when it has none,
        keeping the rest of the snippet. Returns True when it changed something. 51 quota units."""
        items = self._api("videos", part="snippet", id=video_id).get("items") or []
        if not items:
            raise YouTubeError(f"Video {video_id} not found on the channel.")
        snippet = items[0]["snippet"]
        if snippet.get("defaultLanguage") and snippet.get("defaultAudioLanguage"):
            return False
        body = {"id": video_id, "snippet": {
            key: snippet[key] for key in ("title", "description", "tags", "categoryId") if key in snippet}}
        body["snippet"]["defaultLanguage"] = snippet.get("defaultLanguage") or language
        body["snippet"]["defaultAudioLanguage"] = snippet.get("defaultAudioLanguage") or language
        response = self.http.put(f"{API}/videos", params={"part": "snippet"}, json=body, headers=self._headers())
        if response.status_code != 200:
            raise self._error(response)
        return True

    def videos_info(self, ids: list[str]) -> dict[str, dict]:
        """{id: {"title", "description", "privacyStatus", "publishAt"}} for videos of the channel."""
        found: dict[str, dict] = {}
        for start in range(0, len(ids), 50):
            data = self._api("videos", part="snippet,status", id=",".join(ids[start:start + 50]))
            for item in data.get("items") or []:
                snippet, status = item.get("snippet", {}), item.get("status", {})
                found[item["id"]] = {"title": snippet.get("title", ""), "description": snippet.get("description", ""),
                                     "privacyStatus": status.get("privacyStatus", ""),
                                     "publishAt": status.get("publishAt", "")}
        return found

    def list_captions(self, video_id: str) -> list[dict]:
        """captions.list: the video's subtitle tracks (snippet: language, name, status, isDraft,
        trackKind, failureReason). Costs 50 quota units."""
        return [item.get("snippet", {}) | {"id": item.get("id", "")}
                for item in self._api("captions", part="snippet", videoId=video_id).get("items") or []]

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        mime = mimetypes.guess_type(image.name)[0] or "image/jpeg"
        response = self.http.post(f"{UPLOAD_API}/thumbnails/set", params={"videoId": video_id},
                                  headers=self._headers(**{"Content-Type": mime}), content=image.read_bytes())
        if response.status_code == 403:
            raise YouTubeError(f"{self._error(response)} (custom thumbnails need a verified channel: "
                               "YouTube Studio -> Settings -> Channel -> Feature eligibility)")
        if response.status_code != 200:
            raise self._error(response)


# -- what to upload --------------------------------------------------------------------
@dataclass
class Item:
    video: Path
    title: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    thumbnail: Path | None = None
    captions: Path | None = None
    privacy: str = ""
    publish_at: datetime | None = None
    key: str = ""  # how the state file remembers this video (only for videos that are not moved)
    move_when_done: bool = True
    auto_slot: bool = False  # publish time given by the schedule (not by the .txt)

    def body(self, privacy: str, category: str, made_for_kids: bool, language: str = "") -> dict:
        status: dict = {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids}
        if self.publish_at:
            status["privacyStatus"] = "private"  # YouTube requires private for scheduled videos
            status["publishAt"] = self.publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        snippet = {"title": self.title, "description": self.description, "tags": self.tags, "categoryId": category}
        if language:  # Studio only takes subtitles once the video has a language
            snippet["defaultLanguage"] = snippet["defaultAudioLanguage"] = language
        return {"snippet": snippet, "status": status}


def clean_title(text: str) -> str:
    text = " ".join(text.replace("<", "").replace(">", "").split())
    return text[:100] or "Untitled"


def clean_description(text: str) -> str:
    return text.replace("<", "").replace(">", "")[:5000]


def parse_when(text: str) -> datetime:
    """'2026-12-24 18:00' (your PC's time) or ISO with timezone."""
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return value if value.tzinfo else value.astimezone()


def hashtags(text: str) -> list[str]:
    return [tag for tag in re.findall(r"(?<![\w&])#(\w+)", text)]


def _merge(first: list[str], second: list[str]) -> list[str]:
    seen, merged = set(), []
    for tag in first + second:
        if tag.lower() not in seen:
            seen.add(tag.lower())
            merged.append(tag)
    return merged


def _read_txt(item: Item, text: str) -> bool:
    """Fills title/description from a .txt. Returns True when it had its own 'tags:' line.

    Two layouts are understood:
    - LongCut/CutForge: a line 'TITLE', the title, then a line 'DESCRIPTION' and the description.
    - Simple: first line = title, the rest = description.
    Both may end with 'tags: a, b'  'publish: 2026-12-24 18:00'  'privacy: public' lines.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].strip().upper() == "TITLE":
        lines.pop(0)
        title_lines = []
        while lines and lines[0].strip().upper() != "DESCRIPTION":
            title_lines.append(lines.pop(0).strip())
        if lines:
            lines.pop(0)  # the DESCRIPTION line
        title = " ".join(t for t in title_lines if t)
        if title:
            item.title = clean_title(title)
    elif lines:
        item.title = clean_title(lines.pop(0))
    explicit_tags = False
    while lines:
        last = lines[-1].strip()
        key, _, value = last.partition(":")
        key = key.strip().lower()
        if not last:
            lines.pop()
        elif key == "tags" and value:
            item.tags = [t.strip() for t in value.split(",") if t.strip()]
            explicit_tags = True
            lines.pop()
        elif key in {"publish", "publish_at"} and value:
            item.publish_at = parse_when(value)
            lines.pop()
        elif key == "privacy" and value:
            item.privacy = value.strip().lower()
            lines.pop()
        else:
            break
    while lines and not lines[0].strip():
        lines.pop(0)
    item.description = clean_description("\n".join(lines).strip())
    return explicit_tags


def read_item(video: Path, default_tags: list[str]) -> Item:
    """Reads optional files next to the video, with the same name:
    - name.txt : title and description (see _read_txt). Hashtags in it become tags.
    - name.json: {"title", "description", "tags", "publish_at", "privacy"}
    - name.jpg / .png: thumbnail
    """
    item = Item(video=video, title=clean_title(video.stem.replace("_", " ")), tags=list(default_tags))
    meta_json = video.with_suffix(".json")
    meta_txt = video.with_suffix(".txt")
    if meta_json.exists():
        data = json.loads(meta_json.read_text(encoding="utf-8-sig"))
        item.title = clean_title(data.get("title") or item.title)
        item.description = clean_description(data.get("description") or "")
        tags = data.get("tags")
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        item.tags = [t for t in (tags or item.tags) if t]
        if data.get("publish_at"):
            item.publish_at = parse_when(data["publish_at"])
        item.privacy = (data.get("privacy") or "").lower()
    elif meta_txt.exists():
        explicit_tags = _read_txt(item, meta_txt.read_text(encoding="utf-8-sig"))
        if not explicit_tags:
            item.tags = _merge(item.tags, hashtags(item.description))
    for ext in IMAGE_EXTENSIONS:
        for candidate in (video.with_suffix(ext), video.with_suffix(ext.upper())):
            if candidate.exists() and candidate.stat().st_size <= THUMBNAIL_MAX_BYTES:
                item.thumbnail = candidate
                break
        if item.thumbnail:
            break
    for ext in CAPTION_EXTENSIONS:
        if video.with_suffix(ext).exists():
            item.captions = video.with_suffix(ext)
            break
    if item.privacy and item.privacy not in PRIVACY:
        raise YouTubeError(f"{video.name}: privacy must be private, unlisted or public (got '{item.privacy}').")
    # YouTube allows 500 characters of tags in total
    kept, total = [], 0
    for tag in item.tags:
        cost = len(tag) + (2 if " " in tag else 0) + 1
        if total + cost > 500:
            break
        kept.append(tag)
        total += cost
    item.tags = kept
    return item


def find_videos(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted((p for p in path.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS),
                  key=lambda p: p.name.lower())


def next_slots(times: list[str], after: datetime, count: int) -> list[datetime]:
    """Daily publishing times like ['12:00', '18:00'] -> the next `count` free moments after `after`."""
    parsed = sorted({tuple(int(x) for x in t.strip().split(":")) for t in times if t.strip()})
    if not parsed:
        return []
    after = after.astimezone()
    slots: list[datetime] = []
    day = after.date()
    while len(slots) < count:
        for hour, minute in parsed:
            moment = datetime(day.year, day.month, day.day, hour, minute).astimezone()
            if moment > after:
                slots.append(moment)
                if len(slots) == count:
                    break
        day += timedelta(days=1)
    return slots


# -- the whole job ---------------------------------------------------------------------
@dataclass
class UploadSettings:
    privacy: str = "private"
    publish_times: list[str] = field(default_factory=list)
    category: str = "27"  # Education
    made_for_kids: bool = False
    default_tags: list[str] = field(default_factory=list)
    caps_words: int = 2
    caption_language: str = "pt-BR"
    caption_name: str = ""
    long_time: str = ""          # e.g. "20:00": publishing time of long videos (LongCut)
    long_every_days: int = 3     # one long video every N days


def long_slots(time_text: str, every_days: int, after: datetime, last_long: datetime | None,
               count: int) -> list[datetime]:
    """One slot every `every_days` days at `time_text`, after `after` and at least `every_days`
    days after the last long video already scheduled."""
    hour, minute = (int(x) for x in time_text.strip().split(":"))
    every = timedelta(days=max(1, every_days))
    after = after.astimezone()
    if last_long:
        last = last_long.astimezone()
        first_day = (last + every).date()
    else:
        first_day = after.date()
    moment = datetime(first_day.year, first_day.month, first_day.day, hour, minute).astimezone()
    while moment <= after:
        moment += timedelta(days=1) if not last_long else every
    slots = []
    for _ in range(count):
        slots.append(moment)
        moment = (moment + every).replace(hour=hour, minute=minute)
    return slots


def generation(video: Path) -> str:
    """Which generation (source video) a cut belongs to: LongCut out/<slug>, SupoClip's task folder,
    or the folder the file is in."""
    return str(video.parent)


def interleave(items: list[Item]) -> list[Item]:
    """One cut from generation 1, then one from 2, 3, ..., then the second cut of each, and so on.
    Generations keep the order they were found in; cuts keep their order inside a generation."""
    groups: dict[str, list[Item]] = {}
    for item in items:
        groups.setdefault(generation(item.video), []).append(item)
    queues = list(groups.values())
    mixed = []
    for round_ in range(max((len(q) for q in queues), default=0)):
        mixed += [q[round_] for q in queues if round_ < len(q)]
    return mixed


def plan(videos: list[Path], settings: UploadSettings, last_slot: datetime | None,
         now: datetime | None = None, is_long: Callable[[Path], bool] | None = None,
         last_long: datetime | None = None) -> list[Item]:
    """Reads every video's details and gives a publish time to those without one.
    Long videos (is_long) follow their own schedule (long_time every long_every_days days).
    The cuts of different generations are interleaved (see interleave)."""
    items = [read_item(v, settings.default_tags) for v in videos]
    for item in items:
        item.title = clean_title(emphasize(item.title, settings.caps_words))
        item.auto_slot = not item.publish_at
    return schedule(items, settings, last_slot, now, is_long, last_long)


def schedule(items: list[Item], settings: UploadSettings, last_slot: datetime | None,
             now: datetime | None = None, is_long: Callable[[Path], bool] | None = None,
             last_long: datetime | None = None) -> list[Item]:
    """(Re)gives the schedule's publish times, in interleaved order. Returns the items in upload order."""
    now = now or datetime.now().astimezone()
    for item in items:
        if item.auto_slot:
            item.publish_at = None
    waiting = [i for i in items if i.auto_slot]
    longs = interleave([i for i in waiting if is_long and is_long(i.video)]) if settings.long_time else []
    shorts = interleave([i for i in waiting if i not in longs])
    soon = now + timedelta(minutes=16)  # YouTube needs the time a bit ahead: never pick a slot closer than this
    if settings.publish_times and shorts:
        start = max(soon, last_slot) if last_slot else soon
        for item, slot in zip(shorts, next_slots(settings.publish_times, start, len(shorts))):
            item.publish_at = slot
    if longs:
        for item, slot in zip(longs, long_slots(settings.long_time, settings.long_every_days, soon, last_long, len(longs))):
            item.publish_at = slot
    for item in items:
        if item.publish_at and item.publish_at <= now + timedelta(minutes=15):
            item.publish_at = None  # YouTube refuses times in the past; publish with the normal privacy
    # Upload order: each schedule in time order (so a stop leaves no gap), long and short videos alternating,
    # so the long ones don't wait behind days of Shorts.
    by_time = sorted((i for i in items if i.publish_at), key=lambda i: i.publish_at)
    timed_longs = [i for i in by_time if i in longs]
    timed_others = [i for i in by_time if i not in longs]
    timed = []
    for n in range(max(len(timed_longs), len(timed_others))):
        timed += [q[n] for q in (timed_others, timed_longs) if n < len(q)]
    rest = [i for i in items if not i.auto_slot and not i.publish_at]
    rest += [i for i in shorts + longs if not i.publish_at]
    return timed + rest


def move_done(item: Item, done_dir: Path) -> None:
    done_dir.mkdir(parents=True, exist_ok=True)
    for path in [item.video, item.video.with_suffix(".txt"), item.video.with_suffix(".json"), item.thumbnail,
                 item.captions]:
        if path and path.exists():
            target = done_dir / path.name
            if target.exists():
                target = done_dir / f"{path.stem}-{int(time.time())}{path.suffix}"
            path.replace(target)


def run_uploads(yt: "YouTube", items: list[Item], settings: UploadSettings, done_dir: Path | None,
                remember_slot: Callable[[datetime], None], log: Log = print,
                on_uploaded: Callable[[Item, str], None] | None = None) -> int:
    """Uploads each item. Returns how many worked. Stops at the daily limit."""
    ok = 0
    for number, item in enumerate(items, 1):
        privacy = item.privacy or settings.privacy
        when = f", goes public {item.publish_at:%d/%m %H:%M}" if item.publish_at else f", {privacy}"
        log(f"[{number}/{len(items)}] {item.video.name} -> '{item.title}'{when}")
        try:
            video_id = yt.upload(item.video, item.body(privacy, settings.category, settings.made_for_kids,
                                                             settings.caption_language), log=log)
        except YouTubeError as error:
            log(f"   FAILED: {error}")
            if "quota" in str(error).lower() or "uploadLimitExceeded" in str(error):
                log("   Stopping here. The rest will go next time.")
                break
            continue
        log(f"   Done: https://youtu.be/{video_id}  (Studio: https://studio.youtube.com/video/{video_id}/edit)")
        if item.thumbnail:
            try:
                yt.set_thumbnail(video_id, item.thumbnail)
                log(f"   Thumbnail set ({item.thumbnail.name}).")
            except YouTubeError as error:
                log(f"   Thumbnail not set: {error}")
        if item.captions:
            if not yt.can_upload_captions():
                log("   Subtitles not sent: run login.bat again to allow subtitles (one time only).")
            else:
                try:
                    yt.insert_captions(video_id, item.captions, settings.caption_language, settings.caption_name)
                    log(f"   Subtitles added ({item.captions.name}).")
                except YouTubeError as error:
                    log(f"   Subtitles not added: {error}")
        if item.publish_at:
            remember_slot(item.publish_at)
        if on_uploaded:
            on_uploaded(item, video_id)
        if done_dir and item.move_when_done:
            move_done(item, done_dir)
        ok += 1
    return ok


# -- LongCut output --------------------------------------------------------------------
def longcut_cuts(jobs_dir: Path) -> list[Path]:
    """Every finished cut in LongCut's output (jobs/<id>/out/<video>/cut_NN.mp4), oldest job first."""
    found: list[tuple[float, str, Path]] = []
    if not jobs_dir.exists():
        return []
    for job_file in jobs_dir.glob("*/job.json"):
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if job.get("status") != "done":
            continue
        finished = float(job.get("finished") or 0)
        for plan_file in sorted((job_file.parent / "out").glob("*/plan.json")):
            folder = plan_file.parent
            try:
                cuts = json.loads(plan_file.read_text(encoding="utf-8")).get("cuts") or []
                names = [(c.get("files") or {}).get("video") for c in cuts]
            except (OSError, ValueError, AttributeError):
                names = []
            videos = [folder / n for n in names if n] or sorted(folder.glob("cut_*.mp4"))
            for video in videos:
                if video.exists():
                    found.append((finished, str(video), video))
    return [video for _, _, video in sorted(found)]


def longcut_key(video: Path, jobs_dir: Path) -> str:
    return video.relative_to(jobs_dir).as_posix()


# -- title emphasis --------------------------------------------------------------------
# Words that usually carry the emotion of a title. Accents are ignored when comparing.
IMPACT_WORDS = {
    "dor", "medo", "morte", "morrer", "perigo", "perigoso", "verdade", "mentira", "segredo", "erro", "erros",
    "nunca", "sempre", "ninguem", "tudo", "nada", "fim", "vida", "amor", "odio", "felicidade", "sofrimento",
    "solidao", "liberdade", "poder", "sentido", "proposito", "fracasso", "sucesso", "culpa", "vergonha",
    "ansiedade", "tristeza", "raiva", "deus", "alma", "destino", "ignorancia", "sabedoria", "coragem",
    "perder", "perdeu", "perda", "pior", "melhor", "maior", "real", "ilusao", "escravos", "escravo", "vazio",
    "pain", "fear", "death", "truth", "lie", "secret", "never", "always", "nothing", "everything", "love",
    "freedom", "power", "meaning", "failure", "success", "worst", "best",
}
STOP_WORDS = {
    "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das", "em", "no", "na", "nos",
    "nas", "por", "para", "pra", "com", "sem", "sobre", "entre", "que", "e", "ou", "mas", "se", "como",
    "quando", "onde", "porque", "por que", "seu", "sua", "seus", "suas", "meu", "minha", "isso", "isto",
    "esse", "essa", "este", "esta", "aquilo", "ele", "ela", "eles", "elas", "voce", "voces", "nao", "sim",
    "mais", "menos", "muito", "muita", "ja", "so", "ate", "ser", "estar", "ter", "fazer", "pode", "propria",
    "proprio", "mesmo", "mesma", "mesmos", "outro", "outra", "todo", "toda", "todos", "todas", "coisa",
    "coisas", "assim", "aqui", "tambem", "ainda", "depois", "antes", "sao", "foi", "era", "sido", "esta",
    "estao", "tem", "vai", "vez", "the", "and", "of", "to", "in", "for", "with", "your", "you", "is", "are", "why", "how", "what",
}


def _plain(word: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if unicodedata.category(c) != "Mn")


def emphasize(title: str, count: int = 2) -> str:
    """Puts the `count` strongest words of the title in CAPITALS, like 'A DOR de perder'.

    Leaves the title alone when it already has a word in capitals. Names (words that start
    with a capital letter) and the part before a ':' (usually the speaker's name) are skipped.
    """
    if count <= 0:
        return title
    words = re.findall(r"\w+", title)
    if any(len(w) >= 3 and w.isupper() and not w.isdigit() for w in words):
        return title
    start = title.find(":") + 1 if ":" in title[:60] else 0
    candidates = []
    for match in re.finditer(r"\w+", title[start:]):
        word = match.group()
        plain = _plain(word)
        if word[0].isupper() and match.start() > 0 and title[start:][:match.start()].strip():
            continue  # a name in the middle of the title
        if plain in STOP_WORDS or len(word) < 3 or word.isdigit():
            continue
        score = (100 if plain in IMPACT_WORDS else 0) + len(word)
        candidates.append((score, start + match.start(), word))
    chosen = sorted(sorted(candidates, reverse=True)[:count], key=lambda c: c[1])
    result = title
    for _, position, word in reversed(chosen):
        result = result[:position] + word.upper() + result[position + len(word):]
    return result


# -- what is already on the channel ----------------------------------------------------
def iso_seconds(text: str) -> float | None:
    """'PT1M5S' -> 65."""
    match = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", text or "")
    if not match or not text:
        return None
    days, hours, minutes, secs = (float(x) if x else 0.0 for x in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + secs


def normalize_title(title: str) -> str:
    """Lowercase, no accents, no punctuation, no hashtags: 'A DOR de perder!' -> 'a dor de perder'."""
    import unicodedata
    text = re.sub(r"#\w+", " ", title)
    text = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"\w+", text))


class ChannelIndex:
    """Finds a video already on the channel by its title (and length, when known)."""

    def __init__(self, videos: list[dict]):
        self.videos = [(normalize_title(v.get("title", "")), v.get("seconds"), v["id"]) for v in videos]
        self.ids = {v["id"] for v in videos}
        self.raw = videos
        self.claimed: set[str] = set()  # each channel video stands for one cut only

    def claim(self, video_id: str) -> None:
        self.claimed.add(video_id)

    def last_scheduled(self, long: bool, now: datetime, long_from_seconds: float = 180) -> datetime | None:
        """The latest future publish time already scheduled on the channel, for long or short videos."""
        found = None
        for video in self.raw:
            when = video.get("publish_at")
            if not when or video.get("seconds") is None or (video["seconds"] > long_from_seconds) != long:
                continue
            moment = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone()
            if moment > now and (found is None or moment > found):
                found = moment
        return found

    def find(self, title: str, seconds: float | None = None) -> str | None:
        from difflib import SequenceMatcher
        wanted = normalize_title(title)
        if not wanted:
            return None
        best, best_score = None, 0.0
        for name, length, video_id in self.videos:
            if not name or video_id in self.claimed:
                continue
            if name == wanted:
                self.claimed.add(video_id)
                return video_id
            score = SequenceMatcher(None, name, wanted).ratio()
            same_length = seconds is not None and length is not None and abs(length - seconds) <= 2
            if score >= 0.85 or (same_length and score >= 0.5):
                if score > best_score:
                    best, best_score = video_id, score
        if best:
            self.claimed.add(best)
        return best


def longcut_seconds(video: Path) -> float | None:
    """The cut's length from LongCut's plan.json, if it has one."""
    plan_file = video.parent / "plan.json"
    try:
        for cut in json.loads(plan_file.read_text(encoding="utf-8")).get("cuts") or []:
            if (cut.get("files") or {}).get("video") == video.name:
                return float(cut.get("duration_seconds"))
    except (OSError, ValueError, TypeError):
        pass
    return None
