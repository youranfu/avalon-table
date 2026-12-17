// The page. It draws whatever the server says this seat may see, and sends moves back. It holds no hidden state.
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const show = id => ["home", "lobby", "game"].forEach(x => { $("#" + x).hidden = x !== id; });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  get: k => { try { return localStorage.getItem("avalon-" + k); } catch { return null; } },
  set: (k, v) => { try { v == null ? localStorage.removeItem("avalon-" + k) : localStorage.setItem("avalon-" + k, v); } catch { /* private mode */ } },
};

const ROLES = {
  merlin: ["Merlin", "Good. You see evil, except Mordred. Win three quests without evil working out who you are."],
  percival: ["Percival", "Good. You see Merlin and Morgana, but not which is which. Protect the real Merlin."],
  loyal: ["Loyal servant", "Good. You know nothing yet. Work out who to trust."],
  morgana: ["Morgana", "Evil. You look like Merlin to Percival."],
  mordred: ["Mordred", "Evil. Merlin can't see you."],
  assassin: ["Assassin", "Evil. If good wins three quests, you name Merlin to steal the game."],
  minion: ["Minion of Mordred", "Evil. Sink three quests without being caught."],
};
const LOYALS = { 5: 1, 6: 2, 7: 2, 8: 3, 9: 4, 10: 4 };
const EVILS = n => n < 7 ? "Morgana and Mordred (one of them is also the Assassin)" : "Morgana, Mordred" + (n === 10 ? ", Assassin and a Minion" : " and Assassin");

let info = {}, S = null, version = 0, token = null, ctl = null, running = 0;
let pick = new Set(), picking = null, stage = "", tab = "reveal", chatKey = "", chatCount = 0;

// ---------- talking to the server ----------
async function call(path, data) {
  let r;
  try {
    r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  } catch { toast("No connection. Try again."); return null; }
  const d = r.headers.get("content-type")?.includes("json") ? await r.json() : {};
  if (!r.ok) { toast(d.error || d.detail || "That didn't work"); return null; }
  return d;
}
const act = (type, d = {}) => call("/api/act", { token, type, ...d });

async function listen() {
  const run = ++running;
  while (run === running && token) {
    ctl = new AbortController();
    const limit = setTimeout(() => ctl.abort("slow"), 32000);
    try {
      const r = await fetch("/api/poll?v=" + version, { headers: { "X-Token": token }, signal: ctl.signal });
      if (r.status === 404) { leave("That table has closed."); return; }
      if (!r.ok) throw new Error(r.status);
      const d = await r.json();
      if (run !== running) return;
      $("#offline").hidden = true;
      if (!d.same) { S = d; version = d.v; draw(); }
    } catch {
      if (run !== running) return;
      if (!ctl.signal.aborted) { $("#offline").hidden = false; await sleep(1500); }
    } finally { clearTimeout(limit); }
  }
}
// a phone that slept holds a dead connection, so ask again the moment it wakes
document.addEventListener("visibilitychange", () => { if (!document.hidden && token) { version = 0; ctl?.abort("wake"); } else hideSecret(); });

function enter(t, code) {
  token = t; version = 0; S = null;
  store.set("token", t); store.set("code", code || "");
  listen();
}
function leave(msg) {
  token = null; running++; store.set("token", null);
  if (msg) toast(msg);
  home();
}

let toastTimer;
function toast(t) {
  $("#toast").textContent = t; $("#toast").hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $("#toast").hidden = true; }, 3500);
}

// ---------- entering ----------
let mode = "open";
function home(code) {
  show("home");
  const f = $("#enter");
  f.name.value ||= store.get("name") || "";
  if (code) { f.code.value = code; mode = "join"; }
  $("#pass-row").hidden = !info.passphrase;
  setMode(mode);
}
function setMode(m) {
  mode = m;
  document.querySelectorAll("#pick-mode button").forEach(b => b.setAttribute("aria-selected", b.dataset.mode === m));
  document.querySelectorAll("#enter [data-for]").forEach(e => { e.hidden = e.dataset.for !== m; });
  $("#enter .main").textContent = m === "open" ? "Open the table" : "Take a seat";
}
$("#pick-mode").onclick = e => e.target.dataset.mode && setMode(e.target.dataset.mode);
$("#enter").onsubmit = async e => {
  e.preventDefault();
  const f = e.target, name = f.name.value.trim();
  store.set("name", name);
  const d = mode === "open"
    ? await call("/api/rooms", { name, n: 7, lady: true, passphrase: f.passphrase.value })
    : await call(`/api/rooms/${encodeURIComponent(f.code.value.trim() || "-")}/join`, { name });
  if (d) enter(d.token, d.code);
};

