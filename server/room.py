"""One table: runs the game, paces the bots, and remembers everything so a restart can pick up mid-game."""
import asyncio
import json
import logging
import pickle
import random
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from brain import talk
from brain.llm import VOICES
from brain.mind import Mind
from brain.plans import PERSONAS, draw_plan

from .game import CHOOSABLE, EVIL_SEATS, Game, RuleError, Seat, default_evil, role_set

log = logging.getLogger("avalon.room")
DATA = Path(__file__).resolve().parent.parent / "data"
ROLES_ZH = dict(merlin="梅林", percival="派西维尔", loyal="忠臣", morgana="莫甘娜", mordred="莫德雷德", assassin="刺客", minion="爪牙")
KEEP = ("code", "settings", "players", "game", "mind", "chat", "personas", "voices", "notes", "plans_for", "heard",
        "insider", "talk_key", "talk_from", "queue", "ready", "guesses", "story", "meter", "started", "games_played",
        "remarks", "touched", "floated", "council", "ended")


# Bot math runs on one background thread. Big tables need large scratch arrays, so doing one at a time keeps memory low.
MATH = ThreadPoolExecutor(max_workers=1, thread_name_prefix="math")


def think(fn, *args):
    return asyncio.get_running_loop().run_in_executor(MATH, fn, *args)


def reading_time(text):
    """Seconds a person needs for a line. Chinese packs more into each character but has no spaces to count."""
    han = len(re.findall("[\u3400-\u9fff]", text))
    return .2 * len(re.sub("[\u3400-\u9fff]", " ", text).split()) + .11 * han


