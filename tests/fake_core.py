"""A small RKA Core for the sync tests, so that they run where none is
installed: the calls `init`, `sync` and `pull` make, with Core's answers. A
note sent twice comes back, one sent with other tags or text is a 409, and a
call that names no project is refused."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

OURS = "rka-memory event ledger"  # the description every version's `init` has given its project


class FakeCore:
    def __init__(self) -> None:
        self.projects: list[dict] = []
        self.notes: dict[str, list[dict]] = {}
        self.writes = 0
        # Every call in order: method, path and the project it named.
        self.calls: list[tuple[str, str, str | None]] = []

    def project(self, name: str, description: str) -> str:
        pid = f"prj_{len(self.projects):03d}"
        self.projects.append({"id": pid, "name": name, "description": description})
        self.notes[pid] = []
        return pid

    def events(self, pid: str) -> list[int]:
        return [json.loads(n["content"])["payload"]["n"] for n in self.notes[pid]]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        pid, path = req.headers.get("X-RKA-Project"), req.url.path
        self.calls.append((req.method, path, pid))
        if path == "/api/projects" and req.method == "GET":
            return httpx.Response(200, json=self.projects)
        body = json.loads(req.content) if req.method == "POST" else {}
        if path == "/api/projects":
            if any(p["name"] == body["name"] for p in self.projects):
                return httpx.Response(409, json={"detail": f"Project name '{body['name']}' already exists"})
            self.project(body["name"], body["description"])
            return httpx.Response(200, json=self.projects[-1])
        if not pid:
            return httpx.Response(422, json={"detail": "Project scope is required"})
        if pid not in self.notes:
            return httpx.Response(404, json={"detail": "no such project"})
        held = {n["request_id"]: n for n in self.notes[pid]}
        if path.startswith("/api/notes/write-receipts/"):
            return httpx.Response(200, json={"entry": held[path.rsplit("/", 1)[1]]})
        if req.method == "GET":
            at, size = int(req.url.params.get("offset", 0)), int(req.url.params["limit"])
            return httpx.Response(200, json=self.notes[pid][at : at + size])
        if body["request_id"] in held:
            return httpx.Response(201 if held[body["request_id"]] == body else 409, json={})
        self.writes += 1
        self.notes[pid].append(body)
        return httpx.Response(201, json=body)


@contextmanager
def served(fake: FakeCore) -> Iterator[str]:
    """The fake on a free local port, for tests that go through the config's
    `core.url` and a real connection, as a user's sync does."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            resp = fake(httpx.Request(self.command, f"http://core{self.path}", headers=dict(self.headers), content=sent))
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            self.wfile.write(resp.content)

        do_GET = do_POST = answer

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
