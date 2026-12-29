"""Workflow UI: diagrams (branches, screenshots), live journals from real runs, the HTTP server."""

import json
import os
import shutil
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from hermes_teach.channels import ScriptedChannel
from hermes_teach.drivers.base import DryRunDriver
from hermes_teach.events import MARK, MOUSE_DOWN, MOUSE_UP, RawEvent, Target, write_events
from hermes_teach.graph import flow_node_ids, procedure_graph, recording_graph, trajectory_graph, workflow_graph
from hermes_teach.live import Journal, list_runs, read_journal, summarize
from hermes_teach.normalize import normalize
from hermes_teach.procedure import Procedure
from hermes_teach.runner import Runner
from hermes_teach.secrets import SecretStore
from hermes_teach.workflow import Library, WorkflowRunner

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

BRANCHY = """
name: invoice
params:
  vat_exempt: {type: bool, default: false}
  payment: {type: enum, choices: [card, transfer], default: transfer}
  country: {type: string, default: PL}
steps:
  - {action: focus, target: {window_title: "ERP*"}}
  - {action: click, target: {element_name: "VAT exempt"}, when: "vat_exempt"}
  - {action: click, target: {element_name: "VAT 23%"}, when: "not vat_exempt"}
  - {action: click, target: {element_name: "Card"}, when: "payment == 'card'"}
  - {action: type, text: "1234", when: "payment == 'card'"}
  - {action: click, target: {element_name: "Transfer"}, when: "payment == 'transfer'"}
  - {action: click, target: {element_name: "Lieferung"}, when: "country == 'DE'"}
  - {action: click, target: {element_name: "Save"}, confirm: true}
"""


def _branches(g):
    return [it for it in g["flow"] if isinstance(it, dict)]


def test_procedure_graph_groups_alternatives():
    g = procedure_graph(Procedure.from_yaml(BRANCHY))
    br = _branches(g)
    assert len(br) == 3
    # x / not x -> one diamond with tak / nie
    assert [b["label"] for b in br[0]["branches"]] == ["tak", "nie"]
    assert br[0]["branches"][0]["items"] == ["s2"] and br[0]["branches"][1]["items"] == ["s3"]
    # enum switch covering all choices -> no "inaczej" branch; two steps with the same condition share a branch
    assert [b["label"] for b in br[1]["branches"]] == ["= card", "= transfer"]
    assert br[1]["branches"][0]["items"] == ["s4", "s5"]
    assert g["nodes"][br[1]["id"]]["title"] == "payment = ?"
    # a lone condition gets an empty "nie" branch
    assert [b["label"] for b in br[2]["branches"]] == ["tak", "nie"] and br[2]["branches"][1]["items"] == []
    assert g["nodes"]["s8"]["confirm"] and "pyta przed" in g["nodes"]["s8"]["badges"]
    assert g["nodes"]["s2"]["title"] == "Kliknij „VAT exempt”"
    assert flow_node_ids(g["flow"])[0] == "start" and flow_node_ids(g["flow"])[-1] == "end"
    # every node is reachable through edges, branches merge again
    targets = {e["to"] for e in g["edges"]}
    assert set(g["nodes"]) - {"start"} <= targets
    assert {"from": "d3", "to": "d3:merge", "label": "nie"} in g["edges"]


def test_workflow_graph_from_example():
    lib = Library([EXAMPLES])
    g = workflow_graph(lib.workflow("pay-invoice-from-email"), lib)
    n = g["nodes"]
    assert n["start"]["type"] == "trigger" and "nowy e-mail" in n["start"]["title"]
    assert n["extract"]["subtitle"] == "amount, account, title, recipient"
    assert n["cw:pay"]["type"] == "decision" and n["ask:pay"]["type"] == "ask"
    assert n["step:pay"]["type"] == "procedure" and n["step:pay"]["ref"]["kind"] == "procedure"
    assert n["step:pay"]["subtitle"] == "11 kroków nagranych"
    assert n["if:not_paid"]["type"] == "decision" and "zawsze, też po błędzie" in n["step:not_paid"]["badges"]
    assert "po: pay" in n["step:log"]["badges"]


