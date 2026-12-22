"""Play a video from the phone without copying it first.

A tiny web server on this computer turns the player's "give me bytes X to Y" into reads over ADB.
It listens on 127.0.0.1 only, and every address contains a random key.
"""
from __future__ import annotations

import re
import secrets
import shlex
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .adb import _NO_WINDOW, Phone

BLOCK = 2 ** 18


class Streamer:
    def __init__(self):
        self.files: dict[str, tuple[Phone, str, int, str]] = {}
        files = self.files

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_HEAD(self):
                self.answer(False)

            def do_GET(self):
                self.answer(True)

            def answer(self, body: bool):
                known = files.get(self.path.strip("/").split("/")[0])
                if not known:
                    self.send_error(404)
                    return
                phone, path, size, mime = known
                start, end, m = 0, size - 1, re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
                if m and (m[1] or m[2]):
                    start = int(m[1]) if m[1] else max(0, size - int(m[2]))
                    end = min(end, int(m[2])) if m[1] and m[2] else end
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                self.send_response(206 if m else 200)
                self.send_header("Content-Type", mime or "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if m:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if body:
                    self.copy(phone, path, start, end - start + 1)

            def copy(self, phone, path, start, left):
                skip = start % BLOCK
                command = f"dd if={shlex.quote(path)} bs={BLOCK} skip={start // BLOCK} 2>/dev/null"
                p = subprocess.Popen([phone.adb.path, "-s", phone.serial, "exec-out", command],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=_NO_WINDOW)
                try:
                    while left > 0:
                        chunk = p.stdout.read1(65536)
                        if not chunk:
                            self.close_connection = True  # the phone went away
                            break
                        if skip:
                            skip, chunk = max(0, skip - len(chunk)), chunk[skip:]
                        chunk = chunk[:left]
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except OSError:
                    self.close_connection = True  # the player jumped elsewhere or closed
                finally:
                    p.kill()
                    p.stdout.close()
                    p.wait()

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_):
                pass
        self.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, phone: Phone, path: str, size: int, mime: str = "") -> str:
        key = secrets.token_urlsafe(18)
        self.files.clear()  # only what is on screen stays reachable
        self.files[key] = (phone, path, size, mime)
        return f"http://127.0.0.1:{self.server.server_port}/{key}/video"

    def close(self):
        self.files.clear()
        self.server.shutdown()
        self.server.server_close()
