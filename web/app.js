// The page. It draws whatever the server says this seat may see, and sends moves back. It holds no hidden state.
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const show = id => ["home", "lobby", "game"].forEach(x => { $("#" + x).hidden = x !== id; });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  get: k => { try { return localStorage.getItem("avalon-" + k); } catch { return null; } },
  set: (k, v) => { try { v == null ? localStorage.removeItem("avalon-" + k) : localStorage.setItem("avalon-" + k, v); } catch { /* private mode */ } },
};

// ---------- language ----------
// The home page follows this device's choice. At a table, everyone gets the language the table was opened in.
let home_lang = store.get("lang") || (navigator.language?.startsWith("zh") ? "zh" : "en");
const zh = () => (S ? S.settings.lang : home_lang) === "zh";
const L = (en, cn) => zh() ? cn : en;
function label() { // the words that sit in index.html
  document.documentElement.lang = zh() ? "zh-CN" : "en";
  document.title = L("Avalon", "阿瓦隆");
  for (const el of document.querySelectorAll("[data-zh]")) { el.dataset.en ??= el.textContent; el.textContent = L(el.dataset.en, el.dataset.zh); }
  for (const a of ["placeholder", "aria-label"]) for (const el of document.querySelectorAll(`[data-zh-${a}]`)) {
    if (!el.hasAttribute("data-en-" + a)) el.setAttribute("data-en-" + a, el.getAttribute(a));
    el.setAttribute(a, el.getAttribute(`data-${zh() ? "zh" : "en"}-${a}`));
  }
  document.querySelectorAll("#lang button").forEach(b => b.setAttribute("aria-selected", b.dataset.lang === home_lang));
}
// what the server says when a move is refused
const REFUSED = {
  "Too many tries. Wait a minute.": "试得太频繁了，等一分钟再来。", "This table is gone": "这一桌已经散了", "Bad request": "请求有误",
  "That passphrase is not right": "口令不对", "Too many open tables": "开着的桌子太多了", "No table with that code": "没有这个桌号",
  "This game has already started": "这一局已经开始了", "The table is full": "这一桌坐满了", "Finish this game first": "先把这一局打完",
  "Go back to the setup page first": "先回到设置页", "That's you": "这是你自己", "A game is already running": "已经有一局在进行中",
  "Too many players for this table size": "人数超过了这一桌的座位", "The log is ready when the game ends": "这一局结束后才能保存记录",
  "The game has not started": "还没开局", "The table has moved on": "已经进行到下一步了", "Unknown move": "无法识别的操作",
  "Avalon needs 5 to 10 players": "阿瓦隆需要5到10人", "More people have joined than that table seats": "已加入的人比这个人数还多",
  "Only the leader picks the team": "只有队长能选人", "You already voted": "你已经投过票了", "Votes are still coming in": "还有人没投票",
  "You are not on this quest": "你不在这次任务里", "You already played a card": "你已经出过牌了", "Your oath binds you: play Success": "好人只能出成功",
  "Cards are still coming in": "还有人没出牌", "You do not hold the Lady of the Lake": "湖中仙女不在你手里",
  "That player has already held the Lady": "这个人已经拿过湖中仙女了", "Look at someone first": "先选一个人查验", "Say good, evil or nothing": "请选择好人、坏人或不公开",
  "You do not hold the dagger": "你不是刺客", "Pick someone on the good side": "请选一个好人阵营的人",
  "That role isn't at this table": "这一桌没有这个身份", "Wrong number of roles": "身份数量不对",
};
const refused = t => L(t, REFUSED[t] || t.replace(/^Pick exactly (\d+) players$/, "要正好选$1个人").replace(/^Pick at most (\d+) evil roles$/, "最多选$1个坏人角色"));

