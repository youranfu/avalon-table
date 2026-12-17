import asyncio
import itertools
import json
import random
import re
from pathlib import Path

import numpy as np
import pytest

from brain import talk
from brain.llm import LLM
from brain.mind import Mind, worlds, G, M
from brain.plans import PERSONAS, draw_plan
from server.game import EVIL, ROLE_SETS, Game, RuleError, Seat
from server.room import Room


def deal(n, lady=False, seed=1):
    return Game.deal([Seat(f"P{i}", human=i < 2) for i in range(n)], lady, random.Random(seed))


@pytest.mark.parametrize("n,evil", [(5, 2), (6, 2), (7, 3), (8, 3), (9, 3), (10, 4)])
def test_sides_and_worlds(n, evil):
    g = deal(n)
    assert sum(s.role in EVIL for s in g.seats) == evil and len(ROLE_SETS[n]) == n
    assert g.is_evil(g.dagger)
    w = worlds(n)
    assert (w.evil.sum(1) == evil).all() and len(np.unique(w.role, axis=0)) == len(w.role)
    assert Mind([s.role for s in g.seats]).mask[0].any()


def run_random(n, lady, seed):
    """Random legal play; checks that the rules always reach an ending."""
    rng, g = random.Random(seed), deal(n, lady, seed)
    for _ in range(400):
        if g.phase == "over":
            break
        for me in range(n):
            check_secrets(g, me)
        if g.phase == "team":
            g.float_team(g.leader, rng.sample(range(n), g.size))
        elif g.phase == "talk":
            g.open_vote()
        elif g.phase == "vote":
            for i in range(n):
                g.vote(i, rng.random() < .6)
            g.count_votes()
        elif g.phase == "quest":
            for i in g.team:
                g.play(i, g.is_evil(i) and rng.random() < .5)
            g.count_cards()
        elif g.phase == "result":
            g.after_result()
        elif g.phase == "lady":
            g.look(g.lady_holder, rng.choice(g.lady_options()))
            for me in range(n):
                check_secrets(g, me)
            g.announce(g.lady_holder, rng.choice(["good", "evil", "nothing"]))
        elif g.phase == "assassin":
            g.shoot(g.dagger, rng.choice([i for i in range(n) if not g.is_evil(i)]))
    assert g.phase == "over" and g.winner in ("good", "evil")
    return g


def check_secrets(g, me):
    """A view may hold my own role, and only the knowledge my role grants."""
    v, role = g.view(me), g.seats[me].role
    if g.phase == "over":
        return
    for i, s in enumerate(v["seats"]):
        assert s["role"] == (role if i == me else None)
        assert s["evil"] is None or g.phase == "assassin"
    checked = {e["target"] for e in g.lady_log if e["holder"] == me}
    for i, label in v["knows"].items():
        if role == "percival" and g.seats[i].role in ("merlin", "morgana"):
            settled = any(g.seats[t].role in ("merlin", "morgana") for t in checked)
            assert label == (g.seats[i].role if settled else "merlin?")
            continue
        if i in checked:
            assert label == ("evil" if g.is_evil(i) else "good")
        elif role == "merlin":
            assert label == "evil" and g.is_evil(i) and g.seats[i].role != "mordred"
        elif role == "percival":
            assert label == "merlin?" and g.seats[i].role in ("merlin", "morgana")
        else:
            assert role in EVIL and label == "evil" and g.is_evil(i)
    assert all("cards" not in q for q in v["quests"])
    if v["dagger"] is not None:
        assert role in EVIL or g.phase == "assassin"
    if v["lady"] and v["lady"]["peek"]:
        assert g.lady_log[-1]["holder"] == me
    if v["lady"]:
        assert all("truth" not in e for e in v["lady"]["log"])


@pytest.mark.parametrize("n,lady", list(itertools.product(range(5, 11), (False, True))))
def test_random_games_finish(n, lady):
    for seed in range(60):
        run_random(n, lady, seed)


