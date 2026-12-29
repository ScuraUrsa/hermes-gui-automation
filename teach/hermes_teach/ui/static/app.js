/* Hermes workflow UI: diagram of a recording / procedure / workflow and its runs, live. No dependencies. */
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const SVGNS = "http://www.w3.org/2000/svg";
const api = async (url) => { const r = await fetch(url, { credentials: "same-origin" }); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText); return r.json(); };

const STATUS_PL = { running: "wykonywany", waiting: "czeka na Ciebie", ok: "zrobiony", failed: "błąd", skipped: "pominięty",
  cancelled: "anulowany", interrupted: "przerwany" };
const KIND_PL = { workflow: "workflow", procedure: "procedura", recording: "nagranie", trajectory: "trajektoria agenta" };
const DONE = new Set(["ok", "failed", "cancelled"]);
const REACHED = new Set(["ok", "failed", "cancelled", "running", "waiting"]);

const S = {
  tab: "live", graph: null, layout: null, run: null, runId: null, runNext: 0, runNodes: {}, children: [],
  crumbs: [], selected: null, view: { k: 1, tx: 0, ty: 0 }, lastCurrent: "", panelMode: "run", library: null, runs: [],
};

// ---------------------------------------------------------------- layout
const GAP_Y = 46, GAP_X = 40, LABEL_ROOM = 34;
function size(n) {
  if (!n) return { w: 10, h: 10 };
  if (n.type === "decision") return { w: 210, h: 100 };
  if (n.type === "start" || n.type === "end") return { w: 190, h: 52 };
  if (n.type === "trigger") return { w: 250, h: 64 };
  return { w: 250, h: n.screenshot ? 218 : 100 };
}
function measure(items, nodes) {
  let w = 0, h = 0;
  items.forEach((it, i) => {
    const m = typeof it === "string" ? size(nodes[it]) : measureBranch(it, nodes);
    w = Math.max(w, m.w); h += m.h + (i ? GAP_Y : 0);
  });
  return { w, h };
}
function measureBranch(it, nodes) {
  const d = size(nodes[it.id]);
  let w = 0, bh = 0;
  it.branches.forEach((br, i) => {
    const m = br.items.length ? measure(br.items, nodes) : { w: 90, h: 20 };
    w += m.w + (i ? GAP_X : 0); bh = Math.max(bh, m.h);
  });
  return { w: Math.max(w, d.w), h: d.h + LABEL_ROOM + bh + 34 };
}
function layout(graph) {
  const nodes = graph.nodes, pos = {}, edges = [];
  function connect(prev, x, y, to, extra) {
    prev.forEach((p) => edges.push({ from: p.from, to, x1: p.x, y1: p.y, x2: x, y2: y, label: p.label, branchOf: p.branchOf, branchLabel: p.branchLabel, bend: p.bend || "late", ...(extra || {}) }));
  }
  function place(items, cx, y, prev) {
    items.forEach((it) => {
      if (typeof it === "string") {
        const s = size(nodes[it]);
        pos[it] = { x: cx - s.w / 2, y, w: s.w, h: s.h };
        connect(prev, cx, y, it);
        prev = [{ x: cx, y: y + s.h, from: it }];
        y += s.h + GAP_Y;
        return;
      }
      const d = size(nodes[it.id]);
      pos[it.id] = { x: cx - d.w / 2, y, w: d.w, h: d.h };
      connect(prev, cx, y, it.id);
      const widths = it.branches.map((br) => (br.items.length ? measure(br.items, nodes).w : 90));
      const total = widths.reduce((a, b) => a + b, 0) + GAP_X * (widths.length - 1);
      let left = cx - total / 2;
      const by = y + d.h + LABEL_ROOM;
      const outs = [];
      it.branches.forEach((br, k) => {
        const colcx = left + widths[k] / 2;
        left += widths[k] + GAP_X;
        const start = [{ x: cx, y: y + d.h, from: it.id, label: br.label, branchOf: it.id, branchLabel: br.label, bend: "early" }];
        if (br.items.length) {
          const end = place(br.items, colcx, by, start);
          end.prev.forEach((p) => outs.push({ ...p, branchOf: it.id, branchLabel: br.label }));
        } else {
          outs.push({ x: colcx, y: by, from: it.id, label: br.label, branchOf: it.id, branchLabel: br.label, empty: true, sx: cx, sy: y + d.h });
        }
      });
      const mergeY = Math.max(...outs.map((o) => o.y)) + 26;
      const mid = it.id + ":merge";
      pos[mid] = { x: cx - 5, y: mergeY - 5, w: 10, h: 10, merge: true };
      outs.forEach((o) => {
        if (o.empty) edges.push({ from: it.id, to: mid, x1: o.sx, y1: o.sy, x2: o.x, y2: o.y, label: o.label, branchOf: it.id, branchLabel: o.label, bend: "early", cont: { x: cx, y: mergeY } });
        else edges.push({ from: o.from, to: mid, x1: o.x, y1: o.y, x2: cx, y2: mergeY, branchOf: it.id, branchLabel: o.branchLabel, bend: "late-h" });
      });
      prev = [{ x: cx, y: mergeY, from: mid }];
      y = mergeY + GAP_Y * 0.7;
    });
    return { y, prev };
  }
  place(graph.flow, 0, 0, []);
  return { pos, edges };
}
function pathFor(e) {
  const r = 10;
  const pts = [[e.x1, e.y1]];
  if (e.x1 === e.x2) pts.push([e.x2, e.y2]);
  else if (e.bend === "early") { const ym = e.y1 + 18; pts.push([e.x1, ym], [e.x2, ym], [e.x2, e.y2]); }
  else if (e.bend === "late-h") { pts.push([e.x1, e.y2], [e.x2, e.y2]); }
  else { const ym = e.y2 - 20; pts.push([e.x1, ym], [e.x2, ym], [e.x2, e.y2]); }
  if (e.cont) pts.push([e.x2, e.cont.y], [e.cont.x, e.cont.y]);
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 1; i < pts.length; i++) {
    const [x, y] = pts[i], [px, py] = pts[i - 1], nx = pts[i + 1];
    if (!nx) { d += ` L${x},${y}`; break; }
    const dx1 = Math.sign(x - px), dy1 = Math.sign(y - py), dx2 = Math.sign(nx[0] - x), dy2 = Math.sign(nx[1] - y);
    const rr = Math.min(r, Math.abs(x - px) / 2 || r, Math.abs(y - py) / 2 || r, Math.abs(nx[0] - x) / 2 || r, Math.abs(nx[1] - y) / 2 || r);
    d += ` L${x - dx1 * rr},${y - dy1 * rr} Q${x},${y} ${x + dx2 * rr},${y + dy2 * rr}`;
  }
  return d;
}

