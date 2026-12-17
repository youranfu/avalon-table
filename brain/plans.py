"""Plan menu and personalities. Code rolls the dice here, so plans never settle into an LLM's favourites.

Each plan nudges the numbers a little (in log-odds) and gives the strategist a theme to flesh out.
  fail     lean towards playing Fail
  approve  lean towards approving teams
  ally     lean towards backing teams that include an evil partner
  talk     how eager to speak
"""

EVIL_PLANS = {
    "sleeper":     dict(w=1.2, fail=-1.0, approve=.2, ally=-.2, talk=-.3, gist="build trust now, strike later"),
    "distance":    dict(w=1.2, fail=0., approve=-.1, ally=-.9, talk=.1, gist="keep away from partners in public"),
    "sacrifice":   dict(w=.7, fail=.2, approve=0., ally=-1.2, talk=.4, gist="push suspicion onto a partner to earn trust"),
    "stir":        dict(w=1., fail=.4, approve=-.4, ally=0., talk=.6, gist="set two loyal players against each other"),
    "bold":        dict(w=.8, fail=.9, approve=.1, ally=.4, talk=.3, gist="sabotage early and blame someone else"),
    "follower":    dict(w=1.1, fail=0., approve=.4, ally=0., talk=-.1, gist="back whoever the table already trusts"),
    "false_seer":  dict(w=.7, fail=-.2, approve=0., ally=-.3, talk=.4, gist="sound like someone with inside knowledge"),
    "fake_claim":  dict(w=.5, fail=0., approve=0., ally=0., talk=.5, gist="claim to be Percival if it helps"),
    "doubter":     dict(w=.9, fail=.1, approve=-.6, ally=-.2, talk=.2, gist="question every team, like a careful loyal"),
}
GOOD_PLANS = {
    "sleeper":     dict(w=1.1, fail=0., approve=.2, ally=0., talk=-.3, gist="listen first, speak when it counts"),
    "detective":   dict(w=1.3, fail=0., approve=-.1, ally=0., talk=.4, gist="press one suspect on their votes"),
    "stir":        dict(w=.8, fail=0., approve=-.3, ally=0., talk=.6, gist="provoke people to see who flinches"),
    "builder":     dict(w=1.1, fail=0., approve=.3, ally=0., talk=.2, gist="gather a group you trust and push it"),
    "follower":    dict(w=.9, fail=0., approve=.3, ally=0., talk=-.1, gist="back whoever has the best record"),
    "false_seer":  dict(w=.7, fail=0., approve=0., ally=0., talk=.4, gist="act as if you know more than you do, to draw the assassin"),
    "fake_claim":  dict(w=.3, fail=0., approve=0., ally=0., talk=.4, gist="claim to be Percival if it helps"),
    "doubter":     dict(w=1., fail=0., approve=-.5, ally=0., talk=.2, gist="question every team"),
    "contrarian":  dict(w=.7, fail=0., approve=-.2, ally=0., talk=.3, gist="defend the person everyone is piling on"),
}


# Now and then a bot spends one quest going against its own judgement, then goes back to normal. If every move were
# logical, the logic itself would be the pattern. Good and evil draw from the same menu at the same rate, so odd play
# says nothing about a side.
WHIMS = {
    "contrary": dict(flip=-1., wild=2., gist="this quest, go against your own read and call it a hunch"),
    "generous": dict(flip=.3, wild=1.5, approve=1.8, gist="this quest, wave teams through for no good reason"),
    "stubborn": dict(flip=.3, wild=1.5, approve=-1.8, gist="this quest, dig in against teams for no good reason"),
    "scramble": dict(flip=.3, wild=6., gist="this quest, try something nobody expects"),
}


