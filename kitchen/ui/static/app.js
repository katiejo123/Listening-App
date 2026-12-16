"use strict";
/* Kitchen dashboard. No libraries, no network calls except to this computer's own server. */
const $ = (s, r = document) => r.querySelector(s);
const SVGNS = "http://www.w3.org/2000/svg";
function h(tag, props, ...kids) {
  const svg = tag === "svg" || (props && props.svg);
  const el = svg ? document.createElementNS(SVGNS, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "svg" || v == null || v === false) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else if (k === "value" || k === "checked" || k === "disabled") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(kid));
  return el;
}
const S = (tag, props, ...kids) => h(tag, { ...props, svg: true }, ...kids);

async function api(path, method = "GET", body) {
  const r = await fetch("/api/" + path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  let j = {};
  try { j = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok) throw new Error(j.error || "Something went wrong");
  return j;
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("on"), 2600);
}
function ask(title, text, ok) {
  return new Promise(res => {
    const d = $("#dlg"); $("#dlgtitle").textContent = title; $("#dlgtext").textContent = text; $("#dlgok").textContent = ok;
    d.onclose = () => res(d.returnValue === "ok"); d.showModal();
  });
}
const time = ts => new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayTime = ts => new Date(ts * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
function dur(s) {
  const m = Math.round(s / 60);
  if (m < 1) return "0 min";
  if (m < 60) return m + " min";
  const hh = Math.floor(m / 60), mm = m % 60;
  return mm ? `${hh} h ${mm} min` : `${hh} h`;
}
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " minutes ago";
  if (s < 86400) { const n = Math.round(s / 3600); return n + (n === 1 ? " hour ago" : " hours ago"); }
  const n = Math.round(s / 86400); return n + (n === 1 ? " day ago" : " days ago");
}
const KIND = { grocery: "Grocery", gift: "Gift", event: "Event", reminder: "Reminder", appointment: "Appointment", habit: "Habit" };
const kcolor = k => `var(--k-${k})`;
const cap = t => t ? t[0].toUpperCase() + t.slice(1) : t;
const pct = x => Math.round(x * 100) + "%";

/* ------------------------------------------------------------------ theme */
const THEMES = ["auto", "light", "dark"];
function applyTheme() {
  let t = "auto";
  try { t = localStorage.getItem("theme") || "auto"; } catch (e) { /* storage unavailable */ }
  const q = /theme=(light|dark)/.exec(location.hash); if (q) t = q[1];
  if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = t;
  const b = $("#topact"); b.replaceChildren(h("button", { class: "theme", "aria-label": "Colour theme: " + t + ". Change", onclick: () => {
    const next = THEMES[(THEMES.indexOf(t) + 1) % 3];
    try { localStorage.setItem("theme", next); } catch (e) { /* ignore */ }
    applyTheme(); toast("Theme: " + next);
  } }, t === "auto" ? "Theme: auto" : t === "dark" ? "Theme: dark" : "Theme: light"));
}
applyTheme();

/* ------------------------------------------------------------------ router */
const PAGES = [
  ["today", "Today"], ["suggestions", "Suggestions"], ["lists", "Lists"], ["shop", "Shop"], ["recipes", "Recipes"], ["fridge", "Fridge"], ["people", "People"],
  ["devices", "Devices"], ["phone", "Phone"], ["google", "Google"], ["learning", "Learning"], ["settings", "Settings"], ["health", "Health"], ["activity", "Activity"],
];
let status = null, token = 0, timer = null;

