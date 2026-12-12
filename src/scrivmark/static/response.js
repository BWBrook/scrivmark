"use strict";

// The full record and the selected response have separate download paths.
// The latter always saves the bytes in the preview, even if the round moves on.
const RecordView = (() => {
  const box = document.getElementById("recordbox");
  const body = document.getElementById("record-body");
  const close = document.getElementById("record-close");
  let ticket = 0, edited = false;

  const button = (rid, closed, text = "Record & response") =>
    el("button", {"aria-haspopup":"dialog", onclick:() => open(rid, closed)}, text);
  const warning = message => el("p", {class:"dlg-warn",role:"alert"}, message);
  const small = text => el("p", {class:"small muted"}, text);
  const params = (round, closed) => closed ? {round, archive:"1"} : {round};
  function canLeave() {
    return !edited || window.confirm("Discard your unsaved edits to this response?");
  }
  close.onclick = () => { if (canLeave()) box.close(); };
  box.addEventListener("cancel", event => { if (!canLeave()) event.preventDefault(); });
  box.addEventListener("close", () => {
    ticket++; edited = false; body.replaceChildren();
  });
  window.addEventListener("beforeunload", e => {
    if (edited) { e.preventDefault(); e.returnValue = ""; }
  });

  async function open(rid, closed, turn = null) {
    if (!canLeave()) return;
    const my = ++ticket;
    edited = false;
    const scope = params(rid, closed);
    if (turn != null) scope.turn = turn;
    body.replaceChildren(el("p", {}, "Finding saved versions…"));
    if (!box.open) box.showModal();
    try {
      const result = await api("/api/record?" + new URLSearchParams(scope), undefined, "Reading record…");
      if (ticket !== my || !box.open) return;
      draw(scope, result);
    } catch(e) {
      if (ticket === my) body.replaceChildren(warning(e.message));
    }
  }

  function draw(scope, record) {
    const archive = !!scope.archive;
    const base = params(record.round, archive);
    const url = projectBase + "/api/summary?" + new URLSearchParams(base);
    const publication = record.closure;
    const header = el("div", {class:"rec-head"},
      el("strong", {}, record.round + " · " + (publication ? publication.label +
        (publication.basis === "last_fetched" ? " (last fetched)" : "") : record.status)),
      el("details", {class:"rec-full"},
        el("summary", {}, "Full round record"),
        el("p", {}, "Includes names, decisions, all discussions and answered Asks, even dismissed answers." +
          (archive ? "" : " Includes local work on this round.")),
        el("div", {class:"ex-tools"},
          el("a", {class:"button", href:url, download:""}, "Full HTML"),
          el("a", {class:"button", href:url+"&format=md", download:""}, "Full Markdown"))));
    const choice = el("select", {"aria-label":"Saved version"},
      ...record.turns.map(h => el("option", {value:h.turn},
        "Handover " + h.turn + " · to " + h.to + " · " + h.date)),
      archive ? el("option", {value:"closed"}, "At closure") : null);
    choice.value = scope.turn ?? (archive ? "closed" : record.turns.length);
    choice.onchange = () => open(record.round, archive, choice.value === "closed" ? null : +choice.value);
    const read = el("button", {onclick:() => Exchange.saved(choice.value === "closed" ?
      {...base, closure:"closed"} : {...base, turn:choice.value})}, "Read changes");
    const saved = el("div", {class:"ex-tools rec-version"}, choice, read);
    if (publication?.merge_commit) {
      for (const [key, label] of [["merge","At merge"],["later","Later edits"]]) {
        const n = publication[key+"_paths"].length;
        if (n) saved.append(el("button", {onclick:() => Exchange.saved({...base, closure:key})}, label + " (" + n + ")"));
      }
    }
    body.replaceChildren(header, saved);
    box.scrollTop = 0;
    if (record.issue) { body.append(warning(record.issue)); return; }
    body.append(el("h3", {}, "Response for a reader"),
      small("Choose shared points from " + record.label.toLowerCase() + " (" + record.revision.slice(0,10) +
        "). No Asks, private drafts or account details. Check the preview for personal details in your wording."));
    if (!record.points.length) {
      body.append(el("p", {}, "No selectable discussions, proposals or short passages in this version."));
      return;
    }
    const canCarry = archive && !scope.turn && S.st.round && !readonly() && S.st.round.id !== record.round;
    const list = el("div", {class:"rec-points"});
    const actions = el("div", {class:"rec-actions ex-tools"});
    const preview = el("button", {class:"primary",disabled:""}, "Preview response");
    const compact = el("input", {type:"checkbox"});
    const count = el("span", {class:"muted small",role:"status"});
    const get = name => $$("input[data-"+name+"]:checked:not(:disabled)", list).map(c => c.value);
    function refresh() {
      const n = get("point").length;
      count.textContent = n + " selected";
      preview.disabled = !n;
    }
    let section;
    for (const p of record.points) {
      if (section !== p.section) {
        section = p.section;
        list.append(el("h4", {}, section));
      }
      const tick = el("input", {type:"checkbox", value:p.id, "data-point":""});
      const row = el("div", {class:"rec-point"},
        el("label", {}, tick, el("span", {},
          el("span", {class:"muted small"}, p.kind + " · " + p.status + " · " + p.where), el("br"), p.title)));
      if (canCarry && p.kind === "Discussion") {
        const carry = el("button", {class:"small", onclick:() => carryForward(record.round, p.id, row, carry)},
          "Carry this question forward");
        row.append(carry);
      }
      for (const a of p.evidence) {
        const link = el("input", {type:"checkbox", value:a.id, disabled:"", "data-link":""});
        const pic = a.kind === "figure" ? el("input", {type:"checkbox",value:a.id,disabled:"","data-picture":""}) : null;
        const include = el("div", {class:"rec-link"},
          el("label", {}, link, "Include " + a.kind + (pic ? " caption" : "") + " · " + a.label + " · " + a.state),
          pic ? el("label", {}, pic, "Include picture") : null);
        row.append(include);
        const update = () => {
          link.disabled = !tick.checked;
          if (pic) pic.disabled = !tick.checked || !link.checked;
        };
        tick.addEventListener("change", update);
        link.onchange = update;
      }
      list.append(row);
    }
    list.addEventListener("change", refresh);
    const warningArea = el("div");
    actions.append(count);
    if (record.points.some(p => p.routine))
      actions.append(el("label", {}, compact, "Group simple acceptances as routine edits"));
    actions.append(preview);
    refresh();
    body.append(list);
    if (record.omitted) body.append(small("Long or unavailable passages omitted · " + record.omitted));
    body.append(warningArea, actions);
    preview.onclick = async () => {
      const selected = {...scope, selection:record.key, points:get("point"), evidence:get("link"),
        pictures:get("picture"), compact:compact.checked};
      preview.disabled = true;
      list.inert = actions.inert = saved.inert = true;
      warningArea.replaceChildren();
      const my = ticket;
      try {
        const data = await api("/api/extract", selected, "Preparing your response…");
        const result = await prepare(data);
        if (my === ticket && box.open) showPreview(result, record);
      } catch(e) {
        warningArea.replaceChildren(warning(e.message));
        warningArea.scrollIntoView({block:"nearest"});
      } finally {
        preview.disabled = false;
        list.inert = actions.inert = saved.inert = false;
      }
    };
  }

  // Send only visible pixels. Do not copy an SVG document, original metadata,
  // hidden transparent pixel values, animation frames or the source filename.
  async function prepare(data) {
    let size = 0;
    const pictures = [];
    for (const img of data.images) {
      const source = new Image();
      source.src = img.data;
      try { await source.decode(); }
      catch { throw new Error("Cannot read this picture. Choose caption only."); }
      const [w,h] = [source.naturalWidth,source.naturalHeight];
      if (!w || !h || w*h > 40000000) throw new Error("Picture too large. Choose caption only.");
      const factor = Math.min(1, 1600/w, 1200/h);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(w*factor));
      canvas.height = Math.max(1, Math.round(h*factor));
      const context = canvas.getContext("2d", {alpha:false});
      context.fillStyle = "white";
      context.fillRect(0,0,canvas.width,canvas.height);
      context.drawImage(source, 0,0,canvas.width,canvas.height);
      const src = canvas.toDataURL("image/png");
      size += src.length;
      if (size > 12000000) throw new Error("Choose fewer pictures for this response.");
      const label = "Picture " + (pictures.length + 1);
      data.markdown += "\n![" + label + "](" + src + ")\n";
      // Only the generated number and data URI are used as markup.
      data.html = data.html.replace("</body>", '<figure><img alt="'+label+'" src="'+src+
        '"><figcaption>'+label+'</figcaption></figure>\n</body>');
      pictures.push(el("figure", {}, el("img", {alt:label,src}), el("figcaption", {},
        label + " · " + img.label + " · PNG · " + canvas.width + " × " + canvas.height)));
    }
    return {...data, pictures};
  }

  function showPreview(data, record) {
    const previous = [...body.childNodes], scroll = box.scrollTop;
    const format = el("select", {"aria-label":"File format"},
      el("option", {value:"html"}, "HTML · read only"), el("option", {value:"md"}, "Markdown · editable"));
    const md = el("textarea", {class:"manifest rec-markdown", "aria-label":"Markdown file", spellcheck:"false"});
    md.value = data.markdown;
    const html = el("iframe", {sandbox:"", title:"Response preview", srcdoc:data.html});
    const source = el("details", {}, el("summary", {}, "Exact HTML file"), el("pre", {}, data.html));
    const area = el("div", {class:"rec-file"});
    const save = el("button", {class:"primary"});
    const bytes = el("span", {class:"small muted",role:"status"});
    const isMd = () => format.value === "md";
    const file = () => new Blob([isMd() ? md.value : data.html],
      {type:(isMd() ? "text/markdown" : "text/html") + ";charset=utf-8"});
    function count() { bytes.textContent = file().size.toLocaleString() + " bytes"; }
    function show() {
      if (isMd()) {
        area.replaceChildren(small("Edit just the Markdown file here. Keep the revision and check your wording before sharing."), md);
      } else {
        area.replaceChildren(html,source);
      }
      save.textContent = isMd() ? "Download Markdown" : "Download HTML";
      count();
    }
    md.oninput = () => { edited = md.value !== data.markdown; count(); };
    format.onchange = () => {
      if (edited && !isMd() && !canLeave()) { format.value = "md"; return; }
      if (!isMd()) { edited = false; md.value = data.markdown; }
      show();
    };
    save.onclick = () => {
      const url = URL.createObjectURL(file());
      const a = el("a", {href:url, download:"response-" + record.revision.slice(0,10) + "." + format.value});
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      edited = false;
    };
    const back = el("button", {onclick:() => {
      if (!canLeave()) return;
      edited = false; body.replaceChildren(...previous);
      box.scrollTop = scroll;
      body.querySelector(".rec-actions button")?.focus({preventScroll:true});
    }}, "Change selection");
    const assets = el("div", {class:"rec-assets"});
    if (data.pictures.length) {
      assets.append(el("details", {}, el("summary", {}, "Included pictures (" + data.pictures.length + ")"),
        ...data.pictures));
    } else assets.append(small("No embedded images or attachments."));
    body.replaceChildren(el("div", {class:"ex-tools"}, back, format, bytes, save), assets);
    if (data.omissions) body.append(warning("Some text was omitted because of markup, account details, paths or length. Check the preview."));
    body.append(area);
    box.scrollTop = 0;
    show();
    format.focus();
  }

  async function carryForward(source, thread, row, trigger) {
    const request = {source, thread, round:S.st.round.id, rev:S.st.rev};
    const panel = el("div", {class:"rec-carry"}, "Checking placement…");
    row.append(panel);
    trigger.hidden = true;
    const cancel = el("button", {onclick:() => {
      panel.remove(); trigger.hidden = false; trigger.focus();
    }}, "Cancel");
    function paint(plan) {
      if (!panel.isConnected) return;
      const file = el("select", {"aria-label":"Current file"}, ...plan.files.map(f => el("option", {}, f)));
      file.value = plan.files.includes(plan.file) ? plan.file : plan.files[0];
      const quote = el("textarea", {class:"manifest", "aria-label":"Passage in current manuscript", rows:"2"});
      const body = el("textarea", {class:"manifest", "aria-label":"Question for the new thread", rows:"3"});
      quote.value = plan.quote;
      body.value = plan.question;
      const loc = plan.issue ? warning(plan.issue) : el("p", {class:"ex-passage"},
        "Line " + plan.line + " · ", plan.before, el("mark", {}, plan.quote), plan.after);
      const status = el("div");
      const check = el("button", {}, "Check placement");
      const create = el("button", {class:"primary"}, "Create new thread");
      function invalidate() {
        loc.hidden = true; check.hidden = false; create.hidden = true;
      }
      check.hidden = !!plan.confirmation;
      create.hidden = !plan.confirmation;
      file.onchange = quote.oninput = body.oninput = invalidate;
      async function send(commit) {
        const entered = {...request, file:file.value, quote:quote.value, body:body.value};
        panel.inert = true;
        try {
          if (commit) {
            const t = await api("/api/carry", {...entered, confirmation:plan.confirmation}, "Starting discussion…");
            await load(true);
            panel.replaceChildren(el("strong", {role:"status"}, "Added as " + t.id + " in " + request.round + "."));
          } else {
            paint(await api("/api/placement", entered, "Checking placement…"));
          }
        } catch(e) { status.replaceChildren(warning(e.message)); }
        finally { panel.inert = false; }
      }
      check.onclick = () => send(false);
      create.onclick = () => send(true);
      panel.replaceChildren(el("strong", {}, "New shared question in " + request.round),
        small("Only the question, its new anchor and a reference to the old thread will be added."),
        file, el("label", {}, "Current passage", quote), loc, el("label", {}, "Question", body),
        status, el("div", {class:"ex-tools"}, cancel, check, create));
      panel.scrollIntoView({block:"nearest"});
      (plan.issue ? quote : body).focus({preventScroll:true});
    }
    try { paint(await api("/api/placement", request, "Checking placement…")); }
    catch(e) { panel.replaceChildren(warning(e.message),cancel); }
  }
  return {button,open};
})();