// ---------------------------------------------------------------- live state
function nodeStatus(id) {
  const n = S.runNodes[id];
  if (n && n.status) return n.status;
  const node = S.graph?.nodes[id];
  if (node?.type === "decision" && decisionBranch(id)) return "ok";
  return "";
}
function findBranch(flow, id) {
  for (const it of flow) {
    if (typeof it === "string") continue;
    if (it.id === id) return it;
    for (const br of it.branches) { const f = findBranch(br.items, id); if (f) return f; }
  }
  return null;
}
function allIds(items) {
  const out = [];
  items.forEach((it) => { if (typeof it === "string") out.push(it); else { out.push(it.id); it.branches.forEach((b) => out.push(...allIds(b.items))); } });
  return out;
}
function decisionBranch(did) {
  const explicit = S.runNodes[did]?.branch;
  if (explicit) return explicit;
  if (!S.run) return "";
  const it = findBranch(S.graph.flow, did);
  if (!it) return "";
  for (const br of it.branches) if (allIds(br.items).some((x) => REACHED.has(S.runNodes[x]?.status))) return br.label;
  const nonEmpty = it.branches.filter((b) => b.items.length);
  const allSkipped = nonEmpty.length && nonEmpty.every((b) => allIds(b.items).every((x) => S.runNodes[x]?.status === "skipped"));
  const empty = it.branches.find((b) => !b.items.length);
  return allSkipped && empty ? empty.label : "";
}
function edgeClass(e) {
  if (!S.run) return "";
  if (e.branchOf) {
    const b = decisionBranch(e.branchOf);
    if (!b) return "";
    if (b !== e.branchLabel) return "dim";
    const st = nodeStatus(e.to);
    return st === "running" || st === "waiting" ? "active" : "taken";
  }
  const st = nodeStatus(e.to);
  if (st === "running" || st === "waiting") return "active";
  if (DONE.has(st)) return "taken";
  if (e.to.endsWith(":merge")) return "";
  return "";
}