function nav(active) {
  const n = $("#nav"); n.replaceChildren(...PAGES.map(([id, label]) =>
    h("a", { href: "#/" + id, "aria-current": id === active ? "page" : null }, label)));
}
async function route() {
  const id = (location.hash.replace(/^#\//, "") || "today").split("?")[0];
  applyTheme();
  const page = PAGES.find(p => p[0] === id) ? id : "today";
  const my = ++token;
  clearInterval(timer);
  nav(page);
  document.title = (page === "settings" ? "Privacy and settings" : page === "devices" ? "Devices and voice" : PAGES.find(p => p[0] === page)[1]) + " - Kitchen";
  const main = $("#main");
  try {
    status = await api("status");
    $("#household").textContent = status.household || "Kitchen";
    const view = await VIEWS[page](my);
    if (my !== token) return;
    main.replaceChildren(...(status.demo ? [h("p", { class: "lede", style: "margin-bottom:20px;color:var(--ink)" }, h("b", {}, "Sample data. "), "Nothing here is real, and settings are locked.")] : []),
      ...(status.dry_run ? [h("p", { class: "lede", style: "margin-bottom:20px;color:var(--ink)" }, h("b", {}, "Practice mode. "), "Suggestions are worked out as usual, but nothing is sent to anyone's phone. Turn it off in Settings when you're happy with them.")] : []),
      ...(status.away_until ? [h("p", { class: "lede", style: "margin-bottom:20px;color:var(--ink)" }, h("b", {}, "Away. "), `Listening and suggestions are paused until ${new Date(status.away_until * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })}. `, h("button", { class: "link", onclick: async () => { await api("away/stop", "POST", {}); toast("Welcome back"); route(); } }, "I'm back"))] : []),
      ...view.nodes.filter(Boolean));
    if (view.after) view.after();
    if (view.poll) timer = setInterval(async () => { if (my === token && !document.hidden && !main.contains(document.activeElement.closest("input,select"))) route(); }, view.poll);
  } catch (e) {
    main.replaceChildren(h("h1", { class: "page-h" }, "Can't load the dashboard"), h("p", { class: "lede" }, e.message));
  }
}
window.addEventListener("hashchange", () => { route(); scrollTo(0, 0); });

/* ------------------------------------------------------------------ day strip */
const LANES = [
  { key: "listening", label: "Listening", color: "var(--c-listen)" },
  { key: "tv", label: "TV on", color: "var(--c-tv)" },
  { key: "guests", label: "Guests around", color: "var(--c-guest)" },
];
function dayStrip(tl) {
  const wrap = h("div", { class: "strip-wrap" });
  const tip = h("div", { class: "tip", role: "presentation" });
  const box = h("div");
  wrap.append(box, tip);
  const span = tl.end - tl.start;
  function draw() {
    const W = Math.max(300, wrap.clientWidth || 900), laneH = 24, gap = 46, top = 8;
    const H = top + (LANES.length + 1) * gap + 26;
    const x = t => ((Math.min(Math.max(t, tl.start), tl.end) - tl.start) / span) * W;
    const svg = S("svg", { class: "strip", viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Today at a glance. A table version is available below." });
    for (let hr = 0; hr <= 24; hr += (W < 600 ? 6 : 3)) {
      const xx = Math.min(Math.max(x(tl.start + hr * 3600), 0.5), W - 0.5);
      svg.append(S("line", { class: "tick", x1: xx, x2: xx, y1: top + 14, y2: H - 22 }));
      const label = hr === 0 || hr === 24 ? "12 am" : hr === 12 ? "12 pm" : (hr % 12) + (hr < 12 ? " am" : " pm");
      if (Math.abs(xx - x(tl.now)) > 44 || tl.now < tl.start || tl.now > tl.end) svg.append(S("text", { x: xx, y: H - 4, "text-anchor": hr === 0 ? "start" : hr === 24 ? "end" : "middle" }, label));
    }
    const show = (ev, html, cx, cy) => {
      tip.replaceChildren(...html); tip.classList.add("on");
      const r = wrap.getBoundingClientRect(); tip.style.left = Math.min(Math.max(cx - r.left, 110), r.width - 110) + "px"; tip.style.top = cy - r.top + "px";
    };
    const hide = () => tip.classList.remove("on");
    LANES.forEach((ln, i) => {
      const y = top + i * gap;
      svg.append(S("text", { class: "lane-label", x: 0, y: y + 11 }, ln.label));
      svg.append(S("rect", { class: "track", x: 0, y: y + 18, width: W, height: laneH, rx: 5 }));
      for (const b of tl.lanes[ln.key]) {
        const paused = b.kind === "paused", x0 = x(b.s), w = Math.max(3, x(b.e) - x0);
        const name = paused ? "Paused" : ln.label;
        const rect = S("rect", { class: "band", x: x0, y: y + 18, width: w, height: laneH, rx: 5, fill: paused ? "var(--accent)" : ln.color, tabindex: 0,
          "aria-label": `${name}, ${time(b.s)} to ${time(b.e)}, ${dur(b.e - b.s)}` });
        const fire = ev => { const r = rect.getBoundingClientRect(); show(ev, [h("b", {}, name), h("small", {}, `${time(b.s)} to ${time(b.e)}`), h("small", {}, dur(b.e - b.s))], r.left + r.width / 2, r.top); };
        rect.addEventListener("mouseenter", fire); rect.addEventListener("focus", fire);
        rect.addEventListener("mouseleave", hide); rect.addEventListener("blur", hide);
        svg.append(rect);
      }
    });
    const my = top + LANES.length * gap;
    svg.append(S("text", { class: "lane-label", x: 0, y: my + 11 }, "Suggestions and commands"));
    svg.append(S("rect", { class: "track", x: 0, y: my + 18, width: W, height: laneH, rx: 5 }));
    for (const m of tl.marks) {
      const cx = x(m.t), cy = my + 18 + laneH / 2;
      const shape = m.kind === "command"
        ? S("circle", { class: "mark", cx, cy, r: 7, fill: "var(--c-cmd)", stroke: "var(--surface)", "stroke-width": 2 })
        : S("rect", { class: "mark", x: cx - 6, y: cy - 6, width: 12, height: 12, fill: "var(--ink)", stroke: "var(--surface)", "stroke-width": 2, transform: `rotate(45 ${cx} ${cy})` });
      const hit = S("g", { tabindex: 0, "aria-label": `${m.kind === "command" ? "Command" : "Suggestion"} at ${time(m.t)}: ${m.label}` }, S("circle", { cx, cy, r: 14, fill: "transparent" }), shape);
      const fire = ev => { const r = hit.getBoundingClientRect(); show(ev, [h("b", {}, m.label), h("small", {}, (m.kind === "command" ? "Voice command" : "Suggestion") + " at " + time(m.t))], r.left + r.width / 2, r.top); };
      hit.addEventListener("mouseenter", fire); hit.addEventListener("focus", fire); hit.addEventListener("mouseleave", hide); hit.addEventListener("blur", hide);
      svg.append(hit);
    }
    if (tl.now >= tl.start && tl.now <= tl.end) {
      svg.append(S("line", { class: "now", x1: x(tl.now), x2: x(tl.now), y1: top + 8, y2: H - 22 }));
      svg.append(S("text", { x: Math.min(Math.max(x(tl.now), 16), W - 16), "text-anchor": "middle", y: H - 4, style: "fill:var(--ink);font-weight:600" }, "Now"));
    }
    box.replaceChildren(svg);
  }
  const ro = new ResizeObserver(draw); ro.observe(wrap); queueMicrotask(draw);
  return wrap;
}
function stripLegend() {
  return h("div", { class: "legend" },
    ...LANES.map(l => h("span", {}, h("span", { class: "sw", style: `background:${l.color}` }), l.label)),
    h("span", {}, h("span", { class: "sw", style: "background:var(--accent)" }), "Paused"),
    h("span", {}, h("span", { class: "dm" }), "Suggestion"),
    h("span", {}, h("span", { class: "ci" }), "Voice command"));
}
function stripTable(tl) {
  const rows = [];
  for (const ln of LANES) for (const b of tl.lanes[ln.key]) rows.push([b.s, b.kind === "paused" ? "Paused" : ln.label, time(b.s), time(b.e), dur(b.e - b.s)]);
  for (const m of tl.marks) rows.push([m.t, m.kind === "command" ? "Voice command" : "Suggestion", time(m.t), "", m.label]);
  rows.sort((a, b) => a[0] - b[0]);
  return h("table", {}, h("thead", {}, h("tr", {}, ...["What", "From", "To", "Length or detail"].map(t => h("th", {}, t)))),
    h("tbody", {}, ...rows.map(r => h("tr", {}, h("td", {}, r[1]), h("td", {}, r[2]), h("td", {}, r[3]), h("td", {}, r[4])))));
}
function withTableToggle(chart, table, label) {
  const tv = h("div", { class: "tableview", hidden: true }, table);
  const btn = h("button", { class: "link", "aria-expanded": "false", onclick: () => {
    tv.hidden = !tv.hidden; btn.setAttribute("aria-expanded", String(!tv.hidden)); btn.textContent = tv.hidden ? "Show as a table" : "Hide the table";
  } }, "Show as a table");
  return [chart, h("div", { style: "margin-top:10px" }, btn), tv];
}

/* ------------------------------------------------------------------ suggestion rows */
const STATUS_TEXT = { sent: "", held: "Saved for tomorrow", accepted: "Added", dismissed: "Skipped", wrong: "Misheard", dryrun: "Would have been sent" };
function sugRow(s, onChange) {
  const open = s.status === "sent";
  const act = (a, msg) => async () => { try { await api(`suggestions/${s.id}/${a}`, "POST", {}); toast(msg); onChange(); } catch (e) { toast(e.message); } };
  return h("div", { class: "srow" },
    h("span", { class: "kd", style: `background:${kcolor(s.kind)}`, role: "presentation" }),
    h("div", {}, h("h3", {}, s.title),
      h("div", { class: "meta row", style: "gap:16px" }, h("span", {}, KIND[s.kind] || s.kind), h("span", {}, ago(s.created)), s.due ? h("span", {}, "Due " + s.due.replace("T", " ")) : null),
      s.body ? h("p", { class: "body" }, s.body) : null),
    h("div", { class: "acts" }, open ? [
      h("button", { class: "btn sm", onclick: act("accept", "Added") }, "Add it"),
      h("button", { class: "btn sm ghost", onclick: act("dismiss", "Skipped") }, "Skip"),
      h("button", { class: "link", style: "align-self:center;padding:0 6px", onclick: act("wrong", "Thanks, it will learn from that") }, "Misheard"),
    ] : h("div", { style: "display:flex;flex-direction:column;align-items:flex-end;gap:6px" },
      h("span", { class: `status ${s.status}` }, STATUS_TEXT[s.status] || s.status), calBit(s, onChange))));
}
function calBit(s, onChange) {
  if (s.on_calendar) return h("a", { class: "link", href: s.cal_link || "#", target: "_blank", rel: "noopener" }, "On the calendar");
  if (s.status !== "accepted" || !status.google) return null;
  const inp = h("input", { type: "datetime-local", "aria-label": "Date and time for " + s.title, hidden: true, value: s.due ? s.due.slice(0, 16) : "", style: "width:auto" });
  const go = h("button", { class: "btn sm", hidden: true, onclick: async e => {
    e.target.disabled = true;
    try { await api("google/event", "POST", { id: s.id, when: inp.value }); toast("Added to the calendar"); onChange(); } catch (err) { toast(err.message); e.target.disabled = false; }
  } }, "Add");
  const open = h("button", { class: "link", "aria-expanded": "false", onclick: () => { inp.hidden = !inp.hidden; go.hidden = inp.hidden; open.setAttribute("aria-expanded", String(!inp.hidden)); } }, "Add to calendar");
  return h("div", { style: "text-align:right" }, open, h("div", { class: "row", style: "margin-top:8px;justify-content:flex-end" }, inp, go));
}
const emptyBox = (title, text) => h("div", { class: "empty" }, h("b", {}, title), text);

/* ------------------------------------------------------------------ Today */
const VIEWS = {};
VIEWS.today = async () => {
  const [tl, open] = await Promise.all([api("timeline"), api("suggestions?status=open")]);
  const st = status, t = st.today;
  let word, line, dot = "";
  const startAt = st.hours.split("-")[0];
  if (!st.alive) { word = "Offline."; dot = "off"; line = "The listener isn't running. The Health page says why and has a Restart button. It also restarts by itself within a few minutes."; }
  else if (st.reason === "paused") { word = "Paused."; dot = "warn"; line = st.paused_until === "indefinite" ? "It stays paused until you resume it." : `Paused until ${time(st.paused_until)}.`; }
  else if (st.reason === "hours") { word = "Resting."; dot = "off"; line = `Listening hours are ${st.hours.replace("-", " to ")}. It wakes up at ${startAt}.`; }
  else if (st.guest_until) { word = "Listening."; line = `Guests are around, so nothing is kept until ${time(st.guest_until)}.`; }
  else { word = "Listening."; line = `${st.tv.on ? "The TV is on, so only your own voices count. " : ""}${t.sent} of ${t.cap} suggestions sent today.`; }
  const hero = h("div", { class: "hero" },
    h("div", {}, h("h1", {}, h("span", { class: `pulse ${dot}`, role: "presentation" }), word), h("p", { class: "state-line" }, line)),
    h("div", { class: "hero-act" }, st.reason === "paused"
      ? h("button", { class: "btn accent", onclick: async () => { await api("resume", "POST", {}); toast("Listening again"); route(); } }, "Resume listening")
      : st.alive ? [h("button", { class: "btn ghost", onclick: async () => { await api("pause", "POST", { minutes: 60 }); toast("Paused for an hour"); route(); } }, "Pause for an hour")] : null));
  const strip = h("section", { style: "margin-top:8px" }, h("h2", {}, "Your day"),
    h("p", { class: "sub" }, "When it listened, when the TV was on, and when guests were around. Hover or tab to a bar for details."),
    ...withTableToggle(h("div", {}, dayStrip(tl), stripLegend()), stripTable(tl)));
  const facts = h("section", {}, h("div", { class: "facts" },
    h("div", { class: "fact" }, h("div", { class: "v mono" }, dur(t.listening_s)), h("div", { class: "l" }, "Listening so far")),
    h("div", { class: "fact" }, h("div", { class: "v mono" }, dur(t.tv_s)), h("div", { class: "l" }, "TV on, treated as background")),
    h("div", { class: "fact" }, h("div", { class: "v mono" }, dur(t.guest_s)), h("div", { class: "l" }, "Guests around, not kept"))));
  const waiting = h("section", {}, h("h2", {}, "Waiting for you"),
    h("p", { class: "sub" }, "The same suggestions were sent to your phone. Answering here works too."),
    open.length ? h("div", {}, ...open.map(s => sugRow(s, route))) : emptyBox("Nothing waiting.", "New ideas show up here and on your phone, never more than " + t.cap + " a day."));
  const hp = st.health || {};
  const healthNote = hp.fail ? h("a", { class: "health-banner", href: "#/health" }, h("b", {}, hp.fail === 1 ? "Something needs fixing. " : `${hp.fail} things need fixing. `), hp.first ? hp.first + " " : "", h("span", { class: "go" }, "Open Health"))
    : !st.alive ? h("a", { class: "health-banner", href: "#/health" }, h("b", {}, "Listening is off. "), h("span", { class: "go" }, "See why on the Health page")) : null;
  return { nodes: [healthNote, hero, h("hr", { class: "rule" }), strip, facts, waiting], poll: 20000 };
};

/* ------------------------------------------------------------------ Suggestions */
let sugFilter = "open";
VIEWS.suggestions = async () => {
  const filters = [["open", "Waiting"], ["", "Everything"], ["accepted", "Added"], ["dismissed", "Skipped"], ["wrong", "Misheard"]];
  const rows = await api("suggestions?limit=100" + (sugFilter ? "&status=" + sugFilter : ""));
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Show" }, ...filters.map(([v, l]) =>
    h("button", { class: "chip", "aria-pressed": String(sugFilter === v), onclick: () => { sugFilter = v; route(); } }, l)));
  return { nodes: [h("h1", { class: "page-h" }, "Suggestions"), h("p", { class: "lede" }, "Everything it has suggested. Your answers teach it what is useful to you."), chips,
    rows.length ? h("div", {}, ...rows.map(s => sugRow(s, route))) : emptyBox("Nothing here yet.", "Suggestions will appear after the next check.")] };
};

/* ------------------------------------------------------------------ Lists */
let listName = "grocery";
const LIST_LABEL = { grocery: "Grocery", gifts: "Gifts", events: "Events", reminders: "Reminders", habits: "Habits" };
const HAS_PLACES = ["grocery", "gifts"];
const GROUPS = [["store", "Store"], ["aisle", "Aisle"], ["status", "Ticked off"], ["none", "None"]];
const view = (() => { let v = { group: "store", store: "all", hideDone: false }; try { Object.assign(v, JSON.parse(localStorage.getItem("listview") || "{}")); } catch (e) { /* ignore */ } return v; })();
const saveView = () => { try { localStorage.setItem("listview", JSON.stringify(view)); } catch (e) { /* ignore */ } };
const aisleKey = a => { a = (a || "").trim(); if (!a) return [2, 0, ""]; const m = /^\d+/.exec(a); return m ? [0, +m[0], a.toLowerCase()] : [1, 0, a.toLowerCase()]; };
const cmp = (x, y) => { for (let i = 0; i < x.length; i++) { if (x[i] < y[i]) return -1; if (x[i] > y[i]) return 1; } return 0; };
const aisleLabel = a => !a ? "No aisle" : /^\d+$/.test(a) ? "Aisle " + a : a;

VIEWS.lists = async () => {
  const all = await api("lists"), meta = all._meta, gs = await api("google/status");
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Lists" }, ...Object.keys(LIST_LABEL).map(n => {
    const open = all[n].filter(i => !i.done).length;
    return h("button", { class: "chip", "aria-pressed": String(n === listName), onclick: () => { listName = n; route(); } }, `${LIST_LABEL[n]} (${open})`);
  }));
  const items = all[listName], places = HAS_PLACES.includes(listName);
  const edit = async (op, i, fields = {}) => {
    try { const r = await api("lists/" + listName, "POST", { op, i, ...fields }); if (r.note && op === "add") toast(r.note); route(); } catch (e) { toast(e.message); }
  };
  const text = h("input", { type: "text", id: "newitem", maxlength: 140, "aria-label": "Add an item", placeholder: "Add something" });
  const store = h("input", { type: "text", id: "newstore", list: "stores", maxlength: 40, "aria-label": "Store, optional", placeholder: "Store, optional", style: "min-width:150px" });
  const aisle = h("input", { type: "text", id: "newaisle", list: "aisles", maxlength: 40, "aria-label": "Aisle, optional", placeholder: "Aisle, optional", style: "min-width:130px" });
  const dl = [h("datalist", { id: "stores" }, ...meta.stores.map(s => h("option", { value: s })))];
  const dla = h("datalist", { id: "aisles" });
  const fillAisles = () => { const k = Object.keys(meta.aisles).find(s => s.toLowerCase() === store.value.trim().toLowerCase()); dla.replaceChildren(...(meta.aisles[k] || []).map(a => h("option", { value: a }))); };
  store.addEventListener("input", fillAisles); fillAisles();
  const form = h("form", { class: "row", style: "margin-bottom:22px", onsubmit: e => { e.preventDefault(); if (text.value.trim()) edit("add", null, { text: text.value, store: store.value, aisle: aisle.value }); } },
    h("div", { class: "grow", style: "min-width:220px" }, text), places ? [h("div", {}, store), h("div", {}, aisle)] : null, h("button", { class: "btn", type: "submit" }, "Add"), ...dl, dla);

  const row = it => {
    const showStore = places && it.store && view.group !== "store", showAisle = places && it.aisle && view.group !== "aisle";
    const line = h("div", { class: "li" + (it.done ? " done" : "") },
      h("input", { type: "checkbox", checked: it.done, "aria-label": it.text, onchange: () => edit("toggle", it.i) }),
      h("span", { class: "t" }, it.text, showStore || showAisle ? h("span", { class: "d", style: "margin-left:12px" }, [showStore ? it.store : null, showAisle ? aisleLabel(it.aisle) : null].filter(Boolean).join("  ")) : null),
      it.date ? h("span", { class: "d" }, it.date) : null,
      places ? h("button", { class: "link", "aria-label": "Edit " + it.text, onclick: () => { const t = h("input", { type: "text", value: it.text, maxlength: 140, "aria-label": "Item" }), st = h("input", { type: "text", value: it.store, list: "stores", maxlength: 40, placeholder: "Store", "aria-label": "Store" }), ai = h("input", { type: "text", value: it.aisle, list: "aisles", maxlength: 40, placeholder: "Aisle", "aria-label": "Aisle" });
        const f = h("form", { class: "li editrow", onsubmit: ev => { ev.preventDefault(); edit("edit", it.i, { text: t.value, store: st.value, aisle: ai.value }); } },
          h("div", { class: "grow" }, t), h("div", {}, st), h("div", {}, ai), h("button", { class: "btn sm", type: "submit" }, "Save"), h("button", { class: "link", type: "button", onclick: () => f.replaceWith(line) }, "Cancel"));
        line.replaceWith(f); st.addEventListener("input", () => { const k = Object.keys(meta.aisles).find(s => s.toLowerCase() === st.value.trim().toLowerCase()); dla.replaceChildren(...(meta.aisles[k] || []).map(a => h("option", { value: a }))); }); t.focus(); } }, "Edit") : null,
      h("button", { class: "link", "aria-label": "Remove " + it.text, onclick: () => edit("remove", it.i) }, "Remove"));
    return line;
  };

  let shown = items.filter(i => !(view.hideDone && i.done));
  if (places && view.store !== "all") shown = shown.filter(i => view.store === "" ? !i.store : i.store === view.store);
  const body = [];
  if (!items.length) body.push(emptyBox("This list is empty.", "Accepted suggestions land here automatically. You can also add your own."));
  else if (!shown.length) body.push(emptyBox("Nothing matches.", "Change the filters above to see the rest."));
  else {
    const inner = (a, b) => (a.done - b.done) || (view.group === "aisle" || view.group === "none" || view.group === "status" ? 0 : cmp(aisleKey(a.aisle), aisleKey(b.aisle))) || a.text.localeCompare(b.text);
    let groups;
    if (!places || view.group === "none") groups = [["", shown]];
    else {
      const by = new Map(), g = view.group;
      for (const it of shown) { const k = g === "store" ? it.store : g === "aisle" ? it.aisle : it.done ? "Ticked off" : "To get"; (by.get(k) || by.set(k, []).get(k)).push(it); }
      let keys = [...by.keys()];
      if (g === "store") keys.sort((a, b) => !a - !b || (meta.stores.indexOf(a) - meta.stores.indexOf(b)));
      else if (g === "aisle") keys.sort((a, b) => cmp(aisleKey(a), aisleKey(b)));
      else keys.sort((a, b) => (a === "Ticked off") - (b === "Ticked off"));
      groups = keys.map(k => [g === "store" ? (k || "No store") : g === "aisle" ? aisleLabel(k) : k, by.get(k)]);
    }
    for (const [label, rows] of groups) {
      rows.sort(view.group === "aisle" ? (a, b) => (a.done - b.done) || a.text.localeCompare(b.text) : inner);
      if (label) body.push(h("h3", { class: "grp" }, label, h("span", { class: "d" }, `${rows.filter(r => !r.done).length} to get`)));
      body.push(h("div", {}, ...rows.map(row)));
    }
  }
  let toolbar = null;
  if (places) {
    const storeSel = h("select", { "aria-label": "Show store", onchange: e => { view.store = e.target.value === "__all" ? "all" : e.target.value === "__none" ? "" : e.target.value; saveView(); route(); } },
      h("option", { value: "__all", selected: view.store === "all" }, "All stores"), ...meta.stores.map(s => h("option", { value: s, selected: view.store === s }, s)), h("option", { value: "__none", selected: view.store === "" }, "No store"));
    toolbar = h("div", { class: "toolbar" },
      h("div", { class: "row", role: "group", "aria-label": "Group by", style: "gap:8px" }, h("span", { class: "d" }, "Group by"), ...GROUPS.map(([v, l]) => h("button", { class: "chip", style: "min-height:34px;padding:3px 12px", "aria-pressed": String(view.group === v), onclick: () => { view.group = v; saveView(); route(); } }, l))),
      h("div", { class: "row", style: "gap:14px" }, storeSel, h("label", { class: "row", style: "gap:8px;margin:0;font-weight:500" }, h("input", { type: "checkbox", checked: view.hideDone, onchange: e => { view.hideDone = e.target.checked; saveView(); route(); } }), "Hide ticked off")));
  }
  const sp = listName === "grocery" ? await api("spending") : null;
  const spendBox = sp && sp.month.items ? h("section", {}, h("h2", {}, "What you've spent"),
    h("p", { class: "sub" }, "Worked out from items you ticked off that have a price. Add prices on the Shop page. Items with no price are counted but not guessed."),
    ...[["Last 7 days", sp.week], ["Last 30 days", sp.month]].map(([t, w]) => h("div", { class: "prow", style: "grid-template-columns:1fr 1.6fr 1fr" },
      h("div", { class: "n" }, t), h("div", { class: "s" }, w.by_store.map(b => `${b.store} $${b.total.toFixed(2)}`).join(", ") || "Nothing bought"),
      h("div", { class: "s" }, `$${w.total.toFixed(2)} on ${w.items - w.unpriced} of ${w.items} items`)))) : null;
  return { nodes: [h("h1", { class: "page-h" }, "Lists"), h("p", { class: "lede" }, "What you accepted, in one place. These are plain files on this laptop, so any app can open them. ", h("a", { href: "#/shop" }, "Open shopping mode")), chips, form, toolbar, ...body, sharePanel(gs, listName), spendBox] };
};


