"""Current-user loopback service. Only the three designated snapshots are writable."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from threading import Lock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))  # Startup shortcut runs Python in isolated mode.
from psm.review_changes import PAGES, page_progress

RUNTIME = ROOT / "runtime"
HOST = "127.0.0.1"
PORT = 38471
LIMIT = 8_000_000


def replace(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def snapshot(page, value):
    _, version, batch = PAGES[page]
    if page == "phd":
        valid = value.get("version") == version and value.get("kind") == batch
        rows = value.get("review")
    else:
        valid = value.get("format") == version and value.get("batch") == batch
        rows = value.get("reviews")
    if not valid or not isinstance(rows, list):
        raise ValueError()
    ids = set()
    for row in rows:
        ident = row["id"]
        if not isinstance(ident, str) or not ident or ident in ids:
            raise ValueError()
        ids.add(ident)
        if page != "phd" and not all(isinstance(row.get(k), str) for k in ("state", "txt")):
            raise ValueError()
    return value


def provision(directory, port=PORT):
    directory.mkdir(exist_ok=True)
    key = directory / "review-sync.secret"
    if not key.exists():
        replace(key, secrets.token_bytes(32))
    secret = key.read_bytes()
    if len(secret) != 32:
        raise ValueError()
    tokens = {}
    script = (ROOT / "src/psm/review-sync.js").read_text("utf8")
    for page, (name, version, batch) in PAGES.items():
        tokens[page] = sha256(secret + page.encode()).hexdigest()
        path = directory / name
        if not path.exists():
            empty = (dict(version=version, kind=batch, choiceModel=2, review=[]) if page == "phd"
                     else dict(format=version, batch=batch, reviews=[]))
            replace(path, json.dumps(empty, indent=2).encode())
        config = json.dumps(dict(page=page, name=name, token=tokens[page], port=port))
        replace(directory / f"review-sync-{page}.js", script.replace("/*CONFIG*/", config).encode())
    return tokens


class ReviewServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, directory, port=PORT):
        super().__init__((HOST, port), Handler)
        self.directory = directory
        self.tokens = provision(directory, self.server_port)
        self.locks = {page: Lock() for page in PAGES}


class Handler(BaseHTTPRequestHandler):
    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # The browser can close a preflight connection while navigating.
            pass

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, result=None):
        raw = json.dumps(result, ensure_ascii=False).encode() if result is not None else b""
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "null")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Review-Key")
        self.send_header("Access-Control-Allow-Methods", "POST")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def allowed(self):
        return (self.headers.get("Origin") == "null" and
                self.headers.get("Host") == f"{HOST}:{self.server.server_port}" and
                self.path in {"/"+page for page in PAGES})

    def do_OPTIONS(self):
        self.reply(204 if self.allowed() else 403)

    def do_POST(self):
        page = self.path[1:]
        if not self.allowed() or not secrets.compare_digest(
                self.headers.get("X-Review-Key", "").encode(), self.server.tokens[page].encode()):
            return self.reply(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= LIMIT or self.headers.get_content_type() != "application/json":
                return self.reply(400)
            request = json.loads(self.rfile.read(size))
            with self.server.locks[page]:
                self.sync(page, request)
        except ConnectionError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            self.reply(422)

    def sync(self, page, request):
        path = self.server.directory / PAGES[page][0]
        if path.is_symlink() or path.stat().st_size > LIMIT:
            return self.reply(422)
        raw = path.read_bytes()
        current = snapshot(page, json.loads(raw.decode("utf-8-sig")))
        revision = sha256(raw).hexdigest()
        if "progress" in request:
            if request.get("progress") is not True or "data" in request:
                return self.reply(400)
            if request.get("revision") != revision:
                return self.reply(409)
            try:
                progress = page_progress(self.server.directory, page, current)
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
                return self.reply(503)
            if sha256(path.read_bytes()).hexdigest() != revision:
                return self.reply(409)
            return self.reply(200, dict(revision=revision, progress=progress))
        if "data" in request:
            if request["revision"] != revision:
                return self.reply(409)
            value = snapshot(page, request["data"])
            raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode()
            if len(raw) > LIMIT:
                return self.reply(413)
            if sha256(path.read_bytes()).hexdigest() != revision:
                return self.reply(409)
            replace(path, raw)
            return self.reply(200, dict(revision=sha256(raw).hexdigest()))
        self.reply(200, dict(revision=revision, data=current))


if __name__ == "__main__":
    with ReviewServer(RUNTIME) as server:
        server.serve_forever()