// ---------------------------------------------------------------- render
function el(tag, attrs, parent) {
  const e = document.createElementNS(SVGNS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function shotFor(id) {
  const live = S.runNodes[id]?.screenshot;
  const node = S.graph.nodes[id];
  return { src: live || node.screenshot || "", xy: node.xy, live: !!live };   // a replay hits the same spot
}
function bubbleHTML(id) {
  const n = S.graph.nodes[id];
  const st = nodeStatus(id);
  const parts = [];
  const head = [];
  if (n.num) head.push(`<span class="num">${n.num}</span>`);
  if (n.kind) head.push(`<span>${esc(n.kind)}</span>`);
  else if (["procedure", "workflow", "ask", "tile", "extract"].includes(n.type)) head.push(`<span>${esc({ procedure: "procedura (nagranie)", workflow: "workflow", ask: "pytanie do Ciebie", tile: "kafelek", extract: "dane z wyzwalacza" }[n.type])}</span>`);
  if (st) head.push(`<span style="margin-left:auto">${esc(STATUS_PL[st] || st)}</span>`);
  if (head.length) parts.push(`<div class="hd">${head.join("")}</div>`);
  parts.push(`<div class="ti">${esc(n.title)}</div>`);
  const child = S.children.find((c) => c.node === id);
  if (child && (child.status === "running" || child.status === "waiting")) {
    parts.push(`<div class="live">krok ${child.progress[0] + 1}/${child.progress[1]}: ${esc((child.current_titles || [])[0] || "")}</div>`);
  } else if (S.runNodes[id]?.question) {
    parts.push(`<div class="sub">${esc(S.runNodes[id].question)}</div>`);
  } else if (n.subtitle) parts.push(`<div class="sub">${esc(n.subtitle)}</div>`);
  const shot = shotFor(id);
  if (shot.src && size(n).h > 150) {
    // with a known click point show the real-size crop around it (readable), else the whole screen scaled down
    if (shot.xy) {
      const ox = Math.round(115 - shot.xy[0]), oy = Math.round(60 - shot.xy[1]);
      parts.push(`<div class="thumb"><img loading="lazy" class="crop" style="object-position:${ox}px ${oy}px" src="${esc(shot.src)}" alt=""><span class="pin" style="left:115px;top:60px"></span></div>`);
    } else parts.push(`<div class="thumb"><img loading="lazy" src="${esc(shot.src)}" alt=""></div>`);
  }
  if (n.badges?.length) parts.push(`<div class="badges">${n.badges.map((b) => `<span class="badge ${/pyta/.test(b) ? "warn" : ""}">${esc(b)}</span>`).join("")}</div>`);
  return `<div class="bubble" xmlns="http://www.w3.org/1999/xhtml">${parts.join("")}</div>`;
}
function wrapWords(text, width, maxLines) {
  const lines = [];
  let cur = "";
  for (const w of String(text).split(/\s+/)) {
    if (cur && (cur + " " + w).length > width) { lines.push(cur); cur = w; } else cur = cur ? cur + " " + w : w;
  }
  if (cur) lines.push(cur);
  const out = lines.slice(0, maxLines).map((l) => (l.length > width + 6 ? l.slice(0, width + 5) + "…" : l));
  if (lines.length > maxLines) out[maxLines - 1] += "…";
  return out;
}
function render() {
  const vp = $("#viewport");
  vp.innerHTML = "";
  $("#empty").hidden = !!S.graph;
  if (!S.graph) return;
  const { pos, edges } = S.layout;
  const eg = el("g", {}, vp), lg = el("g", {}, vp), ng = el("g", {}, vp);
  edges.forEach((e) => {
    el("path", { d: pathFor(e), class: "edge " + edgeClass(e) }, eg);
    if (e.label && e.bend === "early") {
      const t = el("text", { x: e.x2 + 6, y: e.y1 + 32, class: "elabel", "text-anchor": "start" }, lg);
      t.textContent = e.label;
    }
  });
  Object.entries(pos).forEach(([id, p]) => {
    if (p.merge) { el("circle", { cx: p.x + 5, cy: p.y + 5, r: 5, class: "merge" }, ng); return; }
    const n = S.graph.nodes[id];
    const st = nodeStatus(id);
    const g = el("g", { class: `node t-${n.type} ${st ? "st-" + st : ""} ${S.selected === id ? "sel" : ""}`, "data-id": id }, ng);
    if (n.type === "decision") {
      const cx = p.x + p.w / 2, cy = p.y + p.h / 2;
      el("polygon", { points: `${cx},${p.y} ${p.x + p.w},${cy} ${cx},${p.y + p.h} ${p.x},${cy}`, class: "diamond" }, g);
      const words = wrapWords(n.title, 24, 3);
      words.forEach((w, i) => { const t = el("text", { x: cx, y: cy + 4 + (i - (words.length - 1) / 2) * 15, "text-anchor": "middle", class: "dtext" }, g); t.textContent = w; });
    } else {
      const fo = el("foreignObject", { x: p.x, y: p.y, width: p.w, height: p.h }, g);
      fo.innerHTML = bubbleHTML(id);
    }
    g.addEventListener("click", (ev) => { ev.stopPropagation(); select(id); });
  });
  applyView();
}
function applyView() {
  const v = S.view;
  $("#viewport").setAttribute("transform", `translate(${v.tx},${v.ty}) scale(${v.k})`);
}
function bounds() {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  Object.values(S.layout.pos).forEach((p) => { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x + p.w); y1 = Math.max(y1, p.y + p.h); });
  return { x0, y0, x1, y1 };
}
function fit() {
  if (!S.layout) return;
  const b = bounds(), r = $("#svg").getBoundingClientRect();
  const k = Math.min(1.1, (r.width - 60) / (b.x1 - b.x0), (r.height - 60) / (b.y1 - b.y0));
  const kk = Math.max(0.55, k);          // tall flows: stay readable, start at the top, scroll/drag for the rest
  S.view = { k: kk, tx: r.width / 2 - ((b.x0 + b.x1) / 2) * kk, ty: kk === k ? r.height / 2 - ((b.y0 + b.y1) / 2) * kk : 30 - b.y0 * kk };
  applyView();
}
function centerOn(id, smooth) {
  const p = S.layout?.pos[id];
  if (!p) return;
  const r = $("#svg").getBoundingClientRect();
  const k = Math.max(S.view.k, 0.7);
  const target = { k, tx: r.width / 2 - (p.x + p.w / 2) * k, ty: r.height / 2.4 - (p.y + p.h / 2) * k };
  if (!smooth) { S.view = target; applyView(); return; }
  const from = { ...S.view }, t0 = performance.now();
  const step = (t) => {
    const a = Math.min(1, (t - t0) / 450), e = a * (2 - a);
    S.view = { k: from.k + (target.k - from.k) * e, tx: from.tx + (target.tx - from.tx) * e, ty: from.ty + (target.ty - from.ty) * e };
    applyView();
    if (a < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// pan & zoom
(function () {
  const svg = $("#svg");
  let drag = null;
  svg.addEventListener("pointerdown", (e) => { if (e.target.closest(".node")) return; drag = { x: e.clientX, y: e.clientY, tx: S.view.tx, ty: S.view.ty }; svg.classList.add("drag"); svg.setPointerCapture(e.pointerId); });
  svg.addEventListener("pointermove", (e) => { if (!drag) return; S.view.tx = drag.tx + e.clientX - drag.x; S.view.ty = drag.ty + e.clientY - drag.y; applyView(); });
  svg.addEventListener("pointerup", () => { drag = null; svg.classList.remove("drag"); });
  svg.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = svg.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    const k2 = Math.min(2.5, Math.max(0.15, S.view.k * Math.exp(-e.deltaY * 0.0015)));
    S.view.tx = mx - ((mx - S.view.tx) * k2) / S.view.k; S.view.ty = my - ((my - S.view.ty) * k2) / S.view.k; S.view.k = k2;
    applyView();
  }, { passive: false });
  svg.addEventListener("click", () => { S.selected = null; $("#panel").hidden = true; render(); });
  $("#fit").onclick = fit;
  $("#zoom-in").onclick = () => { S.view.k = Math.min(2.5, S.view.k * 1.2); applyView(); };
  $("#zoom-out").onclick = () => { S.view.k = Math.max(0.15, S.view.k / 1.2); applyView(); };
})();

// ---------------------------------------------------------------- panel
function select(id) {
  S.selected = id;
  render();
  showPanel(id);
}
function shotHTML(src, xy, caption) {
  return `<div class="shot" data-src="${esc(src)}" data-xy="${xy ? xy.join(",") : ""}" data-cap="${esc(caption)}"><img src="${esc(src)}" alt="">${xy ? '<span class="pin" hidden></span>' : ""}</div>`;
}
function showPanel(id) {
  const n = S.graph.nodes[id];
  const live = S.runNodes[id] || {};
  const st = nodeStatus(id);
  const h = [`<button class="close" id="pclose">✕</button><h2>${n.num ? n.num + ". " : ""}${esc(n.title)}</h2>`,
    `<div class="kind">${esc(n.kind || n.type)}${st ? ` · <span class="status ${esc(st)}">${esc(STATUS_PL[st] || st)}</span>` : ""}</div>`];
  if (live.question) h.push(`<p><b>Pytanie:</b> ${esc(live.question)}</p>`);
  if (live.error) h.push(`<div class="err">${esc(live.error)}</div>`);
  if (live.branch) h.push(`<p>Wybrana gałąź: <b>${esc(live.branch)}</b></p>`);
  const rec = n.screenshot, run = live.screenshot;
  if (rec && run) {
    h.push(`<div class="switch"><button data-mode="run" class="${S.panelMode === "run" ? "on" : ""}">ten przebieg</button><button data-mode="rec" class="${S.panelMode === "rec" ? "on" : ""}">nagranie</button></div>`);
    h.push(S.panelMode === "run" ? shotHTML(run, null, "Ekran po kroku w tym przebiegu") : shotHTML(rec, n.xy, "Ekran z nagrania"));
  } else if (run) h.push(shotHTML(run, null, "Ekran po kroku w tym przebiegu"));
  else if (rec) h.push(shotHTML(rec, n.xy, n.type === "procedure" ? "Pierwszy ekran procedury" : "Ekran z nagrania (czerwony punkt: miejsce kliknięcia)"));
  if (n.before) h.push(`<p class="kind">Przed akcją:</p>` + shotHTML(n.before, null, "Ekran przed akcją"));
  const rows = [...(n.detail || [])];
  if (live.duration != null) rows.push(["Czas kroku", live.duration + " s"]);
  if (live.reason) rows.push(["Dlaczego pominięty", live.reason]);
  if (live.values) Object.entries(live.values).forEach(([k, v]) => rows.push([k, JSON.stringify(v)]));
  if (rows.length) h.push(`<table>${rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</table>`);
  if (n.badges?.length) h.push(`<p class="kind">${n.badges.map(esc).join(" · ")}</p>`);
  const child = S.children.find((c) => c.node === id);
  if (child) h.push(`<button class="open" data-run="${esc(child.run_id)}">Pokaż przebieg ${esc(KIND_PL[child.kind] || child.kind)} (${esc(STATUS_PL[child.status] || child.status)})</button>`);
  if (n.ref && (n.ref.path || n.ref.ref)) h.push(`<button class="open" data-kind="${esc(n.ref.kind)}" data-ref="${esc(n.ref.path || n.ref.ref)}">Otwórz diagram: ${esc(n.ref.ref)}</button>`);
  const p = $("#panel");
  p.innerHTML = h.join("");
  p.hidden = false;
  $("#pclose").onclick = () => { p.hidden = true; S.selected = null; render(); };
  p.querySelectorAll(".switch button").forEach((b) => (b.onclick = () => { S.panelMode = b.dataset.mode; showPanel(id); }));
  p.querySelectorAll("button[data-run]").forEach((b) => (b.onclick = () => openRun(b.dataset.run, true)));
  p.querySelectorAll("button[data-kind]").forEach((b) => (b.onclick = () => openGraph(b.dataset.kind, b.dataset.ref, true)));
  p.querySelectorAll(".shot").forEach((s) => {
    const img = s.querySelector("img"), pin = s.querySelector(".pin");
    const xy = s.dataset.xy ? s.dataset.xy.split(",").map(Number) : null;
    if (pin && xy) img.onload = () => { pin.style.left = (xy[0] / img.naturalWidth) * 100 + "%"; pin.style.top = (xy[1] / img.naturalHeight) * 100 + "%"; pin.hidden = false; };
    s.onclick = () => lightbox(s.dataset.src, xy, s.dataset.cap);
  });
}
function lightbox(src, xy, cap) {
  const lb = $("#lightbox"), img = $("#lb-img"), m = $("#lb-mark");
  img.src = src; $("#lb-cap").textContent = cap || ""; m.hidden = true;
  img.onload = () => { if (xy) { m.style.left = (xy[0] / img.naturalWidth) * 100 + "%"; m.style.top = (xy[1] / img.naturalHeight) * 100 + "%"; m.hidden = false; } };
  lb.hidden = false;
}
$("#lightbox").onclick = () => ($("#lightbox").hidden = true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { $("#lightbox").hidden = true; } });

// ---------------------------------------------------------------- navigation
function setCrumbs() {
  $("#crumbs").innerHTML = S.crumbs.map((c, i) => (i < S.crumbs.length - 1 ? `<a data-i="${i}">${esc(c.label)}</a>` : `<b>${esc(c.label)}</b>`)).join(" › ");
  $("#crumbs").querySelectorAll("a").forEach((a) => (a.onclick = () => {
    const c = S.crumbs[+a.dataset.i];
    S.crumbs = S.crumbs.slice(0, +a.dataset.i);
    c.run ? openRun(c.run, true) : openGraph(c.kind, c.ref, true);
  }));
}
function setGraph(g) {
  S.graph = g;
  S.layout = layout(g);
  S.selected = null;
  $("#panel").hidden = true;
  render();
  fit();
}
async function openGraph(kind, ref, push) {
  try {
    const g = await api(`/api/graph?kind=${encodeURIComponent(kind)}&ref=${encodeURIComponent(ref)}`);
    S.run = null; S.runId = null; S.runNodes = {}; S.children = [];
    if (!push) S.crumbs = [];
    S.crumbs.push({ kind, ref, label: `${KIND_PL[g.kind] || g.kind}: ${g.name}` });
    setCrumbs();
    $("#banner").hidden = true;
    setGraph(g);
    markSelected(ref);
  } catch (e) { showError(e); }
}
async function openRun(id, push) {
  try {
    const r = await api(`/api/runs/${encodeURIComponent(id)}?since=0`);
    S.runId = id; S.runNext = r.next; S.run = r.state; S.runNodes = r.state.nodes; S.children = r.children; S.lastCurrent = "";
    if (!push) S.crumbs = [];
    S.crumbs.push({ run: id, label: `przebieg ${KIND_PL[r.state.kind] || r.state.kind}: ${r.state.name}` });
    setCrumbs();
    setGraph(r.graph);
    updateBanner();
    followCurrent(false);
    markSelected(id);
  } catch (e) { showError(e); }
}
function followCurrent(smooth) {
  if (!$("#follow").checked || !S.run) return;
  const cur = S.run.current?.[S.run.current.length - 1] || "";
  if (cur && cur !== S.lastCurrent) { S.lastCurrent = cur; centerOn(cur, smooth); }
}
function updateBanner() {
  const b = $("#banner"), r = S.run;
  if (!r) { b.hidden = true; return; }
  b.className = "banner";
  if (r.status === "waiting") { b.textContent = "Czeka na Twoją odpowiedź: " + (r.question || "potwierdź w kanale (Matrix / konsola)"); b.hidden = false; }
  else if (r.status === "failed" || r.status === "interrupted") { b.classList.add("failed"); b.textContent = (r.status === "interrupted" ? "Przebieg przerwany (proces nie żyje)" : "Błąd: ") + (r.error || ""); b.hidden = false; }
  else if (r.status === "running") { b.hidden = true; }
  else if (r.status === "ok") { b.classList.add("ok"); b.textContent = "Zakończony poprawnie"; b.hidden = false; setTimeout(() => (b.hidden = true), 2500); }
  else { b.textContent = STATUS_PL[r.status] || r.status; b.hidden = false; }
}
function showError(e) { const b = $("#banner"); b.className = "banner failed"; b.textContent = "Błąd: " + e.message; b.hidden = false; }

// ---------------------------------------------------------------- sidebar
function ago(t) {
  if (!t) return "";
  const s = Math.round(Date.now() / 1000 - t);
  if (s < 60) return `${s} s temu`;
  if (s < 3600) return `${Math.round(s / 60)} min temu`;
  if (s < 86400) return `${Math.round(s / 3600)} h temu`;
  return new Date(t * 1000).toLocaleString("pl-PL");
}
function markSelected(key) { document.querySelectorAll(".item").forEach((i) => i.classList.toggle("sel", i.dataset.key === key)); }
function renderSide() {
  const side = $("#side");
  if (S.tab === "live") {
    const active = S.runs.filter((r) => r.status === "running" || r.status === "waiting");
    const rest = S.runs.filter((r) => !(r.status === "running" || r.status === "waiting"));
    const item = (r) => `<div class="item" data-key="${esc(r.run_id)}" data-run="${esc(r.run_id)}">
      <div class="t"><span class="dot ${esc(r.status)}"></span>${r.parent ? "↳ " : ""}${esc(r.name)}</div>
      <div class="d">${esc(KIND_PL[r.kind] || r.kind)} · ${esc(STATUS_PL[r.status] || r.status)} · ${esc(ago(r.started))}</div>
      ${(r.status === "running" || r.status === "waiting") ? `<div class="d">${esc((r.current_titles || []).join(", "))}</div><div class="bar"><i style="width:${r.progress[1] ? Math.round((100 * r.progress[0]) / r.progress[1]) : 0}%"></i></div>` : ""}
    </div>`;
    side.innerHTML = `<h3>Uruchomione teraz</h3>${active.map(item).join("") || '<div class="item"><div class="d">Nic nie działa.</div></div>'}<h3>Ostatnie przebiegi</h3>${rest.map(item).join("") || '<div class="item"><div class="d">Brak.</div></div>'}`;
    side.querySelectorAll("[data-run]").forEach((d) => (d.onclick = () => { openRun(d.dataset.run, false); document.body.classList.remove("menu"); }));
    $("#live-count").textContent = active.length || "";
  } else {
    const L = S.library || { workflows: [], procedures: [], recordings: [] };
    const sec = (title, kind, list) => `<h3>${title}</h3>` + (list.map((e) => `<div class="item" data-key="${esc(e.path)}" data-kind="${kind}" data-ref="${esc(e.path)}">
      <div class="t">${esc(e.name)}</div><div class="d">${esc(e.description || "")}${e.steps ? ` · ${e.steps} kroków` : ""}</div></div>`).join("") || '<div class="item"><div class="d">Brak.</div></div>');
    side.innerHTML = sec("Workflowy", "workflow", L.workflows) + sec("Procedury (nauczone zadania)", "procedure", L.procedures) + sec("Nagrania", "recording", L.recordings);
    side.querySelectorAll("[data-kind]").forEach((d) => (d.onclick = () => { openGraph(d.dataset.kind, d.dataset.ref, false); document.body.classList.remove("menu"); }));
  }
  const cur = S.crumbs[S.crumbs.length - 1];
  if (cur) markSelected(cur.run || cur.ref);
}
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = async () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  S.tab = b.dataset.tab;
  if (S.tab === "library" && !S.library) S.library = await api("/api/library").catch(() => null);
  renderSide();
}));