class Room:
    def __init__(self, code, llm, settings, speed=1.0):
        self.code, self.llm, self.settings, self.speed = code, llm, settings, speed
        self.players = []  # {token, name}
        self.version, self.changed, self.task, self.typing, self.flash = int(time.time()), asyncio.Event(), None, None, None
        self.prep = None
        self.games_played, self.touched = 0, time.time()
        self._blank()

    def _blank(self):
        self.game = self.mind = None
        self.chat, self.personas, self.voices, self.notes = [], {}, {}, {}
        self.plans_for, self.heard, self.insider = -1, {}, {}
        self.talk_key, self.talk_from, self.queue, self.ready = None, 0, [], set()
        self.guesses, self.story, self.meter, self.started, self.remarks = {}, [], {}, 0, {}
        self.floated, self.council, self.ended = None, None, 0

    # ---------- plumbing ----------
    def bump(self, save=False):
        self.version += 1
        old, self.changed = self.changed, asyncio.Event()
        old.set()
        self.touched = time.time()
        if save:
            self.save()

    def save(self):
        if not self.game:
            return
        (DATA / "rooms").mkdir(parents=True, exist_ok=True)
        path = DATA / "rooms" / f"{self.code}.pkl"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(pickle.dumps({k: getattr(self, k) for k in KEEP}))
        tmp.replace(path)

    @classmethod
    def restore(cls, path, llm, speed=1.0):
        d = pickle.loads(path.read_bytes())  # our own file, written by save()
        r = cls(d["code"], llm, d["settings"], speed)
        for k in KEEP:
            if k in d:  # a save from an older version lacks the newest fields
                setattr(r, k, d[k])
        return r

    async def wait(self, seconds):
        await asyncio.sleep(seconds * self.speed)

    async def until(self, ok, timeout=None):
        end = time.time() + timeout * self.speed if timeout else None
        while not ok():
            ev = self.changed
            try:
                await asyncio.wait_for(ev.wait(), None if end is None else max(.01, end - time.time()))
            except asyncio.TimeoutError:
                return False
        return True

    def table(self, en, zh, kind=None):
        """A line from the table itself. kind marks the ones that code reads back: vote and swap."""
        self.chat.append(dict(who=None, seat=None, text=self.tr(en, zh), human=False, q=self.game.quest if self.game else 0,
                              kind=kind))

    @property
    def evil(self):
        return self.settings.get("evil") or default_evil(self.settings["n"])

    @property
    def lang(self):
        return self.settings.get("lang", "en")

    def tr(self, en, zh):
        return zh if self.lang == "zh" else en

    def say(self, seat, text):
        s = self.game.seats[seat]
        self.chat.append(dict(who=s.name, seat=seat, text=text, human=s.human, q=self.game.quest))

    @property
    def humans(self):
        return [i for i, s in enumerate(self.game.seats) if s.human]

    @property
    def bots(self):
        return [i for i, s in enumerate(self.game.seats) if not s.human]

    def seat_of(self, token):
        p = next((p for p in self.players if secrets.compare_digest(p["token"], token)), None)
        return None if p is None else p.get("seat")

    def all_ready(self):
        return bool(self.humans) and all(h in self.ready for h in self.humans)

    # ---------- lobby ----------
    def join(self, name):
        if self.game and self.game.phase != "over":
            raise RuleError("This game has already started")
        if len(self.players) >= min(8, self.settings["n"]):
            raise RuleError("The table is full")
        name = re.sub(r"[^\w '\-]", "", str(name)).strip()[:14] or "Player"
        taken = {p["name"].lower() for p in self.players} | {p["name"].lower() for p in PERSONAS}
        base, k = name, 2
        while name.lower() in taken:
            name, k = f"{base} {k}", k + 1
        token = secrets.token_urlsafe(12)
        self.players.append(dict(token=token, name=name, seat=None))
        self.bump()
        return token

    def reopen(self):
        """After a game, back to the setup page with the same people, so the size and the guests can change."""
        if self.game and self.game.phase != "over":
            raise RuleError("Finish this game first")
        if self.task and not self.task.done():
            self.task.cancel()
        self._blank()
        self.typing = self.flash = None
        for p in self.players:
            p["seat"] = None
        self.bump()

    def want(self, token, role):
        """A player picks their own role for the next deal, or None for random. Nobody else is told."""
        if self.game and self.game.phase != "over":
            raise RuleError("Finish this game first")
        me = next(p for p in self.players if secrets.compare_digest(p["token"], token))
        # Two players may pick the same role: refusing the second would tell them who has it. The deal settles it.
        if role and role not in role_set(self.settings["n"], self.settings.get("evil")):
            raise RuleError("That role isn't at this table")
        me["want"] = role or None
        self.bump()

    def remove(self, token, name):
        if self.game:
            raise RuleError("Go back to the setup page first")
        if any(p["name"] == name and p["token"] == token for p in self.players):
            raise RuleError("That's you")
        self.players = [p for p in self.players if p["name"] != name]
        self.bump()

    def start(self):
        if self.game and self.game.phase != "over":
            raise RuleError("A game is already running")
        n = self.settings["n"]
        if len(self.players) > n:
            raise RuleError("Too many players for this table size")
        if self.task and not self.task.done():
            self.task.cancel()
        self._blank()
        rng = random.SystemRandom()
        people = rng.sample(PERSONAS, n - len(self.players))
        seats = [(p["name"], p) for p in self.players] + [(p["name"], None) for p in people]
        rng.shuffle(seats)
        want = {i: pl["want"] for i, (_, pl) in enumerate(seats) if pl is not None and pl.get("want")}
        self.game = g = Game.deal([Seat(nm, human=pl is not None) for nm, pl in seats], self.settings["lady"],
                                  roles=role_set(n, self.settings.get("evil")), wants=want)
        g.lang = self.lang
        for i, (_, pl) in enumerate(seats):
            if pl is not None:
                pl["seat"] = i
        self.mind = Mind([s.role for s in g.seats])
        self.mind.dagger = g.dagger
        by_name = {p["name"]: p for p in PERSONAS}
        deck = [v for _ in range(n) for v in rng.sample(VOICES, len(VOICES))]  # an even spread, whatever the table size
        for i in self.bots:
            self.personas[i] = by_name[g.seats[i].name]
            self.mind.heat[i] = self.personas[i]["heat"] * rng.uniform(.85, 1.15)
            self.voices[i] = deck.pop()
            self.heard[i], self.insider[i] = 0, [0.] * n
        self.started = time.time()
        self.games_played += 1
        order = ("merlin", "percival", "morgana", "mordred", "assassin", "minion")
        roles = [(r, g.dealt.count(r)) for r in order if r in g.dealt]
        en = [(f"{k} {r.capitalize()}s" if k > 1 else r.capitalize()) for r, k in roles]
        cn = [(f"{k}名{ROLES_ZH[r]}" if k > 1 else ROLES_ZH[r]) for r, k in roles]
        first, lady = g.seats[g.leader].name, g.seats[g.lady_holder].name if g.lady else ""
        self.table(f"A new game begins with {', '.join(en)}. {first} leads first."
                   + (f" {lady} holds the Lady of the Lake." if lady else ""),
                   f"新的一局开始了，本局有{'、'.join(cn)}。{first}先当队长。"
                   + (f"{lady}持有湖中仙女。" if lady else ""))
        self.launch()
        self.bump(save=True)

    def launch(self):
        self.task = asyncio.create_task(self.run())

    async def run(self):
        try:
            while self.game.phase != "over":
                await getattr(self, f"do_{self.game.phase}")()
                self.bump(save=True)
            self.typing = None
            self.finish()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("table %s stopped", self.code)
            self.table("Something went wrong at this table. Start a new game to continue.", "这一桌出了点问题，请重新开一局。")
            self.bump()

    # ---------- phases ----------
    async def make_plans(self, quest):
        rng = self.mind.rng
        async def one(s):
            kind = draw_plan(rng, self.game.is_evil(s), self.mind.k.whim)
            claim_ok = kind["name"] == "fake_claim" or (self.game.seats[s].role == "percival" and quest >= 2
                                                        and rng.random() < .35)
            claim_ok = claim_ok and quest >= 1 and not any(x["claimed"] for x in self.story if x["seat"] == s)
            notes = await talk.plan(self.llm, self.meter, self.game, self.mind, s, self.personas[s], self.chat,
                                    kind, claim_ok, rng)
            return s, kind, notes
        return quest, await asyncio.gather(*(one(s) for s in self.bots))

    async def ensure_plans(self):
        q = self.game.quest
        if self.plans_for == q:
            return
        quest, plans = await (self.prep or self.make_plans(q))
        self.prep = None
        if quest != q:
            quest, plans = await self.make_plans(q)
        for s, kind, notes in plans:
            self.mind.plan[s] = kind
            self.notes[s] = notes
            self.story.append(dict(quest=q, seat=s, plan=kind["name"], gist=kind["gist"], why=notes["why"],
                                   claimed=notes["claim"] is not None, whim=kind["whim"]))
        self.plans_for = q

    async def do_team(self):
        g = self.game
        await self.ensure_plans()
        if g.seats[g.leader].human:
            await self.until(lambda: g.phase != "team")
            return
        team, _ = await asyncio.gather(think(self.mind.propose, g.leader), self.wait(random.uniform(1.2, 2.2)))
        g.float_team(g.leader, team)

    def line_up(self):
        """Who speaks about this team. Uses personality and public events only, never private knowledge."""
        g, rng = self.game, self.mind.rng
        others = [s for s in self.bots if s != g.leader]
        first = g.rejects == 0
        cap = (len(others) if g.n <= 6 else 4) if first else 2
        score = {s: self.personas[s]["talk"] + .5 * rng.random() + (.25 if s in g.team else 0) for s in others}
        picked = sorted(others, key=lambda s: -score[s])[:cap]
        rng.shuffle(picked)
        out = [(int(s), "talk") for s in picked]
        return ([(g.leader, "team")] if g.leader in self.bots else []) + out

    def goal(self, s, kind, extra=None):
        g = self.game
        t = talk.names(g, g.team)
        if kind == "team":
            return f"You lead and you just proposed {t}. Introduce the team and say briefly why these people."
        if kind == "reply":
            who, text = extra
            return (f'{who} just said: "{text}". Answer them directly. You currently plan to '
                    f"{'approve' if self.mind.said.get(s) else 'reject'} the proposed team ({t}).")
        if kind == "switch":
            out, new = (talk.tag(g, x) for x in extra)
            return (f"The table talked you into swapping {out} for {new}, so the team is now {t}. Tell them, with the "
                    f"reason people gave that convinced you. One sentence.")
        hunch = " You're going with your gut here, maybe against the obvious read. Own that lightly." if (
            self.notes.get(s) or {}).get("whim") else ""
        return (f"You plan to {'APPROVE' if self.mind.said.get(s) else 'REJECT'} the proposed team ({t}). "
                f"Give your take on it or on someone at the table, in line with that. "
                f"Don't just state your vote; give people something to argue with.{hunch}")

    async def utter(self, s, kind, not_before=0., extra=None, vote=None, **tpl):
        g = self.game
        self.typing = s
        self.bump()
        goal = extra if kind in ("lady", "council") else self.goal(s, kind, extra)
        text, _ = await talk.speak(self.llm, self.meter, self.voices[s], g, self.mind, s, self.personas[s], self.chat,
                                   goal, self.notes.get(s) or dict(stance=[0] * g.n, cite=[], claim=None, whim=False),
                                   talk.template(g, s, self.mind.rng, kind, vote=vote, **tpl))
        await asyncio.sleep(max(0., not_before - time.time()))
        self.typing = None
        self.say(s, text)
        if self.notes.get(s):
            self.notes[s]["claim"] = None  # a claim is made once
            self.notes[s]["cite"] = []
        self.bump()
        return time.time() + self.speed * min(9., .8 + reading_time(text))

    def responders(self, msg):
        g, rng, text = self.game, self.mind.rng, msg["text"]
        named = [s for s in talk.mentioned(text, [x.name for x in g.seats]) if s in self.bots]
        if named:
            return named[:2]
        if rng.random() < (.9 if re.search("[?？吗呢]", text) else .5):
            w = np.array([self.personas[s]["talk"] for s in self.bots])
            return [int(rng.choice(self.bots, p=w / w.sum()))]
        return []

    async def do_talk(self):
        g, m = self.game, self.mind
        key, m.leader = (g.quest, g.rejects), g.leader
        if self.talk_key != key:
            self.talk_key, self.talk_from, self.ready = key, len(self.chat), set()
            self.queue, self.floated = None, None
        seen = len(self.chat)
        free_at = time.time()
        while True:
            if self.floated != g.team:  # new team, or a human leader swapped someone
                self.floated = g.team[:]
                m.said = {}
                for s in self.bots:
                    await think(m.intend_vote, s, g.team)
                if self.queue is None:
                    self.queue = self.line_up()
            for c in self.chat[seen:]:
                if c["human"]:
                    for s in self.responders(c):
                        self.queue = [x for x in self.queue if x[0] != s or x[1] == "team"]
                        self.queue.insert(0, (s, "reply", (c["who"], c["text"])))
            seen = len(self.chat)
            if self.all_ready() or (not self.queue and not self.humans):
                break
            if self.queue:
                s, kind, *extra = self.queue.pop(0)
                free_at = await self.utter(s, kind, free_at, extra[0] if extra else None, vote=m.said.get(s))
            else:
                mark = self.version
                await self.until(lambda: self.version != mark)
        self.queue = []
        self.typing = "all"
        self.bump()
        shifts = await self.listen()
        self.typing = None
        if g.leader in self.bots and m.rng.random() < .5:
            swap = m.reconsider(g.leader, g.team, shifts[g.leader])
            if swap:
                team, out, new = swap
                g.float_team(g.leader, team)
                self.floated, m.said = team, {}
                who, off, on = (g.seats[x].name for x in (g.leader, out, new))
                self.table(f"{who} swaps {off} for {on}.", f"{who}把{off}换成了{on}。", "swap")
                await self.utter(g.leader, "switch", extra=(out, new), vote=True)
        said = dict(m.said)
        m.note_proposal(g.leader, g.team)
        m.said = said
        g.open_vote()

    async def listen(self):
        """Every bot weighs the new talk. Returns each bot's change of suspicion."""
        g, n_chat = self.game, len(self.chat)
        async def one(s):
            shift, insider = await talk.read(self.llm, self.meter, g, s, self.personas[s], self.chat, self.heard[s])
            return s, shift, insider
        moved = {}
        for s, shift, insider in await asyncio.gather(*(one(s) for s in self.bots)):
            self.mind.hear(s, shift, .35 * self.personas[s]["sway"])
            self.insider[s] = [a + b for a, b in zip(self.insider[s], insider)]
            self.heard[s] = n_chat
            moved[s] = shift
            if not self.game.is_evil(s):  # for the log: did talk push loyal bots towards the truth?
                for i in range(g.n):
                    if i != s:
                        k = "heard_evil" if g.is_evil(i) else "heard_good"
                        a, b = self.meter.get(k, (0, 0))
                        self.meter[k] = (round(a + shift[i], 2), b + 1)
        return moved

    async def do_vote(self):
        g, m = self.game, self.mind
        for s in self.bots:
            if s not in g.votes:
                g.votes[s] = await think(m.vote, s, g.team)
        self.bump()
        await self.until(lambda: len(g.votes) == g.n)
        await self.wait(.7)
        team, votes = g.team[:], [g.votes[i] for i in range(g.n)]
        broke = [s for s in self.bots if s in m.said and m.said[s] != votes[s]]
        g.count_votes()
        g.proposals[-1]["broke"] = broke
        passed = await think(m.note_votes, team, votes)
        yes = sum(votes)
        went = [g.seats[i].name for i in team]
        self.table(f"{', '.join(went)}: {yes} approve, {g.n - yes} reject. "
                   + ("The quest begins." if passed else "The team is turned down."),
                   f"{'、'.join(went)}：{yes}票同意，{g.n - yes}票反对。" + ("任务开始。" if passed else "队伍被否决。"), "vote")
        self.flash = "votes"
        self.bump(save=True)
        await self.wait(4.5)
        self.flash = None

    async def do_quest(self):
        g, m = self.game, self.mind
        for s in g.team:  # a human may already have played, so check each bot on its own
            if s in self.bots and s not in g.cards:
                g.cards[s] = await think(m.card, s, g.team)
        self.bump()
        await asyncio.gather(self.until(lambda: len(g.cards) == len(g.team)), self.wait(2.5))
        q, self.ready = g.quest + 1, set()
        ok = g.count_cards()
        x = g.quests[-1]
        await think(m.note_quest, x["team"], x["fails"])
        self.table(f"Quest {q} {'succeeds' if ok else 'fails'} with "
                   f"{'no Fail cards' if not x['fails'] else str(x['fails']) + ' Fail card' + ('s' if x['fails'] > 1 else '')}.",
                   f"任务{q}{'成功' if ok else '失败'}，" + (f"有{x['fails']}张坏票。" if x["fails"] else "没有坏票。"))

    async def do_result(self):
        g = self.game
        if g.wins < 3 and g.losses < 3 and self.prep is None and self.plans_for != g.quest:
            self.prep = asyncio.ensure_future(self.make_plans(g.quest))
        self.bump()
        if self.humans:
            await self.until(self.all_ready, timeout=90)
        g.after_result()

    async def do_lady(self):
        g, m = self.game, self.mind
        h = g.lady_holder
        if g.seats[h].human:
            await self.until(lambda: g.phase != "lady")
            return
        await self.wait(2)
        t = await think(m.lady_target, h, g.lady_options())
        t = int(t)
        g.look(h, t)
        told = m.lady_announce(h, t)
        said = {True: "evil", False: "good", None: "nothing"}[told]
        g.announce(h, said)
        m.note_lady(h, t, told)
        self.lady_line(h, t, said)
        await self.utter(h, "lady", extra=f"You just looked at {talk.tag(g, t)} with the Lady of the Lake. "
                         + ("You are keeping the answer to yourself for now. Say so without hinting what it was."
                            if told is None else f"You told the table they are {said.upper()}. Say it in your own words "
                            f"and what it means for the next team."), target=t, said=said)
        await self.wait(1.5)

    def lady_line(self, holder, target, said):
        a, b = (self.game.seats[i].name for i in (holder, target))
        self.table(f"{a} checks {b} with the Lady of the Lake and "
                   + ("keeps the answer private." if said == "nothing" else f"says: {said}."),
                   f"{a}用湖中仙女查验了{b}，" + {"nothing": "结果没有公开。", "good": "说是好人。", "evil": "说是坏人。"}[said])

    async def do_assassin(self):
        g, m = self.game, self.mind
        evil_bots = [s for s in self.bots if g.is_evil(s)]
        if self.flash != "council":
            self.flash = "council"
            self.table("Three quests succeeded. Evil reveals itself and looks for Merlin.", "三次任务成功。坏人亮明身份，开始找梅林。")
            self.ready = set()
            self.typing = "all"
            self.bump()
            extra, read = await talk.name_merlin(self.llm, self.meter, g, evil_bots[0], self.chat) if evil_bots else (0, None)
            extra = np.array(extra)
            self.council = dict(record=m.merlin_guess().round(2).tolist(), reader=read, bots={})  # why evil chose, for the log
            self.typing = None
            self.hunch, top, told = {}, int(np.argmax(read["odds"])) if read else None, False
            for s in evil_bots:
                p = m.merlin_guess(extra + .25 * np.minimum(self.insider[s], 3) + m.rng.normal(0, .25, g.n))
                self.hunch[s] = p
                self.council["bots"][s] = p.round(2).tolist()
                t, second = (int(x) for x in np.argsort(-p)[:2])
                if t != top:
                    why = "No single moment gave them away, only the voting record as a whole. Say that, and don't invent a moment."
                elif told:
                    why = f"A partner has already said why, so agree in a few words and name {talk.tag(g, second)} as your second choice. Give no reason for either."
                else:
                    why, told = f"This is your real reason: “{read['why']}” Put it in your own words and add no other evidence.", True
                await self.utter(s, "council", extra=f"The game is over for hiding: you are openly evil now. Tell your partners you "
                                 f"think {talk.tag(g, t)} is Merlin. {why}", target=t)
                await self.wait(2)
        if g.seats[g.dagger].human:
            await self.until(lambda: g.phase != "assassin")
            return
        partners = [h for h in self.humans if g.is_evil(h)]
        if partners:
            await self.until(lambda: all(h in self.ready for h in partners), timeout=180)
        votes = sum(p ** .8 for p in self.hunch.values()) + 1.5 * self.hunch[g.dagger]
        for c in self.chat[-12:]:  # a human partner's suggestion counts
            if c["human"] and c["seat"] in partners:
                for i in talk.mentioned(c["text"], [x.name for x in g.seats]):
                    if not g.is_evil(i):
                        votes[i] += .5
        self.council["final"] = (votes / votes.sum()).round(2).tolist()
        await self.wait(3)
        g.shoot(g.dagger, int(np.argmax(votes)))
        self.shot_line()
        await self.wait(1.5)

    def shot_line(self):
        a, b = (self.game.seats[i].name for i in (self.game.dagger, self.game.shot))
        self.table(f"{a} names {b} as Merlin.", f"{a}指认{b}是梅林。")

    def reason(self):
        """Why the game ended, in the table's language."""
        g = self.game
        if g.shot >= 0:
            return self.tr(g.reason, f"{g.seats[g.shot].name}{'就是' if g.winner == 'evil' else '不是'}梅林")
        return self.tr(g.reason, "三次任务失败" if g.losses >= 3 else "连续五次否决队伍")

    def finish(self):
        g = self.game
        self.flash, self.ended = None, time.time()
        self.table(f"{'Good' if g.winner == 'good' else 'Evil'} wins. {g.reason}.", f"{self.reason()}，{'好人' if g.winner == 'good' else '坏人'}获胜。")
        self.bump(save=True)
        self.write_log()

    def log(self):
        """The whole finished game as one line of JSON, with every secret in it."""
        g = self.game
        if g is None or g.phase != "over":
            raise RuleError("The log is ready when the game ends")
        row = dict(lang=self.lang, room=self.code, game=self.games_played, when=int(self.started), minutes=round((self.ended - self.started) / 60, 1),
                   roles=[s.role for s in g.seats], names=[s.name for s in g.seats], humans=self.humans, lady=g.lady,
                   proposals=g.proposals, quests=g.quests, lady_log=g.lady_log, shot=g.shot, winner=g.winner,
                   reason=g.reason, chat=self.chat, story=self.story, guesses=self.guesses, remarks=self.remarks,
                   voices=self.voices, meter=self.meter, council=self.council)
        return json.dumps(row, default=lambda o: o.item() if hasattr(o, "item") else str(o))

    def write_log(self):
        DATA.mkdir(exist_ok=True)
        with open(DATA / "games.jsonl", "a") as f:
            f.write(self.log() + "\n")

    # ---------- players' moves ----------
    def act(self, token, kind, d):
        g, me = self.game, self.seat_of(token)
        if kind == "start":
            return self.start()
        if kind == "lobby":
            return self.reopen()
        if kind == "remove":
            return self.remove(token, str(d.get("name", "")))
        if kind == "settings":
            if g and g.phase != "over":
                raise RuleError("Finish this game first")
            old, evil = self.settings, self.settings.get("evil")
            if "evil" not in d and d.get("n", old["n"]) != old["n"] and evil in (None, default_evil(old["n"])):
                evil = None  # the usual roles for one size become the usual roles for the next
            s = clean_settings({"lang": self.lang, "evil": evil, **d}, len(self.players))
            if isinstance(d.get("evil"), list) and len([x for x in CHOOSABLE if x in d["evil"]]) > EVIL_SEATS[s["n"]]:
                raise RuleError(f"Pick at most {EVIL_SEATS[s['n']]} evil roles")
            self.settings = s
            roles = role_set(self.settings["n"], self.settings["evil"])
            for p in self.players:  # a pick the new set no longer has goes back to random
                if p.get("want") and p["want"] not in roles:
                    p["want"] = None
            return self.bump()
        if kind == "want":
            return self.want(token, d.get("role"))
        if g is None or me is None:
            raise RuleError("The game has not started")
        if kind == "say":
            text = re.sub(r"\s+", " ", str(d.get("text", ""))).strip()[:400]
            if text:
                self.say(me, text)
        elif kind == "ready":
            if g.phase not in ("talk", "result", "assassin"):
                raise RuleError("The table has moved on")
            (self.ready.discard if d.get("off") else self.ready.add)(me)
        elif kind == "team":
            g.float_team(me, d.get("team") or [])
            if g.phase == "talk":
                self.ready.discard(me)
        elif kind == "vote":
            g.vote(me, d.get("approve") is True)
        elif kind == "card":
            g.play(me, d.get("fail") is True)
        elif kind == "look":
            g.look(me, int(d.get("target", -1)))
        elif kind == "announce":
            e = g.announce(me, d.get("said"))
            self.mind.note_lady(me, e["target"], {"good": False, "evil": True, "nothing": None}[e["said"]])
            self.lady_line(me, e["target"], e["said"])
        elif kind == "shoot":
            g.shoot(me, int(d.get("target", -1)))
            self.shot_line()
        elif kind == "guess":
            self.guesses[me] = dict(quest=g.quest, seats=[int(x) for x in d.get("seats", []) if 0 <= int(x) < g.n][:4])
        elif kind == "remark":
            if g.phase == "over":
                self.remarks[me] = str(d.get("text", ""))[:300]
                with open(DATA / "remarks.jsonl", "a") as f:
                    f.write(json.dumps(dict(room=self.code, game=self.games_played, who=g.seats[me].name,
                                            text=self.remarks[me])) + "\n")
        else:
            raise RuleError("Unknown move")
        self.bump(save=kind != "say")

    # ---------- what a browser gets ----------
    def view(self, token):
        me = self.seat_of(token)
        mine = next((p for p in self.players if p["token"] == token), {})
        out = dict(v=self.version, code=self.code, settings=dict(self.settings, evil=self.evil), llm=self.llm.on,
                   lobby=[p["name"] for p in self.players], game=None, you=mine.get("name"), want=mine.get("want"))
        g = self.game
        if g is None or me is None:
            return out
        v = g.view(me)
        v["reason"] = self.reason() if g.phase == "over" else ""
        v["proposals"] = [{k: p[k] for k in ("quest", "leader", "team", "votes", "passed")} for p in g.proposals]
        out.update(game=v, chat=self.chat[-250:], typing=self.typing, flash=self.flash, me=me,
                   ready=[h for h in self.humans if h in self.ready and g.phase in ("talk", "result", "assassin")], humans=self.humans, guessed=me in self.guesses,
                   remarked=me in self.remarks)
        if g.phase == "over":
            out["reveal"] = self.reveal()
        return out

    def reveal(self):
        g = self.game
        nm = lambda i: g.seats[i].name  # noqa: E731
        moments = []
        for p in g.proposals:
            for s in self.bots:
                pals = [x for x in p["team"] if x != s and g.is_evil(x)]
                if g.is_evil(s) and pals and not p["votes"][s]:
                    moments.append((p["quest"], s, f"voted against a team with their own partner {nm(pals[0])} on it", f"自己的队友{nm(pals[0])}在队里，却投了反对"))
                if g.seats[s].role == "merlin" and p["votes"][s] and any(g.seats[x].role in ("morgana", "assassin", "minion") for x in p["team"]):
                    moments.append((p["quest"], s, "approved a team they knew had evil on it", "明知队里有坏人，还是投了同意"))
                if s in p.get("broke", []):
                    moments.append((p["quest"], s, "argued one way, then voted the other", "嘴上说一套，投票是另一套"))
        for q, x in enumerate(g.quests):
            for s, fail in x["cards"].items():
                if s in self.bots and g.is_evil(s) and not fail:
                    moments.append((q, s, "was on the quest and played Success", "在任务里出了成功票"))
        moments += [(x["quest"], x["seat"], "spent the quest acting on a whim, against their own judgement", "这一轮一时兴起，跟自己的判断反着来")
                    for x in self.story if x.get("whim")]
        for e in g.lady_log:
            if e["holder"] in self.bots and e["said"] in ("good", "evil") and (e["said"] == "evil") != e["truth"]:
                moments.append((e["quest"], e["holder"], f"lied about {nm(e['target'])} with the Lady of the Lake", f"用湖中仙女查验{nm(e['target'])}后撒了谎"))
        seen, uniq = set(), []
        for x in moments:
            if x not in seen:
                seen.add(x)
                uniq.append(dict(quest=x[0], seat=x[1], text=self.tr(*x[2:]), en=x[2]))
        if len(uniq) > 14:  # keep the juiciest ones at a big table
            rank = ("lied", "on a whim", "knew had evil", "played Success", "own partner", "argued one way")
            uniq = sorted(uniq, key=lambda x: next(i for i, w in enumerate(rank) if w in x["en"]))[:14]
        guesses = [dict(seat=s, right=sum(g.is_evil(x) for x in d["seats"]), of=len(d["seats"]))
                   for s, d in self.guesses.items() if not g.is_evil(s) and d["seats"]]
        return dict(plans=[{k: x[k] for k in ("quest", "seat", "gist", "why")} for x in self.story],
                    moments=sorted(uniq, key=lambda x: x["quest"]), guesses=guesses,
                    council=self.council)


def clean_settings(d, joined=0):
    n = int(d.get("n", 7))
    if not 5 <= n <= 10:
        raise RuleError("Avalon needs 5 to 10 players")
    if joined > n:
        raise RuleError("More people have joined than that table seats")
    evil = d.get("evil")
    evil = [x for x in CHOOSABLE if x in evil] if isinstance(evil, list) else None
    if evil is None or len(evil) > EVIL_SEATS[n]:
        evil = default_evil(n)  # a new size that can't hold the chosen roles starts from the usual ones
    return dict(n=n, lady=bool(d.get("lady", n >= 7)), lang="zh" if d.get("lang") == "zh" else "en", evil=evil)
