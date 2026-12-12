"use strict";

// Shared by the marked-up viewer and clean reading tab. A line number alone
// would silently reopen a different paragraph after an insertion or move.
window.ScrivmarkReading = (() => {
  const memory = new Map();
  const paper = document.querySelector("#doc");
  const positionKey = scope => `scrivmark-position:${scope}`;
  let scope, timer, blocked = false, enabled = () => true;
  history.scrollRestoration = "manual";

  function message(text, section) {
    const box = document.createElement("div");
    box.className = "reading-notice";
    box.setAttribute("role", "status");
    box.append(text);
    if (section) {
      const go = document.createElement("button");
      go.textContent = "Go to section";
      go.onclick = () => { section.scrollIntoView({ block: "center" }); box.remove(); };
      box.append(go);
    }
    const close = document.createElement("button");
    close.textContent = "Dismiss";
    close.onclick = () => box.remove();
    box.append(close);
    document.body.append(box);
  }

  function unavailable() {
    if (!blocked) message("Browser storage is unavailable. Reading history and unsent wording last only in this tab.");
    blocked = true;
  }

  function get(key) {
    if (!blocked) {
      try { return JSON.parse(localStorage.getItem(key)); }
      catch (e) { if (e instanceof SyntaxError) return null; unavailable(); }
    }
    return memory.get(key) ?? null;
  }

  function set(key, value) {
    if (value == null) memory.delete(key);
    else memory.set(key, value);
    if (!blocked) {
      try {
        if (value == null) localStorage.removeItem(key);
        else localStorage.setItem(key, JSON.stringify(value));
      } catch { unavailable(); }
    }
  }

  function fingerprint(text) {
    let a = 2166136261, b = 5381;
    for (let i = 0; i < text.length; i++) {
      const c = text.charCodeAt(i);
      a = Math.imul(a ^ c, 16777619);
      b = Math.imul(b, 33) ^ c;
    }
    return `${(a >>> 0).toString(36)}-${(b >>> 0).toString(36)}`;
  }

  function identify(block) {
    if (!block) return null;
    const copy = block.cloneNode(true);
    for (const old of copy.querySelectorAll(".edit,.scrv-del,.scrv-old,button")) old.remove();
    const text = copy.textContent.replace(/\s+/g, " ").trim();
    return fingerprint(block.dataset.file + "\n" + text);
  }

  function blocks() {
    return Array.from(paper.querySelectorAll(".scrv-b[data-file]")).filter(b => b.getClientRects().length);
  }

  function capture() {
    if (!scope || !enabled() || scrollY < 1) return null;
    const all = blocks();
    const edge = document.querySelector("#bar").getBoundingClientRect().bottom;
    const i = all.findIndex(b => b.getBoundingClientRect().bottom > edge);
    if (i < 0) return null;
    const section = all.slice(0, i + 1).reverse().find(b => b.querySelector("h1,h2,h3,h4,h5,h6"));
    return { passage: identify(all[i]), previous: identify(all[i-1]), next: identify(all[i+1]),
      section: identify(section), offset: Math.round(all[i].getBoundingClientRect().top - edge) };
  }

  function flush() {
    if (!timer) return;
    clearTimeout(timer);
    timer = null;
    if (scope && enabled()) set(positionKey(scope), capture());
  }

  function restore(position, offer = false) {
    if (!position?.passage || !Number.isFinite(position.offset) || !enabled()) return false;
    const all = blocks();
    const ids = all.map(identify);
    let matches = all.filter((_, i) => ids[i] === position.passage);
    if (matches.length > 1) matches = matches.filter(b => {
      const i = all.indexOf(b);
      return (ids[i-1] ?? null) === position.previous && (ids[i+1] ?? null) === position.next;
    });
    if (matches.length !== 1) {
      const sections = all.filter((_, i) => ids[i] === position.section);
      if (offer) message("Your last passage changed or is ambiguous.", sections.length === 1 && sections[0]);
      return false;
    }
    const rect = matches[0].getBoundingClientRect();
    const edge = document.querySelector("#bar").getBoundingClientRect().bottom;
    const offset = Math.max(1 - rect.height, Math.min(position.offset, innerHeight - edge - 1));
    scrollBy(0, rect.top - edge - offset);
    return true;
  }

  function mount(next, active, resume = true) {
    clearTimeout(timer);
    timer = null;
    scope = next;
    enabled = active;
    if (!scope || !resume) return;
    scrollTo(0, 0);
    restore(get(positionKey(scope)), true);
  }

  function clear(current) {
    if (!current) return;
    if (scope === current) { clearTimeout(timer); timer = null; }
    const family = current.split(":")[0];
    const keys = new Set(memory.keys());
    if (!blocked) {
      try { for (let i=0; i<localStorage.length; i++) keys.add(localStorage.key(i)); }
      catch { unavailable(); }
    }
    for (const k of keys) {
      if (k?.startsWith("scrivmark-position:" + family + ":") || k === "scrivmark-checks:" + family ||
          k === "scrivmark-current:" + family) set(k,null);
    }
  }

  addEventListener("scroll", () => {
    if (!scope || !enabled()) return;
    clearTimeout(timer);
    timer = setTimeout(flush, 150);
  }, { passive: true });
  addEventListener("pagehide", flush);
  document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });

  // No event history is replayed by the server. Re-read once after a gap.
  // This is always a GET. In particular, never retry an unconfirmed write.
  function connect(base, refresh) {
    const conn = document.getElementById("conn");
    const channel = new EventSource(base + "/api/events");
    channel.onmessage = () => refresh();
    channel.onerror = () => { conn.hidden = false; };
    channel.onopen = () => {
      if (!conn.hidden) refresh();
      conn.hidden = true;
    };
    addEventListener("online", () => refresh());
    return channel;
  }

  return { mount, capture, restore, flush, clear, get, set, connect, fingerprint, get blocked() { return blocked; } };
})();
