"use strict";
// The reading tab: the manuscript as it now reads, every edit in and nothing
// marked, beside the review tab. It follows the review tab's place, and a
// click on a passage takes the review tab there.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const doc = $("#doc"), follow = $("#follow");
const projectBase = location.pathname.replace(/\/read$/, "");
let link, key = null, busyTimer = null, scope;
try { link = new BroadcastChannel("scrivmark-follow:" + projectBase); } catch { /* private browsing */ }

try { follow.checked = localStorage.getItem("scrivmark-follow") !== "off"; } catch { /* storage may be blocked */ }
follow.addEventListener("change", () => {
  try { localStorage.setItem("scrivmark-follow", follow.checked ? "on" : "off"); } catch { /* ignore */ }
});

function busy(on) {
  clearTimeout(busyTimer);
  if (on) busyTimer = setTimeout(() => { $("#busy").hidden = false; $(".busylabel").textContent = "Updating the page…"; }, 250);
  else $("#busy").hidden = true;
}

function spans(b) {
  const [a, z] = (b.dataset.lines || "0-0").split("-").map(Number);
  return [a, z];
}

function blockAt(file, line) {
  const all = $$(`.scrv-b[data-file="${CSS.escape(file)}"]`, doc);
  return all.find(b => { const [a, z] = spans(b); return a <= line && line <= z; })
    || all.filter(b => spans(b)[0] <= line).pop() || null;
}

let generation = 0;
async function load() {
  const request = ++generation;
  busy(true);
  let st;
  try {
    const r = await fetch(projectBase + "/api/clean");
    st = await r.json();
    if (!r.ok) throw new Error(st.error || `HTTP ${r.status}`);
  } catch (e) {
    if (request !== generation) return;
    busy(false);
    $("#conn").hidden = false;
    if (key) return;
    doc.replaceChildren(Object.assign(document.createElement("p"), { className: "loading", textContent: `The manuscript could not be loaded: ${e.message}` }));
    return;
  }
  if (request !== generation) return;
  busy(false);
  if (es.readyState === EventSource.OPEN) $("#conn").hidden = true;
  if (st.key === key) return;
  ScrivmarkReading.flush();
  const fresh = scope !== st.reading_scope;
  const keep = !fresh && ScrivmarkReading.capture();
  scope = st.reading_scope;
  key = st.key;
  $("#roundid").textContent = st.round ? `round ${st.round}` : "";
  doc.innerHTML = st.html;
  for (const img of $$("img", doc)) img.loading = "lazy";
  if (fresh) ScrivmarkReading.mount(scope, () => true);
  else if (keep) ScrivmarkReading.restore(keep, true);
}

if (link) link.onmessage = e => {
  const m = e.data;
  if (!m || m.scope !== scope || m.from !== "review" || !follow.checked) return;
  const b = blockAt(m.file, m.line);
  if (!b) return;
  if (m.kind === "scroll") scrollBy(0, b.getBoundingClientRect().top - m.top);
  else {
    b.scrollIntoView({ block: "center", behavior: "smooth" });
    b.classList.add("followed");
    setTimeout(() => b.classList.remove("followed"), 1200);
  }
};

doc.addEventListener("click", e => {
  if (e.target.closest("a")) return;
  const b = e.target.closest(".scrv-b");
  if (!b || !b.dataset.file) return;
  link?.postMessage({ scope, from: "read", kind: "go", file: b.dataset.file, line: spans(b)[0] });
});

const es = ScrivmarkReading.connect(projectBase, load);
load();