def test_rules_are_enforced():
    g = deal(5)
    with pytest.raises(RuleError):
        g.float_team((g.leader + 1) % 5, [0, 1])
    with pytest.raises(RuleError):
        g.float_team(g.leader, [0, 1, 2])
    with pytest.raises(RuleError):
        g.float_team(g.leader, [0, 0])
    g.float_team(g.leader, [0, 1])
    g.open_vote()
    g.vote(0, True)
    with pytest.raises(RuleError):
        g.vote(0, False)
    for i in range(1, 5):
        g.vote(i, True)
    g.count_votes()
    good = next((i for i in g.team if not g.is_evil(i)), None)
    if good is not None:
        with pytest.raises(RuleError):
            g.play(good, True)


def test_five_rejections_and_two_fail_quest():
    g = deal(7)
    for _ in range(5):
        g.float_team(g.leader, list(range(g.size)))
        g.open_vote()
        for i in range(7):
            g.vote(i, False)
        g.count_votes()
    assert g.winner == "evil"
    g = deal(7)
    g.quests = [dict(team=[0, 1], fails=0, success=True, cards={})] * 2 + [dict(team=[0, 1, 2], fails=1, success=False, cards={})]
    evil = [i for i in range(7) if g.is_evil(i)]
    for count, ok in ((1, True), (2, False)):
        g.phase, g.team, g.cards, g.quests = "quest", (evil + [i for i in range(7) if i not in evil])[:4], {}, g.quests[:3]
        for i in g.team:
            g.play(i, i in evil[:count])
        assert g.count_cards() is ok


def test_bot_overrides():
    g = deal(5)
    m = Mind([s.role for s in g.seats], rng=np.random.default_rng(0))
    evil = [i for i in range(5) if g.is_evil(i)]
    good = [i for i in range(5) if not g.is_evil(i)]
    m.fa = 2
    assert all(m.card(evil[0], [evil[0], good[0]]) for _ in range(50))      # takes the winning Fail
    assert not any(m.card(good[0], [evil[0], good[0]]) for _ in range(50))  # good never fails
    m.rej = 4
    assert all(m.vote(i, [evil[0], good[0]]) for i in range(5))             # fifth proposal always goes
    g7 = deal(7)
    m7 = Mind([s.role for s in g7.seats], rng=np.random.default_rng(0))
    m7.su, m7.fa = 1, 2
    e7, d7 = [i for i in range(7) if g7.is_evil(i)], [i for i in range(7) if not g7.is_evil(i)]
    lone = np.mean([m7.card(e7[0], [e7[0]] + d7[:3]) for _ in range(500)])
    assert .03 < lone < .25                       # can't sink a two-Fail quest, but sometimes a red herring
    assert m7.card(e7[0], e7[:2] + d7[:2])


def test_dice_not_rules():
    """The same evil seat in the same spot does different things."""
    g = deal(5)
    evil = [i for i in range(5) if g.is_evil(i)]
    good = [i for i in range(5) if not g.is_evil(i)]
    m = Mind([s.role for s in g.seats], rng=np.random.default_rng(3))

    def rate(move):
        out = []
        for _ in range(600):
            m.plan[evil[0]] = draw_plan(m.rng, True)
            out.append(move())
        return np.mean(out)
    assert .05 < rate(lambda: m.card(evil[0], [evil[0], good[0]])) < .95
    assert .1 < rate(lambda: m.vote(evil[0], [evil[1], good[0]])) < .95
    m.leader = evil[0]
    assert .6 < rate(lambda: m.vote(evil[0], [evil[0], good[0]])) < .99  # leans towards their own team, not a rule


def test_whims_are_even_and_short():
    """Both sides act on whims equally often, and a whim never outlives its quest (plans are redrawn each quest)."""
    rng = np.random.default_rng(1)
    rate = [np.mean([draw_plan(rng, side)["whim"] is not None for _ in range(8000)]) for side in (True, False)]
    assert abs(rate[0] - rate[1]) < .025 and all(.1 < r < .2 for r in rate)