/* ------------------------------------------------------------------ Shop (phone-friendly) */
let shopStore = null;
VIEWS.shop = async () => {
  const all = await api("lists"), items = all.grocery, meta = all._meta;
  const open = items.filter(i => !i.done);
  const stores = [...new Set([...meta.stores, ...open.map(i => i.store).filter(Boolean)])];
  const counts = s => open.filter(i => (i.store || "") === s).length;
  const anyN = open.filter(i => !i.store).length;
  if (shopStore === null || (shopStore !== "" && !stores.includes(shopStore))) shopStore = stores.find(s => counts(s)) || "";
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Store" },
    ...stores.map(s => h("button", { class: "chip", "aria-pressed": String(shopStore === s), onclick: () => { shopStore = s; route(); } }, `${s} (${counts(s)})`)),
    h("button", { class: "chip", "aria-pressed": String(shopStore === ""), onclick: () => { shopStore = ""; route(); } }, `Any store (${anyN})`));
  const mine = items.filter(i => (i.store || "") === shopStore);
  const toGet = mine.filter(i => !i.done), got = mine.filter(i => i.done);
  const tick = async i => { try { await api("lists/grocery", "POST", { op: "toggle", i: i.i }); route(); } catch (e) { toast(e.message); } };
  const priceBox = i => {
    const inp = h("input", { type: "text", inputmode: "decimal", value: i.price != null ? i.price.toFixed(2) : "", placeholder: "$", "aria-label": "Price of " + i.text, style: "width:5.2rem;text-align:right;min-height:44px" });
    inp.addEventListener("change", async () => { try { await api("lists/grocery", "POST", { op: "price", i: i.i, price: inp.value.replace("$", "") }); route(); } catch (e) { toast(e.message); } });
    return inp;
  };
  const row = i => h("div", { class: "shoprow" + (i.done ? " done" : "") },
    h("button", { class: "tick", "aria-pressed": String(i.done), "aria-label": (i.done ? "Put back " : "Got ") + i.text, onclick: () => tick(i) }, i.done ? "✓" : ""),
    h("span", { class: "t" }, i.text), priceBox(i));
  const by = new Map();
  for (const i of toGet) { const k = i.aisle || ""; (by.get(k) || by.set(k, []).get(k)).push(i); }
  const keys = [...by.keys()].sort((a, b) => cmp(aisleKey(a), aisleKey(b)));
  const groups = keys.map(k => h("div", {}, h("h3", { class: "grp" }, aisleLabel(k)), ...by.get(k).sort((a, b) => a.text.localeCompare(b.text)).map(row)));
  const cart = got.reduce((t, i) => t + (i.price || 0), 0), unp = got.filter(i => i.price == null).length;
  const bar = h("div", { class: "cartbar", "aria-live": "polite" }, h("b", {}, `${got.length} of ${mine.length} got`), h("span", {}, cart || got.length ? `  In the cart about $${cart.toFixed(2)}${unp ? `, ${unp} without a price` : ""}` : ""));
  return { nodes: [h("h1", { class: "page-h" }, "Shop"), h("p", { class: "lede" }, "Tap the circle when it's in the cart. Prices are optional, and the last one you typed is remembered for next time."), chips, bar,
    toGet.length ? h("div", {}, ...groups) : emptyBox(mine.length ? "That's everything." : "Nothing on the list for here.", mine.length ? "Everything for this store is in the cart." : "Pick another store above, or add items on the Lists page."),
    got.length ? h("div", {}, h("h3", { class: "grp" }, "In the cart"), ...got.map(row)) : null], poll: 0 };
};

/* ------------------------------------------------------------------ Recipes */
let editingRecipe = null;
VIEWS.recipes = async () => {
  const rs = await api("recipes");
  const rows = rs.length ? h("div", {}, ...rs.map(r => {
    const open = h("div", { hidden: true, style: "margin:4px 0 14px 0" }, h("ul", { class: "ing" }, ...r.ingredients.map(i => h("li", {}, i.item, i.qty ? " - " + i.qty : "", i.store ? "  " + i.store : "", i.staple ? "  pantry basic" : "", r.have.includes(i.item) ? "  already on the list" : ""))), r.notes ? h("p", { class: "sub" }, r.notes) : null);
    const add = h("button", { class: "btn sm", disabled: !r.need.length, onclick: async e => {
      e.target.disabled = true;
      try { const o = await api("recipes/add", "POST", { name: r.name }); toast(o.added.length ? `Added ${o.added.length} to the grocery list` : "Everything is already on the list"); route(); } catch (err) { toast(err.message); e.target.disabled = false; }
    } }, r.need.length ? `Add ${r.need.length} to groceries` : "All on the list");
    return h("div", {}, h("div", { class: "prow", style: "grid-template-columns:1.5fr 1.5fr auto auto" },
      h("div", {}, h("div", { class: "n" }, r.name), h("button", { class: "link", "aria-expanded": "false", onclick: e => { open.hidden = !open.hidden; e.target.setAttribute("aria-expanded", String(!open.hidden)); e.target.textContent = open.hidden ? "Show ingredients" : "Hide ingredients"; } }, "Show ingredients")),
      h("div", { class: "s" }, `${r.ingredients.length} ingredients, ${r.need.length} to buy${r.have.length ? `, ${r.have.length} already on the list` : ""}`),
      add, h("button", { class: "link", onclick: () => { editingRecipe = r; route(); } }, "Edit")), open);
  })) : emptyBox("No recipes yet.", "Save the dishes you cook. Say \"let's make it\" in the kitchen and the missing ingredients are suggested for your grocery list. Recipes Claude suggests are saved here too.");
  const ideas = rs.length ? await api("meals") : [];
  const ideaRows = ideas.length ? h("section", { style: "margin-top:0" }, h("h2", {}, "Ideas for this week"),
    h("p", { class: "sub" }, "Ranked by what's already in your fridge and what needs using up first."),
    ...ideas.slice(0, 4).map(x => h("div", { class: "prow", style: "grid-template-columns:1.2fr 2fr auto" },
      h("div", { class: "n" }, x.name),
      h("div", { class: "s" }, x.uses_soon.length ? `Uses your ${x.uses_soon.map(u => u.label + (u.days < 0 ? " (past its date)" : u.days === 0 ? " (today)" : u.days === 1 ? " (tomorrow)" : ` (in ${u.days} days)`)).join(", ")}. ` : "", x.ready ? "You have everything." : x.need.length ? "Still need: " + x.need.join(", ") + "." : "The rest is on your list.", ),
      h("button", { class: "btn sm", disabled: !x.need.length || status.demo, onclick: async e => { e.target.disabled = true; try { const o = await api("meals/add", "POST", { name: x.name }); toast(o.added.length ? `Added ${o.added.length} to the grocery list` : "Nothing to add"); route(); } catch (err) { toast(err.message); e.target.disabled = false; } } }, x.need.length ? `Add ${x.need.length} missing` : "Nothing to add")))) : null;
  const sec = [ideaRows, h("div", { class: "row", style: "justify-content:space-between;margin:28px 0 6px" }, h("h1", { class: "page-h", style: "margin:0" }, "Recipes"), editingRecipe ? null : h("button", { class: "btn", onclick: () => { editingRecipe = { name: "", ingredients: [{}, {}, {}], notes: "" }; route(); } }, "New recipe")),
    h("p", { class: "lede" }, "When someone says they want to cook something, the ingredients you don't already have are suggested for your grocery list."), editingRecipe ? recipeForm(editingRecipe) : rows];
  return { nodes: sec };
};
function recipeForm(r) {
  const orig = r.name, name = h("input", { type: "text", id: "rname", value: r.name, maxlength: 60, placeholder: "Baked potato soup" });
  const box = h("div", { class: "ingrows" });
  const addRow = (i = {}) => {
    const item = h("input", { type: "text", value: i.item || "", placeholder: "Ingredient", "aria-label": "Ingredient", maxlength: 60 });
    const qty = h("input", { type: "text", value: i.qty || "", placeholder: "Amount", "aria-label": "Amount", maxlength: 30 });
    const st = h("input", { type: "text", value: i.store || "", placeholder: "Store", "aria-label": "Store", maxlength: 40 });
    const sp = h("input", { type: "checkbox", checked: !!i.staple, "aria-label": "Pantry basic" });
    const row = h("div", { class: "ingrow" }, item, qty, st, h("label", { class: "row", style: "gap:6px;margin:0;font-weight:400;white-space:nowrap" }, sp, "Pantry basic"), h("button", { type: "button", class: "link", "aria-label": "Remove ingredient", onclick: () => row.remove() }, "Remove"));
    row.read = () => ({ item: item.value, qty: qty.value, store: st.value, staple: sp.checked });
    box.append(row);
  };
  (r.ingredients.length ? r.ingredients : [{}]).forEach(addRow);
  const paste = h("textarea", { rows: 4, placeholder: "Or paste a list, one per line, like:\n4 large potatoes\nCheddar - 2 cups", "aria-label": "Paste ingredients" });
  const notes = h("textarea", { rows: 3, placeholder: "Notes, optional", "aria-label": "Notes" }, r.notes || "");
  const msg = h("div", { "aria-live": "polite" });
  return h("div", { class: "form", style: "max-width:760px" },
    h("div", {}, h("label", { for: "rname" }, "Name"), name),
    h("div", {}, h("label", {}, "Ingredients"), box, h("div", { class: "row", style: "margin-top:10px" }, h("button", { type: "button", class: "btn ghost sm", onclick: () => addRow() }, "Add ingredient")),
      h("span", { class: "hint" }, "Pantry basics like salt and oil are skipped unless you ask for them. Add a store to send an ingredient to that store on the list.")),
    h("div", {}, paste, h("div", { style: "margin-top:8px" }, h("button", { type: "button", class: "btn ghost sm", onclick: () => {
      for (const line of paste.value.split("\n").map(l => l.trim()).filter(Boolean)) { const [a, ...b] = line.split(" - "); addRow(b.length ? { item: a, qty: b.join(" - ") } : { item: line }); } paste.value = "";
    } }, "Add these"))),
    h("div", {}, notes),
    h("div", { class: "row" }, h("button", { class: "btn", onclick: async e => {
      e.target.disabled = true;
      try { await api("recipes/save", "POST", { name: name.value, old_name: orig, ingredients: [...box.children].map(c => c.read()), notes: notes.value }); toast("Saved"); editingRecipe = null; route(); }
      catch (err) { msg.replaceChildren(h("p", { class: "err" }, err.message)); e.target.disabled = false; }
    } }, "Save recipe"), h("button", { class: "btn ghost", onclick: () => { editingRecipe = null; route(); } }, "Cancel"),
      orig ? h("button", { class: "link bad", onclick: async () => { if (await ask(`Delete ${orig}?`, "The recipe is removed. Items already on your grocery list stay.", "Delete recipe")) { try { await api("recipes/delete", "POST", { name: orig }); toast("Deleted"); editingRecipe = null; route(); } catch (err) { toast(err.message); } } } }, "Delete") : null), msg);
}

