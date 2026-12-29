"""Workflow UI server: diagrams of recordings, procedures and workflows, and runs live.

    hermes-teach ui [--port 8765] [--host 127.0.0.1] [--dir DIR] [--recordings DIR] [--token SECRET]

Standard library only (``http.server``), so it runs on the Windows PC, the VM
and in CI without new dependencies. It only reads: YAML from the library, the
recordings, the live journals and the screenshots those files point to.
Screenshots are served by opaque ids the server handed out itself, never by a
path from the request. By default it listens on 127.0.0.1; for the phone use
``--host`` with the Tailscale address and a ``--token``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from hermes_teach.graph import (
    is_trajectory,
    procedure_graph,
    recording_graph,
    trajectory_graph,
    workflow_graph,
)
from hermes_teach.live import list_runs, read_journal, summarize
from hermes_teach.procedure import Procedure, ProcedureError
from hermes_teach.workflow import Library, Workflow

STATIC = Path(__file__).parent / "static"
_IMG = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class UIState:
    def __init__(self, home: Path, library: Library, recording_dirs: list[Path], token: str = "") -> None:
        self.home = home
        self.live = home / "live"
        self.library = library
        self.recording_dirs = recording_dirs
        self.token = token
        self._files: dict[str, str] = {}
        self._lock = threading.Lock()

    # -- screenshots: only files a graph or journal pointed to -------------------------
    def file_url(self, path: str) -> str:
        if not path:
            return ""
        p = Path(path)
        if p.suffix.lower() not in _IMG or not p.is_file():
            return ""
        key = hashlib.sha256(str(p.resolve()).encode()).hexdigest()[:24]
        with self._lock:
            self._files[key] = str(p.resolve())
        return f"/shot/{key}{p.suffix.lower()}"

    def file_for(self, key: str) -> str | None:
        with self._lock:
            return self._files.get(key.split(".")[0])

    def publish_graph(self, g: dict[str, Any]) -> dict[str, Any]:
        for n in g.get("nodes", {}).values():
            for k in ("screenshot", "before"):
                if n.get(k):
                    n[k] = self.file_url(n[k])
        return g

    # -- library ------------------------------------------------------------------
    def _yaml_files(self, sub: str) -> list[Path]:
        out: list[Path] = []
        for d in self.library.dirs:
            for base in (d / sub, d):
                if base.is_dir():
                    out += sorted(base.glob("*.y*ml"))
        sd = self.library.skills_dir
        if sd.is_dir():
            out += sorted(sd.glob(f"*/{sub[:-1]}.yaml"))
        seen, uniq = set(), []
        for p in out:
            r = p.resolve()
            if r not in seen:
                seen.add(r)
                uniq.append(p)
        return uniq

    def catalog(self) -> dict[str, Any]:
        wfs, procs = [], []
        for p in self._yaml_files("workflows") + self._yaml_files("procedures"):
            try:
                import yaml
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(data, dict) or not data.get("name") or not data.get("steps"):
                continue
            entry = {"name": data["name"], "description": str(data.get("description", ""))[:200],
                     "path": str(p), "steps": len(data.get("steps") or [])}
            is_wf = any(isinstance(s, dict) and "uses" in s for s in data["steps"])
            (wfs if is_wf else procs).append(entry)
        recs = []
        for d in self.recording_dirs:
            if not d.is_dir():
                continue
            for p in sorted(d.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
                try:
                    with open(p, encoding="utf-8") as f:
                        first = json.loads(f.readline() or "{}")
                except (OSError, ValueError):
                    continue
                if first.get("kind") == "mark" and (first.get("data") or {}).get("mark") == "start":
                    recs.append({"name": p.stem, "path": str(p), "description": "nagranie",
                                 "modified": p.stat().st_mtime})
            for t in sorted(d.iterdir()):
                if t.is_dir() and is_trajectory(t):
                    recs.append({"name": t.name, "path": str(t), "description": "trajektoria agenta (cua-driver)",
                                 "modified": t.stat().st_mtime})
        return {"workflows": wfs, "procedures": procs, "recordings": recs}

    def _allowed(self, path: str) -> Path:
        """A library or recording path the catalog lists (requests can't name arbitrary files)."""
        cat = self.catalog()
        for group in cat.values():
            for e in group:
                if e["path"] == path:
                    return Path(path)
        raise PermissionError(path)

    def graph(self, kind: str, ref: str) -> dict[str, Any]:
        if kind == "recording":
            p = self._allowed(ref)
            g = trajectory_graph(p) if p.is_dir() else recording_graph(p)
        elif kind == "procedure":
            p = Path(ref) if ref.endswith((".yaml", ".yml")) else self.library._find(ref, "procedure")
            if ref.endswith((".yaml", ".yml")):
                self._allowed(ref)
            g = procedure_graph(Procedure.load(p), p)
            g["path"] = str(p)
        elif kind == "workflow":
            p = Path(ref) if ref.endswith((".yaml", ".yml")) else self.library._find(ref, "workflow")
            if ref.endswith((".yaml", ".yml")):
                self._allowed(ref)
            g = workflow_graph(Workflow.load(p), self.library)
            g["path"] = str(p)
        else:
            raise ValueError(kind)
        return self.publish_graph(g)

    # -- runs ---------------------------------------------------------------------
    def runs(self) -> list[dict[str, Any]]:
        return list_runs(self.live, limit=60)

    def run(self, run_id: str, since: int = 0) -> dict[str, Any]:
        if not run_id.replace("-", "").isalnum():
            raise PermissionError(run_id)
        events = read_journal(self.live / f"{run_id}.jsonl")
        if not events:
            raise FileNotFoundError(run_id)
        state = summarize(events)
        for n in state["nodes"].values():
            if n.get("screenshot"):
                n["screenshot"] = self.file_url(n["screenshot"])
        out: dict[str, Any] = {"state": state, "next": len(events),
                               "events": [{k: v for k, v in e.items() if k != "graph"} for e in events[max(since, 1):]]}
        for e in out["events"]:
            if e.get("screenshot"):
                e["screenshot"] = self.file_url(e["screenshot"])
        if since == 0:
            out["graph"] = self.publish_graph(json.loads(json.dumps(events[0].get("graph") or {})))
        children = []
        for r in self.runs():
            if (r.get("parent") or {}).get("run_id") == run_id:
                children.append({k: r[k] for k in ("run_id", "kind", "name", "status", "current_titles", "progress")}
                                | {"node": r["parent"]["node"]})
        out["children"] = children
        return out


def make_handler(state: UIState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "hermes-teach-ui"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet; the UI polls every second
            if os.environ.get("HERMES_TEACH_UI_LOG"):
                super().log_message(fmt, *args)

        def _authorized(self, q: dict[str, list[str]]) -> bool:
            if not state.token:
                return True
            given = (q.get("token") or [""])[0]
            cookie = self.headers.get("Cookie", "")
            for part in cookie.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "hermes_teach_token":
                    given = given or v
            return hmac.compare_digest(given, state.token)

        def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if "Cache-Control" not in (extra or {}):
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False, default=str).encode()
            self._send(code, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if not self._authorized(q):
                self._send(401, "Brak dostępu: dodaj ?token=… do adresu.".encode(), "text/plain; charset=utf-8")
                return
            extra = {}
            if state.token and q.get("token"):
                extra["Set-Cookie"] = f"hermes_teach_token={q['token'][0]}; HttpOnly; SameSite=Strict; Path=/"
            try:
                if u.path in ("/", "/index.html"):
                    self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8", extra)
                elif u.path.startswith("/static/"):
                    name = u.path[len("/static/"):]
                    f = STATIC / name
                    if "/" in name or ".." in name or not f.is_file():
                        raise FileNotFoundError(name)
                    self._send(200, f.read_bytes(), (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8")
                elif u.path == "/api/library":
                    self._json(state.catalog())
                elif u.path == "/api/graph":
                    self._json(state.graph((q.get("kind") or [""])[0], (q.get("ref") or [""])[0]))
                elif u.path == "/api/runs":
                    self._json(state.runs())
                elif u.path.startswith("/api/runs/"):
                    self._json(state.run(u.path.rsplit("/", 1)[1], int((q.get("since") or ["0"])[0])))
                elif u.path.startswith("/shot/"):
                    f = state.file_for(u.path[len("/shot/"):])
                    if not f or not Path(f).is_file():
                        raise FileNotFoundError(u.path)
                    self._send(200, Path(f).read_bytes(), mimetypes.guess_type(f)[0] or "application/octet-stream",
                               {"Cache-Control": "private, max-age=3600"})
                else:
                    raise FileNotFoundError(u.path)
            except PermissionError:
                self._json({"error": "niedozwolona ścieżka"}, HTTPStatus.FORBIDDEN)
            except FileNotFoundError:
                self._json({"error": "nie znaleziono"}, HTTPStatus.NOT_FOUND)
            except (ProcedureError, ValueError) as e:
                self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
            except BrokenPipeError:
                pass

    return Handler


def serve(state: UIState, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(state))
    srv.daemon_threads = True
    return srv