def test_speaker_never_learns_role():
    """Same public facts and same inputs give the same prompt whatever the bot's role is."""
    g = deal(7, lady=True)
    chat = [dict(who="P0", text="hello", seat=0, human=True)]
    prompts = set()
    for role in ("merlin", "morgana", "mordred", "assassin", "loyal", "percival"):
        g.seats[4].role = role
        prompts.add(talk.speaker_prompt(g, 4, PERSONAS[0], chat, "speak", ["P1 (#2): you suspect them"], [], None))
    assert len(prompts) == 1
    assert not any(w in next(iter(prompts))[1].lower() for w in ("morgana", "mordred", "assassin", "minion"))


def test_cover_belief_blames_partner():
    """After a two-person quest with one Fail, the saboteur's cover story is certain the partner did it."""
    g = deal(5)
    evil = [i for i in range(5) if g.is_evil(i)]
    good = [i for i in range(5) if not g.is_evil(i)]
    m = Mind([s.role for s in g.seats])
    m.note_quest([evil[0], good[0]], 1)
    assert m.suspicion(evil[0])[good[0]] > .99
    assert m.caught(evil[0]) is False
    m2 = Mind([s.role for s in g.seats])
    m2.note_quest(evil, 2)
    assert m2.caught(evil[0])


def test_talk_moves_a_bot():
    g = deal(5, seed=4)
    loyal = next(i for i in range(5) if g.seats[i].role == "loyal")
    other = [i for i in range(5) if i != loyal]
    m = Mind([s.role for s in g.seats])
    before = m.suspicion(loyal)[other[0]]
    z0 = m.approve_logit(loyal, other[:2])
    m.hear(loyal, [2 if i == other[0] else 0 for i in range(5)])
    assert m.suspicion(loyal)[other[0]] > before + .05
    assert m.approve_logit(loyal, other[:2]) < z0
    assert m.vote_logit(loyal, other[:2]) < z0 - 1        # a fair case against someone on the team costs it the vote
    assert m.vote_logit(loyal, other[1:3]) > m.vote_logit(loyal, other[:2])
    m.note_votes(other[:2], [False] * 5)
    assert not m.pull.any()                               # and it fades once the vote is over


@pytest.mark.parametrize("n", range(5, 11))
def test_bot_tables_play_to_the_end(n):
    """Full games through the real room code, without an LLM."""
    async def go():
        r = Room("TEST", LLM(token=""), dict(n=n, lady=n >= 7), speed=0)
        r.save = r.write_log = lambda: None
        r.start()
        await asyncio.wait_for(r.task, 120)
        assert r.game.phase == "over" and r.game.winner
        assert r.reveal()["plans"]
    asyncio.run(go())


@pytest.mark.parametrize("n", (5, 10))
def test_one_human_is_enough(n):
    async def go():
        r = Room("SOLO", LLM(token=""), dict(n=n, lady=True), speed=0)
        r.save = r.write_log = lambda: None
        tok = r.join("Ann")
        r.start()
        await asyncio.wait_for(drive(r, [tok]), 60)
        assert r.game.phase == "over" and r.view(tok)["reveal"]["plans"]
    asyncio.run(go())


def test_save_and_resume(tmp_path, monkeypatch):
    import server.room as room
    monkeypatch.setattr(room, "DATA", tmp_path)

    async def go():
        llm = LLM(token="")
        r = Room("SAVE", llm, dict(n=6, lady=False), speed=0)
        t1, t2 = r.join("Ann"), r.join("Bo")
        r.start()
        for _ in range(60):
            await asyncio.sleep(.02)
            if r.game.phase in ("talk", "vote") or r.seat_of(t1) == r.game.leader or r.seat_of(t2) == r.game.leader:
                break
        r.save()
        r.task.cancel()
        r2 = Room.restore(tmp_path / "rooms" / "SAVE.pkl", llm, speed=0)
        assert r2.game.phase == r.game.phase and r2.seat_of(t1) == r.seat_of(t1)
        r2.launch()
        await drive(r2, [t1, t2])
        assert r2.game.phase == "over"
    asyncio.run(go())