function sharePanel(gs, name) {
  const label = gs.lists[name].label, current = new Set(gs.lists[name].people);
  const head = h("h2", {}, "Google Tasks");
  if (!gs.accounts.length) return h("section", {}, head, h("p", { class: "sub" }, `Send the ${label.toLowerCase()} list to Google Tasks so it's on your phone. `, h("a", { href: "#/google" }, "Connect Google first.")));
  const sel = new Set(current);
  const chips = gs.accounts.map(a => {
    const b = h("button", { class: "chip", "aria-pressed": String(sel.has(a.name)), title: a.email, onclick: () => { sel.has(a.name) ? sel.delete(a.name) : sel.add(a.name); b.setAttribute("aria-pressed", String(sel.has(a.name))); } }, a.name);
    return b;
  });
  const save = h("button", { class: "btn", onclick: async e => {
    e.target.disabled = true; const old = e.target.textContent; e.target.textContent = "Sending";
    try {
      const r = await api("google/share", "POST", { list: name, people: [...sel] });
      toast(r.error ? "Sent, with a problem: " + r.error : sel.size ? `Shared with ${sel.size} ${sel.size === 1 ? "person" : "people"}` : "No longer shared"); route();
    } catch (err) { toast(err.message); e.target.disabled = false; e.target.textContent = old; }
  } }, current.size ? "Update" : "Send to Google Tasks");
  return h("section", {}, head,
    h("p", { class: "sub" }, `Choose who gets the ${label.toLowerCase()} list. Each person gets their own copy in their Google Tasks, and ticking an item off anywhere updates every copy. Google Tasks can't share one list between accounts, so this is how it stays together.`),
    h("div", { class: "chips", role: "group", "aria-label": "Share with" }, ...chips), save);
}

/* ------------------------------------------------------------------ People */
VIEWS.people = async () => {
  const p = await api("people");
  const en = p.enroll;
  const recording = en.state === "recording" || en.state === "processing";
  const rows = p.people.length ? h("div", {}, ...p.people.map(x => h("div", { class: "prow" },
    h("div", { class: "n" }, x.name),
    h("div", { class: "s" }, `${x.samples} voice clips`),
    h("div", { class: "s" }, x.last_enrolled ? "Recorded " + new Date(x.last_enrolled * 1000).toLocaleDateString([], { month: "short", day: "numeric" }) : ""),
    h("button", { class: "link bad", onclick: async () => {
      if (await ask(`Forget ${x.name}'s voice?`, "Their voice profile is deleted from this laptop. Past suggestions stay. You can record again any time.", "Forget voice")) {
        try { await api("forget", "POST", { name: x.name }); toast("Voice forgotten"); route(); } catch (e) { toast(e.message); } }
    } }, "Forget"))))
    : emptyBox("No voices yet.", "Record each person for a minute so suggestions can say who wanted what.");
  let quality = null;
  if (p.calibration && p.calibration.separable != null) quality = p.calibration.separable ? "Your voices are easy to tell apart." : "Two voices sound alike. Record a bit more of each, in the kitchen if you can.";
  else if (p.people.length === 1) quality = "With one voice enrolled, everyone else is treated as a guest.";
  const name = h("input", { type: "text", id: "ename", maxlength: 20, placeholder: "First name", disabled: recording, "aria-describedby": "ehint" });
  const msg = h("div", { "aria-live": "polite" });
  if (en.state === "error") msg.append(h("p", { class: "err" }, en.message));
  if (en.state === "done") msg.append(h("p", { class: "ok" }, en.message));
  const bar = recording ? h("div", {}, h("p", { style: "margin-top:14px" }, en.state === "processing" ? "Saving the voice profile." : `Recording ${en.name}. Keep talking naturally, or read anything out loud.`),
    h("div", { class: "progress", role: "progressbar", "aria-valuenow": en.elapsed, "aria-valuemin": 0, "aria-valuemax": en.total }, h("i", { style: `width:${Math.min(100, en.elapsed / en.total * 100)}%` }))) : null;
  const form = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault();
    try { await api("enroll", "POST", { name: name.value, seconds: 60 }); route(); } catch (err) { toast(err.message); }
  } },
    h("div", {}, h("label", { for: "ename" }, "Add or re-record a voice"), name,
      h("span", { class: "hint", id: "ehint" }, "Takes about a minute. Use the laptop's microphone from where you'd normally stand in the kitchen.")),
    h("div", {}, h("button", { class: "btn", type: "submit", disabled: recording }, recording ? "Recording" : "Record for a minute")), bar, msg);
  const note = h("section", {}, h("h2", {}, "How voices are stored"),
    h("p", { class: "sub" }, "Only a short numeric fingerprint of each voice is kept, on this laptop. No recordings are saved. A voice fingerprint counts as biometric data in some states, so only enroll people who agreed to it."));
  return { nodes: [h("h1", { class: "page-h" }, "People"), h("p", { class: "lede" }, "Who the kitchen knows. Anyone else is treated as a guest."),
    quality ? h("p", { class: "big", style: "margin-bottom:28px" }, quality) : null, rows, h("section", {}, form), note], poll: recording ? 1500 : 0 };
};

/* ------------------------------------------------------------------ Devices and voice */
const order = (types, pref) => [...pref.filter(t => types.includes(t)), ...types.filter(t => !pref.includes(t))];
VIEWS.devices = async () => {
  const d = await api("devices");
  const w = d.wake;
  const phrase = h("input", { type: "text", id: "wake", value: w.phrase, maxlength: 40, placeholder: "for example: hey kitchen" });
  const aliases = h("input", { type: "text", id: "walias", value: w.aliases.join(", "), placeholder: "optional, separated by commas" });
  const wakeForm = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault();
    try { await api("wake/set", "POST", { phrase: phrase.value, aliases: aliases.value.split(",").map(s => s.trim()).filter(Boolean), enabled: true }); toast("Wake phrase saved"); route(); } catch (err) { toast(err.message); }
  } },
    h("div", {}, h("label", { for: "wake" }, "Wake phrase"), phrase, h("span", { class: "hint" }, "Say it before a command, like “" + (w.phrase || "hey kitchen") + ", turn on the TV”. Any word or phrase works.")),
    h("div", {}, h("label", { for: "walias" }, "Also accept"), aliases, h("span", { class: "hint" }, "Add spellings it mishears, so they count too.")),
    h("div", { class: "row" }, h("button", { class: "btn", type: "submit" }, "Save phrase"),
      w.enabled ? h("button", { type: "button", class: "btn ghost", onclick: async () => { await api("wake/set", "POST", { enabled: false }); toast("Voice commands off"); route(); } }, "Turn voice commands off") : h("span", { class: "s", style: "color:var(--ink2)" }, "Voice commands are off.")));
  const tryIn = h("input", { type: "text", id: "tryit", placeholder: "Type what you would say", "aria-label": "Type what you would say" });
  const tryOut = h("p", { style: "margin-top:12px", "aria-live": "polite" });
  const tryForm = h("form", { class: "row", style: "max-width:560px;margin-top:20px", onsubmit: async e => {
    e.preventDefault();
    const r = await api("wake/test", "POST", { text: tryIn.value });
    tryOut.textContent = !r.wake ? "That wouldn't wake it. The phrase has to come first." : !r.understood ? "It heard the phrase but didn't understand the request." :
      r.device ? `It would turn ${r.device} ${r.on ? "on" : "off"}.` : `It heard “${r.spoken}”, but no device has that name.`;
  } }, h("div", { class: "grow" }, tryIn), h("button", { class: "btn ghost", type: "submit" }, "Try it"));
  const ap = await api("approvals"), sp = await api("speech");
  const speechSection = h("section", {}, h("h2", {}, "Spoken replies"),
    h("p", { class: "sub" }, `The kitchen can answer out loud through this laptop's speakers, like "Done, the TV is on". It stays quiet outside ${sp.hours.replace("-", " to ")}, and it ignores the microphone while it talks so it never answers itself. Replies still go to your phone either way.`),
    h("div", { class: "row", style: "margin:10px 0" }, h("span", {}, sp.enabled ? "Spoken replies are on." : "Spoken replies are off."),
      h("button", { class: "btn" + (sp.enabled ? " ghost" : ""), disabled: status.demo, onclick: async () => { await api("speech/set", "POST", { enabled: !sp.enabled }); toast(sp.enabled ? "Spoken replies off" : "Spoken replies on"); route(); } }, sp.enabled ? "Turn off" : "Turn on"),
      h("button", { class: "btn ghost", disabled: status.demo, onclick: async e => { e.target.disabled = true; try { const r = await api("speech/test", "POST", {}); toast(r.ok ? "Did you hear that?" : "Nothing to say"); } catch (err) { toast(err.message); } e.target.disabled = false; } }, "Test the voice")),
    h("label", { class: "row", style: "gap:8px;margin:8px 0;font-weight:500" }, h("input", { type: "checkbox", checked: sp.suggestions, disabled: status.demo, onchange: async e => { await api("speech/set", "POST", { suggestions: e.target.checked }); toast(e.target.checked ? "New suggestions will be read aloud" : "Suggestions stay silent"); route(); } }), "Also read new suggestions aloud"),
    h("p", { class: "sub" }, "Suggestions are never read aloud when guests are around, while listening is paused, or if they're a gift or hidden from someone. Speed, volume and hours are in Settings."),
    sp.voices.length ? h("p", { class: "sub" }, "Voices installed on this computer: " + sp.voices.join(", ") + ". Set one with speech.voice in config.local.toml.") : null);
  const rm = (path, name) => async () => { if (await ask(`Remove ${name}?`, "It stops being used right away. You can add it again.", "Remove")) { try { await api(path, "POST", { name }); toast("Removed"); route(); } catch (e) { toast(e.message); } } };
  const tvOut = h("div", { "aria-live": "polite" });
  const tvRows = d.tv_sources.length ? h("div", {}, ...d.tv_sources.map(s => h("div", { class: "prow" },
    h("div", { class: "n" }, s.name), h("div", { class: "s" }, s.type), h("div", { class: "s mono" }, s.where),
    h("button", { class: "link bad", onclick: rm("tv/remove", s.name) }, "Remove"))))
    : emptyBox("No TV connected.", "Add one below so the TV counts as background noise instead of people talking.");
  const devRows = d.devices.length ? h("div", {}, ...d.devices.map(s => h("div", { class: "prow" },
    h("div", { class: "n" }, s.name), h("div", { class: "s" }, s.type + (s.protected ? ", needs PIN" : "")), h("div", { class: "s mono" }, s.where),
    h("button", { class: "link bad", onclick: rm("device/remove", s.name) }, "Remove")))) : emptyBox("No other devices.", "Lights, plugs, fans, blinds and the thermostat you add here can be controlled by voice. Locks, doors, alarms, cameras and the oven are added separately, below.");
  const addForm = (kind, types, title, endpoint, help) => {
    const type = h("select", { id: kind + "t", "aria-label": "Type" }, ...types.map(t => h("option", { value: t }, t)));
    const nm = h("input", { type: "text", id: kind + "n", maxlength: 30, placeholder: "Name, like living room TV" });
    const ad = h("input", { type: "text", id: kind + "a", placeholder: "Address, like 192.168.1.40" });
    const al = kind === "dev" ? h("input", { type: "text", placeholder: "Other names you say, optional" }) : null;
    const haurl = h("input", { type: "text", placeholder: "Home Assistant address, like http://homeassistant.local:8123", "aria-label": "Home Assistant address", hidden: true });
    const key = t => ({ homeassistant: "entity", http: "url", command: "cmd" }[t] || "host");
    const hint = h("span", { class: "hint" }, help);
    type.addEventListener("change", () => { haurl.hidden = type.value !== "homeassistant"; ad.placeholder = { homeassistant: "Entity, like media_player.tv", http: "Web address", command: "Command to run" }[type.value] || "Address, like 192.168.1.40"; });
    const err = h("p", { class: "err", hidden: true });
    return h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); err.hidden = true;
      try { await api(endpoint, "POST", { type: type.value, name: nm.value, [key(type.value)]: ad.value, url: type.value === "homeassistant" ? haurl.value : undefined, aliases: al ? al.value : undefined }); toast("Added"); route(); }
      catch (x) { err.textContent = x.message; err.hidden = false; }
    } }, h("h3", {}, title), h("div", {}, h("label", { for: kind + "t" }, "Type"), type), h("div", {}, h("label", { for: kind + "n" }, "Name"), nm),
      h("div", {}, h("label", { for: kind + "a" }, "Address"), ad, haurl, hint), al ? h("div", {}, h("label", {}, "Also called"), al) : null, err, h("div", {}, h("button", { class: "btn", type: "submit" }, "Add")));
  };
  const check = h("button", { class: "btn ghost sm", disabled: !d.tv_sources.length, onclick: async e => {
    e.target.disabled = true; tvOut.replaceChildren(h("p", { class: "s" }, "Checking."));
    try { const r = await api("tv/test", "POST", {}); tvOut.replaceChildren(...r.results.map(x => h("p", { style: "margin-top:6px" }, `${x.name}: ${x.on === null ? "couldn't be reached" : x.on ? "on" : "off"}${x.muted ? ", muted" : ""}${x.detail ? ". " + x.detail : ""}`))); }
    catch (err) { tvOut.replaceChildren(h("p", { class: "err" }, err.message)); }
    e.target.disabled = false;
  } }, "Check now");
  return { nodes: [h("h1", { class: "page-h" }, "Devices and voice"), h("p", { class: "lede" }, "Connect the TV, and say what you want done."),
    h("section", { style: "margin-top:0" }, h("h2", {}, "Voice commands"), h("p", { class: "sub" }, "Only enrolled voices can give commands. Lights, blinds, the thermostat and the TV just work. Locks, garage doors and alarms also need your PIN on your phone, see below."), wakeForm, tryForm, tryOut),
    h("section", {}, h("div", { class: "row", style: "justify-content:space-between" }, h("h2", {}, "TV and sensors"), check), h("p", { class: "sub" }, "The kitchen uses these to know when the TV is on."), tvRows, tvOut,
      h("div", { style: "margin-top:28px" }, addForm("tv", order(d.source_types, ["roku", "samsung", "shelly", "tasmota", "homeassistant", "http", "tcp", "command"]), "Add a TV or sensor", "tv/add", "Find the address in your router's device list or the TV's network settings."))),
    speechSection,
    protectedSection(ap, d),
    h("section", {}, h("h2", {}, "Things you can control"), h("p", { class: "sub" }, "Your TV is controlled too when its source supports it: " + (d.controllable.includes("tv") ? "yes." : "not yet.")), devRows,
      h("div", { style: "margin-top:28px" }, addForm("dev", order(d.device_types, ["shelly", "tasmota", "homeassistant", "roku", "samsung", "http", "command"]), "Add a device", "device/add", "Smart plugs, lights and fans work well."))) ] };
};