GIST_ZH = {
    "build trust now, strike later": "先攒信任，后面再动手",
    "keep away from partners in public": "明面上跟队友保持距离",
    "push suspicion onto a partner to earn trust": "踩一脚队友，换大家信任",
    "set two loyal players against each other": "挑两个好人互相咬",
    "sabotage early and blame someone else": "早点破坏任务，再甩锅给别人",
    "back whoever the table already trusts": "大家信谁就跟谁",
    "sound like someone with inside knowledge": "装出一副知道内情的样子",
    "claim to be Percival if it helps": "有必要就跳派西维尔",
    "question every team, like a careful loyal": "像个谨慎的好人，每个队伍都挑刺",
    "listen first, speak when it counts": "先听，关键时刻再开口",
    "press one suspect on their votes": "盯住一个可疑的人，追问投票",
    "provoke people to see who flinches": "故意挑衅，看谁先慌",
    "gather a group you trust and push it": "拉起一队信得过的人，推到底",
    "back whoever has the best record": "谁的记录好就跟谁",
    "act as if you know more than you do, to draw the assassin": "装得知道很多，引刺客来刀",
    "question every team": "每个队伍都要质疑",
    "defend the person everyone is piling on": "大家都在踩谁，就替谁说话",
    "this quest, go against your own read and call it a hunch": "这一轮跟自己的判断反着来，就说是直觉",
    "this quest, wave teams through for no good reason": "这一轮没什么理由，就是放行",
    "this quest, dig in against teams for no good reason": "这一轮没什么理由，就是不同意",
    "this quest, try something nobody expects": "这一轮来点谁都想不到的",
}


def gist_zh(gist):
    """A plan's theme in Chinese, for the end screen when no AI wrote a note of its own."""
    return "；".join(GIST_ZH.get(x, x) for x in gist.split("; "))


def draw_plan(rng, evil, whim=.15):
    menu = EVIL_PLANS if evil else GOOD_PLANS
    names = list(menu)
    w = [menu[k]["w"] for k in names]
    name = names[int(rng.choice(len(names), p=[x / sum(w) for x in w]))]
    plan = {"name": name, "whim": None, "flip": 1., "wild": 1., **menu[name]}
    if rng.random() < whim:
        k = list(WHIMS)[int(rng.integers(len(WHIMS)))]
        w = WHIMS[k]
        plan.update(whim=k, flip=w["flip"], wild=w["wild"], approve=plan["approve"] + w.get("approve", 0.),
                    gist=f"{plan['gist']}; {w['gist']}")
    return plan


# heat: steadier (<1) or wilder (>1). talk: how often they speak up. sway: how easily talk moves them.
PERSONAS = [
    dict(name="Juniper", heat=.8, talk=.6, sway=.8, style="dry and precise; quotes the vote record; short sentences"),
    dict(name="Otis", heat=1.2, talk=.9, sway=1.2, style="warm, rambling, self-deprecating jokes, changes their mind out loud"),
    dict(name="Priya", heat=.9, talk=.7, sway=.9, style="brisk and organised; wants a plan; mildly impatient"),
    dict(name="Bastian", heat=1.3, talk=.9, sway=.8, style="theatrical, grand accusations, enjoys the drama"),
    dict(name="Wren", heat=1., talk=.35, sway=1.1, style="quiet; few words; sometimes just a pointed question"),
    dict(name="Magnus", heat=.8, talk=.6, sway=.5, style="stubborn; holds grudges from earlier quests; blunt"),
    dict(name="Tallulah", heat=1.3, talk=.8, sway=1.3, style="goes on gut feeling and says so; playful; teasing"),
    dict(name="Cyrus", heat=.9, talk=.5, sway=.9, style="calm, weighs both sides, hates rushing a vote"),
    dict(name="Noor", heat=1., talk=.7, sway=1., style="curious; asks people to explain themselves; friendly"),
    dict(name="Felix", heat=1.1, talk=.8, sway=1., style="sarcastic, quick comebacks, a bit of a troublemaker"),
    dict(name="Ingrid", heat=.7, talk=.5, sway=.6, style="cool, logical, lists exactly what must be true"),
    dict(name="Dmitri", heat=1.2, talk=.6, sway=.9, style="gloomy; expects betrayal; deadpan humour"),
    dict(name="Pearl", heat=1., talk=.6, sway=1.2, style="grandmotherly, sweet, surprisingly sharp"),
    dict(name="Kofi", heat=1., talk=.7, sway=1., style="upbeat, team-spirited, gets louder when accused"),
]
