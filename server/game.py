"""Rules of the table, and the only function that decides what each player may see."""
import random
from dataclasses import dataclass, field

from brain.mind import TEAM_SIZE, fails_needed

ROLE_SETS = {
    5: ["merlin", "percival", "loyal", "morgana", "mordred"],
    6: ["merlin", "percival", "loyal", "loyal", "morgana", "mordred"],
    7: ["merlin", "percival", "loyal", "loyal", "morgana", "mordred", "assassin"],
    8: ["merlin", "percival", "loyal", "loyal", "loyal", "morgana", "mordred", "assassin"],
    9: ["merlin", "percival", "loyal", "loyal", "loyal", "loyal", "morgana", "mordred", "assassin"],
    10: ["merlin", "percival", "loyal", "loyal", "loyal", "loyal", "morgana", "mordred", "assassin", "minion"],
}
EVIL = {"morgana", "mordred", "assassin", "minion"}
CHOOSABLE = ("morgana", "mordred", "assassin")  # evil roles a table can switch on; other evil seats are Minions
EVIL_SEATS = {5: 2, 6: 2, 7: 3, 8: 3, 9: 3, 10: 4}


def default_evil(n):
    return list(CHOOSABLE[:EVIL_SEATS[n]])


def role_set(n, evil=None):
    """All roles at a table of n with these evil roles switched on. Merlin and Percival are always in."""
    evil = [x for x in CHOOSABLE if x in (default_evil(n) if evil is None else evil)]
    if len(evil) > EVIL_SEATS[n]:
        raise RuleError(f"Pick at most {EVIL_SEATS[n]} evil roles")
    good = ["merlin", "percival"] + ["loyal"] * (n - EVIL_SEATS[n] - 2)
    return good + evil + ["minion"] * (EVIL_SEATS[n] - len(evil))
LADY_AFTER = (1, 2, 3)  # quests 2, 3 and 4


class RuleError(ValueError):
    pass


@dataclass
class Seat:
    name: str
    human: bool
    role: str = ""


