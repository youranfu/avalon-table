"""How often does each voice get the public record wrong? Spends portal credit (three short checks a line).

  python eval/fact_check.py data/games.jsonl        saved games, or the output of llm_games.py
"""
import asyncio
import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from brain import talk  # noqa: E402
from brain.llm import LLM  # noqa: E402
from server.app import load_env  # noqa: E402,F401  (loads .env on import)
from server.game import Game, Seat  # noqa: E402

JUDGE = "gpt-6"
SYSTEM = """You fact-check one line of table talk from a game of Avalon against the public record. Reply with JSON only:
{"false": true|false, "quote": "<the false words, or empty>"}
false: the line states something about past votes, teams, quest membership or quest results that the record contradicts.
Opinions, suspicions, jokes, predictions and accusations nobody can prove (someone played Fail, someone is lying) are not
false. Judge the plain meaning a player would hear."""


def moments(d):
    """Yield (game as it stood, chat index) for each line a bot said about a team on the table."""
    g = Game.deal([Seat(x, False) for x in d["names"]], False)
    for s, r in zip(g.seats, d["roles"]):
        s.role = r
    g.leader, k, quests = d["proposals"][0]["leader"], 0, iter(d["quests"])
    chat = d["chat"]

    def set_team(i):
        """Put proposal k on the table as it looked when line i was said, undoing a swap that came later."""
        team = list(d["proposals"][k]["team"])
        for c in chat[i:]:
            if c["who"] is None:
                m = re.fullmatch(r".+ swaps (.+) for (.+)\.", c["text"])
                if m and m[2] in d["names"]:
                    team[team.index(d["names"].index(m[2]))] = d["names"].index(m[1])
                break
        g.float_team(g.leader, team)

    for i, c in enumerate(chat):
        if k >= len(d["proposals"]):
            return
        if c["who"] is None and " approve, " in c["text"]:
            p = d["proposals"][k]
            g.float_team(g.leader, p["team"])
            g.open_vote()
            for s, v in enumerate(p["votes"]):
                g.vote(s, v)
            k += 1
            if g.count_votes():
                q = next(quests)
                for s in q["team"]:
                    g.play(s, q["cards"][str(s)])
                g.count_cards()
                g.after_result()
        elif c["who"] and c["seat"] not in d.get("humans", []) and g.phase in ("team", "talk"):
            set_team(i)
            yield g, i


async def main(path):
    llm, tally, gate = LLM(day_limit=10**6), collections.defaultdict(lambda: [0, 0]), asyncio.Semaphore(8)
    assert llm.on, "no AI_BUILDER_TOKEN"

    async def check(user):
        async with gate:
            return await llm._once("check", JUDGE, SYSTEM, user, "medium", 60)

    async def line(d, i, user):
        got = [r for r in await asyncio.gather(*(check(user) for _ in range(3))) if r]
        bad = [r for r in got if r.get("false") is True]
        voice = d["voices"][str(d["chat"][i]["seat"])]
        tally[voice][0] += 1
        if len(bad) >= 2:
            tally[voice][1] += 1
            print(f"{voice:12s} {d['chat'][i]['who']}: {d['chat'][i]['text']}\n{'':12s}   wrong: {bad[0].get('quote')}")
    jobs = []
    for row in open(path):
        d = json.loads(row)
        for g, i in moments(d):
            jobs.append(line(d, i, f"""Record:
{chr(10).join(talk.record(g)) or '(nothing yet)'}
{talk.quest_sheet(g)}
Now: {talk.situation(g)}

Talk just before:
{talk.transcript(d['chat'][:i], 8)}

{d['chat'][i]['who']} said: {d['chat'][i]['text']}"""))
    await asyncio.gather(*jobs)
    for voice, (n, bad) in sorted(tally.items()):
        print(f"{voice:12s} {bad:3d} of {n:3d} lines wrong ({bad / n:.0%})")
    await llm.client.aclose()

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
