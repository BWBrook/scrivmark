"use strict";

// Read-only. The server locates the source in the requested version. Never
// reuse a live figure, table or bibliography as a substitute for an older one.
const Evidence = (() => {
  const pane = document.getElementById("evidence");
  const names = {passage:"Passage", reference:"Reference", table:"Table", figure:"Figure", equation:"Equation"};
  let origin = null;
  const request = (ref, values) => api("/api/evidence", {ref, key:S.key, ...values}, "Finding evidence…");
  const current = () => S.compare?.result.target_sha || (S.markup === "original" ? S.orig?.base : null);
  const attr = e => ({file:e.file, line:e.line, end:e.end, identifier:e.identifier, kind:e.kind, span:e.span});

  function tableView(info) {
    const {headers, rows, columns, warning} = info;
    const table = el("table", {}, el("thead", {}, el("tr", {}, ...headers.map(h => el("th", {scope:"col"}, h)))));
    const output = el("output", {class:"ev-total", "aria-live":"polite"});
    const reset = el("button", {class:"small", onclick:() => { picked.clear(); update(); }}, "Clear cells");
    const picked = new Set(), buttons = [];
    let column = null;
    function update() {
      if (!picked.size) column = null;
      for (const [i,j,b] of buttons) {
        b.disabled = column != null && j !== column;
        b.setAttribute("aria-pressed", String(!b.disabled && picked.has(i)));
      }
      const numbers = [...picked].sort((a,b) => a-b).map(i => rows[i][column]);
      // No floating point rounding, coercion of missing values or implicit cells.
      const sum = numbers.reduce((total,x) => total + BigInt(x), 0n);
      output.textContent = numbers.length ? headers[column] + " · " + numbers.join(" + ") + " = " + sum :
        warning || "Select the integer cells to add. Choose one column.";
      reset.hidden = !numbers.length;
    }
    table.append(el("tbody", {}, ...rows.map((row,i) => el("tr", {}, ...row.map((value,j) => {
      if (!columns.includes(j)) return el("td", {}, value);
      const btn = el("button", {"aria-label":headers[j] + " · " + (j ? row[0] : "row " + (i+1)) + " · " + value,
        onclick:() => {
          if (column != null && j !== column) return;
          column = j;
          if (picked.has(i)) picked.delete(i); else picked.add(i);
          update();
        }}, value);
      buttons.push([i,j,btn]);
      return el("td", {}, btn);
    })))));
    update();
    return el("div", {}, el("div", {class:"ev-scroll"}, table), output, reset);
  }

  function card(d, label = "") {
    const revision = d.revision ? d.revision.slice(0,9) : "Current paper";
    const item = el("section", {class:"ev-card"},
      el("div", {class:"ev-rev muted small"}, label ? label + " · " : "", revision,
        d.file ? " · " + d.file + " · " + (d.line === d.end ? "line " + d.line : "lines " + d.line + "–" + d.end) : ""));
    if (d.state !== "located") {
      item.append(el("p", {class:"dlg-warn"}, d.state === "ambiguous" ?
        "Ambiguous label. Choose the intended source by location." : "Missing in this version. Check the source."));
    } else {
      item.append(el("strong", {}, names[d.kind], d.identifier ? " · " + d.identifier : ""),
        el("div", {class:"muted small"}, d.section || ""));
      if (d.caption) item.append(el("p", {}, d.caption));
      if (d.notice) item.append(el("p", {class:"ev-qualification"}, d.notice));
      if (d.warning) item.append(el("p", {class:"dlg-warn"}, d.warning));
      if (d.image) {
        const img = el("img", {src:d.image, alt:d.caption || d.identifier || d.asset});
        item.append(el("button", {class:"ev-img", "aria-label":"Enlarge " + (d.identifier || d.asset),
          onclick:() => openZoom(img)}, img), el("div", {class:"small muted"}, d.asset + " · " + d.asset_blob.slice(0,9)));
      }
      if (d.table) item.append(tableView(d.table));
      if (d.table || d.image) {
        item.append(el("details", {}, el("summary", {}, "Show source"), el("pre", {}, d.text)));
      } else {
        item.append(el(d.kind === "passage" ? "p" : "pre", {class:"ev-excerpt"}, d.text));
      }
    }
    if (d.issues?.length) item.append(el("details", {class:"dlg-warn"},
      el("summary", {}, "Unavailable sources (" + d.issues.length + ")"),
      ...d.issues.map(m => el("p", {}, m))));
    return item;
  }

  function choices(ref, pick, start = null) {
    const input = el("input", {type:"search", placeholder:"Word, label or section", "aria-label":"Search passages and evidence"});
    const results = el("div", {class:"ev-options", "aria-live":"polite"});
    const chooser = el("div", {class:"ev-find"},
      el("form", {onsubmit:e => { e.preventDefault(); search(); }},
        input, el("button", {type:"submit"}, "Find")), results);
    let seq = 0;
    async function search(existing = null) {
      const mine = ++seq;
      results.replaceChildren("Finding evidence…");
      try {
        const d = existing || await request(ref, {query:input.value});
        if (mine !== seq) return;
        results.replaceChildren(...(d.issues || []).map(x => el("div", {class:"dlg-warn"}, x)),
          ...d.options.map(opt => el("button", {type:"button", onclick:() => pick(opt)},
            el("strong", {}, names[opt.kind] + (opt.identifier ? " · " + opt.identifier : "")),
            el("span", {class:"muted small"}, [opt.section,opt.file + " · " + opt.line].filter(Boolean).join(" · ")),
            opt.label !== opt.identifier ? el("span", {}, opt.label) : null)));
        if (!d.options.length) results.append("No matches. Search the selected paper for another phrase.");
        if (d.total > d.options.length) results.append("Showing the first " + d.options.length + ". Narrow your search.");
      } catch(e) { results.replaceChildren(e.message); }
    }
    search(start);
    return chooser;
  }

  function close(restore = true) {
    if (pane.hidden) return;
    const saved = origin;
    origin = null;
    pane.hidden = true;
    pane.replaceChildren();
    document.body.classList.remove("pinned");
    if (saved?.block) saved.block.classList.remove("pin-origin");
    if (restore) {
      layoutMargin();
      if (saved?.block?.isConnected) {
        focusBlock(saved.block);
        const range = saved.range;
        if (range && saved.block.contains(range.commonAncestorContainer)) {
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        }
        const bounds = (range || saved.block).getBoundingClientRect();
        scrollBy(0, bounds.top - saved.top);
      }
    }
  }

  function showFinder(start = null) {
    const finder = $(".ev-chooser", pane);
    finder.replaceChildren(choices(current(), opt => {
      finder.replaceChildren();
      add(attr(opt));
    }, start));
    $("input", finder)?.focus();
  }

  async function add(address, selected = null) {
    const cards = $(".ev-cards", pane);
    const slot = el("div", {class:"ev-slot"}, "Locating the source…");
    if (cards.childElementCount >= 4) {
      $(".ev-message",pane).textContent = "Remove a pin to make room for another.";
      return;
    }
    cards.prepend(slot);
    const remove = el("button", {class:"small", onclick:() => {
      slot.remove();
      $(".ev-message",pane).textContent = "";
      if (!cards.children.length) close();
    }}, "Remove pin");
    try {
      const d = await request(current(), {item:address, selected});
      if (!slot.isConnected) return;
      const content = card(d);
      slot.replaceChildren(content, el("div", {class:"dlg-acts"}, attachment(d,slot), remove));
      if (d.state === "ambiguous") showFinder(d);
    } catch (e) {
      if (slot.isConnected) slot.replaceChildren(el("p", {class:"dlg-warn"}, e.message), remove);
    }
  }

  function pin(block, address = null, selection = null) {
    if (!block?.dataset.file || S.editing) return;
    if (Q.open) toggleQueue(false);
    if (F.open) toggleOutline(false);
    tool.hidden = true;
    const offline = S.compare?.kind === "offline";
    if (pane.hidden) {
      const range = selection && getSelection()?.rangeCount ? getSelection().getRangeAt(0).cloneRange() : null;
      origin = {block, range, selection, top:(range || block).getBoundingClientRect().top};
      block.classList.add("pin-origin");
      const back = el("button", {class:"ev-back", onclick:() => close()}, "Back to sentence");
      const find = el("button", {onclick:() => showFinder()}, "Find evidence");
      pane.replaceChildren(el("div", {class:"ev-header"}, el("strong", {}, "Evidence"), back),
        el("div", {class:"ev-controls"}, offline ? null : find),
        el("div", {class:"ev-message muted small", role:"status"}),
        el("div", {class:"ev-chooser"}), el("div", {class:"ev-cards"}));
      pane.hidden = false;
      document.body.classList.add("pinned");
      const delta = (range || block).getBoundingClientRect().top - origin.top;
      if (delta) scrollBy(0, delta);
      back.focus({preventScroll:true});
    }
    pane.scrollTop = 0;
    if (offline) {
      const copy = block.cloneNode(true);
      for (const x of copy.querySelectorAll(HISTORICAL)) x.remove();
      $(".ev-cards", pane).replaceChildren(el("div", {class:"ev-card"},
        el("p", {class:"dlg-warn"}, "Offline preview. Only the displayed passage is available. Check the imported source before citing evidence."),
        el("p", {}, copy.textContent.slice(0,1200))));
      return;
    }
    const [line,end] = block.dataset.lines.split("-").map(Number);
    add(address || {file:block.dataset.file, line, end}, selection?.wording);
  }

  function decorate() {
    for (const block of $$(".scrv-b[data-file]",doc)) {
      if (!block.matches(".scrv-ref") && !block.querySelector("figure,table,.scrv-eq")) continue;
      block.append(el("button", {class:"pin-block", onclick:e => { e.stopPropagation(); pin(block); }}, "Pin beside text"));
    }
  }

  document.getElementById("doc").addEventListener("click", e => {
    const link = e.target.closest("a.scrv-xref, a[href^='#ref-']");
    if (!link || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || S.editing ||
        link.closest(".scrv-del,.scrv-old") || S.compare?.kind === "offline") return;
    const block = link.closest(".scrv-b[data-file]");
    const href = link.getAttribute("href") || "";
    if (!block || !href.startsWith("#") || href.startsWith("#sec-")) return;
    e.preventDefault(); e.stopPropagation();
    const cite = href.startsWith("#ref-");
    pin(block, {identifier:href.slice(cite ? 5 : 1), kind: cite ? "reference" : null});
  }, true);

  function exchange(item, file, data) {
    const start = data.from.commit, finish = data.to.commit;
    const holder = el("div", {class:"ev-exchange"});
    const content = el("div");
    const actions = el("div", {class:"ex-tools"});
    const search = el("button", {onclick:() => {
      if (content.childElementCount) { content.replaceChildren(); search.textContent = "Check evidence"; return; }
      content.replaceChildren(choices(finish, opt => {
        const prior = opt.identifier ? {identifier:opt.identifier,kind:opt.kind} : null;
        pair(prior,attr(opt));
      }));
      search.textContent = "Hide evidence";
      $("input", content)?.focus();
    }}, "Check evidence");
    async function pair(left, right) {
      const result = el("div", {class:"ev-pair", "aria-live":"polite"}, "Finding evidence in the selected versions…");
      content.replaceChildren(result);
      search.textContent = "Hide evidence";
      try {
        const [a,b] = await Promise.all([left ? request(start, {item:left}) : null, request(finish, {item:right})]);
        if (!result.isConnected) return;
        const both = a?.state === "located" && b.state === "located";
        if (both && a.object === b.object) {
          result.replaceChildren(card(b, "Same evidence at " + start.slice(0,9) + " and"));
        } else {
          const change = both && a.asset_blob && b.asset_blob ?
            a.asset_blob === b.asset_blob ? "Same image · figure source changed" : "Image changed" : "";
          result.replaceChildren(change ? el("strong", {class:"ev-status"}, change) : "",
            ...(a ? [card(a, "Earlier")] : []), card(b, "Selected"));
        }
      } catch(e) { result.replaceChildren(e.message); }
    }
    if (file?.kind === "image") {
      const ref = {asset:item.file};
      actions.append(el("button", {onclick:() => pair(ref,ref)}, "Compare figure"));
    } else if (item.kind !== "file") {
      const key = text => {
        const hit = [...(text || "").matchAll(/@([a-zA-Z0-9][\w:.-]*)|\\cite\w*\{([^{}]+)\}/g)];
        return hit.length === 1 ? hit[0][1] || hit[0][2] : null;
      };
      const before = key(item.before), after = key(item.after);
      if (before && after) actions.append(el("button", {onclick:() =>
        pair({identifier:before},{identifier:after})}, "Compare references"));
    }
    actions.append(search);
    holder.append(actions, content);
    return holder;
  }


  function attachment(d, slot) {
    if (!S.st.round || readonly() || d.revision || d.state !== "located" || d.truncated ||
        (d.kind === "figure" && !d.asset_blob)) return null;
    const selected = origin?.selection;
    const initial = selected || {file:origin.block.dataset.file, lines:origin.block.dataset.lines, text:"", before:""};
    const where = {file:initial.file, lines:initial.lines, before:initial.before, text:initial.text, rendered:initial.rendered};
    const key = "response:pin:" + d.object + ":" + ScrivmarkReading.fingerprint(JSON.stringify(where));
    const shown = S.st;
    const attach = el("button", {class:"small", onclick:() => {
      if ($(".ev-attach", slot)) return;
      const threads = shown.threads.map(t => el("option", {value:t.id}, t.id + " · " + t.messages[0].body.slice(0,65)));
      const select = el("select", {"aria-label":"Choose discussion"}, el("option", {value:""}, "New question here"), ...threads);
      const question = el("textarea", {"aria-label":"Question with evidence", placeholder:"What needs checking?"});
      question.value = S.compose[key]?.text || "";
      question.oninput = () => {
        if (question.value) S.compose[key] = {text:question.value}; else delete S.compose[key];
        saveWork(true, "compose|" + key);
      };
      const locator = el("p", {class:"muted small"}, where.rendered ? "About “" + where.rendered.slice(0,100) + "”" :
        "About the source block at " + where.file + " · " + where.lines);
      const replace = el("select", {"aria-label":"Repair an unsent attachment"});
      const update = () => {
        locator.hidden = question.hidden = !!select.value;
        const t = shown.threads.find(x => x.id === select.value);
        const pending = (t?.links || []).filter(x => x.revision === "working" && x.by === shown.me);
        replace.hidden = !pending.length;
        replace.replaceChildren(el("option", {value:""}, "Add another attachment"),
          ...pending.map(x => el("option", {value:x.id}, "Replace " + x.label)));
      };
      select.onchange = update;
      if (shown.threads.some(t => t.id === S.active)) select.value = S.active;
      update();
      const message = el("p", {role:"alert", class:"warn"});
      const submit = el("button", {class:"primary", onclick:async () => {
        if (!select.value && !question.value.trim()) return question.focus();
        if (shown !== S.st) { message.textContent = "Check the updated paper and pin the evidence again."; return; }
        submit.disabled = true;
        try {
          const result = await api("/api/attach", {thread:select.value || null, remove:replace.value || null,
            body:question.value, origin:where, rev:shown.rev, key:shown.key,
            item:{...attr(d), object:d.object, blob:d.blob, asset:d.asset, asset_blob:d.asset_blob}});
          if (!select.value) { question.value = ""; question.oninput(); }
          close(false);
          await load(true);
          setActive(result.id);
          notice("Evidence attached to " + result.id + ". It will travel with this discussion.", 5500);
        } catch(e) {
          message.textContent = e.message + " Your unsent wording is kept.";
          submit.disabled = false;
        }
      }}, "Attach evidence");
      const form = el("div", {class:"ev-attach"}, select, replace, locator, question, message,
        el("div", {class:"dlg-acts"}, submit, el("button", {onclick:() => { form.remove(); attach.hidden = false; }}, "Cancel")));
      slot.append(form);
      attach.hidden = true;
      if (threads.length) select.focus(); else question.focus();
    }}, S.compose[key] ? "Finish question with evidence" : "Attach to discussion");
    return attach;
  }

  function linked(thread, ref = null, readonlyLink = false, version = {}) {
    const box = $("#linkbox");
    return (thread.links || []).map(link => {
      const state = link.revision === "working" && link.state === "unchanged" ? "Unsent" :
        link.state[0].toUpperCase() + link.state.slice(1);
      const open = el("button", {class:"ev-link", onclick:async e => {
        e.stopPropagation();
        const body = $("#link-body");
        const holder = el("div", {}, "Checking versions…");
        body.replaceChildren(holder);
        $("#link-title").textContent = link.label;
        box.showModal();
        try {
          const pair = await api("/api/linked", {...version, ref, key:S.key, thread:thread.id, link:link.id}, "Checking evidence…");
          if (!holder.isConnected) return;
          const saved = pair.original ? card(pair.original, "As attached") :
            el("p", {class:"dlg-warn"}, link.revision === "working" ?
              "Pending attachment. Check it before handover." : "The original evidence could not be verified.");
          body.replaceChildren(saved, card(pair.current, ref ? "Selected version" : "Current version"));
        } catch(error) { holder.textContent = error.message; }
      }}, (link.new ? "New · " : "") + state + " · " + link.label);
      const canRemove = !readonlyLink && !readonly() && link.revision === "working" && link.by === S.st.me;
      return el("div", {class:"ev-link-row"}, open, canRemove ? el("button", {class:"small", onclick:async e => {
        e.stopPropagation();
        try {
          await api("/api/attach", {thread:thread.id, remove:link.id, rev:S.st.rev, key:S.key});
          await load(true);
        } catch(error) { fail(error); }
      }}, "Remove attachment") : null);
    });
  }
  return {pin, decorate, close, exchange, linked, card, attr};
})();
