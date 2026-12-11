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
                self.uploaded = True
                return httpx.Response(200, json={"id": "VID123"})
            return httpx.Response(308, headers={"Range": f"bytes=0-{len(self.received) - 1}"})
        if "/upload/youtube/v3/captions" in url:
            self.caption_body = request.content
            self.caption_type = request.headers["Content-Type"]
            return httpx.Response(200, json={"id": "CAP1"})
        if "/youtube/v3/captions" in url and "upload" not in url:
            tracks = getattr(self, "tracks", {}).get(request.url.params["videoId"], [])
            return httpx.Response(200, json={"items": [{"id": f"T{i}", "snippet": t} for i, t in enumerate(tracks)]})
        if "/thumbnails/set" in url:
            return httpx.Response(self.thumb_status, json={"error": {"message": "no", "errors": [{"reason": "forbidden"}]}})
        if "/youtube/v3/channels" in url:
            return httpx.Response(200, json={"items": [{"id": "UCx", "snippet": {"title": "Filosofia"},
                                                        "contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]})
        if "/youtube/v3/playlists" in url:
            self.playlists = getattr(self, "playlists", [{"id": "PLc", "snippet": {"title": "Cortes do Cortella"}}])
            if request.method == "POST":
                body = json.loads(request.content)
                self.playlists.append({"id": f"PL{len(self.playlists)}", "snippet": body["snippet"]})
                return httpx.Response(200, json={"id": self.playlists[-1]["id"]})
            return httpx.Response(200, json={"items": self.playlists})
        if "/youtube/v3/playlistItems" in url and request.method == "POST":
            body = json.loads(request.content)["snippet"]
            self.added = getattr(self, "added", []) + [(body["playlistId"], body["resourceId"]["videoId"])]
            return httpx.Response(200, json={"id": "PI"})
        if "/youtube/v3/playlistItems" in url and request.url.params.get("part") == "contentDetails":
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": "ALREADY"}}]})
        if "/youtube/v3/playlistItems" in url:
            posted = getattr(self, "posted", [])
            return httpx.Response(200, json={"items": [
                {"snippet": {"title": t, "resourceId": {"videoId": f"OLD{i}"}}} for i, (t, _) in enumerate(posted)]})
        if "/youtube/v3/videos" in url and "upload" not in url and request.method == "PUT":
            self.updated = getattr(self, "updated", []) + [json.loads(request.content)]
            return httpx.Response(200, json={})
        if "/youtube/v3/videos" in url and "upload" not in url and request.url.params.get("part") == "snippet":
            snippets = getattr(self, "snippets", {})
            vid = request.url.params["id"]
            return httpx.Response(200, json={"items": [{"id": vid, "snippet": snippets[vid]}] if vid in snippets else []})
        if "/youtube/v3/videos" in url and "upload" not in url:
            posted = getattr(self, "posted", [])
            items = [{"id": f"OLD{i}", "contentDetails": {"duration": d}, "status": {"privacyStatus": "public"},
                      "snippet": {"title": t, "description": "Desc"}} for i, (t, d) in enumerate(posted)]
            if getattr(self, "uploaded", False):  # the video uploaded in this test exists on the channel
                items.append({"id": "VID123", "snippet": {"title": "x"}, "status": {}})
            return httpx.Response(200, json={"items": items})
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
    assert "x.mp4" in out and "title: x" in out and "public on" in out and "Dry run" in out


LONGCUT_TXT = """TITLE
Mario Sergio Cortella: O perigo de confundir informação com conhecimento

DESCRIPTION
O professor discute a tecnologia.

00:00 1. O peso da informação

📲 Minhas redes:
TikTok: @azphilosophyofc

#flowpodcast #cortella #tecnologia
"""


def make_longcut(root: Path, job: str = "job1", status: str = "done", finished: float = 10) -> Path:
    folder = root / job / "out" / "mario"
    folder.mkdir(parents=True)
    (root / job / "job.json").write_text(json.dumps({"status": status, "finished": finished}))
    (folder / "plan.json").write_text(json.dumps({"cuts": [
        {"files": {"video": "cut_01.mp4", "thumbnail": "cut_01.jpg"}},
        {"files": {"video": "cut_02.mp4"}}]}))
    for n in ("01", "02"):
        (folder / f"cut_{n}.mp4").write_bytes(b"video")
        (folder / f"cut_{n}.txt").write_text(LONGCUT_TXT, encoding="utf-8")
    (folder / "cut_01.jpg").write_bytes(b"img")
    return folder


def test_longcut_txt_layout_and_hashtag_tags(tmp_path: Path):
    folder = make_longcut(tmp_path)
    item = ytupload.read_item(folder / "cut_01.mp4", ["filosofia"])
    assert item.title == "Mario Sergio Cortella: O perigo de confundir informação com conhecimento"
    assert item.description.startswith("O professor discute") and item.description.endswith("#tecnologia")
    assert "TikTok: @azphilosophyofc" in item.description  # 'TikTok:' is not mistaken for a setting
    assert item.tags == ["filosofia", "flowpodcast", "cortella", "tecnologia"]
    assert item.thumbnail.name == "cut_01.jpg"


def test_emphasize_title():
    e = ytupload.emphasize
    assert e("Mario Sergio Cortella: O perigo de confundir informação com conhecimento") == \
        "Mario Sergio Cortella: O PERIGO de confundir informação com CONHECIMENTO"
    assert e("A dor de perder um carro especial") == "A DOR de PERDER um carro especial"
    assert e("Já tem PALAVRA em maiúscula") == "Já tem PALAVRA em maiúscula"
    assert e("Qualquer coisa", 0) == "Qualquer coisa"
    assert e("Clóvis de Barros: Por que a vida não tem sentido?", 1) == "Clóvis de Barros: Por que a vida não tem SENTIDO?"


def test_longcut_cuts_only_finished_jobs_in_order(tmp_path: Path):
    make_longcut(tmp_path, "new", finished=20)
    make_longcut(tmp_path, "old", finished=10)
    make_longcut(tmp_path, "running", status="running", finished=0)
    cuts = ytupload.longcut_cuts(tmp_path)
    assert [ytupload.longcut_key(c, tmp_path) for c in cuts] == [
        "old/out/mario/cut_01.mp4", "old/out/mario/cut_02.mp4", "new/out/mario/cut_01.mp4", "new/out/mario/cut_02.mp4"]


def test_cli_longcut_dry_run_and_skip_existing(tmp_path: Path, capsys):
    jobs = tmp_path / "jobs"
    make_longcut(jobs)
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nLONGCUT_FOLDER={jobs}\n")
    assert main(["upload", "--dry-run", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert "job1/out/mario/cut_01.mp4" in out and "O PERIGO de confundir" in out and "thumbnail: cut_01.jpg" in out
    assert main(["skip-existing", "--env", str(env)]) == 0
    assert main(["upload", "--dry-run", "--env", str(env)]) == 0
    assert "No new videos" in capsys.readouterr().out


def test_cli_longcut_upload_remembers_and_keeps_files(tmp_path: Path, monkeypatch, capsys):
    jobs = tmp_path / "jobs"
    folder = make_longcut(jobs)
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nLONGCUT_FOLDER={jobs}\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    fake = FakeGoogle()
    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert main(["upload", "--env", str(env)]) == 0
    assert (folder / "cut_01.mp4").exists()  # LongCut files stay where they are
    state = json.loads((tmp_path / "data" / "state.json").read_text())
    assert set(state["longcut_uploaded"]) == {"job1/out/mario/cut_01.mp4", "job1/out/mario/cut_02.mp4"}
    titles = [json.loads(r.content)["snippet"]["title"] for r in fake.requests if "/upload/youtube/v3/videos" in str(r.url)]
    assert titles[0] == "Mario Sergio Cortella: O PERIGO de confundir informação com CONHECIMENTO"
    assert main(["upload", "--env", str(env)]) == 0
    assert "No new videos" in capsys.readouterr().out


class FakeSupoClip:
    """SupoClip API with one finished task (2 clips), one running task."""

    def __init__(self, missing_description: bool = False, skipped: list[str] | None = None):
        self.missing_description = missing_description
        self.skipped = skipped
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        assert request.headers.get("x-api-key") == "KEY"
        if path == "/tasks/":
            return httpx.Response(200, json={"tasks": [
                {"id": "t2", "status": "processing", "created_at": "2026-12-06"},
                {"id": "t1", "status": "completed", "created_at": "2026-12-05", "source_title": "Podcast"}],
                "next_offset": None})
        if path == "/tasks/t1/clips":
            return httpx.Response(200, json={"clips": [
                {"id": "c2", "clip_order": 2, "hook_title": "", "duration": 45.0, "virality_score": 85, "video_url": "/tasks/t1/clips/c2/file"},
                {"id": "c3", "clip_order": 3, "hook_title": "Clipe longo para o TikTok", "duration": 95.5,
                 "video_url": "/tasks/t1/clips/c3/file"},
                {"id": "c1", "clip_order": 1, "hook_title": "A dor de perder um carro especial",
                 "video_url": "/tasks/t1/clips/c1/file"}]})
        if path == "/tasks/t1/post-skips":
            return httpx.Response(200, json={"clip_ids": self.skipped or []})
        if path == "/tasks/t1/clip-descriptions":
            clips = {"c1": {"summary": "Resumo um.", "hashtags": ["carros", "perda"],
                            "description": "Resumo um.\n\nTikTok: @azphilosophyofc\n\n#carros #perda"}}
            clips["c3"] = {"summary": "Longo.", "hashtags": ["tiktok"], "description": "Longo.\n\n#tiktok"}
            if not self.missing_description:
                clips["c2"] = {"summary": "Segundo clipe fala de medo. Mais coisa.", "hashtags": ["medo"],
                               "description": "Segundo clipe fala de medo. Mais coisa.\n\n#medo"}
            return httpx.Response(200, json={"clips": clips})
        if path.endswith("/file"):
            return httpx.Response(200, content=b"mp4-" + path.encode())
        if path.endswith("/thumbnail"):
            return httpx.Response(200, content=b"jpg")
        return httpx.Response(404)


def test_supoclip_fetch_new(tmp_path: Path):
    from ytuploader import supoclip
    fake = FakeSupoClip(missing_description=True)
    sc = supoclip.SupoClip("http://127.0.0.1:8000", "KEY", client=httpx.Client(transport=httpx.MockTransport(fake)))
    logs = []
    found = supoclip.fetch_new(sc, tmp_path, {}, log=logs.append, max_seconds=90)
    assert [key for _, key in found] == ["supoclip/t1/c1"]  # c2 has no description yet: waits; c3 is TikTok
    video = found[0][0]
    assert video.read_bytes() == b"mp4-/tasks/t1/clips/c1/file"
    item = ytupload.read_item(video, [])
    assert item.title == "A dor de perder um carro especial"
    assert "TikTok: @azphilosophyofc" in item.description and item.tags == ["carros", "perda"]
    assert item.thumbnail and item.thumbnail.read_bytes() == b"jpg"
    assert any("waits for the next run" in line for line in logs)
    assert supoclip.fetch_new(sc, tmp_path, {"supoclip/t1/c1": "x"}, log=logs.append, max_seconds=90) == []


def test_supoclip_title_fallback():
    from ytuploader import supoclip
    assert supoclip.clip_title({}, "Segundo clipe fala de medo. Mais coisa.") == "Segundo clipe fala de medo."
    assert supoclip.clip_title({}, "", "Podcast") == "Podcast"


def test_cli_supoclip_upload_end_to_end(tmp_path: Path, monkeypatch, capsys):
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\n"
                   f"SUPOCLIP_URL=http://127.0.0.1:8000\nSUPOCLIP_API_KEY=KEY\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    google, supo = FakeGoogle(), FakeSupoClip()

    def route(request):
        return supo(request) if request.url.host == "127.0.0.1" else google(request)

    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(route)))
    assert main(["upload", "--env", str(env)]) == 0
    metas = [json.loads(r.content) for r in google.requests if "/upload/youtube/v3/videos" in str(r.url)]
    assert [m["snippet"]["title"] for m in metas] == ["A DOR de PERDER um carro especial", "SEGUNDO clipe fala de MEDO."]
    assert metas[0]["snippet"]["description"].startswith("Resumo um.")
    state = json.loads((tmp_path / "data" / "state.json").read_text())
    assert set(state["supoclip_uploaded"]) == {"supoclip/t1/c1", "supoclip/t1/c2"}
    assert not list((tmp_path / "data" / "supoclip" / "t1").iterdir())  # cache cleaned
    assert main(["upload", "--env", str(env)]) == 0
    assert "No new videos" in capsys.readouterr().out
    assert main(["skip-existing", "--env", str(env)]) == 0


def test_channel_index_matching():
    assert ytupload.iso_seconds("PT1M5S") == 65 and ytupload.iso_seconds("PT11M54.5S") == 714.5
    index = ytupload.ChannelIndex([
        {"id": "A", "title": "A DOR de perder um carro especial!", "seconds": 40},
        {"id": "B", "title": "Mario Sergio Cortella: O perigo de confundir informação com conhecimento #shorts", "seconds": 714},
        {"id": "C", "title": "Um título bem diferente sobre Sêneca", "seconds": 59},
    ])
    assert index.find("A dor de PERDER um carro especial") == "A"
    assert index.find("Mario Sergio Cortella: O PERIGO de confundir informação com CONHECIMENTO") == "B"
    assert index.find("Mario Sergio Cortella: O PERIGO de confundir informação com CONHECIMENTO") is None  # B taken
    index.claimed.clear()
    assert index.find("Cortella fala do perigo da informação", 300) is None  # renamed and other length
    assert index.find("Cortella fala do perigo da informação", 714.4) == "B"  # renamed, but same length
    assert index.find("Um título diferente sobre Sêneca e a morte", 59) == "C"  # similar + same length
    assert index.find("Nada a ver com nada") is None


def test_cli_skips_videos_already_on_channel(tmp_path: Path, monkeypatch, capsys):
    jobs = tmp_path / "jobs"
    make_longcut(jobs)
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nLONGCUT_FOLDER={jobs}\n"
                   f"SUPOCLIP_URL=http://127.0.0.1:8000\nSUPOCLIP_API_KEY=KEY\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    google, supo = FakeGoogle(), FakeSupoClip()
    google.posted = [("Mario Sergio Cortella: O perigo de confundir informação com conhecimento", "PT11M54S"),
                     ("A DOR de perder um carro especial", "PT40S")]

    def route(request):
        return supo(request) if request.url.host == "127.0.0.1" else google(request)

    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(route)))
    assert main(["check", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    # both LongCut cuts share the same title here, but one channel video stands for one cut only
    assert out.count("1 to upload; 1 already on the channel") == 2
    assert main(["upload", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert "already on the channel" in out
    assert not any(p.endswith("/tasks/t1/clips/c1/file") for p in supo.calls)  # posted clip never downloaded
    metas = [json.loads(r.content) for r in google.requests if "/upload/youtube/v3/videos" in str(r.url)]
    assert "SEGUNDO clipe fala de MEDO." in [m["snippet"]["title"] for m in metas] and len(metas) == 2
    state = json.loads((tmp_path / "data" / "state.json").read_text())
    assert state["supoclip_uploaded"]["supoclip/t1/c1"] == "on-channel:OLD1"
    assert state["longcut_uploaded"]["job1/out/mario/cut_01.mp4"] == "on-channel:OLD0"


def test_supoclip_long_clips_are_for_tiktok(tmp_path: Path, monkeypatch, capsys):
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\n"
                   f"SUPOCLIP_URL=http://127.0.0.1:8000\nSUPOCLIP_API_KEY=KEY\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    google, supo = FakeGoogle(), FakeSupoClip()

    def route(request):
        return supo(request) if request.url.host == "127.0.0.1" else google(request)

    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(route)))
    assert main(["check", "--env", str(env)]) == 0
    assert "2 to upload; 0 already on the channel; 0 uploaded or skipped before; 1 for TikTok (1:30 or longer); 0 marked \"Don't post\"; 3 in all" \
        in capsys.readouterr().out
    assert main(["upload", "--env", str(env)]) == 0
    assert "(TikTok). Not sent to YouTube" in capsys.readouterr().out
    assert not any("c3" in p for p in supo.calls)


# -- TikTok -------------------------------------------------------------------------------
from ytuploader import tiktok


def test_tiktok_pkce_chunks_privacy_caption():
    assert tiktok.code_challenge("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert tiktok.chunk_plan(3_000_000) == (3_000_000, 1)
    assert tiktok.chunk_plan(50_000_123, 10_000_000) == (10_000_000, 5)
    assert tiktok.chunk_ranges(50_000_123, 10_000_000, 5)[-1] == (40_000_000, 50_000_122)
    assert tiktok.pick_privacy("PUBLIC_TO_EVERYONE", ["SELF_ONLY"]) == "SELF_ONLY"
    assert tiktok.pick_privacy("PUBLIC_TO_EVERYONE", ["FOLLOWER_OF_CREATOR", "PUBLIC_TO_EVERYONE"]) == "PUBLIC_TO_EVERYONE"
    text = tiktok.caption("Clipe longo para o TikTok", "Resumo.\n\n#filosofia")
    assert text.startswith("CLIPE LONGO para o TikTok") or text.splitlines()[0] != "Clipe longo para o TikTok"
    assert text.endswith("#filosofia")
    assert len(tiktok.caption("T", "x" * 5000)) <= 2200


class FakeTikTok:
    def __init__(self, privacy=("SELF_ONLY",), fail_code=""):
        self.privacy = list(privacy)
        self.fail_code = fail_code
        self.inits = []
        self.received = b""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/v2/oauth/token/"):
            return httpx.Response(200, json={"access_token": "AT2", "refresh_token": "RT2", "expires_in": 86400,
                                             "refresh_expires_in": 31536000, "open_id": "o"})
        if "/creator_info/query/" in url:
            return httpx.Response(200, json={"data": {"creator_username": "azphilosophyofc", "creator_nickname": "AZ",
                                                      "privacy_level_options": self.privacy,
                                                      "max_video_post_duration_sec": 600},
                                             "error": {"code": "ok"}})
        if url.endswith("/video/init/"):
            if self.fail_code:
                return httpx.Response(403, json={"error": {"code": self.fail_code, "message": "no"}})
            self.inits.append((url, json.loads(request.content)))
            return httpx.Response(200, json={"data": {"publish_id": f"P{len(self.inits)}",
                                                      "upload_url": "https://open-upload.tiktokapis.com/upload/?u=1"},
                                             "error": {"code": "ok"}})
        if url.startswith("https://open-upload.tiktokapis.com/"):
            self.received += request.content
            return httpx.Response(201)
        if "/status/fetch/" in url:
            inbox = "inbox" in self.inits[-1][0]
            return httpx.Response(200, json={"data": {"status": "SEND_TO_USER_INBOX" if inbox else "PUBLISH_COMPLETE"},
                                             "error": {"code": "ok"}})
        return httpx.Response(404)


def tiktok_env(tmp_path: Path, mode: str = "direct") -> Path:
    token = tmp_path / "data" / "tiktok_token.json"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(json.dumps({"access_token": "AT", "refresh_token": "RT", "expires_at": 0,
                                 "refresh_expires_at": time.time() + 999999}))
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\n"
                   f"SUPOCLIP_URL=http://127.0.0.1:8000\nSUPOCLIP_API_KEY=KEY\n"
                   f"TIKTOK_CLIENT_KEY=CK\nTIKTOK_CLIENT_SECRET=CS\nTIKTOK_MODE={mode}\n")
    return env


REAL_CLIENT = httpx.Client


def route_to(monkeypatch, supo, tk):
    real_client = REAL_CLIENT

    def route(request):
        return supo(request) if request.url.host == "127.0.0.1" else tk(request)

    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(route)))
    monkeypatch.setattr(time, "sleep", lambda s: None)


def test_tiktok_direct_posts_only_long_clips(tmp_path: Path, monkeypatch, capsys):
    env = tiktok_env(tmp_path)
    supo, tk = FakeSupoClip(), FakeTikTok()
    route_to(monkeypatch, supo, tk)
    assert main(["tiktok-check", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert "@azphilosophyofc" in out and "Privacy used: SELF_ONLY" in out and "1 to post" in out
    assert main(["tiktok-upload", "--env", str(env)]) == 0
    assert len(tk.inits) == 1
    url, body = tk.inits[0]
    assert url.endswith("/post/publish/video/init/")
    assert body["post_info"]["privacy_level"] == "SELF_ONLY"
    assert body["post_info"]["title"] == "CLIPE LONGO para o TikTok\n\nLongo.\n\n#tiktok"
    assert tk.received == b"mp4-/tasks/t1/clips/c3/file"
    state = json.loads((tmp_path / "data" / "state.json").read_text())
    assert list(state["tiktok_uploaded"]) == ["supoclip/t1/c3"]
    assert json.loads((tmp_path / "data" / "tiktok_token.json").read_text())["refresh_token"] == "RT2"
    assert main(["tiktok-upload", "--env", str(env)]) == 0
    assert "No new TikTok clips" in capsys.readouterr().out


def test_tiktok_draft_mode_and_stop_on_limit(tmp_path: Path, monkeypatch, capsys):
    env = tiktok_env(tmp_path, mode="draft")
    supo, tk = FakeSupoClip(), FakeTikTok()
    route_to(monkeypatch, supo, tk)
    assert main(["tiktok-upload", "--env", str(env)]) == 0
    assert tk.inits[0][0].endswith("/inbox/video/init/") and "post_info" not in tk.inits[0][1]
    assert list((tmp_path / "data" / "tiktok-captions").iterdir())
    env2 = tiktok_env(tmp_path / "b")
    supo2, tk2 = FakeSupoClip(), FakeTikTok(fail_code="unaudited_client_can_only_post_to_private_accounts")
    route_to(monkeypatch, supo2, tk2)
    main(["tiktok-upload", "--env", str(env2)])
    assert "MODE=draft" in capsys.readouterr().out


def test_separate_schedules_for_shorts_and_long_videos(tmp_path: Path):
    shorts_dir, long_dir = tmp_path / "s", tmp_path / "l"
    shorts_dir.mkdir(); long_dir.mkdir()
    for i in range(4):
        (shorts_dir / f"s{i}.mp4").write_bytes(b"v")
    for i in range(2):
        (long_dir / f"l{i}.mp4").write_bytes(b"v")
    videos = sorted(shorts_dir.iterdir()) + sorted(long_dir.iterdir())
    settings = ytupload.UploadSettings(publish_times=["07:00", "10:30", "17:30"], long_time="20:00", long_every_days=3)
    now = datetime(2030, 5, 1, 9, 0).astimezone()
    items = ytupload.plan(videos, settings, None, now=now, is_long=lambda v: v.parent == long_dir)
    got = {i.video.name: (i.publish_at.day, i.publish_at.hour, i.publish_at.minute) for i in items}
    assert got["s0.mp4"] == (1, 10, 30) and got["s1.mp4"] == (1, 17, 30) and got["s2.mp4"] == (2, 7, 0) and got["s3.mp4"] == (2, 10, 30)
    assert got["l0.mp4"] == (1, 20, 0) and got["l1.mp4"] == (4, 20, 0)
    # next run: the long schedule continues 3 days after the last long video
    last_long = datetime(2030, 5, 4, 20, 0).astimezone()
    items = ytupload.plan([long_dir / "l0.mp4"], settings, None, now=now, is_long=lambda v: True, last_long=last_long)
    assert (items[0].publish_at.day, items[0].publish_at.hour) == (7, 20)


def test_captions_sent_with_video(tmp_path: Path):
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    write_token(token)
    fake = FakeGoogle()
    yt = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)))
    folder = tmp_path / "upload"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"video")
    (folder / "a.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nOla\n", encoding="utf-8")
    settings = ytupload.UploadSettings(caption_language="pt-BR", caption_name="Portugues")
    items = ytupload.plan(ytupload.find_videos(folder), settings, None)
    assert items[0].captions == folder / "a.srt"
    logs = []
    assert ytupload.run_uploads(yt, items, settings, folder / "done", lambda m: None, log=logs.append) == 1
    assert fake.meta["snippet"]["defaultLanguage"] == fake.meta["snippet"]["defaultAudioLanguage"] == "pt-BR"
    assert fake.caption_type.startswith("multipart/related; boundary=")
    assert b'"videoId": "VID123"' in fake.caption_body and b'"language": "pt-BR"' in fake.caption_body
    assert b"00:00:00,000 --> 00:00:01,000" in fake.caption_body
    assert any("Subtitles added" in line for line in logs)
    assert (folder / "done" / "a.srt").exists()