function protectedSection(ap, d) {
  const demo = status.demo;
  const state = ap.problem ? h("p", { class: "err" }, ap.problem) : h("p", { class: "ok" }, "Ready. Unlocking by voice sends a PIN request to your phone.");
  const url = h("input", { type: "text", id: "apurl", value: ap.base_url, placeholder: "http://192.168.1.20:8766", "aria-label": "Phone address" });
  const addr = h("form", { class: "form", style: "max-width:560px", onsubmit: async e => {
    e.preventDefault();
    try { const r = await api("approvals", "POST", { base_url: url.value, enabled: true }); toast(r.restart); route(); } catch (err) { toast(err.message); }
  } }, h("div", {}, h("label", { for: "apurl" }, "Address your phone uses to reach this computer"), url,
    h("span", { class: "hint" }, `This computer's address on your home Wi-Fi, then :${ap.port}. Only the one-time approval page is served there. Use a private network or VPN such as Tailscale if you want it to work away from home.`)),
    h("div", {}, h("button", { class: "btn", type: "submit", disabled: demo }, ap.enabled ? "Save address" : "Save and turn on")));
  const cur = h("input", { type: "password", inputmode: "numeric", autocomplete: "off", maxlength: 12, "aria-label": "Current PIN", hidden: !ap.pin_set, placeholder: "Current PIN" });
  const pin = h("input", { type: "password", inputmode: "numeric", autocomplete: "off", maxlength: 12, "aria-label": "New PIN", placeholder: "6 to 12 digits" });
  const pinForm = h("form", { class: "form", style: "max-width:560px", onsubmit: async e => {
    e.preventDefault();
    try { await api("pin", "POST", { pin: pin.value, current: cur.value }); toast("PIN saved"); route(); } catch (err) { toast(err.message); }
  } }, h("div", {}, h("label", {}, ap.pin_set ? "Change your PIN" : "Choose a PIN"), cur, pin,
    h("span", { class: "hint" }, "Kept only as a scrambled value in Windows Credential Manager. Three wrong tries lock approvals for 15 minutes.")),
    h("div", {}, h("button", { class: "btn", type: "submit", disabled: demo }, ap.pin_set ? "Change PIN" : "Save PIN")));
  const type = h("select", { "aria-label": "Type" }, h("option", { value: "homeassistant" }, "Home Assistant"));
  const nm = h("input", { type: "text", maxlength: 30, placeholder: "Name, like front door", "aria-label": "Name" });
  const ent = h("input", { type: "text", placeholder: "lock.front_door", "aria-label": "Entity" });
  const hau = h("input", { type: "text", placeholder: "http://homeassistant.local:8123", "aria-label": "Home Assistant address" });
  const err = h("p", { class: "err", hidden: true });
  const addP = h("form", { class: "form", style: "max-width:560px", onsubmit: async e => {
    e.preventDefault(); err.hidden = true;
    try { await api("device/add", "POST", { type: "homeassistant", name: nm.value, entity: ent.value, url: hau.value, protected: true }); toast("Added"); route(); }
    catch (x) { err.textContent = x.message; err.hidden = false; }
  } }, h("h3", {}, "Add a lock, garage door or alarm"), h("div", {}, h("label", {}, "Name"), nm), h("div", {}, h("label", {}, "Home Assistant entity"), ent,
    h("span", { class: "hint" }, "Like lock.front_door, cover.garage_door or alarm_control_panel.home. Locking, closing and arming work by voice alone. Unlocking, opening and disarming wait for your PIN.")),
    h("div", {}, h("label", {}, "Home Assistant address"), hau), err, h("div", {}, h("button", { class: "btn", type: "submit", disabled: demo }, "Add protected device")));
  const hist = ap.recent.length ? h("div", {}, ...ap.recent.map(r => h("div", { class: "prow", style: "grid-template-columns:1.6fr 1fr 1fr" },
    h("div", {}, cap(r.what)), h("div", { class: "s" }, dayTime(r.ts) + (r.who ? ", " + r.who : "")),
    h("div", { class: "s" }, ({ approved: "Approved", denied: "Cancelled", expired: "Expired", cancelled: "Locked out", replaced: "Replaced" })[r.status] || "Waiting")))) : emptyBox("No requests yet.", "Each time something asks for a PIN it's listed here.");
  return h("section", {}, h("h2", {}, "Locks, doors and alarms"),
    h("p", { class: "sub" }, "A voice is never enough for these. When someone says “unlock the front door”, your phone gets a one-time link, and the door moves only after you enter your PIN there. The link works once and expires in 2 minutes. Locking, closing and arming need no PIN."),
    state, ap.protected.length ? h("p", { class: "sub" }, "Protected: " + ap.protected.join(", ")) : null,
    h("div", { style: "margin-top:20px" }, pinForm), h("div", { style: "margin-top:28px" }, addr), h("div", { style: "margin-top:28px" }, addP),
    h("h3", { style: "margin-top:28px" }, "Recent requests"), hist,
    h("p", { class: "sub", style: "margin-top:18px" }, "Voices can be copied, so the PIN is what keeps this safe. Use a PIN nobody can guess, and never say it aloud near the microphone."));
}

/* ------------------------------------------------------------------ Learning */
VIEWS.phone = async () => {
  const ph = await api("phone"), demo = status.demo;
  const addr = h("input", { type: "text", id: "phurl", value: ph.url, placeholder: ph.address || "http://100.101.102.103:8767", "aria-label": "Address the phone uses" });
  const mode = h("select", { id: "phmode", "aria-label": "How messages reach phones" }, ...Object.entries({
    auto: "Kitchen app where it's installed, otherwise ntfy", both: "Both the Kitchen app and ntfy", app: "Kitchen app only", ntfy: "ntfy only" })
    .map(([v, l]) => h("option", { value: v, selected: v === ph.delivery }, l)));
  const settings = h("form", { class: "form", style: "max-width:560px", onsubmit: async e => {
    e.preventDefault();
    try { const r = await api("phone", "POST", { url: addr.value, delivery: mode.value, enabled: true }); toast(r.restart); route(); } catch (err) { toast(err.message); }
  } }, h("div", {}, h("label", { for: "phurl" }, "Address the phone uses to reach this computer"), addr,
    h("span", { class: "hint" }, `Leave blank to use ${ph.address || "this computer's address"} on your home Wi-Fi. To reach it away from home, install Tailscale on this computer and your phone, and enter this computer's Tailscale address here, like http://100.101.102.103:${ph.port}.`)),
    h("div", {}, h("label", { for: "phmode" }, "How messages reach phones"), mode),
    h("div", {}, h("button", { class: "btn", type: "submit", disabled: demo }, ph.enabled ? "Save" : "Save and turn on")));
  const who = h("select", { id: "phwho", "aria-label": "Whose phone" }, h("option", { value: "" }, "Everyone (shared phone)"), ...ph.people.map(n => h("option", { value: n }, n)));
  const codeOut = h("div", { "aria-live": "polite", style: "margin-top:12px" });
  const pairForm = h("form", { class: "row", style: "max-width:560px", onsubmit: async e => {
    e.preventDefault();
    try {
      const r = await api("phone/code", "POST", { person: who.value });
      codeOut.replaceChildren(h("p", { style: "font-size:2rem;letter-spacing:.2em;font-weight:700;margin:0" }, r.code), h("p", { class: "hint" }, "Type this into the Kitchen app on the phone. It works once and expires in 10 minutes."));
    } catch (err) { toast(err.message); }
  } }, h("div", { class: "grow" }, who), h("button", { class: "btn", type: "submit", disabled: demo || !ph.enabled }, "Make a pairing code"));
  const rows = ph.devices.length ? ph.devices.map(d => h("div", { class: "row", style: "justify-content:space-between;padding:8px 0;border-top:1px solid var(--line)" },
    h("span", {}, h("b", {}, d.name), ` for ${d.person || "everyone"} · last seen ${ago(d.last_seen)}`),
    h("button", { class: "btn ghost sm", disabled: demo, onclick: async () => { if (!await ask("Remove this phone?", "It stops getting messages and can't answer them. Pair it again to bring it back.", "Remove")) return; await api("phone/remove", "POST", { id: d.id }); route(); } }, "Remove")))
    : [h("p", { class: "sub" }, "No phones are paired yet.")];
  return { nodes: [h("h1", { class: "page-h" }, "Phone"),
    h("p", { class: "lede" }, "The Kitchen app gets suggestions and approvals straight from this computer, with no other service in between. Add it, Skip and Misheard buttons work from the notification, and PIN approvals are entered in the app."),
    h("section", {}, h("h2", {}, "Connection"), settings),
    h("section", {}, h("h2", {}, "Pair a phone"), pairForm, codeOut),
    h("section", {}, h("h2", {}, "Paired phones"), ...rows)] };
};

