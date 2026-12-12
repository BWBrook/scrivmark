"use strict";

const Exchange = (() => {
  const box = document.getElementById("exchangebox");
  const body = box.querySelector(".ex-body");
  const title = box.querySelector("h2");
  let ticket = 0, data = null, selected = 0, clean = false, query = "";
  let rows = [], all = false, folded = [], openedAt = "";
  const changes = () => rows;
  const live = () => !readonly() && !data.preview && !data.saved && !$("#preflightbox").open &&
    data.to.turn === data.turns && data.from.turn === data.turns - 1 && openedAt === S.st.rev;
  const foldedOutcome = c => c.decision === "accepted" && ["exact","unchanged_passage"].includes(c.outcome);

  // Local reading progress is keyed by actor, project and round. The handover
  // and item fingerprint are checked again before any previous Seen is shown.
  let progress = null;
  function readingProgress(st, current) {
    const {get, set, fingerprint} = ScrivmarkReading;
    const family = st.reading_scope.split(":")[0];
    const key = "scrivmark-checks:" + family, lastKey = "scrivmark-current:" + family;
    const scope = fingerprint(family + current.key + "/" + current.from.turn + "/" + current.to.turn);
    const turn = current.to.turn, since = current.from.turn;
    const load = () => {
      const saved = get(key);
      return saved?.marks && Array.isArray(saved.marks) ? saved : {marks:[]};
    };
    const evidence = new Map(current.files.map(f => [f.file,f]));
    const notes = new Map([...current.decisions,...current.threads].map(d => [d.id,d]));
    const latest = current.turns === current.to.turn;
    const liveNotes = new Map([...st.changes,...st.threads].map(d =>
      [d.id, [d.state,d.because,d.status,d.messages,d.links,d.contested]]));
    const hashes = new Map();
    const recent = new Map(), earlier = new Map();
    function index(saved) {
      recent.clear(); earlier.clear();
      for (const mark of saved.marks) {
        if (mark.scope === scope) recent.set(mark.id,mark);
        if (mark.seen && !earlier.has(mark.label)) earlier.set(mark.label,mark);
      }
    }
    index(load());
    function identity(item) {
      if (hashes.has(item.id)) return hashes.get(item.id);
      const related = [...item.decisions, ...item.threads];
      const label = item.kind === "answer" ? item.answer.id :
        item.kind === "file" ? ["file",item.file] :
        related.length ? related : [item.file, item.prefix, item.suffix];
      const info = {id:item.id, label:fingerprint(JSON.stringify(label)),
        stamp:fingerprint(JSON.stringify([item,related.map(id => notes.get(id)),
          item.kind === "file" ? evidence.get(item.file) : null,
          latest ? related.map(id => liveNotes.get(id)) : null]))};
      hashes.set(item.id, info);
      return info;
    }
    function state(item) {
      const info = identity(item);
      const mark = recent.get(item.id), prior = earlier.get(info.label);
      return {seen:!!mark?.seen && mark.stamp === info.stamp, flag:!!mark?.flag,
        changed:prior && prior.turn <= turn && prior.stamp !== info.stamp};
    }
    function remember(item, field) {
      if (!item) return;
      set(lastKey,{id:item.id, scope, all});
      if (!field) return;
      const data = load(), info = identity(item);
      index(data);
      const matching = x => x.id === item.id && x.scope === scope;
      const flags = state(item);
      const mark = {...info, scope, turn, since, seen:flags.seen, flag:flags.flag};
      if (field) mark[field] = !mark[field];
      data.marks = data.marks.filter(x => !matching(x));
      if (mark.seen || mark.flag) data.marks.unshift(mark);
      data.marks = data.marks.filter(x => x.flag).slice(0,1000)
        .concat(data.marks.filter(x => !x.flag).slice(0,2000));
      index(data);
      set(key, data);
    }
    function resume() {
      const last = get(lastKey);
      return last?.scope === scope ? last : null;
    }
    function actions(item) {
      const flags = state(item);
      const action = (field, label) => el("button", {class:"ex-" + field,
        "aria-pressed":String(flags[field]), onclick:() => {
          remember(item,field); drawPanel(); body.querySelector(".ex-" + field)?.focus({preventScroll:true});
        }}, label);
      return el("div", {class:"ex-tools ex-progress"},
        action("seen",flags.seen ? "Seen" : "Mark seen"),
        action("flag",flags.flag ? "Remove flag" : "Flag for later"),
        el("span",{class:"muted small"}, !flags.seen && flags.changed ?
          "Changed since you read it. Check the wording, discussion and evidence." : ScrivmarkReading.blocked ? "Storage blocked · kept only in this tab" : "Private to this browser"));
    }
    function list() {
      const flags = load().marks.filter(x => x.flag);
      if (!flags.length) return null;
      return el("details",{class:"ex-fold"}, el("summary",{}, "Flagged for later (" + flags.length + ")"),
        ...flags.map((f,i) => {
          const j = rows.findIndex(x => x.id === f.id);
          const label = j >= 0 ? locationOf(rows[j]) : version(f.turn) + " · flag " + (i+1);
          return el("button",{onclick:() => open(S.st,f.turn,f.since,f.id)}, label);
        }));
    }
    return {state, remember, actions, list, resume};
  }

  function prepare() {
    const rank = new Map(data.order.map((f, i) => [f,i]));
    const linked = new Set(data.items.flatMap(x => [...x.decisions, ...x.threads]));
    rows = [...data.items];
    folded = [];
    for (const c of data.decisions) {
      if (linked.has(c.id)) continue;
      if (foldedOutcome(c) && c.new) folded.push(c);
      if (!all && (!c.new || foldedOutcome(c))) continue;
      rows.push({ kind:"decision", file:c.file, id:c.item_id, line:c.line, new_range:c.new_range,
        before:c.original, after:c.proposed, decisions:[c.id], threads:[] });
    }
    for (const t of data.threads) {
      if (linked.has(t.id) || (!all && !t.new)) continue;
      rows.push({kind:"discussion", file:t.file, id:t.item_id, line:t.line, new_range:t.new_range,
        label:short(t.messages.at(-1)?.body || t.quote), threads:[t.id], decisions:[]});
    }
    for (const a of data.answers) {
      if (all || a.new) rows.push({kind:"answer", file:a.file, id:a.item_id, label:short(a.question),
        answer:a, decisions:[], threads:[]});
    }
    const order = x => rank.get(x.file) ?? Infinity;
    if (all) rows.sort((a,b) => order(a)-order(b) || (a.line ?? Infinity) - (b.line ?? Infinity)
      || (a.new_range?.[0] ?? Infinity) - (b.new_range?.[0] ?? Infinity));
  }

  function reveal(id) {
    all = true; prepare();
    selected = Math.max(0, rows.findIndex(x => x.id === id));
    drawPanel();
    const nav = body.querySelector(".ex-list");
    if (nav.scrollHeight > nav.clientHeight) nav.querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
  }

  function foldSummary() {
    if (!folded.length || all) return null;
    const groups = new Map();
    for (const c of folded) {
      const k = c.because ? byline(c.by, c.agent) + " · " + c.because : "";
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(c);
    }
    const jump = c => el("button", {onclick:() => reveal(c.item_id)}, c.id + " · " + (short(c.proposed, 32) || "Deletion"));
    return el("details", {class:"ex-fold"}, el("summary", {}, "Accepted as written (" + folded.length + ")"),
      ...Array.from(groups, ([why, group]) => el("div", {}, why ? el("p", {}, why, group.length > 1 ? " × " + group.length : "") : null,
        ...group.map(jump))));
  }

  function discuss(t) {
    box.close();
    if (Q.open) toggleQueue(false);
    F.resolved = true;
    $("#f-resolved").checked = true;
    syncBodyClasses();
    setActive(t.id);
    const card = $(".card[data-t='" + CSS.escape(t.id) + "']", margin);
    card?.scrollIntoView({block:"center"});
    card?.querySelector("button")?.focus({preventScroll:true});
  }

  function contest(c) {
    box.close();
    Q.kind = "change";
    Q.contest = { id:c.id, text:"" };
    toggleQueue(true);
    $("#qlist .contesting")?.scrollIntoView({block:"center"});
  }

  function decision(c) {
    const labels = {different:"Wording differs", ambiguous:"Could not locate a unique passage",
      gone:"Could not locate", shifted:"Surrounding text changed", unchanged_passage:"Unchanged passage"};
    const what = c.decision === "pending" && c.contested?.length ? "Contested" :
      c.decision[0].toUpperCase() + c.decision.slice(1);
    const same = S.st?.changes?.some(x => x.id === c.id && x.state === c.decision);
    return el("div", {class:"ex-note"}, el("div", {class:"ex-tools"},
      el("strong", {}, c.id + " · " + what + (c.by ? " by " + byline(c.by,c.agent) : "")),
      labels[c.outcome] ? el("strong", {class:"ex-outcome"}, labels[c.outcome]) : null),
      c.type === "file" ? el("p",{},c.proposed) :
        el("dl", {}, el("dt", {}, "Original"), el("dd", {}, c.original || "No text"),
          el("dt",{}, "Proposed"), el("dd", {}, c.proposed || "Deleted"),
          c.received != null ? [el("dt", {}, data.preview ? "Preview" : "Received"),
            el("dd", {}, c.received || "Deleted")] : null),
      c.because ? el("p", {}, c.because) : null,
      ...(c.invalidated || []).map(k => el("p", {}, "Bringing in " + k.integrated.slice(0,8) +
        " invalidated an earlier " + (k.was.decision === "accepted" ? "acceptance" : "decision") +
        (k.was.because ? " · " + k.was.because : ""))),
      ...(c.contested || []).map(k => el("p", {}, byline(k.by,k.agent) + " contested " + k.was.decision +
        (k.was.because ? " (“" + k.was.because + "”)" : "") + " · " + k.because)),
      live() && same && S.st.mode === "signoff" && ["accepted","rejected"].includes(c.decision)
        ? el("button", {onclick:() => contest(c)}, "Contest decision…") : null);
  }

  function discussion(t) {
    const current = S.st?.threads?.find(x => x.id === t.id);
    return el("div", {class:"ex-note"},
      el("strong", {}, "Discussion · " + t.status + (t.placement === "unplaced" ? " · Could not locate" : "")),
      el("p", {class:"muted"}, "“", t.quote, "”", t.received != null && t.received !== t.quote ?
        " → " + (t.received || "Deleted") : ""),
      ...t.messages.map(m => el("p", {}, m.new ? newTag() : null, el("strong", {}, byline(m.by,m.agent)), " · ", m.body)),
      t.carried_from ? el("p", {class:"muted small"}, "Carried from " + t.carried_from.round + " · " + t.carried_from.thread) : null,
      ...Evidence.linked(t, data.to.commit, true, data.preview ? {} :
        {round:data.round, saved:true, archive:!!data.archive, turn:data.to.turn}),
      live() && current ? el("button", {onclick:() => discuss(t)}, "Open discussion") : null);
  }

  async function question(item, container) {
    const draft = "response:" + item.id;
    const q = el("textarea", {placeholder:"Ask about this passage…", "aria-label":"Question for the other side"});
    q.value = S.compose[draft]?.text || "";
    const remember = () => {
      if (q.value) S.compose[draft] = {text:q.value};
      else delete S.compose[draft];
      saveWork(true, "compose|" + draft);
    };
    q.oninput = remember;
    const status = el("p", {class:"muted small", role:"status"}, "Checking the current passage…");
    const form = el("div", {class:"ex-note"}, status);
    container.replaceChildren(form);
    try {
      const target = await api("/api/exchange?" + query + "&placement=" + item.id);
      if (!form.isConnected) return;
      if (target.rev !== openedAt) throw new Error("The round changed. Reopen this response to check the current text.");
      const send = el("button", {class:"primary", onclick:async () => {
        if (!q.value.trim() || send.disabled) { q.focus(); return; }
        send.disabled = true;
        try {
          const t = await api("/api/comment", {exchange:item.id, rev:target.rev, body:q.value});
          q.value = ""; remember(); box.close();
          await load(true);
          setActive(t.id);
          notice("Comment added. The decision is unchanged.", 4500);
        } catch(e) {
          status.textContent = e.message + " Your unsent question is kept.";
          send.disabled = false;
        }
      }}, "Add comment");
      status.textContent = "Current paper · " + target.file + " · line " + target.line;
      form.append(el("p", {}, target.prefix, el("mark", {}, target.quote), target.suffix), q,
        el("div", {class:"ex-tools"}, send, el("button", {onclick:() => {
          q.value = ""; remember(); container.replaceChildren();
        }}, "Discard")));
      q.focus();
    } catch(e) {
      status.textContent = e.message;
      if (q.value) form.append(q);
      form.append(el("button", {onclick:() => {
        box.close();
        if (Q.open) toggleQueue(false);
        findBlock(item.file,item.line)?.scrollIntoView({block:"center"});
      }}, "Select text manually"));
    }
  }
  const count = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;

  function label(st) {
    if (st.mode === "signoff") return "Since you returned it";
    if (st.mode === "author") return st.round.handovers?.length > 1 ? "Latest return" : "Review changes";
    return "Last handover";
  }

  function button(st) {
    return el("button", { class: "ex-open", onclick: () => open(st), "aria-haspopup": "dialog" }, label(st));
  }

  function summary(d) {
    const c = d.counts;
    return [count(c.passages, "changed passage"), count(c.manuscript_files, "manuscript file"),
      c.other_files ? count(c.other_files, "other file") : null,
      c.reasons ? count(c.reasons,"reason") : null, c.discussions ? count(c.discussions,"discussion") : null,
      c.answers ? count(c.answers, "answer") : null, c.evidence ? count(c.evidence, "evidence update") : null].filter(Boolean).join(" · ");
  }

  async function open(st, turn = null, since = null, index = null) {
    if (st !== S.st || S.editing || historical()) return notice("Finish editing and return to live review first.", 5000);
    const my = ++ticket;
    data = null;
    title.textContent = label(st);
    body.replaceChildren(el("p", { class: "ex-pad" }, "Comparing saved versions…"));
    if (!box.open) box.showModal();
    const q = new URLSearchParams({ round: st.round.id });
    if (turn != null) q.set("turn", turn);
    if (since != null) q.set("since", since);
    try {
      const result = await api("/api/exchange?" + q, undefined, "Comparing handovers…");
      if (ticket !== my || !box.open) return;
      if (st !== S.st) throw new Error("The round changed. Open the response again.");
      data = result;
      openedAt = st.rev;
      progress = st.mode !== "closed" && !$("#preflightbox").open ? readingProgress(st,result) : null;
      const resume = index == null && turn == null && progress?.resume();
      all = !!resume?.all; prepare();
      query = new URLSearchParams({ round: result.round, turn: result.to.turn, since: result.from.turn });
      const goal = resume?.id || (typeof index === "string" ? index : null);
      if (goal && !rows.some(x => x.id === goal)) { all = true; prepare(); }
      selected = goal ? Math.max(0,rows.findIndex(x => x.id === goal)) : index != null && index < rows.length ? index : 0;
      clean = false;
      drawPanel();
    } catch (e) {
      if (my === ticket) body.replaceChildren(el("p", { class: "ex-pad dlg-warn", role: "alert" }, e.message));
    }
  }

  async function saved(params) {
    const my = ++ticket;
    data = null; progress = null;
    title.textContent = "Saved handover";
    body.replaceChildren(el("p", {class:"ex-pad"}, "Reading the saved versions…"));
    if (!box.open) box.showModal();
    try {
      const qs = new URLSearchParams(params);
      const result = await api("/api/exchange?" + qs, undefined, "Reading saved versions…");
      if (my !== ticket || !box.open) return;
      data = {...result, saved:true, archive:!!params.archive,
              title:(result.title || "Handover " + result.to.turn) + " · " + result.round};
      query = qs; all = false; clean = false; selected = 0; prepare();
      drawPanel();
    } catch(e) {
      if (my === ticket) body.replaceChildren(el("p", {class:"ex-pad dlg-warn", role:"alert"}, e.message));
    }
  }

  async function preview(qs, pf, option) {
    const my = ++ticket;
    data = null;
    title.textContent = option.label;
    body.replaceChildren(el("p", {class:"ex-pad"}, "Checking the proposed files…"));
    box.showModal();
    const q = new URLSearchParams(qs);
    q.set("preview", option.scope);
    q.set("confirmation", pf.confirmation);
    try {
      const result = await api("/api/preflight?" + q, undefined, "Preparing preview…");
      if (my !== ticket || !box.open) return;
      data = result;
      query = q; progress = null;
      all = false; clean = false; selected = 0; prepare();
      drawPanel();
      if (result.scope === "reconcile") {
        const save = el("button", {onclick:async () => {
          save.disabled = true;
          try {
            const done = await api("/api/round/reconcile", {rev:pf.rev, round:qs.get("round"),
              push:qs.get("push") === "1", force:qs.get("force") === "1", confirmation:result.confirmation});
            note.textContent = done.message;
          } catch(e) { note.textContent = e.message; }
        }}, "Create local branch");
        const note = el("div", {class:"ex-pad", role:"status"}, "Prepare " + result.branch +
          " for review. Both branches and the current checkout stay unchanged. Nothing is pushed. ",save);
        body.prepend(note);
      }
    } catch(e) {
      if (my === ticket) body.replaceChildren(el("p", {class:"ex-pad dlg-warn", role:"alert"}, e.message),
        el("button", {onclick:() => { box.close(); preflightbox.refresh?.(); }}, "Refresh preview"));
    }
  }

  function version(n) {
    return !n ? "Base" : (n % 2 ? "Return " : "Response ") + Math.ceil(n / 2);
  }

  async function wholePaper() {
    const viewed = data, st = S.st, item = changes()[selected], keep = scrollAnchor();
    try {
      const res = await api("/api/compare", {kind:"refs", base:viewed.from.commit, target:viewed.to.commit},
        "Rendering the whole paper…");
      if (data !== viewed || S.st !== st || !box.open) return;
      const back = { turn:viewed.to.turn, since:viewed.from.turn, index:selected, keep, key:S.key };
      S.compare = {kind:"refs", result:res, back};
      box.close();
      if (Q.open) toggleQueue(false);
      draw();
      const b = item && findBlock(item.file, item.line);
      if (b) b.scrollIntoView({block:"center"});
      else scrollTo(0,0);
    } catch (e) {
      if (viewed === data) body.prepend(el("p", {class:"dlg-warn"}, e.message));
    }
  }

  function toolbar() {
    if (data.preview || data.closure || data.saved) {
      return el("div", {class:"ex-tools"},
        el("strong", {}, data.preview ? "Preview" : data.closure?.label || "Saved · read only"),
        el("span", {class:"muted small"}, data.from.commit.slice(0,8) + " → " +
          (data.to.tree ? "proposed tree " : "") + data.to.commit.slice(0,8)),
        el("span", {class:"muted small"},summary(data)),
        data.decisions.length || data.threads.length || data.answers.length ?
          el("button", {onclick:() => { all = !all; selected = 0; prepare(); drawPanel(); }},
            all ? "Changes only" : "All changes") : null);
    }
    const start = data.from.turn, end = data.to.turn;
    const from = el("select", { "aria-label": "Compare from handover", onchange: () => open(S.st, end, +from.value) },
      ...Array.from({length:end}, (_, i) => el("option", { value:i }, version(i))));
    const to = el("select", { "aria-label": "Compare to handover", onchange: () => open(S.st, +to.value) },
      ...Array.from({length:data.turns}, (_, i) => el("option", { value:i+1 }, version(i+1))));
    from.value = start; to.value = end;
    return el("div", { class:"ex-tools" }, from, " → ", to,
      el("span", { class:"muted small" }, data.from.commit.slice(0,8) + " → " + data.to.commit.slice(0,8)),
      el("span", { class:"muted small" }, summary(data)),
      data.decisions.length || data.threads.length || data.answers.length ?
        el("button", {"aria-pressed":String(all), onclick:() => {
          const old = changes()[selected]?.id;
          all = !all; prepare(); selected = Math.max(0, rows.findIndex(x => x.id === old)); drawPanel();
        }}, all ? "This exchange only" : "All changes") : null,
      !$("#preflightbox").open ? el("button", {onclick:wholePaper}, "Whole paper") : null);
  }

  function drawPanel() {
    const list = changes();
    title.textContent = data.title || (data.to.turn === data.turns && data.from.turn === data.turns - 1
      ? label(S.st) : "Compare handovers");
    box.querySelector("[data-close]").textContent = data.saved ? "Back to record" : $("#preflightbox").open ? "Back to checks" : "Back to review";
    const nav = el("nav", { class:"ex-list", "aria-label":"Changed passages and files" });
    list.forEach((item,i) => {
      const change = item.label || (item.kind === "file" ? item.file : short(item.before,42) + " → " + short(item.after,42));
      const read = progress?.state(item);
      const tag = item.restoration ? "Restored" : item.kind === "discussion" ? "Discussion" : item.kind === "decision"
        ? "Proposal" : item.kind === "answer" ? "Answer" : item.threads.length ? "With discussion" : "";
      nav.append(el("button", { "data-index":i, "aria-current":String(selected === i),
        onclick: () => choose(i) }, el("span", {class:"muted small"}, locationOf(item) + (read?.flag ? " · Flagged" : "") + (read?.seen ? " · Seen" : "")), change, tag ? el("span",{class:"muted small"},tag) : null));
    });
    const flags = progress?.list();
    if (flags) nav.prepend(flags);
    const fold = foldSummary();
    if (fold) nav.append(fold);
    const detail = el("section", {class:"ex-detail", "aria-label":"Selected change"});
    body.replaceChildren(toolbar(), ...data.coverage.issues.map(s => el("div", {class:"dlg-warn"}, s)),
      el("div", {class:"ex-split"}, detail, nav));
    if (list.length) showItem();
    else detail.append(el("p", {}, data.coverage.issues.length ? "No changed paths found. Check the limitations above." :
      "No manuscript or other file changes between these versions."), ...(folded.length ?
        [el("p", {}, count(folded.length, "proposal") + " accepted as written. Expand the list to read the reasons.")] : []));
  }

  function locationOf(item) {
    return item.kind === "file" ? data.files.find(f => f.file === item.file).kind : item.file + (item.line ? " · line " + item.line : " · unplaced");
  }

  function choose(i) {
    if (!data || !changes().length) return;
    selected = (i + changes().length) % changes().length;
    for (const b of body.querySelectorAll("[data-index]")) b.setAttribute("aria-current", String(+b.dataset.index === selected));
    showItem();
    const here = body.querySelector('[aria-current="true"]');
    if (here && here.parentNode.scrollHeight > here.parentNode.clientHeight) here.scrollIntoView({block:"nearest"});
  }

  function showItem() {
    const item = changes()[selected], path = data.files.find(f => f.file === item.file);
    const detail = body.querySelector(".ex-detail");
    const previous = el("button", {onclick:() => choose(selected-1)}, "Previous");
    const next = el("button", {onclick:() => choose(selected+1)}, "Next");
    const focus = document.activeElement;
    const line = el("div", {class:"ex-tools"},
      changes().length > 1 ? previous : null,
      el("span", {"aria-live":"polite"}, (selected+1) + " of " + changes().length + " · " + locationOf(item)),
      changes().length > 1 ? next : null);
    detail.replaceChildren(line);
    if (progress) {
      progress.remember(item);
      detail.append(progress.actions(item));
    }
    if (focus?.textContent === "Next") next.focus();
    if (focus?.textContent === "Previous") previous.focus();
    if (item.kind === "file") {
      detail.append(el("h3", {}, path.file),
        el("p", {}, path.extra || ({M:"Changed", A:"Added", D:"Deleted", T:"File type changed"}[path.status] || path.status)),
        el("p", {class:"muted small"}, [path.old_mode, path.before_id?.slice(0,12)].join(" ") + " → " +
          [path.mode, path.after_id?.slice(0,12)].join(" ")));
      if (!path.source) detail.append(el("p", {}, path.issue || "File metadata only. Inspect the content separately."));
    } else if (item.kind === "answer") {
      detail.append(el("p", {class:"ex-passage"}, item.answer.quote),
        el("strong", {}, item.answer.question), el("p", {}, item.answer.answer),
        el("p", {class:"muted"}, item.answer.by ? "Answered by " + item.answer.by : "Answered Ask"));
    } else if (item.kind === "decision" || item.kind === "discussion") {
      if (item.kind === "decision" && item.line) {
        const c = data.decisions.find(x => x.id === item.decisions[0]);
        detail.append(el("p", {class:"ex-passage"}, c.prefix, el("mark", {}, c.received), c.suffix));
      }
    } else {
      const toggle = el("button", {class:"small", onclick:() => {
        clean = !clean; showItem(); body.querySelector(".ex-detail .ex-toggle")?.focus();
      }}, clean ? "Show changes" : "Show clean text");
      toggle.classList.add("ex-toggle");
      line.append(toggle);
      if (item.kind === "possible_move") detail.append(el("p", {class:"dlg-warn"},
        "Repeated passage. A move or a rewrite could explain this change. Check both sites in the source."));
      if (item.kind === "move") detail.append(el("p", {class:"muted"}, "Moved from line " + item.old_line));
      detail.append(el("p", {class:"ex-passage"}, item.prefix.replace(/\n/g, " "),
        clean ? item.after : [item.before ? el("del", {"aria-label":"Before: " + item.before}, item.before) : null,
          item.after ? el("ins", {"aria-label":"After: " + item.after}, item.after) : null], item.suffix.replace(/\n/g, " ")));
    }
    for (const id of item.decisions) detail.append(decision(data.decisions.find(c => c.id === id)));
    for (const id of item.threads) detail.append(discussion(data.threads.find(t => t.id === id)));
    if (live() && item.new_range && !["possible_move","discussion"].includes(item.kind)) {
      const container = el("div");
      detail.append(el("button", {onclick:() => question(item, container)},
        S.compose["response:" + item.id] ? "Finish question" : "Ask about this"), container);
    }
    detail.append(Evidence.exchange(item, path, data));
    if (!data.preview && !data.closure && !data.saved) {
      const command = "scrivmark exchange --turn " + data.to.turn + " --since " + data.from.turn + " --item " + item.id + " --json";
      const copy = el("button", {class:"small", title:"Copy only the command. Run it in this project.", onclick:async () => {
        try {
          await navigator.clipboard.writeText(command);
          copy.textContent = "Command copied";
        } catch {
          const fallback = el("input", {class:"ev-command", "aria-label":"Agent command", readonly:"", value:command});
          copy.replaceWith(fallback); fallback.select();
        }
      }}, "Copy agent command");
      detail.querySelector(".ev-exchange .ex-tools").append(copy);
    }
    if (path?.source) {
      const source = el("details", {class:"ex-source"}, el("summary", {}, "Source changes in " + path.file));
      source.ontoggle = async () => {
        if (!source.open || source.childElementCount > 1) return;
        const pre = el("pre", {}, "Loading source…");
        source.append(pre);
        try { pre.textContent = (await api((data.preview ? "/api/preflight?" : "/api/exchange?") + query + "&source=" +
              data.items.find(x => x.file === item.file).id)).diff; }
        catch (e) { pre.textContent = e.message; }
      };
      detail.append(source);
    }
    detail.scrollTop = 0;
    if (box.scrollTop > 0) box.scrollTop = 0;
  }

  box.addEventListener("keydown", e => {
    if (e.target.closest("textarea,input,select") || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.key === "j" || e.key === "k") { e.preventDefault(); choose(selected + (e.key === "j" ? 1 : -1)); }
  });
  box.addEventListener("close", () => { ticket++; data = null; progress = null; body.replaceChildren(); });
  return { button, open, saved, preview, summary, close: () => { if (box.open) box.close(); } };
})();