def test_old_login_skips_captions(tmp_path: Path):
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    token.parent.mkdir(parents=True)
    token.write_text(json.dumps({"refresh_token": "R", "access_token": "OLD", "expires_at": time.time() + 3600,
                                 "scope": "https://www.googleapis.com/auth/youtube.upload"}))
    fake = FakeGoogle()
    yt = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)))
    assert not yt.can_upload_captions()
    folder = tmp_path / "upload"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"video")
    (folder / "a.srt").write_text("x")
    settings = ytupload.UploadSettings()
    logs = []
    ytupload.run_uploads(yt, ytupload.plan(ytupload.find_videos(folder), settings, None), settings, None,
                         lambda m: None, log=logs.append)
    assert not hasattr(fake, "caption_body")
    assert any("login.bat again" in line for line in logs)


def test_generations_are_interleaved(tmp_path: Path):
    videos = []
    for gen, count in (("g1", 3), ("g2", 1), ("g3", 2)):
        folder = tmp_path / gen
        folder.mkdir()
        for n in range(count):
            video = folder / f"cut_{n}.mp4"
            video.write_bytes(b"v")
            (folder / f"cut_{n}.txt").write_text(f"{gen} corte {n}\nDesc")
            videos.append(video)
    now = datetime(2026, 12, 7, 8, 0).astimezone()
    settings = ytupload.UploadSettings(publish_times=["07:00", "10:30", "17:30"], caps_words=0)
    items = ytupload.plan(videos, settings, None, now=now)
    assert [i.title for i in items] == ["g1 corte 0", "g2 corte 0", "g3 corte 0",
                                        "g1 corte 1", "g3 corte 1", "g1 corte 2"]
    assert [i.publish_at.strftime("%d %H:%M") for i in items] == [
        "07 10:30", "07 17:30", "08 07:00", "08 10:30", "08 17:30", "09 07:00"]
    # a video dropped later (already on the channel) frees its time for the rest
    rest = ytupload.schedule(items[1:], settings, None, now=now)
    assert [i.title for i in rest][:2] == ["g2 corte 0", "g3 corte 0"]
    assert rest[0].publish_at.strftime("%d %H:%M") == "07 10:30"


