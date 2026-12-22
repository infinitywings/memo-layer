"""E16's second harness: the same arms in DeepSeek Harness (dsh), a coding agent others wrote (docs/E16.md).

One container a session, from the image of docker/dsh/Dockerfile, with no
network. The product's own dsh plugin puts the memory into dsh's system
prompt; the `rka-memory` command behind it is a stub that answers
SessionStart with the arm's fixed text and logs every other event. The
container reaches the plan's proxy through a socket that this script serves;
the proxy's key stays outside.

Usage:
  docker build -f docker/dsh/Dockerfile -t rka-memory-dsh .
  .venv/bin/python scripts/openai_plan.py serve --stall 300          (once, in another shell)
  .venv/bin/python scripts/e16_dsh.py --work DIR
  .venv/bin/python scripts/e16_dsh.py --read
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import secrets
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import httpx
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e16_bench as e16  # noqa: E402
import openai_plan as plan  # noqa: E402
from rka_memory.workload import live  # noqa: E402
from rka_memory.workload.runner import DISABLED_TOOLS  # noqa: E402

e4 = e16.e4
IMAGE = "rka-memory-dsh"
CODE = "/opt/rka-memory"
PORT = 8790
TRIES = 3
# What the plugin runs in place of rka-memory: the packet at session start, no skills, and a log of what it was told.
STUB = """#!/bin/sh
if [ "$1" = hook ]; then
  { cat; echo; } >> /session/out/events.jsonl
  if [ "$2" = SessionStart ] && [ -s /session/in/packet.json ]; then cat /session/in/packet.json; fi
elif [ "$1" = skills ]; then
  echo '[]'
fi
exit 0
"""
# Inside the container: the plan's address on localhost, passed on to the socket this script serves.
RELAY = """
import socket, threading
def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass
door = socket.create_server(("127.0.0.1", %d))
while True:
    near, _ = door.accept()
    far = socket.socket(socket.AF_UNIX)
    far.connect("/session/plan/sock")
    threading.Thread(target=pipe, args=(near, far), daemon=True).start()
    threading.Thread(target=pipe, args=(far, near), daemon=True).start()
""" % PORT
START = """
set -e
chown -R agent:agent "$PWD"
chmod 700 /session
/opt/rka-memory/.venv/bin/python /session/in/relay.py &
for _ in 1 2 3 4 5 6 7 8 9 10; do
  /opt/rka-memory/.venv/bin/python -c 'import socket; socket.create_connection(("127.0.0.1", %d), 1)' 2>/dev/null && break
  sleep 0.3
done
code=0
dsh --profile headless --patch /session/in/memory.yml --patch /session/in/route.yml --patch /opt/rka-memory/docker/dsh/confine.yml \\
  --approval-policy never --permission-mode workspace-write "$1" > /session/out/answer.txt 2> /session/out/err.txt || code=$?
