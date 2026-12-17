"""Self-play without an LLM: tunes the behaviour model and runs the crack test.

  python eval/simulate.py tune 5 --games 3000 --rounds 10     learn and save brain/params/seats5.json
  python eval/simulate.py test 5 --games 3000                 crack test on the saved model
"""
import argparse
import itertools
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from brain.mind import (CLASS_OF, E, G, L, M, NEG, P, PARAMS, ROLE_CODE, SPECIALS, TEAM_SIZE, Knobs, Mind,  # noqa: E402
                        Model, fails_needed, norm, quest_ctx, specials, worlds)
from brain.plans import draw_plan  # noqa: E402
from server.game import role_set  # noqa: E402


def lineup(n, evil=None):
    """Special roles for a table of n; evil names the chosen evil roles, as a table would."""
    return list(SPECIALS[n]) if evil is None else [ROLE_CODE[r] for r in role_set(n, evil) if r != "loyal"]


def play(model, knobs, rng, lady, sp=None):
    n = model.n
    sp = sp or SPECIALS[n]
    roles = np.array(list(sp) + [L] * (n - len(sp)))
    rng.shuffle(roles)
    mind = Mind(list(roles), model, knobs, rng)
    plain = np.flatnonzero(roles == E)  # the Assassin, if there is one (a Minion shares the code, so either will do)
    mind.dagger = int(rng.choice(plain if len(plain) else np.flatnonzero(roles >= G)))
    mind.heat = rng.uniform(.7, 1.3, n)
    leader = int(rng.integers(n))
    holder, past = (leader - 1) % n, [(leader - 1) % n]
    rec = dict(roles=roles.tolist(), props=[], votes=[], quests=[], states=[], lady=[], snap=[])
    while mind.su < 3 and mind.fa < 3:
        q = mind.quest
        mind.plan = [draw_plan(rng, r >= G, knobs.whim) for r in roles]
        while True:
            rec["states"].append((mind.su, mind.fa, mind.rej))
            mind.leader = leader
            team = mind.propose(leader)
            n_ev = mind.w.evil_i[:, team].sum(1)
            if mind.rej < 4:
                rec["props"].append((q, leader, mind._looks(leader, team, n_ev)[0], team))
            mind.note_proposal(leader, team)
            looks = [mind._looks(s, team, n_ev) for s in range(n)]
            votes = [mind.vote(s, team) for s in range(n)]
            if mind.rej < 4:
                for s in range(n):
                    rec["votes"].append((q, s, looks[s][0], looks[s][1], int(votes[s]), team, leader))
            leader = (leader + 1) % n
            if mind.note_votes(team, votes) or mind.rej > 4:
                break
        fails = sum(mind.card(s, team) for s in team)
        rec["quests"].append((q, mind.su, mind.fa, team, int(fails)))
        mind.note_quest(team, fails)
        if q == 2:
            rec["after3"] = len(rec["votes"])
        if lady and q in (1, 2, 3) and mind.su < 3 and mind.fa < 3:
            t = mind.lady_target(holder, [x for x in range(n) if x not in past])
            said = mind.lady_announce(holder, t)
            mind.note_lady(holder, t, said)
            if said is not None:
                rec["lady"].append((q, holder, t, bool(said)))
            holder = t
            past.append(t)
    rec["su"], rec["hit"] = mind.su, None
    if mind.su == 3:
        g = mind.merlin_guess()
        rec["hit"] = bool(roles[int(np.argmax(g + 1e-9 * rng.random(n)))] == M)
    rec["good"] = mind.su == 3 and not rec["hit"]
    return rec


def _chunk(a):
    model, knobs, lady, count, seed, sp = a
    rng = np.random.default_rng(seed)
    return [play(model, knobs, rng, lady, sp) for _ in range(count)]