const ROLES_EN = {
  merlin: ["Merlin", "Good. You see evil, except Mordred. Win three quests without evil working out who you are."],
  percival: ["Percival", "Good. You see Merlin and Morgana, but not which is which. Protect the real Merlin."],
  loyal: ["Loyal servant", "Good. You know nothing yet. Work out who to trust."],
  morgana: ["Morgana", "Evil. You look like Merlin to Percival."],
  mordred: ["Mordred", "Evil. Merlin can't see you."],
  assassin: ["Assassin", "Evil. If good wins three quests, you name Merlin to steal the game."],
  minion: ["Minion of Mordred", "Evil. Sink three quests without being caught."],
};
const ROLES_ZH = {
  merlin: ["梅林", "好人。你能看到除莫德雷德以外的坏人。完成三次任务，同时别让坏人认出你。"],
  percival: ["派西维尔", "好人。你能看到梅林和莫甘娜，但分不清谁是谁。保护好真正的梅林。"],
  loyal: ["忠臣", "好人。你什么都不知道，得自己判断该信谁。"],
  morgana: ["莫甘娜", "坏人。在派西维尔眼里，你跟梅林一模一样。"],
  mordred: ["莫德雷德", "坏人。梅林看不到你。"],
  assassin: ["刺客", "坏人。如果好人完成三次任务，你来指认梅林，猜中就翻盘。"],
  minion: ["爪牙", "坏人。别暴露，让三次任务失败。"],
};
const role = r => (zh() ? ROLES_ZH : ROLES_EN)[r];
const LOYALS = { 5: 1, 6: 2, 7: 2, 8: 3, 9: 4, 10: 4 }, EVIL_SEATS = { 5: 2, 6: 2, 7: 3, 8: 3, 9: 3, 10: 4 };
const CHOOSABLE = ["morgana", "mordred", "assassin"]; // evil seats left over are Minions
const has = r => S.settings.evil.includes(r);
function evilText(n, evil) {
  const out = evil.map(r => role(r)[0]), minions = EVIL_SEATS[n] - evil.length;
  if (minions) out.push(minions > 1 ? L(`${minions} Minions`, `${minions}名爪牙`) : role("minion")[0]);
  return list(out) + (evil.includes("assassin") ? "" : L(" (one of them also holds the Assassin's dagger)", "（其中一人兼任刺客）"));
}
// what a role does depends on which others are in play
function roleNote(r) {
  if (r === "merlin" && !has("mordred")) return L("Good. You see every evil player. Win three quests without evil working out who you are.", "好人。你能看到所有坏人。完成三次任务，同时别让坏人认出你。");
  if (r === "percival" && !has("morgana")) return L("Good. You know who Merlin is. Protect them.", "好人。你知道谁是梅林，保护好梅林。");
  return role(r)[1];
}

let info = {}, S = null, version = 0, token = null, ctl = null, running = 0;
let pick = new Set(), picking = null, stage = "", tab = "reveal", chatKey = "", chatCount = 0;