VIEWS.learning = async () => {
  const i = await api("insights");
  const L = i.learning, a = i.answers;
  const total = a.accepted + a.dismissed + a.wrong;
  const lead = i.accept_rate == null ? "It's still getting to know you." : `You've kept ${pct(i.accept_rate)} of the suggestions you answered.`;
  const brain = L.mode === "auto" ? (L.brain_now === "claude" ? "Claude is doing the thinking for now. The local model takes over once it matches Claude's accuracy." : "The local model is doing most of the thinking, with Claude spot-checking.")
    : L.mode === "claude" ? "Claude does all the thinking." : "The local model does all the thinking.";
  const filter = L.filter_trained ? `The local filter was updated ${ago(L.filter_updated)}.` : `The local filter starts working after ${L.needed} answered examples.`;
  const chart = barChart(i);
  const trainBtn = h("button", { class: "btn ghost", onclick: async e => { e.target.disabled = true; try { const r = await api("train", "POST", {}); toast(r.trained ? "Local filter updated" : "Not enough examples yet"); route(); } catch (err) { toast(err.message); e.target.disabled = false; } } }, "Train the local filter now");
  return { nodes: [h("h1", { class: "page-h" }, "Learning"), h("p", { class: "big", style: "margin-bottom:8px" }, lead),
    h("p", { class: "lede" }, total ? `${a.accepted} added, ${a.dismissed} skipped and ${a.wrong} marked misheard in the last 30 days.` : "Answer a few suggestions and this page fills in."),
    h("hr", { class: "rule" }),
    h("section", { style: "margin-top:36px" }, h("h2", {}, "Suggestions sent, last 14 days"), h("p", { class: "sub" }, "By kind. Hover or tab to a day for the breakdown."), ...withTableToggle(chart.node, chart.table)),
    h("section", {}, h("h2", {}, "Who does the thinking"), h("p", { class: "sub" }, brain),
      h("dl", { class: "kv" },
        h("dt", {}, "Claude, recent accept rate"), h("dd", {}, L.claude.rate == null ? "Not enough yet" : `${pct(L.claude.rate)} of ${L.claude.n}`),
        h("dt", {}, "Local model, recent accept rate"), h("dd", {}, L.local.rate == null ? "Not enough yet" : `${pct(L.local.rate)} of ${L.local.n}`),
        h("dt", {}, "Examples learned"), h("dd", {}, `${L.examples} of ${L.needed} needed (${L.relevant} useful, ${L.not_relevant} not)`)),
      h("div", { class: "progress", role: "progressbar", "aria-label": "Examples learned", "aria-valuenow": L.examples, "aria-valuemin": 0, "aria-valuemax": L.needed, style: "margin-bottom:16px" }, h("i", { style: `width:${Math.min(100, L.examples / L.needed * 100)}%` })),
      h("p", { class: "sub" }, filter), trainBtn),
    h("section", {}, h("h2", {}, "Things you keep mentioning"), h("p", { class: "sub" }, "Topics that came up on three or more days. A habit tip is suggested for each."),
      i.recurring.length ? h("div", {}, ...i.recurring.map(r => h("div", { class: "li" }, h("span", { class: "t" }, r.key), h("span", { class: "d" }, `${r.days} days`)))) : emptyBox("Nothing repeating.", "That's a good sign."))] };
};
function barChart(i) {
  const wrap = h("div", { class: "strip-wrap bars" }), tip = h("div", { class: "tip" }), box = h("div");
  wrap.append(box, tip);
  const totals = i.days.map(d => i.kinds.reduce((s, k) => s + i.per_day[d][k], 0));
  const max = Math.max(3, ...totals);
  const fmt = d => new Date(d + "T12:00").toLocaleDateString([], { month: "short", day: "numeric" });
  function draw() {
    const W = Math.max(300, wrap.clientWidth || 900), H = 240, padL = 26, padB = 28, padT = 10;
    const ph = H - padB - padT, cw = (W - padL) / i.days.length, bw = Math.min(34, cw * 0.62);
    const svg = S("svg", { class: "bars", viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Suggestions per day by kind. A table version is available below." });
    for (let v = 0; v <= max; v += max > 6 ? 2 : 1) {
      const y = padT + ph - (v / max) * ph;
      svg.append(S("line", { class: "grid", x1: padL, x2: W, y1: y, y2: y }), S("text", { x: padL - 8, y: y + 4, "text-anchor": "end" }, v));
    }
    i.days.forEach((d, n) => {
      const cx = padL + n * cw + cw / 2; let y = padT + ph;
      const g = S("g", { tabindex: 0, "aria-label": `${fmt(d)}: ${totals[n]} suggestions` });
      g.append(S("rect", { x: cx - cw / 2, y: padT, width: cw, height: ph + 2, fill: "transparent" }));
      i.kinds.forEach(k => {
        const c = i.per_day[d][k]; if (!c) return;
        const hh = (c / max) * ph; y -= hh;
        g.append(S("rect", { x: cx - bw / 2, y: y + 1, width: bw, height: Math.max(1, hh - 2), rx: 3, fill: kcolor(k) }));
      });
      const fire = () => { const r = g.getBoundingClientRect(), w = wrap.getBoundingClientRect();
        tip.replaceChildren(h("b", {}, fmt(d)), ...(totals[n] ? i.kinds.filter(k => i.per_day[d][k]).map(k => h("small", {}, `${KIND[k]}: ${i.per_day[d][k]}`)) : [h("small", {}, "None sent")]));
        tip.classList.add("on"); tip.style.left = Math.min(Math.max(r.left + r.width / 2 - w.left, 100), w.width - 100) + "px"; tip.style.top = Math.max(r.top, w.top + 60) - w.top + "px"; };
      g.addEventListener("mouseenter", fire); g.addEventListener("focus", fire);
      g.addEventListener("mouseleave", () => tip.classList.remove("on")); g.addEventListener("blur", () => tip.classList.remove("on"));
      svg.append(g);
      if (n % 2 === (i.days.length - 1) % 2) svg.append(S("text", { x: cx, y: H - 8, "text-anchor": "middle" }, fmt(d)));
    });
    box.replaceChildren(svg);
  }
  new ResizeObserver(draw).observe(wrap); queueMicrotask(draw);
  const legend = h("div", { class: "legend" }, ...i.kinds.map(k => h("span", {}, h("span", { class: "sw", style: `background:${kcolor(k)}` }), KIND[k])));
  const table = h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Day"), ...i.kinds.map(k => h("th", { class: "num" }, KIND[k])))),
    h("tbody", {}, ...i.days.map(d => h("tr", {}, h("td", {}, fmt(d)), ...i.kinds.map(k => h("td", { class: "num" }, i.per_day[d][k] || "")))))) ;
  return { node: h("div", {}, wrap, legend), table };
}

/* ------------------------------------------------------------------ Privacy and settings */
VIEWS.settings = async () => {
  const [sets, sto] = await Promise.all([api("settings"), api("storage")]);
  const inputs = {};
  const rows = sets.map(s => {
    let c;
    if (s.kind === "choice") c = h("select", { id: s.key }, ...Object.entries(s.options).map(([v, l]) => h("option", { value: v, selected: v === s.value }, l)));
    else if (s.kind === "bool") c = h("select", { id: s.key }, h("option", { value: "1", selected: !!s.value }, "Yes"), h("option", { value: "", selected: !s.value }, "No"));
    else if (s.kind === "int") c = h("input", { type: "number", id: s.key, value: s.value, min: s.min, max: s.max });
    else c = h("input", { type: "text", id: s.key, value: s.value, maxlength: s.max_len || 40 });
    inputs[s.key] = [s, c];
    return h("div", { class: "set" }, h("div", {}, h("label", { for: s.key }, s.label), s.help ? h("span", { class: "hint" }, s.help) : null), c);
  });
  const msg = h("div", { "aria-live": "polite" });
  const save = h("button", { class: "btn", onclick: async () => {
    const body = {};
    for (const [k, [s, c]] of Object.entries(inputs)) body[k] = s.kind === "bool" ? c.value === "1" : s.kind === "int" ? c.value : c.value;
    try {
      const r = await api("settings", "POST", body); msg.replaceChildren();
      if (r.restart_needed) msg.append(h("p", { class: "ok" }, "Saved. Listening hours and voice options apply after the listener restarts."), h("button", { class: "btn ghost sm", style: "margin-top:8px", onclick: async () => { try { await api("restart", "POST", {}); toast("Listener restarting"); } catch (e) { toast(e.message); } } }, "Restart the listener"));
      else msg.append(h("p", { class: "ok" }, "Saved."));
    } catch (e) { msg.replaceChildren(h("p", { class: "err" }, e.message)); }
  } }, "Save settings");
  const del = (what, title, text, ok) => async () => {
    if (!await ask(title, text, ok)) return;
    try { const r = await api("privacy-delete", "POST", { what, confirm: true }); toast(`Deleted ${r.deleted} items`); route(); } catch (e) { toast(e.message); }
  };
  const aw = await api("away"), bk = await api("backup"), pv = await api("briefing");
  const until = h("input", { type: "date", id: "awayuntil", "aria-label": "The day you're back" });
  const chosen = new Set(aw.chosen);
  const devChips = aw.eligible.length ? h("div", { class: "chips", role: "group", "aria-label": "Lights and blinds that move while you're away" }, ...aw.eligible.map(d => {
    const b = h("button", { class: "chip", "aria-pressed": String(chosen.has(d.name)), onclick: async () => { chosen.has(d.name) ? chosen.delete(d.name) : chosen.add(d.name); b.setAttribute("aria-pressed", String(chosen.has(d.name))); try { await api("away/devices", "POST", { names: [...chosen] }); } catch (e) { toast(e.message); } } }, `${d.name} (${d.kind})`);
    return b;
  })) : h("p", { class: "sub" }, "No lights or blinds are set up yet. Add them on the Devices page.");
  const awaySection = h("section", {}, h("h2", {}, "Away mode"),
    h("p", { class: "sub" }, "Going away? Listening and suggestions pause until you're back, and the lights and blinds you pick here move around in the evening and morning so the house looks lived in. Locks, doors and alarms are never touched."),
    aw.active ? h("div", { class: "row" }, h("span", {}, "Away until " + new Date(aw.until * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }) + "."), h("button", { class: "btn", onclick: async () => { await api("away/stop", "POST", {}); toast("Welcome back"); route(); } }, "I'm back"))
      : h("div", { class: "row" }, h("div", {}, h("label", { for: "awayuntil" }, "Back on"), until), h("button", { class: "btn", disabled: status.demo, onclick: async () => { try { await api("away/start", "POST", { until: until.value }); toast("Away mode on"); route(); } catch (e) { toast(e.message); } } }, "Start away mode")),
    h("div", { style: "margin-top:16px" }, h("h3", {}, "Move around while I'm away"), devChips));
  const previewSection = h("section", {}, h("h2", {}, "What the summaries say right now"),
    h("p", { class: "sub" }, "Both come from what's on this computer. Nothing is sent to Claude to write them."),
    h("h3", {}, "Morning message"), h("p", { style: "white-space:pre-line" }, pv.morning.body),
    h("h3", { style: "margin-top:16px" }, "Weekly summary"), h("p", { style: "white-space:pre-line" }, pv.week.body));
  const backupSection = h("section", {}, h("h2", {}, "Backup"),
    h("p", { class: "sub" }, "Everything it has learned, plus your lists and recipes, in one file. A copy is made about once a week and the last six are kept. Your API key, Google sign-ins and approval PIN are not in it, so a lost backup can't open your doors."),
    h("p", { class: "sub" }, bk.last ? "Last backup " + ago(bk.last) + "." : "No backup yet."),
    h("div", { class: "row" }, h("button", { class: "btn", disabled: status.demo, onclick: async e => { e.target.disabled = true; try { const r = await api("backup/make", "POST", {}); toast("Backup saved"); location.href = "/api/backup/download?name=" + encodeURIComponent(r.name); route(); } catch (err) { toast(err.message); e.target.disabled = false; } } }, "Back up now"),
      bk.files.length ? h("a", { class: "btn ghost", href: "/api/backup/download?name=" + encodeURIComponent(bk.files[0]) }, "Download the latest") : null),
    h("p", { class: "sub", style: "margin-top:10px" }, "To restore on a new computer: python -m kitchen restore FILE.zip"));
  const drow = (title, text, btn, fn) => h("div", { class: "set" }, h("div", {}, h("b", {}, title), h("span", { class: "hint" }, text)), h("div", {}, h("button", { class: "btn ghost sm", onclick: fn }, btn)));
  return { nodes: [h("h1", { class: "page-h" }, "Privacy and settings"),
    h("p", { class: "lede" }, "Audio is never saved. Heard text stays on this laptop and is deleted after " + sto.retention_days + " days. This dashboard shows counts and suggestions only, never what was said."),
    h("section", { style: "margin-top:0" }, h("h2", {}, "Settings"), h("div", { style: "margin-top:14px" }, ...rows), h("div", { style: "margin-top:20px" }, save, msg)),
    awaySection, previewSection, backupSection,
    h("section", {}, h("h2", {}, "What's stored"),
      h("dl", { class: "kv", style: "margin-top:12px" },
        h("dt", {}, "Heard text"), h("dd", {}, `${sto.transcript_rows} snippets${sto.oldest ? ", oldest from " + new Date(sto.oldest * 1000).toLocaleDateString([], { month: "short", day: "numeric" }) : ""}`),
        h("dt", {}, "Voices"), h("dd", {}, String(sto.voices)), h("dt", {}, "Learning examples"), h("dd", {}, String(sto.training)),
        h("dt", {}, "Suggestions"), h("dd", {}, String(sto.suggestions)), h("dt", {}, "Where"), h("dd", { class: "mono" }, sto.data_dir))),
    h("section", {}, h("h2", {}, "Delete data"), h("p", { class: "sub" }, "Each of these is permanent."),
      drow("Heard text", "Everything transcribed so far.", "Delete heard text", del("transcript", "Delete all heard text?", "Suggestions already made are kept. This can't be undone.", "Delete heard text")),
      drow("Voice profiles", "Everyone will be treated as a guest until you record again.", "Delete voices", del("voices", "Delete all voice profiles?", "Everyone becomes a guest until voices are recorded again.", "Delete voices")),
      drow("What it learned", "The examples and the local filter. It starts learning from scratch.", "Delete learning", del("learning", "Delete what it learned?", "Claude does the thinking again until the local filter has been retrained.", "Delete learning")),
      drow("Suggestion history", "Past suggestions, reminders and the activity log.", "Delete history", del("history", "Delete suggestion history?", "Lists you already accepted stay. This can't be undone.", "Delete history")))] };
};