@dataclass
class Game:
    seats: list
    lady: bool
    phase: str = "team"  # team, talk, vote, quest, result, lady, assassin, over
    leader: int = 0
    team: list = field(default_factory=list)
    votes: dict = field(default_factory=dict)
    cards: dict = field(default_factory=dict)
    rejects: int = 0
    proposals: list = field(default_factory=list)  # {quest, leader, team, votes, passed}
    quests: list = field(default_factory=list)     # {team, fails, success}
    dagger: int = -1                               # who names Merlin
    lady_holder: int = -1
    lady_past: list = field(default_factory=list)
    lady_log: list = field(default_factory=list)   # {quest, holder, target, said, truth}
    shot: int = -1
    winner: str = ""
    reason: str = ""
    lang: str = "en"                               # what the table speaks: en or zh
    cast: list = field(default_factory=list)       # every role dealt, as everyone is told; not who has which

    @property
    def dealt(self):
        return self.__dict__.get("cast") or sorted(ROLE_SETS[self.n])  # games saved before tables chose roles

    def in_play(self, role):
        return role in self.dealt

    @classmethod
    def deal(cls, seats, lady, rng=None, roles=None, wants=None):
        """wants: seat -> role that player picked for themselves. When two want the one role, a coin decides,
        and the other is dealt at random like everyone else."""
        rng = rng or random.SystemRandom()
        n = len(seats)
        if n not in ROLE_SETS:
            raise RuleError("Avalon needs 5 to 10 players")
        left, got = list(roles or ROLE_SETS[n]), set()
        if len(left) != n:
            raise RuleError("Wrong number of roles")
        picks = list((wants or {}).items())
        rng.shuffle(picks)
        for i, r in picks:
            if r in left:
                left.remove(r)
                seats[i].role = r
                got.add(i)
        rng.shuffle(left)
        for i, s in enumerate(seats):
            if i not in got:
                s.role = left.pop()
        g = cls(seats=seats, lady=lady, leader=rng.randrange(n), cast=sorted(roles or ROLE_SETS[n]))
        evil = [i for i in range(n) if g.is_evil(i)]
        # with two evil seats there is no room for a separate Assassin, so one of them holds the dagger
        g.dagger = next((i for i in evil if seats[i].role == "assassin"), None)
        if g.dagger is None:
            g.dagger = rng.choice(evil)
        if lady:
            g.lady_holder = (g.leader - 1) % n
            g.lady_past = [g.lady_holder]
        return g

    # ---- facts ----
    @property
    def n(self):
        return len(self.seats)

    @property
    def quest(self):
        return len(self.quests)

    @property
    def wins(self):
        return sum(q["success"] for q in self.quests)

    @property
    def losses(self):
        return len(self.quests) - self.wins

    @property
    def size(self):
        return TEAM_SIZE[self.n][min(self.quest, 4)]

    def is_evil(self, i):
        return self.seats[i].role in EVIL

    def need(self, phase):
        if self.phase != phase:
            raise RuleError("The table has moved on")

    # ---- moves ----
    def float_team(self, who, team):
        if self.phase not in ("team", "talk"):
            raise RuleError("The table has moved on")
        team = sorted({int(x) for x in team})
        if who != self.leader:
            raise RuleError("Only the leader picks the team")
        if len(team) != self.size or not all(0 <= x < self.n for x in team):
            raise RuleError(f"Pick exactly {self.size} players")
        self.team = team
        self.phase = "talk"

    def open_vote(self):
        self.need("talk")
        self.votes, self.phase = {}, "vote"

    def vote(self, who, approve):
        self.need("vote")
        if who in self.votes:
            raise RuleError("You already voted")
        self.votes[who] = bool(approve)
        return len(self.votes) == self.n

    def count_votes(self):
        self.need("vote")
        if len(self.votes) < self.n:
            raise RuleError("Votes are still coming in")
        passed = 2 * sum(self.votes.values()) > self.n
        self.proposals.append(dict(quest=self.quest, leader=self.leader, team=self.team[:], passed=passed,
                                   votes=[self.votes[i] for i in range(self.n)]))
        self.leader = (self.leader + 1) % self.n
        self.cards = {}
        if passed:
            self.rejects, self.phase = 0, "quest"
        else:
            self.rejects += 1
            if self.rejects >= 5:
                self.finish("evil", "Five teams in a row were rejected")
            else:
                self.team, self.phase = [], "team"
        return passed

    def play(self, who, fail):
        self.need("quest")
        if who not in self.team:
            raise RuleError("You are not on this quest")
        if who in self.cards:
            raise RuleError("You already played a card")
        if fail and not self.is_evil(who):
            raise RuleError("Your oath binds you: play Success")
        self.cards[who] = bool(fail)
        return len(self.cards) == len(self.team)

    def count_cards(self):
        self.need("quest")
        if len(self.cards) < len(self.team):
            raise RuleError("Cards are still coming in")
        fails = sum(self.cards.values())
        success = fails < fails_needed(self.n, self.quest)
        self.quests.append(dict(team=self.team[:], fails=fails, success=success, cards=dict(self.cards)))
        self.phase = "result"
        return success

    def after_result(self):
        """Where the game goes once everyone has seen the quest result."""
        self.need("result")
        self.team = []
        if self.losses == 3:
            self.finish("evil", "Three quests failed")
        elif self.wins == 3:
            self.phase = "assassin"
        elif self.lady and self.quest - 1 in LADY_AFTER:
            self.phase = "lady"
        else:
            self.phase = "team"

    def lady_options(self):
        return [i for i in range(self.n) if i not in self.lady_past]

    def look(self, who, target):
        self.need("lady")
        if who != self.lady_holder:
            raise RuleError("You do not hold the Lady of the Lake")
        if target not in self.lady_options():
            raise RuleError("That player has already held the Lady")
        self.lady_log.append(dict(quest=self.quest - 1, holder=who, target=target, said=None,
                                  truth=self.is_evil(target), open=True))
        return self.is_evil(target)

    def announce(self, who, said):
        """said: 'good', 'evil' or 'nothing'."""
        self.need("lady")
        e = self.lady_log[-1] if self.lady_log else None
        if not e or not e["open"] or e["holder"] != who:
            raise RuleError("Look at someone first")
        if said not in ("good", "evil", "nothing"):
            raise RuleError("Say good, evil or nothing")
        e["said"], e["open"] = said, False
        self.lady_holder = e["target"]
        self.lady_past.append(e["target"])
        self.phase = "team"
        return e

    def shoot(self, who, target):
        self.need("assassin")
        if who != self.dagger:
            raise RuleError("You do not hold the dagger")
        if not 0 <= target < self.n or self.is_evil(target):
            raise RuleError("Pick someone on the good side")
        self.shot = target
        if self.seats[target].role == "merlin":
            self.finish("evil", f"{self.seats[target].name} was Merlin")
        else:
            self.finish("good", f"{self.seats[target].name} was not Merlin")

    def finish(self, winner, reason):
        self.winner, self.reason, self.phase = winner, reason, "over"

    # ---- what a seat may see ----
    def knows(self, me):
        """Seat -> label for everyone this player has secret knowledge of."""
        r, out = self.seats[me].role, {}
        for i, s in enumerate(self.seats):
            if i == me:
                continue
            if r == "merlin" and s.role in EVIL and s.role != "mordred":
                out[i] = "evil"
            elif r == "percival" and s.role in ("merlin", "morgana"):
                out[i] = "merlin?" if self.in_play("morgana") else "merlin"  # no Morgana: no doubt
            elif r in EVIL and s.role in EVIL:
                out[i] = "evil"
        for e in self.lady_log:
            if e["holder"] == me:
                out[e["target"]] = "evil" if e["truth"] else "good"
        pair = [i for i, s in enumerate(self.seats) if s.role in ("merlin", "morgana")]
        if r == "percival" and any(out[i] != "merlin?" for i in pair):  # checking one of the two settles both
            out.update({i: self.seats[i].role for i in pair})
        return out

    def view(self, me):
        """Everything seat `me` may see. Browsers and bot prompts are built from this alone."""
        over = self.phase == "over"
        evil_open = over or self.phase == "assassin"  # evil reveals itself before naming Merlin
        seat = self.seats[me]
        last = self.lady_log[-1] if self.lady_log else None
        return dict(
            me=me, role=seat.role, evil=self.is_evil(me), knows=self.knows(me), phase=self.phase, n=self.n, cast=self.dealt,
            seats=[dict(name=s.name, human=s.human,
                        role=s.role if over or i == me else None,
                        evil=self.is_evil(i) if evil_open else None) for i, s in enumerate(self.seats)],
            leader=self.leader, team=self.team, size=self.size, quest=self.quest, rejects=self.rejects,
            sizes=TEAM_SIZE[self.n], two_fails=[fails_needed(self.n, q) == 2 for q in range(5)],
            quests=[dict(team=q["team"], fails=q["fails"], success=q["success"]) for q in self.quests],
            proposals=self.proposals,
            voted=me in self.votes, played=me in self.cards,
            waiting=self.waiting(),
            lady=dict(on=self.lady, holder=self.lady_holder, past=self.lady_past, options=self.lady_options(),
                      log=[dict(quest=e["quest"], holder=e["holder"], target=e["target"], said=e["said"])
                           for e in self.lady_log if not e["open"]],
                      peek=dict(target=last["target"], evil=last["truth"])
                      if last and last["open"] and last["holder"] == me else None) if self.lady else None,
            dagger=self.dagger if evil_open or self.is_evil(me) else None,
            shot=self.shot, winner=self.winner, reason=self.reason)

    def waiting(self):
        """Human seats the table is waiting for. Bots are never listed, so their timing gives nothing away."""
        if self.phase == "vote":
            need = [i for i in range(self.n) if i not in self.votes]
        elif self.phase == "quest":
            need = [i for i in self.team if i not in self.cards]
        elif self.phase == "team":
            need = [self.leader]
        elif self.phase == "lady":
            need = [self.lady_holder]
        elif self.phase == "assassin":
            need = [self.dagger]
        else:
            need = []
        return [i for i in need if self.seats[i].human]
