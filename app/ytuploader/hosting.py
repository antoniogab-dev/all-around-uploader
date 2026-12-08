"""Makes a local video reachable by Instagram for a few minutes.

Instagram's API (with Instagram Login) only accepts a public video URL, so we
need the file online while Instagram fetches it. Two ways:

- "cloudflared" (default): a free Cloudflare Quick Tunnel opens a temporary
  https://xxxx.trycloudflare.com address that points to a tiny server on this
  PC, which serves only that one file under a random secret path. When the
  post is done the tunnel closes and the address stops working. No account and
  no third party keeps the file.
- "litterbox": uploads the file to litterbox.catbox.moe, a free host that
  deletes it after 1 hour. Simpler, but the file sits on someone else's server.
"""

from __future__ import annotations

import contextlib
import http.server
import platform
import re
import secrets
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import quote

import httpx

CLOUDFLARED_RELEASES = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
LITTERBOX_API = "https://litterbox.catbox.moe/resources/internals/api.php"
_TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


# -- tiny file server ------------------------------------------------------------------
def _make_handler(files: dict[str, Path]):
    class FilesHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _range(self, size: int) -> tuple[int, int] | None:
            header = self.headers.get("Range", "")
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
            if not match or (not match.group(1) and not match.group(2)):
                return None
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                start, end = max(0, size - int(match.group(2))), size - 1
            if start >= size:
                return None
            return start, min(end, size - 1)

        def _serve(self, body: bool) -> None:
            file_path = files.get(self.path.split("?")[0])
            if file_path is None:
                self.send_error(404)
                return
            size = file_path.stat().st_size
            content_type = "image/jpeg" if file_path.suffix.lower() in {".jpg", ".jpeg"} else "video/mp4"
            byte_range = self._range(size)
            start, end = byte_range or (0, size - 1)
            self.send_response(206 if byte_range else 200)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if byte_range:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if not body:
                return
            with file_path.open("rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1024 * 256, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

        def do_GET(self):
            self._serve(body=True)

        def do_HEAD(self):
            self._serve(body=False)

    return FilesHandler


@contextlib.contextmanager
def serve_files(file_paths: list[Path]) -> Iterator[tuple[int, list[str]]]:
    """Serves the files on 127.0.0.1 at a random port, each under its own secret path."""
    paths = [f"/{secrets.token_urlsafe(24)}/{quote(p.name)}" for p in file_paths]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(dict(zip(paths, file_paths))))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], paths
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def serve_file(file_path: Path) -> Iterator[tuple[int, str]]:
    with serve_files([file_path]) as (port, paths):
        yield port, paths[0]


# -- cloudflared -----------------------------------------------------------------------
def _cloudflared_asset() -> tuple[str, str]:
    system, machine = platform.system().lower(), platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64"
    if system == "windows":
        return f"cloudflared-windows-{arch}.exe", "cloudflared.exe"
    if system == "darwin":
        return f"cloudflared-darwin-{arch}.tgz", "cloudflared"
    return f"cloudflared-linux-{arch}", "cloudflared"