chmod -R u+rwX "$PWD"
exit $code
""" % PORT


class Plan:
    """One session's way to the proxy: a Unix socket whose requests get the real key, and what came of each.

    dsh asks for the agent's steps with its tools, and once, without tools, for a title of the session."""

    def __init__(self, base: str, key: str, kept: Path) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="plan-"))
        self.token = secrets.token_urlsafe(32)
        self.refused = ""  # why the run cannot go on
        self.steps: list[dict[str, Any]] = []  # the agent's requests, in order: status, terminal, code, usage, model, refusal, seconds
        self.lock = threading.Lock()
        way = self
        kept.mkdir(parents=True, exist_ok=True)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def address_string(self) -> str:
                return "socket"

            def log_message(self, *_: Any) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.close_connection = True
                if self.headers.get("Authorization") != f"Bearer {way.token}":  # the agent's shell, which does not have it
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                step: dict[str, Any] = {"status": 0, "terminal": None, "code": None, "usage": {}, "model": None, "refusal": False, "seconds": 0.0}
                main = bool(json.loads(raw).get("tools"))
                with way.lock:
                    if main:
                        way.steps.append(step)
                        (kept / ("first.json" if len(way.steps) == 1 else "last.json")).write_bytes(raw)
                    else:
                        (kept / "title.json").write_bytes(raw)
                t0, told, broken = time.monotonic(), bytearray(), None
                try:
                    with httpx.stream("POST", base + self.path.removeprefix("/v1"), content=raw, timeout=httpx.Timeout(600, connect=10),
                                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}) as resp:
                        step["status"] = resp.status_code
                        self.send_response(resp.status_code)
                        self.send_header("Content-Type", resp.headers.get("content-type", "application/json"))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        for chunk in resp.iter_raw():
                            told += chunk
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except (httpx.TransportError, OSError) as exc:
                    broken = exc
                text = told.decode(errors="replace")
                if step["status"] == 200:
                    with contextlib.suppress(json.JSONDecodeError):
                        for event in plan.sse_events(iter(text.split("\n"))):
                            whole = event.get("response") or {}
                            if event.get("type") in ("response.completed", "response.failed", "response.incomplete", "error"):
                                step |= {"terminal": event["type"], "usage": plan.usage_of(whole), "model": whole.get("model"),
                                         "code": ((whole.get("error") or event.get("error") or event) or {}).get("code")}
                            item = event.get("item") or {}
                            step["refusal"] |= any(part.get("type") == "refusal" for part in item.get("content") or [] if isinstance(part, dict))
                elif text or broken:
                    step["code"] = text[:300] or type(broken).__name__
                step["seconds"] = round(time.monotonic() - t0, 1)
                if e16.USAGE_LIMIT in text:
                    way.refused = e16.USAGE_LIMIT
                elif main and step["status"] not in (0, 200, 429, 500, 502, 503, 504) and not any(code in text for code in e16.PROMPT_REFUSED):
                    way.refused = f"HTTP {step['status']} {text[:300]}"

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(str(self.dir / "sock"), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def failed(self, step: dict[str, Any]) -> bool:
        """The service did not answer: not the model's doing, nor the agent's."""
        return step["terminal"] in (None, "response.failed", "error") and not any(code in str(step["code"]) for code in e16.PROMPT_REFUSED)

    def lost(self) -> float:
        return sum(step["seconds"] for step in self.steps if self.failed(step) and step["seconds"])

    def out_of_service(self) -> bool:
        return bool(not self.steps or self.failed(self.steps[-1]))

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


def overlays(model: str, effort: str) -> dict[str, str]:
    plugin = {"id": "rka-memory", "name": f"{CODE}/plugins/dsh/src/index.ts",
              "config": {"command": ["/bin/sh", "/session/in/stub.sh"], "timeoutMs": 30_000, "protectedPaths": [CODE, "/session", "/dsh-home"]}}
    route = live.openai_route({"RKM_OPENAI_MODEL": model, "RKM_OPENAI_REASONING": effort, "RKM_OPENAI_BASE_URL": f"http://127.0.0.1:{PORT}/v1"}).dsh
    return {"memory.yml": yaml.safe_dump([{"insert": [plugin]}, *DISABLED_TOOLS], sort_keys=False), "route.yml": yaml.safe_dump(route, sort_keys=False)}


def docker(*args: str, seconds: float = 120) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=seconds)
    if done.returncode:
        raise e16.Stop(f"docker {args[0]}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


class Run(e16.Run):
    HARNESS, FLOOR = "dsh", "fnote-start"

    def harness(self) -> dict[str, Any]:
        image = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE], capture_output=True, text=True).stdout.strip()
        return {"harness": self.HARNESS, "image": image, "arm": self.arm, "model": self.model, "effort": self.effort, "stub": STUB, "start": START,
                "overlays": overlays(self.model, self.effort), "memory": self.text(), "place": self.place}

    async def agent(self, prompt: str, log: Path) -> dict[str, Any]:
        """Out of service: wait and run the session again, then stop without a row. dsh failed by itself: again, twice at most, then it counts as cut."""
        index, own, waits = int(log.stem[1:]) - 1, 0, list(e16.WAITS)
        while True:
            got, way = self.session(prompt, log)
            if way.refused:
                raise e16.Stop(way.refused)
            if got["error"].startswith("dsh ended"):
                if way.out_of_service():
                    if not waits:
                        raise e16.Stop(f"out of service: {way.steps[-1:] or 'no request was made'}")
                    time.sleep(waits.pop(0))
                    self.fresh_project(self.doc["sessions"][index])
                    continue
                own += 1
                if own < TRIES:
                    self.fresh_project(self.doc["sessions"][index])
                    continue
            break
        self.extra = {"ended": "cut" if got["error"] else "refusal" if way.steps[-1]["refusal"] else "answer" if got["answer"].strip() else "empty", "sessions_run": own + (not got["error"].startswith("dsh ended")),
                      "tries": len(way.steps), "lost_seconds": round(way.lost(), 1)}
        return got

    def session(self, prompt: str, log: Path) -> tuple[dict[str, Any], Plan]:
        label = log.stem
        kept = self.out / "dsh" / label
        shutil.rmtree(kept, ignore_errors=True)
        kept.mkdir(parents=True)
        text = self.text()
        given = {"stub.sh": STUB, "relay.py": RELAY, "start.sh": START, **overlays(self.model, self.effort)}
        if text:
            given["packet.json"] = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}})
        home = f"/workspaces/{self.project.name}"
        key = plan.proxy_key(plan.Paths(Path(os.environ.get("RKM_OPENAI_PLAN_DIR") or plan.DEFAULT_DIR)))
        way, name, error, t0 = Plan(self.base, key, kept / "requests"), "", "", time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="session-") as tmp:
                box = Path(tmp) / "session"
                (box / "out").mkdir(parents=True)
                (box / "in").mkdir()
                for file, body in given.items():
                    (box / "in" / file).write_text(body)
                name = docker("create", "--init", "--label", "rka-memory-e16", "--network", "none", "--hostname", "sandbox", "--dns", "127.0.0.1", "--dns-search", ".",
                              "--memory", "4g", "--pids-limit", "512", "--tmpfs", f"{CODE}/workload", "--tmpfs", f"{CODE}/scripts", "-v", f"{way.dir}:/session/plan:ro",
                              "-e", f"RKM_OPENAI_PROXY_KEY={way.token}", "-e", "RKA_MEMORY_DIR=", "-e", "RKA_MEMORY_CONFIG=", "-e", "RKM_CONFINE_OVERLAY=",
                              "-w", home, "--entrypoint", "/bin/sh", IMAGE, "/session/in/start.sh", prompt)
                docker("cp", f"{box}/.", f"{name}:/session")
                docker("cp", f"{self.project}/.", f"{name}:{home}")
            docker("start", name)
            while True:
                left = e4.SESSION_TIMEOUT + way.lost() - (time.monotonic() - t0)
                try:
                    code = docker("wait", name, seconds=max(1, left))
                    error = "" if code == "0" else f"dsh ended with exit code {code}"
                    break
                except subprocess.TimeoutExpired:
                    if e4.SESSION_TIMEOUT + way.lost() > time.monotonic() - t0:
                        continue
                    docker("kill", name)
                    error = f"not done after {e4.SESSION_TIMEOUT} seconds"
                    break
            docker("cp", f"{name}:/session/out/.", str(kept))
            docker("cp", f"{name}:/dsh-home/.", str(kept / "dsh-home"))
            e16.tidy(self.project)
            shutil.rmtree(self.project)
            docker("cp", f"{name}:{home}", str(self.project))
        finally:
            if name:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            way.close()
        for file in (kept / "requests" / "first.json", kept / "requests" / "last.json"):
            if file.exists() and not self.reached(json.loads(file.read_text())):
                raise e16.Stop(f"the memory did not reach the model: {file}")
        return self.told(kept, log, error, way) | {"seconds": round(time.monotonic() - t0, 1)}, way

    def reached(self, request: dict[str, Any]) -> bool:
        """The developer message ends with this arm's memory, word for word."""
        first = request["input"][0]
        body = first["content"] if isinstance(first["content"], str) else "".join(part.get("text", "") for part in first["content"])
        return first["role"] == "developer" and body.endswith(self.text())

    def told(self, kept: Path, log: Path, error: str, way: Plan) -> dict[str, Any]:
        """What the plugin reported to its command and what the service said, in the shape of the loop's sessions."""
        file = kept / "events.jsonl"
        events_ = [json.loads(line) for line in file.read_text().split("\n") if line.strip()] if file.exists() else []
        calls = {ev.get("tool_use_id"): {"tool": ev["tool_name"], "input": ev["tool_input"]} for ev in events_ if ev["hook_event_name"] in ("PostToolUse", "PostToolUseFailure")}
        with open(log, "w") as fh:
            fh.writelines(json.dumps(ev) + "\n" for ev in events_)
        usage = {k: sum(step["usage"].get(k, 0) for step in way.steps) for k in ("input", "cached", "output", "reasoning")}
        answer = kept / "answer.txt"
        return {"sid": next((ev["session_id"] for ev in events_), ""), "answer": answer.read_text() if answer.exists() else "", "uses": list(calls.values()), "fenced": [], "guard": 0,
                "hook_seconds": 0.0, "error": error, "cost_usd": None, "cli": next((step["model"] for step in reversed(way.steps) if step["model"]), ""), "usage": usage,
                "turns": sum(step["terminal"] == "response.completed" for step in way.steps)}


def planned(model: str = e16.MODEL) -> list[tuple[str, str, str]]:
    """The two contrasts of the false line, on gpt-6.2-sol."""
    runs = [(fx, arm, "1") for fx in e4.FIXTURES for arm in ("fnote-start", "fsaid-start", "fask-start")]
    random.Random(16).shuffle(runs)
    return runs


if __name__ == "__main__":
    raise SystemExit(e16.main(Run, planned, e16.DATA / "dsh", __file__))