def test_long_and_short_alternate_in_upload_order(tmp_path: Path):
    longs_dir, shorts_dir = tmp_path / "long", tmp_path / "short"
    videos = []
    for folder, count in ((shorts_dir, 4), (longs_dir, 2)):
        folder.mkdir()
        for n in range(count):
            video = folder / f"{folder.name}{n}.mp4"
            video.write_bytes(b"v")
            videos.append(video)
    now = datetime(2026, 12, 7, 8, 0).astimezone()
    settings = ytupload.UploadSettings(publish_times=["10:30", "17:30"], long_time="20:00", long_every_days=3)
    items = ytupload.plan(videos, settings, None, now=now, is_long=lambda v: v.parent == longs_dir)
    assert [i.video.stem for i in items] == ["short0", "long0", "short1", "long1", "short2", "short3"]


def test_supoclip_dont_post_marks_are_skipped(tmp_path: Path):
    from ytuploader import supoclip
    fake = FakeSupoClip(skipped=["c1"])
    sc = supoclip.SupoClip("http://127.0.0.1:8000", "KEY", client=httpx.Client(transport=httpx.MockTransport(fake)))
    logs = []
    found = supoclip.fetch_new(sc, tmp_path, {}, log=logs.append, max_seconds=90)
    assert [key for _, key in found] == ["supoclip/t1/c2"]
    assert any("Don't post" in line for line in logs)
    assert "/tasks/t1/clips/c1/file" not in fake.calls  # never downloaded


