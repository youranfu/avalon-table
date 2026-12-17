"""How a bot weighs the table: beliefs over every possible role assignment, and dice-based choices.

No LLM here. The same code drives live games and the tuning simulator, so what we tune is what you play.

Vocabulary
  world     one complete assignment of roles to seats
  public    beliefs of an onlooker who knows no roles
  cover     what a loyal servant sitting in seat s would believe
  exposure  how much a move raises the table's suspicion of the bot making it
"""
import itertools
import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np

L, P, M, G, D, E = range(6)  # loyal, percival, merlin, morgana, mordred, plain evil (assassin or minion)
ROLE_CODE = {"loyal": L, "percival": P, "merlin": M, "morgana": G, "mordred": D, "assassin": E, "minion": E}
SPECIALS = {5: [M, P, G, D], 6: [M, P, G, D], 7: [M, P, G, D, E], 8: [M, P, G, D, E],
            9: [M, P, G, D, E], 10: [M, P, G, D, E, E]}
EVIL_COUNT = {5: 2, 6: 2, 7: 3, 8: 3, 9: 3, 10: 4}
TEAM_SIZE = {5: [2, 3, 2, 3, 3], 6: [2, 3, 4, 3, 4], 7: [2, 3, 3, 4, 4],
             8: [3, 4, 4, 5, 5], 9: [3, 4, 4, 5, 5], 10: [3, 4, 4, 5, 5]}
CLASS_OF = np.array([0, 1, 2, 3, 4, 4])  # behaviour classes: loyal, percival, merlin, morgana, other evil
PARAMS = Path(__file__).parent / "params"
NEG = -1e9


def fails_needed(n, quest):
    return 2 if n >= 7 and quest == 3 else 1


def specials(roles):
    """The non-loyal roles in play, in a fixed order. Tables choose their evil roles, so this varies."""
    return tuple(sorted(ROLE_CODE[x] if isinstance(x, str) else int(x) for x in roles if (ROLE_CODE.get(x, x) != L)))


class Worlds:
    def __init__(self, n, sp=None):
        sp = list(sp or SPECIALS[n])
        seats = np.array(list(itertools.permutations(range(n), len(sp))), dtype=np.int8)
        for code in set(sp):  # two Minions swapped are the same world, so keep one order
            at = [j for j, x in enumerate(sp) if x == code]
            for a, b in zip(at, at[1:]):
                seats = seats[seats[:, a] < seats[:, b]]
        role = np.zeros((len(seats), n), dtype=np.int8)
        for j, r in enumerate(sp):
            role[np.arange(len(seats)), seats[:, j]] = r
        self.n, self.role, self.sp = n, role, tuple(sp)
        self.mordred = D in sp
        self.evil = role >= G
        self.visible = self.evil & (role != D)  # the evil Merlin can see
        self.cls = CLASS_OF[role].astype(np.int8)
        self.evil_i = self.evil.astype(np.int16)
        self.visible_i = self.visible.astype(np.int16)
        self.pair = (role == M) | (role == G)  # the two Percival sees


@lru_cache(maxsize=4)  # a big table's worlds take tens of megabytes, so keep only a few sets around
def worlds(n, sp=None):
    return Worlds(n, tuple(sp) if sp else tuple(SPECIALS[n]))  # the order fixes how worlds are numbered


@lru_cache(maxsize=None)
def teams(n, k):
    return np.array(list(itertools.combinations(range(n), k)), dtype=np.int8)


@lru_cache(maxsize=None)
def team_counts(n, k, mordred=True):
    """How many teams show each (leader on team, other evil count), given the leader's class."""
    out = np.ones((5, 2, 3))
    for c in range(5):
        evil = EVIL_COUNT[n] - (1 if c >= 3 else 0)
        if c == 2 and mordred:
            evil -= 1  # Merlin cannot see Mordred
        good = n - 1 - evil
        for on in (0, 1):
            tot = [0, 0, 0]
            for x in range(0, evil + 1):
                if 0 <= k - on - x <= good:
                    tot[min(x, 2)] += math.comb(evil, x) * math.comb(good, k - on - x)
            out[c, on] = np.maximum(tot, 1e-3)
    return out


