"""Posts videos to TikTok with the official Content Posting API.

No TikTok libraries: plain httpx, so it can move into CutForge later.
Sign-in is TikTok's desktop flow (Login Kit for Desktop): the browser opens, you allow
access once, and the tokens are kept in data/tiktok_token.json (never commit it).

Two ways to post (MODE in .env):
- direct: the video is published with its caption. While the TikTok app is not audited,
          TikTok only allows "only me" (SELF_ONLY); you switch it to Everyone in the TikTok app.
- draft:  the video goes to your TikTok inbox; you open the notification and post it yourself.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

Log = Callable[[str], None]

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
SCOPES = ["user.info.basic", "video.publish", "video.upload"]
CALLBACK_PATH = "/callback/"
MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 10 * 1024 * 1024
PRIVACY_LEVELS = ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"]

HINTS = {
    "unaudited_client_can_only_post_to_private_accounts":
        " While the TikTok app is not audited, a direct post must be 'Only me' (TIKTOK_PRIVACY=SELF_ONLY) "
        "and the TikTok account must be private. Or use TIKTOK_MODE=draft (the video goes to your TikTok inbox).",
    "spam_risk_too_many_pending_share":
        " TikTok allows at most 5 drafts waiting in the inbox per 24 hours. Post the ones waiting in the "
        "TikTok app (inbox notifications) and run again later.",
    "spam_risk_too_many_posts": " TikTok's daily posting limit for this account was reached. Try again tomorrow.",
    "reached_active_user_cap": " The TikTok app reached its daily user limit. Try again tomorrow.",
    "scope_not_authorized": " The sign-in is missing a permission. Run tiktok-login.bat again and allow everything.",
    "access_token_invalid": " The TikTok sign-in expired. Run tiktok-login.bat again.",
    "privacy_level_option_mismatch": " This privacy is not allowed for this account now.",
    "rate_limit_exceeded": " Too many requests; the program waits and tries the next one later.",
}


class TikTokError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def code_challenge(verifier: str) -> str:
    """TikTok's desktop flow uses the HEX of SHA-256 (not base64url like Google)."""
    return hashlib.sha256(verifier.encode()).hexdigest()