def find_cloudflared(bin_dir: Path, log: Callable[[str], None] = print) -> Path:
    """cloudflared from the PATH, or downloads Cloudflare's official build once into data/bin."""
    found = shutil.which("cloudflared")
    if found:
        return Path(found)
    asset, name = _cloudflared_asset()
    target = bin_dir / name
    if target.exists():
        return target
    bin_dir.mkdir(parents=True, exist_ok=True)
    log("Downloading cloudflared from Cloudflare (first time only)...")
    download = bin_dir / asset
    with httpx.stream("GET", CLOUDFLARED_RELEASES + asset, follow_redirects=True, timeout=120) as response:
        response.raise_for_status()
        with download.open("wb") as f:
            for chunk in response.iter_bytes():
                f.write(chunk)
    if asset.endswith(".tgz"):
        with tarfile.open(download) as tar:
            tar.extract("cloudflared", bin_dir, filter="data")
        download.unlink()
    else:
        download.replace(target)
    target.chmod(0o755)
    return target


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def cloudflared_urls(file_paths: list[Path], bin_dir: Path, log: Callable[[str], None] = print,
                     start_timeout: float = 90) -> Iterator[list[str]]:
    binary = find_cloudflared(bin_dir, log)
    with serve_files(file_paths) as (port, secret_paths):
        process = subprocess.Popen(
            [str(binary), "tunnel", "--no-autoupdate", "--metrics", f"127.0.0.1:{_free_port()}",
             "--url", f"http://127.0.0.1:{port}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        found: list[str] = []
        output: list[str] = []

        def read_output():
            for line in process.stderr:  # type: ignore[union-attr]
                output.append(line)
                match = _TUNNEL_URL.search(line)
                if match and not found:
                    found.append(match.group(0))

        threading.Thread(target=read_output, daemon=True).start()
        try:
            deadline = time.monotonic() + start_timeout
            while not found and time.monotonic() < deadline and process.poll() is None:
                time.sleep(0.5)
            if not found:
                tail = "".join(output[-5:]).strip()
                raise RuntimeError(f"The cloudflared tunnel did not open. {tail}")
            public = [found[0] + path for path in secret_paths]
            _wait_reachable(public[0], deadline=time.monotonic() + start_timeout)
            log("Files available at a temporary address (Cloudflare).")
            yield public
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


def _wait_reachable(url: str, deadline: float) -> None:
    """A new tunnel takes a few seconds before the world can reach it."""
    while True:
        try:
            response = httpx.head(url, timeout=10)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("The temporary Cloudflare address did not respond in time.")
        time.sleep(2)


# -- litterbox ---------------------------------------------------------------------------
def litterbox_upload(file_path: Path, log: Callable[[str], None] = print) -> str:
    log(f"Uploading {file_path.name} to litterbox (deleted automatically after 1 hour)...")
    with file_path.open("rb") as f:
        response = httpx.post(
            LITTERBOX_API,
            data={"reqtype": "fileupload", "time": "1h"},
            files={"fileToUpload": (file_path.name, f, "image/jpeg" if file_path.suffix.lower() == ".jpg" else "video/mp4")},
            timeout=600,
        )
    response.raise_for_status()
    url = response.text.strip()
    if not url.startswith("https://"):
        raise RuntimeError(f"litterbox did not accept the file: {url[:200]}")
    return url


@contextlib.contextmanager
def public_urls(file_paths: list[Path], method: str, bin_dir: Path,
                log: Callable[[str], None] = print) -> Iterator[list[str]]:
    """Puts the files online for as long as the `with` block runs. Yields one URL per file."""
    if not file_paths:
        yield []
        return
    if method == "litterbox":
        yield [litterbox_upload(path, log) for path in file_paths]
        return
    # Cloudflare's free quick tunnels sometimes refuse new tunnels for a while
    # (error 429, "too many requests"). Try a couple more times, then fall back
    # to litterbox so the post still goes out.
    stack = contextlib.ExitStack()
    urls = None
    with stack:
        for attempt in range(1, 4):
            try:
                urls = stack.enter_context(cloudflared_urls(file_paths, bin_dir, log))
                break
            except Exception as error:
                log(f"Cloudflare temporary address failed (try {attempt} of 3): {str(error).strip().splitlines()[-1][:200]}")
                if attempt < 3:
                    time.sleep(20 * attempt)
        if urls is None:
            log("Using litterbox instead for this post.")
            urls = [litterbox_upload(path, log) for path in file_paths]
        yield urls


@contextlib.contextmanager
def public_url(file_path: Path, method: str, bin_dir: Path, log: Callable[[str], None] = print) -> Iterator[str]:
    with public_urls([file_path], method, bin_dir, log) as urls:
        yield urls[0]