def norm(logp):
    top = logp.max()
    p = np.exp(logp - top)
    return p / p.sum()


def sigmoid(x):
    return 1 / (1 + math.exp(-max(-40, min(40, x))))


def quest_ctx(q, su, fa):
    return q * 6 + min(fa, 2) * 2 + int(su == 2)


class Model:
    """How each class of player tends to behave, at one table size. Learned from simulated games."""

    def __init__(self, n):
        self.n = n
        # approve probability by [class, other evil on team, how bad the team looks, on team, what a loyal would do]
        self.vote = np.full((5, 3, 3, 2, 2), .5)
        self.vote[..., 1] = .68
        self.vote[..., 0] = .34
        # leader approves their own team by [class, other evil on team]
        self.own = np.full((5, 3), .88)
        # leader's choice by [class, how bad it looks, leader on team, other evil on team]
        self.lead = np.full((5, 3, 2, 3), 1 / 18)
        self.lead[:, :, 1] *= 1.6
        self.lead /= self.lead.sum((1, 2, 3), keepdims=True)
        # number of Fail cards by [context, evil on team]
        self.fail = np.zeros((30, 5, 5))
        for c in range(30):
            rate = .95 if (c % 6) // 2 == 2 else .55
            for e in range(5):
                for k in range(e + 1):
                    r = rate if e == 1 else rate * .65
                    self.fail[c, e, k] = math.comb(e, k) * r ** k * (1 - r) ** (e - k)
        # chance good wins by [successes, fails, rejections]
        self.win = np.zeros((4, 4, 5))
        for a, b, r in itertools.product(range(4), range(4), range(5)):
            self.win[a, b, r] = min(.97, max(.03, .42 + .16 * (a - b) - .03 * r))
        self.win[3], self.win[:, 3] = .62, 0
        # P(announces "evil") by [holder evil, target evil]
        self.lady = np.array([[.02, .98], [.5, .3]])

    ARRAYS = ("vote", "own", "lead", "fail", "win", "lady")

    def save(self, path):
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({a: np.round(getattr(self, a), 4).tolist() for a in self.ARRAYS}))

    @classmethod
    def load(cls, n):
        m, path = cls(n), PARAMS / f"seats{n}.json"
        if path.exists():
            for a, v in json.loads(path.read_text()).items():
                setattr(m, a, np.array(v))
        return m


class Knobs:
    """Strength of each motive. Tuned in eval/simulate.py."""
    heat = .08          # randomness of choices
    evil_hide = .8      # evil avoids looking evil
    patience = 1.6      # extra caution about playing Fail, on top of evil_hide (7 to 10 seats: 20% lower since the Fail order)
    merlin_hide = .4    # Merlin avoids looking like Merlin
    morgana_bait = .35  # Morgana tries to look like Merlin
    lead_self = .12     # leaders like to be on their own team
    lead_back = 2.2     # leaders usually back their own team, but can be talked out of it or bluff
    decoy = .12         # Percival (and, at a third of this, loyals) try to draw the assassin
    word = 1.5          # cost of voting against what you said
    persuade = 1.5      # how hard a fresh, fair argument about someone pulls on the next vote
    odd_fail = .12      # evil alone on a two-Fail quest plays Fail anyway, so one Fail never proves a pair
    hush = .1           # Lady of the Lake holder keeps the answer private
    whim = .15          # chance per bot per quest of playing against its own judgement
    # overrides by table size: evil is bolder at small tables, and held back where it would win too often
    BY_SIZE = {5: dict(patience=1.2), 6: dict(patience=1.2), 8: dict(patience=3.2, heat=.065, whim=.12),
               10: dict(patience=3.2, heat=.065, whim=.12)}

    def __init__(self, n=None, **kw):
        for k, v in {**self.BY_SIZE.get(n, {}), **kw}.items():
            if not hasattr(type(self), k):
                raise KeyError(k)
            setattr(self, k, v)