def chunk_plan(size: int, chunk: int = CHUNK) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) following TikTok's rules: files under 5 MB go whole;
    otherwise chunks of `chunk` bytes, with the remainder added to the last chunk."""
    if size < MIN_CHUNK or size <= chunk:
        return size, 1
    return chunk, size // chunk


def chunk_ranges(size: int, chunk_size: int, count: int) -> list[tuple[int, int]]:
    ranges = []
    for i in range(count):
        start = i * chunk_size
        end = size - 1 if i == count - 1 else start + chunk_size - 1
        ranges.append((start, end))
    return ranges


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
                result["error"] = f"{query['error'][0]}: {query.get('error_description', [''])[0]}"
            else:
                result["code"] = query["code"][0]
            ok = "code" in result
            body = ("<h2>yt-uploader: TikTok connected. You can close this tab.</h2>" if ok else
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
        raise TikTokError(f"Sign-in did not finish: {result.get('error', 'timed out')}")
    return result["code"]


def _save_token(data: dict, token_file: Path) -> dict:
    if data.get("error") and data.get("error") != "ok" or "access_token" not in data:
        raise TikTokError(f"TikTok did not give a token: {data.get('error_description') or data}")
    token = {
        "access_token": data["access_token"],
        "refresh_token": data["refresh_token"],
        "expires_at": time.time() + int(data.get("expires_in", 86400)),
        "refresh_expires_at": time.time() + int(data.get("refresh_expires_in", 31536000)),
        "open_id": data.get("open_id", ""),
        "scope": data.get("scope", ""),
    }
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(json.dumps(token, indent=2), encoding="utf-8")
    return token


def login(client_key: str, client_secret: str, token_file: Path, log: Log = print, open_browser: bool = True,
          timeout: float = 300, client: httpx.Client | None = None) -> dict:
    verifier = secrets.token_urlsafe(64)[:100]
    state = secrets.token_urlsafe(16)
    port: list[int] = []
    codes: list[str] = []
    errors: list[Exception] = []

    def serve():
        try:
            codes.append(_wait_for_code(port, state, timeout))
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    while not port and thread.is_alive():
        time.sleep(0.05)
    redirect_uri = f"http://127.0.0.1:{port[0]}{CALLBACK_PATH}"
    url = AUTH_URL + "?" + urlencode({
        "client_key": client_key, "scope": ",".join(SCOPES), "redirect_uri": redirect_uri,
        "state": state, "response_type": "code", "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
    })
    log("Opening TikTok sign-in in your browser. Sign in with the TikTok account that will post.")
    log(f"If the browser does not open, copy this link into it:\n{url}")
    if open_browser:
        webbrowser.open(url)
    thread.join(timeout + 5)
    if errors or not codes:
        raise errors[0] if errors else TikTokError("Sign-in timed out.")
    http = client or httpx.Client(timeout=60)
    response = http.post(f"{API}/oauth/token/", data={
        "client_key": client_key, "client_secret": client_secret, "code": codes[0],
        "grant_type": "authorization_code", "redirect_uri": redirect_uri, "code_verifier": verifier,
    }, headers={"Content-Type": "application/x-www-form-urlencoded"})
    return _save_token(response.json(), token_file)


# -- API client ------------------------------------------------------------------------
@dataclass
class Creator:
    username: str
    nickname: str
    privacy_options: list[str]
    max_seconds: int
    comment_disabled: bool
    duet_disabled: bool
    stitch_disabled: bool


class TikTok:
    def __init__(self, client_key: str, client_secret: str, token_file: Path, client: httpx.Client | None = None):
        self.client_key, self.client_secret = client_key, client_secret
        self.token_file = token_file
        if not token_file.exists():
            raise TikTokError("TikTok is not connected yet. Run tiktok-login.bat first.")
        self.token = json.loads(token_file.read_text(encoding="utf-8"))
        self.http = client or httpx.Client(timeout=httpx.Timeout(60, write=300))

    def access_token(self) -> str:
        if self.token.get("expires_at", 0) > time.time() + 120:
            return self.token["access_token"]
        if self.token.get("refresh_expires_at", 0) < time.time():
            raise TikTokError("The TikTok sign-in expired (it lasts a year). Run tiktok-login.bat again.")
        response = self.http.post(f"{API}/oauth/token/", data={
            "client_key": self.client_key, "client_secret": self.client_secret,
            "grant_type": "refresh_token", "refresh_token": self.token["refresh_token"],
        }, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            self.token = _save_token(response.json(), self.token_file)  # TikTok may rotate the refresh token
        except TikTokError as error:
            raise TikTokError(f"Could not renew the TikTok sign-in ({error}). Run tiktok-login.bat again.")
        return self.token["access_token"]

    def _post(self, path: str, body: dict | None = None) -> dict:
        response = self.http.post(f"{API}{path}", json=body or {}, headers={
            "Authorization": f"Bearer {self.access_token()}", "Content-Type": "application/json; charset=UTF-8"})
        try:
            data = response.json()
        except ValueError:
            raise TikTokError(f"TikTok said {response.status_code}: {response.text[:300]}")
        error = data.get("error") or {}
        code = error.get("code", "ok")
        if code != "ok" or response.status_code >= 400:
            raise TikTokError(f"TikTok said {code}: {error.get('message', '')}{HINTS.get(code, '')}", code)
        return data.get("data") or {}

    def creator(self) -> Creator:
        data = self._post("/post/publish/creator_info/query/")
        return Creator(
            username=data.get("creator_username", ""), nickname=data.get("creator_nickname", ""),
            privacy_options=list(data.get("privacy_level_options") or []),
            max_seconds=int(data.get("max_video_post_duration_sec") or 600),
            comment_disabled=bool(data.get("comment_disabled")), duet_disabled=bool(data.get("duet_disabled")),
            stitch_disabled=bool(data.get("stitch_disabled")))

    def _send_file(self, upload_url: str, video: Path, chunk_size: int, count: int, log: Log) -> None:
        size = video.stat().st_size
        with video.open("rb") as f:
            for number, (start, end) in enumerate(chunk_ranges(size, chunk_size, count), 1):
                f.seek(start)
                data = f.read(end - start + 1)
                for attempt in range(4):
                    try:
                        response = self.http.put(upload_url, content=data, headers={
                            "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                            "Content-Range": f"bytes {start}-{end}/{size}"})
                    except httpx.TransportError as error:
                        if attempt == 3:
                            raise TikTokError(f"Upload kept failing: {error}")
                        time.sleep(2 ** attempt)
                        continue
                    if response.status_code >= 500 and attempt < 3:
                        time.sleep(2 ** attempt)
                        continue
                    break
                if response.status_code not in (200, 201, 206):
                    raise TikTokError(f"TikTok refused the upload ({response.status_code}): {response.text[:200]}")
                if count > 1:
                    log(f"   upload {number * 100 // count}%")

    def post(self, video: Path, caption: str, privacy: str, creator: Creator, draft: bool,
             log: Log = print, cover_ms: int | None = None) -> str:
        """Sends the video. Returns the publish_id."""
        size = video.stat().st_size
        chunk_size, count = chunk_plan(size)
        source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size, "total_chunk_count": count}
        if draft:
            data = self._post("/post/publish/inbox/video/init/", {"source_info": source})
        else:
            data = self._post("/post/publish/video/init/", {
                "post_info": {
                    "title": caption, "privacy_level": privacy,
                    "disable_comment": creator.comment_disabled, "disable_duet": creator.duet_disabled,
                    "disable_stitch": creator.stitch_disabled, "video_cover_timestamp_ms": 1000 if cover_ms is None else cover_ms,
                },
                "source_info": source,
            })
        self._send_file(data["upload_url"], video, chunk_size, count, log)
        return data["publish_id"]

    def wait(self, publish_id: str, timeout: float = 600, every: float = 10) -> dict:
        """Waits until TikTok finishes. Returns the last status."""
        deadline = time.time() + timeout
        while True:
            status = self._post("/post/publish/status/fetch/", {"publish_id": publish_id})
            state = status.get("status", "")
            if state in {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"}:
                return status
            if state == "FAILED":
                raise TikTokError(f"TikTok could not post it: {status.get('fail_reason', 'unknown reason')}")
            if time.time() > deadline:
                return status
            time.sleep(every)


def caption(title: str, description: str, caps_words: int = 2, limit: int = 2200) -> str:
    """TikTok caption: the title (some words in CAPITALS), a blank line, then SupoClip's description."""
    from .youtube import emphasize
    head = emphasize(" ".join(title.split()), caps_words)
    text = f"{head}\n\n{description.strip()}" if description.strip() else head
    while len(text.encode("utf-16-le")) // 2 > limit:
        text = text[:-2].rstrip() + "…"
    return text


def pick_privacy(wanted: str, options: list[str]) -> str:
    """The configured privacy when TikTok allows it; else the most open one allowed (SELF_ONLY while unaudited)."""
    if wanted in options:
        return wanted
    for level in PRIVACY_LEVELS:
        if level in options:
            return level
    return "SELF_ONLY"
