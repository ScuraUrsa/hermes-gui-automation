"""Recordings, procedures and workflows as diagrams for the workflow UI.

The UI draws a flow top to bottom: bubbles for steps (with the screenshot the
recorder took), diamonds for ``when`` / ``if`` / ``confirm_when`` and branches
side by side. The builder returns plain JSON::

    {"kind": "procedure", "name": ..., "nodes": {id: {...}}, "flow": [...], "edges": [...]}

``flow`` is the structure the UI lays out: a list whose items are node ids or
``{"type": "branch", "id": <decision node>, "branches": [{"label", "cond",
"items": [...]}, ...]}``. ``edges`` is the same graph as a flat edge list for
other consumers (tests, exports). Node ids are what the live journal uses:
``s<i>`` for procedure step ``i`` (1-based), ``step:<id>`` / ``if:<id>`` /
``cw:<id>`` / ``ask:<id>`` for workflow steps.

Screenshots are absolute paths here (``screenshot``); the UI server swaps them
for URLs it is willing to serve.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from hermes_teach.events import Step, read_events
from hermes_teach.normalize import normalize, screenshots_dir
from hermes_teach.procedure import Procedure, ProcedureError, ProcStep

# --- labels (Polish UI) ------------------------------------------------------------
_KEY_NAMES = {"enter": "Enter", "tab": "Tab", "esc": "Esc", "escape": "Esc", "backspace": "Backspace",
              "delete": "Delete", "space": "Spacja", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win"}


def _q(text: str, n: int = 48) -> str:
    text = " ".join(str(text).split())
    return "„" + (text if len(text) <= n else text[: n - 1] + "…") + "”"


def _target_name(t: Any) -> str:
    if t.element_name:
        return _q(t.element_name, 40)
    if t.selector:
        return t.selector if len(t.selector) <= 40 else t.selector[:39] + "…"
    if t.window_title:
        return "w oknie " + _q(t.window_title, 32)
    if t.x is not None:
        return f"w punkcie ({t.x}, {t.y})"
    return ""


def step_title(action: str, target: Any, text: str = "", keys: list[str] | None = None, sensitive: bool = False,
               count: int = 1, button: str = "left") -> str:
    keys = keys or []
    shown = "••••••" if sensitive else _q(text, 32)
    name = _target_name(target)
    a = action.replace("browser.", "")
    if a == "click":
        verb = "Kliknij dwukrotnie" if count == 2 else ("Kliknij prawym" if button == "right" else "Kliknij")
        return f"{verb} {name}".strip()
    if a in ("type", "fill"):
        return f"Wpisz {shown}" + (f" w {name}" if name and not name.startswith("w ") else (f" {name}" if name else ""))
    if a in ("key", "hotkey", "press"):
        return "Naciśnij " + "+".join(_KEY_NAMES.get(k.lower(), k) for k in keys)
    if a == "scroll":
        return f"Przewiń {name}".strip()
    if a == "drag":
        return f"Przeciągnij {name}".strip()
    if a == "focus":
        return "Przejdź do okna " + _q(target.window_title or "?", 36)
    if a == "launch":
        return "Uruchom " + _q(text, 36)
    if a == "wait":
        return "Poczekaj"
    if a == "goto":
        return "Otwórz " + (target.url if len(target.url) <= 48 else target.url[:47] + "…")
    if a == "check":
        return f"Zaznacz {name}".strip()
    if a == "uncheck":
        return f"Odznacz {name}".strip()
    if a == "select":
        return f"Wybierz {shown} w {name}".strip()
    if a == "expect_text":
        return f"Sprawdź, czy jest tekst {shown}"
    return f"{action} {name}".strip()


_ACTION_KIND = {"click": "klik", "type": "tekst", "fill": "tekst", "key": "klawisz", "hotkey": "skrót",
                "press": "klawisz", "scroll": "przewijanie", "drag": "przeciąganie", "focus": "okno",
                "launch": "program", "wait": "czekanie", "goto": "strona", "check": "pole", "uncheck": "pole",
                "select": "lista", "expect_text": "sprawdzenie"}


def _action_kind(action: str) -> str:
    a = action.replace("browser.", "")
    return ("przeglądarka · " if action.startswith("browser.") else "") + _ACTION_KIND.get(a, a)


# --- conditions --------------------------------------------------------------------
def _parse(expr: str) -> ast.AST | None:
    try:
        return ast.parse(expr.strip(), mode="eval").body
    except SyntaxError:
        return None


def _negation_of(a: str, b: str) -> bool:
    """True if condition b is the plain negation of a (``x`` / ``not x``, ``x == 1`` / ``x != 1``)."""
    na, nb = _parse(a), _parse(b)
    if na is None or nb is None:
        return False
    for x, y in ((na, nb), (nb, na)):
        if isinstance(y, ast.UnaryOp) and isinstance(y.op, ast.Not) and ast.dump(y.operand) == ast.dump(x):
            return True
    if (isinstance(na, ast.Compare) and isinstance(nb, ast.Compare) and len(na.ops) == len(nb.ops) == 1
            and ast.dump(na.left) == ast.dump(nb.left)
            and ast.dump(na.comparators[0]) == ast.dump(nb.comparators[0])):
        ops = {type(na.ops[0]), type(nb.ops[0])}
        return ops in ({ast.Eq, ast.NotEq}, {ast.Lt, ast.GtE}, {ast.Gt, ast.LtE})
    return False


def _switch_var(expr: str) -> tuple[str, Any] | None:
    """``payment == 'card'`` -> ('payment', 'card')."""
    n = _parse(expr)
    if (isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], ast.Eq)
            and isinstance(n.comparators[0], ast.Constant)):
        try:
            return ast.unparse(n.left), n.comparators[0].value
        except Exception:  # noqa: BLE001
            return None
    return None


def humanize_condition(expr: str) -> str:
    """A short Polish reading of a condition for the diamond."""
    s = expr.strip()
    for a, b in ((" and ", " i "), (" or ", " lub "), ("not ", "nie "), (" == ", " = "), (" != ", " ≠ "),
                 (" >= ", " ≥ "), (" <= ", " ≤ "), ("True", "tak"), ("False", "nie")):
        s = s.replace(a, b)
    return s + "?"


# --- builder -----------------------------------------------------------------------
class _Builder:
    def __init__(self, kind: str, name: str, description: str = "") -> None:
        self.g: dict[str, Any] = {"kind": kind, "name": name, "description": description,
                                  "nodes": {}, "flow": [], "edges": []}

    def node(self, nid: str, ntype: str, title: str, **kw: Any) -> str:
        n = {"id": nid, "type": ntype, "title": title}
        n.update({k: v for k, v in kw.items() if v not in (None, "", [], {})})
        self.g["nodes"][nid] = n
        return nid

    def finish(self) -> dict[str, Any]:
        self.g["edges"] = _edges(self.g["flow"])
        return self.g


def _edges(flow: list[Any]) -> list[dict[str, Any]]:
    """Flatten the structured flow into edges; a branch ends in an implicit merge node ``<id>:merge``."""
    edges: list[dict[str, Any]] = []

    def walk(items: list[Any], prev: list[tuple[str, str]]) -> list[tuple[str, str]]:
        for it in items:
            if isinstance(it, str):
                for p, label in prev:
                    edges.append({"from": p, "to": it, **({"label": label} if label else {})})
                prev = [(it, "")]
            else:
                did = it["id"]
                for p, label in prev:
                    edges.append({"from": p, "to": did, **({"label": label} if label else {})})
                outs: list[tuple[str, str]] = []
                for br in it["branches"]:
                    outs += walk(br["items"], [(did, br["label"])]) if br["items"] else [(did, br["label"])]
                merge = f"{did}:merge"
                for p, label in outs:
                    edges.append({"from": p, "to": merge, **({"label": label} if label else {})})
                prev = [(merge, "")]
        return prev

    walk(flow, [])
    return edges


def _resolve_shot(base: Path | None, name: str) -> str:
    if not name or base is None:
        return ""
    p = Path(name)
    p = p if p.is_absolute() else base / p
    return str(p.resolve()) if p.is_file() else ""


def procedure_screenshots_base(proc: Procedure, proc_path: str | Path | None) -> Path | None:
    """Where the procedure's step screenshots live: its ``screenshots`` dir (relative to the file), else the
    directory its source recording saved them to."""
    here = Path(proc_path).resolve().parent if proc_path else Path.cwd()
    if proc.screenshots:
        p = Path(proc.screenshots).expanduser()
        p = p if p.is_absolute() else here / p
        if p.is_dir():
            return p
    if proc.source_recording:
        rec = Path(proc.source_recording).expanduser()
        rec = rec if rec.is_absolute() else here / rec
        if rec.is_file():
            try:
                d = screenshots_dir(read_events(rec))
            except Exception:  # noqa: BLE001 - a broken recording must not break the diagram
                d = ""
            if d:
                p = Path(d).expanduser()
                for cand in ((p,) if p.is_absolute() else (rec.parent / p, here / p)):
                    if cand.is_dir():
                        return cand
    return None


def _step_node(b: _Builder, nid: str, i: int, s: ProcStep | Step, base: Path | None) -> str:
    is_proc = isinstance(s, ProcStep)
    shot = s.screenshot if is_proc else s.shot
    xy = (s.screenshot_xy if is_proc else s.shot_xy) or None
    detail: list[list[str]] = [["Akcja", s.action]]
    where = s.target.describe()
    if where and where != "unknown target":
        detail.append(["Cel", where])
    if s.target.url:
        detail.append(["Adres", s.target.url])
    if s.text and not s.sensitive:
        detail.append(["Tekst", s.text])
    if s.sensitive:
        detail.append(["Tekst", "(sekret z Bitwardena, nie jest pokazywany)"])
    if s.keys:
        detail.append(["Klawisze", "+".join(s.keys)])
    badges = []
    if is_proc:
        if s.confirm:
            badges.append("pyta przed")
        if s.note:
            detail.append(["Notatka", s.note])
        if s.expect:
            detail.append(["Oczekiwane", ", ".join(f"{k}: {v}" for k, v in s.expect.items())])
    if getattr(s, "t", 0):
        detail.append(["Czas w nagraniu", f"{s.t:.1f} s"])
    return b.node(nid, "step", step_title(s.action, s.target, s.text, s.keys, s.sensitive, s.count, s.button),
                  num=i, kind=_action_kind(s.action), detail=detail, badges=badges,
                  screenshot=_resolve_shot(base, shot), xy=list(xy) if xy else None,
                  confirm=bool(is_proc and s.confirm), sensitive=bool(s.sensitive))


def recording_graph(path: str | Path) -> dict[str, Any]:
    """A raw recording (before generalization): one bubble per normalized step, with screenshots."""
    path = Path(path)
    events = list(read_events(path))
    steps = normalize(events)
    d = screenshots_dir(events)
    base: Path | None = None
    if d:
        p = Path(d).expanduser()
        for cand in ((p,) if p.is_absolute() else (path.parent / p, Path.cwd() / p)):
            if cand.is_dir():
                base = cand
                break
    b = _Builder("recording", path.stem, f"Nagranie {path.name}: {len(steps)} kroków")
    b.g["flow"].append(b.node("start", "start", "Start nagrania"))
    for i, s in enumerate(steps, 1):
        b.g["flow"].append(_step_node(b, f"s{i}", i, s, base))
    b.g["flow"].append(b.node("end", "end", "Koniec nagrania"))
    return b.finish()


def procedure_graph(proc: Procedure, path: str | Path | None = None) -> dict[str, Any]:
    """Steps as bubbles; consecutive steps with the same ``when`` form one branch; alternatives (``x`` /
    ``not x``, ``p == 'a'`` / ``p == 'b'``) become one decision with several branches."""
    base = procedure_screenshots_base(proc, path)
    b = _Builder("procedure", proc.name, proc.description)
    b.g["version"] = proc.version
    if proc.params:
        b.g["params"] = {p.name: {"type": p.type, "default": p.default, "description": p.description,
                                  "choices": p.choices} for p in proc.params.values()}
    start_detail = [[f"Parametr {p.name}", f"{p.type}" + (f", domyślnie {p.default}" if p.default is not None else "")]
                    for p in proc.params.values()]
    b.g["flow"].append(b.node("start", "start", "Start", subtitle=f"wersja {proc.version}", detail=start_detail,
                              badges=["pyta przed startem"] if proc.requires_confirmation else []))

    # group consecutive steps by condition
    groups: list[tuple[str, list[int]]] = []
    for i, s in enumerate(proc.steps, 1):
        if groups and groups[-1][0] == s.when:
            groups[-1][1].append(i)
        else:
            groups.append((s.when, [i]))

    dn = 0
    gi = 0
    while gi < len(groups):
        cond, idx = groups[gi]
        if not cond:
            for i in idx:
                b.g["flow"].append(_step_node(b, f"s{i}", i, proc.steps[i - 1], base))
            gi += 1
            continue
        # collect alternatives that belong to the same decision
        members = [(cond, idx)]
        sw = _switch_var(cond)
        gj = gi + 1
        while gj < len(groups) and groups[gj][0]:
            c2 = groups[gj][0]
            if len(members) == 1 and _negation_of(cond, c2):
                members.append(groups[gj])
                gj += 1
                break
            sw2 = _switch_var(c2)
            if sw and sw2 and sw2[0] == sw[0] and all(_switch_var(m[0]) != sw2 for m in members):
                members.append(groups[gj])
                gj += 1
                continue
            break
        dn += 1
        did = f"d{dn}"
        branches = []
        if len(members) == 2 and _negation_of(members[0][0], members[1][0]):
            title = humanize_condition(members[0][0])
            for (c, ids), label in zip(members, ("tak", "nie"), strict=True):
                branches.append({"label": label, "cond": c,
                                 "items": [_step_node(b, f"s{i}", i, proc.steps[i - 1], base) for i in ids]})
        elif sw and len(members) > 1:
            var = sw[0]
            title = f"{var} = ?"
            seen = []
            for c, ids in members:
                val = _switch_var(c)[1]  # type: ignore[index]
                seen.append(val)
                branches.append({"label": f"= {val!r}" if not isinstance(val, str) else f"= {val}", "cond": c,
                                 "items": [_step_node(b, f"s{i}", i, proc.steps[i - 1], base) for i in ids]})
            param = proc.params.get(var)
            if not (param and param.choices and {str(c) for c in param.choices} <= {str(v) for v in seen}):
                branches.append({"label": "inaczej", "cond": "", "items": []})
        else:
            title = humanize_condition(cond)
            branches = [{"label": "tak", "cond": cond,
                         "items": [_step_node(b, f"s{i}", i, proc.steps[i - 1], base) for i in idx]},
                        {"label": "nie", "cond": f"not ({cond})", "items": []}]
        b.node(did, "decision", title, detail=[["Warunek", " / ".join(m[0] for m in members)]])
        b.g["flow"].append({"type": "branch", "id": did, "branches": branches})
        gi = gj if len(members) > 1 else gi + 1
    b.g["flow"].append(b.node("end", "end", "Koniec"))
    return b.finish()


_TRIGGER_NAMES = {"manual": "ręcznie", "email": "nowy e-mail", "file": "nowy plik", "schedule": "harmonogram",
                  "webhook": "webhook / zdarzenie"}
_TILE_TITLES = {"shell": "Polecenie", "http": "Zapytanie HTTP", "llm": "Model AI", "ask": "Pytanie do Ciebie",
                "notify": "Powiadomienie", "set": "Ustaw wartości", "wait": "Czekaj",
                "table.append": "Dopisz wiersz do tabeli"}


def _wf_step_node(b: _Builder, step: Any, library: Any, proc_cache: dict[str, Any]) -> str:
    c = step.config
    nid = f"step:{step.id}"
    detail: list[list[str]] = [["Id", step.id], ["Typ", step.uses]]
    badges = []
    if step.needs:
        badges.append("po: " + ", ".join(step.needs))
    if step.always:
        badges.append("zawsze, też po błędzie")
    if step.continue_on_error:
        badges.append("błąd nie zatrzymuje")
    if step.note:
        detail.append(["Notatka", step.note])
    kw: dict[str, Any] = {}
    if step.uses == "procedure":
        ref = str(c.get("procedure", ""))
        title = "Procedura " + _q(ref, 40)
        ntype = "procedure"
        kw["ref"] = {"kind": "procedure", "ref": ref}
        info = proc_cache.get(ref)
        if info is None and library is not None:
            try:
                p = library._find(ref, "procedure")
                proc = Procedure.load(p)
                base = procedure_screenshots_base(proc, p)
                fs = next((s for s in proc.steps if s.screenshot and s.screenshot_xy), None) \
                    or next((s for s in proc.steps if s.screenshot), None)
                info = {"steps": len(proc.steps), "description": proc.description,
                        "screenshot": _resolve_shot(base, fs.screenshot) if fs else "",
                        "xy": list(fs.screenshot_xy) if fs and fs.screenshot_xy else None, "path": str(p)}
            except (ProcedureError, OSError, ValueError):
                info = {}
            proc_cache[ref] = info
        if info:
            kw["subtitle"] = f"{info['steps']} kroków nagranych"
            kw["screenshot"] = info.get("screenshot", "")
            kw["xy"] = info.get("xy")
            if info.get("description"):
                detail.append(["Opis", info["description"]])
            kw["ref"]["path"] = info.get("path", "")
    elif step.uses == "workflow":
        ref = str(c.get("workflow", ""))
        title = "Workflow " + _q(ref, 40)
        ntype = "workflow"
        kw["ref"] = {"kind": "workflow", "ref": ref}
    else:
        ntype = "ask" if step.uses == "ask" else "tile"
        title = _TILE_TITLES.get(step.uses, step.uses)
        what = c.get("question") or c.get("text") or c.get("run") or c.get("url") or c.get("file") or c.get("prompt")
        if what:
            kw["subtitle"] = str(what)[:90]
    for k, v in c.items():
        if k in ("procedure", "workflow"):
            continue
        if isinstance(v, dict):
            for kk, vv in v.items():
                detail.append([f"{k}.{kk}", str(vv)])
        else:
            detail.append([k, str(v)])
    return b.node(nid, ntype, title, detail=detail, badges=badges, **kw)


def workflow_graph(wf: Any, library: Any = None) -> dict[str, Any]:
    b = _Builder("workflow", wf.name, wf.description)
    b.g["version"] = wf.version
    trig = [[_TRIGGER_NAMES.get(t.kind, t.kind), ", ".join(f"{k}: {v}" for k, v in t.config.items()) or "—"]
            for t in wf.on] or [["ręcznie", "—"]]
    inputs = [[f"Wejście {p.name}", f"{p.type}" + (f", domyślnie {p.default}" if p.default is not None else "")]
              for p in wf.inputs.values()]
    b.g["flow"].append(b.node("start", "trigger", "Start: " + " lub ".join(t[0] for t in trig),
                              detail=trig + inputs))
    if wf.extract:
        b.g["flow"].append(b.node("extract", "extract", "Wyciągnij dane",
                                  subtitle=", ".join(e.name for e in wf.extract),
                                  detail=[[e.name, f"z {e.source}" + (f", regex {e.regex}" if e.regex else "")
                                           + (f", AI: {e.llm}" if e.llm else "")] for e in wf.extract]))
    cache: dict[str, Any] = {}
    for step in wf.steps:
        inner: list[Any] = []
        if step.confirm_when:
            ask = b.node(f"ask:{step.id}", "ask", "Zapytaj Ciebie", subtitle=step.confirm_text[:120] or None,
                         detail=[["Pytanie", step.confirm_text or "czy kontynuować?"]])
            b.node(f"cw:{step.id}", "decision", humanize_condition(step.confirm_when),
                   detail=[["Warunek pytania", step.confirm_when]])
            inner.append({"type": "branch", "id": f"cw:{step.id}",
                          "branches": [{"label": "tak", "cond": step.confirm_when, "items": [ask]},
                                       {"label": "nie", "cond": f"not ({step.confirm_when})", "items": []}]})
        elif step.confirm:
            inner.append(b.node(f"ask:{step.id}", "ask", "Zapytaj Ciebie", subtitle=step.confirm_text[:120] or None,
                                detail=[["Pytanie", step.confirm_text or "czy kontynuować?"]]))
        inner.append(_wf_step_node(b, step, library, cache))
        if step.if_:
            b.node(f"if:{step.id}", "decision", humanize_condition(step.if_), detail=[["Warunek", step.if_]])
            b.g["flow"].append({"type": "branch", "id": f"if:{step.id}",
                                "branches": [{"label": "tak", "cond": step.if_, "items": inner},
                                             {"label": "nie", "cond": f"not ({step.if_})", "items": []}]})
        else:
            b.g["flow"] += inner
    b.g["flow"].append(b.node("end", "end", "Koniec",
                              detail=[[k, str(v)] for k, v in (wf.outputs or {}).items()]))
    return b.finish()


def flow_node_ids(flow: list[Any]) -> list[str]:
    """Every node id in flow order (decisions included)."""
    out: list[str] = []
    for it in flow:
        if isinstance(it, str):
            out.append(it)
        else:
            out.append(it["id"])
            for br in it["branches"]:
                out += flow_node_ids(br["items"])
    return out


def screenshot_paths(graph: dict[str, Any]) -> list[str]:
    return [n["screenshot"] for n in graph["nodes"].values() if n.get("screenshot")]


_IMG = (".png", ".jpg", ".jpeg", ".webp")


def is_trajectory(path: str | Path) -> bool:
    p = Path(path)
    return p.is_dir() and any(c.is_dir() and c.name.startswith("turn-") for c in p.iterdir())


def trajectory_graph(path: str | Path) -> dict[str, Any]:
    """An agent's computer-use trajectory recorded by cua-driver (``start_recording``): one ``turn-NNNNN``
    folder per action with its arguments (JSON) and screenshots before and after. The exact file names are
    not documented, so this reads any JSON in the folder and picks images named *after* / *before*."""
    import json

    path = Path(path)
    b = _Builder("trajectory", path.name, f"Trajektoria agenta (cua-driver) z {path}")
    b.g["flow"].append(b.node("start", "start", "Start agenta"))
    turns = sorted(c for c in path.iterdir() if c.is_dir() and c.name.startswith("turn-"))
    for i, t in enumerate(turns, 1):
        data: dict[str, Any] = {}
        for j in sorted(t.glob("*.json")):
            try:
                d = json.loads(j.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    data.update(d)
            except (OSError, ValueError):
                pass
        imgs = sorted(p for p in t.iterdir() if p.suffix.lower() in _IMG)
        after = next((p for p in imgs if "after" in p.name.lower()), None)
        before = next((p for p in imgs if "before" in p.name.lower()), None)
        shot = after or before or (imgs[-1] if imgs else None)
        action = str(data.get("action") or data.get("tool") or data.get("name") or data.get("type") or "akcja")
        args = data.get("arguments") or data.get("args") or data.get("params") or {}
        if not isinstance(args, dict):
            args = {"args": args}
        detail = [["Akcja", action]] + [[str(k), str(v)[:200]] for k, v in args.items()]
        if before is not None and after is not None:
            detail.append(["Zrzut przed", str(before.resolve())])
        xy = None
        if isinstance(args.get("x"), (int, float)) and isinstance(args.get("y"), (int, float)):
            xy = [int(args["x"]), int(args["y"])]
        what = args.get("text") or args.get("key") or args.get("element") or args.get("query") or ""
        title = f"{action}" + (f" {_q(str(what), 36)}" if what else "")
        b.g["flow"].append(b.node(f"s{i}", "step", title, num=i, kind="agent · " + action, detail=detail,
                                  screenshot=str(shot.resolve()) if shot else "", xy=xy,
                                  before=str(before.resolve()) if before and after else ""))
    b.g["flow"].append(b.node("end", "end", "Koniec"))
    return b.finish()