async def drive(r, tokens, limit=6000):
    """Two simulated humans who tap sensible buttons."""
    rng = random.Random(5)
    for _ in range(limit):
        g = r.game
        if g.phase == "over":
            return
        for t in tokens:
            me, v = r.seat_of(t), r.view(t)["game"]
            try:
                if v["phase"] == "team" and g.leader == me:
                    r.act(t, "team", dict(team=rng.sample(range(g.n), g.size)))
                elif v["phase"] in ("talk", "result", "assassin") and me not in r.ready and not (v["phase"] == "assassin" and g.dagger == me):
                    r.act(t, "ready", {})
                elif v["phase"] == "vote" and not v["voted"]:
                    r.act(t, "vote", dict(approve=rng.random() < .7))
                elif v["phase"] == "quest" and me in v["team"] and not v["played"]:
                    r.act(t, "card", dict(fail=False))
                elif v["phase"] == "lady" and g.lady_holder == me:
                    if v["lady"]["peek"]:
                        r.act(t, "announce", dict(said=rng.choice(["good", "evil", "nothing"])))
                    else:
                        r.act(t, "look", dict(target=rng.choice(v["lady"]["options"])))
                elif v["phase"] == "assassin" and g.dagger == me:
                    r.act(t, "shoot", dict(target=rng.choice([i for i in range(g.n) if not g.is_evil(i)])))
            except RuleError:
                pass
        await asyncio.sleep(.004)


@pytest.mark.parametrize("n", range(5, 11))
def test_two_humans_play_to_the_end(n):
    async def go():
        for k in range(4 if n < 9 else 1):
            r = Room("HUMN", LLM(token=""), dict(n=n, lady=n >= 7 or k % 2 == 1), speed=0)
            r.save = r.write_log = lambda: None
            toks = [r.join("Ann"), r.join("Bo")]
            r.start()
            await asyncio.wait_for(drive(r, toks), 120)
            assert r.game.phase == "over", r.game.phase
    asyncio.run(go())


NAMES = ["Ingrid", "Cyrus", "Juniper", "Kofi", "Pearl", "Felix", "Wren", "Noor", "Otis", "Magnus"]


@pytest.mark.parametrize("text,seats", [
    ("3 is lying", [3]), ("I don't trust 5 and 6", [5, 6]), ("why 6 over 3?", [6, 3]), ("#4, why?", [4]), ("2,4,5", [2, 4, 5]),
    ("10 and 1 are evil", [10, 1]), ("Kofi and 2", [4, 2]), ("3's vote was odd", [3]), ("6 votes no every time", [6]),
    ("3 and 4 failed quest 1", [3, 4]), ("How about the original 3 plus Cyrus?", [2]), ("quest 2 had 1 fail, so 4 or 5", [4, 5]),
    ("Look at mission 2 and 3--someone hid", []), ("the same 3-ppl team plus myself", []), ("it was 4-2", []),
    ("we got 3 votes", []), ("need 2 more wins", []), ("my 2 cents", []),
])
def test_seat_numbers_in_chat(text, seats):
    """People can type a seat number for a name, and numbers that count something are left alone."""
    assert [i + 1 for i in talk.mentioned(text, NAMES)] == seats


def test_every_prompt_explains_seat_numbers():
    g = deal(5)
    _, user = talk.speaker_prompt(g, 0, PERSONAS[0], [], "speak", [], [], None)
    assert "seat #3" in user


def test_backup_voice_is_a_careful_one():
    """A failed call must not fall back to a model that misquotes the record."""
    from brain import llm
    assert {llm.BACKUP.get(m, "gpt-6") for m in [*llm.VOICES, llm.READER, llm.PLANNER]} <= set(llm.VOICES)