// ---------------------------------------------------------------- polling
async function pollRuns() {
  try { S.runs = await api("/api/runs"); if (S.tab === "live") renderSide(); else $("#live-count").textContent = S.runs.filter((r) => r.status === "running" || r.status === "waiting").length || ""; } catch (e) { /* server restarting */ }
  setTimeout(pollRuns, 2000);
}
async function pollRun() {
  let delay = 1000;
  if (S.runId) {
    try {
      const id = S.runId;
      const r = await api(`/api/runs/${encodeURIComponent(id)}?since=${S.runNext}`);
      if (id === S.runId) {
        const changed = r.next !== S.runNext || r.state.status !== S.run.status || JSON.stringify(r.children) !== JSON.stringify(S.children);
        S.runNext = r.next; S.run = r.state; S.runNodes = r.state.nodes; S.children = r.children;
        if (changed) { render(); updateBanner(); followCurrent(true); if (S.selected) showPanel(S.selected); }
        if (!["running", "waiting"].includes(r.state.status) && !r.children.some((c) => c.status === "running")) delay = 4000;
      }
    } catch (e) { delay = 3000; }
  }
  setTimeout(pollRun, delay);
}

// deep links: #run=<id> | #workflow=<path> | #procedure=<path> | #recording=<path>
async function boot() {
  pollRuns();
  pollRun();
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("run")) openRun(h.get("run"));
  else for (const k of ["workflow", "procedure", "recording"]) if (h.get(k)) { openGraph(k, h.get(k)); break; }
  if (h.get("tab") === "library") document.querySelector('.tabs button[data-tab="library"]').click();
  else {
    // open the newest running run if nothing was asked for
    setTimeout(() => { if (!S.graph) { const r = S.runs.find((x) => x.status === "running" || x.status === "waiting"); if (r) openRun(r.run_id); } }, 600);
  }
}
$("#menu").onclick = () => document.body.classList.toggle("menu");
window.addEventListener("resize", () => S.layout && applyView());
window.addEventListener("hashchange", () => {
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("run")) openRun(h.get("run"));
  else for (const k of ["workflow", "procedure", "recording"]) if (h.get(k)) { openGraph(k, h.get(k)); break; }
});
boot();