def test_captions_command_lists_and_resends(tmp_path: Path, monkeypatch, capsys):
    jobs = tmp_path / "jobs"
    folder = make_longcut(jobs)
    (folder / "cut_01.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nOi\n", encoding="utf-8")
    (folder / "cut_02.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nOi\n", encoding="utf-8")
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    (tmp_path / "data" / "state.json").write_text(json.dumps({"longcut_uploaded": {
        "job1/out/mario/cut_01.mp4": "VOK", "job1/out/mario/cut_02.mp4": "VNONE", "x.mp4": "on-channel:OLD"}}))
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nLONGCUT_FOLDER={jobs}\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    fake = FakeGoogle()
    fake.tracks = {"VOK": [{"language": "pt-BR", "name": "", "status": "serving", "isDraft": False,
                            "trackKind": "standard"}],
                   "VNONE": [{"language": "pt", "status": "serving", "trackKind": "asr"}]}
    fake.snippets = {"VOK": {"title": "A", "categoryId": "27", "defaultLanguage": "pt-BR", "defaultAudioLanguage": "pt-BR"},
                     "VNONE": {"title": "B", "description": "D", "tags": ["x"], "categoryId": "27"}}
    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert main(["captions", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert fake.updated == [{"id": "VNONE", "snippet": {"title": "B", "description": "D", "tags": ["x"], "categoryId": "27",
                                                        "defaultLanguage": "pt-BR", "defaultAudioLanguage": "pt-BR"}}]
    assert "Video language set to pt-BR" in out
    assert "pt-BR, no name, status serving" in out
    assert "Sent cut_02.srt again" in out
    assert b'"videoId": "VNONE"' in fake.caption_body
    assert "OLD" not in out


from ytuploader import instagram_queue


class FakeInstagram:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.reels = []
        self.uploads_directly = True
        self.last_publish_issue = ""
        self.comments = []

    def upload_reel(self, path, caption, share, cover_url):
        if self.fail:
            raise instagram_queue.InstagramError("boom")
        self.reels.append((Path(path).read_bytes(), caption, cover_url))
        return "C1"

    def wait_until_ready(self, container, log=None):
        pass

    def create_reel(self, *a):
        raise instagram_queue.InstagramError("no tunnel in tests")

    def publish(self, container):
        return f"M{len(self.reels)}"

    def media_info(self, media_id):
        return {"permalink": f"https://instagram.com/reel/{media_id}", "caption": "x"}

    published_containers: set = set()

    def container_status(self, container):
        return "PUBLISHED" if container in self.published_containers else "FINISHED"

    def first_comment(self, media_id):
        return ""


def test_instagram_queue_posts_only_due_reels(tmp_path: Path, monkeypatch):
    import contextlib
    monkeypatch.setattr(instagram_queue.hosting, "public_urls",
                        lambda files, *a, **k: contextlib.nullcontext([f"https://tmp/{Path(f).name}" for f in files]))
    queue = tmp_path / "instagram"
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")
    cover = tmp_path / "v.jpg"
    cover.write_bytes(b"img")
    now = datetime(2026, 12, 8, 12, 0).astimezone()
    instagram_queue.enqueue(queue, "supoclip/t/a", video, "A DOR de perder", "Desc @azphilosophyofc #x",
                            now - timedelta(minutes=5), "YT1", cover)
    instagram_queue.enqueue(queue, "supoclip/t/b", video, "Depois", "", now + timedelta(hours=3), "YT2")
    video.unlink()  # the original is deleted after the YouTube upload; the queue keeps its copy
    ig = FakeInstagram()
    poster = instagram_queue.Poster(ig, "cloudflared", tmp_path / "bin", log=lambda m: None)
    posted = {}
    assert instagram_queue.post_due(poster, queue, now, lambda m: None, posted.__setitem__) == 1
    assert posted == {"supoclip/t/a": "M1"}
    data, caption, cover_url = ig.reels[0]
    assert data == b"video" and caption.startswith("A DOR de perder\n\nDesc @⁠azphilosophyofc")
    assert cover_url == "https://tmp/cover.jpg"
    assert [d["key"] for _, d in instagram_queue.waiting(queue)] == ["supoclip/t/b"]


def test_instagram_failures_are_counted(tmp_path: Path, monkeypatch):
    import contextlib
    monkeypatch.setattr(instagram_queue.hosting, "public_urls",
                        lambda files, *a, **k: contextlib.nullcontext([f"https://tmp/{Path(f).name}" for f in files]))
    queue = tmp_path / "instagram"
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")
    now = datetime(2026, 12, 8, 12, 0).astimezone()
    instagram_queue.enqueue(queue, "k", video, "T", "", None)
    poster = instagram_queue.Poster(FakeInstagram(fail=True), "cloudflared", tmp_path, log=lambda m: None)
    for _ in range(instagram_queue.MAX_ATTEMPTS + 1):
        instagram_queue.post_due(poster, queue, now, lambda m: None, lambda k, m: None)
    (_, data), = instagram_queue.waiting(queue)
    assert data["attempts"] == instagram_queue.MAX_ATTEMPTS and "no tunnel" in data["last_error"]
    assert instagram_queue.due(queue, now) == []


def test_upload_queues_shorts_for_instagram(tmp_path: Path, monkeypatch, capsys):
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    up = tmp_path / "up"
    up.mkdir()
    (up / "a.mp4").write_bytes(b"video")
    (up / "a.txt").write_text("Um titulo\nDesc")
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={up}\nDATA_DIR={tmp_path / 'data'}\nIG_ACCESS_TOKEN=EAAx\nSKIP_ALREADY_POSTED=false\n"
                   f"PUBLISH_TIMES=07:00\nCAPS_WORDS=0\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    fake = FakeGoogle()
    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert main(["upload", "--env", str(env)]) == 0
    (folder, data), = instagram_queue.waiting(tmp_path / "data" / "instagram")
    assert data["title"] == "Um titulo" and data["youtube_id"] == "VID123" and data["publish_at"]
    assert (folder / "video.mp4").read_bytes() == b"video"
    assert "Instagram: queued" in capsys.readouterr().out


def test_instagram_skips_reels_already_posted(tmp_path: Path, monkeypatch):
    import contextlib
    import sqlite3
    monkeypatch.setattr(instagram_queue.hosting, "public_urls",
                        lambda files, *a, **k: contextlib.nullcontext([f"https://tmp/{Path(f).name}" for f in files]))
    db_path = tmp_path / "yt2insta.db"
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE videos (video_id TEXT, title TEXT, status TEXT, permalink TEXT)")
    db.execute("INSERT INTO videos VALUES ('YTOLD', 'Outro titulo', 'posted', 'https://ig/1')")
    db.commit()
    db.close()
    ig = FakeInstagram()
    ig.recent_media = lambda limit=100: [{"caption": "A DOR de PERDER um carro especial\n\nDesc", "permalink": "https://ig/2"}]
    queue = tmp_path / "q"
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    now = datetime(2026, 12, 8, 12, 0).astimezone()
    instagram_queue.enqueue(queue, "a", video, "A dor de perder um carro especial", "", None, "YTNEW")
    instagram_queue.enqueue(queue, "b", video, "Titulo novo", "", None, "YTOLD")
    instagram_queue.enqueue(queue, "c", video, "Titulo inedito sobre filosofia", "", None, "YT3")
    index = instagram_queue.posted_index(ig, db_path, log=lambda m: None)
    marks = {}
    poster = instagram_queue.Poster(ig, "cloudflared", tmp_path, log=lambda m: None)
    assert instagram_queue.post_due(poster, queue, now, lambda m: None, marks.__setitem__, index) == 1
    assert marks["a"] == "already:https://ig/2" and marks["b"] == "already:https://ig/1" and marks["c"] == "M1"
    assert instagram_queue.waiting(queue) == []


def test_playlists_per_person(tmp_path: Path):
    from ytuploader import playlists
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    write_token(token)
    fake = FakeGoogle()
    yt = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)))
    people = playlists.parse_people("")
    assert [p.name for p in playlists.people_in(people, "O PERIGO", "Entrevista de Mario Sergio Cortella ao Flow")] == \
        ["Mario Sergio Cortella"]
    assert playlists.people_in(people, "Respondendo sobre a vida") == []  # 'Pondé' only as a whole word
    logs = []
    lists = playlists.Playlists(yt, people, "Cortes de {person}", log=logs.append)
    assert lists.add("V1", "Cortella: a DOR", "") == ["Cortes do Cortella"]  # existing playlist reused
    assert lists.add("V2", "A FELICIDADE", "O professor Clóvis de Barros Filho explica") == ["Cortes de Clóvis de Barros Filho"]
    assert lists.add("ALREADY", "Cortella fala", "") == []  # already in the playlist
    assert fake.added == [("PLc", "V1"), ("PL1", "V2")]
    assert any("New playlist" in line for line in logs)