def test_change_players_after_a_game():
    """The end screen leads back to setup, where the size and the guests can change."""
    async def go():
        r = Room("AGIN", LLM(token=""), dict(n=6, lady=False), speed=0)
        r.save = r.write_log = lambda: None
        r.start()
        with pytest.raises(RuleError):
            r.reopen()  # not in the middle of a game
        await asyncio.wait_for(r.task, 120)
        ann = r.join("Ann")
        r.act(ann, "lobby", {})
        v = r.view(ann)
        assert v["game"] is None and v["you"] == "Ann" and not r.chat
        bo = r.join("Bo")
        with pytest.raises(RuleError):
            r.act(ann, "remove", dict(name="Ann"))
        r.act(ann, "remove", dict(name="Bo"))
        assert r.view(bo)["you"] is None and len(r.players) == 1
        bo = r.join("Bo")
        r.act(ann, "settings", dict(n=7, lady=True))
        r.act(ann, "start", {})
        assert r.game.n == 7 and len(r.humans) == 2 and {r.seat_of(ann), r.seat_of(bo)} == set(r.humans)
        with pytest.raises(RuleError):
            r.act(ann, "lobby", {})
        r.task.cancel()
    asyncio.run(go())


def test_game_log_only_after_the_game(tmp_path, monkeypatch):
    """The log holds every secret, so it opens only when the game is over, and it explains evil's pick for Merlin."""
    monkeypatch.setattr("server.room.DATA", tmp_path)

    async def go():
        found = False
        for _ in range(40):
            r = Room("LOGS", LLM(token=""), dict(n=7, lady=True), speed=0)
            with pytest.raises(RuleError):
                r.log()  # no game yet
            r.start()
            with pytest.raises(RuleError):
                r.log()  # not in the middle of one
            await asyncio.wait_for(r.task, 120)
            d = json.loads(r.log())
            assert len(d["roles"]) == 7 and d["winner"] == r.game.winner and d["chat"] and "token" not in r.log()
            assert (d["council"] is not None) == (d["shot"] >= 0)
            if d["council"]:
                evil = [i for i, x in enumerate(d["roles"]) if x in ("morgana", "mordred", "assassin", "minion")]
                assert sorted(int(s) for s in d["council"]["bots"]) == evil and len(d["council"]["record"]) == 7
                assert abs(sum(d["council"]["final"]) - 1) < .05 and "council" not in json.dumps(r.game.view(0))
                again = Room.restore(tmp_path / "rooms" / "LOGS.pkl", r.llm)
                assert again.council["record"] == d["council"]["record"]
                found = True
                break
        assert found
    asyncio.run(go())


def test_merlin_read_is_kept():
    """What the AI answers about Merlin is kept for the log, next to the weights it becomes."""
    g = deal(5)
    evil = [i for i in range(5) if g.is_evil(i)]

    class Fake:
        on = True

        async def ask(self, *a, **k):
            return dict(odds={str(i + 1): 25 for i in range(5)}, why="Because.")
    weights, read = asyncio.run(talk.name_merlin(Fake(), {}, g, evil[0], []))
    assert read["why"] == "Because." and [i for i in range(5) if read["odds"][i] == 0] == evil
    assert all((weights[i] == 0) == (i in evil) for i in range(5))


def test_first_idea_gets_the_credit():
    """A leader who copies a team someone else named first is not the one who thought of it."""
    g = deal(7)
    say = lambda i, text: dict(who=f"P{i}", seat=i, text=text, q=0)  # noqa: E731
    vote = dict(who=None, seat=None, q=0, text="", kind="vote")
    swap = dict(who=None, seat=None, q=0, text="", kind="swap")
    team = lambda leader, *t: dict(quest=0, leader=leader, team=list(t), votes=[False] * 7, passed=False)  # noqa: E731
    g.proposals = [team(0, 0, 1), team(1, 2, 5)]
    assert talk.first_ideas(g, [say(4, "let's try 3, 6"), vote, vote]) == [(1, 4)]
    assert talk.first_ideas(g, [say(4, "I'd never send 3, 6"), vote, vote]) == []
    assert talk.first_ideas(g, [vote, say(4, "3, 6 works"), vote]) == []  # already on the table
    assert talk.first_ideas(g, [say(1, "3, 6 next"), say(4, "yes, 3, 6"), vote, vote]) == []  # the leader's own idea
    assert talk.first_ideas(g, [say(5, "take me and 3"), vote, vote]) == [(1, 5)]
    assert talk.first_ideas(g, [say(4, "要不36？"), vote, vote]) == [(1, 4)]
    assert talk.first_ideas(g, [say(5, "我和3号"), vote, vote]) == [(1, 5)]
    assert talk.first_ideas(g, [say(4, "36不行"), vote, vote]) == []
    g.proposals = [team(3, 2, 5)]
    assert talk.first_ideas(g, [say(4, "swap in 3, so 3 and 6"), swap, vote]) == [(0, 4)]
    g.proposals = [team(0, 0, 1), team(1, 1, 0)]
    assert talk.first_ideas(g, [vote, vote]) == [(1, 0)]  # proposed by an earlier leader