// ---------- talking to the server ----------
async function call(path, data) {
  let r;
  try {
    r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  } catch { toast(L("No connection. Try again.", "连不上服务器，请再试一次。")); return null; }
  const d = r.headers.get("content-type")?.includes("json") ? await r.json() : {};
  if (!r.ok) { toast(refused(String(d.error || d.detail || L("That didn't work", "没成功，请再试一次")))); return null; }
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
      if (r.status === 404) { leave(L("That table has closed.", "这一桌已经散了。")); return; }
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
  token = null; running++; S = null; store.set("token", null);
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
  label();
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
  $("#enter .main").textContent = m === "open" ? L("Open the table", "开桌") : L("Take a seat", "入座");
}
$("#lang").onclick = e => { if (e.target.dataset.lang) { home_lang = e.target.dataset.lang; store.set("lang", home_lang); label(); setMode(mode); } };
$("#pick-mode").onclick = e => e.target.dataset.mode && setMode(e.target.dataset.mode);
$("#enter").onsubmit = async e => {
  e.preventDefault();
  const f = e.target, name = f.name.value.trim();
  store.set("name", name);
  const d = mode === "open"
    ? await call("/api/rooms", { name, n: 7, lady: true, lang: home_lang, passphrase: f.passphrase.value })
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
  const { n, lady, evil } = S.settings, joined = S.lobby.length, full = evil.length >= EVIL_SEATS[n];
  const picks = ["merlin", "percival", "loyal", ...evil, ...(EVIL_SEATS[n] > evil.length ? ["minion"] : [])];
  $("#lobby").innerHTML = `
    <p class="note">${L("Table code", "桌号")}</p><h1 class="code">${esc(S.code)}</h1>
    <div class="invite"><img class="qr" alt="${L("QR code to join this table", "加入这一桌的二维码")}"><p>${L("Scan to join, or open <b>@</b> and type the code.", "扫码加入，或者打开 <b>@</b> 输入桌号。").replace("@", esc(base().replace(/^https?:\/\//, "")))}</p></div>
    <h2>${L("At the table", "已入座")}</h2>
    <ul class="people">${S.lobby.map(x => `<li>${esc(x)}${x === S.you ? L(" (you)", "（你）") : ` <button class="plain" data-out="${esc(x)}" aria-label="${L("Remove", "移除")} ${esc(x)}">${L("Remove", "移除")}</button>`}</li>`).join("")}</ul>
    <p class="note">${n - joined ? L(`${n - joined} bot${n - joined > 1 ? "s" : ""} will fill the other seats.`, `剩下的${n - joined}个座位由机器人补上。`) : L("Every seat is taken.", "已经坐满了。")}</p>
    <h2>${L("Players in total", "总人数")}</h2>
    <div class="segments" id="sizes">${[5, 6, 7, 8, 9, 10].map(k => `<button data-n="${k}" aria-selected="${k === n}" ${k < joined ? "disabled" : ""}>${k}</button>`).join("")}</div>
    <label class="row">${L("Lady of the Lake", "湖中仙女")} <input type="checkbox" id="lady" ${lady ? "checked" : ""}></label>
    <h2>${L("Evil roles", "坏人角色")}</h2>
    <div class="segments" id="evil">${CHOOSABLE.map(r => `<button data-r="${r}" aria-pressed="${evil.includes(r)}" ${!evil.includes(r) && full ? "disabled" : ""}>${role(r)[0]}</button>`).join("")}</div>
    <p class="note">${L(`Good: Merlin, Percival and ${LOYALS[n]} loyal. Evil: ${evilText(n, evil)}.`, `好人：梅林、派西维尔、${LOYALS[n]}名忠臣。坏人：${evilText(n, evil)}。`)}${S.llm ? "" : L(" The bots will use stock lines, because no AI key is set.", "没有设置AI密钥，机器人只会说固定的几句话。")}</p>
    <label>${L("Your role", "你的身份")}<select id="want"><option value="">${L("Random", "随机")}</option>${picks.map(r => `<option value="${r}" ${S.want === r ? "selected" : ""}>${role(r)[0]}</option>`).join("")}</select></label>
    <p class="note">${L("Only you see this. If someone else picks the same role, a coin decides.", "只有你自己看得到。如果别人也选了同一个身份，就抛硬币决定。")}</p>
    <button class="main" id="start">${L("Deal the roles", "发身份")}</button>
    <button class="plain" id="other">${L("Use another device for my seat", "换个设备继续")}</button>`;
  qr($("#lobby .qr"), `${base()}/#j=${S.code}`);
  $("#lobby .people").onclick = e => e.target.dataset.out && act("remove", { name: e.target.dataset.out });
  $("#sizes").onclick = e => e.target.dataset.n && act("settings", { n: +e.target.dataset.n, lady: +e.target.dataset.n >= 7 ? $("#lady").checked : $("#lady").checked && lady });
  $("#lady").onchange = e => act("settings", { n, lady: e.target.checked });
  $("#evil").onclick = e => { const r = e.target.dataset.r; if (r) act("settings", { n, lady, evil: evil.includes(r) ? evil.filter(x => x !== r) : [...evil, r] }); };
  $("#want").onchange = e => act("want", { role: e.target.value || null });
  $("#start").onclick = e => { e.target.disabled = true; act("start").then(d => { if (!d) e.target.disabled = false; }); };
  $("#other").onclick = otherDevice;
}

function otherDevice() {
  openDialog(`<h2>${L("Your seat on another device", "在另一台设备上打开你的座位")}</h2><p>${L("Scan this with your own phone. It opens your seat, with your role, so don't let anyone else scan it.", "用你自己的手机扫。扫码后会直接打开你的座位和身份，别让其他人扫到。")}</p><img class="qr" alt="${L("QR code for your seat", "你的座位二维码")}">`);
  qr($("#dialog .qr"), `${base()}/#t=${token}`);
}
function openDialog(html) { $("#dialog > div").innerHTML = html; $("#dialog").showModal(); }
$("#dialog").onclick = e => { if (e.target === e.currentTarget || "close" in e.target.dataset) e.currentTarget.close(); };