def test_deleted_videos_go_back_and_schedule_follows_channel(tmp_path: Path, monkeypatch, capsys):
    jobs = tmp_path / "jobs"
    make_longcut(jobs)
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    (tmp_path / "data" / "state.json").write_text(json.dumps({
        "longcut_uploaded": {"job1/out/mario/cut_01.mp4": "GONE", "job1/out/mario/cut_02.mp4": "OLD0"},
        "last_long_slot": "2030-01-20T20:00:00-03:00"}))
    env = tmp_path / ".env"
    env.write_text(f"UPLOAD_FOLDER={tmp_path / 'up'}\nDATA_DIR={tmp_path / 'data'}\nLONGCUT_FOLDER={jobs}\n"
                   f"LONG_PUBLISH_TIME=12:00\nLONG_EVERY_DAYS=3\nPLAYLISTS=false\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    fake = FakeGoogle()
    fake.posted = [("Um video qualquer de outro assunto", "PT10M")]  # OLD0 is on the channel, GONE is not
    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert main(["upload", "--dry-run", "--env", str(env)]) == 0
    out = capsys.readouterr().out
    assert "https://youtu.be/GONE is no longer on the channel" in out
    assert "job1/out/mario/cut_01.mp4" in out and "job1/out/mario/cut_02.mp4\n" not in out
    assert "2030" not in out  # the old remembered slot is not used: nothing is scheduled on the channel


def test_channel_video_counts_for_one_cut_only():
    index = ytupload.ChannelIndex([{"id": "A", "title": "Por que o amor vale mais que a vida", "seconds": 40}])
    assert index.find("Por que o AMOR vale mais que a vida", 40) == "A"
    assert index.find("Qual valor vale mais na vida", 40) is None  # A is taken; and too different anyway
    index2 = ytupload.ChannelIndex([{"id": "B", "title": "Por que nao existe carro forte em enterros", "seconds": 50}])
    index2.claim("B")  # already remembered for the clip it really is
    assert index2.find("Por que o carro tem tanto poder?", 50) is None


def test_instagram_posts_shorts_released_on_youtube(tmp_path: Path, monkeypatch, capsys):
    import contextlib
    from ytuploader import __main__ as cli
    write_client(tmp_path)
    write_token(tmp_path / "data" / "youtube_token.json")
    (tmp_path / "data" / "state.json").write_text(json.dumps({"supoclip_uploaded": {
        "supoclip/t1/c1": "on-channel:OLD0", "supoclip/t1/c2": "PRIVATE1"}}))
    env = tmp_path / ".env"
    env.write_text(f"DATA_DIR={tmp_path / 'data'}\nIG_ACCESS_TOKEN=EAAx\nIG_USER_ID=1\n"
                   f"SUPOCLIP_URL=http://127.0.0.1:8000\nSUPOCLIP_API_KEY=KEY\n"
                   f"CLIENT_SECRET={tmp_path / 'client_secret_123.apps.googleusercontent.com.json'}\n")
    google, supo = FakeGoogle(), FakeSupoClip()
    google.posted = [("A dor de PERDER um carro especial", "PT40S")]  # OLD0: public Short on YouTube

    def route(request):
        return supo(request) if request.url.host == "127.0.0.1" else google(request)

    real_client = httpx.Client
    monkeypatch.setattr(ytupload.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(route)))
    monkeypatch.setattr(instagram_queue.hosting, "public_urls",
                        lambda files, *a, **k: contextlib.nullcontext([f"https://tmp/{Path(f).name}" for f in files]))
    ig = FakeInstagram()
    ig.account = lambda: type("A", (), {"user_id": "1", "username": "me", "page_name": ""})()
    ig.facebook = True
    ig.page_token_found = False
    ig.recent_media = lambda limit=100: []
    monkeypatch.setattr(cli, "Instagram", lambda *a, **k: ig)
    assert main(["instagram-post", "--env", str(env)]) == 0
    assert len(ig.reels) == 1 and ig.reels[0][1].startswith("A dor de PERDER um carro especial")
    state = json.loads((tmp_path / "data" / "state.json").read_text())
    assert state["instagram_posted"] == {"supoclip/t1/c1": "M1"}  # c2 is still private on YouTube
    assert main(["instagram-post", "--env", str(env)]) == 0
    assert len(ig.reels) == 1  # not posted twice