def batch(pool, model, knobs, games, seed, lady, sp=None):
    size = max(1, min(25, games // (os.cpu_count() or 4)))
    jobs = [(model, knobs, lady, size, seed * 100003 + i, sp) for i in range(-(-games // size))]
    return [g for c in pool.imap_unordered(_chunk, jobs) for g in c]


def _count(recs, n):
    """Tally behaviour by class."""
    own, vote, lead, fail = np.zeros((5, 3, 2)), np.zeros((5, 3, 3, 2, 2, 2)), np.zeros((5, 3, 2, 3)), np.zeros((30, 5, 5))
    win, hits = np.zeros((4, 4, 5, 2)), []
    for g in recs:
        r = np.array(g["roles"])
        evil, vis = r >= G, (r >= G) & (r != 4)

        def others(s, team):
            return min(2, sum(int(vis[x] if r[s] == M else evil[x]) for x in team if x != s))
        for q, s, b, say, v, team, ld in g["votes"]:
            if s == ld:
                own[CLASS_OF[r[s]], others(s, team), v] += 1
                continue
            vote[CLASS_OF[r[s]], others(s, team), b, int(s in team), say, v] += 1
        for q, s, b, team in g["props"]:
            lead[CLASS_OF[r[s]], b, int(s in team), others(s, team)] += 1
        for q, su, fa, team, k in g["quests"]:
            fail[quest_ctx(q, su, fa), int(evil[team].sum()), k] += 1
        for su, fa, rej in g["states"]:
            win[su, fa, rej] += (1, g["good"])
        if g["hit"] is not None:
            hits.append(g["hit"])
    return vote, own, lead, fail, win, hits


def learn(recs, old, blend):
    """New model from games, smoothed towards the old one, then blended with it."""
    n, new = old.n, Model(old.n)
    vote, own, lead, fail, win, hits = _count(recs, n)
    prior = 12.
    new.vote = (vote[..., 1] + prior * old.vote) / (vote.sum(-1) + prior)
    new.own = (own[..., 1] + prior * old.own) / (own.sum(-1) + prior)
    new.lead = lead + prior * old.lead
    new.lead /= new.lead.sum((1, 2, 3), keepdims=True)
    new.fail = fail + 6 * old.fail
    new.fail /= np.maximum(new.fail.sum(-1, keepdims=True), 1e-9)
    new.win = (win[..., 1] + prior * old.win) / (win[..., 0] + prior)
    new.win[3], new.win[:, 3] = 1 - (np.mean(hits) if hits else .4), 0
    for a in ("vote", "own", "lead", "fail", "win"):
        setattr(new, a, blend * getattr(new, a) + (1 - blend) * getattr(old, a))
    return new


def auc(pos, neg):
    neg = np.sort(neg)
    return float(((np.searchsorted(neg, pos, "left") + np.searchsorted(neg, pos, "right")) / 2).mean() / len(neg))


def _observe(a):
    """An observer who has studied these bots reads games with and without behaviour evidence."""
    model, recs = a
    n, out = model.n, []
    reader = Mind([int(x) for x in recs[0]["roles"]], model)
    w = reader.w  # every game in a run has the same roles
    for g in recs:
        r, lq, lb, snap = np.array(g["roles"]), np.zeros(len(w.role)), np.zeros(len(w.role)), None
        for q, su, fa, team, k in g["quests"]:
            for qq, s, b, tm in g["props"]:
                if qq == q:
                    lb += reader._lead_loglik(s, tm, b)
            for qq, s, b, say, v, tm, ld in g["votes"]:
                if qq == q:
                    o = reader._others(s, tm)
                    pa = model.own[w.cls[:, s], o] if s == ld else model.vote[w.cls[:, s], o, b, int(s in tm), say]
                    pa = np.clip(pa, .02, .98)
                    lb += np.log(pa if v else 1 - pa)
            ne = w.evil_i[:, team].sum(1)
            lq += np.where(ne >= k, np.log(np.clip(model.fail[quest_ctx(q, su, fa), ne, k], .01, 1)), NEG)
            for qq, h, t, said in g["lady"]:
                if qq == q:
                    pr = model.lady[w.evil_i[:, h], w.evil_i[:, t]]
                    lb += np.log(np.clip(pr if said else 1 - pr, .02, .98))
            if q == 2:
                snap = (norm(lq) @ w.evil_i, norm(lq + lb) @ w.evil_i)
        ev = (w.evil == (r >= G)).all(1)
        pm = norm(np.where(ev, lq + lb, NEG)) @ (w.role == M)
        pair = np.where((r == M) | (r == G))[0]
        per = int(np.where(r == P)[0][0])  # Percival always plays
        mk = (w.role[:, per] == P) & (w.pair == ((r == M) | (r == G))).all(1)
        pp = norm(np.where(mk, lq + lb, NEG)) @ (w.role == M)
        out.append((r, snap, bool(r[int(np.argmax(pm))] == M), bool(r[pair[int(np.argmax(pp[pair]))]] == M), g["su"] == 3))
    return out


def crack(pool, recs, old):
    half = len(recs) // 2
    student = learn(recs[:half], old, 1.)
    test = recs[half:half + 1500]
    parts = [(student, test[i::16]) for i in range(16) if test[i::16]]
    res = [x for c in pool.map(_observe, parts) for x in c]
    cards, full = ([], []), ([], [])
    for r, snap, *_ in res:
        for s in range(len(r)):
            i = int(r[s] < G)
            cards[i].append(snap[0][s])
            full[i].append(snap[1][s])
    return dict(cards=auc(*cards), full=auc(*full),
                merlin=np.mean([x[2] for x in res if x[4]]), percival=np.mean([x[3] for x in res]))


def features(g, quests=3):
    """Plain table-talk statistics a sharp human could keep, per seat, after the first few quests. No model of the bots."""
    n, r = len(g["roles"]), np.array(g["roles"])
    Q = [x for x in g["quests"] if x[0] < quests]
    if len(Q) < quests:
        return None
    V = [v for v in g["votes"] if v[0] < quests]
    T = [p for p in g["props"] if p[0] < quests]
    sunk = {q: k >= fails_needed(n, q) for q, su, fa, team, k in Q}
    team_of = {q: set(team) for q, su, fa, team, k in Q}
    sus = np.zeros(n)
    for q, su, fa, team, k in Q:
        for s in team:
            sus[s] += k / len(team) - (.25 if not k else 0)
    votes = np.zeros((len(V) // n, n))
    for i, v in enumerate(V):
        votes[i // n, v[1]] = v[4]
    agree = np.array([[np.mean(votes[:, a] == votes[:, b]) if len(votes) else .5 for b in range(n)] for a in range(n)])
    w = worlds(n, specials(r))
    logic = np.zeros(len(w.role))
    for q, su, fa, team, k in Q:
        ne = w.evil_i[:, team].sum(1)
        logic += np.where(ne >= k, -.7 * (ne > 0) * (k == 0), NEG)
    logic = norm(logic) @ w.evil_i  # best reading of the cards alone, so behaviour gets no credit for logic
    cards, behave = [], []
    for s in range(n):
        on = [q for q in team_of if s in team_of[q]]
        cards.append([logic[s], len(on), sum(sunk[q] for q in on), sum(not sunk[q] for q in on), sus[s],
                      sum(k for q, su, fa, t, k in Q if s in t)] + [float(s in team_of[q]) * (1 + k) for q, su, fa, t, k in Q])
        mine = [v for v in V if v[1] == s]
        f = [np.mean([v[4] for v in mine]) if mine else .5]
        for cond in (lambda v: s in v[5], lambda v: s not in v[5], lambda v: sum(sus[x] for x in v[5]) > 0,
                     lambda v: sum(sus[x] for x in v[5]) <= 0, lambda v: v[0] == 0, lambda v: v[0] == 2, lambda v: v[4] != v[3]):
            z = [v[4] for v in mine if cond(v)]
            f += [np.mean(z) if z else .5, len(z)]
        mates = [x for p in T if p[1] == s for x in p[3] if x != s]
        f += [np.mean([sus[x] for x in mates]) if mates else 0, len(mates), np.mean([s in p[3] for p in T if p[1] == s] or [.5]),
              sum(not v[4] for v in mine if v[6] == s)]
        f += [sum(sus[x] * (agree[s, x] - .5) for x in range(n) if x != s), np.sort(np.delete(agree[s], s))[-1], np.sort(np.delete(agree[s], s))[0]]
        lad = [(h, t, sd) for qq, h, t, sd in g["lady"] if qq < quests]
        # the Lady is official information, so it counts with the cards, not as a behavioural tell
        cards[-1] += [sum(1 for h, t, sd in lad if t == s and sd), sum(1 for h, t, sd in lad if t == s and not sd),
                      sum((1 if sd else -1) * (.1 + sus[t]) for h, t, sd in lad if h == s)]
        behave.append(f)
    return cards, behave, (r >= G).astype(int).tolist()


def detective(recs):
    """A generic learner (gradient-boosted trees) given quest cards only, then cards plus behaviour."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    rows = [x for x in (features(g) for g in recs) if x]
    X1 = np.array([c for a, b, y in rows for c in a])
    X2 = np.hstack([X1, np.array([c for a, b, y in rows for c in b])])
    y = np.array([c for a, b, z in rows for c in z])
    cut = int(len(rows) * .7) * len(rows[0][2])
    out = []
    names = ["vote:approve rate"] + [f"vote:{a} {b}" for a in ("on team", "off team", "suspect team", "clean team", "quest 1", "quest 3", "unlike loyal") for b in ("rate", "count")]
    names += ["lead:suspicion of picks", "lead:picks", "lead:picks self", "lead:votes down own team", "agrees with suspects", "closest ally", "furthest"]
    for X in (X1, X2):
        m = HistGradientBoostingClassifier(max_iter=150, learning_rate=.05, max_leaf_nodes=12, l2_regularization=5.)
        p = m.fit(X[:cut], y[:cut]).predict_proba(X[cut:])[:, 1]
        out.append(auc(p[y[cut:] == 1], p[y[cut:] == 0]))
    rng, tell = np.random.default_rng(0), {}
    for j, nm in enumerate(names):
        Z = X2[cut:].copy()
        rng.shuffle(Z[:, X1.shape[1] + j])
        q = m.predict_proba(Z)[:, 1]
        tell[nm] = out[1] - auc(q[y[cut:] == 1], q[y[cut:] == 0])
    top = sorted(tell.items(), key=lambda x: -x[1])[:5]
    return out + [", ".join(f"{k} {v:.3f}" for k, v in top)]


def summary(recs, n):
    r0 = lambda g: np.array(g["roles"])  # noqa: E731
    app = {k: [] for k in ("evil_ally", "evil_none", "good_evil", "good_clean", "merlin_evil", "loyal_evil")}
    solo, dbl, flip, own = {}, [], [], ([], [])
    for g in recs:
        r = r0(g)
        ev = r >= G
        for q, s, b, say, v, team, ld in g["votes"]:
            if s == ld:
                own[int(ev[s])].append(v)
                continue
            o = any(ev[x] for x in team if x != s)
            app[("evil_ally" if o else "evil_none") if ev[s] else ("good_evil" if o else "good_clean")].append(v)
            if o and r[s] in (M, L):
                app["merlin_evil" if r[s] == M else "loyal_evil"].append(v)
            (flip if ev[s] else dbl).append(v != say)
        for q, su, fa, team, k in g["quests"]:
            if ev[team].sum() == 1 and fails_needed(n, q) == 1:
                solo.setdefault((q + 1, su, fa), []).append(k)
    hit = [g["hit"] for g in recs if g["hit"] is not None]
    return dict(good=np.mean([g["good"] for g in recs]), three=np.mean([g["su"] == 3 for g in recs]),
                own_hit=np.mean(hit) if hit else float("nan"),
                own=[round(float(np.mean(x)), 2) for x in own], self_in=np.mean([s in t for g in recs for q, s, b, t in g["props"]]),
                props=np.mean([len(g["states"]) for g in recs]),
                against_self_evil=np.mean(flip), against_self_good=np.mean(dbl),
                app={k: round(float(np.mean(v)), 2) for k, v in app.items() if v},
                solo={k: f"{np.mean(v):.2f}" for k, v in sorted(solo.items()) if len(v) >= 30})


def show(tag, s, c=None):
    line = (f"{tag} good wins {s['good']:.2f} (three {s['three']:.2f}, own assassin {s['own_hit']:.2f}) "
            f"proposals {s['props']:.1f} | Merlin/loyal back evil teams {s['app'].get('merlin_evil')}/{s['app'].get('loyal_evil')}"
            f" | evil ally/none {s['app'].get('evil_ally')}/{s['app'].get('evil_none')}"
            f" good {s['app'].get('good_evil')}/{s['app'].get('good_clean')}")
    if c:
        line += (f" || CRACK cards {c['cards']:.3f} with behaviour {c['full']:.3f} | studied assassin {c['merlin']:.2f}"
                 f" | studied Percival {c['percival']:.2f}")
    print(line, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["tune", "test", "refit"], help="refit relearns only how many Fails teams show")
    ap.add_argument("seats", type=int)
    ap.add_argument("--games", type=int, default=3000)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--start", type=int, help="start from another table size's behaviour")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--set", nargs="*", default=[], help="knob=value")
    ap.add_argument("--evil", help="evil roles in play, e.g. morgana,assassin (the rest are Minions)")
    a = ap.parse_args()
    knobs = Knobs(a.seats, **{k: float(v) for k, v in (x.split("=") for x in a.set)})
    lady, n, t0 = a.seats >= 7, a.seats, time.time()
    sp = lineup(n, a.evil.split(",") if a.evil else None)
    if a.evil and a.mode == "tune":
        raise SystemExit("tune learns the usual roles; test other roles against them")
    with Pool() as pool:
        model = Model.load(n) if a.mode in ("test", "refit") else Model(n)
        if a.start:
            src = Model.load(a.start)
            model.vote, model.lead, model.win = src.vote, src.lead, src.win
            model.own = src.own
        if a.mode == "refit":
            fail = _count(batch(pool, model, knobs, a.games, 77, lady, sp), n)[3]
            model.fail = fail + 6 * model.fail
            model.fail /= np.maximum(model.fail.sum(-1, keepdims=True), 1e-9)
            model.save(PARAMS / f"seats{n}.json")
            print(f"[{n}] refit the Fail counts from {a.games} games", flush=True)
            return
        if a.mode == "tune":
            for i in range(a.rounds):
                recs = batch(pool, model, knobs, a.games, i + 1, lady, sp)
                show(f"[{n}] round {i + 1} {time.time() - t0:.0f}s", summary(recs, n))
                model = learn(recs, model, max(.2, 1 / (i + 1.5)))
            if not a.no_save:
                model.save(PARAMS / f"seats{n}.json")
        recs = batch(pool, model, knobs, a.games, 999, lady, sp)
        s = summary(recs, n)
        show(f"[{n}] FINAL {a.evil or ''} {' '.join(a.set)}", s, crack(pool, recs, model))
        d = detective(recs)
        print(f"   independent detective after quest 3: official evidence {d[0]:.3f}, with behaviour {d[1]:.3f} | top tells: {d[2]}")
        print("   solo Fail rate by (quest, successes, fails):", s["solo"])
        print(f"   votes against what a loyal would do: evil {s['against_self_evil']:.2f} good {s['against_self_good']:.2f}"
              f" | leaders back own team: good {s['own'][0]} evil {s['own'][1]}, put themselves on it {s['self_in']:.2f}")


if __name__ == "__main__":
    main()