const base = () => info.base || location.origin;
async function qr(el, text) {
  const r = await fetch("/api/qr", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
  if (r.ok && el) el.src = URL.createObjectURL(await r.blob());
}

function drawLobby() {
  show("lobby");
  const { n, lady } = S.settings, joined = S.lobby.length;
  $("#lobby").innerHTML = `
    <p class="note">Table code</p><h1 class="code">${esc(S.code)}</h1>
    <div class="invite"><img class="qr" alt="QR code to join this table"><p>Scan to join, or open <b>${esc(base().replace(/^https?:\/\//, ""))}</b> and type the code.</p></div>
    <h2>At the table</h2>
    <ul class="people">${S.lobby.map(x => `<li>${esc(x)}${x === S.you ? " (you)" : ` <button class="plain" data-out="${esc(x)}" aria-label="Remove ${esc(x)}">Remove</button>`}</li>`).join("")}</ul>
    <p class="note">${n - joined ? `${n - joined} bot${n - joined > 1 ? "s" : ""} will fill the other seats.` : "Every seat is taken."}</p>
    <h2>Players in total</h2>
    <div class="segments" id="sizes">${[5, 6, 7, 8, 9, 10].map(k => `<button data-n="${k}" aria-selected="${k === n}" ${k < joined ? "disabled" : ""}>${k}</button>`).join("")}</div>
    <label class="row">Lady of the Lake <input type="checkbox" id="lady" ${lady ? "checked" : ""}></label>
    <p class="note">Good: Merlin, Percival and ${LOYALS[n]} loyal. Evil: ${EVILS(n)}.${S.llm ? "" : " The bots will use stock lines, because no AI key is set."}</p>
    <button class="main" id="start">Deal the roles</button>
    <button class="plain" id="other">Use another device for my seat</button>`;
  qr($("#lobby .qr"), `${base()}/#j=${S.code}`);
  $("#lobby .people").onclick = e => e.target.dataset.out && act("remove", { name: e.target.dataset.out });
  $("#sizes").onclick = e => e.target.dataset.n && act("settings", { n: +e.target.dataset.n, lady: +e.target.dataset.n >= 7 ? $("#lady").checked : $("#lady").checked && lady });
  $("#lady").onchange = e => act("settings", { n, lady: e.target.checked });
  $("#start").onclick = e => { e.target.disabled = true; act("start").then(d => { if (!d) e.target.disabled = false; }); };
  $("#other").onclick = otherDevice;
}

function otherDevice() {
  openDialog(`<h2>Your seat on another device</h2><p>Scan this with your own phone. It opens your seat, with your role, so don't let anyone else scan it.</p><img class="qr" alt="QR code for your seat">`);
  qr($("#dialog .qr"), `${base()}/#t=${token}`);
}
function openDialog(html) { $("#dialog > div").innerHTML = html; $("#dialog").showModal(); }
$("#dialog").onclick = e => { if (e.target === e.currentTarget || "close" in e.target.dataset) e.currentTarget.close(); };

// ---------- the game ----------
const G = () => S.game;
const num = i => `<span class="num">${i + 1}</span>`;
const nm = i => num(i) + esc(G().seats[i].name);
// puts the seat number in front of every player named in a line of text
function numbered(text) {
  const at = new Map(G().seats.map((s, i) => [esc(s.name), i]));
  const any = [...at.keys()].sort((a, b) => b.length - a.length).map(x => x.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&")).join("|");
  return esc(text).replace(new RegExp(`(?<![\\p{L}\\p{N}&])(?:${any})(?![\\p{L}\\p{N}])`, "gu"), x => num(at.get(x)) + x);
}
const list = a => a.length < 2 ? a.join("") : a.slice(0, -1).join(", ") + " and " + a.at(-1);

function draw() {
  if (!S.game) { drawLobby(); return; }
  const g = G();
  show("game");
  const key = [g.phase, g.quest, g.rejects, g.leader, !!g.lady?.peek, S.guessed].join();
  if (key !== stage) { stage = key; pick = new Set(); picking = autoPick(); if (g.phase !== "over") tab = "reveal"; }
  drawTrack(); drawSeats(); drawChat(); drawTyping(); drawDock();
  $("#record").innerHTML = record();
  const over = g.phase === "over";
  $("#tabs").hidden = !over;
  $("#reveal").hidden = !over || tab !== "reveal";
  $("#chat").hidden = over && tab === "reveal";
  if (over) drawReveal(); else $("#reveal").dataset.key = "";
  document.querySelectorAll("#tabs button").forEach(b => b.setAttribute("aria-selected", b.dataset.tab === tab));
  $("#role").hidden = over;
}

function autoPick() {
  const g = G(), me = g.me;
  if (g.phase === "team" && g.leader === me) return "team";
  if (g.phase === "lady" && g.lady.holder === me && !g.lady.peek) return "lady";
  if (g.phase === "assassin" && g.dagger === me) return "shoot";
  return null;
}
function limits() {
  const g = G(), all = g.seats.map((_, i) => i);
  if (picking === "team") return [g.size, all];
  if (picking === "lady") return [1, g.lady.options];
  if (picking === "shoot") return [1, all.filter(i => !g.seats[i].evil)];
  if (picking === "guess") return [g.n < 7 ? 2 : g.n < 10 ? 3 : 4, all.filter(i => i !== g.me)];
  return [0, []];
}

function drawTrack() {
  const g = G();
  $("#track").innerHTML = `<div class="quests">${g.sizes.map((size, q) => {
    const d = g.quests[q], cls = d ? (d.success ? "won" : "lost") : q === g.quest && g.phase !== "over" ? "now" : "";
    const label = d ? `Quest ${q + 1} ${d.success ? "succeeded" : "failed"}, ${d.fails} fails` : `Quest ${q + 1}, team of ${size}${g.two_fails[q] ? ", needs two fails" : ""}`;
    return `<div class="quest ${cls}" role="img" aria-label="${label}" title="${label}">${d ? (d.success ? "✓" : "✕") : size}${!d && g.two_fails[q] ? "<small>2✕</small>" : ""}</div>`;
  }).join("")}</div>
  <div class="rejects"><div class="pips">${[0, 1, 2, 3, 4].map(i => `<i class="${i < g.rejects ? "x" : ""}"></i>`).join("")}</div>${g.rejects === 4 ? "Last chance" : "Rejected teams"}</div>`;
}

function drawSeats() {
  const g = G(), [, can] = limits(), last = g.proposals.at(-1), flash = S.flash === "votes" && last;
  const el = $("#seats");
  el.style.setProperty("--cols", g.n <= 5 ? 5 : Math.ceil(g.n / 2));
  const team = flash ? last.team : g.phase === "result" ? g.quests.at(-1).team : g.team;
  el.innerHTML = g.seats.map((s, i) => {
    const lead = i === (flash ? last.leader : g.leader) && !["result", "lady", "assassin", "over"].includes(g.phase);
    const sub = g.phase === "over" ? ROLES[s.role][0].split(" ")[0] : [i === g.me && "You", lead && "Leader", g.lady?.holder === i && "Lady"].filter(Boolean).join(" · ") || "&nbsp;";
    const marks = flash ? `<i class="${last.votes[i] ? "yes" : "no"}">${last.votes[i] ? "Yes" : "No"}</i>`
      : g.phase === "over" && g.shot === i ? `<i class="no">Named</i>` : S.ready.includes(i) && g.phase !== "over" ? "<i>Ready</i>" : "";
    const cls = [team.includes(i) && !picking && "team", pick.has(i) && "picked", picking && can.includes(i) && !pick.has(i) && "can", s.evil && "evil"].filter(Boolean).join(" ");
    return `<button class="seat ${cls}" data-i="${i}" ${picking && !can.includes(i) ? "disabled" : ""} ${picking ? `aria-pressed="${pick.has(i)}"` : ""}>
      <b>${nm(i)}</b><span>${sub}</span>${marks ? `<div class="mark">${marks}</div>` : ""}</button>`;
  }).join("");
}
$("#seats").onclick = e => {
  const b = e.target.closest(".seat"); if (!b) return;
  const i = +b.dataset.i;
  if (!picking) { // tapping someone starts a message to them
    if (i === G().me || G().phase === "over") return;
    const t = $("#say").text; t.value = t.value ? t.value.trimEnd() + " " + G().seats[i].name + " " : G().seats[i].name + ", "; t.focus();
    return;
  }
  const [max] = limits();
  if (pick.has(i)) pick.delete(i);
  else { if (max === 1) pick.clear(); if (pick.size < max) pick.add(i); else toast(`Only ${max} can be chosen. Tap someone to take them off.`); }
  drawSeats(); drawDock();
};

function drawChat() {
  const c = S.chat, key = c.length + "|" + (c.at(-1)?.text ?? "") + S.code, el = $("#chat");
  if (key === chatKey) return;
  const near = el.scrollHeight - el.scrollTop - el.clientHeight < 90 || !chatKey;
  const fresh = c.length > chatCount && chatCount ? c.length - chatCount : 0;
  chatKey = key; chatCount = c.length;
  el.innerHTML = c.map((m, i) => {
    const f = i >= c.length - fresh ? " fresh" : "";
    if (m.seat == null) return `<p class="line event${f}">${numbered(m.text)}</p>`;
    return `<p class="line${m.seat === S.me ? " mine" : ""}${f}"><b>${nm(m.seat)}</b>${numbered(m.text)}</p>`;
  }).join("");
  if (near || c.at(-1)?.seat === S.me) el.scrollTop = el.scrollHeight; else $("#latest").hidden = false;
}
$("#latest").onclick = () => { const el = $("#chat"); el.scrollTop = el.scrollHeight; };
$("#chat").onscroll = e => { const el = e.target; if (el.scrollHeight - el.scrollTop - el.clientHeight < 60) $("#latest").hidden = true; };

function drawTyping() {
  const t = S.typing;
  $("#typing").innerHTML = t == null ? "" : t === "all" ? "The table is thinking it over…" : `${nm(t)} is typing…`;
}

function waitingFor() {
  const w = G().waiting.filter(i => i !== G().me).map(nm);
  return w.length ? `Waiting for ${list(w)}.` : "One moment.";
}
const btn = (what, label, cls = "", off = false) => `<button data-do="${what}" class="${cls}" ${off ? "disabled" : ""}>${label}</button>`;

function drawDock() {
  const g = G(), me = g.me, q = Math.min(g.quest, 4) + 1, ready = S.ready.includes(me), [need] = limits();
  const others = S.humans.filter(h => h !== me && !S.ready.includes(h)).map(nm);
  const more = btn("menu", "Votes", "small");
  let text = "", acts = "", hold = "";
  const team = list(g.team.map(nm));
  if (g.phase === "team") {
    if (g.leader === me) { text = `You lead quest ${q}. Pick ${g.size} players.`; acts = btn("propose", `Propose team (${pick.size}/${need})`, "main", pick.size !== need); }
    else text = `${nm(g.leader)} is choosing ${g.size} players for quest ${q}.`;
  } else if (g.phase === "talk") {
    if (picking === "team") { text = `Pick ${g.size} players.`; acts = btn("propose", `Change team (${pick.size}/${need})`, "main", pick.size !== need) + btn("cancel", "Keep it"); }
    else {
      text = `<b>${nm(g.leader)}</b> proposes <b>${team}</b>.${ready && others.length ? ` Waiting for ${list(others)}.` : ""}`;
      acts = btn("ready", ready ? "Keep talking" : "Ready to vote", ready ? "on" : "main") + (g.leader === me ? btn("retake", "Change team") : "");
    }
  } else if (g.phase === "vote") {
    text = g.voted ? "Your vote is in. " + waitingFor() : `Send <b>${team}</b> on quest ${q}?${g.rejects === 4 ? " If this fails, evil wins." : ""}`;
    if (!g.voted) acts = btn("yes", "Approve") + btn("no", "Reject");
  } else if (g.phase === "quest") {
    const mine = g.team.includes(me) && !g.played;
    text = mine ? "You're on the quest. Play a card face down." : `${team} ${g.team.length > 1 ? "are" : "is"} on quest ${q}. ${g.waiting.length ? waitingFor() : "The cards are coming in."}`;
    if (mine) acts = btn("success", "Success") + btn("fail", "Fail");
  } else if (g.phase === "result") {
    const r = g.quests.at(-1);
    if (picking === "guess") { text = `Who do you think is evil? Pick up to ${need}. Only you see this until the game ends.`; acts = btn("guess", "Save my guess", "main", !pick.size) + btn("cancel", "Skip"); }
    else {
      text = `Quest ${g.quest} <b class="${r.success ? "fine" : "bad"}">${r.success ? "succeeded" : "failed"}</b> with ${r.fails || "no"} Fail${r.fails === 1 ? "" : "s"}.`;
      acts = btn("ready", ready ? (others.length ? `Waiting for ${list(others)}` : "One moment") : "Continue", "main", ready) + (g.quest === 3 && !S.guessed && !ready ? btn("toguess", "Guess who's evil") : "");
    }
  } else if (g.phase === "lady") {
    if (g.lady.holder !== me) text = `${nm(g.lady.holder)} holds the Lady of the Lake and is checking someone.`;
    else if (!g.lady.peek) { text = "The Lady of the Lake shows you one player's side. Pick someone."; acts = btn("look", pick.size ? `Check ${nm([...pick][0])}` : "Check", "main", !pick.size); }
    else { text = `What will you tell the table about ${nm(g.lady.peek.target)}? You can lie.`; hold = `<button class="hold" data-hold="peek">Hold to see ${nm(g.lady.peek.target)}'s side</button>`; acts = btn("say-good", "Good") + btn("say-evil", "Evil") + btn("say-nothing", "Nothing"); }
  } else if (g.phase === "assassin") {
    if (g.dagger === me) { text = "Good won three quests. Name Merlin and you still win."; acts = btn("shoot", pick.size ? `Name ${nm([...pick][0])}` : "Name Merlin", "main", !pick.size); }
    else if (g.evil) { text = `${nm(g.dagger)} will name Merlin. Say who you think it is.`; acts = btn("ready", ready ? "Take that back" : "I've had my say", ready ? "on" : "main"); }
    else text = "Three quests won. Now evil is trying to name Merlin.";
  } else if (g.phase === "over") acts = btn("again", "Play again", "main") + btn("setup", "Change players");
  const html = (text ? `<p>${text}</p>` : "") + hold + `<div class="acts">${acts}${more}</div>`;
  const el = $("#dock");
  if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
}

const DO = {
  propose: () => act("team", { team: [...pick] }).then(d => { if (d) { picking = null; pick.clear(); draw(); } }),
  retake: () => { picking = "team"; pick = new Set(G().team); draw(); },
  toguess: () => { picking = "guess"; pick.clear(); draw(); },
  cancel: () => { picking = null; pick.clear(); draw(); },
  ready: () => act("ready", { off: S.ready.includes(G().me) }),
  yes: () => act("vote", { approve: true }), no: () => act("vote", { approve: false }),
  success: () => act("card", { fail: false }), fail: () => act("card", { fail: true }),
  guess: () => act("guess", { seats: [...pick] }),
  look: () => act("look", { target: [...pick][0] }),
  "say-good": () => act("announce", { said: "good" }), "say-evil": () => act("announce", { said: "evil" }), "say-nothing": () => act("announce", { said: "nothing" }),
  shoot: () => act("shoot", { target: [...pick][0] }),
  again: () => act("start"),
  setup: () => act("lobby"),
  menu: () => {
    openDialog(`<h2>Votes so far</h2>${record()}<p style="margin-top:16px"><button id="mine">Use another device for my seat</button></p><p style="margin-top:8px"><button class="plain" id="leave">Leave and go to the home page</button></p>`);
    $("#mine").onclick = otherDevice;
    $("#leave").onclick = () => { $("#dialog").close(); leave(); };
  },
};
$("#dock").onclick = async e => {
  const b = e.target.closest("[data-do]"); if (!b || b.disabled) return;
  b.disabled = true;
  await DO[b.dataset.do]();
  if (b.isConnected) b.disabled = false;
};
$("#tabs").onclick = e => { if (e.target.dataset.tab) { tab = e.target.dataset.tab; draw(); if (tab === "chat") $("#chat").scrollTop = $("#chat").scrollHeight; } };
$("#say").onsubmit = async e => {
  e.preventDefault();
  const t = e.target.text, text = t.value.trim();
  if (!text) return;
  t.value = "";
  if (!await act("say", { text })) t.value = text;
};

function record() {
  const g = G();
  if (!g.proposals.length) return `<p class="note">No votes yet.</p>`;
  return `<div class="scroll"><table class="votes"><tr><th>Quest</th>${g.seats.map(s => `<th class="name">${esc(s.name)}</th>`).join("")}</tr><tr><th></th>${g.seats.map((s, i) => `<th>${num(i)}</th>`).join("")}</tr>${g.proposals.map((p, k) => {
    const first = p.quest !== g.proposals[k - 1]?.quest, r = p.passed && g.quests[p.quest];
    return `<tr class="${first ? "gap" : ""}"><th>${p.quest + 1}${r ? (r.success ? ' <span class="fine">✓</span>' : ` <span class="bad">✕${r.fails > 1 ? r.fails : ""}</span>`) : ""}</th>${p.votes.map((v, i) =>
      `<td><span class="v ${v ? "yes" : "no"} ${p.team.includes(i) ? "in" : ""} ${p.leader === i ? "led" : ""}" aria-label="${v ? "approved" : "rejected"}${p.team.includes(i) ? ", on the team" : ""}${p.leader === i ? ", leader" : ""}">${v ? "✓" : "✕"}</span></td>`).join("")}</tr>`;
  }).join("")}</table></div><p class="key">✓ approved, ✕ rejected. Gold square: on the team. Gold outline: leader.</p>
  ${g.lady?.log.length ? `<p class="key">Lady of the Lake: ${g.lady.log.map(e => `${nm(e.holder)} on ${nm(e.target)}, “${e.said}”`).join("; ")}.</p>` : ""}`;
}

// ---------- secrets, only while held ----------
function secretHtml(kind) {
  const g = G();
  if (kind === "peek") return g.lady?.peek ? `<h2>${nm(g.lady.peek.target)} is ${g.lady.peek.evil ? "evil" : "good"}</h2>` : "";
  const by = l => Object.keys(g.knows).filter(i => g.knows[i] === l).map(nm), out = [];
  const evil = by("evil"), good = by("good"), pair = by("merlin?");
  if (pair.length) out.push(`${list(pair)}: one is Merlin, the other is Morgana.`);
  if (by("merlin").length) out.push(`${by("merlin")[0]} is Merlin. ${by("morgana")[0]} is Morgana.`);
  if (evil.length) out.push(`${list(evil)} ${evil.length > 1 ? "are" : "is"} evil${g.evil ? ", like you" : ""}.`);
  if (good.length) out.push(`${list(good)} ${good.length > 1 ? "are" : "is"} good.`);
  if (g.evil && g.dagger === g.me && g.role !== "assassin") out.push("You also hold the Assassin's dagger: if good wins three quests, you name Merlin.");
  else if (g.evil && g.dagger !== g.me && g.dagger != null) out.push(`${nm(g.dagger)} names Merlin at the end.`);
  return `<h2>${ROLES[g.role][0]}</h2><p>${ROLES[g.role][1]}</p>${out.map(x => `<p>${x}</p>`).join("")}`;
}
function hideSecret() { $("#secret").hidden = true; $("#secret").innerHTML = ""; }
const holder = t => t.closest?.("#role, .hold");
document.addEventListener("pointerdown", e => { const b = holder(e.target); if (b && S?.game) { $("#secret").innerHTML = secretHtml(b.dataset.hold); $("#secret").hidden = false; } });
["pointerup", "pointercancel", "blur"].forEach(k => addEventListener(k, hideSecret));
document.addEventListener("contextmenu", e => { if (holder(e.target)) e.preventDefault(); });
document.addEventListener("keydown", e => { const b = holder(e.target); if (b && (e.key === " " || e.key === "Enter")) { e.preventDefault(); $("#secret").innerHTML = secretHtml(b.dataset.hold); $("#secret").hidden = false; } });
document.addEventListener("keyup", hideSecret);

// ---------- afterwards ----------
// The server wipes its own copy when it restarts, so a game worth keeping has to be saved here.
async function saveLog() {
  let blob;
  try {
    const r = await fetch("/api/log", { headers: { "X-Token": token } });
    if (!r.ok) throw r;
    blob = await r.blob();
  } catch { return toast("Couldn't save the log. Try again."); }
  const a = document.createElement("a"), p = x => String(x).padStart(2, "0"), d = new Date();
  a.href = URL.createObjectURL(blob);
  a.download = `avalon-${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}

// what evil really went on when it named Merlin: the odds and the reading, not what its bots said aloud
function merlinHunt() {
  const g = G(), c = S.reveal.council;
  if (!c) return "";
  const cols = [["Votes and teams", c.record], ["Conversation", c.reader?.odds], ["Combined", c.final]].filter(x => x[1]), by = cols.at(-1)[1];
  const rows = g.seats.map((s, i) => i).filter(i => !g.seats[i].evil).sort((a, b) => by[b] - by[a]);
  return `<h3>How evil looked for Merlin</h3>
    <div class="scroll"><table class="odds"><tr><th></th>${cols.map(x => `<th>${x[0]}</th>`).join("")}</tr>${rows.map(i =>
      `<tr class="${i === g.shot ? "shot" : ""}"><th>${nm(i)}${g.seats[i].role === "merlin" ? " (Merlin)" : ""}</th>${cols.map(x => `<td>${Math.round(x[1][i] * 100)}%</td>`).join("")}</tr>`).join("")}</table></div>
    ${c.reader?.why ? `<p>From the conversation: “${numbered(c.reader.why)}”</p>` : ""}
    <p class="key">${c.final ? `Evil named ${nm(g.shot)}. ` : `${nm(g.dagger)} made the final choice. These are the bots' odds. `}“Votes and teams” is worked out from every vote, team and quest.${c.reader ? " “Conversation” is an AI's reading of the whole game." : ""}</p>`;
}

function drawReveal() {
  const g = G(), r = S.reveal, el = $("#reveal"), key = S.code + g.reason + S.remarked + r.plans.length + g.proposals.length;
  if (el.dataset.key === key) return;
  el.dataset.key = key;
  const won = (g.winner === "evil") === g.evil;
  const bots = g.seats.map((s, i) => i).filter(i => !g.seats[i].human);
  el.innerHTML = `<h2 class="${g.winner === "evil" ? "bad" : "fine"}">${g.winner === "evil" ? "Evil" : "Good"} wins</h2>
    <p>${esc(g.reason)}. You were ${ROLES[g.role][0]}, so you ${won ? "won" : "lost"}.</p>
    <p><button id="savelog">Save game log</button></p>
    ${r.guesses.map(x => `<p>${nm(x.seat)} guessed evil after quest 3: ${x.right} of ${x.of} right.</p>`).join("")}
    ${merlinHunt()}
    ${r.moments.length ? `<h3>What you may have missed</h3><ul>${r.moments.map(m => `<li>Quest ${m.quest + 1}: <b>${nm(m.seat)}</b> (${ROLES[g.seats[m.seat].role][0]}) ${numbered(m.text)}.</li>`).join("")}</ul>` : ""}
    <h3>What the bots were up to</h3>
    ${bots.map(i => `<details><summary>${nm(i)}, ${ROLES[g.seats[i].role][0]}</summary>${r.plans.filter(p => p.seat === i).map(p => `<p>Quest ${p.quest + 1}: ${numbered(p.why)}</p>`).join("")}</details>`).join("")}
    <h3>Did a bot give itself away?</h3>
    ${S.remarked ? `<p class="note">Noted. Thanks.</p>` : `<form id="remark"><input name="text" maxlength="300" placeholder="Who, and what tipped you off" aria-label="Who gave themselves away, and how"><button>Save</button></form>`}`;
  $("#savelog").onclick = saveLog;
  const f = $("#remark");
  if (f) f.onsubmit = e => { e.preventDefault(); if (f.text.value.trim()) act("remark", { text: f.text.value }); };
}

// ---------- start ----------
(async () => {
  try { info = await (await fetch("/api/info")).json(); } catch { /* the poll loop will show the connection problem */ }
  const h = new URLSearchParams(location.hash.slice(1)), seat = h.get("t"), code = h.get("j")?.toUpperCase();
  if (location.hash) history.replaceState(null, "", location.pathname); // never leave a seat link in the address bar
  if (seat) enter(seat);
  else if (store.get("token") && (!code || code === store.get("code"))) enter(store.get("token"), store.get("code"));
  else home(code);
})();