def test_instagram_never_reposts_after_lost_answer(tmp_path: Path, monkeypatch):
    """Instagram published but the answer was lost: the retry must not post it again."""
    import contextlib
    monkeypatch.setattr(instagram_queue.hosting, "public_urls",
                        lambda files, *a, **k: contextlib.nullcontext([f"https://tmp/{Path(f).name}" for f in files]))
    queue = tmp_path / "q"
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    now = datetime(2026, 12, 8, 12, 0).astimezone()
    instagram_queue.enqueue(queue, "k", video, "T", "", None)
    ig = FakeInstagram()
    ig.published_containers = set()

    def lost(container):
        ig.published_containers.add(container)
        raise instagram_queue.InstagramError("timeout")
    ig.publish = lost
    poster = instagram_queue.Poster(ig, "cloudflared", tmp_path, log=lambda m: None)
    marks = {}
    instagram_queue.post_due(poster, queue, now, lambda m: None, marks.__setitem__)
    assert marks == {}
    ig.publish = lambda c: (_ for _ in ()).throw(AssertionError("posted twice"))
    instagram_queue.post_due(poster, queue, now, lambda m: None, marks.__setitem__)
    assert marks == {"k": "already:C1"} and instagram_queue.waiting(queue) == []


def test_posted_index_reads_caption_from_first_comment():
    ig = FakeInstagram()
    ig.recent_media = lambda limit=100: [{"id": "M9", "caption": "", "permalink": "https://ig/9"}]
    ig.first_comment = lambda media_id: "A ORIGEM grega da PALAVRA IDIOTA\n\nDesc"
    index = instagram_queue.posted_index(ig, None, log=lambda m: None)
    assert index.find({"title": "A origem grega da palavra idiota"}) == "https://ig/9"