def test_recording_graph_carries_click_screenshots(tmp_path):
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / "screen_0001.000.png").write_bytes(b"\x89PNG fake")
    evs = [RawEvent(0, MARK, {"mark": "start", "screenshots": "shots"}),
           RawEvent(1.0, MOUSE_DOWN, {"button": "left", "screen": "screen_0001.000.png", "screen_xy": [300, 200]},
                    Target(x=300, y=200, element_name="OK", window_title="App")),
           RawEvent(1.05, MOUSE_UP, {"button": "left"}, Target(x=300, y=200))]
    write_events(tmp_path / "rec.jsonl", evs)
    steps = normalize(evs)
    assert steps[0].shot == "screen_0001.000.png" and steps[0].shot_xy == [300, 200]
    g = recording_graph(tmp_path / "rec.jsonl")
    assert g["nodes"]["s1"]["screenshot"] == str((shots / "screen_0001.000.png").resolve())
    assert g["nodes"]["s1"]["xy"] == [300, 200]


def test_carry_screenshots_after_llm_rewrite():
    from hermes_teach.procedure import carry_screenshots, yaml_for_llm
    src = Procedure.from_yaml("""
name: p
screenshots: shots
steps:
  - {action: click, target: {element_name: A}, screenshot: a.png, screenshot_xy: [1, 2]}
  - {action: click, target: {element_name: B}, screenshot: b.png}
""")
    assert "a.png" not in yaml_for_llm(src)
    new = Procedure.from_yaml("""
name: p
steps:
  - {action: click, target: {element_name: B}}
  - {action: click, target: {element_name: C}, when: "x", note: "inferred, verify"}
  - {action: click, target: {element_name: A}}
params: {x: {type: bool}}
""")
    carry_screenshots(src, new)
    assert [s.screenshot for s in new.steps] == ["b.png", "", "a.png"]
    assert new.screenshots == "shots" and new.steps[2].screenshot_xy == [1, 2]


def test_trajectory_graph(tmp_path):
    t = tmp_path / "traj" / "turn-00001"
    t.mkdir(parents=True)
    (t / "action.json").write_text(json.dumps({"action": "click", "arguments": {"x": 10, "y": 20}}))
    (t / "before.png").write_bytes(b"x")
    (t / "after.png").write_bytes(b"y")
    g = trajectory_graph(tmp_path / "traj")
    assert g["nodes"]["s1"]["screenshot"].endswith("after.png") and g["nodes"]["s1"]["before"].endswith("before.png")
    assert g["nodes"]["s1"]["xy"] == [10, 20]


# --- live journal from real runs -------------------------------------------------------
def _dry_runner(proc, journal=None, answers=True):
    d = DryRunDriver()
    return Runner(proc, desktop=d, browser_factory=lambda: d, secrets=SecretStore(proc.credentials),
                  confirm=lambda q: answers, journal=journal, resolve_secrets=False)


def test_procedure_run_writes_journal(tmp_path):
    proc = Procedure.from_yaml(BRANCHY)
    j = Journal(tmp_path, "procedure", proc.name, procedure_graph(proc))
    res = _dry_runner(proc, j).run({"vat_exempt": "true", "payment": "card"})
    assert res.status == "ok", res.error
    st = summarize(read_journal(j.path))
    nodes = st["nodes"]
    assert st["status"] == "ok" and st["current"] == []
    assert nodes["s2"]["status"] == "ok" and nodes["s3"]["status"] == "skipped"
    assert nodes["s6"]["status"] == "skipped" and nodes["s7"]["status"] == "skipped"
    assert nodes["s8"]["status"] == "ok"
    assert st["progress"] == [8, 8]
    runs = list_runs(tmp_path)
    assert runs[0]["run_id"] == j.run_id and runs[0]["status"] == "ok"


def test_declined_confirmation_is_visible(tmp_path):
    proc = Procedure.from_yaml(BRANCHY)
    j = Journal(tmp_path, "procedure", proc.name, procedure_graph(proc))
    res = _dry_runner(proc, j, answers=False).run({})
    assert res.status == "cancelled"
    ev = read_journal(j.path)
    s8 = [e["status"] for e in ev if e.get("node") == "s8"]
    assert s8 == ["waiting", "cancelled"]
    assert ev[-1] == {**ev[-1], "ev": "end", "status": "cancelled"}


def test_running_run_shows_current_step(tmp_path):
    proc = Procedure.from_yaml(BRANCHY)
    j = Journal(tmp_path, "procedure", proc.name, procedure_graph(proc))
    seen = {}

    def confirm(q):
        seen.update(summarize(read_journal(j.path)))     # what the UI sees while the run waits
        return True

    r = _dry_runner(proc, j)
    r.confirm = confirm
    r.run({})
    assert seen["status"] == "waiting" and seen["current"] == ["s8"] and "continue?" in seen["question"]
    assert seen["current_titles"] == ["Kliknij „Save”"]


