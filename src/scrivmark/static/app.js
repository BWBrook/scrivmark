"use strict";

const S = { st: null, key: null, editing: null, active: null, cur: -1, selPosted: false, compose: {}, open: new Set(), popDraft: null, edits: {}, markup: "all", orig: null, compare: null };
const F = { open: false, resolved: true, notes: true };
try {
  F.resolved = localStorage.getItem("scrivmark-show-resolved") !== "off";
  F.notes = localStorage.getItem("scrivmark-show-notes") !== "off";
} catch { /* ignore */ }
const MODES = ["reviewer", "author", "signoff", "waiting", "read", "closed", "home", "setup"];
function syncBodyClasses() {
  for (const m of MODES) document.body.classList.toggle(m, !!S.st && S.st.mode === m);
  document.body.classList.toggle("queue-open", Q.open);
  document.body.classList.toggle("hide-resolved", !F.resolved);
  document.body.classList.toggle("hide-notes", !F.notes);
  document.body.classList.toggle("compare-mode", !!S.compare);
}
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const doc = $("#doc"), margin = $("#margin"), tool = $("#tool"), pop = $("#pop");
const GENERATED = "span.citation, a.scrv-xref, .scrv-eqno, math, .scrv-unresolved, a.footnote-ref";
const OPAQUE = "span.citation, a.scrv-xref, math, .scrv-unresolved, a.footnote-ref";
const HISTORICAL = ".scrv-del, .scrv-old, .edit, .pin-block";
const PLACEHOLDER = "￼";

const projectBase = location.pathname.replace(/\/$/, "");
const jump = new URLSearchParams(location.search);
history.replaceState(null, "", location.pathname);
$("a[href='/read']").href = projectBase + "/read";
$("a[target='scrivmark-read']").target += projectBase;
$("#qsummary").href = projectBase + "/api/summary";

// Shown after a short delay, so quick requests don't flash it, and hidden after
// another, so a save followed by the page refresh reads as one piece of work.
const busy = { n: 0, label: "", show: null, hide: null };

function working(label) {
  busy.n++;
  busy.label = label;
  clearTimeout(busy.hide);
  const box = $("#busy");
  if (!box.hidden) box.querySelector(".busylabel").textContent = label;
  else if (!busy.show) busy.show = setTimeout(() => {
    busy.show = null;
    if (!busy.n) return;
    box.querySelector(".busylabel").textContent = busy.label;
    box.hidden = false;
  }, 250);
  return () => {
    if (--busy.n) return;
    clearTimeout(busy.show);
    busy.show = null;
    busy.hide = setTimeout(() => { if (!busy.n) $("#busy").hidden = true; }, 300);
  };
}

async function api(path, body, label) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  };
  const end = working(label || (body === undefined ? "Updating the page…" : "Saving…"));
  try {
    let r;
    try { r = await fetch(projectBase + path, opts); }
    catch {
      $("#conn").hidden = false;
      throw Object.assign(new Error("Connection interrupted. Check the current review after reconnecting before trying again."), {disconnected:true});
    }
    if (typeof EventSource !== "undefined" && es.readyState === EventSource.OPEN) $("#conn").hidden = true;
    const j = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
    if (!r.ok) throw Object.assign(new Error(j.error || "Something went wrong"), j);
    return j;
  } finally { end(); }
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k.nodeType ? k : String(k));
  return e;
}

function notice(msg, ms, action) {
  const n = $("#notice");
  n.replaceChildren(msg || "");
  if (action) n.append(" ", el("button", { onclick: () => { n.hidden = true; action.run(); } }, action.label));
  n.hidden = !msg;
  clearTimeout(notice.t);
  if (ms) notice.t = setTimeout(() => (n.hidden = true), ms);
}

// Unsent work (replies, comment edits, the selection popup, source edits) is
// kept in this browser per round, so a reload, a refresh or a stale selection
// does not lose it.
let workTimer = null;
const touched = new Set();

const readerFamily = st => st?.reading_scope?.split(":")[0];
function workKey() { return S.st?.round ? "scrivmark-work:" + readerFamily(S.st) : null; }

// Several tabs may be open on one round, so only the entries this tab has
// touched are written or removed; another tab's unsent work is left alone.
function saveWork(now = false, ...keys) {
  keys.forEach(k => touched.add(k));
  clearTimeout(workTimer);
  const write = () => {
    const k = workKey();
    if (!k || !touched.size) return;
    const data = ScrivmarkReading.get(k) || {};
    data.compose = data.compose || {};
    data.edits = data.edits || {};
    for (const t of touched) {
      const [kind, ...rest] = t.split("|");
      const id = rest.join("|");
      if (kind === "compose") { if (S.compose[id]) data.compose[id] = S.compose[id]; else delete data.compose[id]; }
      if (kind === "edit") { if (S.edits[id]) data.edits[id] = S.edits[id]; else delete data.edits[id]; }
      if (kind === "pop") data.popDraft = S.popDraft;
    }
    touched.clear();
    const live = new Set([...S.st.threads, ...S.st.drafts, ...S.st.asks].map(x => x.id));
    for (const id of Object.keys(data.compose)) if (!id.startsWith("response:") && !live.has(id.split(":")[1])) delete data.compose[id];
    ScrivmarkReading.set(k, Object.keys(data.compose).length || data.popDraft || Object.keys(data.edits).length ? data : null);
  };
  if (now) write(); else workTimer = setTimeout(write, 300);
}

function restoreWork() {
  const k = workKey();
  if (!k) return;
  const data = ScrivmarkReading.get(k);
  if (!data) {
    // Earlier versions kept one anonymous draft per project and round.
    const legacy = `scrivmark-work:${S.st.project.path}:${S.st.round.id}`;
    const saved = ScrivmarkReading.get(legacy);
    if (saved) setTimeout(() => {
      if (workKey() !== k) return;
      notice("There is unsent work from an older version without an author. Recover it only if it belongs to you.", 0,
        { label:"Recover my work", run: () => {
          if (workKey() !== k || ScrivmarkReading.get(k)) return;
          ScrivmarkReading.set(k,saved);
          if (!ScrivmarkReading.blocked) ScrivmarkReading.set(legacy,null);
          restoreWork(); draw();
        } });
    }, 0);
    return;
  }
  Object.assign(S.compose, data.compose || {});
  S.popDraft = data.popDraft || null;
  S.edits = data.edits || {};
  const left = [];
  if (S.popDraft) left.push(`an unsent ${S.popDraft.act === "ask" ? "question" : "comment"} on “${(S.popDraft.quote || "").slice(0, 40)}”`);
  const edits = Object.values(S.edits);
  if (edits.length) left.push(`${edits.length === 1 ? "an unsaved edit" : `${edits.length} unsaved edits`} (${edits.map(x => `${x.file} line ${x.first}`).join(", ")})`);
  if (left.length) {
    setTimeout(() => notice(`Kept from before: ${left.join(" and ")}. Select the passage again to finish a comment; open the passage with ✎ to restore an edit.`, 0,
      { label: "Discard them", run: () => { const slots = Object.keys(S.edits); S.popDraft = null; S.edits = {};
        saveWork(true, "pop|", ...slots.map(x => `edit|${x}`)); } }), 0);
  }
}

function fail(e) {
  notice(e.stale ? "The review changed while you were working; it has refreshed. Please try again." : e.message, 10000);
  if (e.stale) load(true);
}

// ------------------------------------------------------------------ loading

let loading = 0, activeLoad;
function load(force = false) {
  activeLoad = loadLatest(force);
  return activeLoad;
}

async function loadLatest(force) {
  const generation = ++loading;
  let st;
  try { st = await api("/api/state"); } catch (e) {
    notice(e.message);
    if (!S.st) doc.replaceChildren(el("p", { class: "loading" }, `The manuscript could not be loaded: ${e.message}`));
    return;
  }
  // A filesystem event can overtake the refresh after a write. Wait for
  // that newer page too before offering a new handover or acting on it.
  if (generation !== loading) return activeLoad;
  if (!force && st.key === S.key) return;
  if (S.editing) { notice("The manuscript changed elsewhere; the page will refresh when you finish editing."); return; }
  if (S.wording && st.reading_scope === S.st.reading_scope) {
    if (st.key !== S.key) S.wording.stale();
    return;
  }
  if (S.st && S.st.key !== st.key) {
    if (S.popReturn) closePop();
    if (preflightbox.open && !preflightbox.dataset.busy) {
      const confirm = $("#pf-body .dlg-acts button:last-child");
      if (confirm) confirm.disabled = true;
      if (!$("#pf-stale")) $("#pf-body").prepend(el("div", { id: "pf-stale", class: "dlg-warn" },
        "The round changed. Check the updated preview before confirming. ",
        el("button", { onclick: () => preflightbox.refresh?.() }, "Refresh preview")));
    }
    if (S.compare?.offlinePayload) S.compare.stale = true;
  }
  const keep = scrollAnchor();
  const focus = document.activeElement.closest("#doc .scrv-b");
  const focusedChange = document.activeElement.dataset.c;
  ScrivmarkReading.flush();
  const newReader = S.st?.reading_scope !== st.reading_scope;
  const passage = !newReader && ScrivmarkReading.capture();
  const round = r => (r && r.round ? r.round.id : null);
  const proj = r => (r && r.project ? r.project.path : null);
  const switchedProj = !S.st || proj(S.st) !== proj(st);
  const fresh = switchedProj || round(S.st) !== round(st) || readerFamily(S.st) !== readerFamily(st);
  if (fresh && S.st) {
    saveWork(true); S.compose = {}; S.popDraft = null; S.edits = {}; touched.clear(); closePop();
    S.compare = null; $("#comparebar").hidden = true;
    CMP.files = [];
    if (preflightbox.open) preflightbox.close();
    if (comparebox.open) comparebox.close();
  }
  if (S.st && S.key !== st.key) {
    Exchange.close();
    if ($("#linkbox").open) $("#linkbox").close();
  }
  S.st = st; S.key = st.key;
  if (fresh) restoreWork();
  tool.hidden = true;
  S.sel = null;
  if (newReader) $("#wording-undo")?.remove();
  draw();
  if (newReader) ScrivmarkReading.mount(st.reading_scope, () => !historical() && !S.editing, !jump.has("round"));
  else if (switchedProj) scrollTo(0, 0);
  else if (!ScrivmarkReading.restore(passage)) restoreScroll(keep);
  if (focus && !newReader && !historical()) {
    const same = findBlock(focus.dataset.file, Number(focus.dataset.lines.split("-")[0]));
    const mark = focusedChange && same && $$("[data-c]", same).find(m => m.dataset.c === focusedChange);
    if (mark) mark.focus({ preventScroll: true });
    else focusBlock(same);
  }
}

function scrollAnchor() {
  const b = $$(".scrv-b", doc).find(x => x.getBoundingClientRect().bottom > 60);
  return b ? { file: b.dataset.file, lines: b.dataset.lines, top: b.getBoundingClientRect().top, y: scrollY } : { y: scrollY };
}

function restoreScroll(a) {
  const b = a.file && $$(".scrv-b", doc).find(x => x.dataset.file === a.file && x.dataset.lines === a.lines);
  if (b) scrollBy(0, b.getBoundingClientRect().top - a.top);
  else scrollTo(0, a.y);
}

// ------------------------------------------------------------------ drawing

const MODE = { reviewer: "Reviewing", author: "Responding", signoff: "Signing off", waiting: "Waiting", read: "Reading", closed: "Closed", home: "Manuscripts", setup: "Setup" };
const WAITING = {
  open: "The reviewer is reviewing this round.",
  returned: "The authors have this round: they are deciding the changes and replying.",
  responded: "The reviewer is signing off.",
};

function byline(by, agent) { return agent ? `${by} · ${agent}` : by; }
function historical() { return !!S.compare || S.markup === "original"; }
function readonly() { return historical() || S.st.mode === "closed" || S.st.mode === "waiting"; }
function decisionLine(c) {
  return `${c.state} by ${byline(c.by, c.agent)}${c.because ? `: ${c.because}` : ""}`;
}
function contestLines(c) {
  return (c.contested || []).map(k => el("div", { class: "contested" }, `contested by ${byline(k.by, k.agent)}: ${k.because}`));
}
function newTag() { return el("span", { class: "newtag" }, "new"); }

function pending() { return S.st.changes.filter(c => c.state === "pending"); }
function acceptedLive() { return S.st.mode === "reviewer" ? S.st.changes.filter(c => c.state === "accepted") : []; }
function canDecide() { return !historical() && (S.st.mode === "author" || S.st.mode === "reviewer"); }

let autoNext = false;
try { autoNext = localStorage.getItem("scrivmark-autonext") === "on"; } catch { autoNext = false; }

function setMarkup(val) {
  const v = ["all", "simple", "none", "original"].includes(val) ? val : "all";
  if (v === "original" && S.editing) {
    notice("Finish or cancel your current edit before switching to Original.", 5000);
    const sel = $("#markup");
    if (sel) sel.value = S.markup;
    return;
  }
  const wasOrig = S.markup === "original";
  S.markup = v;
  document.body.dataset.markup = v;
  const sel = $("#markup");
  if (sel && sel.value !== v) sel.value = v;
  if (v !== "original") {
    try { localStorage.setItem("scrivmark-markup", v); } catch { /* ignore */ }
  }
  if (v === "original") {
    if (S.compare) { S.compare = null; $("#comparebar").hidden = true; syncBodyClasses(); }
    closePop();
    tool.hidden = true;
    if (S.st) draw();
    return;
  }
  if (S.compare) return;
  if (wasOrig && S.st) {
    if (S.origNotice) { S.origNotice = false; notice(""); }
    draw();
    return;
  }
  if (S.st) requestAnimationFrame(() => layoutMargin());
}
try { setMarkup(localStorage.getItem("scrivmark-markup") || "all"); } catch { setMarkup("all"); }
$("#markup").addEventListener("change", e => setMarkup(e.target.value));

async function showOriginal() {
  if (!S.st) return;
  const shown = S.st;
  let orig;
  try { orig = await api("/api/original", undefined, "Loading original manuscript…"); }
  catch (e) { fail(e); setMarkup("all"); return; }
  if (S.st !== shown || S.markup !== "original" || S.compare || orig.round !== (S.st.round?.id || null)) return;
  S.orig = orig;
  updateCoverage(orig);
  doc.innerHTML = orig.html;
  Evidence.decorate();
  margin.replaceChildren();
  $("#hint").hidden = true;
  $("#files").hidden = true;
  $("#statement").hidden = true;
  for (const img of $$("img", doc)) {
    img.classList.add("zoomable");
    img.title = "Click to zoom";
    img.addEventListener("click", e => { e.stopPropagation(); openZoom(img); });
  }
  for (const a of $$('a[href^="#ref-"]', doc)) {
    const ref = document.getElementById(a.getAttribute("href").slice(1));
    if (ref) a.title = ref.textContent.trim().replace(/\s+/g, " ");
  }
  S.origNotice = true;
  const desc = orig.round
    ? `Showing the original manuscript before round ${orig.round} (${(orig.base || "").slice(0, 7)}) — read-only.`
    : "Showing the original manuscript (no active review round) — read-only.";
  notice(desc, 0, { label: "Back to All markup", run: () => setMarkup("all") });
  if (F.open) buildOutline();
}

function canApplyDraft(d) {
  return d.wording !== null && !!d.line && d.where && d.where.state === "ok"
    && ["exact", "moved"].includes(d.where.how) && d.current === d.anchor.exact
    && d.anchor.selection?.replaceable !== false;
}

function draftBulkButtons(drafts, shown) {
  const btns = [el("button", { class: "primary", onclick: () => reviewDrafts(shown) },
    drafts.length === 1 ? "Preview draft" : "Compare alternatives")];
  btns.push(el("button", { class: "danger", onclick: ev => dropAllDrafts(drafts, shown, ev.currentTarget) },
    drafts.length === 1 ? "Drop draft" : "Drop all"));
  return btns;
}

function liveEditCount() {
  const marks = $$(".scrv-del, .scrv-ins, .scrv-old, .scrv-ins-block", doc);
  let n = 0;
  for (let i = 0; i < marks.length; i++) {
    const m = marks[i], next = marks[i + 1];
    if (m.matches(".scrv-del") && next && next.matches(".scrv-ins") && m.nextElementSibling === next) i++;
    n++;
  }
  return n;
}

function draw() {
  Evidence.close(false);
  const st = S.st;
  syncBodyClasses();
  const hb = $("#hubbtn");
  hb.hidden = !st.hub;
  if (st.hub) $("#hubname").textContent = st.project ? st.project.name : "Manuscripts";
  if (st.mode === "home" || st.mode === "setup") {
    $("#hubhome").hidden = false;
    $("#comparebar").hidden = true;
    if (Q.open) toggleQueue(false);
    if (F.open) toggleOutline(false);
    if (S.waitNotice || S.origNotice) { S.waitNotice = false; S.origNotice = false; notice(""); }
    if (st.mode === "home") renderHubHome();
    else renderHubSetup(st.project);
    return;
  }
  $("#hubhome").hidden = true;
  document.title = (st.project.title || st.project.name) + " · scrivmark";
  $("#single-name").textContent = st.hub ? "" : st.project.name;
  $("#mode").textContent = MODE[st.mode];
  $("#mode").className = `badge ${st.mode}`;
  const r = st.round;
  const who = st.me ? ` · you are ${st.me}` : "";
  $("#roundid").textContent = r ? `${r.id} · ${st.mode === "author" ? "from " + r.reviewer.name : "reviewing " + r.author_branch}${who}` : st.branch;
  $("#roundbtn").disabled = historical();
  $("#markup").disabled = !!S.compare;
  if (historical()) {
    closePop();
    tool.hidden = true;
    $("#wording-undo")?.remove();
    $("#statement").hidden = $("#hint").hidden = $("#files").hidden = true;
    $("#counts").textContent = S.compare ? "Compare · read only" : "Original · read only";
    $("#qdone").parentElement.hidden = $("#qsummary").hidden = true;
    if (Q.open) drawQueue();
  } else {
    $("#qdone").parentElement.hidden = $("#qsummary").hidden = false;
    updateCoverage(st);
  }
  if (S.compare) {
    drawCompare();
    return;
  }
  $("#comparebar").hidden = true;
  if (S.markup === "original") {
    showOriginal();
    return;
  }
  if (S.origNotice) { S.origNotice = false; notice(""); }
  const stmt = $("#statement");
  stmt.hidden = !(r && st.mode !== "reviewer");
  if (S.waitNotice && st.mode !== "waiting" && st.mode !== "read") { S.waitNotice = false; notice(""); }
  if (r) stmt.textContent = r.statement;
  doc.innerHTML = st.html;
  if (canDecide() && pending().length) doc.append(changesBulkBar(pending(), st.mode));
  if (st.mode === "reviewer" && st.drafts.length) doc.append(keepAllBar(st.drafts));
  decorate();
  drawOther();
  drawCounts();
  if (st.mode === "read") {
    S.waitNotice = true;
    notice(`Reading only on branch ${st.branch}.`, 0, { label: "Start or open a round…", run: () => openRoundBox() });
  } else if (st.mode === "waiting") {
    S.waitNotice = true;
    notice(`${WAITING[r.status] || "Not your turn."} This page is read-only and updates when the round comes back to you.`, 0,
      { label: "Manage rounds / persona…", run: () => openRoundBox() });
  } else if (st.warnings.length) notice("pandoc: " + st.warnings.join(" "), 10000);
  requestAnimationFrame(() => {
    if (historical() || st !== S.st) return;
    buildMargin();
    if (F.open) buildOutline();
    if (Q.open) { drawQueue(); queueStatus(); }
    if (jump.has("round")) followJump();
    if (S.advanceNext && !historical()) {
      const order = S.advanceNext;
      S.advanceNext = null;
      const next = order.map(key => st.changes.find(c => (c.key || c.id) === key && c.state === "pending")).find(Boolean);
      const nxt = next ? $(`[data-c~="${next.id}"][tabindex]`, doc) : $("[data-c][tabindex]", doc);
      if (nxt) { nxt.scrollIntoView({ block: "center", behavior: "smooth" }); nxt.focus({ preventScroll: true }); openDecision(nxt); }
    }
  });
}

