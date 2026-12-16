"""Complete bot-only games with real LLM talk. Spends portal credit.

  python eval/llm_games.py 5 --games 1 --show
"""
import argparse
import asyncio
import collections
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from brain.llm import LLM  # noqa: E402
from server.app import load_env  # noqa: E402,F401  (loads .env on import)
from server.room import Room  # noqa: E402


async def one(n, llm, k, out, knobs):
    r = Room(f"SIM{k}", llm, dict(n=n, lady=n >= 7), speed=0)
    r.save = lambda: None
    rows = []
    r.write_log = lambda: rows.append(1)
    t = time.time()
    r.start()
    for a, v in (x.split("=") for x in knobs):
        setattr(r.mind.k, a, float(v))
    await r.task
    g = r.game
    row = dict(n=n, roles=[s.role for s in g.seats], names=[s.name for s in g.seats], chat=r.chat, proposals=g.proposals,
               quests=g.quests, lady_log=g.lady_log, winner=g.winner, reason=g.reason, shot=g.shot, story=r.story,
               meter=r.meter, voices=r.voices, seconds=round(time.time() - t))
    if rows:
        with open(out, "a") as f:
            f.write(json.dumps(row, default=lambda o: o.item() if hasattr(o, "item") else str(o)) + "\n")
    return r, row


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("seats", type=int)
    ap.add_argument("--games", type=int, default=1)
    ap.add_argument("--at-once", type=int, default=3)
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--set", nargs="*", default=[], help="knob=value, as in simulate.py")
    ap.add_argument("--out", default=str(Path(__file__).parent.parent / "data" / "llm_games.jsonl"))
    a = ap.parse_args()
    llm, gate = LLM(), asyncio.Semaphore(a.at_once)
    assert llm.on, "no AI_BUILDER_TOKEN"

    async def go(k):
        async with gate:
            return await one(a.seats, llm, k, a.out, a.set)
    for r, row in await asyncio.gather(*(go(k) for k in range(a.games))):
        if a.show:
            g = r.game
            print("SEATS", ", ".join(f"#{i+1} {s.name}={s.role}({r.voices[i]})" for i, s in enumerate(g.seats)))
            for c in r.chat:
                print(("   * " if not c["who"] else f"{c['who']} [{g.seats[c['seat']].role}]: ") + c["text"])
            print("PLANS", *[f"\n  Q{x['quest']+1} {g.seats[x['seat']].name} ({g.seats[x['seat']].role}) {x['plan']}: {x['why']}" for x in r.story])
            print("MOMENTS", *[f"\n  Q{x['quest']+1} {g.seats[x['seat']].name} {x['text']}" for x in r.reveal()["moments"]])
        print("RESULT", row["winner"], row["reason"], row["meter"], row["seconds"], "s", flush=True)
    by = collections.defaultdict(list)
    for s in llm.stats:
        by[s[0], s[1]].append(s)
    for (job, m), v in sorted(by.items()):
        t = sorted(x[2] for x in v)
        print(f"{job:9s}{m:18s} calls {len(v):4d} ok {sum(x[3] for x in v)/len(v):.0%} median {t[len(t)//2]:.1f}s p90 {t[int(len(t)*.9)]:.1f}s"
              f" tokens/call {sum(x[4] for x in v)/len(v):.0f} in {sum(x[5] for x in v)/len(v):.0f} out")
    await llm.client.aclose()

asyncio.run(main())