def test_dead_process_counts_as_interrupted(tmp_path):
    j = Journal(tmp_path, "procedure", "x", {"nodes": {}})
    lines = j.path.read_text().splitlines()
    head = json.loads(lines[0])
    head["pid"] = 999999999
    j.path.write_text(json.dumps(head) + "\n")
    assert summarize(read_journal(j.path))["status"] == "interrupted"


def test_workflow_run_journal_with_child_procedure(tmp_path):
    lib_dir = tmp_path / "lib"
    shutil.copytree(EXAMPLES / "procedures", lib_dir / "procedures")
    shutil.copytree(EXAMPLES / "workflows", lib_dir / "workflows")
    lib = Library([lib_dir])
    wf = lib.workflow("pay-invoice-from-email")
    payload = json.loads((EXAMPLES / "events" / "invoice-email.json").read_text(encoding="utf-8"))
    chan = ScriptedChannel(answers=["tak"], default=None)
    live = tmp_path / "live"
    r = WorkflowRunner(wf, library=lib, channel=chan, runner_factory=lambda p: _dry_runner(p), live_dir=live)
    res = r.run({"threshold": 1, "log_file": str(tmp_path / "log.csv")}, payload)
    assert res.status == "ok", res.error
    runs = list_runs(live)
    parent = next(x for x in runs if x["kind"] == "workflow")
    child = next(x for x in runs if x["kind"] == "procedure")
    assert child["parent"] == {"run_id": parent["run_id"], "node": "step:pay"} and child["status"] == "ok"
    nodes = summarize(read_journal(live / f"{parent['run_id']}.jsonl"))["nodes"]
    assert nodes["extract"]["status"] == "ok" and "amount" in nodes["extract"]["values"]
    assert nodes["cw:pay"]["branch"] == "tak" and nodes["ask:pay"]["status"] == "ok"
    assert nodes["step:pay"]["child"] == child["run_id"] and nodes["step:pay"]["status"] == "ok"
    assert nodes["if:not_paid"]["branch"] == "nie" and nodes["step:not_paid"]["status"] == "skipped"
    assert nodes["end"]["status"] == "ok"
    assert chan.questions and "above your threshold" in chan.questions[0][0]


# --- server ------------------------------------------------------------------------------
@pytest.fixture()
def ui(tmp_path):
    from hermes_teach.ui.server import UIState, serve
    home = tmp_path / "home"
    lib_dir = tmp_path / "lib"
    shutil.copytree(EXAMPLES / "procedures", lib_dir / "procedures")
    shutil.copytree(EXAMPLES / "workflows", lib_dir / "workflows")
    recs = tmp_path / "recs"
    recs.mkdir()
    (recs / "shots").mkdir()
    (recs / "shots" / "s.png").write_bytes(b"\x89PNGdata")
    write_events(recs / "demo.jsonl", [
        RawEvent(0, MARK, {"mark": "start", "screenshots": "shots"}),
        RawEvent(1, MOUSE_DOWN, {"button": "left", "screen": "s.png", "screen_xy": [5, 5]}, Target(x=5, y=5)),
        RawEvent(1.01, MOUSE_UP, {"button": "left"}, Target(x=5, y=5))])
    state = UIState(home, Library([lib_dir], skills_dir=tmp_path / "skills"), [recs], token="sekret")
    srv = serve(state, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, state, lib_dir, recs
    srv.shutdown()
    srv.server_close()


def _get(url, token="sekret"):
    sep = "&" if "?" in url else "?"
    with urllib.request.urlopen(url + (f"{sep}token={token}" if token else "")) as r:
        return r.read(), r.headers


def test_server_requires_token(ui):
    base, *_ = ui
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(base + "/api/library", token="")
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError):
        _get(base + "/api/library", token="zly")


def test_server_library_graph_and_shots(ui):
    base, state, lib_dir, recs = ui
    lib = json.loads(_get(base + "/api/library")[0])
    assert [w["name"] for w in lib["workflows"]] == ["pay-invoice-from-email"]
    assert [p["name"] for p in lib["procedures"]] == ["bank-transfer"]
    assert [r["name"] for r in lib["recordings"]] == ["demo"]
    g = json.loads(_get(base + "/api/graph?kind=recording&ref=" + str(recs / "demo.jsonl"))[0])
    url = g["nodes"]["s1"]["screenshot"]
    assert url.startswith("/shot/") and str(recs) not in url
    body, headers = _get(base + url)
    assert body == b"\x89PNGdata" and headers["Content-Type"] == "image/png"
    g = json.loads(_get(base + "/api/graph?kind=workflow&ref=pay-invoice-from-email")[0])
    assert "cw:pay" in g["nodes"]
    html, _ = _get(base + "/")
    assert b"Na \xc5\xbcywo" in html            # "Na żywo"
    js, h = _get(base + "/static/app.js")
    assert b"decisionBranch" in js and "javascript" in h["Content-Type"]