function drawCounts() {
  const st = S.st, open = st.threads.filter(t => t.status === "open").length;
  const p = pending().length, acc = acceptedLive().length;
  let txt = `${open} open comment${open === 1 ? "" : "s"}`;
  if (st.mode === "reviewer") {
    const editPart = p ? `${p} tracked edit${p === 1 ? "" : "s"}${acc ? ` (${acc} kept)` : ""}`
      : acc ? `${acc} kept edit${acc === 1 ? "" : "s"}` : "";
    if (editPart) txt = editPart + " · " + txt;
    if (st.drafts.length) txt += ` · ${st.drafts.length} agent draft${st.drafts.length === 1 ? "" : "s"}`;
  }
  const asks = st.asks.length;
  if (asks) txt += ` · ${asks} ask${asks === 1 ? "" : "s"}`;
  if (st.mode === "author") {
    txt = `${p} change${p === 1 ? "" : "s"} to decide · ` + txt;
  } else if (st.mode === "signoff" && p) {
    txt = `${p} contested change${p === 1 ? "" : "s"} with the authors · ` + txt;
  }
  const fresh = st.threads.filter(t => t.new).length + st.changes.filter(c => c.new).length;
  if (fresh && st.mode !== "reviewer") txt += ` · ${fresh} new`;
  $("#counts").textContent = st.round ? txt : "";
  const hint = $("#hint");
  const shown = st.rev;
  const rows = [];
  if (st.mode === "reviewer") {
    if (p) {
      rows.push(el("div", { class: "hint-row" },
        el("span", { class: "hint-text" },
          `${p} tracked edit${p === 1 ? "" : "s"} — click any edit inline (or open Items) to keep or reject edits. Kept edits still go to the author.`),
        el("span", { class: "hint-acts" },
          el("button", { class: "primary", onclick: ev => decideAll("accept", p, shown, ev.currentTarget) }, `${st.mode === "reviewer" ? "Keep" : "Accept"} all ${p}`),
          el("button", { class: "danger", onclick: ev => decideAll("reject", p, shown, ev.currentTarget) }, `Reject all ${p}`),
          acc ? el("button", { onclick: () => undo("all") }, `Show kept edits (${acc})`) : null,
          !st.drafts.length ? el("button", { onclick: () => openPreflight("return") }, "Return review…") : null)));
    } else if (acc) {
      rows.push(el("div", { class: "hint-row" },
        el("span", { class: "hint-text" }, `${acc} kept edit${acc === 1 ? "" : "s"} hidden from redline (still included when you return the round).`),
        el("span", { class: "hint-acts" },
          el("button", { onclick: () => undo("all") }, `Show kept edits (${acc})`),
          !st.drafts.length ? el("button", { class: "primary", onclick: () => openPreflight("return") }, "Return review…") : null)));
    }
    if (st.drafts.length) {
      rows.push(el("div", { class: "hint-row" },
        el("span", { class: "hint-text" },
          `${st.drafts.length} pending agent draft${st.drafts.length === 1 ? "" : "s"} (lavender — private until approved).`),
        el("span", { class: "hint-acts" }, ...draftBulkButtons(st.drafts, shown))));
    } else if (!p && !acc) {
      const started = st.threads.length || asks || st.sample_added;
      rows.push(el("div", { class: "hint-row" },
        el("span", { class: "hint-text" }, started
          ? "Check the comments and any answered Asks in the preview before returning your review."
          : "Select a phrase to suggest wording, comment or pin evidence. Use the pencil for longer edits."),
        el("span", { class: "hint-acts" },
          el("button", { class: started ? "primary" : "", onclick: () => openPreflight("return") }, "Return review…"))));
    }
  } else if (st.mode === "author" && p) {
    rows.push(el("div", { class: "hint-row" },
      el("span", { class: "hint-text" }, `${p} tracked change${p === 1 ? "" : "s"} to decide — click any edit inline (or open Items) to accept or reject, or decide all:`),
      el("span", { class: "hint-acts" },
        el("button", { class: "primary", onclick: ev => decideAll("accept", p, shown, ev.currentTarget) }, `${st.mode === "reviewer" ? "Keep" : "Accept"} all ${p}`),
        el("button", { class: "danger", onclick: ev => decideAll("reject", p, shown, ev.currentTarget) }, `Reject all ${p}`))));
  } else if (st.mode === "author" && !open) {
    rows.push(el("div", { class: "hint-row" },
      el("span", { class: "hint-text" }, "Everything is decided. Merge the review into the author branch, or send it back to the reviewer for sign-off."),
      el("span", { class: "hint-acts" },
        el("button", { class: "primary", onclick: () => openPreflight("close") }, "Close & merge…"),
        el("button", { onclick: () => openPreflight("respond") }, "Send back for sign-off…"))));
  } else if (st.mode === "author") {
    rows.push(el("div", { class: "hint-row" },
      el("span", { class: "hint-text" }, `All tracked changes are decided (${open} comment${open === 1 ? "" : "s"} still open).`),
      el("span", { class: "hint-acts" },
        el("button", { class: "primary", onclick: () => openPreflight("respond") }, "Send back for sign-off…"),
        el("button", { onclick: () => openPreflight("close") }, "Close & merge…"))));
  } else if (st.mode === "signoff") {
    rows.push(el("div", { class: "hint-row" },
      el("span", { class: "hint-text" }, "Reply, resolve or reopen comments, and contest any decision from Items. Then close & merge, or send back to the authors."),
      el("span", { class: "hint-acts" },
        el("button", { class: "primary", onclick: () => openPreflight("close") }, "Close & merge…"),
        el("button", { onclick: () => openPreflight("return") }, "Send back to authors…"))));
  }
  if (st.mode === "signoff" || st.mode === "author") $(".hint-acts", rows[0]).prepend(Exchange.button(st));
  if (st.mode === "waiting" && st.round.returned) rows.push(el("div", { class:"hint-row" },
    el("span", {class:"hint-text"}, "Read the saved handover while you wait."), Exchange.button(st)));
  if (st.practice) rows.push(practiceGuide(st));
  hint.replaceChildren(...rows);
  hint.hidden = !rows.length;
}

function practiceGuide(st) {
  const turn = st.round?.handovers?.length || 0;
  const author = st.round?.author?.name || (st.round?.reviewer?.name === "Sam Student" ? "Terry Writer" : "Sam Student");
  const steps = {
    read: "Choose Start or open a round, or press r. You can play the reviewer and author in this local copy. After closing, use View record in Rounds to prepare a response.",
    reviewer: "Select “proves” and suggest “suggests”. Select “120 burrows” and use Comment to ask whether the rows add up. Dismiss the sample answered Ask, then check who receives it in Return review.",
    waiting: st.round?.status === "returned"
      ? `Open Rounds (r). Under Identity & persona, enter ${author} and choose Switch persona to answer as the author.`
      : "Open Rounds (r). Choose Reset under Identity & persona to sign off as the original reviewer.",
    author: turn > 2
      ? "Check the four rows in the table. Use the pencil to restore 120 burrows, reply to the reviewer and resolve the question. Send it back for sign-off."
      : "Accept the edit. Reply that four groups of 30 make 120 and resolve the comment. Use the pencil to change “suggests that” to “tests whether” and 120 burrows to 132. Leave the table alone. Send back for sign-off.",
    signoff: turn > 2
      ? "Open Since you returned it to check the correction and reply. When satisfied, close and merge. Choose Read record and preview a response for a reader."
      : "Open Since you returned it. Check the wording and compare the new count with the table. On the number, choose Ask about this and add a comment. Then send back to authors.",
    closed: "Reopen the record in Rounds. Select one discussion and preview a response for a reader."
  };
  const guide = el("details", {class:"practice-steps"},
    el("summary", {}, "Practice a reply round"), el("p", {}, steps[st.mode] || steps.read));
  if (st.mode === "reviewer" && !st.sample_added) {
    const example = el("button", {onclick:async () => {
      example.disabled = true;
      try {
        await api("/api/ask/example", {rev:st.rev});
        await load(true);
        const card = $(".card.ask");
        card?.scrollIntoView({block:"center"});
        notice("This answer is a prewritten example. Dismiss its card, then open Return review to see who receives it.", 12000);
      } catch(e) { example.disabled = false; fail(e); }
    }}, "Add a sample answered Ask");
    guide.append(example);
  }
  if (st.hub) guide.append(el("button", {onclick:e => openTutorialProject(e.currentTarget, true)},
    "New practice copy"));
  guide.open = $(".practice-steps")?.open ?? st.mode === "read";
  return guide;
}

function reasonInput() {
  return el("input", { type: "text", class: "reason", placeholder: "Reason (optional)", "aria-label": "Reason for the decision (optional)" });
}

function decisionButtons(c, reason, advance = false) {
  const why = () => (reason && reason.value.trim()) || undefined;
  const revMode = S.st.mode === "reviewer", shown = S.st.rev;
  return [
    el("button", { class: "primary", title: revMode ? "Keep this edit and hide its redline" : "Accept this change",
      onclick: () => decide(c.id, "accept", why(), advance, shown) }, revMode ? "Keep edit" : "Accept"),
    el("button", { class: "danger", title: "Reject this edit and restore the original text",
      onclick: () => decide(c.id, "reject", why(), advance, shown), disabled: c.can_reject === false ? "" : null }, "Reject")];
}

function decisionActs(c) {
  const reason = S.st.mode === "author" ? reasonInput() : null;
  return el("div", { class: "acts" }, reason, ...decisionButtons(c, reason));
}

function drawOther() {
  const box = $("#files"), st = S.st;
  const files = st.changes.filter(c => c.type === "file");
  const placed = new Set($$("[data-c]", doc).flatMap(x => x.dataset.c.split(" ")));
  const unplaced = st.changes.filter(c => c.type !== "file" && c.state === "pending" && !placed.has(c.id));
  const rows = [
    ...unplaced.map(c => el("div", { class: "row other", "data-q": c.id, tabindex: "-1" },
      el("div", { class: "what" }, el("div", { class: "muted small" }, `${c.id} · ${c.file} · not shown in the running text`),
        el("pre", { class: "diff-old" }, c.base || "(nothing)"), el("pre", { class: "diff-new" }, c.reviewer || "(removed)"), ...contestLines(c)),
      canDecide() ? decisionActs(c) : null)),
    ...files.map(c => el("div", { class: "row", "data-q": c.state === "pending" ? c.id : null, tabindex: "-1" },
      el("div", { class: "what" }, `${c.id} · ${c.reviewer} — ${c.state}`,
        c.conflict ? el("pre", { class: "file-warning" }, c.conflict) : null,
        c.diff ? el("details", {}, el("summary", {}, "Inspect file changes"), el("pre", {}, c.diff)) :
        el("div", { class: "muted small" }, `To inspect: git diff ${st.round.base.slice(0, 8)} ${(st.round.returned || "").slice(0, 8)} -- ${c.file}`)),
      c.state === "pending" && canDecide() ? decisionActs(c) : null)),
  ];
  box.hidden = !rows.length;
  box.replaceChildren(el("div", { class: "muted" }, "Changes outside the running text:"), ...rows);
}

function editable() { return canDecide(); }

function decorate() {
  Evidence.decorate();
  for (const img of $$("img", doc)) {
    img.classList.add("zoomable");
    img.title = "Click to zoom";
    img.addEventListener("click", e => { e.stopPropagation(); openZoom(img); });
  }
  for (const a of $$('a[href^="#ref-"]', doc)) {
    const ref = document.getElementById(a.getAttribute("href").slice(1));
    if (ref) a.title = ref.textContent.trim().replace(/\s+/g, " ");
  }
  if (editable()) {
    for (const b of $$(".scrv-b", doc)) {
      const ref = b.classList.contains("scrv-ref");
      b.prepend(el("button", { class: "edit", title: ref ? "Edit this reference's entry in the bibliography file" : "Edit this passage's source",
        "aria-label": ref ? "Edit this reference" : "Edit this passage",
        onclick: e => { e.stopPropagation(); startEdit(b); } }, "✎"));
    }
  }
  if (S.st.mode === "reviewer" || S.st.mode === "author" || S.st.mode === "signoff") {
    const changes = new Map(pending().map(c => [c.id, c]));
    for (const x of $$("[data-c]", doc)) {
      const edits = x.dataset.c.split(" ").map(id => changes.get(id)).filter(Boolean);
      if (!edits.length) continue;
      x.tabIndex = 0;
      x.setAttribute("role", "button");
      const words = edits.map(c => `Original “${c.base || "empty"}”. Proposed “${c.reviewer || "empty"}”.`).join(" ");
      x.setAttribute("aria-label", words + " " + (canDecide()
        ? (S.st.mode === "reviewer" ? "Press Enter to keep or reject this edit" : "Press Enter to accept or reject this change")
        : "Contested change: press Enter to see why"));
    }
  }
  for (const t of S.st.threads) if (t.line) highlight(t);
  for (const d of S.st.drafts) if (d.line) highlight(d, "draft");
  for (const a of S.st.asks) if (a.line) highlight(a, "ask");
}

function findBlock(file, line) {
  return $$(".scrv-b", doc).find(b => {
    if (b.dataset.file !== file) return false;
    const [a, z] = b.dataset.lines.split("-").map(Number);
    return a <= line && line <= z;
  });
}