@pytest.mark.parametrize("text,seats", [
    ("3号有问题", [3]), ("三号你说说看", [3]), ("要不1246？", [1, 2, 4, 6]), ("要不1、2、4、6？", [1, 2, 4, 6]), ("Wren说得对", [4]),
    ("小鱼为什么反对", [3]), ("7号和3号一起", [7, 3]), ("任务2失败了，5号在里面", [5]), ("第3轮谁当队长", []), ("3票同意，4票反对", []),
    ("还有2个坏人", []), ("比分2比1", []), ("2026年", []), ("37 bring a success", [3, 7]), ("256 rejected", [2, 5, 6]), ("it took 25 minutes", [])])
def test_seats_in_chinese_and_run_together(text, seats):
    people = ["Juniper", "Otis", "小鱼", "Wren", "Priya", "Lin", "Cyrus"]
    assert [i + 1 for i in talk.mentioned(text, people)] == seats


def test_chinese_table():
    """Nothing but names stays in English: table messages, stock lines, the end screen and refused moves."""
    latin = re.compile("[A-Za-z]{2,}")

    async def go():
        seen = set()
        for k in range(30):
            r = Room("ZHCN", LLM(token=""), dict(n=7, lady=True, lang="zh"), speed=0)
            r.save = r.write_log = lambda: None
            r.start()
            people = {s.name for s in r.game.seats}
            await asyncio.wait_for(r.task, 120)
            v = r.reveal()
            for text in [c["text"] for c in r.chat] + [x["text"] for x in v["moments"]] + [x["why"] for x in v["plans"]] + [r.reason()]:
                assert not set(latin.findall(text)) - people, text
            seen |= {c["kind"] for c in r.chat if c.get("kind")} | {"shot" if r.game.shot >= 0 else "no shot"}
        assert seen == {"vote", "shot", "no shot"}  # swaps need real talk
        token = r.join("Ann")
        r.act(token, "settings", dict(n=6, lady=False))
        assert r.lang == "zh"  # changing the size keeps the language
    asyncio.run(go())


def test_chinese_prompts_and_lines():
    g = deal(7)
    ask = lambda: talk.speaker_prompt(g, 0, PERSONAS[0], [], "x", [], [], None)[0]  # noqa: E731
    assert "Simplified Chinese" not in ask()
    g.lang = "zh"
    assert "Simplified Chinese" in ask() and "first names" not in ask()
    assert talk.clean("Wren（#4）：我觉得#3有问题，P1 (#2)还行", "Wren") in ("我觉得3号有问题，P1还行", "Wren：我觉得3号有问题，P1还行")


def test_every_refused_move_has_a_chinese_version():
    root = Path(__file__).parent.parent
    page = (root / "web/app.js").read_text()
    for f in ("server/game.py", "server/room.py", "server/app.py"):
        for text in re.findall(r'(?:RuleError|HTTPException)\((?:\d+, )?"([^"]+)"\)', (root / f).read_text()):
            assert f'"{text}": "' in page, text



# ---------- tables that choose their evil roles, and players who choose their own ----------
from brain.mind import D, E, P, SPECIALS, specials  # noqa: E402
from server.game import default_evil, role_set  # noqa: E402