def test_server_refuses_arbitrary_paths(ui):
    base, *_ = ui
    for path in ("/api/graph?kind=recording&ref=/etc/passwd", "/api/graph?kind=procedure&ref=/etc/hosts.yaml",
                 "/shot/deadbeef.png", "/static/../server.py", "/api/runs/..%2F..%2Fetc"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(base + path)
        assert e.value.code in (403, 404), path


def test_server_runs_live(ui, tmp_path):
    base, state, *_ = ui
    proc = Procedure.from_yaml(BRANCHY)
    j = Journal(state.live, "procedure", proc.name, procedure_graph(proc))
    j.step("start", "ok")
    j.step("s1", "running")
    runs = json.loads(_get(base + "/api/runs")[0])
    assert runs[0]["status"] == "running" and runs[0]["current_titles"] == ["Przejdź do okna „ERP*”"]
    r = json.loads(_get(base + f"/api/runs/{j.run_id}?since=0")[0])
    assert r["graph"]["name"] == "invoice" and r["state"]["current"] == ["s1"]
    nxt = r["next"]
    j.step("s1", "ok")
    j.end("ok")
    r = json.loads(_get(base + f"/api/runs/{j.run_id}?since={nxt}")[0])
    assert "graph" not in r and [e["ev"] for e in r["events"]] == ["step", "end"] and r["state"]["status"] == "ok"


def test_cli_ui_refuses_public_host_without_token(monkeypatch, tmp_path):
    from hermes_teach.cli import main
    monkeypatch.setenv("HERMES_TEACH_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_TEACH_UI_TOKEN", raising=False)
    assert main(["ui", "--host", "0.0.0.0"]) == 2


# --- browser: recording with screenshots end to end -------------------------------------
@pytest.mark.browser
def test_browser_recording_screenshots_to_diagram(tmp_path):
    pytest.importorskip("playwright.sync_api")
    sys.path.insert(0, os.path.dirname(__file__))
    from webapp import serve as serve_web

    from hermes_teach.events import read_events
    from hermes_teach.generalize import heuristic_procedure
    from hermes_teach.recorder.browser import BrowserRecorder
    srv, url, _subs = serve_web()
    try:
        rec = BrowserRecorder(tmp_path / "web.jsonl", url, headless=True,
                              executable_path=os.environ.get("HERMES_TEACH_CHROMIUM") or None,
                              screenshots_dir=tmp_path / "shots")
        page = rec.start()

        def human(fn, *a):          # a person is slower than Playwright: let the recorder catch up between actions
            fn(*a)
            page.wait_for_timeout(200)

        human(page.click, "#user")
        human(page.keyboard.type, "jan")
        human(page.click, "#pass")
        human(page.keyboard.type, "pw-jan")
        human(page.click, "text=Sign in")
        page.wait_for_url("**/form")
        human(page.check, "#express")
        human(page.click, "text=Place order")
        page.wait_for_selector("text=Order saved")
        rec.stop()
    finally:
        srv.shutdown()
    steps = normalize(read_events(tmp_path / "web.jsonl"))
    clicks = [s for s in steps if s.action in ("browser.click", "browser.check")]
    shot = [s for s in clicks if s.shot.endswith(".jpg") and s.shot_xy]
    # a click that navigates can race its own screenshot (the page is already unloading); the others must have one
    assert len(clicks) >= 3 and len(shot) >= len(clicks) - 1
    proc = heuristic_procedure(steps, "web")
    proc.screenshots = "shots"
    proc.save(tmp_path / "web.yaml")
    g = procedure_graph(Procedure.load(tmp_path / "web.yaml"), tmp_path / "web.yaml")
    with_shots = [n for n in g["nodes"].values() if n.get("screenshot")]
    assert len(with_shots) >= len(shot) and all(Path(n["screenshot"]).is_file() for n in with_shots)


def test_prune_caps_screenshot_size(tmp_path):
    from hermes_teach.live import prune
    old = Journal(tmp_path, "procedure", "a", {})
    (old.shots_dir / "s1.png").write_bytes(b"x" * 700_000)
    old.end("ok")
    time_new = Journal(tmp_path, "procedure", "b", {})
    (time_new.shots_dir / "s1.png").write_bytes(b"x" * 700_000)
    time_new.end("ok")
    os.utime(old.path, (1, 1))
    prune(tmp_path, max_mb=1)
    assert not (tmp_path / old.run_id).exists() and old.path.exists()
    assert (tmp_path / time_new.run_id / "s1.png").exists()