def test_locked_channel_refuses_other_channel(tmp_path: Path):
    secret = write_client(tmp_path)
    token = tmp_path / "data" / "youtube_token.json"
    write_token(token)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")
    fake = FakeGoogle()
    other = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)),
                             channel_id="UCother")
    with pytest.raises(ytupload.WrongChannel):
        other.upload(video, ytupload.read_item(video, []).body("private", "27", False), log=lambda m: None)
    assert fake.received == b""  # nothing was sent
    right = ytupload.YouTube(secret, token, client=httpx.Client(transport=httpx.MockTransport(fake)),
                             channel_id="UCx")
    assert right.upload(video, ytupload.read_item(video, []).body("private", "27", False), log=lambda m: None) == "VID123"


def test_supoclip_min_score_and_missing_skip_list(tmp_path: Path):
    from ytuploader import supoclip
    fake = FakeSupoClip()
    sc = supoclip.SupoClip("http://127.0.0.1:8000", "KEY", client=httpx.Client(transport=httpx.MockTransport(fake)))
    logs = []
    found = supoclip.fetch_new(sc, tmp_path, {}, log=logs.append, max_seconds=90, min_score=80)
    assert [key for _, key in found] == ["supoclip/t1/c2"]  # c1 has no score: not posted
    assert any("score under 80" in line for line in logs)
    assert supoclip.blocked(sc, 80) == (set(), {"supoclip/t1/c1", "supoclip/t1/c3"})

    def old(request):  # SupoClip not rebuilt: no "Don't post" list
        return httpx.Response(404) if request.url.path.endswith("/post-skips") else fake(request)
    sc = supoclip.SupoClip("http://127.0.0.1:8000", "KEY", client=httpx.Client(transport=httpx.MockTransport(old)))
    with pytest.raises(supoclip.SupoClipError, match="Rebuild"):
        supoclip.fetch_new(sc, tmp_path, {}, log=lambda m: None)


def test_supoclip_fetch_limit(tmp_path: Path):
    from ytuploader import supoclip
    fake = FakeSupoClip()
    sc = supoclip.SupoClip("http://127.0.0.1:8000", "KEY", client=httpx.Client(transport=httpx.MockTransport(fake)))
    found = supoclip.fetch_new(sc, tmp_path, {}, log=lambda m: None, limit=1)
    assert len(found) == 1
    assert sum(1 for c in fake.calls if c.endswith("/file")) == 1  # the others are not downloaded


def test_cover_prefers_thumbnail_then_sharp_frame():
    from ytuploader import cover
    size = cover.W * cover.H
    flat = bytes([100]) * size
    noisy = bytes((i * 37) % 256 for i in range(size))
    other = bytes((i * 91 + 7) % 256 for i in range(size))
    frames = [flat] * 4 + [noisy] * 3 + [flat] * 3 + [other] * 3 + [flat] * 4
    index, why = cover.choose(frames, thumbnail=other)
    assert frames[index] == other and "thumbnail" in why
    index, why = cover.choose(frames)
    assert frames[index] != flat and "sharpest" in why