@pytest.mark.parametrize("n", range(5, 11))
def test_usual_roles_unchanged(n):
    assert sorted(role_set(n)) == sorted(ROLE_SETS[n]) and role_set(n, default_evil(n)) == role_set(n)


def test_chosen_evil_roles():
    assert sorted(role_set(7, ["morgana", "assassin"])) == sorted(
        ["merlin", "percival", "loyal", "loyal", "morgana", "assassin", "minion"])
    assert role_set(10, ["assassin"]).count("minion") == 3
    with pytest.raises(RuleError):
        role_set(5, ["morgana", "mordred", "assassin"])  # only two evil seats at five
    for seed in range(20):
        g = Game.deal([Seat(f"P{i}", human=False) for i in range(7)], False, random.Random(seed),
                      roles=role_set(7, ["morgana", "assassin"]))
        assert sum(g.is_evil(i) for i in range(7)) == 3 and g.seats[g.dagger].role == "assassin"
        assert g.in_play("minion") and not g.in_play("mordred")
        g = Game.deal([Seat(f"P{i}", human=False) for i in range(7)], False, random.Random(seed),
                      roles=role_set(7, ["mordred"]))
        assert g.is_evil(g.dagger)  # no Assassin: an evil seat still holds the dagger


def test_merlin_and_percival_without_mordred_and_morgana():
    g = Game.deal([Seat(f"P{i}", human=False) for i in range(8)], False, random.Random(3), roles=role_set(8, ["assassin"]))
    who = {s.role: i for i, s in enumerate(g.seats)}
    evil = {i for i in range(8) if g.is_evil(i)}
    assert set(g.knows(who["merlin"])) == evil  # nobody hides from Merlin
    assert g.knows(who["percival"]) == {who["merlin"]: "merlin"}  # nobody to mistake for Merlin
    m = Mind([s.role for s in g.seats])
    assert m.w.sp == specials([s.role for s in g.seats]) and not m.w.mordred
    assert (m.w.evil[m.mask[who["merlin"]]] == (m.truth >= G)).all()  # Merlin is sure who is evil
    pm = m.w.role[m.mask[who["percival"]]]
    assert (pm[:, who["merlin"]] == M).all()
    rules = talk.rules(g)
    assert "every evil player" in rules and "Percival knows who Merlin is" in rules and "Mordred" not in rules
    assert "Evil roles at this table: Assassin, 2 Minions." in rules


@pytest.mark.parametrize("n,evil", [(5, ["morgana", "assassin"]), (7, ["mordred", "assassin"]), (10, ["morgana"])])
def test_chosen_roles_play_to_the_end(n, evil):
    async def go():
        r = Room("PICK", LLM(token=""), dict(n=n, lady=n >= 7, evil=evil), speed=0)
        r.save = r.write_log = lambda: None
        tok = r.join("Ann")
        r.start()
        assert sorted(r.game.dealt) == sorted(role_set(n, evil)) and r.mind.w.sp == specials(r.game.dealt)
        await asyncio.wait_for(drive(r, [tok]), 90)
        assert r.game.phase == "over" and r.view(tok)["reveal"]["plans"]
    asyncio.run(go())


def test_players_pick_their_roles_in_private():
    asyncio.run(_picks())


async def _picks():
    r = Room("WANT", LLM(token=""), dict(n=7, lady=True), speed=0)
    r.save = r.write_log = lambda: None
    ann, bo = r.join("Ann"), r.join("Bo")
    r.act(ann, "want", dict(role="merlin"))
    with pytest.raises(RuleError):
        r.act(bo, "want", dict(role="minion"))  # the usual seven has no Minion
    assert r.view(ann)["want"] == "merlin" and r.view(bo)["want"] is None
    assert "merlin" not in json.dumps(r.view(bo))  # Bo can't see what Ann picked
    r.act(bo, "want", dict(role="merlin"))       # accepted: refusing would tell Bo who picked it
    got = []
    for _ in range(30):
        r.game = None
        r.start()
        r.task.cancel()
        roles = [r.game.seats[r.seat_of(t)].role for t in (ann, bo)]
        assert roles.count("merlin") == 1  # a coin decides, and the other is dealt at random
        got.append(roles[0] == "merlin")
    assert 0 < sum(got) < 30
    r.game = None
    r.act(bo, "want", dict(role="mordred"))
    r.act(ann, "want", dict(role=None))
    r.start()
    r.task.cancel()
    assert r.game.seats[r.seat_of(bo)].role == "mordred"


