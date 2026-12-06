import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from ytuploader import youtube as ytupload
from ytuploader.__main__ import main


def write_client(folder: Path) -> Path:
    path = folder / "client_secret_123.apps.googleusercontent.com.json"
    path.write_text(json.dumps({"installed": {"client_id": "CID", "client_secret": "SEC",
                                              "auth_uri": "x", "token_uri": "y"}}))
    return path


def write_token(path: Path, expired: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"refresh_token": "R", "access_token": "OLD",
                                "expires_at": 0 if expired else time.time() + 3600}))


def test_find_client_secret(tmp_path: Path):
    assert ytupload.find_client_secret(tmp_path) is None
    secret = write_client(tmp_path)
    assert ytupload.find_client_secret(tmp_path) == secret
    assert ytupload.read_client(secret) == ("CID", "SEC")
    web = tmp_path / "web.json"
    web.write_text(json.dumps({"web": {"client_id": "a", "client_secret": "b"}}))
    with pytest.raises(ytupload.YouTubeError, match="Desktop app"):
        ytupload.read_client(web)


def test_read_item_txt(tmp_path: Path):
    video = tmp_path / "meu_corte.mp4"
    video.write_bytes(b"v")
    (tmp_path / "meu_corte.txt").write_text(
        "\nO que é a virtude? <Aristóteles>\nLinha 1\n\nLinha 2\ntags: filosofia, ética\npublish: 2030-01-02 18:00\n",
        encoding="utf-8")
    (tmp_path / "meu_corte.jpg").write_bytes(b"img")
    item = ytupload.read_item(video, ["padrão"])
    assert item.title == "O que é a virtude? Aristóteles"
    assert item.description == "Linha 1\n\nLinha 2"
    assert item.tags == ["filosofia", "ética"]
    assert item.publish_at.year == 2030 and item.publish_at.hour == 18 and item.publish_at.tzinfo
    assert item.thumbnail.name == "meu_corte.jpg"


def test_read_item_defaults_and_json(tmp_path: Path):
    plain = tmp_path / "sem_nada.mp4"
    plain.write_bytes(b"v")
    item = ytupload.read_item(plain, ["a", "b"])
    assert (item.title, item.tags, item.thumbnail) == ("sem nada", ["a", "b"], None)
    other = tmp_path / "x.mp4"
    other.write_bytes(b"v")
    (tmp_path / "x.json").write_text(json.dumps({"title": "T" * 150, "tags": "a, b", "privacy": "unlisted"}))
    item = ytupload.read_item(other, [])
    assert len(item.title) == 100 and item.tags == ["a", "b"] and item.privacy == "unlisted"


def test_schedule_slots():
    after = datetime(2030, 5, 1, 13, 0).astimezone()
    slots = ytupload.next_slots(["18:00", "12:00"], after, 3)
    assert [(s.day, s.hour) for s in slots] == [(1, 18), (2, 12), (2, 18)]


def test_plan_gives_slots_after_last_and_drops_past(tmp_path: Path):
    for name in ["b.mp4", "a.mp4", "c.mp4"]:
        (tmp_path / name).write_bytes(b"v")
    (tmp_path / "c.txt").write_text("C\npublish: 2000-01-01 10:00\n")
    now = datetime(2030, 5, 1, 9, 0).astimezone()
    last = datetime(2030, 5, 3, 12, 0).astimezone()
    settings = ytupload.UploadSettings(publish_times=["12:00"])
    items = ytupload.plan(ytupload.find_videos(tmp_path), settings, last, now=now)
    assert [i.video.name for i in items] == ["a.mp4", "b.mp4", "c.mp4"]
    assert [i.publish_at.day for i in items[:2]] == [4, 5]
    assert items[2].publish_at is None  # in the past
    body = items[0].body("public", "27", False)
    assert body["status"]["privacyStatus"] == "private" and body["status"]["publishAt"].endswith(".000Z")


class FakeGoogle:
    def __init__(self, chunk_fail: bool = False, thumb_status: int = 200):
        self.requests = []
        self.received = b""
        self.chunk_fail = chunk_fail
        self.thumb_status = thumb_status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url.startswith(ytupload.TOKEN_URL):
            return httpx.Response(200, json={"access_token": "NEW", "expires_in": 3600})
        if "/upload/youtube/v3/videos" in url:
            assert request.headers["Authorization"].startswith("Bearer ")
            self.meta = json.loads(request.content)
            return httpx.Response(200, headers={"Location": "https://upload.example/session1"})
        if url == "https://upload.example/session1":
            if request.headers["Content-Range"].startswith("bytes */"):
                headers = {"Range": f"bytes=0-{len(self.received) - 1}"} if self.received else {}
                return httpx.Response(308, headers=headers)
            if self.chunk_fail:
                self.chunk_fail = False
                return httpx.Response(503)
            self.received += request.content
            total = int(request.headers["Content-Range"].split("/")[1])
            if len(self.received) >= total:
                return httpx.Response(200, json={"id": "VID123"})
            return httpx.Response(308, headers={"Range": f"bytes=0-{len(self.received) - 1}"})
        if "/thumbnails/set" in url:
            return httpx.Response(self.thumb_status, json={"error": {"message": "no", "errors": [{"reason": "forbidden"}]}})
        if "/youtube/v3/channels" in url:
            return httpx.Response(200, json={"items": [{"id": "UCx", "snippet": {"title": "Filosofia"}}]})
        return httpx.Response(404)


def test_upload_resumable_in_chunks_with_retry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ytupload, "CHUNK", 256 * 1024)
    monkeypatch.setattr(ytupload.time, "sleep", lambda s: None)
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    write_token(token, expired=True)
    fake = FakeGoogle(chunk_fail=True)
    yt = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)))
    video = tmp_path / "v.mp4"
    data = bytes(range(256)) * 4000  # ~1 MB, 4 chunks
    video.write_bytes(data)
    item = ytupload.read_item(video, [])
    logs = []
    assert yt.upload(video, item.body("private", "27", False), log=logs.append) == "VID123"
    assert fake.received == data
    assert fake.meta["status"]["privacyStatus"] == "private"
    assert json.loads(token.read_text())["access_token"] == "NEW"  # refreshed and saved
    assert logs[-1] == "   upload 100%"


def test_run_uploads_moves_done_and_reports_thumbnail(tmp_path: Path):
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    write_token(token)
    fake = FakeGoogle(thumb_status=403)
    yt = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)))
    folder = tmp_path / "upload"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"video")
    (folder / "a.txt").write_text("Título\nDesc")
    (folder / "a.jpg").write_bytes(b"img")
    settings = ytupload.UploadSettings()
    items = ytupload.plan(ytupload.find_videos(folder), settings, None)
    logs = []
    assert ytupload.run_uploads(yt, items, settings, folder / "done", lambda m: None, log=logs.append) == 1
    assert sorted(p.name for p in (folder / "done").iterdir()) == ["a.jpg", "a.mp4", "a.txt"]
    assert not list(folder.glob("*.mp4"))
    assert any("verified channel" in line for line in logs)


def test_cli_dry_run_and_check(tmp_path: Path, monkeypatch, capsys):
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nPUBLISH_TIMES=18:00\n")
    assert main(["upload", "--env", str(env)]) == 0  # creates the folder
    (tmp_path / "up" / "x.mp4").write_bytes(b"v")
    assert main(["upload", "--dry-run", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert "x.mp4: 'x' (public on" in out and "Dry run" in out
