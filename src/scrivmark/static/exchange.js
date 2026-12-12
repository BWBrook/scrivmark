"use strict";

const Exchange = (() => {
  const box = document.getElementById("exchangebox");
  const body = box.querySelector(".ex-body");
  const title = box.querySelector("h2");
  let ticket = 0, data = null, selected = 0, clean = false, query = "";
  const changes = () => data.items;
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
      c.other_files ? count(c.other_files, "other file") : null].filter(Boolean).join(" · ");
  }

  async function open(st, turn = null, since = null, index = 0) {
    if (st !== S.st || S.editing || historical()) return notice("Finish editing and return to live review first.", 5000);
    const my = ++ticket;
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
      query = new URLSearchParams({ round: result.round, turn: result.to.turn, since: result.from.turn });
      selected = index < changes().length ? index : 0; clean = false;
      drawPanel();
    } catch (e) {
      if (my === ticket) body.replaceChildren(el("p", { class: "ex-pad dlg-warn", role: "alert" }, e.message));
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
    const start = data.from.turn, end = data.to.turn;
    const from = el("select", { "aria-label": "Compare from handover", onchange: () => open(S.st, end, +from.value) },
      ...Array.from({length:end}, (_, i) => el("option", { value:i }, version(i))));
    const to = el("select", { "aria-label": "Compare to handover", onchange: () => open(S.st, +to.value) },
      ...Array.from({length:data.turns}, (_, i) => el("option", { value:i+1 }, version(i+1))));
    from.value = start; to.value = end;
    return el("div", { class:"ex-tools" }, from, " → ", to,
      el("span", { class:"muted small" }, data.from.commit.slice(0,8) + " → " + data.to.commit.slice(0,8)),
      el("span", { class:"muted small" }, summary(data)),
      !$("#preflightbox").open ? el("button", {onclick:wholePaper}, "Whole paper") : null);
  }

  function drawPanel() {
    const list = changes();
    title.textContent = data.to.turn === data.turns && data.from.turn === data.turns - 1
      ? label(S.st) : "Compare handovers";
    const nav = el("nav", { class:"ex-list", "aria-label":"Changed passages and files" });
    list.forEach((item,i) => {
      const change = item.kind === "file" ? item.file : short(item.before,42) + " → " + short(item.after,42);
      nav.append(el("button", { "data-index":i, "aria-current":String(selected === i),
        onclick: () => choose(i) }, el("span", {class:"muted small"}, locationOf(item)), change));
    });
    const detail = el("section", {class:"ex-detail", "aria-label":"Selected change"});
    body.replaceChildren(toolbar(), ...data.coverage.issues.map(s => el("div", {class:"dlg-warn"}, s)),
      el("div", {class:"ex-split"}, detail, nav));
    if (list.length) showItem();
    else detail.append(el("p", {}, "No manuscript or other file changes between these handovers. See Items for the discussion."));
  }

  function locationOf(item) {
    return item.kind === "file" ? data.files.find(f => f.file === item.file).kind : item.file + " · line " + item.line;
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
    if (focus?.textContent === "Next") next.focus();
    if (focus?.textContent === "Previous") previous.focus();
    if (item.kind === "file") {
      detail.append(el("h3", {}, path.file),
        el("p", {}, path.extra || ({M:"Changed", A:"Added", D:"Deleted", T:"File type changed"}[path.status] || path.status)),
        el("p", {class:"muted small"}, [path.old_mode, path.before_id?.slice(0,12)].join(" ") + " → " +
          [path.mode, path.after_id?.slice(0,12)].join(" ")));
      if (!path.source) detail.append(el("p", {}, path.issue || "File metadata only. Inspect the content separately."));
    } else {
      const toggle = el("button", {class:"small", onclick:() => {
        clean = !clean; showItem(); body.querySelector(".ex-detail .ex-toggle")?.focus();
      }}, clean ? "Show changes" : "Show clean text");
      toggle.classList.add("ex-toggle");
      line.append(toggle);
      if (item.kind === "move") detail.append(el("p", {class:"muted"}, "Moved from line " + item.old_line));
      detail.append(el("p", {class:"ex-passage"}, item.prefix.replace(/\n/g, " "),
        clean ? item.after : [item.before ? el("del", {"aria-label":"Before: " + item.before}, item.before) : null,
          item.after ? el("ins", {"aria-label":"After: " + item.after}, item.after) : null], item.suffix.replace(/\n/g, " ")));
    }
    if (path.source) {
      const source = el("details", {class:"ex-source"}, el("summary", {}, "Source changes in " + path.file));
      source.ontoggle = async () => {
        if (!source.open || source.childElementCount > 1) return;
        const pre = el("pre", {}, "Loading source…");
        source.append(pre);
        try { pre.textContent = (await api("/api/exchange?" + query + "&source=" + item.id)).diff; }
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
  box.addEventListener("close", () => { ticket++; data = null; body.replaceChildren(); });
  return { button, open, summary, close: () => { if (box.open) box.close(); } };
})();