def test_role_settings_follow_the_table():
    async def go():
        r = Room("SETS", LLM(token=""), dict(n=7, lady=True), speed=0)
        r.save = r.write_log = lambda: None
        ann = r.join("Ann")
        assert r.view(ann)["settings"]["evil"] == ["morgana", "mordred", "assassin"]
        r.act(ann, "settings", dict(n=5, lady=False))
        assert r.view(ann)["settings"]["evil"] == ["morgana", "mordred"]   # the usual roles for five
        r.act(ann, "settings", dict(n=7, lady=True))
        assert r.view(ann)["settings"]["evil"] == ["morgana", "mordred", "assassin"]
        r.act(ann, "settings", dict(n=7, lady=True, evil=["assassin", "morgana"]))
        r.act(ann, "want", dict(role="minion"))
        r.act(ann, "settings", dict(n=8, lady=True))
        assert r.view(ann)["settings"]["evil"] == ["morgana", "assassin"]  # a chosen set stays when it fits
        with pytest.raises(RuleError):
            r.act(ann, "settings", dict(n=5, lady=True, evil=["morgana", "mordred", "assassin"]))
        r.act(ann, "settings", dict(n=8, lady=True, evil=["morgana", "mordred", "assassin"]))
        assert r.view(ann)["want"] is None  # no Minion any more, so the pick goes back to random
    asyncio.run(go())


def test_games_saved_before_role_choice_still_load():
    g = deal(7)
    m = Mind([s.role for s in g.seats])
    d = m.__getstate__()
    d.pop("sp")
    old = Mind.__new__(Mind)
    old.__setstate__(d)
    assert old.w.sp == tuple(SPECIALS[7]) and len(old.w.role) == len(old.ll_quest)
    g.__dict__.pop("cast")
    assert g.dealt == sorted(ROLE_SETS[7]) and g.in_play("mordred")


def test_fail_order():
    """Evil bots on one quest agree who plays Fail: the dagger first, then by seat number. The first still may pass."""
    roles = ["loyal", "morgana", "merlin", "assassin", "mordred", "percival", "loyal"]
    m = Mind(roles, rng=np.random.default_rng(0))
    m.dagger = 3
    assert m.fail_order([1, 3, 6]) == [3, 1] and m.fail_order([1, 4, 0]) == [1, 4]
    first = [m.card(3, [1, 3, 6]) for _ in range(300)]
    assert not any(m.card(1, [1, 3, 6]) for _ in range(300))  # Morgana leaves it to the dagger
    assert 0 < sum(first) < 300                                # who still can't be counted on
    m.su, m.fa = 2, 1                                          # quest 4 at seven needs two Fails
    assert any(m.card(1, [1, 3, 5, 6]) for _ in range(300)) and not any(m.card(4, [1, 3, 4, 6]) for _ in range(300))
    m.su, m.fa = 0, 2
    assert m.card(1, [1, 3, 6]) and m.card(3, [1, 3, 6])     # a Fail that wins the game: everyone plays it


def test_no_needless_second_fail():
    from eval.simulate import play
    from brain.mind import Knobs, Model
    rng = np.random.default_rng(4)
    for n in (6, 8):
        model, knobs, doubles = Model.load(n), Knobs(n), 0
        for _ in range(25):
            g = play(model, knobs, rng, True)
            ev = np.array(g["roles"]) >= G
            doubles += sum(k > 1 for q, su, fa, team, k in g["quests"] if fa < 2 and ev[team].sum() >= 2
                           and k > (2 if n >= 7 and q == 3 else 1))
        assert doubles == 0