/* ------------------------------------------------------------------ Health */
const HSTATE = { ok: ["Working", "ok"], warn: ["Worth a look", "warn"], fail: ["Needs fixing", "fail"], skip: ["Not set up", "skip"] };
let healthRunning = false;
VIEWS.health = async () => {
  const rep = await api("health");
  const counts = { ok: 0, warn: 0, fail: 0, skip: 0 };
  rep.results.forEach(r => counts[r.status]++);
  const headline = rep.overall === "fail" ? "Something needs fixing." : rep.overall === "warn" ? "Working, mostly." : "All good.";
  const lede = rep.overall === "fail" ? "Each problem below says what to do. Fix the top one first, then check again."
    : rep.overall === "warn" ? "Everything important works. The items marked \u201cworth a look\u201d explain what's off."
    : "Every part of Kitchen is working.";
  const run = async (deep, btn) => {
    if (healthRunning) return; healthRunning = true; btn.disabled = true; btn.textContent = deep ? "Checking (about 10 seconds)..." : "Checking...";
    try { await api("health", "POST", { deep }); toast("Checked"); route(); } catch (e) { toast(e.message); btn.disabled = false; } finally { healthRunning = false; }
  };
  const quickBtn = h("button", { class: "btn ghost", onclick: e => run(false, e.target) }, "Check again");
  const fullBtn = h("button", { class: "btn", onclick: e => run(true, e.target) }, "Full check, with microphone test");
  const action = r => {
    if (r.action === "restart") return h("button", { class: "btn sm", style: "margin-top:10px", disabled: status.demo, onclick: async e => { e.target.disabled = true; try { await api("restart", "POST", {}); toast("Restarting. Give it about a minute."); setTimeout(route, 45000); } catch (err) { toast(err.message); e.target.disabled = false; } } }, "Restart listening");
    if (r.action === "setkey") {
      const inp = h("input", { type: "password", id: "apikey", autocomplete: "off", placeholder: "sk-ant-...", "aria-label": "Anthropic API key", style: "max-width:22rem" });
      const msg = h("div", { "aria-live": "polite" });
      return h("form", { class: "row", style: "gap:10px;margin-top:10px", onsubmit: async e => {
        e.preventDefault();
        try { const k = await api("setkey", "POST", { key: inp.value }); inp.value = ""; msg.replaceChildren(h("p", { class: k.status === "ok" ? "ok" : "err" }, k.detail)); if (k.status === "ok") setTimeout(route, 1500); }
        catch (err) { msg.replaceChildren(h("p", { class: "err" }, err.message)); }
      } }, inp, h("button", { class: "btn sm", disabled: status.demo }, "Save key"), msg);
    }
    return null;
  };
  const order = { fail: 0, warn: 1, ok: 2, skip: 3 };
  const rows = [...rep.results].sort((a, b) => order[a.status] - order[b.status]).map(r => h("div", { class: "hc s-" + r.status },
    h("span", { class: "hdot " + r.status, role: "img", "aria-label": HSTATE[r.status][0] }),
    h("div", {}, h("div", { class: "row", style: "gap:10px;justify-content:space-between" }, h("b", {}, r.name), h("span", { class: "hstate " + r.status }, HSTATE[r.status][0])),
      h("p", { class: "hd" }, r.detail),
      r.fix && (r.status === "fail" || r.status === "warn") ? h("p", { class: "hfix" }, h("b", {}, "What to do: "), r.fix) : null,
      r.status === "fail" || r.status === "warn" ? action(r) : null)));
  return { nodes: [
    h("h1", { class: "page-h" }, headline),
    h("p", { class: "lede" }, lede, " ", h("span", { style: "white-space:nowrap" }, "Last checked " + ago(rep.t) + (rep.deep ? ", including the microphone." : "."))),
    h("div", { class: "row", style: "gap:10px;margin-bottom:28px" }, fullBtn, quickBtn),
    h("p", { class: "sub", style: "margin-bottom:14px" }, `${counts.ok} working` + (counts.fail ? `, ${counts.fail} need fixing` : "") + (counts.warn ? `, ${counts.warn} worth a look` : "") + (counts.skip ? `, ${counts.skip} not set up` : "") + "."),
    h("div", { class: "hlist" }, ...rows),
    h("section", {}, h("h2", {}, "Looking after itself"),
      h("p", { class: "sub" }, "Every 5 minutes a watchdog runs these checks. If listening stops during listening hours, it restarts it. If it's still off 10 minutes later, your phone gets one \u201cKitchen stopped listening\u201d message, and another when it's back. These don't count toward your 3 suggestions a day."),
      h("p", { class: "sub" }, "The full check also listens to the microphone for 2 seconds (nothing is kept) and asks Anthropic whether your key works."))] };
};

/* ------------------------------------------------------------------ Activity */
VIEWS.activity = async () => {
  const a = await api("activity");
  const rows = a.length ? h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "What happened"))),
    h("tbody", {}, ...a.map(x => h("tr", {}, h("td", { style: "white-space:nowrap;color:var(--ink2)" }, dayTime(x.t)),
      h("td", {}, x.text, x.sub ? h("span", { style: "color:var(--ink2);margin-left:12px" }, { accepted: "Added", dismissed: "Skipped", wrong: "Misheard", sent: "Sent" }[x.sub] || x.sub) : null)))))
    : emptyBox("Nothing yet.", "Starts, stops, suggestions and voice commands show up here.");
  return { nodes: [h("h1", { class: "page-h" }, "Activity"), h("p", { class: "lede" }, "What the kitchen did, newest first."), rows] };
};

/* ------------------------------------------------------------------ Fridge */
const LEVELS = [["out", "Out"], ["low", "Running low"], ["half", "About half"], ["full", "Plenty"], ["unknown", "Can't tell"]];
const niceDate = iso => new Date(iso + "T12:00:00").toLocaleDateString([], { month: "short", day: "numeric" });
function leftText(n) { return n < 0 ? `${-n} ${-n === 1 ? "day" : "days"} past` : n === 0 ? "today" : n === 1 ? "tomorrow" : `in ${n} days`; }
VIEWS.fridge = async () => {
  const f = await api("fridge");
  const demo = status.demo;
  const run = (fn, ok) => async e => { e.target.disabled = true; try { await fn(); if (ok) toast(ok); route(); } catch (err) { toast(err.message); e.target.disabled = false; } };

  // ---- use soon: printed dates and estimates
  const soon = f.items.filter(i => !i.ignored && i.level !== "out" && ((i.days_left != null && i.days_left <= 5) || (i.days_left == null && i.est_days_left != null && i.est_days_left <= 3)))
    .sort((a, b) => (a.days_left ?? a.est_days_left) - (b.days_left ?? b.est_days_left));
  const soonRows = soon.length ? h("div", {}, ...soon.map(i => {
    const printed = i.days_left != null, n = printed ? i.days_left : i.est_days_left;
    return h("div", { class: "prow", style: "grid-template-columns:1.3fr 1.6fr auto" },
      h("div", { class: "n" }, cap(i.label)),
      h("div", { class: "s" }, printed ? `Printed date ${niceDate(i.expires)}, ${leftText(n)}` : `Estimated about ${niceDate(i.est_expires)}, ${leftText(n)}. Counted from the day it was added.`),
      h("button", { class: "link", onclick: () => { window.__fixing = window.__fixing === i.item ? null : i.item; route(); } }, "Correct"));
  })) : emptyBox("Nothing is close to its date.", "Printed dates are read when the camera can see them. Without one, a use-by date is estimated from the day the item was added.");

  // ---- inventory
  const fixer = i => {
    const lvl = h("select", { "aria-label": "How much is left" }, ...LEVELS.map(([v, t]) => h("option", { value: v, selected: v === i.level }, t)));
    const dt = h("input", { type: "date", "aria-label": "Use-by date", value: i.expires || "" });
    return h("div", { class: "form", style: "padding:6px 0 18px;max-width:560px" },
      h("div", {}, h("label", {}, "How much is left"), lvl),
      h("div", {}, h("label", {}, "Use-by date"), dt, h("span", { class: "hint" }, "Leave it empty to go back to the estimate.")),
      h("div", { class: "row" },
        h("button", { class: "btn sm", onclick: run(async () => { window.__fixing = null; await api("fridge/fix", "POST", { item: i.item, level: lvl.value, expires: dt.value }); }, "Saved. The reader will learn from it.") }, "Save"),
        h("button", { class: "link bad", onclick: run(async () => { window.__fixing = null; await api("fridge/fix", "POST", { item: i.item, ignore: true }); }, "Won't be tracked") }, "Not food, ignore it"),
        h("button", { class: "link", onclick: () => { window.__fixing = null; route(); } }, "Cancel")));
  };
  const groups = LEVELS.map(([v, t]) => [t, f.items.filter(i => !i.ignored && i.level === v)]).filter(g => g[1].length);
  const inv = groups.length ? h("div", {}, ...groups.map(([t, items]) => h("div", { style: "margin-bottom:22px" }, h("h3", {}, t),
    ...items.map(i => h("div", {}, h("div", { class: "prow", style: "grid-template-columns:1.3fr 1fr auto" },
      h("div", { class: "n" }, cap(i.label), i.count ? h("span", { class: "s" }, `  ${i.count}`) : null),
      h("div", { class: "s" }, i.snoozed ? "Paused for now" : "Seen " + ago(i.seen)),
      h("button", { class: "link", onclick: () => { window.__fixing = window.__fixing === i.item ? null : i.item; route(); } }, "Correct")),
      window.__fixing === i.item ? fixer(i) : null))))) : emptyBox("Nothing seen yet.", f.cameras.length ? "Take a photo with Scan now." : "Add a camera below to get started.");

  // ---- cameras
  const prev = h("div", { "aria-live": "polite" });
  const camRows = f.cameras.length ? h("div", {}, ...f.cameras.map(c => h("div", {}, h("div", { class: "prow", style: "grid-template-columns:1fr 1.2fr auto auto auto" },
    h("div", { class: "n" }, c.name), h("div", { class: "s mono" }, c.where), 
    h("button", { class: "btn ghost sm", disabled: demo, onclick: async e => {
      e.target.disabled = true; prev.replaceChildren(h("p", { class: "s" }, "Taking a look."));
      try { const r = await api("fridge/preview", "POST", { camera: c.name }); prev.replaceChildren(h("img", { src: r.image, alt: "What the camera sees right now", style: "max-width:100%;width:420px;border-radius:8px;margin-top:10px" }), h("p", { class: "s" }, "This is only shown here. It isn't saved.")); }
      catch (err) { prev.replaceChildren(h("p", { class: "err" }, err.message)); }
      e.target.disabled = false;
    } }, "Preview"),
    h("button", { class: "btn sm", disabled: demo, onclick: async e => {
      e.target.disabled = true; e.target.textContent = "Reading";
      try { const r = await api("fridge/scan", "POST", { camera: c.name }); toast(`Read ${r.items ?? r.n_items ?? ""} items`.replace("Read  items", "Done")); route(); } catch (err) { toast(err.message); e.target.disabled = false; e.target.textContent = "Scan now"; }
    } }, "Scan now"),
    h("button", { class: "link bad", onclick: async () => { if (await ask(`Remove ${c.name}?`, "The camera is no longer used. Items already seen stay.", "Remove")) { try { await api("fridge/camera/remove", "POST", { name: c.name }); route(); } catch (e) { toast(e.message); } } } }, "Remove")))), prev)
    : emptyBox("No camera yet.", "Any camera that can give a still picture works: a Wi-Fi camera with a snapshot address, one in Home Assistant, or a command that saves a frame. Put it where it sees the shelves with the door closed.");
  const type = h("select", { "aria-label": "Camera type" }, h("option", { value: "url" }, "Snapshot web address"), h("option", { value: "homeassistant" }, "Home Assistant camera"), h("option", { value: "command" }, "Command that prints an image"));
  const nm = h("input", { type: "text", maxlength: 30, placeholder: "Name, like Main fridge", "aria-label": "Name" });
  const url = h("input", { type: "text", placeholder: "http://192.168.1.50/snapshot.jpg", "aria-label": "Address" });
  const ent = h("input", { type: "text", placeholder: "camera.fridge", "aria-label": "Entity", hidden: true });
  const cmd = h("input", { type: "text", placeholder: "ffmpeg -i rtsp://... -frames:v 1 -f image2pipe -", "aria-label": "Command", hidden: true });
  type.addEventListener("change", () => { url.hidden = type.value === "command"; ent.hidden = type.value !== "homeassistant"; cmd.hidden = type.value !== "command"; url.placeholder = type.value === "homeassistant" ? "http://homeassistant.local:8123" : "http://192.168.1.50/snapshot.jpg"; });
  const err = h("p", { class: "err", hidden: true });
  const add = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); err.hidden = true;
    try { await api("fridge/camera/add", "POST", { type: type.value, name: nm.value, url: url.value, entity: ent.value, cmd: cmd.value }); toast("Camera added"); route(); }
    catch (x) { err.textContent = x.message; err.hidden = false; }
  } }, h("h3", {}, "Add a camera"), h("div", {}, h("label", {}, "Type"), type), h("div", {}, h("label", {}, "Name"), nm),
    h("div", {}, h("label", {}, "Where"), url, ent, cmd), err, h("div", {}, h("button", { class: "btn", type: "submit", disabled: demo }, "Add camera")));
  const onoff = h("div", { class: "row", style: "margin:10px 0 4px" }, h("span", {}, f.enabled ? "The fridge camera is on." : "The fridge camera is off."),
    h("button", { class: "btn ghost sm", disabled: demo, onclick: run(() => api("fridge/enable", "POST", { enabled: !f.enabled }), f.enabled ? "Turned off" : "Turned on") }, f.enabled ? "Turn off" : "Turn on"));

  // ---- who is reading
  const b = f.brain, p = b.agreement == null ? 0 : b.agreement;
  const who = b.reader === "ollama" ? "Your computer is reading the photos, and Claude double-checks some of them." : b.mode === "claude" ? "Claude reads every photo." : "Claude reads the photos while your computer's model learns alongside it.";
  const brain = h("section", {}, h("h2", {}, "Who reads the photos"), h("p", { class: "sub" }, who),
    h("div", { class: "progress", role: "progressbar", "aria-label": "How often the local model agrees with Claude", "aria-valuenow": Math.round(p * 100), "aria-valuemin": 0, "aria-valuemax": 100 }, h("i", { style: `width:${Math.round(p * 100)}%` })),
    h("p", { class: "sub", style: "margin-top:10px" }, b.audits < b.needed ? `${b.audits} of ${b.needed} comparisons so far. It needs ${Math.round(b.threshold * 100)}% agreement over ${b.needed} before it takes over.` : `Agreeing with Claude ${Math.round(p * 100)}% of the time over the last ${b.needed} comparisons. It takes over at ${Math.round(b.threshold * 100)}%.`),
    h("p", { class: "sub" }, `${b.corrections} ${b.corrections === 1 ? "correction" : "corrections"} from you so far. They're passed to both readers as hints. The local model (${b.model}) can't be retrained, so it improves through those hints.`),
    h("p", { class: "sub" }, b.trust_local_dates ? "Dates the local model reads are trusted." : "Dates are only read from Claude's photos for now, until you choose to trust the local model's."));
  const scans = f.scans.length ? h("div", {}, ...f.scans.map(s => h("div", { class: "prow", style: "grid-template-columns:1.3fr 1fr 1fr 1fr" },
    h("div", {}, dayTime(s.ts)), h("div", { class: "s" }, s.backend === "claude" ? "Claude" : "Local model"), h("div", { class: "s" }, `${s.n_items} items`), h("div", { class: "s" }, s.audited ? `${Math.round(s.agreement * 100)}% match` : (s.note || ""))))) : emptyBox("No photos read yet.", "");
  const hook = h("details", {}, h("summary", {}, "Take a photo when the door closes"),
    h("p", { class: "sub", style: "margin-top:10px" }, `A door sensor, or a Home Assistant automation, can open this address when the fridge door shuts. The photo is taken ${f.hook.settle_s} seconds later, no more often than every ${f.hook.gap_min} minutes. Without a sensor, a photo is taken every 6 hours and after groceries are ticked off the list.`),
    h("p", { class: "mono", style: "word-break:break-all" }, `http://localhost:${f.hook.port}${f.hook.path}`),
    h("p", { class: "sub" }, "Replace localhost with this computer's name or address. Anyone with this address can trigger a photo, so keep it private."));
  return { nodes: [h("h1", { class: "page-h" }, "Fridge"), h("p", { class: "lede" }, "A camera in the fridge shows what's running low and what needs eating. Photos are read and thrown away. Only the list of items is kept."),
    onoff,
    h("section", {}, h("h2", {}, "Use soon"), soonRows),
    h("section", {}, h("h2", {}, "In the fridge"), inv),
    h("section", {}, h("h2", {}, "Camera"), camRows, h("div", { style: "margin-top:24px" }, add), h("div", { style: "margin-top:20px" }, hook)),
    brain,
    h("section", {}, h("h2", {}, "Recent photos"), scans),
    h("p", { class: "sub", style: "margin-top:28px" }, "Privacy: while Claude is reading, each photo is sent to Anthropic's API and then deleted. It is never stored here. Choose \"Local model only\" in Settings to keep photos on this computer.")] };
};