NEUTRAL_PLAN = {"fail": 0., "approve": 0., "ally": 0., "flip": 1., "wild": 1., "whim": None}


class Mind:
    """Shared public evidence plus each seat's private view, with one method per decision."""

    def __init__(self, roles, model=None, knobs=None, rng=None):
        self.n = n = len(roles)
        self.truth = r = np.array([ROLE_CODE[x] if isinstance(x, str) else x for x in roles])
        self.sp = specials(r)
        self.w = w = worlds(n, self.sp)
        self.model = model or Model.load(n)
        self.k = knobs or Knobs(n)
        self.rng = rng or np.random.default_rng()
        self.su = self.fa = self.rej = 0
        W = len(w.role)
        self.ll_seat = np.zeros((n, W))   # evidence from each seat's own actions
        self.ll_quest = np.zeros(W)       # evidence from quest cards
        self.tilt = np.zeros((n, n))      # talk: how seat i's view of seat j has shifted
        self.pull = np.zeros((n, n))      # talk heard since the last vote
        self.heat = np.ones(n)            # personality: steadier or wilder
        self.plan = [dict(NEUTRAL_PLAN) for _ in range(n)]
        self.said = {}                    # seat -> vote it announced for the current team
        self.leader = -1                  # whoever proposed the current team; they lean towards backing it
        self.lady_claim = [None] * n
        self.dagger = None                # who names Merlin; evil knows, so it can head their Fail order
        evil, vis = r >= G, (r >= G) & (r != D)
        self.evil_known = (w.evil == evil).all(1)       # worlds consistent with what evil knows
        self.merlin_known = (w.visible == vis).all(1)   # ... with what Merlin sees
        self.mask = []
        for s in range(n):
            m = w.role[:, s] == r[s]
            if r[s] == M:
                m = m & self.merlin_known
            elif r[s] == P:
                m = m & (w.pair == ((r == M) | (r == G))).all(1)
            elif r[s] >= G:
                m = m & self.evil_known
            self.mask.append(m)

    def __getstate__(self):
        d = self.__dict__.copy()
        d.pop("w")  # rebuilt on load; it is the same for every game with these roles
        return d

    def __setstate__(self, d):
        self.__dict__.update(d)
        self.sp = d.get("sp") or tuple(SPECIALS[self.n])  # saved before tables chose their roles: the old numbering
        self.w = worlds(self.n, self.sp)

    # ---------- beliefs ----------
    @property
    def quest(self):
        return self.su + self.fa

    def is_evil(self, s):
        return self.truth[s] >= G

    def _public_log(self):
        return self.ll_quest + self.ll_seat.sum(0)

    def public(self):
        return norm(self._public_log())

    def belief(self, s):
        """What seat s really thinks."""
        lp = self._public_log() - self.ll_seat[s] + self.w.evil_i @ self.tilt[s]
        return norm(np.where(self.mask[s], lp, NEG))

    def cover(self, s, talk=True):
        """What a loyal servant in seat s would think, or None if no such world is left."""
        m = self.w.role[:, s] == L
        if talk and self.lady_claim[s]:
            t, said_evil = self.lady_claim[s]
            m = m & (self.w.evil[:, t] == said_evil)
        lp = self._public_log() - self.ll_seat[s]
        if talk:
            lp = lp + self.w.evil_i @ self.tilt[s]
        lp = np.where(m, lp, NEG)
        return None if lp.max() < -1e6 else norm(lp)

    def caught(self, s):
        return self.cover(s, talk=False) is None

    def suspicion(self, s, honest=False):
        """P(evil) per seat as seat s would describe it aloud (cover) or truly believes (honest)."""
        p = self.belief(s) if honest else self.cover(s)
        if p is None:
            p = self.public()
        return p @ self.w.evil_i

    def merlin_odds(self, s=None):
        """P(Merlin) per seat as the evil side sees it."""
        return norm(np.where(self.evil_known, self._public_log(), NEG)) @ (self.w.role == M)

    # ---------- shared features ----------
    def _others(self, s, team):
        """Evil teammates (besides s) on this team, in each world, as s would count them."""
        idx = list(team)
        cnt = self.w.evil_i[:, idx].sum(1)
        if s in team:
            cnt = cnt - self.w.evil_i[:, s]
        return np.minimum(np.where(self.w.role[:, s] == M, self.w.visible_i[:, idx].sum(1), cnt), 2)

    def _p_success(self, evil_on_team):
        """P(quest succeeds) in each world given how many evil are on the team."""
        need, f = fails_needed(self.n, self.quest), self.model.fail[quest_ctx(self.quest, self.su, self.fa)]
        table = np.array([f[e, :need].sum() if e >= need else 1. for e in range(5)], np.float32)
        return table[evil_on_team]

    def _value(self, p_succ):
        """Chance good wins if this team goes, given its success chance."""
        v = self.model.win
        return p_succ * v[self.su + 1, self.fa, 0] + (1 - p_succ) * v[self.su, self.fa + 1, 0]

    def _base_bad(self, k, on):
        need = fails_needed(self.n, self.quest)
        e, others = EVIL_COUNT[self.n], self.n - 1
        pick = k - on
        ok = sum(math.comb(e, x) * math.comb(others - e, pick - x) for x in range(min(need, pick + 1))
                 if pick - x <= others - e)
        return max(1 - ok / math.comb(others, pick), .05)

    def _looks(self, s, team, n_evil):
        """Public features of seat s facing this team: how bad it looks (0-2) and what a loyal would vote."""
        c = self.cover(s, talk=False)
        if c is None:
            return 2, 0
        need, on = fails_needed(self.n, self.quest), int(s in team)
        bad = float(c @ (n_evil >= need)) / self._base_bad(len(team), on)
        gain = self._value(float(c @ self._p_success(n_evil))) - self._reject_value()
        return (0 if bad < .8 else 1 if bad < 1.1 else 2), int(gain > 0)

    def _reject_value(self):
        return 0. if self.rej >= 4 else float(self.model.win[self.su, self.fa, self.rej + 1])

    def _approve_prob(self, s, team, n_evil):
        if s == self.leader:
            return np.clip(self.model.own[self.w.cls[:, s], self._others(s, team)], .03, .97)
        b, say = self._looks(s, team, n_evil)
        on = int(s in team)
        pa = self.model.vote[self.w.cls[:, s], self._others(s, team), b, on, say]
        return np.clip(pa, .03, .97)

    def _hide(self, s):
        """How much staying hidden still matters for evil, as the game runs out."""
        return self.k.evil_hide * [1.1, 1.05, 1., .7, .3][self.quest] * (.5 if self.su == 2 else 1.)

    def _look_cost(self, s, pub_if, merlin_if):
        """Cost of a move given the table's beliefs after it. Callers compare two moves by subtracting."""
        r = self.truth[s]
        if r >= G:
            cost = self._hide(s) * float(pub_if() @ self.w.evil_i[:, s])
            if r == G:
                cost -= self.k.morgana_bait * float(pub_if() @ (self.w.role[:, s] == M))
            return cost
        if r == M:
            return self.k.merlin_hide * (.7 + .3 * self.su) * float(merlin_if() @ (self.w.role[:, s] == M))
        share = 1. if r == P else .33
        return -self.k.decoy * share * float(pub_if() @ (self.w.role[:, s] == M))

    # ---------- decisions ----------
    def _pick(self, values, s):
        p = norm(np.asarray(values, float) / (self.k.heat * self.heat[s]))
        return int(self.rng.choice(len(p), p=p))

    def propose(self, s):
        n, k = self.n, TEAM_SIZE[self.n][self.quest]
        every = teams(n, k)
        bel = self.belief(s)
        cov = self.cover(s)
        cov = self.public() if cov is None else cov
        if len(every) > 48:
            risk = cov @ self.w.evil_i
            best = np.argsort(risk[every].sum(1))[:8]
            pick = np.unique(np.concatenate([best, self.rng.choice(len(every), 40, replace=False)]))
            every = every[pick]
        on = (every == s).any(1).astype(int)
        # odds of 0..4 evil on each candidate team, one team at a time to keep memory flat at 10 seats
        mine, seen = np.zeros((len(every), 5)), np.zeros((len(every), 5))
        for j, t in enumerate(every):
            count = self.w.evil_i[:, t].sum(1)
            mine[j], seen[j] = np.bincount(count, bel, 5), np.bincount(count, cov, 5)
        ok = self._p_success(np.arange(5))
        gain, looks = self._value(mine @ ok), self._value(seen @ ok)
        u = (-gain if self.is_evil(s) else gain) + self.k.lead_self * on + .35 * looks
        # exposure of each choice
        need = fails_needed(n, self.quest)
        bad = np.array([seen[j, need:].sum() / self._base_bad(k, on[j]) for j in range(len(every))])
        b = np.where(bad < .8, 0, np.where(bad < 1.1, 1, 2))
        pub, mer = self.public(), norm(np.where(self.evil_known if self.is_evil(s) else self.merlin_known,
                                                self._public_log(), NEG))
        cost = []
        for j, t in enumerate(every):
            lik = np.exp(self._lead_loglik(s, t, int(b[j])))
            def after(p, lik=lik):
                q = p * lik
                return q / q.sum()
            cost.append(self._look_cost(s, lambda: after(pub), lambda: after(mer)))
        u = u - np.array(cost) + self.plan[s]["ally"] * .05 * self._ally_flags(s, every)
        return sorted(int(x) for x in every[self._pick(u / self.plan[s]["wild"], s)])

    def reconsider(self, s, team, shift):
        """After hearing the table, swap one player if the talk turned s against them. Returns (new team, out, in) or None.
        The case is made from the cover view, so it always sounds like a loyal's; s's real aims only get a veto."""
        sus = self.suspicion(s)
        inside = [x for x in team if x != s and shift[x] > 0]
        outside = [x for x in range(self.n) if x not in team and x != s and shift[x] <= 0]
        if not inside or not outside or self.rej >= 4:
            return None
        out = max(inside, key=lambda x: sus[x] + .1 * shift[x])
        new = min(outside, key=lambda x: sus[x] + .02 * self.rng.random())
        if sus[new] > sus[out] - .04:
            return None
        t = sorted([x for x in team if x != out] + [new])
        bel = self.belief(s)
        worth = [self._value(float(bel @ self._p_success(self.w.evil_i[:, x].sum(1)))) for x in (list(team), t)]
        gain = (worth[1] - worth[0]) * (-1 if self.is_evil(s) else 1)
        return (t, out, new) if gain > -.05 or self.rng.random() < .3 else None

    def _ally_flags(self, s, every):
        if not self.is_evil(s):
            return np.zeros(len(every))
        pals = [x for x in range(self.n) if x != s and self.truth[x] >= G]
        return np.isin(every, pals).any(1).astype(float)

    def _lead_loglik(self, s, team, b):
        on, cls = int(s in team), self.w.cls[:, s]
        oth = self._others(s, team)
        cnt = team_counts(self.n, len(team), self.w.mordred)[cls, on, oth]
        return np.log(np.clip(self.model.lead[cls, b, on, oth], 1e-3, 1) / cnt)

    def approve_logit(self, s, team):
        n_evil = self.w.evil_i[:, list(team)].sum(1)
        g = self._value(float(self.belief(s) @ self._p_success(n_evil)))
        d = .375 * (g - self._reject_value())
        x = -d if self.is_evil(s) else d
        pa = self._approve_prob(s, team, n_evil)
        pub, mer = self._public_log(), np.where(self.evil_known if self.is_evil(s) else self.merlin_known,
                                                self._public_log(), NEG)
        yes = self._look_cost(s, lambda: norm(pub + np.log(pa)), lambda: norm(mer + np.log(pa)))
        no = self._look_cost(s, lambda: norm(pub + np.log(1 - pa)), lambda: norm(mer + np.log(1 - pa)))
        z = (x - (yes - no)) / (self.k.heat * self.heat[s] * .375) + self.k.lead_back * (s == self.leader)
        plan = self.plan[s]
        return plan["flip"] * z + plan["approve"] + plan["ally"] * float(self._ally_flags(s, np.array([team]))[0])

    def intend_vote(self, s, team):
        """Decide before speaking; the speaker then argues for this."""
        v = self.rej >= 4 or bool(self.rng.random() < sigmoid(self.approve_logit(s, team)))
        self.said[s] = v
        return v

    def vote(self, s, team):
        if self.rej >= 4:
            return True  # a fifth rejection hands evil the game, and evil would expose itself by trying
        return bool(self.rng.random() < sigmoid(self.vote_logit(s, team)))

    def vote_logit(self, s, team):
        z = self.approve_logit(s, team)
        if s in self.said:
            z = .5 * z + (self.k.word if self.said[s] else -self.k.word)
        # Every role reacts to a good argument in the same way. Evil and Merlin have to look persuadable too.
        off = [x for x in range(self.n) if x not in team]
        return z - self.k.persuade * float(self.pull[s, list(team)].sum() - .5 * self.pull[s, off].sum())

    def fail_order(self, team):
        """Evil on this team in the order they agreed for playing Fail: the dagger first, then by seat number.
        Every evil player can work this out, since evil know each other and who holds the dagger, but not each other's roles."""
        d = self.__dict__.get("dagger")  # games saved before the order existed go by seat number alone
        return sorted((x for x in team if self.is_evil(x)), key=lambda x: (x != d, x))

    def card(self, s, team):
        """True = play Fail. Only the first evil in the Fail order decides (the first two on a two-Fail quest);
        the rest play Success, so evil never shows its numbers with a needless second Fail."""
        if not self.is_evil(s):
            return False
        need = fails_needed(self.n, self.quest)
        order = self.fail_order(team)
        if len(order) < need:
            return bool(self.rng.random() < self.k.odd_fail)  # can't sink the quest; now and then, a red herring
        if self.fa == 2:
            return True   # this card can win the game
        if order.index(s) >= need:
            return False  # a partner ahead in the order carries the Fail
        pals = need - 1   # the others who share the decision
        ctx = quest_ctx(self.quest, self.su, self.fa)
        row = self.model.fail[ctx, pals + 1]
        rate = float(row @ np.arange(5)) / (pals + 1)
        n_evil = self.w.evil_i[:, list(team)].sum(1)
        v = self.model.win
        good_s, good_f = v[self.su + 1, self.fa, 0], v[self.su, self.fa + 1, 0]
        # exposure as judged by each other player, who knows they themselves are loyal
        base = self._public_log()
        views = [norm(np.where(self.w.role[:, x] == L, base, NEG)) for x in range(self.n)
                 if x != s and not self.is_evil(x)]
        def look(k):
            lik = np.clip(self.model.fail[ctx, n_evil, k], 1e-9, 1)
            tot = 0.
            for p in views:
                q = p * lik
                t = q.sum()
                tot += float(q @ self.w.evil_i[:, s]) / t if t > 0 else 1.
            return tot / len(views)
        u = [0., 0.]
        for mine in (0, 1):
            for x in range(pals + 1):
                pr = math.comb(pals, x) * rate ** x * (1 - rate) ** (pals - x)
                k = mine + x
                u[mine] += pr * (1 - (good_f if k >= need else good_s) - self.k.patience * self._hide(s) * look(k))
        z = self.plan[s]["flip"] * (u[1] - u[0]) / (self.k.heat * self.heat[s]) + self.plan[s]["fail"]
        return bool(self.rng.random() < sigmoid(z))

    def lady_target(self, s, allowed):
        """Look where a loyal would be most curious; insiders peek at their own doubts a little."""
        own, cov = self.suspicion(s, honest=True), self.suspicion(s)
        mix = cov if self.is_evil(s) else .5 * own + .5 * cov
        return allowed[self._pick([.4 * (1 - abs(2 * mix[t] - 1)) for t in allowed], s)]

    def lady_announce(self, s, t):
        """True = say the target is evil, False = good, None = keep quiet. Good bots never lie about it."""
        if self.rng.random() < self.k.hush:
            return None
        if not self.is_evil(s):
            return self.is_evil(t)
        pr = self.model.lady[1, int(self.is_evil(t))]
        sus = self.suspicion(s)[t]
        return bool(self.rng.random() < min(.9, max(.08, pr + .5 * (sus - EVIL_COUNT[self.n] / self.n))))

    def merlin_guess(self, extra=None):
        """Odds over good seats. extra = optional log-weights from reading the conversation."""
        p = np.where(self.truth >= G, 0, self.merlin_odds() + 1e-6)
        if extra is not None:
            p = p * np.exp(extra)
        return p / p.sum()

    # ---------- evidence ----------
    def note_proposal(self, leader, team):
        self.leader = leader
        if self.rej < 4:
            n_evil = self.w.evil_i[:, list(team)].sum(1)
            b, _ = self._looks(leader, team, n_evil)
            self.ll_seat[leader] += self._lead_loglik(leader, team, b)
        self.said = {}

    def note_votes(self, team, votes):
        """votes: list of bools by seat. Returns whether the team was approved."""
        passed = 2 * sum(votes) > self.n
        if self.rej < 4:
            n_evil = self.w.evil_i[:, list(team)].sum(1)
            new = {s: self._approve_prob(s, team, n_evil) for s in range(self.n)}
            for s, pa in new.items():
                self.ll_seat[s] += np.log(pa if votes[s] else 1 - pa)
        self.said = {}
        self.pull[:] = 0
        if not passed:
            self.rej += 1
        return passed

    def note_quest(self, team, fails):
        n_evil = self.w.evil_i[:, list(team)].sum(1)
        lik = self.model.fail[quest_ctx(self.quest, self.su, self.fa), n_evil, fails]
        self.ll_quest += np.where(n_evil >= fails, np.log(np.clip(lik, .02, 1)), NEG)
        sunk = fails >= fails_needed(self.n, self.quest)
        self.rej = 0
        if sunk:
            self.fa += 1
        else:
            self.su += 1
        return not sunk

    def note_lady(self, holder, target, said_evil):
        """said_evil: True, False, or None if the holder kept quiet."""
        truth = bool(self.is_evil(target))
        self.mask[holder] = self.mask[holder] & (self.w.evil[:, target] == truth)
        if said_evil is None:
            return
        self.lady_claim[holder] = (target, said_evil)
        pr = self.model.lady[self.w.evil_i[:, holder], self.w.evil_i[:, target]]
        self.ll_seat[holder] += np.log(np.clip(pr if said_evil else 1 - pr, .02, .98))

    def hear(self, s, shifts, weight=.35):
        """Talk: seat s's suspicion of each seat moves a little. shifts in -2..2."""
        self.tilt[s] = np.clip(self.tilt[s] + weight * np.clip(np.asarray(shifts, float), -2, 2), -1.5, 1.5)
        self.tilt[s, s] = 0
        self.pull[s] = np.clip(np.asarray(shifts, float), -2, 2) * weight / .35
        self.pull[s, s] = 0
