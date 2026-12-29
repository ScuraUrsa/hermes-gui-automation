"""Live run journal: what a running procedure or workflow is doing right now.

Every run (``hermes-teach run``, ``workflow run|trigger|watch``) appends events
to ``~/.hermes/teach/live/<run_id>.jsonl``; the workflow UI reads these files,
so it works across processes (a cron-started watcher, a run Hermes started,
the UI server) without a daemon or a socket::

    {"ev": "run", "run_id": ..., "kind": "workflow", "name": ..., "pid": ..., "parent": {...}, "graph": {...}}
    {"ev": "step", "node": "step:pay", "status": "running", "t": ...}
    {"ev": "step", "node": "ask:pay", "status": "waiting", "question": "..."}
    {"ev": "step", "node": "s4", "status": "ok", "screenshot": "/abs/path.png", "duration": 0.4}
    {"ev": "end", "status": "ok", "error": ""}

Statuses: running, waiting (for the user), ok, failed, skipped, cancelled.
Nested runs (a workflow step that runs a procedure) get their own journal
with ``parent: {"run_id", "node"}``. Nothing secret goes in: step texts stay in
the procedure, errors are already redacted by the runner.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

KEEP_RUNS = 200
MAX_SHOTS_MB = int(os.environ.get("HERMES_TEACH_LIVE_MAX_MB", "1024"))   # screenshots of finished runs, total


def live_dir(home: str | Path | None = None) -> Path:
    base = Path(home) if home else Path(os.environ.get("HERMES_TEACH_HOME", Path.home() / ".hermes" / "teach"))
    return base / "live"


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


class Journal:
    """Appends run events; every write is one line, flushed, so readers never wait for the run to finish."""

    def __init__(self, directory: str | Path, kind: str, name: str, graph: dict[str, Any] | None = None, *,
                 run_id: str | None = None, parent: dict[str, Any] | None = None, shots: bool = False,
                 meta: dict[str, Any] | None = None) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or new_run_id()
        self.path = self.dir / f"{self.run_id}.jsonl"
        self.kind, self.name = kind, name
        self.shots = shots
        self._lock = threading.Lock()
        self._closed = False
        self._write({"ev": "run", "run_id": self.run_id, "kind": kind, "name": name, "pid": os.getpid(),
                     "host": socket.gethostname(), "started": time.time(), "parent": parent or None,
                     "graph": graph or {}, **(meta or {})})
        prune(self.dir)

    @property
    def shots_dir(self) -> Path:
        d = self.dir / self.run_id
        d.mkdir(exist_ok=True)
        return d

    def _write(self, rec: dict[str, Any]) -> None:
        rec.setdefault("t", time.time())
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def step(self, node: str, status: str, **extra: Any) -> None:
        if self._closed:
            return
        self._write({"ev": "step", "node": node, "status": status,
                     **{k: v for k, v in extra.items() if v not in (None, "")}})

    def end(self, status: str, error: str = "") -> None:
        if not self._closed:
            self._write({"ev": "end", "status": status, "error": error})
            self._closed = True

    def child(self, kind: str, name: str, graph: dict[str, Any], node: str) -> "Journal":
        return Journal(self.dir, kind, name, graph, parent={"run_id": self.run_id, "node": node}, shots=self.shots)


# --- reading -----------------------------------------------------------------------
def read_journal(path: str | Path) -> list[dict[str, Any]]:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    break        # a line still being written
    except OSError:
        return []
    return out


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        # os.kill(pid, 0) would *terminate* the process on Windows; ask the kernel instead
        import ctypes
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259     # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def summarize(events: list[dict[str, Any]], same_host: str | None = None) -> dict[str, Any]:
    """Run state from its events: status, current node(s), per-node status, progress."""
    if not events or events[0].get("ev") != "run":
        return {}
    head = events[0]
    nodes: dict[str, dict[str, Any]] = {}
    end = None
    for e in events[1:]:
        if e.get("ev") == "step":
            n = nodes.setdefault(e["node"], {})
            n.update({k: v for k, v in e.items() if k not in ("ev", "node")})
        elif e.get("ev") == "end":
            end = e
    current = [k for k, v in nodes.items() if v.get("status") in ("running", "waiting")]
    if end is not None:
        status = end.get("status", "ok")
    else:
        local = head.get("host") == (same_host or socket.gethostname())
        status = "running" if (not local or pid_alive(int(head.get("pid") or 0))) else "interrupted"
        if status == "running" and any(nodes[c].get("status") == "waiting" for c in current):
            status = "waiting"
    graph = head.get("graph") or {}
    counted = {k for k, n in graph.get("nodes", {}).items()
               if n.get("type") not in ("start", "end", "trigger", "decision", "extract")}
    total = len(counted)
    finished = ("ok", "skipped", "failed", "cancelled")
    done = sum(1 for k, v in nodes.items() if k in counted and v.get("status") in finished)
    titles = [graph.get("nodes", {}).get(c, {}).get("title", c) for c in current]
    question = next((nodes[c].get("question") for c in current if nodes[c].get("question")), "")
    return {"run_id": head.get("run_id"), "kind": head.get("kind"), "name": head.get("name"),
            "status": status, "started": head.get("started"), "ended": end.get("t") if end else None,
            "error": (end or {}).get("error", ""), "parent": head.get("parent"), "host": head.get("host"),
            "current": current, "current_titles": titles, "question": question,
            "progress": [done, total], "nodes": nodes}


def list_runs(directory: str | Path, limit: int = 50) -> list[dict[str, Any]]:
    d = Path(directory)
    if not d.is_dir():
        return []
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        s = summarize(read_journal(f))
        if s:
            s.pop("nodes", None)
            out.append(s)
    return out


def _rm_shots(shots: Path) -> None:
    if shots.is_dir():
        for p in shots.iterdir():
            p.unlink()
        shots.rmdir()


def prune(directory: str | Path, keep: int = KEEP_RUNS, max_mb: int = MAX_SHOTS_MB) -> None:
    """Keep the newest ``keep`` journals (and their screenshot dirs) and at most ``max_mb`` of screenshots
    (oldest runs lose their pictures first, the journal stays); runs still going are never touched."""
    d = Path(directory)
    try:
        files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    budget = max_mb * 1024 * 1024
    for f in files[:keep]:
        shots = d / f.stem
        if not shots.is_dir():
            continue
        try:
            size = sum(p.stat().st_size for p in shots.iterdir())
            if budget - size < 0 and (read_journal(f) or [{}])[-1].get("ev") == "end":
                _rm_shots(shots)
            else:
                budget -= size
        except OSError:
            pass
    for f in files[keep:]:
        ev = read_journal(f)
        if ev and ev[-1].get("ev") != "end" and pid_alive(int(ev[0].get("pid") or 0)):
            continue
        try:
            f.unlink()
            _rm_shots(d / f.stem)
        except OSError:
            pass