function plainQuote(s) {
  return s.replace(/\[[^\]]*@[^\]]*\]/g, " ").replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[*_`#]/g, "").replace(/\s+/g, " ").trim();
}

function highlight(t, kind = "") {
  const block = findBlock(t.anchor.file, t.line[0]);
  if (!block) return;
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, {
    acceptNode: n => n.parentElement.closest(`${HISTORICAL}, .scrv-eqno`) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  });
  let text = "", n, opaqueAt = null;
  const map = [];
  const TYPO = { "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " ", "\u2026": "..." };
  while ((n = walker.nextNode())) {
    const opaque = n.parentElement.closest(OPAQUE);
    if (opaque) {
      if (opaque !== opaqueAt) { text += PLACEHOLDER; map.push([opaque, -1]); opaqueAt = opaque; }
      continue;
    }
    opaqueAt = null;
    for (let i = 0; i < n.data.length; i++) {
      const raw = n.data[i];
      const out = /\s/.test(raw) ? " " : (TYPO[raw] ?? raw);
      for (const ch of out) {
        if (ch === " " && text.endsWith(" ")) continue;
        if (ch === "-" && text.endsWith("-") && raw === n.data[i - 1]) continue;
        text += ch;
        map.push([n, i]);
      }
    }
  }
  const matchSpec = spec => {
    if (!spec || !spec.text) return null;
    const at = [];
    for (let i = text.indexOf(spec.text); i >= 0; i = text.indexOf(spec.text, i + 1)) at.push(i);
    return at.length && at.length === spec.count ? { start: at[spec.nth], len: spec.text.length } : null;
  };
  const hit = matchSpec(t.hl) || matchSpec(t.hl && t.hl.fallback);
  if (!hit) { block.classList.add("block-hl"); t._mark = block; return; }
  const byNode = new Map(), opaques = [];
  for (let k = hit.start; k < hit.start + hit.len; k++) {
    const [node, off] = map[k];
    if (off === -1) { opaques.push(node); continue; }
    const r = byNode.get(node) || [off, off];
    r[1] = off;
    byNode.set(node, r);
  }
  let first = null;
  for (const [node, [s, e]] of byNode) {
    const range = document.createRange();
    range.setStart(node, s);
    range.setEnd(node, e + 1);
    const m = el("mark", { class: `scrv-hl${t.status === "resolved" ? " resolved" : ""}${kind ? " " + kind : ""}`, "data-t": t.id });
    try { range.surroundContents(m); } catch { continue; }
    m.addEventListener("click", ev => { ev.stopPropagation(); setActive(t.id); });
    first = first || m;
  }
  for (const o of opaques) {
    o.classList.add("scrv-hl");
    if (t.status === "resolved") o.classList.add("resolved");
    if (kind) o.classList.add(kind);
    o.dataset.t = t.id;
    o.addEventListener("click", ev => { ev.stopPropagation(); setActive(t.id); });
    first = first || o;
  }
  t._mark = first || block;
}

// ------------------------------------------------------------------ margin

function buildMargin() {
  const st = S.st;
  saveWork();
  const active = document.activeElement;
  const owned = active && active.matches && active.matches("textarea[data-key]") && margin.contains(active)
    ? { key: active.dataset.key, a: active.selectionStart, z: active.selectionEnd, dir: active.selectionDirection, top: active.scrollTop }
    : null;
  margin.replaceChildren();
  const items = [
    ...st.drafts.map(d => ({ ...d, kind: "draft" })),
    ...st.asks.map(a => ({ ...a, kind: "ask" })),
    ...st.threads.map(t => ({ ...t, kind: "thread" })),
  ];
  const card = { draft: draftCard, ask: askCard, thread: threadCard };
  const reopen = { draft: editDraft, ask: askComment, thread: replyBox };
  for (const it of items) {
    const c = card[it.kind](it);
    c.dataset.t = it.id;
    c.addEventListener("click", () => setActive(it.id, false));
    if (it.kind !== "ask") fold(c, it);
    margin.append(c);
    if (S.compose[`${it.kind}:${it.id}`]) reopen[it.kind](c, it, true);
    if (it.kind === "thread") for (const m of it.messages) if (S.compose[`msg:${it.id}:${m.id}`]) editMessage(c, it, m, true);
  }
  if (S.active) $$(".card", margin).forEach(c => c.classList.toggle("active", c.dataset.t === S.active));
  if (owned) {
    const ta = $(`textarea[data-key="${owned.key}"]`, margin);
    if (ta) {
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(owned.a, owned.z, owned.dir);
      ta.scrollTop = owned.top;
    }
  }
  layoutMargin();
}

const ABBREV = /(?:\b(?:e\.g|i\.e|et al|cf|vs|etc|Fig|Figs|Eq|Eqs|Dr|Mr|Mrs|Ms|Prof|No|ca|approx)|\b[A-Z])$/;

function firstSentence(text) {
  const t = text.trim();
  const end = /[.?!]["')\]]*(?:\s+(?=[A-Z])|\s*$)/g;
  let m, cut = t.length;
  while ((m = end.exec(t))) {
    if (m[0][0] === "." && ABBREV.test(t.slice(0, m.index))) continue;
    cut = m.index + m[0].trimEnd().length;
    break;
  }
  let s = t.slice(0, cut);
  if (s.length > 160) s = s.slice(0, s.lastIndexOf(" ", 160) > 60 ? s.lastIndexOf(" ", 160) : 160).replace(/[\s,;:]+$/, "") + "…";
  return s;
}

function composing(id) {
  return Object.keys(S.compose).some(k => k.split(":")[1] === id);
}

function applyFold(c) {
  if (!c.classList.contains("foldable")) return;
  const id = c.dataset.t, edit = composing(id), open = edit || id === S.active || S.open.has(id);
  const btn = $(".foldbtn", c);
  c.classList.toggle("collapsed", !open);
  btn.setAttribute("aria-expanded", String(open));
  btn.textContent = open ? "Show less" : btn.dataset.more;
  btn.hidden = edit;
}

function fold(c, it) {
  const body = $(".body", c);
  if (!body) return;
  const full = body.textContent.trim(), short = firstSentence(full);
  const replies = it.kind === "thread" ? it.messages.length - 1 : 0;
  const longWording = it.kind === "draft" && $(".wording", c) && $(".wording", c).textContent.length > 100;
  if (!full || (short === full && !replies && !longWording)) return;
  const trimmed = short === full || /[.?!…]$/.test(short) ? short : short + "…";
  body.after(el("span", { class: "short" }, trimmed));
  const btn = el("button", { class: "foldbtn", "aria-expanded": "false",
    onclick: e => { e.stopPropagation(); toggleFold(it.id); } });
  btn.dataset.more = replies ? `+${replies} ${replies === 1 ? "reply" : "replies"}` : "Show more";
  const acts = $(".acts", c);
  acts ? acts.before(btn) : c.append(btn);
  c.classList.add("foldable");
  applyFold(c);
}

function toggleFold(id) {
  if (S.open.has(id) || S.active === id) { S.open.delete(id); if (S.active === id) setActive(null, false); }
  else S.open.add(id);
  $$(".card", margin).forEach(applyFold);
  layoutMargin();
}

function layoutMargin() {
  const cards = $$(".card", margin).filter(c => getComputedStyle(c).display !== "none");
  if (!cards.length || getComputedStyle(cards[0]).position !== "absolute") {
    margin.style.minHeight = "";
    return;
  }
  const top0 = margin.getBoundingClientRect().top;
  const all = [...S.st.threads, ...S.st.drafts, ...S.st.asks];
  const placed = cards.map(c => {
    const it = all.find(x => x.id === c.dataset.t);
    return { c, want: it && it._mark ? it._mark.getBoundingClientRect().top - top0 : -1 };
  }).sort((a, b) => a.want - b.want);
  const k = placed.findIndex(x => x.c.dataset.t === S.active && x.want >= 0);
  for (let i = k - 1; i >= 0; i--) placed[i].want = Math.min(placed[i].want, placed[i + 1].want - placed[i].c.offsetHeight - 8);
  let y = 0;
  for (const x of placed) {
    const top = Math.max(x.want, y);
    x.c.style.top = `${top}px`;
    y = top + x.c.offsetHeight + 8;
  }
  margin.style.minHeight = `${y}px`;
}

function quoteLine(it) {
  const gone = plainQuote(it.anchor.removed || (it.current === "" ? it.anchor.exact : ""));
  if (gone) return el("div", { class: "quote", title: gone }, `“${gone}” (removed)`);
  const q = plainQuote(it.current ?? it.anchor.exact);
  if (!q) return el("div", { class: "quote" }, "Where text was removed");
  return el("div", { class: "quote", title: q }, `“${q}”`);
}

function threadCard(t) {
  const orphan = !t.line;
  const c = el("div", { class: `card ${t.status}${orphan ? " orphan" : ""}`, tabindex: "-1" },
    t.new ? newTag() : null,
    orphan ? el("div", { class: "warn" }, lostWhy(t)) : null,
    quoteLine(t),
    t.carried_from ? RecordView.button(t.carried_from.round, true, "Carried from " + t.carried_from.round + " · " + t.carried_from.thread) : null,
    ...Evidence.linked(t),
    ...t.messages.map(m => el("div", { class: "msg", "data-m": m.id },
      el("div", { class: "msghead" },
        el("span", { class: "by" }, byline(m.by, m.agent)),
        (t.editable || []).includes(m.id)
          ? el("button", { class: "msgedit", title: "Edit or delete your comment (until the other side has seen it)",
              onclick: e => { e.stopPropagation(); editMessage(c, t, m); } }, "Edit")
          : null),
      el("span", { class: "body msgbody" }, m.body))),
    t.status === "resolved" && t.resolved_by
      ? el("div", { class: "muted small resolvedby" }, `resolved by ${byline(t.resolved_by.by, t.resolved_by.agent)}`) : null);
  if (!S.st.round || readonly()) return c;
  c.append(el("div", { class: "acts" },
    orphan ? el("button", { class: "primary", title: "Select the passage in the text first",
      onmousedown: e => e.preventDefault(), onclick: e => { e.stopPropagation(); reattach(t.id); } }, "Attach to selection") : null,
    el("button", { onclick: e => { e.stopPropagation(); replyBox(c, t); } }, "Reply"),
    t.status === "open"
      ? el("button", { onclick: e => { e.stopPropagation(); setThread(t.id, "resolved"); } }, "Resolve")
      : el("button", { onclick: e => { e.stopPropagation(); setThread(t.id, "open"); } }, "Reopen")));
  return c;
}

function lostWhy(it) {
  return it.where && it.where.why === "ambiguous"
    ? "Lost its place: its passage appeared twice and one copy was removed, so which one this was about can't be told"
    : "Lost its place: its passage was rewritten past recognition";
}

function draftCard(d) {
  const shown = S.st.rev;
  const hasWording = d.wording !== null;
  const hasBody = !!(d.body && d.body.trim());
  const applyOk = canApplyDraft(d);
  const editedBlock = hasWording && d.line && !applyOk;
  const kindLabel = hasWording && hasBody ? "Agent draft · comment + edit"
    : hasWording ? "Agent draft · line edit"
    : "Agent draft · comment only";
  const c = el("div", { class: "card draft", tabindex: "-1" },
    el("div", { class: "tag" },
      el("span", { class: "kindpill" }, kindLabel),
      d.by ? el("span", {}, d.by) : null),
    !d.line ? el("div", { class: "warn" }, lostWhy(d) + (hasWording
      ? ". Its edit can't be applied automatically — edit the text yourself, keep comment only, or drop." : "")) : null,
    editedBlock ? el("div", { class: "warn" }, "Passage was edited after this draft was written, so its proposed wording can't be applied automatically.") : null,
    quoteLine(d),
    hasBody ? el("div", { class: "msg" }, el("span", { class: "body" }, d.body)) : el("div", { class: "muted small" }, "Line edit, no comment"),
    hasWording ? el("div", { class: `wording${applyOk ? "" : " stale"}`, title: applyOk ? "Applied as a tracked edit if kept" : "Cannot be applied automatically because the passage changed" },
      `→ ${d.wording || "(delete the passage)"}`) : null);
  c.append(el("div", { class: "acts" },
    applyOk
      ? el("button", { class: "primary", onclick: e => { e.stopPropagation(); reviewDrafts(shown, { id: d.id, action: "keep" }); } }, "Keep & apply")
      : hasWording && hasBody
        ? el("button", { class: "primary", onclick: e => { e.stopPropagation(); reviewDrafts(shown, { id: d.id, action: "comment" }); } }, "Keep comment only")
        : !hasWording
          ? el("button", { class: "primary", onclick: e => { e.stopPropagation(); reviewDrafts(shown, { id: d.id, action: "keep" }); } }, "Keep")
          : null,
    el("button", { onclick: e => { e.stopPropagation(); editDraft(c, d); } }, "Edit"),
    el("button", { onclick: e => { e.stopPropagation(); dropDraft(d.id, shown); } }, "Drop")));
  return c;
}

function askCard(a) {
  const shown = S.st.rev;
  const selection = a.anchor.selection;
  const c = el("div", { class: "card ask", tabindex: "-1" },
    el("div", { class: "tag" }, a.answer ? "Your agent answered" : "Question for your agent"),
    quoteLine(a),
    selection && !selection.replaceable ? el("div", { class: "file-warning" },
      `Selected “${short(selection.rendered)}”. This discussion uses a broader or formatted passage. Reselect one complete phrase to apply wording.`) : null,
    el("div", { class: "msg" }, el("span", { class: "by" }, "You"), " ", a.question),
    a.answer ? el("div", { class: "msg answer" }, el("span", { class: "by" }, a.answered_by || "Agent"), " ", a.answer)
      : el("div", { class: "muted small" }, "Not answered yet. In the chat, ask your agent to “check my asks”."),
    a.answer && a.wording != null ? el("div", { class: "wording", title: a.applied ? "Applied as an edit" : "Proposed wording" },
      a.applied ? `✓ Applied: ${a.wording || "(passage deleted)"}` : `→ ${a.wording || "(delete the passage)"}`) : null);
  c.append(el("div", { class: "acts" },
    a.answer && a.wording != null && selection?.replaceable !== false && !a.applied && S.st.mode !== "signoff"
      ? el("button", { class: "primary", onclick: e => { e.stopPropagation(); applyAsk(a.id, shown); } }, "Apply wording") : null,
    a.answer ? el("button", { class: a.wording != null && !a.applied && S.st.mode !== "signoff" ? "" : "primary", onclick: e => { e.stopPropagation(); askComment(c, a); } }, "Comment from this") : null,
    el("button", { title: "Hide the card. Answered exchanges still travel with the round.", onclick: e => { e.stopPropagation(); dismissAsk(a.id); } }, "Dismiss")));
  return c;
}

function askComment(card, a, restoring = false) {
  if ($("textarea", card)) return;
  const key = `ask:${a.id}`;
  S.compose[key] = S.compose[key] || { text: a.answer || "" };
  const ta = composer(key, "text", "Comment for the author…");
  const send = async () => {
    if (!ta.value.trim()) return;
    try {
      await api("/api/ask/update", { ask: a.id, comment: ta.value, rev: S.st.rev });
      delete S.compose[key]; touched.add(`compose|${key}`);
    } catch (e) { fail(e); }
  };
  ta.addEventListener("keydown", e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) send(); if (e.key === "Escape") closeComposer(key); });
  card.append(el("div", { class: "tag" }, "Comment for the author (edit before sending)"), ta,
    el("div", { class: "acts" }, el("button", { class: "primary", onclick: send }, "Add comment"),
      el("button", { onclick: () => closeComposer(key) }, "Cancel")));
  if (!restoring) ta.focus();
  layoutMargin();
}

async function reattach(id) {
  const s = currentSelection();
  if (!s || !s.text) return notice("First select the passage this comment is about, then press Attach to selection.", 6000);
  try {
    await api("/api/thread", { thread: id, reattach: true, file: s.file, lines: s.lines, text: s.text, rendered: s.rendered, before: s.before, key: s.key, rev: S.st.rev });
    getSelection().removeAllRanges();
  } catch (e) { fail(e); }
}

async function applyAsk(id, rev) {
  try { await api("/api/ask/update", { ask: id, apply: true, rev }); } catch (e) { fail(e); }
}

async function dismissAsk(id) {
  try { await api("/api/ask/update", { ask: id, done: true, rev: S.st.rev }); } catch (e) { fail(e); }
}

function composer(key, field, placeholder) {
  const ta = el("textarea", { placeholder, "data-key": `${key}:${field}` });
  ta.value = S.compose[key][field] ?? "";
  touched.add(`compose|${key}`);
  ta.addEventListener("input", () => { if (S.compose[key]) { S.compose[key][field] = ta.value; saveWork(false, `compose|${key}`); } });
  return ta;
}

// The revision an edit of an existing item is sent with: the page's current
// one while the item underneath is as it was when the edit began, and
// otherwise the one it began on, so saving over a version the writer has not
// seen is refused as stale.
function editing(key, start, was) {
  const c = S.compose[key] = S.compose[key] || { ...start, was, rev: S.st.rev };
  if (c.was === undefined || c.was === was) { c.was = was; c.rev = S.st.rev; }
  return c;
}

function closeComposer(key) {
  delete S.compose[key]; touched.add(`compose|${key}`);
  buildMargin();
}

function replyBox(card, t, restoring = false) {
  if ($("textarea", card)) return;
  const key = `thread:${t.id}`;
  const stamp = ScrivmarkReading.fingerprint(JSON.stringify(t.links || []));
  const draft = S.compose[key] = S.compose[key] || { text: "", stamp };
  const ta = composer(key, "text", "Reply…");
  const checked = el("div", {class:"dlg-warn"}, "Linked evidence changed while you were replying. Check it before sending. ",
    el("button", {onclick:() => {
      draft.stamp = stamp; checked.hidden = true; button.disabled = false; saveWork(true, "compose|" + key); ta.focus();
    }}, "I checked the evidence"));
  checked.hidden = draft.stamp === stamp || (!draft.stamp && !t.links?.length);
  const send = async () => {
    if (!ta.value.trim() || !checked.hidden || button.disabled) return;
    button.disabled = true;
    try {
      await api("/api/reply", { thread: t.id, body: ta.value, rev: S.st.rev });
      delete S.compose[key]; saveWork(true, `compose|${key}`);
    } catch (e) { button.disabled = false; fail(e); }
  };
  const button = el("button", {class:"primary", onclick:send}, "Send");
  button.disabled = !checked.hidden;
  ta.addEventListener("keydown", e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) send(); if (e.key === "Escape") closeComposer(key); });
  card.append(ta, checked, el("div", { class: "acts" }, button,
    el("button", { onclick: () => closeComposer(key) }, "Cancel")));
  if (!restoring) ta.focus();
  layoutMargin();
}

function editMessage(card, t, m, restoring = false) {
  const row = $(`.msg[data-m="${m.id}"]`, card);
  if (!row || $("textarea", row)) return;
  const key = `msg:${t.id}:${m.id}`;
  const mine = editing(key, { text: m.body, by: m.by || "", agent: m.agent || "" },
    JSON.stringify([m.body, m.by || "", m.agent || ""]));
  const ta = composer(key, "text", "Comment");
  const byIn = el("input", { type: "text", class: "who-by", placeholder: "Name / initials",
    "aria-label": "Commenter name or initials", value: S.compose[key].by ?? "" });
  const agIn = el("input", { type: "text", class: "who-agent", placeholder: "Agent / collaborator (optional)",
    "aria-label": "Agent or collaborator (optional)", value: S.compose[key].agent ?? "" });
  byIn.addEventListener("input", () => { if (S.compose[key]) { S.compose[key].by = byIn.value; saveWork(false, `compose|${key}`); } });
  agIn.addEventListener("input", () => { if (S.compose[key]) { S.compose[key].agent = agIn.value; saveWork(false, `compose|${key}`); } });
  const save = async () => {
    if (!byIn.value.trim()) { notice("Commenter name cannot be empty.", 6000); return; }
    if (!ta.value.trim()) { notice("A comment needs some text.", 6000); return; }
    try {
      await api("/api/message", { thread: t.id, message: m.id, body: ta.value, by: byIn.value, agent: agIn.value, rev: mine.rev });
      delete S.compose[key]; touched.add(`compose|${key}`);
    } catch (e) { fail(e); }
  };
  const onKey = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save(); if (e.key === "Escape") closeComposer(key); };
  for (const inp of [ta, byIn, agIn]) {
    inp.addEventListener("click", e => e.stopPropagation());
    inp.addEventListener("keydown", onKey);
  }
  const whole = t.messages[0].id === m.id;
  const removable = !whole || t.messages.every(x => (t.editable || []).includes(x.id));
  const remove = async () => {
    if (!confirm(whole ? "Delete this comment? The other side has not seen it." : "Delete this reply? The other side has not seen it.")) return;
    try {
      await api("/api/message", { thread: t.id, message: m.id, delete: true, rev: mine.rev });
      delete S.compose[key]; touched.add(`compose|${key}`);
    } catch (e) { fail(e); }
  };
  applyFold(card);
  row.replaceChildren(
    el("div", { class: "editwho" }, byIn, agIn),
    ta,
    el("div", { class: "acts" },
      el("button", { class: "primary", onclick: e => { e.stopPropagation(); save(); } }, "Save"),
      el("button", { onclick: e => { e.stopPropagation(); closeComposer(key); } }, "Cancel"),
      removable ? el("button", { class: "danger", title: "Delete it (until the other side has seen it)",
        onclick: e => { e.stopPropagation(); remove(); } }, "Delete") : null));
  if (!restoring) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
  layoutMargin();
}

function editDraft(card, d, restoring = false) {
  if ($("textarea", card)) return;
  const key = `draft:${d.id}`;
  const mine = editing(key, { text: d.body, wording: d.wording }, JSON.stringify([d.body, d.wording]));
  const body = composer(key, "text", "Comment");
  const applyOk = canApplyDraft(d);
  const wording = applyOk ? composer(key, "wording", "Wording to apply") : null;
  const clear = d.wording !== null && !applyOk;
  const keep = async () => {
    await reviewDrafts(mine.rev, { id: d.id, action: clear ? "comment" : "keep", body: body.value,
      ...(wording ? { wording: wording.value } : {}) });
  };
  applyFold(card);
  card.append(mine.rev !== S.st.rev ? el("div", { class: "warn" }, "This draft was revised while you were editing. Cancel to see the new version.") : null,
    el("div", { class: "tag" }, "Comment"), body,
    wording ? el("div", { class: "tag" }, "Wording to apply") : null, wording,
    el("div", { class: "acts" }, el("button", { class: "primary", onclick: keep }, clear ? "Keep comment only" : "Keep"),
      el("button", { onclick: () => closeComposer(key) }, "Cancel")));
  if (!restoring) body.focus();
  layoutMargin();
}

async function setThread(id, status) {
  try { await api("/api/thread", { thread: id, status, rev: S.st.rev }); } catch (e) { fail(e); }
}

const zoombox = document.getElementById("zoombox"), zoomImg = zoombox.querySelector("img");
let zoomScale = 1, zoomFit = true;

function setZoom(scale, fit = false) {
  zoomFit = fit;
  const view = zoombox.querySelector(".zoomview");
  const w = zoomImg.naturalWidth || 800, h = zoomImg.naturalHeight || 600;
  zoomScale = fit ? Math.min(1, (view.clientWidth - 8) / w, (view.clientHeight - 8) / h) : Math.max(0.05, Math.min(8, scale));
  zoomImg.style.width = `${Math.round(w * zoomScale)}px`;
  zoombox.querySelector(".zoomlevel").textContent = `${Math.round(zoomScale * 100)}%`;
}

function openZoom(img) {
  zoomImg.onload = () => setZoom(1, true);
  zoomImg.src = img.currentSrc || img.src;
  zoomImg.alt = img.alt;
  zoombox.showModal();
  if (zoomImg.complete && zoomImg.naturalWidth) setZoom(1, true);
}

zoombox.addEventListener("click", e => {
  const z = e.target.dataset.z;
  if (z === "in") setZoom(zoomScale * 1.25);
  else if (z === "out") setZoom(zoomScale / 1.25);
  else if (z === "fit") setZoom(1, true);
  else if (z === "close" || e.target === zoombox) zoombox.close();
});
zoombox.addEventListener("keydown", e => {
  if (e.key === "+" || e.key === "=") setZoom(zoomScale * 1.25);
  else if (e.key === "-") setZoom(zoomScale / 1.25);
  else if (e.key === "0") setZoom(1, true);
});
window.addEventListener("resize", () => { if (zoombox.open && zoomFit) setZoom(1, true); });

function draftChoice(item, first) {
  const title = item.id + " · " + item.file + (item.line ? " line " + item.line : "");
  const select = el("select", { "aria-label": "Action for " + item.id },
    el("option", { value: "defer" }, "Leave private"),
    item.after !== undefined || item.wording === null
      ? el("option", { value: "keep" }, item.wording === null ? "Keep comment" : "Keep & apply") : null,
    item.wording !== null ? el("option", { value: "comment" }, "Keep comment only") : null,
    el("option", { value: "separate" }, "Write a separate comment"),
    el("option", { value: "drop" }, "Drop draft"));
  select.value = item.action;
  const field = (name, value) => {
    const input = el("textarea", { rows: "2", "aria-label": name + " for " + item.id });
    input.value = value ?? "";
    return input;
  };
  const wording = field("Replacement", first?.wording ?? item.wording);
  const body = field("Comment", first?.body ?? item.body);
  const separate = field("Separate comment", "");
  const key = "choice:" + item.id;
  const saved = S.compose[key];
  for (const [name, input] of Object.entries({wording, body, separate})) {
    input.addEventListener("input", () => {
      S.compose[key] = { ...S.compose[key], [name]: input.value, action:select.value };
      saveWork(false, "compose|" + key);
    });
  }
  const edit = el("details", {}, el("summary", {}, "Edit before keeping"),
    el("label", {}, "Replacement (empty deletes the selection)", wording), el("label", {}, "Comment", body));
  const privateNote = el("label", {}, "Write a new comment. The original draft and earlier versions stay private. " +
    "The contributor is credited. You must still keep or drop the draft before Return.", separate);
  function update() {
    edit.hidden = !["keep", "comment"].includes(select.value);
    wording.parentElement.hidden = select.value !== "keep" || item.wording === null;
    privateNote.hidden = select.value !== "separate";
    if (select.value === "comment" && !body.value.trim()) edit.open = true;
  }
  select.onchange = update;
  update();
  const problem = item.reason ||
    (item.conflicts.length ? "Competing with " + item.conflicts.join(", ") :
      item.nearby.length ? "Read together with " + item.nearby.join(", ") : "");
  const passage = proposed => {
    const text = [...item.before];
    const [start, end] = item.range.map(p => p - item.passage[0]);
    return el("div", { class: "draft-passage" + (proposed ? " proposed" : "") },
      text.slice(0, start).join(""), el("mark", {}, proposed ? item.wording || "(delete)" : item.exact || "(insert here)"),
      text.slice(end).join(""));
  };
  const card = el("section", { class: "draft-choice", "data-id": item.id },
    el("h4", {}, title), problem ? el("p", { class: "draft-warning" }, problem) : null,
    item.after !== undefined ? passage(false) : el("div", { class: "draft-passage" }, item.before ?? item.exact),
    item.after !== undefined ? passage(true) :
      item.wording !== null ? el("div", {}, "Unavailable wording · " + (item.wording || "(delete)")) : null,
    el("p", {}, item.body || "No comment", el("span", { class: "muted" }, item.by ? " · " + item.by : "")),
    select, edit, privateNote);
  if (saved) {
    const recovery = el("div", {class:"draft-warning"}, "Unsent text from a previous comparison.",
      ...Object.keys(saved).filter(k => k !== "action").map(k => el("p", {}, k + " · " + (saved[k] || "(empty)"))),
      el("button", {onclick:() => {
        if (![...select.options].some(o => o.value === saved.action)) {
          recovery.prepend("The passage changed. Copy your text and choose a new action. ");
          return;
        }
        select.value = saved.action;
        if (saved.wording != null) wording.value = saved.wording;
        if (saved.body != null) body.value = saved.body;
        if (saved.separate != null) separate.value = saved.separate;
        edit.open = true;
        update();
        select.dispatchEvent(new Event("input", {bubbles:true}));
        recovery.remove();
      }}, "Use saved text"),
      el("button", {onclick:() => {
        delete S.compose[key]; saveWork(true, "compose|" + key); recovery.remove();
      }}, "Discard saved text"));
    card.append(recovery);
  }
  return { card, read() {
    const action = select.value;
    if (action === "defer") return null;
    const choice = { id: item.id, action };
    if (action === "separate") choice.body = separate.value;
    if (action === "comment" || action === "keep") choice.body = body.value;
    if (action === "keep" && item.wording !== null) choice.wording = wording.value;
    return choice;
  } };
}

function draftResult(plan) {
  const result = el("section", { class: "draft-result", tabindex: "-1" }, el("h3", {}, "What will change"));
  for (const row of plan.paragraphs) result.append(el("h4", {}, row.file + " · " + row.ids.join(", ")),
    el("div", { class: "draft-passage proposed" }, row.after || "(delete)"));
  const shared = plan.items.filter(i => i.shared);
  if (shared.length) result.append(el("h4", {}, "Shared record · including earlier versions"));
  for (const item of shared) {
    for (const version of [...item.shared.history, item.shared]) {
      result.append(el("p", { class: "shared-version" },
        el("strong", {}, item.id, version === item.shared ? " · current" : " · earlier",
          version.by ? " · " + version.by : ""),
        version.body ? el("span", {}, version.body) : null,
        version.wording != null ? el("span", {}, "→ " + (version.wording || "(delete)")) : null));
    }
  }
  const drop = plan.items.filter(i => i.action === "drop");
  if (drop.length) result.append(el("p", { class: "draft-warning" }, "Drop permanently · " + drop.map(i => i.id).join(", ")));
  if (plan.left.length) result.append(el("h4", {}, "Left private · finish before Return"),
    el("ul", {}, plan.left.map(i => el("li", {}, i.id + " · " + i.reason))));
  return result;
}

async function reviewDrafts(rev, first = null) {
  if ($(".draft-dialog[open]")) return;
  const unsent = new Set(S.st.drafts.filter(d => {
    const edit = S.compose["draft:" + d.id];
    return edit && (edit.text !== d.body || edit.wording !== d.wording);
  }).map(d => d.id));
  if (first && first.body !== undefined) unsent.delete(first.id);
  if (first && unsent.has(first.id)) {
    notice("Use Keep in the open editor to preview your changes to this draft.", 8000);
    return;
  }
  let choices = first ? [first] : null;
  const preview = () => api("/api/draft/preview", { rev, choices }, "Previewing drafts…");
  let plan;
  try {
    plan = await preview();
    const skip = i => unsent.has(i.id) || S.compose["choice:" + i.id];
    if (!first && plan.items.some(i => skip(i) && i.action === "keep")) {
      choices = plan.items.filter(i => !skip(i) && i.action === "keep")
        .map(i => ({ id: i.id, action: "keep" }));
      plan = await preview();
    }
  } catch (e) { fail(e); return; }
  const dialog = el("dialog", { class: "draft-dialog", "aria-labelledby": "draft-title" });
  const summary = el("p", { role: "status" });
  const error = el("div", { role: "alert", class: "draft-warning" });
  const list = el("div");
  const fields = plan.items.map(i => draftChoice(i, i.id === first?.id ? first : null));
  for (const { card } of fields) if (unsent.has(card.dataset.id)) {
    $("select", card).disabled = true;
    card.append(el("p", { class: "draft-warning" }, "You have unsent edits. Finish this draft in its open editor."));
  }
  const output = el("div");
  for (const row of plan.combinations) list.append(el("h4", {}, "Together · " + row.ids.join(", ")),
    el("div", { class: "draft-passage draft-warning" }, row.after || "(delete)"));
  list.append(...fields.map(f => f.card));
  const close = el("button", { onclick: () => dialog.close() }, "Cancel");
  const refresh = el("button", { class: "primary", onclick: update }, "Preview selection");
  const apply = el("button", { class: "primary", onclick: save });
  const jump = el("button", { onclick: () => output.firstChild.focus() }, "Review result");
  function show() {
    const c = plan.counts;
    summary.textContent = "Selected edits " + c.wordings + " · Comments " + c.comments + " · Competing groups " +
      c.conflicts + " · Same sentence " + c.same_sentence + " · Stale " + c.stale + " · Drop " + c.drop;
    output.replaceChildren(draftResult(plan), apply);
    jump.hidden = false;
    apply.disabled = !plan.items.some(i => i.action !== "defer");
    apply.textContent = choices === null ? "Apply non-overlapping drafts" : "Apply selection";
    refresh.hidden = true;
    error.textContent = "";
  }
  function invalidate() {
    apply.disabled = true;
    refresh.hidden = false;
    jump.hidden = true;
    output.replaceChildren();
    summary.textContent = "Preview your selection to check the result and shared versions.";
    error.textContent = "";
  }
  async function update() {
    choices = fields.map(f => f.read()).filter(Boolean);
    refresh.disabled = true;
    list.inert = true;
    try {
      plan = await preview();
      show();
      output.firstChild.focus();
    } catch (e) { error.textContent = e.message; }
    finally { refresh.disabled = false; list.inert = false; }
  }
  async function save() {
    apply.disabled = close.disabled = list.inert = true;
    try {
      const r = await api("/api/draft", { action: "apply", rev, choices, confirmation: plan.confirmation });
      dialog.close();
      for (const id of [...r.kept, ...r.dropped]) {
        delete S.compose["draft:" + id];
        touched.add("compose|draft:" + id);
      }
      for (const i of plan.items) if (i.action !== "defer") {
        delete S.compose["choice:" + i.id];
        touched.add("compose|choice:" + i.id);
      }
      saveWork(true);
      notice("Kept " + r.kept.length + " · Posted " + r.comments.length + " comments · Dropped " + r.dropped.length +
        " · Left private " + r.left.length, 8000);
    } catch (e) {
      error.textContent = e.message;
      if (e.stale) load(true);
    } finally { close.disabled = list.inert = false; }
  }
  list.addEventListener("input", invalidate);
  dialog.onkeydown = e => e.stopPropagation();
  dialog.onclose = () => dialog.remove();
  dialog.oncancel = e => { if (close.disabled) e.preventDefault(); };
  dialog.append(el("h2", { id: "draft-title" }, "Compare alternatives"),
    el("p", {}, "Choose between competing edits. Check changes in the same sentence together. " +
      "When sentence breaks are unclear, check the paragraph. Keeping a comment can share earlier versions."),
    list, output, el("div", { class: "draft-actions" }, summary, error, close, refresh, jump));
  document.body.append(dialog);
  show();
  dialog.showModal();
  if (first) fields.find(f => f.card.dataset.id === first.id)?.card.scrollIntoView({ block: "center" });
}

async function dropAllDrafts(drafts, shown, btn) {
  if (!confirm(`Drop all ${drafts.length} pending agent draft${drafts.length === 1 ? "" : "s"}? Your live edits and comments are untouched.`)) return;
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Dropping…"; }
  try {
    const r = await api("/api/draft", { action: "drop_all", rev: shown }, "Dropping drafts…");
    notice(`Dropped ${r.dropped.length} agent draft${r.dropped.length === 1 ? "" : "s"}.`, 6000);
  } catch (e) { fail(e); } finally {
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = label; }
  }
}

async function decideAll(decision, count, shown, btn) {
  const revMode = S.st.mode === "reviewer";
  const prompt = revMode
    ? (decision === "accept"
      ? `Keep all ${count} tracked edit${count === 1 ? "" : "s"}? This keeps every edit and clears their redline here (they stay on the branch for return, and can be undone anytime).`
      : `Reject all ${count} pending tracked edit${count === 1 ? "" : "s"} and restore the original text? You can undo immediately afterwards.`)
    : (decision === "accept"
      ? `Accept all ${count} pending change${count === 1 ? "" : "s"}? You can undo acceptances from Items (Show done).`
      : `Reject all ${count} pending change${count === 1 ? "" : "s"} and restore the original text? Any change whose surroundings were edited will be skipped safely.`);
  if (!confirm(prompt)) return;
  closePop();
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = decision === "accept" ? "Accepting…" : "Rejecting…"; }
  try {
    const r = await api("/api/decide", { all: true, decision, rev: shown },
      `${decision === "accept" ? "Accepting" : "Rejecting"} ${count} change${count === 1 ? "" : "s"}…`);
    const verb = decision === "accept" ? (revMode ? "Kept" : "Accepted") : "Rejected";
    const undoAction = revMode && r.done.length
      ? (decision === "accept" ? { label: "Undo", run: () => undo("all") }
        : r.undo_id ? { label: "Undo", run: () => undo(r.undo_id) } : null)
      : null;
    notice(r.done.length
      ? `${verb} ${r.done.length} ${revMode ? "edit" : "change"}${r.done.length === 1 ? "" : "s"}.`
        + (r.skipped.length ? ` ${r.skipped.length} skipped because nearby text changed.` : "")
      : `No changes were ${verb.toLowerCase()}: ${r.skipped.length} skipped because nearby text changed.`, 10000, undoAction);
  } catch (e) { fail(e); } finally {
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = label; }
  }
}

function keepAllBar(drafts) {
  const shown = S.st.rev;
  return el("div", { class: "keepall" },
    el("div", { class: "bulktitle" }, `Pending agent draft${drafts.length === 1 ? "" : "s"} (${drafts.length})`),
    el("div", { class: "muted small" },
      `Preview the resulting paragraphs and shared history before keeping. Your live red/green edits and yellow comments above are already active.`),
    el("div", { class: "bulkacts" }, ...draftBulkButtons(drafts, shown)));
}

function changesBulkBar(list, mode) {
  const shown = S.st.rev, n = list.length, revMode = mode === "reviewer";
  return el("div", { class: "keepall authorbulk" },
    el("div", { class: "bulktitle" }, `${n} pending tracked ${revMode ? "edit" : "change"}${n === 1 ? "" : "s"}`),
    el("div", { class: "muted small" }, revMode
      ? "Keep hides the redline and sends the edits to the author for a decision. Reject restores the original text."
      : "Accept keeps the reviewer’s wording. Reject restores your original text where safe. See Items for available undo actions."),
    el("div", { class: "bulkacts" },
      el("button", { class: "primary", onclick: ev => decideAll("accept", n, shown, ev.currentTarget) }, `${revMode ? "Keep" : "Accept"} all ${n}`),
      el("button", { class: "danger", onclick: ev => decideAll("reject", n, shown, ev.currentTarget) }, `Reject all ${n}`)));
}

async function dropDraft(id, rev) {
  try { await api("/api/draft", { draft: id, action: "drop", rev }); } catch (e) { fail(e); }
}

function setActive(id, scroll = true) {
  S.active = id;
  $$(".card", margin).forEach(c => { c.classList.toggle("active", c.dataset.t === id); applyFold(c); });
  layoutMargin();
  $$(".scrv-hl", doc).forEach(m => m.classList.toggle("active", m.dataset.t === id));
  const it = [...S.st.threads, ...S.st.drafts, ...S.st.asks].find(x => x.id === id);
  const card = $(`.card[data-t="${CSS.escape(id)}"]`, margin);
  if (scroll && it && it._mark) it._mark.scrollIntoView({ block: "center", behavior: "smooth" });
  else if (scroll && card) card.scrollIntoView({ block: "center", behavior: "smooth" });
  const b = it && it._mark && it._mark.closest(".scrv-b");
  if (b && b.dataset.lines) tell("go", b);
}

// ------------------------------------------------------------------ changes

async function decide(id, decision, because, advance, shown) {
  if (!canDecide() || shown !== S.st.rev) return notice("The passage changed. Open it again to decide.", 6000);
  closePop();
  const revMode = S.st.mode === "reviewer";
  if (advance) {
    const order = items().filter(it => it.decidable && it.pos).map(it => it.change);
    const i = order.findIndex(c => c.id === id);
    S.advanceNext = [...order.slice(i + 1), ...order.slice(0, i)].map(c => c.key || c.id);
  }
  try {
    const r = await api("/api/decide", { change: id, decision, rev: shown, ...(because ? { because } : {}) });
    const undoKey = r.undo_id || (r.live ? r.key : id);
    const msg = revMode
      ? (decision === "accept" ? `${id} kept for the author to decide.` : `${id} rejected (original text restored).`)
      : `${id} ${decision === "accept" ? "accepted" : "rejected"}.`;
    notice(msg, 8000, r.can_undo === false ? null : { label: "Undo", run: () => undo(undoKey) });
  } catch (e) { S.advanceNext = false; fail(e); }
}

async function undo(id) {
  try {
    await api("/api/undo", { change: id, rev: S.st.rev });
    notice(id === "all" ? "Showing all kept edits again." : "Decision undone — back to pending.", 5000);
  } catch (e) { fail(e); }
}

function openDecision(target) {
  if (historical()) return;
  const ids = target.dataset.c.split(" ");
  const cs = ids.map(id => S.st.changes.find(c => c.id === id)).filter(c => c && c.state === "pending");
  if (!cs.length) return;
  const deciding = canDecide(), revMode = S.st.mode === "reviewer", shown = S.st.rev;
  pop.replaceChildren(...cs.map(c => {
    const reason = S.st.mode === "author" ? reasonInput() : null;
    const nextChk = el("input", { type: "checkbox" });
    nextChk.checked = autoNext;
    nextChk.addEventListener("change", () => {
      autoNext = nextChk.checked;
      try { localStorage.setItem("scrivmark-autonext", autoNext ? "on" : "off"); } catch { /* ignore */ }
    });
    const why = () => (reason && reason.value.trim()) || undefined;
    return el("div", {},
      c.type === "move" ? el("div", { class: "muted small" },
        `Moved from line ${c.from_line} to line ${c.line}${sameText(c) ? "" : ", and edited"}. Rejecting puts it back where it was.`) : null,
      sameText(c) ? el("div", { class: "diff" }, short(c.reviewer, 160))
        : el("div", { class: "diff" }, el("del", {}, c.base || "∅"), " → ", el("ins", {}, c.reviewer || "∅")),
      ...contestLines(c),
      reason,
      deciding ? null : el("div", { class: "muted small" }, "Contested: the authors decide this again."),
      deciding ? el("div", { class: "acts" },
        el("label", { class: "pop-next", title: "Jump to the next pending change after deciding" }, nextChk, "Move to next"),
        el("button", { class: "primary", title: revMode ? "Keep this edit and hide its redline" : "Accept this change",
          onclick: () => decide(c.id, "accept", why(), nextChk.checked, shown) }, revMode ? "Keep edit" : "Accept"),
        el("button", { class: "danger", title: "Reject this edit and restore the original text",
          onclick: () => decide(c.id, "reject", why(), nextChk.checked, shown), disabled: c.can_reject === false ? "" : null }, "Reject")) : null);
  }));
  S.popReturn = target;
  place(pop, target.getBoundingClientRect());
  (deciding ? $("button", pop) : pop).focus();
}

const sameText = c => c.type === "move" && c.base.split(/\s+/).join(" ").trim() === c.reviewer.split(/\s+/).join(" ").trim();

function closePop() {
  if (pop.hidden) return;
  pop.hidden = true;
  const refresh = S.wording?.changed;
  S.wording = null;
  if (S.popReturn && document.contains(S.popReturn)) S.popReturn.focus();
  S.popReturn = null;
  // A lost reply may mean either outcome. Check the revision, keeping any
  // new selection intact if the manuscript is still the one on screen.
  if (refresh) load();
}

doc.addEventListener("click", e => {
  if (getSelection() && !getSelection().isCollapsed) return;
  const ch = e.target.closest("[data-c]");
  if (!ch || (S.st.mode !== "reviewer" && S.st.mode !== "author" && S.st.mode !== "signoff")) return;
  e.stopPropagation();
  openDecision(ch);
});

doc.addEventListener("keydown", e => {
  const ch = e.target.closest("[data-c][tabindex]");
  if (ch && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openDecision(ch); }
});

pop.addEventListener("keydown", e => { if (e.key === "Escape") closePop(); });
pop.tabIndex = -1;

function place(box, rect) {
  box.hidden = false;
  const zoom = box.currentCSSZoom || 1;
  const top = $("#bar").getBoundingClientRect().bottom + 4;
  box.style.maxWidth = `${(innerWidth - 16) / zoom}px`;
  box.style.maxHeight = `${Math.min(innerHeight * .75, innerHeight - top - 6) / zoom}px`;
  const { width, height } = box.getBoundingClientRect();
  const y = rect.bottom + 6 + height < innerHeight ? rect.bottom + 6 : rect.top - height - 6;
  box.style.left = `${(Math.max(8, Math.min(innerWidth - width - 8, rect.left)) + scrollX) / zoom}px`;
  box.style.top = `${(Math.max(top, Math.min(innerHeight - height - 6, y)) + scrollY) / zoom}px`;
}

document.addEventListener("click", e => {
  if (!pop.contains(e.target) && !e.target.closest("[data-c]")) closePop();
});

// ------------------------------------------------------------------ selection

function sourceText(range) {
  const frag = range.cloneContents();
  for (const x of frag.querySelectorAll(HISTORICAL)) x.remove();
  for (const x of frag.querySelectorAll(GENERATED)) x.replaceWith(PLACEHOLDER);
  return frag.textContent;
}

function currentSelection() {
  const sel = getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const range = sel.getRangeAt(0);
  if (!doc.contains(range.commonAncestorContainer)) return null;
  const node = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
  const block = node.closest(".scrv-b");
  if (!block || !block.dataset.file) return null;
  const pre = document.createRange();
  pre.setStart(block, 0);
  pre.setEnd(range.startContainer, range.startOffset);
  const sameBlock = block.contains(range.endContainer);
  const tail = document.createRange();
  tail.selectNodeContents(block);
  if (sameBlock) tail.setStart(range.endContainer, range.endOffset);
  else tail.setStart(range.startContainer, range.startOffset);
  const intersects = selector => node.closest(selector) || $$(selector, block).some(el => range.intersectsNode(el));
  const oldOrGenerated = intersects(HISTORICAL) || node.closest(GENERATED);
  const before = sourceText(pre);
  const blocked = !sameBlock ? "multiple" : intersects(GENERATED) ? "generated"
    : intersects(`a, code, pre, ${HISTORICAL}`) ? "markup" : null;
  const words = sameBlock ? range.cloneRange() : tail;
  if (blocked === "generated") {
    const end = range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentElement;
    const startAtom = node.closest(GENERATED), endAtom = end.closest(GENERATED);
    if (startAtom) { words.setStartBefore(startAtom); pre.setEndBefore(startAtom); }
    if (endAtom) { words.setEndAfter(endAtom); tail.setStartAfter(endAtom); }
  }
  return {
    file: block.dataset.file, lines: block.dataset.lines,
    text: sameBlock && !oldOrGenerated ? sourceText(range) : "", rendered: range.toString(), before: before.slice(-60),
    rect: range.getBoundingClientRect(), key: S.key, block,
    wording: { before: sourceText(pre), after: sameBlock ? sourceText(tail) : "", text: sourceText(words),
      rendered: range.toString(), blocked, rev: S.st.rev, key: S.key, file: block.dataset.file, lines: block.dataset.lines },
  };
}

let selTimer = null;
document.addEventListener("selectionchange", () => {
  clearTimeout(selTimer);
  selTimer = setTimeout(onSelection, 250);
});

async function onSelection() {
  if (!S.st || S.editing || !pop.hidden || tool.contains(document.activeElement)) return;
  const s = currentSelection();
  if (!s) {
    tool.hidden = true;
    if (S.selPosted) { S.selPosted = false; api("/api/selection", {}).catch(() => {}); }
    return;
  }
  S.sel = s;
  const discuss = S.st.round && !readonly();
  $("[data-act=suggest]", tool).hidden = !discuss || S.st.mode !== "reviewer";
  $("[data-act=comment]", tool).hidden = $("[data-act=ask]", tool).hidden = !discuss;
  place(tool, s.rect);
  if (!discuss) return;
  S.selPosted = true;
  api("/api/selection", { file: s.file, lines: s.lines, text: s.text, rendered: s.rendered, before: s.before, key: s.key }).catch(() => {});
}

tool.addEventListener("mousedown", e => e.preventDefault());
tool.addEventListener("click", e => {
  e.stopPropagation();
  const act = e.target.dataset.act;
  if (!act || !S.sel) return;
  const s = S.sel;
  tool.hidden = true;
  if (s.key !== S.key) return;
  if (act === "pin") return Evidence.pin(s.block, null, s);
  if (readonly()) return;
  s.block.tabIndex = -1;
  S.popReturn = s.block;
  if (act === "suggest") { if (S.st.mode === "reviewer") suggestWording(s); return; }
  const label = act === "comment" ? "Your comment" : "What should your agent look at here?";
  const ta = el("textarea", { "aria-label": label, placeholder: act === "comment" ? "Your comment…" : label });
  const same = S.popDraft && S.popDraft.act === act && S.popDraft.quote === s.rendered && S.popDraft.file === s.file && S.popDraft.lines === s.lines;
  const kept = same ? S.popDraft.text : "";
  const other = S.popDraft && !same ? S.popDraft : null;
  ta.value = kept;
  const remember = () => { S.popDraft = ta.value.trim() ? { act, text: ta.value, quote: s.rendered, file: s.file, lines: s.lines } : null; saveWork(false, "pop|"); };
  ta.addEventListener("input", remember);
  const send = async () => {
    if (!ta.value.trim()) return;
    try {
      const where = { file: s.file, lines: s.lines, text: s.text, rendered: s.rendered, before: s.before, key: s.key };
      if (act === "comment") await api("/api/comment", { ...where, body: ta.value, rev: S.st.rev });
      else { await api("/api/ask", { ...where, question: ta.value, rev: S.st.rev }); notice("Your question is in the margin. When you're ready, tell your agent: “check my asks”.", 7000); }
      S.popDraft = null;
      saveWork(true, "pop|");
      closePop();
    } catch (err) {
      if (err.stale) {
        remember();
        closePop();
        notice("The page changed while you wrote that, so the selection no longer matches. Your text is kept: select the passage again and press "
          + (act === "comment" ? "Comment." : "Ask agent."), 12000);
        load(true);
      } else fail(err);
    }
  };
  ta.addEventListener("keydown", ev => { if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) send(); if (ev.key === "Escape") closePop(); });
  pop.replaceChildren(...[
    el("div", { class: "muted" }, act === "comment" ? "Comment on the selection" : "Ask your agent about the selection"),
    ta, act === "ask" ? el("div", { class: "muted small" }, "Answered questions travel with the review record, even if you dismiss them. Unanswered questions stay local.") : null,
    el("div", { class: "acts" }, el("button", { class: "primary", onclick: send }, act === "comment" ? "Comment" : "Queue question"),
      el("button", { onclick: () => { S.popDraft = null; saveWork(true, "pop|"); closePop(); } }, "Cancel")),
    kept ? el("div", { class: "muted small" }, "Your earlier text, kept from before.") : null,
    other ? el("div", { class: "muted small" }, `You also have unsent text about “${(other.quote || "").slice(0, 40)}”. `,
      el("button", { onclick: () => { ta.value = other.text; remember(); ta.focus(); } }, "Use it here")) : null,
  ].filter(Boolean));
  place(pop, s.rect);
  ta.focus();
});

// ------------------------------------------------------------------ editing

function focusBlock(block) {
  if (!block?.isConnected) return;
  block.tabIndex = -1;
  block.focus({ preventScroll: true });
  const rect = block.getBoundingClientRect();
  if (rect.bottom < $("#bar").offsetHeight || rect.top > innerHeight) block.scrollIntoView({ block: "center" });
}

function wordingUndo(result, scope) {
  if (S.st.reading_scope !== scope || historical()) return;
  const block = findBlock(result.file, result.line);
  focusBlock(block);
  $("#wording-undo")?.remove();
  const box = el("div", { class: "reading-notice", id: "wording-undo", role: "status" }, "Wording saved. ",
    el("button", { onclick: async () => {
      try {
        await api("/api/undo", { change: result.undo_id, rev: S.st.rev });
        box.remove();
        await load(true);
        if (S.st.reading_scope === scope) focusBlock(findBlock(result.file, result.line));
      } catch (err) { box.replaceChildren(err.message, dismiss); }
    } }, "Undo"));
  const dismiss = el("button", { onclick: () => box.remove() }, "Dismiss");
  box.append(dismiss);
  document.body.append(box);
}

async function suggestWording(s) {
  const body = s.wording, scope = S.st.reading_scope;
  const key = `scrivmark-wording:${scope}`;
  const slot = ScrivmarkReading.fingerprint(JSON.stringify([body.file, body.lines, body.before, body.text, body.after]));
  const drafts = () => ScrivmarkReading.get(key) || {};
  const original = body.rendered.trim().replace(/\s+/g, " ");
  const ta = el("textarea", { id: "suggestion", "aria-label": "Proposed wording", rows: "2" });
  const kept = drafts()[slot];
  ta.value = kept ?? original;
  const remember = discard => {
    const data = drafts();
    if (discard || ta.value === original) delete data[slot];
    else data[slot] = ta.value;
    ScrivmarkReading.set(key, Object.keys(data).length ? data : null);
  };
  let target, submitOnReady = false;
  const status = el("div", { role: "status", class: "small" }, "Checking the selected words…");
  const save = el("button", { class: "primary", disabled: "", onclick: send }, "Save wording");
  const source = el("button", { hidden: "", onclick: () => { closePop(); startEdit(s.block, target); } }, "Open source editor");
  const cancel = el("button", { onclick: () => { if (!session.changed) remember(true); closePop(); } }, "Cancel");
  const proposal = el("ins", { class: "scrv-ins" });
  const session = S.wording = {
    stale() {
      session.changed = true;
      save.disabled = true;
      source.hidden = true;
      cancel.textContent = "Close and keep wording";
      status.textContent = "The manuscript changed. Your wording is kept here. Close and select the passage again.";
    },
  };
  const before = body.before.slice(-140).replace(/^.*[.!?]\s+/s, "") + (/^\s/.test(body.rendered) ? " " : "");
  const after = (/\s$/.test(body.rendered) ? " " : "") + body.after.slice(0, 140).split(/(?<=[.!?])\s/)[0];
  const preview = el("div", { class: "wording-preview" }, before, el("del", { class: "scrv-del" }, original), " ", proposal, after);
  const update = () => {
    proposal.textContent = ta.value;
    proposal.hidden = ta.value === original;
    if (session.changed || !target) return;
    const markup = /[\n\r\\{}$*_\x60[\]<>#|~^@]/.test(ta.value);
    source.hidden = !markup && target.allowed;
    save.disabled = !source.hidden || !ta.value.trim() || ta.value === original;
    status.textContent = target.reason || (markup ? "Line breaks or markup need a source edit."
      : "Enter saves the wording. Esc closes and keeps an unsent edit.");
  };
  ta.addEventListener("input", () => { submitOnReady = false; remember(false); update(); });
  ta.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      if (!target) submitOnReady = true;
      else if (!save.disabled) send();
    }
  });
  const latest = Object.values(drafts()).at(-1);
  const restored = kept != null ? el("div", { class: "muted small" }, "Restored your unsent wording.")
    : latest && !body.blocked ? el("button", { onclick: () => {
      ta.value = latest; remember(false); update(); ta.focus();
    } }, "Use my previous unsent wording") : null;
  const controls = el("div", { class: "acts" }, save, source, cancel);
  pop.replaceChildren(el("strong", {}, "Suggest wording"), preview, ta, status, controls);
  if (restored) pop.insertBefore(restored, status);
  update();
  place(pop, s.rect);
  ta.focus();
  ta.select();
  try { target = await api("/api/wording", body, "Checking the selection…"); }
  catch (err) {
    if (S.wording === session) {
      if (err.stale) session.stale();
      else status.textContent = err.message;
    }
    return;
  }
  if (S.wording !== session || session.changed) return;
  update();
  if (!target.allowed) {
    ta.hidden = save.hidden = preview.hidden = true;
    source.focus();
  }
  place(pop, s.rect);
  if (submitOnReady && !save.disabled) send();

  async function send() {
    if (save.disabled || S.wording !== session) return;
    ta.readOnly = save.disabled = cancel.disabled = true;
    try {
      const result = await api("/api/suggest", { ...body, target, proposal: ta.value });
      remember(true);
      if (S.wording === session) { session.changed = false; closePop(); }
      await load(true);
      wordingUndo(result, scope);
    } catch (err) {
      if (S.wording !== session) return;
      ta.readOnly = cancel.disabled = false;
      if (err.stale) session.stale();
      else if (err.disconnected) {
        session.stale();
        status.textContent = "Save not confirmed. Your wording is kept. Reconnect and check the passage before trying again.";
      } else { source.hidden = false; status.textContent = err.message; }
      place(pop, s.rect);
    }
  }
}

async function startEdit(block, target = null) {
  if (S.editing || !editable()) return;
  const token = Symbol("edit");
  S.editing = { block, token };
  let src;
  try { src = await api(`/api/source?file=${encodeURIComponent(block.dataset.file)}&lines=${block.dataset.lines}`); }
  catch (e) { if (S.editing && S.editing.token === token) S.editing = null; return fail(e); }
  if (!S.editing || S.editing.token !== token || !block.isConnected) {
    if (S.editing && S.editing.token === token) S.editing = null;
    return;
  }
  if (target && (src.file_rev !== target.file_rev || JSON.stringify(src.context) !== JSON.stringify(target.context))) {
    S.editing = null;
    return fail({ stale: true });
  }
  const kind = /\.(tex|ltx)$/.test(block.dataset.file) ? "LaTeX" : "Markdown";
  const ta = el("textarea", { spellcheck: "true", "aria-label": `${kind} source` });
  const slot = `${src.file}:${src.first}`, earlier = S.edits[slot];
  ta.value = earlier && earlier.file_rev === src.file_rev && earlier.last === src.last
    && JSON.stringify(earlier.context) === JSON.stringify(src.context) ? earlier.text : src.text;
  if (earlier && ta.value !== earlier.text) {
    notice(`You had an unsaved edit here, but the file or review context has changed. Copy your earlier wording to recover it.`, 0,
      { label: "Copy my earlier text", run: () => navigator.clipboard?.writeText(earlier.text) });
  }
  ta.addEventListener("input", () => {
    S.edits[slot] = { file: src.file, first: src.first, last: src.last, file_rev: src.file_rev, context: src.context, text: ta.value };
    saveWork(false, `edit|${slot}`);
  });
  const box = el("div", { class: "editor" },
    el("div", { class: "hint" }, `${kind} source · ${src.file}, lines ${src.first}–${src.last} · Ctrl/⌘-Enter saves, Esc cancels`
      + (earlier && ta.value === earlier.text && earlier.text !== src.text ? " · your unsaved edit, restored" : "")),
    ta,
    el("div", { class: "acts" }, el("button", { class: "primary", onclick: save }, "Save"), el("button", { onclick: cancel }, "Cancel")));
  block.replaceWith(box);
  ta.style.height = `${Math.max(80, ta.scrollHeight + 6)}px`;
  ta.focus();
  if (target && ta.value === src.text) {
    const chars = Array.from(src.text);
    ta.setSelectionRange(...target.range.map(n => chars.slice(0, n).join("").length));
  }
  ta.addEventListener("keydown", e => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save();
    if (e.key === "Escape") cancel();
  });
  async function save() {
    const btn = $("button.primary", box);
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Saving…";
    try {
      await api("/api/source", { file: src.file, first: src.first, last: src.last, text: ta.value, file_rev: src.file_rev, round: src.round, context: src.context });
      delete S.edits[slot];
      saveWork(true, `edit|${slot}`);
      done();
    } catch (e) { btn.disabled = false; btn.textContent = "Save"; notice(e.message, 12000); }
  }
  function cancel() {
    delete S.edits[slot]; saveWork(true, `edit|${slot}`);
    box.replaceWith(block); focusBlock(block); done(false);
  }
  function done(saved = true) { if (S.editing && S.editing.token === token) S.editing = null; load(saved); }
}

// ------------------------------------------------------------------ navigation

function queue() {
  if (historical()) {
    const marks = $$(".scrv-del, .scrv-ins, .scrv-old, .scrv-ins-block", doc);
    const paired = x => x.classList.contains("scrv-ins") && x.previousSibling
      && x.previousSibling.nodeType === 1 && x.previousSibling.classList.contains("scrv-del");
    return marks.filter(x => !paired(x));
  }
  const st = S.st, open = st.threads.filter(t => t.status === "open");
  const outside = [...$$(".row[data-q]", $("#files")), ...$$(".card.orphan.open, .card.draft, .card.ask", margin)];
  const marks = open.map(t => $(`.scrv-hl[data-t="${t.id}"]`, doc) || t._mark).filter(Boolean);
  const changes = st.mode === "reviewer" || st.mode === "author" || st.mode === "signoff"
    ? $$("[data-c][tabindex]", doc)
    : $$(".scrv-del, .scrv-ins, .scrv-old, .scrv-ins-block", doc);
  // a replacement is drawn as a deleted and an inserted span: one stop, at the first
  const seen = new Set();
  const paired = x => x.classList.contains("scrv-ins") && x.previousSibling
    && x.previousSibling.nodeType === 1 && x.previousSibling.classList.contains("scrv-del");
  const once = changes.filter(x => x.dataset.c ? !seen.has(x.dataset.c) && seen.add(x.dataset.c) : !paired(x));
  const inText = [...new Set([...marks, ...once])]
    .sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
  return [...outside, ...inText];
}

function step(d) {
  const items = queue();
  if (!items.length) { notice("Nothing left to look at in this round.", 4000); return; }
  const current = items.findIndex(x => x.classList.contains("cur-item"));
  const midpoint = innerHeight / 2;
  const nearby = d > 0 ? items.findIndex(x => x.getBoundingClientRect().top > midpoint)
    : items.findLastIndex(x => x.getBoundingClientRect().top < midpoint);
  S.cur = current >= 0 && Math.abs(items[current].getBoundingClientRect().top - midpoint) < innerHeight / 3
    ? (current + d + items.length) % items.length : nearby < 0 ? (d > 0 ? 0 : items.length - 1) : nearby;
  $$(".cur-item").forEach(x => x.classList.remove("cur-item"));
  const it = items[S.cur];
  it.classList.add("cur-item");
  it.scrollIntoView({ block: "center", behavior: "smooth" });
  if (it.tabIndex >= 0) it.focus({ preventScroll: true });
  if (it.dataset.t) setActive(it.dataset.t, false);
}

$("#next").onclick = () => step(1);
$("#prev").onclick = () => step(-1);
$("#help").onclick = () => $("#helpbox").showModal();
// ------------------------------------------------------------------ items list

const KINDS = { change: "Changes", comment: "Comments", draft: "Drafts", ask: "Asks", lost: "Lost" };
const Q = { open: false, kind: "all", contest: null };
try { Q.done = localStorage.getItem("scrivmark-qdone") === "on"; } catch { Q.done = false; }

function sectionOf(node, heads) {
  let h = null;
  for (const x of heads) {
    if (x === node || x.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) h = x;
    else break;
  }
  return h ? h.textContent.replace(/\s+/g, " ").trim() : "";
}

function short(s, n = 90) {
  const t = (s || "").replace(/\s+/g, " ").trim();
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
}

function items() {
  const st = S.st, out = [];
  const where = it => it.line ? `${it.anchor.file}:${it.line[0]}` : it.anchor.file;
  for (const t of st.threads) {
    const lost = !t.line;
    out.push({ kind: lost && t.status === "open" ? "lost" : "comment", id: t.id, done: t.status === "resolved",
      label: short(t.messages[0].body), quote: short(t.current ?? t.anchor.exact, 60), at: where(t),
      node: t._mark, go: () => setActive(t.id), new: !!t.new,
      state: lost ? "lost its place" : t.status === "resolved" && t.resolved_by ? `resolved by ${byline(t.resolved_by.by, t.resolved_by.agent)}` : t.status });
  }
  for (const d of st.drafts) {
    out.push({ kind: d.line ? "draft" : "lost", id: d.id, done: false,
      label: d.body ? short(d.body) : `→ ${short(d.wording, 70)}`, quote: short(d.current ?? d.anchor.exact, 60),
      at: where(d), node: d._mark, go: () => setActive(d.id), state: d.by ? `from ${d.by}` : "draft" });
  }
  for (const a of st.asks) {
    out.push({ kind: "ask", id: a.id, done: !!a.done, label: short(a.question), quote: short(a.current ?? a.anchor.exact, 60),
      at: where(a), node: a._mark, go: () => setActive(a.id), state: a.answer ? "answered" : "waiting" });
  }
  if (st.changes.length) {
    for (const c of st.changes) {
      const node = $(`[data-c~="${c.id}"]`, doc) || (c.line && findBlock(c.file, c.line)) || $(`.row[data-q="${c.id}"]`);
      const decided = c.state === "accepted" || c.state === "rejected";
      out.push({ kind: "change", id: c.id, done: c.state !== "pending" && !(st.mode === "signoff" && decided), at: c.line ? `${c.file}:${c.line}` : c.file,
        new: !!c.new, change: c, because: (decided && !c.live) || c.because ? decisionLine(c) : (c.live && c.state === "accepted" ? "kept for return" : c.live && c.state === "rejected" ? "rejected (original text restored)" : null),
        decidable: canDecide() && c.state === "pending",
        rejectable: canDecide() && c.state === "accepted" && c.can_reject !== false,
        undoable: canDecide() && decided && c.can_undo !== false,
        undoKey: c.undo_id || (c.live ? c.key : c.id),
        contest: st.mode === "signoff" && decided ? true : null, shown: st.rev,
        label: c.type === "file" ? `${c.file}: ${c.reviewer}` : c.type === "move" ? `moved: ${short(c.reviewer, 70)}`
          : `${short(c.base, 40) || "(nothing)"} → ${short(c.reviewer, 40) || "(removed)"}`,
        node, go: () => node && (node.scrollIntoView({ block: "center", behavior: "smooth" }), node.focus?.({ preventScroll: true })),
        state: c.live && c.state === "accepted" ? "kept" : c.state === "pending" && c.contested && c.contested.length ? "contested" : c.state });
    }
  } else if (st.mode === "reviewer" || st.mode === "waiting") {
    const marks = $$(".scrv-del, .scrv-ins, .scrv-old, .scrv-ins-block", doc);
    for (let i = 0; i < marks.length; i++) {
      const m = marks[i], next = marks[i + 1];
      const pair = m.matches(".scrv-del") && next && next.matches(".scrv-ins") && m.nextElementSibling === next;
      const blk = m.closest(".scrv-b") || m;
      out.push({ kind: "change", id: `e${i}`, done: false, at: `${blk.dataset.file || ""}${blk.dataset.lines ? ":" + blk.dataset.lines.split("-")[0] : ""}`,
        label: pair ? `${short(m.textContent, 40)} → ${short(next.textContent, 40)}`
          : m.matches(".scrv-from") ? `moved from here: ${short(m.textContent, 60)}` : m.matches(".scrv-to") ? `moved here: ${short(m.textContent, 60)}`
          : m.matches(".scrv-del, .scrv-old") ? `removed: ${short(m.textContent, 70)}` : `added: ${short(m.textContent, 70)}`,
        node: m, go: () => m.scrollIntoView({ block: "center", behavior: "smooth" }), state: "your edit" });
      if (pair) i++;
    }
  }
  const heads = $$("h1, h2, h3", doc);
  for (const it of out) {
    it.section = it.node && doc.contains(it.node) ? sectionOf(it.node, heads) : "";
    it.pos = it.node && doc.contains(it.node) ? it.node : null;
  }
  return out.sort((a, b) => {
    if (!a.pos || !b.pos) return (a.pos ? 0 : 1) - (b.pos ? 0 : 1);
    return a.pos.compareDocumentPosition(b.pos) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
  });
}

function drawQueue() {
  if (!Q.open || !S.st) return;
  const st = S.st, bulk = $("#qbulk");
  bulk.replaceChildren();
  if (historical()) {
    bulk.hidden = $("#qstatus").hidden = true;
    $("#qfilters").replaceChildren();
    const rows = (S.compare?.result.changes || []).map(c => el("li", { class: "qitem" },
      el("button", { onclick: () => findBlock(c.file, c.line)?.scrollIntoView({ block: "center" }) },
        el("span", { class: "qkind" }, c.file + " · " + c.line),
        el("span", { class: "qlabel" }, el("del", {}, short(c.base)), " → ", el("ins", {}, short(c.new))))));
    $("#qlist").replaceChildren(el("li", { class: "muted small" },
      S.compare ? "Comparison only. Exit Compare to decide live edits." : "Original is read only. Switch to All markup to review edits."), ...rows);
    return;
  }
  const p = pending().length, acc = acceptedLive().length;
  const bulkBtns = st.round?.returned ? [Exchange.button(st), RecordView.button(st.round.id, st.mode === "closed")] : [];
  if (canDecide() && p) {
    bulkBtns.push(
      el("button", { class: "primary", onclick: ev => decideAll("accept", p, st.rev, ev.currentTarget) }, `${st.mode === "reviewer" ? "Keep" : "Accept"} all ${p}`),
      el("button", { class: "danger", onclick: ev => decideAll("reject", p, st.rev, ev.currentTarget) }, `Reject all ${p}`),
    );
  }
  if (acc) bulkBtns.push(el("button", { onclick: () => undo("all") }, `Show kept edits (${acc})`));
  if (st.mode === "reviewer" && st.drafts.length) bulkBtns.push(...draftBulkButtons(st.drafts, st.rev));
  if (bulkBtns.length) { bulk.append(...bulkBtns); bulk.hidden = false; }
  else bulk.hidden = true;
  const all = items(), shown = all.filter(it => Q.done || !it.done);
  const match = (it, k) => k === "all" || (k === "new" ? it.new : it.kind === k);
  const count = k => shown.filter(it => match(it, k)).length;
  const kinds = ["all", ...Object.keys(KINDS), "new"].filter(k => k === "all" || all.some(it => match(it, k)));
  if (!kinds.includes(Q.kind)) Q.kind = "all";
  $("#qfilters").replaceChildren(...kinds.map(k =>
    el("button", { class: `chip${Q.kind === k ? " on" : ""}`, "aria-pressed": String(Q.kind === k),
      onclick: () => { Q.kind = k; drawQueue(); } }, `${k === "all" ? "All" : k === "new" ? "New" : KINDS[k]} ${count(k)}`)));
  const list = shown.filter(it => match(it, Q.kind));
  let section = null;
  const rows = [];
  for (const it of list) {
    if (it.section !== section) {
      section = it.section;
      rows.push(el("li", { class: "qsec" }, section || (it.pos ? "Before the first heading" : "Outside the running text")));
    }
    rows.push(el("li", { class: `qitem ${it.kind}${it.done ? " done" : ""}` },
      el("button", { onclick: () => it.go(), title: it.at },
        el("span", { class: "qkind" }, KINDS[it.kind].replace(/s$/, "")),
        el("span", { class: "qlabel" }, it.new ? newTag() : null, it.label || it.quote),
        it.quote && it.label !== it.quote ? el("span", { class: "qquote" }, `“${it.quote}”`) : null,
        el("span", { class: "qmeta" }, `${it.state} · ${it.at}`)),
      it.change?.conflict ? el("pre", { class: "file-warning" }, it.change.conflict) : null,
      it.because || (it.change && it.change.contested && it.change.contested.length) || it.decidable || it.undoable
        ? el("div", { class: "qextra" },
            it.because ? el("div", { class: "muted small" }, it.because) : null,
            ...contestLines(it.change || {}),
            it.decidable ? el("div", { class: "acts" },
              el("button", { class: "primary small", onclick: () => decide(it.id, "accept", null, false, it.shown) }, it.change.live ? "Keep edit" : "Accept"),
              el("button", { class: "danger small", disabled: it.change.can_reject === false ? "" : null, onclick: () => decide(it.id, "reject", null, false, it.shown) }, "Reject")) : null,
            it.undoable ? el("div", { class: "acts" },
              el("button", { class: "small", title: "Revert this decision back to pending",
                onclick: () => undo(it.undoKey) }, it.change && it.change.state === "accepted" ? (it.change.live ? "Show edit" : "Undo accept") : "Undo reject"),
              it.rejectable ? el("button", { class: "danger small", title: "Reject this edit and restore original text",
                onclick: () => decide(it.id, "reject", null, false, it.shown) }, "Reject") : null) : null)
        : null,
      it.contest ? contestRow(it) : null));
  }
  $("#qlist").replaceChildren(...(rows.length ? rows : [el("li", { class: "muted small" }, st.round?.returned ? "No matching decisions or comments. Open the handover above for source changes." : "Nothing here.")]));
}

function contestRow(it) {
  if (!Q.contest || Q.contest.id !== it.id) {
    return el("div", { class: "qextra" }, el("button", { class: "small", onclick: () => { Q.contest = { id: it.id, text: "" }; drawQueue(); } }, "Contest…"));
  }
  const why = el("input", { type: "text", class: "reason", placeholder: "Why should the authors reconsider?", "aria-label": "Reason for contesting" });
  why.value = Q.contest.text;
  why.addEventListener("input", () => { Q.contest.text = why.value; });
  const send = async () => {
    if (!why.value.trim()) { notice("Say why the decision should be reconsidered.", 5000); return; }
    try {
      await api("/api/contest", { change: it.id, because: why.value.trim(), rev: it.shown });
      Q.contest = null;
      notice(`${it.id} is back with the authors.`, 6000);
    } catch (e) { fail(e); }
  };
  why.addEventListener("keydown", e => { if (e.key === "Enter") send(); if (e.key === "Escape") { e.stopPropagation(); Q.contest = null; drawQueue(); } });
  setTimeout(() => why.focus(), 0);
  const effect = it.change.state === "rejected"
    ? "This restores the proposed " + (it.change.type === "file" ? "file" : "text “" + short(it.change.reviewer,160) + "”") +
      " and makes the decision pending. To ask without restoring it, leave a comment."
    : "The decision becomes pending. The text stays as it is.";
  return el("div", { class: "qextra contesting" }, el("p", {class:"small"}, effect), why, el("div", { class: "acts" },
    el("button", { class: "primary small", onclick: send }, "Send back"),
    el("button", { class: "small", onclick: () => { Q.contest = null; drawQueue(); } }, "Cancel")));
}

function toggleQueue(open = !Q.open) {
  Q.open = open;
  if (open && F.open) toggleOutline(false);
  if (open) Evidence.close(false);
  $("#queue").hidden = !open;
  $("#queuebtn").setAttribute("aria-expanded", String(open));
  syncBodyClasses();
  if (open) { drawQueue(); queueStatus(); }
}

async function queueStatus() {
  const box = $("#qstatus");
  if (historical() || !S.st || !S.st.round || S.st.mode === "closed" || S.st.mode === "read" || S.st.mode === "waiting") { box.hidden = true; return; }
  try {
    const key = S.key;
    const p = await api("/api/preflight?push=0", undefined, "Checking the round…");
    if (historical() || key !== S.key) return;
    const what = p.transition;
    box.hidden = false;
    box.replaceChildren(p.ready
      ? el("span", {}, `✓ Ready to ${what} locally.`)
      : el("span", {}, `Not ready to ${what}: `, ...(p.blockers || []).map((b, i) => el("span", {}, (i ? "; " : "") + (b.text || b)))),
      ...(p.notes || []).map(n => el("div", {}, n.text || n)));
  } catch { box.hidden = true; }
}

$("#queuebtn").onclick = () => toggleQueue();
$("#qclose").onclick = () => toggleQueue(false);
$("#qdone").checked = Q.done;
$("#qdone").onchange = e => {
  Q.done = e.target.checked;
  try { localStorage.setItem("scrivmark-qdone", Q.done ? "on" : "off"); } catch { /* ignore */ }
  drawQueue();
};

// ------------------------------------------------------------------ display & outline

$("#f-resolved").checked = F.resolved;
$("#clear-history").onclick = () => {
  ScrivmarkReading.clear(S.st.reading_scope);
  toggleOutline(false);
  notice("Cleared the reading position, flags and seen marks for this review. Unsent work is unchanged.", 6000);
};
$("#f-notes").checked = F.notes;
syncBodyClasses();

$("#f-resolved").onchange = e => {
  F.resolved = e.target.checked;
  try { localStorage.setItem("scrivmark-show-resolved", F.resolved ? "on" : "off"); } catch { /* ignore */ }
  syncBodyClasses();
  if (S.st) requestAnimationFrame(() => layoutMargin());
};
$("#f-notes").onchange = e => {
  F.notes = e.target.checked;
  try { localStorage.setItem("scrivmark-show-notes", F.notes ? "on" : "off"); } catch { /* ignore */ }
  syncBodyClasses();
  if (S.st) requestAnimationFrame(() => layoutMargin());
};

function updateCoverage(view) {
  const sources = view.coverage?.sources || [], issues = view.coverage?.issues || [];
  // Put the explanation ahead of the generic empty-block warning for the placeholder.
  const layout = issues.find(i => i.kind === "layout");
  const ordered = layout ? [layout, ...issues.filter(i => i !== layout)] : issues;
  const extras = (view.warnings || []).filter(w => !issues.some(i => w.includes(i.message)));
  const count = issues.length + extras.length;
  const toggle = $("#outlinebtn");
  toggle.textContent = count ? `§ · ${count}` : "§";
  toggle.title = count ? `${count} source warnings · inspect coverage and sections` : "Source coverage and sections (o)";
  toggle.classList.toggle("attention", !!count);
  const jumpTo = (file, line, excerpt) => {
    const block = findBlock(file, line) || $(`.scrv-b[data-file="${CSS.escape(file)}"]`, doc);
    if (block) {
      toggleOutline(false);
      block.scrollIntoView({ block: "center" });
      block.classList.add("flash");
      setTimeout(() => block.classList.remove("flash"), 1800);
    }
    if (excerpt || !block) notice(`${file}:${line} · ${excerpt || "No rendered passage is available for this source."}`, 12000);
  };
  $("#coverage").replaceChildren(
    el("details", { open: count ? "" : null },
      el("summary", {}, `Source coverage · ${sources.length} files · ${count} warning${count === 1 ? "" : "s"}`),
      ...ordered.map(i => el("button", { class: "attention", onclick: () => jumpTo(i.file, i.line, i.excerpt) },
        `${i.file}:${i.line} · ${i.message}`)),
      ...extras.map(w => el("p", { class: "muted small" }, w)),
      ...sources.map(f => el("button", { onclick: () => jumpTo(f.file, 1) },
        `${f.file} · ${f.blocks} block${f.blocks === 1 ? "" : "s"}${f.detached ? " · detached" : ""}`))));
}

function buildOutline() {
  const list = $("#outlinelist");
  const heads = $$("h1, h2, h3", doc).filter(h => !h.closest(".scrv-old, .scrv-del"));
  const files = new Set($$(".scrv-b[data-file]:not(.scrv-ref)", doc).map(b => b.dataset.file));
  const multi = files.size > 1;
  const rows = [];
  let lastFile = null;
  for (const h of heads) {
    const blk = h.closest(".scrv-b");
    const file = blk && blk.dataset.file;
    if (multi && file && file !== lastFile) {
      lastFile = file;
      rows.push(el("li", { class: "ol-file" }, file));
    }
    const text = h.textContent.replace(/\s+/g, " ").trim();
    if (!text) continue;
    rows.push(el("li", { class: `ol-${h.tagName.toLowerCase()}` },
      el("button", { title: text, onclick: () => {
        h.scrollIntoView({ block: "start", behavior: "smooth" });
        const target = blk || h;
        target.classList.remove("flash");
        void target.offsetWidth;
        target.classList.add("flash");
        toggleOutline(false);
      } }, text)));
  }
  list.replaceChildren(...(rows.length ? rows : [el("li", { class: "muted small", style: "padding: 6px 8px" }, "No section headings in this manuscript.")]));
}

function toggleOutline(open = !F.open) {
  F.open = open;
  if (open && Q.open) toggleQueue(false);
  $("#outline").hidden = !open;
  $("#outlinebtn").setAttribute("aria-expanded", String(open));
  if (open) buildOutline();
}

$("#outlinebtn").onclick = e => { e.stopPropagation(); toggleOutline(); };
$("#olclose").onclick = () => toggleOutline(false);
document.addEventListener("click", e => {
  if (F.open && !$("#outline").contains(e.target) && !$("#outlinebtn").contains(e.target)) toggleOutline(false);
});

// ------------------------------------------------------------------ round lifecycle GUI

const roundbox = $("#roundbox"), preflightbox = $("#preflightbox"), comparebox = $("#comparebox"),
  hubbox = $("#hubbox"), browsebox = $("#browsebox");

for (const dlg of [roundbox, preflightbox, comparebox, hubbox, browsebox]) {
  dlg.addEventListener("click", e => { if (e.target === dlg) dlg.close(); });
}
for (const btn of $$("[data-close]")) {
  btn.addEventListener("click", () => { const d = document.getElementById(btn.dataset.close); if (d && d.open) d.close(); });
}

$("#roundbtn").onclick = () => openRoundBox();

async function openRoundBox() {
  if (historical() || S.editing) return notice("Finish editing or return to live markup to manage rounds.", 6000);
  const body = $("#roundbody");
  body.replaceChildren(el("p", { class: "loading" }, "Loading rounds…"));
  if (!roundbox.open) roundbox.showModal();
  let info;
  try { info = await api("/api/rounds", undefined, "Loading rounds…"); }
  catch (e) { body.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
  renderRoundBox(info);
}

function renderRoundBox(info) {
  const body = $("#roundbody");
  const cur = info.current;
  const mode = info.mode;
  const sections = [];
  if (info.has_remote && info.branch_status) {
    const status = info.branch_status;
    sections.push(el("div", { class: ["behind", "diverged"].includes(status.state) ? "dlg-warn" : "muted small" },
      `${status.branch} · ${status.state} relative to the last fetch. Fetch to check origin.`));
  }

  // 1. Current round & direct actions
  const curActs = [];
  if (info.retry_close) {
    curActs.push(el("button", { class: "primary", onclick: () => openPreflight("close", info, info.retry_close) },
      `Finish closing ${info.retry_close}…`));
  } else if (info.retry) {
    curActs.push(el("button", { class: "primary", onclick: () => openPreflight(info.retry, info) },
      `Retry interrupted ${info.retry}…`));
  } else if (mode === "reviewer") {
    curActs.push(
      el("button", { class: "primary", onclick: () => openPreflight("return", info) }, "Return review…"),
      el("button", { class: "danger", onclick: () => openPreflight("abandon", info) }, "Abandon round…"),
    );
  } else if (mode === "author") {
    curActs.push(
      el("button", { class: "primary", onclick: () => openPreflight("close", info) }, "Close & merge…"),
      el("button", { onclick: () => openPreflight("respond", info) }, "Send back for sign-off…"),
    );
  } else if (mode === "signoff") {
    curActs.push(
      el("button", { class: "primary", onclick: () => openPreflight("close", info) }, "Close & merge…"),
      el("button", { onclick: () => openPreflight("return", info) }, "Send back to authors…"),
    );
  }
  if (info.needs_integration && !info.retry && ["author", "signoff"].includes(mode)) {
    curActs.unshift(el("button", { onclick: () => openPreflight("integrate", info) },
      "Bring in author changes and review…"));
  }
  if (info.closure) sections.push(el("div", { class: "dlg-sec" }, closureText(info.closure)));
  if (info.has_remote) {
    curActs.push(el("button", { class: mode === "waiting" ? "primary" : "", onclick: ev => runRoundAction("/api/round/fetch", {}, ev.currentTarget, "Fetching…", r => r.message) }, "Fetch from origin"));
  }
  if (cur && cur.author_branch && info.branches.includes(cur.author_branch)) {
    curActs.push(el("button", { onclick: ev => runRoundAction("/api/round/checkout", { branch: cur.author_branch }, ev.currentTarget, "Switching…", () => `Switched to ${cur.author_branch}.`) }, `Switch to ${cur.author_branch}`));
  }
  curActs.push(el("button", { onclick: () => { roundbox.close(); openCompareBox("offline"); } }, "Compare / Import offline…"));
  const curSummary = cur
    ? `${cur.id} · ${cur.status} · base branch ${cur.author_branch} · reviewer ${cur.reviewer.name}${cur.author ? ` · author ${cur.author.name}` : ""}`
    : `On branch ${info.branch} (no active review round).`;
  sections.push(el("section", { class: "dlg-sec" },
    el("h3", {}, "Current status"),
    el("div", { class: "dlg-row" },
      el("span", { class: `badge ${mode}` }, MODE[mode] || mode),
      el("span", {}, curSummary)),
    ...(S.st?.coverage?.issues || []).filter(i => i.kind === "layout").map(i =>
      el("div", { class: "dlg-warn" }, `${i.file}:${i.line} · ${i.message}`)),
    info.dirty_count
      ? el("div", { class: "dlg-warn" }, `${info.dirty_count} uncommitted file${info.dirty_count === 1 ? "" : "s"} in working tree: ${info.dirty.join(", ")}.`)
      : null,
    mode === "waiting"
      ? el("div", { class: "muted small" }, `${WAITING[cur.status] || "Waiting on the other side."} Working solo or playing both sides? Switch persona below.`)
      : null,
    curActs.length ? el("div", { class: "dlg-acts" }, ...curActs) : null));

  // 2. Start a new review round (+ Request review)
  const brSel = el("select", { "aria-label": "Author branch" },
    ...(info.branches.length ? info.branches : [info.branch]).map(b => el("option", { value: b }, b)));
  const prefBranch = (cur && info.branches.includes(cur.author_branch) && cur.author_branch)
    || (info.branches.includes(info.branch) && info.branch)
    || (info.branches.includes("main") && "main")
    || info.branches[0] || info.branch;
  brSel.value = prefBranch;
  const stmtIn = el("input", { type: "text", class: "dlg-input", placeholder: "Review statement (e.g. Reviewed by…)",
    value: (info.identity && info.identity.statement) || "" });
  const reqName = el("input", { type: "text", class: "dlg-input", placeholder: "Reviewer full name" });
  const reqInit = el("input", { type: "text", class: "dlg-input", placeholder: "Initials (optional)" });
  const reqGh = el("input", { type: "text", class: "dlg-input", placeholder: "GitHub handle (optional)" });
  sections.push(el("section", { class: "dlg-sec" },
    el("h3", {}, "Start a new review round"),
    el("div", { class: "dlg-form" },
      el("label", {}, "Base branch"), brSel,
      el("label", {}, "Statement"), stmtIn),
    el("div", { class: "dlg-acts" },
      el("button", { class: mode === "read" || mode === "closed" ? "primary" : "",
        onclick: ev => runRoundAction("/api/round/start", { author_branch: brSel.value, statement: stmtIn.value },
          ev.currentTarget, "Starting round…", r => `Started review round ${r.round}.`) }, "Start review round")),
    el("details", { class: "dlg-details" },
      el("summary", {}, "Request a review from someone else…"),
      el("div", { class: "dlg-form" },
        el("label", {}, "Reviewer"), reqName,
        el("label", {}, "Initials"), reqInit,
        info.github ? el("label", {}, "GitHub") : null, info.github ? reqGh : null),
      el("div", { class: "dlg-acts", style: "margin-top: 8px" },
        el("button", { onclick: ev => {
          if (!reqName.value.trim()) { notice("Enter the reviewer's name.", 5000); reqName.focus(); return; }
          runRoundAction("/api/round/request", {
            reviewer: reqName.value.trim(), initials: reqInit.value.trim() || undefined,
            github: reqGh.value.trim() || undefined, author_branch: brSel.value,
          }, ev.currentTarget, "Creating request…", r => `Requested review round ${r.round} from ${r.reviewer}.`);
        } }, "Create review request")))));

  // 3. All rounds
  if (info.rounds.length) {
    const items = [...info.rounds].reverse().map(r => {
      const isCur = cur && cur.id === r.id;
      return el("li", { class: isCur ? "is-cur" : "" },
        el("span", { class: "r-id" }, r.id),
        el("span", { class: `pill ${r.status}` }, r.status),
        el("span", { class: "r-meta", title: r.where }, r.where),
        (isCur && cur.returned || r.where === "this branch" && r.status === "closed") ?
          RecordView.button(r.id, r.status === "closed", "View record") : null,
        isCur ? el("span", { class: "muted small" }, "Current")
          : r.where === "this branch" && r.status === "closed" ? null
          : el("button", { onclick: ev => runRoundAction("/api/round/open", { round: r.id }, ev.currentTarget, "Opening…",
              res => `Opened round ${res.round} (${res.status}).` +
                (res.needs_integration ? " Review new author work in Rounds before handing it over." : "")) }, "Open"));
    });
    sections.push(el("section", { class: "dlg-sec" },
      el("h3", {}, `All rounds (${info.rounds.length})`),
      el("ul", { class: "dlg-list" }, ...items)));
  }

  // 4. Act as (persona)
  const asIn = el("input", { type: "text", class: "dlg-input", placeholder: "Name to act as (e.g. Sam Student)", value: info.acting_as || "" });
  const defaultLabel = info.identity ? `${info.identity.name} (${info.identity.initials})` : "not configured";
  sections.push(el("section", { class: "dlg-sec" },
    el("h3", {}, "Identity & persona"),
    el("div", { class: "muted small" },
      `Default identity: ${defaultLabel}.` + (info.acting_as ? ` Currently acting as ${info.acting_as}.` : "")
      + (info.env_as ? ` SCRIVMARK_AS=${info.env_as} overrides this in the environment.` : "")),
    el("div", { class: "dlg-row" },
      el("div", { style: "flex: 1 1 200px" }, asIn),
      el("button", { onclick: ev => {
        if (!asIn.value.trim()) { notice("Enter a name to switch persona, or click Reset.", 5000); asIn.focus(); return; }
        runRoundAction("/api/round/act-as", { name: asIn.value.trim() }, ev.currentTarget, "Switching…",
          r => `Now acting as ${r.me}.`, true);
      } }, "Switch persona"),
      info.acting_as ? el("button", { onclick: ev => runRoundAction("/api/round/act-as", { name: "" }, ev.currentTarget, "Resetting…",
        r => `Reset identity to ${r.me}.`, true) }, "Reset") : null)));

  body.replaceChildren(...sections);
}

async function runRoundAction(endpoint, payload, btn, busyLabel, successMsg, keepOpen = false) {
  const oldText = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = busyLabel; }
  try {
    const priorScope = S.st?.reading_scope;
    const res = await api(endpoint, payload, busyLabel);
    if (endpoint === "/api/round/close" && res.closure) ScrivmarkReading.clear(priorScope);
    if (!keepOpen) {
      if (preflightbox.open) preflightbox.close();
      if (roundbox.open) roundbox.close();
    }
    await load(true);
    if (keepOpen && roundbox.open) openRoundBox();
    const msg = typeof successMsg === "function" ? successMsg(res) : successMsg;
    if (msg) notice(msg, 8000, res.closure && res.round ? {label:"Read record", run:() => RecordView.open(res.round, true)} : null);
    return res;
  } catch (e) {
    if (preflightbox.open) {
      $("#pf-body").prepend(el("div", { class: "dlg-warn" }, e.message, " ",
        el("button", { onclick: () => preflightbox.refresh?.() }, "Refresh preview")));
      if (e.stale) await load(true);
    } else fail(e);
  } finally {
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = oldText; }
  }
}

function closureText(c) {
  return c.label + (c.merge_paths.length ? " · Merge differs from review in " + c.merge_paths.join(", ") : "")
    + (c.later_paths.length ? " · Later target edits in " + c.later_paths.join(", ") : "");
}

const PF_META = {
  integrate: { title: "Review incoming author changes", endpoint: "/api/round/integrate", verb: "Bring in author changes and review", busy: "Integrating…", cls: "primary", push: false },
  return: { title: "Return review", endpoint: "/api/round/return", verb: "Return review", busy: "Returning review…", cls: "primary", push: true },
  sendback: { title: "Send back to authors", endpoint: "/api/round/return", verb: "Send back to authors", busy: "Sending back…", cls: "primary", push: true },
  respond: { title: "Send back for sign-off", endpoint: "/api/round/respond", verb: "Send back for sign-off", busy: "Sending for sign-off…", cls: "primary", push: true },
  close: { title: "Close & merge round", endpoint: "/api/round/close", verb: "Close & merge", busy: "Closing & merging…", cls: "primary", push: true },
  abandon: { title: "Abandon review round", endpoint: "/api/round/abandon", verb: "Abandon round", busy: "Abandoning round…", cls: "danger", push: false },
};

async function openPreflight(step, cachedInfo = null, retryRound = null, resume = null) {
  if (!S.st || (!S.st.round && !retryRound) || historical()) return;
  if (S.editing) return notice("Finish your source edit before handover.", 5000);
  const isSendBack = step === "return" && S.st.mode === "signoff";
  const meta = PF_META[isSendBack ? "sendback" : step];
  $("#pf-title").textContent = `${meta.title} · ${S.st.project.name} · ${retryRound || S.st.round.id}`;
  const body = $("#pf-body");
  body.replaceChildren(el("p", { class: "loading" }, "Checking round…"));
  if (!preflightbox.open) preflightbox.showModal();
  const state = {
    step,
    push: meta.push && (resume?.push ?? (cachedInfo ? !!cachedInfo.has_remote : true)),
    force: false,
    statement: S.st.mode === "reviewer" && step === "return" ? (S.st.round.statement || "") : null,
  };

  let generation = 0;
  let previous = null;
  preflightbox.refresh = refresh;
  async function refresh() {
    const active = ++generation;
    const prev = $("#pf-body .dlg-acts button:last-child");
    if (prev) prev.disabled = true;
    const qs = new URLSearchParams({ step: state.step, push: state.push ? "1" : "0", force: state.force ? "1" : "0" });
    if (retryRound) qs.set("round", retryRound);
    if (state.statement !== null) qs.set("statement", state.statement);
    let pf;
    try { pf = await api(`/api/preflight?${qs.toString()}`, undefined, "Checking round…"); }
    catch (e) { body.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
    if (active !== generation || preflightbox.refresh !== refresh) return;
    const pub = pf.publication || {};
    const hasRemote = pub.has_remote !== undefined ? !!pub.has_remote : (!!pub.remote || (cachedInfo ? !!cachedInfo.has_remote : false));
    const hasForceable = (pf.checks || []).some(c => c.forceable && (!c.ok || state.force));

    if (pf.transition !== step) { body.replaceChildren(el("p", { class: "dlg-warn" }, "This action is no longer available. Reopen the round.")); return; }
    const nodes = [el("section", { class: "dlg-sec" },
      el("h3", {}, `${pf.project} · ${S.st.branch} → ${pf.destination || pf.target_branch}`),
      el("div", { class: "muted small" }, `${pf.paths.length} paths in this step (including history) · ${hasRemote && state.push ? "publish to origin" : "local only"}`),
      ...pf.paths.map(path => el("div", { class: pf.outside.includes(path) ? "file-warning" : "" },
        path, pf.outside.includes(path) ? " · outside manuscript" : "", pf.history_only.includes(path) ? " · history only" : "")),
      ...(pf.target_paths || []).map(path => el("div", {}, "Incoming from author · " + path)))];
    if (pf.audience) nodes[0].append(el("strong", {class:"pf-audience"}, pf.audience));
    if (step === "close" && S.st.mode === "signoff") {
      const received = el("div", {class:"ex-tools"}, Exchange.button(S.st));
      nodes[0].append(received);
      api("/api/exchange?round=" + encodeURIComponent(S.st.round.id)).then(d => {
        received.append("In the reply · " + Exchange.summary(d));
      }).catch(e => received.append(e.message));
    }
    if (previous && previous.confirmation !== pf.confirmation) {
      const changed = [["head", "branch tip"], ["tree", "outgoing files"], ["index", "staging"],
        ["target_commit", "author target"], ["target_remote", "last fetched target"],
        ["rev", "review content or local state"]].filter(([k]) => previous[k] !== pf[k]).map(x => x[1]);
      if (changed.length) nodes[0].prepend(el("p", {class:"dlg-warn", role:"status"},
        "Changed since the last preview · " + changed.join(", ") + ". Check the new comparison before continuing."));
    }
    previous = pf;
    if (pf.previews?.length) {
      const actions = el("div", {class:"ex-tools"});
      for (const info of pf.previews) actions.append(el("button", {
        onclick:() => Exchange.preview(qs, pf, info), "aria-haspopup":"dialog"
      }, info.label));
      nodes[0].append(actions);
    }
    if (pf.pending_write) {
      nodes[0].append(el("button", {onclick:async () => {
        try {
          await api("/api/round/recover",{rev:pf.rev});
          await load(true); await refresh();
        } catch(e) { nodes[0].append(el("p", {class:"dlg-warn"}, e.message)); }
      }}, "Recover pending save"));
    }
    if (pf.needs_integration && ["close", "respond"].includes(step)) {
      nodes.push(el("div", { class: "dlg-sec" },
        el("button", { onclick: () => openPreflight("integrate", cachedInfo, null, {step, push: state.push}) },
          "Bring in author changes and review…")));
    }
    if (pf.closure) nodes.push(el("div", { class: "dlg-sec" }, closureText(pf.closure)));
    if (pf.reconciliation) {
      const {sealed, target, paths} = pf.reconciliation;
      nodes.push(el("section", { class: "dlg-sec" },
        el("h3", {}, "Sealed review and current target"), ...paths.map(p => el("div", {}, p)),
        el("button", { onclick: async () => {
          try {
            const result = await api("/api/compare", {kind: "refs", base: sealed, target}, "Comparing versions…");
            S.compare = {kind: "refs", result};
            preflightbox.close();
            if (roundbox.open) roundbox.close();
            draw();
          } catch (e) { fail(e); }
        } }, "Review the difference before reconciling")));
    }
    if (pf.asks?.length) nodes.push(el("details", { class: "dlg-sec" },
      el("summary", {}, `${pf.asks.length} answered ${pf.asks.length === 1 ? "Ask" : "Asks"} in the record · ${pf.asks.filter(a => a.done).length} dismissed`),
      el("p", {}, "Dismissing a card only hides it here. These answers stay in the record. Unanswered Asks stay local."),
      ...pf.asks.map(a => el("div", {}, el("b", {}, a.question), a.done ? el("span", {class:"pill"}, "Dismissed") : null,
        a.alternative_to ? el("span", {class:"muted"}, " · Other saved answer") : null,
        el("p", {}, (a.answered_by || "Unnamed agent") + " · " + a.answer)))));
    if (state.statement !== null) {
      const stIn = el("input", { type: "text", class: "dlg-input", value: state.statement, placeholder: "Review & AI disclosure statement" });
      stIn.addEventListener("input", () => { state.statement = stIn.value; confirmBtn.disabled = true; });
      stIn.addEventListener("change", () => refresh());
      nodes.push(el("div", { class: "dlg-sec" },
        el("h3", {}, "Review statement (fixed on return)"),
        stIn));
    }

    if ((pf.checks || []).length) {
      nodes.push(el("div", { class: "dlg-sec" },
        el("h3", {}, "Checks"),
        el("ul", { class: "pf-checks" }, ...pf.checks.map(c =>
          el("li", {}, el("span", { class: c.ok ? "pf-ok" : "pf-bad" }, c.ok ? "✓" : "✗"), el("span", {}, c.text))))));
    }

    if ((pf.notes || []).length) {
      nodes.push(el("div", { class: "dlg-warn" }, ...pf.notes.map(n => el("div", {}, n))));
    }

    const opts = [];
    if (meta.push) {
      const pushChk = el("input", { type: "checkbox" });
      pushChk.checked = hasRemote && state.push;
      pushChk.disabled = !hasRemote;
      pushChk.onchange = () => { state.push = pushChk.checked; refresh(); };
      opts.push(el("label", { class: `pf-opt${hasRemote ? "" : " disabled"}` },
        pushChk, hasRemote ? "Push to origin (and open/update GitHub PR if gh is available)" : "Push to origin (no remote configured)"));
    }
    if (hasForceable) {
      const forceChk = el("input", { type: "checkbox" });
      forceChk.checked = state.force;
      forceChk.onchange = () => { state.force = forceChk.checked; refresh(); };
      opts.push(el("label", { class: "pf-opt" }, forceChk,
        step === "abandon"
          ? "Force abandon anyway (commits and tags a recoverable snapshot)"
          : "Force close anyway (recorded in the review record)"));
    }
    if (opts.length) nodes.push(el("div", { class: "dlg-sec" }, el("h3", {}, "Options"), ...opts));

    if ((pf.will || []).length) {
      nodes.push(el("div", { class: "dlg-sec" },
        el("h3", {}, "This will"),
        el("ul", { class: "pf-will" }, ...pf.will.map(w => el("li", {}, w)))));
    }

    const confirmBtn = el("button", { class: meta.cls, onclick: ev => {
      const payload = { rev: pf.rev, confirmation: pf.confirmation };
      if (retryRound) payload.round = retryRound;
      if (meta.push) payload.push = state.push;
      if (step === "close" || step === "abandon") payload.force = state.force;
      if (state.statement !== null) payload.statement = state.statement;
      preflightbox.dataset.busy = "1";
      runRoundAction(meta.endpoint, payload, ev.currentTarget, meta.busy, res => {
        if (step === "return" && !isSendBack) return `Returned round ${res.round} (${res.changes} change${res.changes === 1 ? "" : "s"}, ${res.threads} comment${res.threads === 1 ? "" : "s"}).` + (res.pr ? " Pull request updated." : res.pr_error ? ` ${res.pr_error}` : "");
        if (step === "return" && isSendBack) return `Sent round ${res.round} back to the authors.`;
        if (step === "respond") return `Sent round ${res.round} back to the reviewer for sign-off.`;
        if (step === "integrate") return "Brought in author changes. Review the updated round." +
          (res.invalidated.length ? " Decide again: " + res.invalidated.join(", ") : "");
        if (step === "close") return `Closed round ${res.round} · ${res.merged_into} · ${closureText(res.closure)}`;
        if (step === "abandon") return `Abandoned round ${res.round} (recoverable at tag ${res.tag}).`;
        return "Done.";
      }).finally(() => delete preflightbox.dataset.busy).then(res => {
        if (res && step === "integrate") openPreflight(resume?.step || "close", cachedInfo, null, resume);
      });
    } }, meta.verb);
    confirmBtn.disabled = !pf.ready || !pf.confirmation;

    nodes.push(el("div", { class: "dlg-acts end" },
      el("button", { onclick: () => preflightbox.close() }, "Cancel"),
      confirmBtn));
    body.replaceChildren(...nodes);
  }
  await refresh();
}

// ------------------------------------------------------------------ compare & offline import

const CMP = { tab: "offline", files: [], sourceRef: "", baseRef: "", targetRef: "__WORKTREE__", intoCurrent: false, authorBranch: "", reviewer: "", statement: "" };

$("#comparebtn").onclick = () => openCompareBox();

function uploadTargets(name, sources) {
  const ext = file => file.includes(".") ? file.split(".").pop().toLowerCase() : "";
  const formats = [["md", "markdown", "qmd", "txt", ""], ["ltx", "tex"], ["yml", "yaml"], ["bib", "bibtex", "biblatex"]];
  const valid = formats.find(g => g.includes(ext(name))) || [ext(name)];
  return sources.filter(f => valid.includes(ext(f)));
}

async function openCompareBox(tab = null) {
  if (S.editing) return notice("Finish or cancel your edit before comparing.", 6000);
  if (tab) CMP.tab = tab;
  const body = $("#comparebody");
  body.replaceChildren(el("p", { class: "loading" }, "Loading versions…"));
  if (!comparebox.open) comparebox.showModal();
  let refs;
  try { refs = await api("/api/refs", undefined, "Loading versions…"); }
  catch (e) { body.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
  CMP.refs = refs;
  const canIntoCurrent = S.st && S.st.mode === "reviewer";
  if (!canIntoCurrent) CMP.intoCurrent = false;
  if (!CMP.authorBranch || !refs.branches.includes(CMP.authorBranch)) {
    CMP.authorBranch = (S.st && S.st.round && refs.branches.includes(S.st.round.author_branch) && S.st.round.author_branch)
      || (refs.branches.includes(refs.current_branch) && refs.current_branch)
      || (refs.branches.includes("main") && "main")
      || refs.branches[0] || refs.current_branch;
  }
  if (!CMP.baseRef) {
    CMP.baseRef = (S.st && S.st.round && refs.branches.includes(S.st.round.author_branch) && S.st.round.author_branch)
      || (S.st && S.st.round && S.st.round.base)
      || (refs.branches.includes("main") && refs.current_branch !== "main" ? "main" : null)
      || (refs.commits[1] && refs.commits[1].sha)
      || (refs.commits[0] && refs.commits[0].sha)
      || "HEAD";
  }
  renderCompareBox();
}

function refOptions(refs, includeWorktree) {
  const groups = [];
  if (includeWorktree) {
    groups.push(el("option", { value: "__WORKTREE__" }, `Working tree (${refs.current_branch})`));
  }
  const addGroup = (label, opts) => {
    if (!opts.length) return;
    groups.push(el("optgroup", { label }, ...opts.map(([v, txt]) => el("option", { value: v }, txt))));
  };
  addGroup("Branches", refs.branches.map(b => [b, b]));
  addGroup("Review rounds", refs.review_branches.map(b => [b, b]));
  addGroup("Tags", refs.tags.map(t => [t, t]));
  addGroup("Recent commits", refs.commits.map(c => [c.sha, `${c.short} · ${c.date} · ${short(c.subject, 50)}`]));
  return groups;
}

function renderCompareBox() {
  const body = $("#comparebody"), refs = CMP.refs;
  const tabs = el("div", { class: "dlg-tabs", role: "tablist" },
    el("button", { class: `dlg-tab${CMP.tab === "offline" ? " on" : ""}`, role: "tab", "aria-selected": String(CMP.tab === "offline"),
      onclick: () => { CMP.tab = "offline"; renderCompareBox(); } }, "Import offline edit"),
    el("button", { class: `dlg-tab${CMP.tab === "refs" ? " on" : ""}`, role: "tab", "aria-selected": String(CMP.tab === "refs"),
      onclick: () => { CMP.tab = "refs"; renderCompareBox(); } }, "Compare git versions"));

  if (CMP.tab === "offline") {
    const fileIn = el("input", { type: "file", multiple: "", accept: ".md,.qmd,.markdown,.tex,.ltx,.bib,.yaml,.yml,.json,.txt" });
    const addFiles = async fileList => {
      for (const f of Array.from(fileList || [])) {
        if (f.size > 10 * 1024 * 1024) { notice(`${f.name} is larger than 10 MB.`, 6000); continue; }
        const targets = uploadTargets(f.name, refs.sources);
        const named = targets.filter(path => path.split("/").pop() === f.name);
        const target = named.length === 1 ? named[0] : targets.length === 1 ? targets[0] : "";
        try {
          const text = new TextDecoder("utf-8", { fatal: true }).decode(await f.arrayBuffer());
          CMP.files.push({ name: f.name, target, text });
        } catch { CMP.error = `Cannot read ${f.name}. Choose a UTF-8 file.`; }
      }
      renderCompareBox();
    };
    fileIn.addEventListener("change", () => addFiles(fileIn.files));
    const dz = el("div", { class: "dropzone", tabindex: "0", role: "button",
      onclick: () => fileIn.click(),
      onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileIn.click(); } } },
      fileIn,
      el("div", {}, el("b", {}, "Drop edited manuscript file(s) here"), " or click to browse"),
      el("div", { class: "muted small" }, `Turns offline edits (.md, .qmd, .tex, .bib) into live tracked changes. Manuscript files: ${refs.sources.join(", ")}`));
    dz.addEventListener("dragover", e => { e.preventDefault(); dz.classList.add("over"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("over"));
    dz.addEventListener("drop", e => { e.preventDefault(); dz.classList.remove("over"); addFiles(e.dataTransfer.files); });

    const fileRows = CMP.files.map((item, idx) => {
      const sel = el("select", { "aria-label": `Target file for ${item.name}` },
        el("option", { value: "" }, "Choose destination…"),
        ...uploadTargets(item.name, refs.sources).map(s => el("option", { value: s }, s)));
      sel.value = item.target;
      sel.onchange = () => { item.target = sel.value; renderCompareBox(); };
      return el("div", { class: "file-row" },
        el("span", { class: "f-name", title: item.name }, item.name),
        el("span", { class: "muted small" }, "→"),
        sel,
        el("button", { class: "small", title: "Remove", onclick: () => { CMP.files.splice(idx, 1); renderCompareBox(); } }, "×"));
    });

    const canIntoCurrent = S.st && S.st.mode === "reviewer";
    const rNew = el("input", { type: "radio", name: "cmp-dest", value: "new" });
    rNew.checked = !CMP.intoCurrent;
    rNew.onchange = () => { CMP.intoCurrent = false; renderCompareBox(); };
    const rCur = el("input", { type: "radio", name: "cmp-dest", value: "cur" });
    rCur.checked = CMP.intoCurrent;
    rCur.onchange = () => { CMP.intoCurrent = true; renderCompareBox(); };

    const brSel = el("select", { "aria-label": "Author branch" },
      ...(refs.branches.length ? refs.branches : [refs.current_branch]).map(b => el("option", { value: b }, b)));
    brSel.value = CMP.authorBranch;
    brSel.onchange = () => { CMP.authorBranch = brSel.value; };
    const revIn = el("input", { type: "text", class: "dlg-input", placeholder: "Collaborator name (optional, defaults to you)", value: CMP.reviewer });
    revIn.oninput = () => { CMP.reviewer = revIn.value; };
    const stmtIn = el("input", { type: "text", class: "dlg-input", placeholder: "Review statement (optional)", value: CMP.statement });
    stmtIn.oninput = () => { CMP.statement = stmtIn.value; };

    const source = el("select", { "aria-label": "Collaborator’s starting version" },
      el("option", { value: "" }, "Unknown · compare directly"), ...refOptions(refs, false));
    source.value = CMP.sourceRef;
    source.onchange = () => { CMP.sourceRef = source.value; };
    const targets = CMP.files.map(x => x.target);
    const problem = targets.includes("") ? "Choose a compatible destination for every file."
      : new Set(targets).size !== targets.length ? "Two files have the same destination. Change one or remove it." : "";
    const feedback = el("div", { class: "dlg-warn", role: "alert" }, problem || CMP.error);
    feedback.hidden = !problem && !CMP.error;
    CMP.error = "";
    const previewBtn = el("button", { class: "primary", onclick: async ev => {
      const btn = ev.currentTarget;
      btn.disabled = true; btn.textContent = "Comparing…";
      const payload = {
        files: CMP.files.map(f => ({ ...f })), into_current: CMP.intoCurrent,
        author_branch: CMP.intoCurrent ? null : CMP.authorBranch, source_ref: CMP.sourceRef || null,
        reviewer: CMP.reviewer.trim() || undefined, statement: CMP.statement.trim() || undefined,
      };
      try {
        const res = await api("/api/compare", { kind: "import", ...payload }, "Building redline preview…");
        if (!btn.isConnected || !comparebox.open) return;
        S.compare = {
          kind: "offline", result: res,
          offlinePayload: Object.keys(res.conflicts).length ? null : { ...payload, rev: res.rev, confirmation: res.confirmation },
        };
        comparebox.close();
        draw();
      } catch (e) { feedback.hidden = false; feedback.textContent = e.message; }
      finally { btn.disabled = false; btn.textContent = "Preview redline"; }
    } }, "Preview redline");
    previewBtn.disabled = !CMP.files.length || !!problem;

    body.replaceChildren(...[
      tabs,
      dz,
      CMP.files.length ? el("section", { class: "dlg-sec" }, el("h3", {}, `Staged files (${CMP.files.length})`), ...fileRows) : null,
      feedback,
      el("section", { class: "dlg-sec" },
        el("h3", {}, "Collaborator’s starting version"), source,
        el("p", { class: "muted small" }, "Choose the version you sent them to preserve your later edits and check for overlapping changes.")),
      el("section", { class: "dlg-sec" },
        el("h3", {}, "Where to import"),
        canIntoCurrent ? el("div", { class: "radio-row" },
          el("label", {}, rNew, "Start a new review round"),
          el("label", {}, rCur, `Import into current open round (${S.st.round.id})`)) : null,
        CMP.intoCurrent
          ? el("div", { class: "muted small" }, "Replaces the selected files in this open round. A copy of each replaced file stays in .scrivmark.")
          : el("div", { class: "dlg-form" },
              el("label", {}, "Base branch"), brSel,
              el("label", {}, "Edited by"), revIn,
              el("label", {}, "Statement"), stmtIn)),
      el("div", { class: "dlg-acts end" },
        el("button", { onclick: () => comparebox.close() }, "Cancel"),
        previewBtn),
    ].filter(Boolean));
    return;
  }

  // Tab 2: Compare two git versions
  const baseSel = el("select", { "aria-label": "Base version" }, ...refOptions(refs, false));
  baseSel.value = CMP.baseRef;
  if (!baseSel.value && baseSel.options.length) { baseSel.selectedIndex = 0; CMP.baseRef = baseSel.value; }
  baseSel.onchange = () => { CMP.baseRef = baseSel.value; };

  const targetSel = el("select", { "aria-label": "Target version" }, ...refOptions(refs, true));
  targetSel.value = CMP.targetRef;
  if (!targetSel.value && targetSel.options.length) { targetSel.selectedIndex = 0; CMP.targetRef = targetSel.value; }
  targetSel.onchange = () => { CMP.targetRef = targetSel.value; };

  body.replaceChildren(
    tabs,
    el("section", { class: "dlg-sec" },
      el("h3", {}, "Compare two manuscript versions (read-only)"),
      el("div", { class: "dlg-form" },
        el("label", {}, "Base (older)"), baseSel,
        el("label", {}, "Target (newer)"), targetSel),
      el("div", { class: "muted small" }, "Shows a full tracked-changes redline between any two branches, tags, commits, or your working tree without changing files.")),
    el("div", { class: "dlg-acts end" },
      el("button", { onclick: () => comparebox.close() }, "Cancel"),
      el("button", { onclick: () => {
        if (targetSel.value === "__WORKTREE__") { notice("Working tree can only be the newer (target) side.", 4000); return; }
        const tmp = CMP.baseRef; CMP.baseRef = CMP.targetRef; CMP.targetRef = tmp; renderCompareBox();
      } }, "Swap ⇄"),
      el("button", { class: "primary", onclick: async ev => {
        const btn = ev.currentTarget, old = btn.textContent;
        btn.disabled = true; btn.textContent = "Comparing…";
        try {
          const res = await api("/api/compare", { kind: "refs", base: baseSel.value, target: targetSel.value }, "Comparing versions…");
          S.compare = { kind: "refs", result: res };
          comparebox.close();
          draw();
        } catch (e) { fail(e); } finally { if (btn.isConnected) { btn.disabled = false; btn.textContent = old; } }
      } }, "Compare versions")));
}

async function doOfflineImport(payload, btn) {
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Importing…"; }
  try {
    const res = await api("/api/compare/import", payload, "Importing offline edits…");
    S.compare = null;
    CMP.files = [];
    if (comparebox.open) comparebox.close();
    $("#comparebar").hidden = true;
    await load(true);
    const where = res.into_current ? `current round ${res.round}` : `new review round ${res.round}`;
    notice(`Imported ${res.files.join(", ")} into ${where}: ${res.changes} live tracked edit${res.changes === 1 ? "" : "s"} ready to review.` + (res.backup ? ` Prior files saved in ${res.backup}.` : ""), 12000);
  } catch (e) {
    fail(e);
  } finally {
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = old; }
  }
}

function drawCompare() {
  if (!S.compare) return;
  syncBodyClasses();
  const res = S.compare.result;
  updateCoverage(res);
  if (S.markup !== "all") { S.markup = "all"; document.body.dataset.markup = "all"; $("#markup").value = "all"; }
  doc.innerHTML = res.html;
  if (res.mapping) {
    const plan = el("section", { class: "import-plan" },
      el("b", {}, `${S.st.project.name} · ${res.into_current ? "current round" : "new round"} from ${res.base_label}`),
      ...res.mapping.map(m => el("div", {}, m.name + " → " + m.target)));
    if (res.source_sha) {
      plan.append(el("div", { class: "muted small" }, "Starting version · " + res.source_sha.slice(0, 8)));
      for (const [label, changes] of [["Collaborator edits", res.offline_changes], ["Subsequent edits", res.author_changes]]) {
        plan.append(el("details", {}, el("summary", {}, `${label} (${changes.length})`),
          ...changes.map(c => el("p", {}, `${c.file}:${c.line} `, el("del", {}, c.base), " → ", el("ins", {}, c.new)))));
      }
    }
    for (const [rel, conflict] of Object.entries(res.conflicts))
      plan.append(el("div", { class: "dlg-warn" }, `Overlapping edits in ${rel}. Import is blocked until you resolve them.`,
        el("pre", {}, conflict)));
    doc.prepend(plan);
  }
  margin.replaceChildren();
  Evidence.decorate();
  closePop();
  tool.hidden = true;
  for (const img of $$("img", doc)) {
    img.classList.add("zoomable");
    img.title = "Click to zoom";
    img.addEventListener("click", e => { e.stopPropagation(); openZoom(img); });
  }
  for (const a of $$('a[href^="#ref-"]', doc)) {
    const ref = document.getElementById(a.getAttribute("href").slice(1));
    if (ref) a.title = ref.textContent.trim().replace(/\s+/g, " ");
  }
  const n = (res.changes || []).length;
  const targetLabel = res.target_label || (res.files || []).join(", ");
  const summary = n
    ? `${n} change${n === 1 ? "" : "s"} in ${(res.files_changed || []).join(", ")}`
    : S.compare.back ? "No rendered changes. See the handover for all paths." : "No differences found";
  const bar = $("#comparebar");
  bar.replaceChildren(
    el("div", { class: "cmp-info" },
      el("span", { class: "badge compare" }, S.compare.kind === "offline" ? "Offline preview" : "Compare"),
      el("span", {}, `${res.base_label} → ${targetLabel}`),
      el("span", { class: "muted" }, `· ${summary}`)),
    el("div", { class: "cmp-acts" },
      S.compare.stale ? el("span", { class: "file-warning" }, "Round changed. Preview again.") :
      S.compare.kind === "offline" && S.compare.offlinePayload
        ? el("button", { class: "primary", onclick: ev => doOfflineImport(S.compare.offlinePayload, ev.currentTarget) },
            S.compare.offlinePayload.into_current ? "Import into current round" : "Import as tracked changes")
        : null,
      el("button", { onclick: () => openCompareBox(S.compare.kind) }, "Change…"),
      el("button", { onclick: () => exitCompare() }, S.compare.back ? "Back to handover" : "Exit compare")));
  bar.hidden = false;
  if (F.open) buildOutline();
}

function exitCompare() {
  if (!S.compare) return;
  const back = S.compare.back;
  S.compare = null;
  $("#comparebar").hidden = true;
  draw();
  if (back && back.key === S.key) {
    restoreScroll(back.keep);
    Exchange.open(S.st, back.turn, back.since, back.index);
  }
}

// ------------------------------------------------------------------ multi-manuscript hub

const HUB = { query: "", editId: false };

$("#hubbtn").onclick = () => {
  if (S.st && (S.st.mode === "home" || S.st.mode === "setup")) {
    if (S.st.mode === "setup") selectProject(null);
    else renderHubHome();
  } else {
    openHubBox();
  }
};

function shortPath(p, home) {
  return home && p && p.startsWith(home) ? "~" + p.slice(home.length) : (p || "");
}

function followJump() {
  const round = jump.get("round"), target = jump.get("item");
  const action = jump.get("jump");
  jump.delete("round");
  if (!S.st.round && action === "retry-close") return openPreflight("close", null, round);
  if (S.st.round?.id !== round) return openRoundBox();
  if (action === "exchange" && ["returned","responded"].includes(S.st.round.status)) return Exchange.open(S.st);
  if (action === "drafts" && S.st.mode === "reviewer") return reviewDrafts(S.st.rev);
  if (action === "conflict") {
    notice("Review the conflicting source before deciding or sending changes.");
    return toggleQueue(true);
  }
  if (action === "recover") return openPreflight(S.st.mode === "author" ? "respond" : "return");
  if (["retry-close", "retry-respond", "retry-return"].includes(action)) return openPreflight(action.slice(6));
  if (action === "return" && S.st.mode === "reviewer") return openPreflight("return");
  if (action || !target) return openRoundBox();
  const entry = items().find(it => (it.change?.key || it.id) === target);
  if (!entry) { toggleQueue(true); return; }
  entry.go();
  if (entry.decidable && entry.node?.dataset.c) openDecision(entry.node);
  else if (!entry.node || entry.done) { Q.done = true; $("#qdone").checked = true; toggleQueue(true); }
}

async function selectProject(path, task = null) {
  try {
    const res = await api("/api/projects/select", { path }, path ? "Opening manuscript…" : "Returning to Manuscripts…");
    const url = new URL(res.url, location.origin);
    if (task) {
      url.searchParams.set("round", task.id);
      if (task.checked_out && task.jump) url.searchParams.set("jump", task.jump);
      else if (task.checked_out && task.targets[0]) url.searchParams.set("item", task.targets[0]);
    }
    saveWork(true);
    location.assign(url);
  } catch (e) { fail(e); }
}

async function openTutorialProject(btn, fresh = false) {
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Opening…"; }
  try {
    const res = await api("/api/projects/tutorial", {fresh}, "Preparing practice tutorial…");
    saveWork(true);
    location.assign(res.url);
  } catch (e) { fail(e); } finally {
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = old; }
  }
}

function inboxRow(project, task) {
  const counts = [];
  const add = (n, label, plural = label + "s") => { if (n) counts.push(`${n} ${n === 1 ? label : plural}`); };
  add(task.pending, task.status === "open" ? "live edit" : "pending decision");
  add(task.threads, "open thread");
  add(task.drafts, "draft");
  const needed = counts.join(" · ");
  counts.length = 0;
  add(task.replies, "reply", "replies");
  add(task.comments, "comment");
  add(task.decisions, "decision");
  add(task.contested, "contested change");
  add(task.resolved, "resolution");
  return el("article", { class: "inbox-row" },
    el("div", {}, el("strong", {}, project.title || project.name),
      project.title !== project.name ? el("span", { class: "muted small" }, " · " + project.name) : null,
      el("div", { class: "small" }, task.role ? `${task.holder} · ${task.role} turn · ${task.id}` : `Closed · ${task.id}`),
      el("div", { class: "muted small" }, task.freshness)),
    el("div", {}, el("div", {}, needed || (task.checked_out ? "No pending items" : "Open to inspect this round")),
      counts.length ? el("div", { class: "muted small" }, "Last exchange · " + counts.join(" · ")) : null),
    el("div", {class:"dlg-acts"},
      el("button", { class: task.mine ? "primary" : "", onclick: () => selectProject(project.path, task) }, task.action),
      task.response && task.jump !== "exchange" ? el("button", {onclick: () =>
        selectProject(project.path, {...task, jump:"exchange"}) }, "Review response") : null));
}

function projectCard(p, home, curPath, inModal = false) {
  const isCur = curPath && p.path === curPath;
  const r = p.active_round;
  const badge = r ? el("span", { class: `pill ${r.status}` }, `${r.status}: ${r.id}`)
    : p.initialized ? el("span", { class: "pill" }, p.branch || "ready")
    : el("span", { class: "pill" }, "not set up");
  const filesTxt = p.files && p.files.length ? p.files.slice(0, 3).join(", ") + (p.files.length > 3 ? ` +${p.files.length - 3}` : "") : "";
  const metaParts = [
    filesTxt || null,
    p.rounds_count ? `${p.rounds_count} round${p.rounds_count === 1 ? "" : "s"}` : null,
    !r && p.branch ? `branch ${p.branch}` : null,
  ].filter(Boolean);
  return el("div", { class: `hub-card${isCur ? " is-cur" : ""}` },
    el("div", { class: "hub-card-top" },
      el("div", { class: "hub-card-title" }, p.title || p.name),
      badge),
    el("div", { class: "hub-card-path", title: p.path }, shortPath(p.path, home)),
    p.problem ? el("div", { class: "file-warning" }, p.problem) : null,
    metaParts.length ? el("div", { class: "hub-card-meta" }, metaParts.join(" · ")) : null,
    el("div", { class: "hub-card-acts" },
      isCur ? el("span", { class: "muted small" }, "Currently open")
        : el("button", { class: p.initialized ? "primary" : "", onclick: () => selectProject(p.path) },
            p.initialized ? "Open" : "Set up & open…"),
      !inModal && p.recent && !isCur ? el("button", { class: "hub-forget", title: "Remove from recent list",
        onclick: async () => { await api("/api/projects/forget", { path: p.path }); renderHubHome(); } }, "×") : null));
}

async function renderHubHome() {
  const host = $("#hubhome");
  let data;
  try { data = await api("/api/projects", undefined, "Scanning manuscripts…"); }
  catch (e) { host.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
  const home = data.home;

  const searchIn = el("input", { type: "search", class: "hub-search", placeholder: "Filter manuscripts by name, path, or branch…", value: HUB.query });
  const idSlot = el("div", {});
  const listsSlot = el("div", { style: "display:flex;flex-direction:column;gap:14px" });

  const paintId = () => {
    const id = data.identity || {};
    if (HUB.editId || !id.configured) {
      const nIn = el("input", { type: "text", class: "dlg-input", placeholder: "Your full name (e.g. Barry W. Brook)", value: id.name || "" });
      const iIn = el("input", { type: "text", class: "dlg-input", placeholder: "Initials (auto if blank)", value: id.initials || "" });
      const sIn = el("input", { type: "text", class: "dlg-input", placeholder: "Default review statement (optional)", value: id.statement || "" });
      idSlot.replaceChildren(el("section", { class: "dlg-sec" },
        el("h3", {}, id.configured ? "Your identity" : "Set your identity (shown on your edits and comments)"),
        el("div", { class: "dlg-form" },
          el("label", {}, "Name"), nIn,
          el("label", {}, "Initials"), iIn,
          el("label", {}, "Statement"), sIn),
        el("div", { class: "dlg-acts" },
          el("button", { class: "primary", onclick: async () => {
            if (!nIn.value.trim()) { notice("Enter your name.", 5000); nIn.focus(); return; }
            try {
              const saved = await api("/api/identity", { name: nIn.value.trim(), initials: iIn.value.trim(), statement: sIn.value.trim() }, "Saving identity…");
              data.identity = saved;
              HUB.editId = false;
              notice(`Saved identity: ${saved.name} (${saved.initials}).`, 5000);
              paintId();
            } catch (e) { fail(e); }
          } }, "Save identity"),
          id.configured ? el("button", { onclick: () => { HUB.editId = false; paintId(); } }, "Cancel") : null)));
    } else {
      idSlot.replaceChildren(el("div", { class: "hub-idbar" },
        el("span", {}, el("b", {}, `${id.name} (${id.initials})`), " · ", el("span", { class: "muted" }, id.statement || "")),
        el("button", { onclick: () => { HUB.editId = true; paintId(); } }, "Edit identity")));
    }
  };

  const paintLists = () => {
    const q = HUB.query.trim().toLowerCase();
    const match = p => !q || (p.title || "").toLowerCase().includes(q) || p.name.toLowerCase().includes(q)
      || p.path.toLowerCase().includes(q) || (p.branch || "").toLowerCase().includes(q);
    const configured = (data.configured || []).filter(match);
    const candidates = (data.candidates || []).filter(match);
    const inbox = configured.flatMap(p => p.inbox.map(task => ({ p, task })));
    const group = (mine, label) => {
      const rows = inbox.filter(r => r.task.mine === mine);
      return rows.length ? el("section", { class: "dlg-sec inbox" },
        el("h3", {}, `${label} (${rows.length})`), ...rows.map(r => inboxRow(r.p, r.task))) : null;
    };
    listsSlot.replaceChildren(...[
      group(true, "Your turn"), group(false, "Other active rounds"),
      el("section", { class: "dlg-sec" },
        el("h3", {}, `Active & recent manuscripts (${configured.length})`),
        configured.length
          ? el("div", { class: "hub-grid" }, ...configured.map(p => projectCard(p, home, data.current)))
          : el("div", { class: "muted" }, "No matching manuscripts. Click Open folder… to pick a git repository, or try the Practice tutorial.")),
      candidates.length ? el("section", { class: "dlg-sec" },
        el("h3", {}, `Other git repositories with manuscripts (${candidates.length})`),
        el("div", { class: "hub-grid" }, ...candidates.map(p => projectCard(p, home, data.current)))) : null,
    ].filter(Boolean));
  };

  searchIn.addEventListener("input", () => { HUB.query = searchIn.value; paintLists(); });

  const rootsIn = el("input", { type: "text", class: "dlg-input", value: (data.roots || []).join(", "), placeholder: "~/work, ~/papers, ~/git" });
  const rootsSec = el("details", { class: "dlg-details" },
    el("summary", {}, `Scanned folders (${(data.roots || []).map(r => shortPath(r, home)).join(", ") || "none"})`),
    el("div", { class: "dlg-row" },
      el("div", { style: "flex: 1 1 260px" }, rootsIn),
      el("button", { onclick: async () => {
        const list = rootsIn.value.split(",").map(x => x.trim()).filter(Boolean);
        try { await api("/api/projects/roots", { roots: list }, "Saving folders…"); renderHubHome(); }
        catch (e) { fail(e); }
      } }, "Save & rescan")));

  paintId();
  paintLists();
  host.replaceChildren(
    el("div", { class: "hub-hero" },
      el("h1", {}, "Manuscripts"),
      el("div", { class: "hub-tools" },
        el("button", { class: "primary", onclick: () => openBrowseBox() }, "Open folder…"),
        el("button", { onclick: ev => openTutorialProject(ev.currentTarget) }, "Practice tutorial"),
        el("button", { onclick: () => renderHubHome() }, "Rescan"))),
    idSlot,
    searchIn,
    listsSlot,
    rootsSec);
}

async function renderHubSetup(project) {
  const host = $("#hubhome");
  host.replaceChildren(el("p", { class: "loading" }, `Scanning ${project.name} for manuscript files…`));
  let info;
  try { info = await api("/api/projects/detect", { path: project.path }, "Detecting manuscript files…"); }
  catch (e) {
    host.replaceChildren(
      el("div", { class: "dlg-sec" },
        el("h3", {}, `Set up ${project.name}`),
        el("div", { class: "dlg-warn" }, e.message),
        el("div", { class: "dlg-acts" }, el("button", { onclick: () => selectProject(null) }, "Back to Manuscripts"))));
    return;
  }
  if ("manifest" in info) {
    const text = el("textarea", { class: "manifest", rows: 16, spellcheck: "false", "aria-label": "Original scrivmark.toml" });
    text.value = info.manifest;
    const error = el("p", { class: "dlg-warn", role: "alert" }, info.error);
    host.replaceChildren(el("h1", {}, `Repair ${project.name} · scrivmark.toml`), error,
      el("p", {}, "Correct the manifest below. Scrivmark validates the changes and saves a local backup of the original."), text,
      el("div", { class: "dlg-acts" }, el("button", { class: "primary", onclick: async () => {
        try {
          const r = await api("/api/projects/init", { manifest: text.value, manifest_rev: info.manifest_rev });
          await load(true);
          notice(`Configuration repaired. Original saved in ${r.backup}.`, 10000);
        } catch (e) { error.textContent = e.message; }
      } }, "Validate, back up and open"), el("button", { onclick: () => selectProject(null) }, "Cancel")));
    return;
  }
  const picked = new Set(info.files || []);
  const allFiles = [...new Set([...(info.files || []), ...(info.candidates || [])])];
  const checks = (rel, selected) => {
    const cb = el("input", { type: "checkbox" });
    cb.checked = selected.has(rel);
    cb.onchange = () => { cb.checked ? selected.add(rel) : selected.delete(rel); checkLayout(); };
    return el("label", {}, cb, rel);
  };
  const bibs = new Set(info.bibliography || []);
  const bibChoices = [...new Set([...bibs, ...(info.bib_candidates || [])])];
  const order = el("div", { class: "setup-files" });
  const layout = el("div", { role: "status" });
  const chosenFiles = () => allFiles.filter(f => picked.has(f));
  let preview = 0;
  async function checkLayout() {
    const current = ++preview, files = chosenFiles();
    layout.replaceChildren();
    if (!info.layout_check || files.length < 2) return;
    try {
      const { note } = await api(info.layout_check, { files, bibliography: [...bibs] }, "Checking reading order…");
      if (current === preview && note) layout.append(el("p", { class: "dlg-warn" }, note));
    } catch (e) {
      if (current === preview) layout.append(el("p", { class: "muted small" }, `Could not check layout. ${e.message}`));
    }
  }
  function arrange() {
    order.replaceChildren(...allFiles.map((rel, i) => {
      const move = (delta, label) => el("button", { "aria-label": `Move ${rel} ${label}`,
        disabled: allFiles[i + delta] ? null : "", onclick: () => {
          [allFiles[i], allFiles[i + delta]] = [allFiles[i + delta], rel];
          arrange();
          order.children[i + delta].querySelector("input").focus();
        } }, delta < 0 ? "↑" : "↓");
      return el("div", { class: "source-row" }, checks(rel, picked), move(-1, "up"), move(1, "down"));
    }));
    checkLayout();
  }
  arrange();
  host.replaceChildren(
    el("div", { class: "hub-hero" },
      el("h1", {}, `Set up scrivmark in ${project.name}`),
      el("button", { onclick: () => selectProject(null) }, "← Back to Manuscripts")),
    el("section", { class: "dlg-sec" },
      el("h3", {}, "Manuscript files (in reading order)"),
      el("div", { class: "muted small" },
        `Path: ${project.path}` + (info.source ? ` · detected from ${info.source}` : "")
        + (info.bibliography && info.bibliography.length ? ` · bibliography: ${info.bibliography.join(", ")}` : "")),
      allFiles.length ? order
        : el("div", { class: "dlg-warn" }, "No Markdown, Quarto or LaTeX files were detected in this repository."),
      el("h3", {}, "Bibliography"),
      bibChoices.length ? el("div", { class: "setup-files" }, ...bibChoices.map(rel => checks(rel, bibs)))
        : el("p", { class: "muted small" }, "No bibliography detected."),
      layout,
      el("div", { class: "dlg-acts" },
        el("button", { class: "primary", onclick: async ev => {
          const chosen = chosenFiles();
          if (!chosen.length) { notice("Select at least one manuscript file.", 5000); return; }
          const btn = ev.currentTarget, old = btn.textContent;
          btn.disabled = true; btn.textContent = "Setting up…";
          try {
            await api("/api/projects/init", { files: chosen, bibliography: [...bibs], manifest_rev: info.manifest_rev }, "Writing scrivmark.toml…");
            await load(true);
            notice(`Set up scrivmark.toml in ${project.name}.`, 6000);
          } catch (e) { fail(e); } finally { if (btn.isConnected) { btn.disabled = false; btn.textContent = old; } }
        } }, "Save scrivmark.toml & open"),
        el("button", { onclick: () => selectProject(null) }, "Cancel"))));
}

async function openHubBox() {
  const body = $("#hubbody");
  body.replaceChildren(el("p", { class: "loading" }, "Loading manuscripts…"));
  if (!hubbox.open) hubbox.showModal();
  let data;
  try { data = await api("/api/projects", undefined, "Loading manuscripts…"); }
  catch (e) { body.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
  const configured = data.configured || [];
  body.replaceChildren(...[
    el("div", { class: "dlg-acts" },
      el("button", { class: "primary", onclick: () => { hubbox.close(); selectProject(null); } }, "All manuscripts (Home)"),
      el("button", { onclick: () => { hubbox.close(); openBrowseBox(); } }, "Open folder…"),
      el("button", { onclick: ev => openTutorialProject(ev.currentTarget) }, "Practice tutorial")),
    el("section", { class: "dlg-sec" },
      el("h3", {}, `Recent & configured (${configured.length})`),
      configured.length
        ? el("div", { class: "hub-grid" }, ...configured.slice(0, 12).map(p => projectCard(p, data.home, data.current, true)))
        : el("div", { class: "muted small" }, "No configured manuscripts yet.")),
  ].filter(Boolean));
}

async function openBrowseBox(dir = null) {
  const body = $("#browsebody");
  body.replaceChildren(el("p", { class: "loading" }, "Loading folders…"));
  if (!browsebox.open) browsebox.showModal();
  let b;
  try {
    const qs = dir ? `?dir=${encodeURIComponent(dir)}` : "";
    b = await api(`/api/projects/browse${qs}`, undefined, "Loading folders…");
  } catch (e) { body.replaceChildren(el("div", { class: "dlg-warn" }, e.message)); return; }
  const pathIn = el("input", { type: "text", class: "dlg-input", value: b.path, "aria-label": "Folder path" });
  const goPath = () => {
    const v = pathIn.value.trim();
    if (v) openBrowseBox(v);
  };
  pathIn.addEventListener("keydown", e => { if (e.key === "Enter") goPath(); });
  const rows = (b.dirs || []).map(d => el("li", {},
    el("button", { class: "b-dir", onclick: () => openBrowseBox(d.path) }, `📁 ${d.name}`),
    d.initialized ? el("span", { class: "pill open" }, "scrivmark")
      : d.is_git ? el("span", { class: "pill" }, "git") : null,
    d.is_git ? el("button", { class: d.initialized ? "primary small" : "small", onclick: () => selectProject(d.path) },
      d.initialized ? "Open" : "Set up") : null));
  body.replaceChildren(...[
    el("div", { class: "dlg-row" },
      b.parent ? el("button", { onclick: () => openBrowseBox(b.parent) }, "↑ Up") : null,
      el("div", { style: "flex: 1 1 220px" }, pathIn),
      el("button", { onclick: goPath }, "Go"),
      b.is_git ? el("button", { class: "primary", onclick: () => selectProject(b.path) }, b.initialized ? "Open this repo" : "Set up this repo") : null),
    rows.length ? el("ul", { class: "browse-list" }, ...rows)
      : el("div", { class: "muted small" }, "No subfolders here."),
  ].filter(Boolean));
}

// ------------------------------------------------------------------ reading tab

function moreTools(open) {
  $("#bar").classList.toggle("more-open", open);
  $("#morebtn").setAttribute("aria-expanded", String(open));
}
$("#morebtn").onclick = () => moreTools(!$("#bar").classList.contains("more-open"));
document.addEventListener("click", e => {
  if (!e.target.closest("#morebtn, #markup")) moreTools(false);
});
$("#markup").addEventListener("change", () => moreTools(false));
addEventListener("pagehide", () => saveWork(true));
let link;
try { link = new BroadcastChannel("scrivmark-follow:" + projectBase); } catch { /* private browsing */ }
let followTimer = null;

function tell(kind, block) {
  const [line] = block.dataset.lines.split("-").map(Number);
  if (!historical()) link?.postMessage({ scope: S.st?.reading_scope, from: "review", kind, file: block.dataset.file, line, top: block.getBoundingClientRect().top });
}

addEventListener("scroll", () => {
  clearTimeout(followTimer);
  followTimer = setTimeout(() => {
    const b = $$(".scrv-b", doc).find(x => x.getBoundingClientRect().bottom > 60);
    if (b && b.dataset.lines) tell("scroll", b);
  }, 120);
}, { passive: true });

if (link) link.onmessage = e => {
  const m = e.data;
  if (!m || m.scope !== S.st?.reading_scope || m.from !== "read" || historical()) return;
  const b = findBlock(m.file, m.line);
  if (!b) return;
  b.scrollIntoView({ block: "center", behavior: "smooth" });
  b.classList.add("followed");
  setTimeout(() => b.classList.remove("followed"), 1200);
};

document.addEventListener("keydown", e => {
  if ($("dialog[open]")) return;
  if (S.editing || !pop.hidden || e.target.closest("textarea, input, select, [contenteditable]") || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "Escape" && !tool.hidden) {
    tool.hidden = true;
    getSelection().removeAllRanges();
    focusBlock(S.sel?.block);
    return;
  }
  if ((e.key === "Tab" || (e.shiftKey && e.key === "F10")) && !tool.contains(e.target)
      && S.st && currentSelection()) {
    e.preventDefault();
    onSelection();
    $("button:not([hidden])", tool)?.focus();
    return;
  }
  if (e.key === "m" && S.st && S.st.hub) { openHubBox(); return; }
  if (S.st && (S.st.mode === "home" || S.st.mode === "setup")) return;
  if (e.key === "j") step(1);
  if (e.key === "k") step(-1);
  if (e.key === "?") $("#helpbox").showModal();
  if (e.key === "q") toggleQueue();
  if (e.key === "o") toggleOutline();
  if (e.key === "r") openRoundBox();
  if (e.key === "c") openCompareBox();
  if (e.key === "Escape") {
    moreTools(false);
    if (F.open) toggleOutline(false);
    else if (Q.open) toggleQueue(false);
    else if (!$("#evidence").hidden) Evidence.close();
    else if (S.compare) exitCompare();
  }
});
addEventListener("resize", () => S.st && layoutMargin());

// ------------------------------------------------------------------ live updates

const es = ScrivmarkReading.connect(projectBase, load);
load(true);
