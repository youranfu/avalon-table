# Avalon, with bots that bluff

Play *The Resistance: Avalon* in the browser with 5 to 10 players. People take some of the seats and AI bots take the
rest. Merlin and Percival are always in. Each table picks its evil roles from Morgana, Mordred and the Assassin, and
any evil seat left over is a Minion. The usual sets are Morgana and Mordred at 5 or 6, the Assassin added from 7, and a
Minion added at 10. When no one is the Assassin, one evil player also holds the dagger. The Lady of the Lake is optional.
Players can pick their own role in the lobby. Only they see the pick, and if two pick the same role a coin decides. A
banner under the quest track lists every role in play. Evil players on a quest together keep a Fail order: whoever
holds the dagger, then by seat number. The first decides whether to Fail and the rest play Success, so evil never shows
its numbers with a needless second Fail. The order is in each evil player's role panel.

The table can run in English or Simplified Chinese. Whoever opens it picks on the home page, and the bots talk in that
language too. Type names or seat numbers: `3`, `3号` and `1246` all work.

中文：在首页切换语言，开桌后全桌都用中文，机器人也说中文。

## How the bots think

**Math supplies the odds, dice choose, and a language model supplies the words.**

Language models playing alone are easy to crack: they back their evil partners and always play Fail. So the model never
makes a move here. Each bot:

1. Tracks the probability of every possible role assignment from votes, teams and quest results (`brain/mind.py`).
2. Weighs each move by what it gains and what it gives away. Evil avoids looking evil, and Merlin avoids looking like
   Merlin.
3. Draws a secret plan by dice each quest (`brain/plans.py`). Now and then it acts on a *whim*, against its own
   judgement. Good and evil do this equally often, so odd play proves nothing.
4. Rolls for the final choice, so the same spot can play out differently.

The model writes table talk, judges how persuasive others were, and helps hunt for Merlin (`brain/talk.py`). The model
that writes a bot's lines is never told the bot's role, so it can't let it slip.

## Run it

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn server.app:app --host 0.0.0.0 --port 8100 --no-access-log
```

On a Mac, double-click `play.command`. Other devices on the same Wi-Fi scan the code shown on the page.

| Setting | What it does |
|---|---|
| `AI_BUILDER_TOKEN` | Key for the AI Builders API, which powers the talk. Without it, bots use stock lines. Put it in `.env`. |
| `ROOM_PASS` | Passphrase needed to open a table. Set this on any public deployment, since each game spends API credit. |

Tables live in one process, so run a single worker. Finished games are added to `data/games.jsonl`. A cloud host usually
wipes that on restart, so the end screen also has a "Save game log" button.

## Check it

```
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                              # rules, secrecy, bots, full games
.venv/bin/python eval/simulate.py test 7                # how crackable are the bots at 7 seats?
.venv/bin/python eval/llm_games.py 5 --show             # a full game with real talk (spends credit)
.venv/bin/python eval/fact_check.py data/games.jsonl    # do bots misquote the vote record? (spends credit)
.venv/bin/python tests/browser_game.py 7 http://localhost:8100   # two real browser windows play a game
```

## Credits

Design ideas came from [Felix471/avalon-ai](https://github.com/Felix471/avalon-ai) and
[Razdva122/avalon](https://github.com/Razdva122/avalon) (both MIT). No code or art was copied. Fonts are Alegreya and
Alegreya Sans (SIL Open Font License). *The Resistance: Avalon* is a game by Don Eskridge, published by Indie Boards &
Cards. This is an unofficial fan project.