/* ------------------------------------------------------------------ Google */
VIEWS.google = async () => {
  const g = await api("google/status");
  const nodes = [h("h1", { class: "page-h" }, "Google"), h("p", { class: "lede" }, "Send lists to Google Tasks, share them with family, and put approved suggestions on your calendar. Only list items and suggestion titles, notes and dates go to Google. What was said never does.")];
  if (!g.last.ok) nodes.push(h("div", { class: "empty", role: "alert", style: "padding-top:0" }, h("b", { style: "color:var(--bad)" }, "The last sync had a problem."), `${g.last.person ? g.last.person + ": " : ""}${g.last.msg}`));
  if (g.pending_events) nodes.push(h("p", { class: "lede" }, `${g.pending_events} calendar ${g.pending_events === 1 ? "event is" : "events are"} waiting to be added.`));

  /* 1. one-time setup */
  if (!g.client) {
    const id = h("input", { type: "text", id: "gid", placeholder: "123456789-abc.apps.googleusercontent.com", autocomplete: "off" });
    const sec = h("input", { type: "text", id: "gsec", placeholder: "GOCSPX-...", autocomplete: "off" });
    const err = h("p", { class: "err", hidden: true });
    nodes.push(h("section", { style: "margin-top:0" }, h("h2", {}, "Set up once"),
      h("p", { class: "sub" }, "Google needs you to register this app under your own account. It's free, takes about ten minutes, and nobody else can see or use it."),
      h("ol", { class: "steps" },
        h("li", {}, "Open the ", h("a", { href: "https://console.cloud.google.com/projectcreate", target: "_blank", rel: "noopener" }, "Google Cloud console"), " and create a project called Kitchen."),
        h("li", {}, "Search for “Google Tasks API” and “Google Calendar API” and click Enable on each."),
        h("li", {}, "Go to Google Auth Platform, choose External, and fill in the app name and your email. Under Audience, click Publish app. Without this, Google signs everyone out every 7 days."),
        h("li", {}, "Go to Clients, create a client of type Desktop app, and paste its ID and secret below.")),
      h("form", { class: "form", onsubmit: async e => {
        e.preventDefault(); err.hidden = true;
        try { await api("google/client", "POST", { id: id.value, secret: sec.value }); toast("Saved"); route(); } catch (x) { err.textContent = x.message; err.hidden = false; }
      } }, h("div", {}, h("label", { for: "gid" }, "Client ID"), id), h("div", {}, h("label", { for: "gsec" }, "Client secret"), sec, h("span", { class: "hint" }, "Stored in Windows Credential Manager, never in a file.")), err,
        h("div", {}, h("button", { class: "btn", type: "submit" }, "Save")))));
    return { nodes };
  }

  /* 2. accounts */
  const who = h("input", { type: "text", id: "gwho", list: "gnames", maxlength: 20, placeholder: "First name" });
  const rows = g.accounts.length ? h("div", {}, ...g.accounts.map(a => h("div", { class: "prow", style: "grid-template-columns:1fr 1.6fr auto" },
    h("div", { class: "n" }, a.name), h("div", { class: "s" }, a.email),
    h("button", { class: "link bad", onclick: async () => {
      if (await ask(`Disconnect ${a.name}?`, "Their Google Tasks copies stay where they are, and Kitchen can no longer reach their account.", "Disconnect")) {
        try { await api("google/disconnect", "POST", { name: a.name }); toast("Disconnected"); route(); } catch (e) { toast(e.message); } }
    } }, "Disconnect"))))
    : emptyBox("No one is signed in yet.", "Add yourself first, then the rest of the family.");
  const connect = h("form", { class: "row top", style: "max-width:560px;margin-top:22px", onsubmit: async e => {
    e.preventDefault();
    try { const r = await api("google/connect", "POST", { name: who.value }); location.href = r.url; } catch (err) { toast(err.message); }
  } }, h("div", { class: "grow" }, h("label", { for: "gwho", class: "sr" }, "Name"), who,
    h("datalist", { id: "gnames" }, ...g.suggest_names.map(n => h("option", { value: n })))),
    h("button", { class: "btn", type: "submit" }, "Sign in with Google"),
    h("span", { class: "hint", style: "flex-basis:100%" }, "Each person signs in once, on this laptop, with their own Google account. Google will say the app isn't verified, because it's yours: choose Advanced, then Continue."));
  nodes.push(h("section", { style: "margin-top:0" }, h("h2", {}, "Who's connected"), rows, connect));
  if (!g.accounts.length) return { nodes };

  /* 3. calendar */
  const cal = { ...g.calendar, invite: [...g.calendar.invite], kinds: [...g.calendar.kinds] };
  const calSel = h("select", { id: "gcal" }, h("option", { value: cal.calendar_id }, cal.calendar_id === "primary" ? "Main calendar" : cal.calendar_id));
  const calNote = h("span", { class: "hint" });
  const owner = h("select", { id: "gown" }, ...g.accounts.map(a => h("option", { value: a.name, selected: a.name === cal.owner }, a.name)));
  const loadCals = async () => {
    try {
      const cs = await api("google/calendars");
      calSel.replaceChildren(...cs.map(c => h("option", { value: c.id, selected: c.id === cal.calendar_id }, c.primary ? `${c.name} (main)` : c.name)));
      if (!cs.some(c => c.id === cal.calendar_id) && cs.length) cal.calendar_id = cs[0].id;
    } catch (e) { calNote.textContent = "Couldn't load calendars: " + e.message; }
  };
  loadCals();
  owner.addEventListener("change", () => { cal.owner = owner.value; cal.calendar_id = "primary"; api("google/calendar", "POST", { owner: owner.value }).then(() => route()).catch(e => toast(e.message)); });
  const auto = h("input", { type: "checkbox", id: "gauto", checked: cal.auto });
  const kindChips = ["event", "appointment", "reminder", "gift", "grocery", "habit"].map(k => {
    const b = h("button", { type: "button", class: "chip", "aria-pressed": String(cal.kinds.includes(k)), onclick: () => { cal.kinds = cal.kinds.includes(k) ? cal.kinds.filter(x => x !== k) : [...cal.kinds, k]; b.setAttribute("aria-pressed", String(cal.kinds.includes(k))); } }, KIND[k]);
    return b;
  });
  const others = g.accounts.filter(a => a.name !== cal.owner).map(a => {
    const b = h("button", { type: "button", class: "chip", "aria-pressed": String(cal.invite.includes(a.name)), title: a.email, onclick: () => { cal.invite = cal.invite.includes(a.name) ? cal.invite.filter(x => x !== a.name) : [...cal.invite, a.name]; b.setAttribute("aria-pressed", String(cal.invite.includes(a.name))); } }, a.name);
    return b;
  });
  const extra = h("input", { type: "text", id: "gextra", value: (cal.extra_emails || []).join(", "), placeholder: "Anyone else, by email, separated by commas" });
  const mins = h("select", { id: "gmin" }, ...[[15, "15 minutes"], [30, "30 minutes"], [45, "45 minutes"], [60, "1 hour"], [90, "1.5 hours"], [120, "2 hours"], [180, "3 hours"]].map(([v, l]) => h("option", { value: v, selected: v === cal.minutes }, l)));
  const calMsg = h("div", { "aria-live": "polite" });
  const calForm = h("div", { class: "form" },
    h("div", { class: "row" }, auto, h("label", { for: "gauto", style: "margin:0" }, "Add accepted suggestions to the calendar automatically"), ),
    h("div", {}, h("label", {}, "Which kinds"), h("div", { class: "chips", style: "margin:0", role: "group", "aria-label": "Kinds to add" }, ...kindChips), h("span", { class: "hint" }, "Only suggestions that have a date are added. For the rest, use Add to calendar on the Suggestions page.")),
    h("div", {}, h("label", { for: "gown" }, "Whose calendar"), owner),
    h("div", {}, h("label", { for: "gcal" }, "Which calendar"), calSel, calNote, h("span", { class: "hint" }, "To share events with the family, pick a shared family calendar here. Create it in Google Calendar and share it with them.")),
    others.length ? h("div", {}, h("label", {}, "Invite to each event"), h("div", { class: "chips", style: "margin:0", role: "group", "aria-label": "Invite" }, ...others)) : null,
    h("div", {}, h("label", { for: "gextra" }, "Also invite"), extra),
    h("div", {}, h("label", { for: "gmin" }, "Events last"), mins),
    h("div", {}, h("button", { class: "btn", onclick: async e => {
      e.target.disabled = true;
      try {
        await api("google/calendar", "POST", { auto: auto.checked, kinds: cal.kinds, owner: owner.value, calendar_id: calSel.value, invite: cal.invite, extra_emails: extra.value, minutes: +mins.value });
        calMsg.replaceChildren(h("p", { class: "ok" }, "Saved."));
      } catch (err) { calMsg.replaceChildren(h("p", { class: "err" }, err.message)); }
      e.target.disabled = false;
    } }, "Save calendar settings"), calMsg));
  nodes.push(h("section", {}, h("h2", {}, "Calendar"), h("p", { class: "sub" }, "Approved suggestions land on the calendar, and invited family get the usual Google invitation."), calForm));

  /* 4. lists */
  const listRows = Object.entries(g.lists).map(([n, v]) => h("div", { class: "prow", style: "grid-template-columns:1fr 2fr auto" },
    h("div", { class: "n" }, v.label), h("div", { class: "s" }, v.people.length ? "Shared with " + v.people.join(" and ") : "Not sent to Google Tasks"),
    h("a", { href: "#/lists", onclick: () => { listName = n; } }, v.people.length ? "Change" : "Share")));
  const syncBtn = h("button", { class: "btn ghost sm", onclick: async e => {
    e.target.disabled = true;
    try { const r = await api("google/sync", "POST", {}); toast(r.error ? "Synced, with a problem: " + r.error : `Synced. ${r.created + r.updated + r.pulled} changes`); route(); } catch (err) { toast(err.message); e.target.disabled = false; }
  } }, "Sync now");
  nodes.push(h("section", {}, h("div", { class: "row", style: "justify-content:space-between" }, h("h2", {}, "Task lists"), syncBtn),
    h("p", { class: "sub" }, "Lists sync every 15 minutes and whenever you change one here. Each person has their own copy, because Google Tasks can't share a single list."), h("div", {}, ...listRows)));
  return { nodes, poll: 0 };
};


route();
