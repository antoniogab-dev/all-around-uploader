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
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KB
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png"]
PRIVACY = {"private", "unlisted", "public"}


class YouTubeError(RuntimeError):
    pass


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
    def __init__(self, client_file: Path, token_file: Path, client: httpx.Client | None = None):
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
        return {"Authorization": f"Bearer {self.access_token()}", **extra}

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
    privacy: str = ""
    publish_at: datetime | None = None
    playlist: str = ""

    def body(self, privacy: str, category: str, made_for_kids: bool) -> dict:
        status: dict = {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids}
        if self.publish_at:
            status["privacyStatus"] = "private"  # YouTube requires private for scheduled videos
            status["publishAt"] = self.publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {
            "snippet": {"title": self.title, "description": self.description, "tags": self.tags,
                        "categoryId": category},
            "status": status,
        }


def clean_title(text: str) -> str:
    text = " ".join(text.replace("<", "").replace(">", "").split())
    return text[:100] or "Untitled"


def clean_description(text: str) -> str:
    return text.replace("<", "").replace(">", "")[:5000]


def parse_when(text: str) -> datetime:
    """'2026-12-24 18:00' (your PC's time) or ISO with timezone."""
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return value if value.tzinfo else value.astimezone()


def read_item(video: Path, default_tags: list[str]) -> Item:
    """Reads optional files next to the video, with the same name:
    - name.txt : first line = title, the rest = description. Optional lines at the end:
                 'tags: a, b, c'  'publish: 2026-12-24 18:00'  'privacy: public'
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
        lines = meta_txt.read_text(encoding="utf-8-sig").splitlines()
        while lines and not lines[0].strip():
            lines.pop(0)
        if lines:
            item.title = clean_title(lines.pop(0))
        while lines:
            last = lines[-1].strip()
            key, _, value = last.partition(":")
            key = key.strip().lower()
            if not last:
                lines.pop()
            elif key == "tags" and value:
                item.tags = [t.strip() for t in value.split(",") if t.strip()]
                lines.pop()
            elif key in {"publish", "publish_at"} and value:
                item.publish_at = parse_when(value)
                lines.pop()
            elif key == "privacy" and value:
                item.privacy = value.strip().lower()
                lines.pop()
            else:
                break
        item.description = clean_description("\n".join(lines).strip())
    for ext in IMAGE_EXTENSIONS:
        for candidate in (video.with_suffix(ext), video.with_suffix(ext.upper())):
            if candidate.exists():
                item.thumbnail = candidate
                break
        if item.thumbnail:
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


def plan(videos: list[Path], settings: UploadSettings, last_slot: datetime | None,
         now: datetime | None = None) -> list[Item]:
    """Reads every video's details and gives a publish time to those without one."""
    now = now or datetime.now().astimezone()
    items = [read_item(v, settings.default_tags) for v in videos]
    waiting = [i for i in items if not i.publish_at]
    if settings.publish_times and waiting:
        start = max(now, last_slot) if last_slot else now
        for item, slot in zip(waiting, next_slots(settings.publish_times, start, len(waiting))):
            item.publish_at = slot
    for item in items:
        if item.publish_at and item.publish_at <= now + timedelta(minutes=15):
            item.publish_at = None  # YouTube refuses times in the past; publish with the normal privacy
    return items


def move_done(item: Item, done_dir: Path) -> None:
    done_dir.mkdir(parents=True, exist_ok=True)
    for path in [item.video, item.video.with_suffix(".txt"), item.video.with_suffix(".json"), item.thumbnail]:
        if path and path.exists():
            target = done_dir / path.name
            if target.exists():
                target = done_dir / f"{path.stem}-{int(time.time())}{path.suffix}"
            path.replace(target)


def run_uploads(yt: "YouTube", items: list[Item], settings: UploadSettings, done_dir: Path | None,
                remember_slot: Callable[[datetime], None], log: Log = print) -> int:
    """Uploads each item. Returns how many worked. Stops at the daily limit."""
    ok = 0
    for number, item in enumerate(items, 1):
        privacy = item.privacy or settings.privacy
        when = f", goes public {item.publish_at:%d/%m %H:%M}" if item.publish_at else f", {privacy}"
        log(f"[{number}/{len(items)}] {item.video.name} -> '{item.title}'{when}")
        try:
            video_id = yt.upload(item.video, item.body(privacy, settings.category, settings.made_for_kids), log=log)
        except YouTubeError as error:
            log(f"   FAILED: {error}")
            if "quota" in str(error).lower() or "uploadLimitExceeded" in str(error):
                log("   Stopping here. The rest stays in the folder for next time.")
                break
            continue
        log(f"   Done: https://youtu.be/{video_id}  (Studio: https://studio.youtube.com/video/{video_id}/edit)")
        if item.thumbnail:
            try:
                yt.set_thumbnail(video_id, item.thumbnail)
                log(f"   Thumbnail set ({item.thumbnail.name}).")
            except YouTubeError as error:
                log(f"   Thumbnail not set: {error}")
        if item.publish_at:
            remember_slot(item.publish_at)
        if done_dir:
            move_done(item, done_dir)
        ok += 1
    return ok
