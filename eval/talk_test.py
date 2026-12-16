"""Does a good argument move the bots, and does noise leave them alone? Spends a little portal credit.

Plays template games up to a close vote, then has one player say (a) a sound, checkable argument against a suspicious
team member, or (b) something irrelevant, and compares each loyal listener's odds of approving before and after.
"""
import asyncio
import copy
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from brain import talk  # noqa: E402
from brain.llm import LLM  # noqa: E402
from brain.mind import Mind, sigmoid  # noqa: E402
from brain.plans import PERSONAS, draw_plan  # noqa: E402
from server.app import load_env  # noqa: E402,F401
from server.game import Game, Seat  # noqa: E402

NOISE = ["Did anyone else order food yet? I'm starving.", "I like how this lighting makes everyone look guilty.",
         "Trust me on this one, I have a feeling."]


def positions(count, n, rng):
    """Yield (game, mind, speaker, target, argument) where someone on the team sat on a failed quest."""
    while count:
        g = Game.deal([Seat(p["name"], False) for p in PERSONAS[:n]], False)
        m = Mind([s.role for s in g.seats], rng=rng)
        while g.phase != "over" and g.quest < 4:
            if g.phase == "assassin":
                break
            if g.phase == "result":
                g.after_result()
                continue
            m.plan = [draw_plan(rng, g.is_evil(i)) for i in range(n)]
            m.leader = g.leader
            g.float_team(g.leader, m.propose(g.leader))
            bad = [x for x in g.team if any(not q["success"] and x in q["team"] for q in g.quests)]
            free = [x for x in range(n) if x not in g.team and x != g.leader]
            if g.quest >= 1 and g.rejects < 4 and bad and free:
                t = bad[0]
                q = next(i for i, q in enumerate(g.quests) if not q["success"] and t in q["team"])
                mates = " and ".join(g.seats[x].name for x in g.quests[q]["team"] if x != t)
                yield copy.deepcopy(g), copy.deepcopy(m), free[0], t, (
                    f"Look at the record: quest {q + 1} failed with {g.quests[q]['fails']} Fail, and only {g.seats[t].name} and "
                    f"{mates} were on it. Sending {g.seats[t].name} again before we know who did it is how we lose. Vote this down.")
                count -= 1
                break
            m.note_proposal(g.leader, g.team)
            g.open_vote()
            for i in range(n):
                g.vote(i, m.vote(i, g.team))
            team = g.team[:]
            g.count_votes()
            if m.note_votes(team, g.proposals[-1]["votes"]):
                for i in team:
                    g.play(i, m.card(i, team))
                g.count_cards()
                m.note_quest(team, g.quests[-1]["fails"])


async def main(count=40, n=5):
    llm, rng = LLM(), np.random.default_rng(11)
    out = {"sound": [], "noise": []}

    async def hear(k, g, m, who, kind, line):
        chat = [dict(who=g.seats[who].name, seat=who, text=line, human=True)]
        for s in range(n):
            if s in (who, g.leader) or g.is_evil(s):
                continue
            before = sigmoid(m.vote_logit(s, g.team))
            if not .2 < before < .8:
                continue
            shift, _ = await talk.read(llm, {}, g, s, PERSONAS[s], chat, 0)
            m2 = copy.deepcopy(m)
            m2.hear(s, shift, .35 * PERSONAS[s]["sway"])
            out[kind].append((before, sigmoid(m2.vote_logit(s, g.team)), k))
    jobs = []
    for k, (g, m, who, _, line) in enumerate(positions(count, n, rng)):
        jobs += [hear(k, g, m, who, "sound", line), hear(k, g, m, who, "noise", NOISE[k % len(NOISE)])]
    await asyncio.gather(*jobs)
    for k, v in out.items():
        a = np.array(v)
        # share of listeners whose vote changes when both votes use the same dice roll
        flips = [1 - np.prod(1 - np.abs(a[a[:, 2] == i, 0] - a[a[:, 2] == i, 1])) for i in np.unique(a[:, 2])]
        print(f"{k:6s} positions where at least one vote flips {np.mean(flips):.0%} | listeners {len(a):3d}  approve {a[:, 0].mean():.2f} -> {a[:, 1].mean():.2f}  votes flipped {np.abs(a[:, 0] - a[:, 1]).mean():.0%}"
              f"  moved by more than 15 points {np.mean(np.abs(a[:, 0] - a[:, 1]) > .15):.0%}")
    await llm.client.aclose()

if __name__ == "__main__":
    asyncio.run(main())
