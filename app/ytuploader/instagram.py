"""Publishes Reels with the official Instagram API.

Two kinds of token work:

- Instagram token (starts with "IG"), from "API setup with Instagram login".
  Host graph.instagram.com. Instagram only accepts a public video URL here, so
  the caller must put the file online for a few minutes (see hosting.py).
- Facebook token (starts with "EAA"), from "API setup with Facebook login" /
  Graph API Explorer, for an Instagram account linked to a Facebook Page.
  Host graph.facebook.com. Here the file is uploaded straight from the PC
  (resumable upload to rupload.facebook.com), so no public URL is needed.

Flow: create a REELS container -> (upload the file) -> wait until Instagram has
processed it -> publish it.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Callable

import httpx

API_VERSION = os.environ.get("IG_API_VERSION", "v26.0")
GRAPH = "https://graph.instagram.com"
GRAPH_FACEBOOK = "https://graph.facebook.com"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"


class InstagramError(RuntimeError):
    pass


@dataclass
class Account:
    user_id: str
    username: str
    page_name: str = ""


class Instagram:
    def __init__(self, access_token: str, user_id: str = "", client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.token = access_token
        self.user_id = user_id
        self.page_token_found = False  # True when a Facebook user token was swapped for the Page token
        self.last_publish_issue = ""
        self.http = client or httpx.Client(timeout=60)
        self.sleep = sleep

    # -- low level -----------------------------------------------------------------
    @property
    def facebook(self) -> bool:
        return self.token.startswith("EAA")

    @property
    def uploads_directly(self) -> bool:
        """True when the video goes straight from the PC (no public URL needed)."""
        return self.facebook

    def _url(self, path: str) -> str:
        return f"{GRAPH_FACEBOOK if self.facebook else GRAPH}/{API_VERSION}/{path.lstrip('/')}"

    def _check(self, response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or "error" in data:
            error = data.get("error", {}) if isinstance(data, dict) else {}
            message = error.get("error_user_msg") or error.get("message") or response.text[:300]
            code = error.get("code")
            if code == 190:
                message += " (the Instagram token expired or is invalid: create a new one, step 3 of the README)"
            raise InstagramError(f"Instagram refused: {message}")
        return data

    def _get(self, path: str, **params) -> dict:
        return self._check(self.http.get(self._url(path), params={**params, "access_token": self.token}))

    def _post(self, path: str, **params) -> dict:
        # Parameters go in the query string, exactly like Meta's own examples:
        # some fields (like caption) were silently dropped when sent in the body.
        params = {k: v for k, v in params.items() if v not in (None, "")}
        return self._check(self.http.post(self._url(path), params={**params, "access_token": self.token}))

    # -- account -------------------------------------------------------------------
    def account(self) -> Account:
        if self.facebook:
            return self._facebook_account()
        data = self._get("me", fields="user_id,username")
        account = Account(user_id=str(data.get("user_id") or data.get("id")), username=data.get("username", ""))
        if not self.user_id:
            self.user_id = account.user_id
        return account

    def _facebook_account(self) -> Account:
        """Finds the Instagram account for a Facebook-style token (starts with EAA).

        New Meta apps use "unified login": the dashboard gives a system-user token
        that sees the Instagram accounts assigned to it, no Facebook Page needed.
        Older setups reach Instagram through a Facebook Page; then we switch to
        that Page's token, which does not expire when made from a long-lived token.
        """
        if self.user_id:
            data = self._get(self.user_id, fields="id,username")
            return Account(user_id=str(data["id"]), username=data.get("username", ""))
        try:
            assigned = self._get("me/assigned_instagram_accounts", fields="id,username")
            accounts = assigned.get("data") or []
            if accounts:
                self.user_id = str(accounts[0]["id"])
                return Account(user_id=self.user_id, username=accounts[0].get("username", ""))
        except InstagramError:
            pass
        pages = self._get("me/accounts", fields="name,access_token,instagram_business_account{id,username}")
        for page in pages.get("data", []):
            ig = page.get("instagram_business_account")
            if ig:
                self.user_id = str(ig["id"])
                if page.get("access_token"):
                    self.token = page["access_token"]
                    self.page_token_found = True
                return Account(user_id=self.user_id, username=ig.get("username", ""), page_name=page.get("name", ""))
        raise InstagramError(
            "Could not find your Instagram account with this token. In the Meta app, open "
            "Instagram > API setup, copy the number shown next to your Instagram account "
            "and put it in .env as IG_USER_ID."
        )

    def token_info(self) -> dict:
        """Facebook tokens only: type (USER/PAGE), expires_at (0 = never), scopes."""
        response = self.http.get(
            f"{GRAPH_FACEBOOK}/{API_VERSION}/debug_token",
            params={"input_token": self.token, "access_token": self.token},
        )
        return self._check(response).get("data", {})

    def publishing_quota(self) -> dict:
        data = self._get(f"{self._uid()}/content_publishing_limit", fields="quota_usage,config")
        rows = data.get("data") or [{}]
        return rows[0]

    def refresh_token(self) -> tuple[str, int]:
        """Extends a long-lived Instagram token for 60 more days. Works once it is at least 24 hours old."""
        if self.facebook:
            raise InstagramError("Facebook Page tokens don't need renewing.")
        response = self.http.get(
            f"{GRAPH}/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": self.token},
        )
        data = self._check(response)
        self.token = data["access_token"]
        return self.token, int(data.get("expires_in", 0))

    def _uid(self) -> str:
        if not self.user_id:
            self.account()
        return self.user_id

    # -- publishing ----------------------------------------------------------------
    def create_reel(self, video_url: str, caption: str, share_to_feed: bool = True, cover_url: str = "") -> str:
        """Instagram fetches the video from a public URL."""
        data = self._post(
            f"{self._uid()}/media",
            media_type="REELS",
            video_url=video_url,
            caption=caption,
            cover_url=cover_url,
            share_to_feed="true" if share_to_feed else "false",
        )
        return data["id"]

    def upload_reel(self, file_path, caption: str, share_to_feed: bool = True, cover_url: str = "") -> str:
        """Facebook token: sends the file straight from this PC (resumable upload)."""
        from pathlib import Path

        file_path = Path(file_path)
        data = self._post(
            f"{self._uid()}/media",
            media_type="REELS",
            upload_type="resumable",
            caption=caption,
            cover_url=cover_url,
            share_to_feed="true" if share_to_feed else "false",
        )
        container_id = data["id"]
        with file_path.open("rb") as f:
            response = self.http.post(
                f"{RUPLOAD}/{API_VERSION}/{container_id}",
                headers={
                    "Authorization": f"OAuth {self.token}",
                    "offset": "0",
                    "file_size": str(file_path.stat().st_size),
                },
                content=f.read(),
                timeout=600,
            )
        result = self._check(response)
        if result.get("success") is False:
            raise InstagramError(f"Instagram refused the upload: {result}")
        return container_id

    def wait_until_ready(self, container_id: str, timeout: float = 600, every: float = 15,
                         log: Callable[[str], None] = lambda _: None) -> None:
        """Waits while Instagram downloads and processes the video."""
        waited = 0.0
        while True:
            data = self._get(container_id, fields="status_code,status")
            status = data.get("status_code")
            if status == "FINISHED":
                return
            if status in {"ERROR", "EXPIRED"}:
                raise InstagramError(f"Instagram could not process the video ({status}): {data.get('status', '')}")
            if status == "PUBLISHED":
                return
            if waited >= timeout:
                raise InstagramError("Instagram took too long to process the video (more than 10 minutes).")
            log(f"Instagram is processing the video ({status or '...'})")
            self.sleep(every)
            waited += every

    def publish(self, container_id: str) -> str:
        data = self._post(f"{self._uid()}/media_publish", creation_id=container_id)
        # Instagram can publish while dropping part of the request, most often the caption
        # when it "fails an integrity check". It then says so in config_issue.
        self.last_publish_issue = str(data.get("config_issue") or "")
        return data["id"]

    def comment(self, media_id: str, message: str) -> str:
        return self._post(f"{media_id}/comments", message=message).get("id", "")

    def container_status(self, container_id: str) -> str:
        try:
            return str(self._get(container_id, fields="status_code").get("status_code") or "")
        except InstagramError:
            return ""

    def first_comment(self, media_id: str) -> str:
        """Oldest comment of a post (where the caption goes when Instagram drops it)."""
        rows = self._get(f"{media_id}/comments", fields="text,timestamp", limit="50").get("data", [])
        rows.sort(key=lambda r: r.get("timestamp", ""))
        return rows[0].get("text", "") if rows else ""

    def permalink(self, media_id: str) -> str:
        return self.media_info(media_id).get("permalink", "")

    def set_caption(self, media_id: str, caption: str) -> dict:
        """Tries to change the caption of a published post (used when Instagram dropped it)."""
        return self._post(media_id, caption=caption)

    def recent_media(self, limit: int = 5) -> list[dict]:
        data = self._get(f"{self._uid()}/media", fields="id,caption,media_product_type,permalink,timestamp",
                         limit=str(limit))
        return data.get("data", [])

    def media_info(self, media_id: str) -> dict:
        try:
            return self._get(media_id, fields="permalink,caption")
        except InstagramError:
            return {}