// ---------- the game ----------
const G = () => S.game;
const num = i => `<span class="num">${+i + 1}</span>`; // +i because a seat can arrive as text, and "4" + 1 is "41"
const nm = i => num(i) + esc(G().seats[i].name);
// puts the seat number in front of every player named in a line of text
function numbered(text) {
  const at = new Map(G().seats.map((s, i) => [esc(s.name), i]));
  const any = [...at.keys()].sort((a, b) => b.length - a.length).map(x => x.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&")).join("|");
  return esc(text).replace(new RegExp(`(?<!(?!\\p{sc=Han})[\\p{L}\\p{N}&])(?:${any})(?!(?!\\p{sc=Han})[\\p{L}\\p{N}])`, "gu"), x => num(at.get(x)) + x);
}
const list = a => a.length < 2 ? a.join("") : zh() ? a.join("、") : a.slice(0, -1).join(", ") + " and " + a.at(-1);

function draw() {
  if ((document.documentElement.lang === "zh-CN") !== zh()) label();
  if (!S.game) { drawLobby(); return; }
  const g = G();
  show("game");
  const key = [g.phase, g.quest, g.rejects, g.leader, !!g.lady?.peek, S.guessed].join();
  if (key !== stage) { stage = key; pick = new Set(); picking = autoPick(); if (g.phase !== "over") tab = "reveal"; }
  drawTrack(); drawCast(); drawSeats(); drawChat(); drawTyping(); drawDock();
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
    const label = d ? L(`Quest ${q + 1} ${d.success ? "succeeded" : "failed"}, ${d.fails} fails`, `任务${q + 1}${d.success ? "成功" : "失败"}，${d.fails}张坏票`) : L(`Quest ${q + 1}, team of ${size}${g.two_fails[q] ? ", needs two fails" : ""}`, `任务${q + 1}，需要${size}人${g.two_fails[q] ? "，两张坏票才会失败" : ""}`);
    return `<div class="quest ${cls}" role="img" aria-label="${label}" title="${label}">${d ? (d.success ? "✓" : "✕") : size}${!d && g.two_fails[q] ? "<small>2✕</small>" : ""}</div>`;
  }).join("")}</div>
  <div class="rejects"><div class="pips">${[0, 1, 2, 3, 4].map(i => `<i class="${i < g.rejects ? "x" : ""}"></i>`).join("")}</div>${g.rejects === 4 ? L("Last chance", "最后一次机会") : L("Rejected teams", "连续否决")}</div>`;
}

// every role in this game, for everyone, all game long
function drawCast() {
  const g = G(), k = r => g.cast.filter(x => x === r).length;
  const name = (r, c) => zh() ? (c > 1 ? `${c}名` : "") + role(r)[0]
    : (c > 1 ? `${c} ` : "") + ({ loyal: "Loyal", minion: c > 1 ? "Minions" : "Minion" }[r] || role(r)[0]);
  const side = rs => rs.filter(k).map(r => name(r, k(r))).join(" · ");
  const html = `<b>${L("In this game", "本局角色")}</b><span class="good">${side(["merlin", "percival", "loyal"])}</span>`
    + `<span class="bad">${side(["morgana", "mordred", "assassin", "minion"])}</span>`
    + (k("assassin") ? "" : `<span>${L("one of evil also holds the dagger", "一名坏人兼任刺客")}</span>`);
  const el = $("#cast");
  if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
}

// Who leads now and who leads after them. The server passes the lead on as soon as the votes are counted.
function leaders() {
  const g = G(), last = g.proposals.at(-1);
  if (["team", "talk", "vote"].includes(g.phase) && S.flash !== "votes") return [g.leader, (g.leader + 1) % g.n];
  const lastQuest = g.phase === "quest" && g.quest === 4, done = [true, false].some(x => g.quests.filter(q => q.success === x).length === 3);
  const next = g.phase === "over" || g.phase === "assassin" || lastQuest || done ? -1 : g.leader;
  return [S.flash === "votes" || g.phase === "quest" ? last?.leader ?? -1 : -1, next];
}

function drawSeats() {
  const g = G(), [, can] = limits(), last = g.proposals.at(-1), flash = S.flash === "votes" && last, [now, next] = leaders();
  const el = $("#seats");
  el.style.setProperty("--cols", g.n <= 5 ? 5 : Math.ceil(g.n / 2));
  const team = flash ? last.team : g.phase === "result" ? g.quests.at(-1).team : g.team;
  el.innerHTML = g.seats.map((s, i) => {
    const sub = g.phase === "over" ? role(s.role)[0].split(" ")[0] : [i === g.me && L("You", "你"), i === now && L("Leader", "队长"), g.lady?.holder === i && L("Lady", "仙女")].filter(Boolean).join(" · ") || "&nbsp;";
    const marks = flash ? `<i class="${last.votes[i] ? "yes" : "no"}">${last.votes[i] ? L("Yes", "同意") : L("No", "反对")}</i>`
      : g.phase === "over" && g.shot === i ? `<i class="no">${L("Named", "被刺")}</i>` : S.ready.includes(i) && g.phase !== "over" ? `<i>${L("Ready", "好了")}</i>` : "";
    const cls = [team.includes(i) && !picking && "team", pick.has(i) && "picked", picking && can.includes(i) && !pick.has(i) && "can", s.evil && "evil"].filter(Boolean).join(" ");
    return `<button class="seat ${cls}" data-i="${i}" ${picking && !can.includes(i) ? "disabled" : ""} ${picking ? `aria-pressed="${pick.has(i)}"` : ""}>
      ${i === next ? `<div class="mark next"><i>${L("Next<span> leader</span>", "下一个<span>队长</span>")}</i></div>` : ""}<b>${nm(i)}</b><span>${sub}</span>${marks ? `<div class="mark">${marks}</div>` : ""}</button>`;
  }).join("");
}
$("#seats").onclick = e => {
  const b = e.target.closest(".seat"); if (!b) return;
  const i = +b.dataset.i;
  if (!picking) { // tapping someone starts a message to them
    if (i === G().me || G().phase === "over") return;
    const t = $("#say").text; const who = L(G().seats[i].name, `${i + 1}号`);
    t.value = t.value ? t.value.trimEnd() + L(" ", "") + who + L(" ", "") : who + L(", ", "，"); t.focus();
    return;
  }
  const [max] = limits();
  if (pick.has(i)) pick.delete(i);
  else { if (max === 1) pick.clear(); if (pick.size < max) pick.add(i); else toast(L(`Only ${max} can be chosen. Tap someone to take them off.`, `最多选${max}个，点一下已选的人可以取消。`)); }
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
  $("#typing").innerHTML = t == null ? "" : t === "all" ? L("The table is thinking it over…", "大家正在琢磨…") : L(`${nm(t)} is typing…`, `${nm(t)}正在输入…`);
}

function waitingFor() {
  const w = G().waiting.filter(i => i !== G().me).map(nm);
  return w.length ? L(`Waiting for ${list(w)}.`, `等${list(w)}。`) : L("One moment.", "稍等。");
}
const btn = (what, label, cls = "", off = false) => `<button data-do="${what}" class="${cls}" ${off ? "disabled" : ""}>${label}</button>`;

function drawDock() {
  const g = G(), me = g.me, q = Math.min(g.quest, 4) + 1, ready = S.ready.includes(me), [need] = limits();
  const others = S.humans.filter(h => h !== me && !S.ready.includes(h)).map(nm);
  const more = btn("menu", L("Votes", "投票"), "small");
  let text = "", acts = "", hold = "";
  const team = list(g.team.map(nm));
  if (g.phase === "team") {
    if (g.leader === me) { text = L(`You lead quest ${q}. Pick ${g.size} players.`, `任务${q}由你当队长，选${g.size}个人。`); acts = btn("propose", L("Propose team", "提交队伍") + ` (${pick.size}/${need})`, "main", pick.size !== need); }
    else text = L(`${nm(g.leader)} is choosing ${g.size} players for quest ${q}.`, `${nm(g.leader)}正在为任务${q}选${g.size}个人。`);
  } else if (g.phase === "talk") {
    if (picking === "team") { text = L(`Pick ${g.size} players.`, `选${g.size}个人。`); acts = btn("propose", L("Change team", "更换队伍") + ` (${pick.size}/${need})`, "main", pick.size !== need) + btn("cancel", L("Keep it", "不换了")); }
    else {
      text = L(`<b>${nm(g.leader)}</b> proposes <b>${team}</b>.`, `<b>${nm(g.leader)}</b>提议<b>${team}</b>。`) + (ready && others.length ? L(` Waiting for ${list(others)}.`, `等${list(others)}。`) : "");
      acts = btn("ready", ready ? L("Keep talking", "再聊聊") : L("Ready to vote", "可以投票了"), ready ? "on" : "main") + (g.leader === me ? btn("retake", L("Change team", "更换队伍")) : "");
    }
  } else if (g.phase === "vote") {
    text = g.voted ? L("Your vote is in. ", "你已投票。") + waitingFor() : L(`Send <b>${team}</b> on quest ${q}?${g.rejects === 4 ? " If this fails, evil wins." : ""}`, `让<b>${team}</b>去执行任务${q}吗？${g.rejects === 4 ? "这次再否决，坏人直接获胜。" : ""}`);
    if (!g.voted) acts = btn("yes", L("Approve", "同意")) + btn("no", L("Reject", "反对"));
  } else if (g.phase === "quest") {
    const mine = g.team.includes(me) && !g.played;
    text = mine ? L("You're on the quest. Play a card face down.", "你在任务里，暗出一张牌。") : L(`${team} ${g.team.length > 1 ? "are" : "is"} on quest ${q}. `, `${team}正在执行任务${q}。`) + (g.waiting.length ? waitingFor() : L("The cards are coming in.", "正在收牌。"));
    if (mine) acts = btn("success", L("Success", "成功")) + btn("fail", L("Fail", "失败"));
  } else if (g.phase === "result") {
    const r = g.quests.at(-1);
    if (picking === "guess") { text = L(`Who do you think is evil? Pick up to ${need}. Only you see this until the game ends.`, `你觉得谁是坏人？最多选${need}个。这一局结束前只有你能看到。`); acts = btn("guess", L("Save my guess", "记下我的猜测"), "main", !pick.size) + btn("cancel", L("Skip", "跳过")); }
    else {
      const col = r.success ? "fine" : "bad", next = leaders()[1];
      text = L(`Quest ${g.quest} <b class="${col}">${r.success ? "succeeded" : "failed"}</b> with ${r.fails || "no"} Fail${r.fails === 1 ? "" : "s"}.`, `任务${g.quest}<b class="${col}">${r.success ? "成功" : "失败"}</b>，${r.fails ? `有${r.fails}张坏票` : "没有坏票"}。`)
        + (next < 0 ? "" : next === me ? L(" You lead next.", "下一个队长是你。") : L(` ${nm(next)} leads next.`, `下一个队长是${nm(next)}。`));
      acts = btn("ready", ready ? (others.length ? L(`Waiting for ${list(others)}`, `等${list(others)}`) : L("One moment", "稍等")) : L("Continue", "继续"), "main", ready) + (g.quest === 3 && !S.guessed && !ready ? btn("toguess", L("Guess who's evil", "猜猜谁是坏人")) : "");
    }
  } else if (g.phase === "lady") {
    if (g.lady.holder !== me) text = L(`${nm(g.lady.holder)} holds the Lady of the Lake and is checking someone.`, `${nm(g.lady.holder)}持有湖中仙女，正在查验一个人。`);
    else if (!g.lady.peek) { text = L("The Lady of the Lake shows you one player's side. Pick someone.", "湖中仙女能让你看到一个人的阵营，选一个人。"); acts = btn("look", L("Check", "查验") + (pick.size ? L(" ", "") + nm([...pick][0]) : ""), "main", !pick.size); }
    else { const t = nm(g.lady.peek.target); text = L(`What will you tell the table about ${t}? You can lie.`, `你要怎么跟大家说${t}？可以撒谎。`); hold = `<button class="hold" data-hold="peek">${L(`Hold to see ${t}'s side`, `按住查看${t}的阵营`)}</button>`; acts = btn("say-good", L("Good", "好人")) + btn("say-evil", L("Evil", "坏人")) + btn("say-nothing", L("Nothing", "不公开")); }
  } else if (g.phase === "assassin") {
    if (g.dagger === me) { text = L("Good won three quests. Name Merlin and you still win.", "好人完成了三次任务。指认出梅林，你们还能赢。"); acts = btn("shoot", pick.size ? L("Name ", "指认") + nm([...pick][0]) : L("Name Merlin", "指认梅林"), "main", !pick.size); }
    else if (g.evil) { text = L(`${nm(g.dagger)} will name Merlin. Say who you think it is.`, `${nm(g.dagger)}来指认梅林。说说你觉得是谁。`); acts = btn("ready", ready ? L("Take that back", "我再想想") : L("I've had my say", "我说完了"), ready ? "on" : "main"); }
    else text = L("Three quests won. Now evil is trying to name Merlin.", "三次任务成功，坏人正在找梅林。");
  } else if (g.phase === "over") {
    if (S.want) text = L(`Next game you will be ${role(S.want)[0]}, as you picked.`, `下一局你还是自己选的${role(S.want)[0]}。`);
    acts = btn("again", L("Play again", "再来一局"), "main") + btn("setup", L("Change players", "换人/改设置"));
  }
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
    openDialog(`<h2>${L("Votes so far", "投票记录")}</h2>${record()}<p style="margin-top:16px"><button id="mine">${L("Use another device for my seat", "换个设备继续")}</button></p><p style="margin-top:8px"><button class="plain" id="leave">${L("Leave and go to the home page", "离开，回到首页")}</button></p>`);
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
  if (!g.proposals.length) return `<p class="note">${L("No votes yet.", "还没有投票。")}</p>`;
  return `<div class="scroll"><table class="votes"><tr><th>${L("Quest", "任务")}</th>${g.seats.map(s => `<th class="name">${esc(s.name)}</th>`).join("")}</tr><tr><th></th>${g.seats.map((s, i) => `<th>${num(i)}</th>`).join("")}</tr>${g.proposals.map((p, k) => {
    const first = p.quest !== g.proposals[k - 1]?.quest, r = p.passed && g.quests[p.quest];
    return `<tr class="${first ? "gap" : ""}"><th>${p.quest + 1}${r ? (r.success ? ' <span class="fine">✓</span>' : ` <span class="bad">✕${r.fails > 1 ? r.fails : ""}</span>`) : ""}</th>${p.votes.map((v, i) =>
      `<td><span class="v ${v ? "yes" : "no"} ${p.team.includes(i) ? "in" : ""} ${p.leader === i ? "led" : ""}" aria-label="${v ? L("approved", "同意") : L("rejected", "反对")}${p.team.includes(i) ? L(", on the team", "，在队里") : ""}${p.leader === i ? L(", leader", "，队长") : ""}">${v ? "✓" : "✕"}</span></td>`).join("")}</tr>`;
  }).join("")}</table></div><p class="key">${L("✓ approved, ✕ rejected. Gold square: on the team. Gold outline: leader.", "✓ 同意，✕ 反对。金色底：在队里。金色框：队长。")}</p>
  ${g.lady?.log.length ? `<p class="key">${L("Lady of the Lake: ", "湖中仙女：")}${g.lady.log.map(e => L(`${nm(e.holder)} on ${nm(e.target)}, “${e.said}”`, `${nm(e.holder)}验${nm(e.target)}，${{ good: "说是好人", evil: "说是坏人", nothing: "没公开" }[e.said]}`)).join(L("; ", "；"))}${L(".", "。")}</p>` : ""}`;
}

// ---------- secrets, only while held ----------
function secretHtml(kind) {
  const g = G();
  if (kind === "peek") return g.lady?.peek ? `<h2>${nm(g.lady.peek.target)}${g.lady.peek.evil ? L(" is evil", "是坏人") : L(" is good", "是好人")}</h2>` : "";
  const by = l => Object.keys(g.knows).filter(i => g.knows[i] === l).map(nm), out = [];
  const evil = by("evil"), good = by("good"), pair = by("merlin?");
  if (pair.length) out.push(L(`${list(pair)}: one is Merlin, the other is Morgana.`, `${list(pair)}：一个是梅林，一个是莫甘娜。`));
  if (by("merlin").length) out.push(L(`${by("merlin")[0]} is Merlin.`, `${by("merlin")[0]}是梅林。`));
  if (by("morgana").length) out.push(L(`${by("morgana")[0]} is Morgana.`, `${by("morgana")[0]}是莫甘娜。`));
  if (evil.length) out.push(L(`${list(evil)} ${evil.length > 1 ? "are" : "is"} evil${g.evil ? ", like you" : ""}.`, `${list(evil)}${g.evil ? "和你一样，" : ""}是坏人。`));
  if (good.length) out.push(L(`${list(good)} ${good.length > 1 ? "are" : "is"} good.`, `${list(good)}是好人。`));
  if (g.evil && g.dagger === g.me && g.role !== "assassin") out.push(L("You also hold the Assassin's dagger: if good wins three quests, you name Merlin.", "你还兼任刺客：如果好人完成三次任务，由你指认梅林。"));
  else if (g.evil && g.dagger !== g.me && g.dagger != null) out.push(L(`${nm(g.dagger)} names Merlin at the end.`, `最后由${nm(g.dagger)}指认梅林。`));
  if (g.evil && evil.length) { // the same order the evil bots keep: the dagger first, then by seat number
    const order = [g.me, ...Object.keys(g.knows).filter(i => g.knows[i] === "evil").map(Number)].sort((a, b) => (a !== g.dagger) - (b !== g.dagger) || a - b);
    const who = order.map(i => nm(i) + (i === g.me ? L(" (you)", "（你）") : "")).join(" → "), two = g.two_fails.some(Boolean);
    out.push(L(`Fail order when you share a quest: ${who}. The first of you on the team decides whether to Fail${two ? " (the first two, on the quest that needs two Fails)" : ""}; the others play Success. The bots keep to it.`,
      `同车时的出票顺序：${who}。车上排在最前面的人决定出不出失败${two ? "（需要两张失败的那次任务，由前两人决定）" : ""}，其余的人出成功。机器人都会照这个来。`));
  }
  return `<h2>${role(g.role)[0]}</h2><p>${roleNote(g.role)}</p>${out.map(x => `<p>${x}</p>`).join("")}`;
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
  } catch { return toast(L("Couldn't save the log. Try again.", "没保存成功，请再试一次。")); }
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
  const cols = [[L("Votes and teams", "投票和组队"), c.record], [L("Conversation", "聊天"), c.reader?.odds], [L("Combined", "综合"), c.final]].filter(x => x[1]), by = cols.at(-1)[1];
  const rows = g.seats.map((s, i) => i).filter(i => !g.seats[i].evil).sort((a, b) => by[b] - by[a]);
  return `<h3>${L("How evil looked for Merlin", "坏人是怎么找梅林的")}</h3>
    <div class="scroll"><table class="odds"><tr><th></th>${cols.map(x => `<th>${x[0]}</th>`).join("")}</tr>${rows.map(i =>
      `<tr class="${i === g.shot ? "shot" : ""}"><th>${nm(i)}${g.seats[i].role === "merlin" ? L(" (Merlin)", "（梅林）") : ""}</th>${cols.map(x => `<td>${Math.round(x[1][i] * 100)}%</td>`).join("")}</tr>`).join("")}</table></div>
    ${c.reader?.why ? `<p>${L("From the conversation: ", "从聊天里看出：")}“${numbered(c.reader.why)}”</p>` : ""}
    <p class="key">${c.final ? L(`Evil named ${nm(g.shot)}. `, `坏人指认了${nm(g.shot)}。`) : L(`${nm(g.dagger)} made the final choice. These are the bots' odds. `, `最后由${nm(g.dagger)}决定，这里是机器人算出的概率。`)}${L("“Votes and teams” is worked out from every vote, team and quest.", "“投票和组队”是根据每次投票、组队和任务结果算出来的。")}${c.reader ? L(" “Conversation” is an AI's reading of the whole game.", "“聊天”是AI读完整局后的判断。") : ""}</p>`;
}

function drawReveal() {
  const g = G(), r = S.reveal, el = $("#reveal"), key = S.code + g.reason + S.remarked + r.plans.length + g.proposals.length;
  if (el.dataset.key === key) return;
  el.dataset.key = key;
  const won = (g.winner === "evil") === g.evil;
  const bots = g.seats.map((s, i) => i).filter(i => !g.seats[i].human);
  el.innerHTML = `<h2 class="${g.winner === "evil" ? "bad" : "fine"}">${g.winner === "evil" ? L("Evil wins", "坏人获胜") : L("Good wins", "好人获胜")}</h2>
    <p>${L(`${esc(g.reason)}. You were ${role(g.role)[0]}, so you ${won ? "won" : "lost"}.`, `${esc(g.reason)}。你是${role(g.role)[0]}，你${won ? "赢了" : "输了"}。`)}</p>
    <p><button id="savelog">${L("Save game log", "保存本局记录")}</button></p>
    ${r.guesses.map(x => `<p>${L(`${nm(x.seat)} guessed evil after quest 3: ${x.right} of ${x.of} right.`, `任务3之后，${nm(x.seat)}猜了${x.of}个坏人，猜中${x.right}个。`)}</p>`).join("")}
    ${merlinHunt()}
    ${r.moments.length ? `<h3>${L("What you may have missed", "你可能没注意到")}</h3><ul>${r.moments.map(m => `<li>${L(`Quest ${m.quest + 1}: <b>${nm(m.seat)}</b> (${role(g.seats[m.seat].role)[0]}) ${numbered(m.text)}.`, `任务${m.quest + 1}：<b>${nm(m.seat)}</b>（${role(g.seats[m.seat].role)[0]}）${numbered(m.text)}。`)}</li>`).join("")}</ul>` : ""}
    <h3>${L("What the bots were up to", "机器人当时在想什么")}</h3>
    ${bots.map(i => `<details><summary>${nm(i)}${L(", ", "，")}${role(g.seats[i].role)[0]}</summary>${r.plans.filter(p => p.seat === i).map(p => `<p>${L("Quest ", "任务")}${p.quest + 1}${L(": ", "：")}${numbered(p.why)}</p>`).join("")}</details>`).join("")}
    <h3>${L("Did a bot give itself away?", "有机器人露馅吗？")}</h3>
    ${S.remarked ? `<p class="note">${L("Noted. Thanks.", "记下了，谢谢。")}</p>` : `<form id="remark"><input name="text" maxlength="300" placeholder="${L("Who, and what tipped you off", "是谁？从哪里看出来的？")}" aria-label="${L("Who gave themselves away, and how", "谁露馅了，怎么看出来的")}"><button>${L("Save", "保存")}</button></form>`}`;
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
