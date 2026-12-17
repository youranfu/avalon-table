"""Plays a whole game in real browser windows: one phone, one laptop. Needs Google Chrome and playwright.

  python tests/browser_game.py 7 http://localhost:8100 shots/ [passphrase] [zh]
  EVIL=morgana,assassin PICK=percival ...  sets the table's evil roles and the phone player's own pick
"""
import json
import os
import random
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from brain.plans import PERSONAS  # noqa: E402

seats, url = int(sys.argv[1]), sys.argv[2]
out = Path(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else None  # "" means no screenshots
passphrase = sys.argv[4] if len(sys.argv) > 4 else ""
zh = sys.argv[5:] == ["zh"]
VOTE, READY = ("可以投票了", ("可以投票了", "继续", "我说完了")) if zh else ("Ready to vote", ("Ready to vote", "Continue", "I've had my say"))
NAMES = {p["name"] for p in PERSONAS} | {"Ann", "Bo"}
EVIL, PICK = os.environ.get("EVIL"), os.environ.get("PICK")
ROLE = (dict(merlin="梅林", percival="派西维尔", loyal="忠臣", morgana="莫甘娜", mordred="莫德雷德", assassin="刺客", minion="爪牙") if zh else
        dict(merlin="Merlin", percival="Percival", loyal="Loyal", morgana="Morgana", mordred="Mordred", assassin="Assassin", minion="Minion"))
rng, shots = random.Random(3), set()


def shot(page, who, name):
    if out and (who, name) not in shots:
        shots.add((who, name))
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=out / f"{seats}-{name}-{who}.png")


def check_next(page, seen={}):
    """Whoever is marked as the next leader must be the one who leads next."""
    now, nxt = page.evaluate("""() => { const s = [...document.querySelectorAll(".seat")];
        return [s.findIndex(x => /Leader|队长/.test(x.querySelector("b + span").textContent)), s.findIndex(x => x.querySelector(".next"))]; }""")
    was, promised = seen.get(page, (-1, -1))
    if now >= 0 and was >= 0 and now != was:
        assert now == promised, f"seat {promised + 1} was marked next, but seat {now + 1} leads"
        seen["changes"] = seen.get("changes", 0) + 1
    seen[page] = (now if now >= 0 else was, nxt if nxt >= 0 else promised)
    return seen.get("changes", 0)


def check_words(page, who):
    """A Chinese table shows no English except names."""
    text = page.evaluate("""() => document.body.innerText + [...document.querySelectorAll("[aria-label], [placeholder], [title]")]
        .filter(x => x.offsetParent).map(x => ["aria-label", "placeholder", "title"].map(a => x.getAttribute(a) || "").join(" ")).join(" ")""")
    left = set(re.findall(r"[A-Za-z]{2,}", text)) - NAMES - {"English", "Language", "AI"} - {code}
    assert not left, f"{who} still shows English: {left}"


def check_secret(page):
    """The numbers in the role panel must be the seat numbers on the board."""
    seats = dict(x.split(" ", 1) for x in page.locator("#seats .seat b").evaluate_all("l => l.map(x => x.textContent.replace(/^(\\d+)/, '$1 '))"))
    shown = page.locator("#secret").evaluate("e => [...e.querySelectorAll('.num')].map(x => [x.textContent, x.nextSibling.textContent])")
    for n, rest in shown:
        assert n in seats and rest.startswith(seats[n]), f"role panel says {n} {rest[:12]}, but seat {n} is {seats.get(n)}"
    assert "undefined" not in page.locator("#secret").inner_text()
    return len(shown)


def step(page, who, chat):
    """Do whatever this window is being asked to do. Returns False once the game is over."""
    if page.locator("#reveal h2").count() and page.locator("#reveal").is_visible():
        return False
    can = page.locator(".seat.can")
    do = lambda k: page.locator(f'#dock [data-do="{k}"]:enabled')  # noqa: E731
    if can.count() and not do("retake").count():
        shot(page, who, "pick")
        while can.count() and page.locator("#dock .main:disabled").count():
            can.nth(rng.randrange(can.count())).click()
    for k in ("propose", "look", "shoot", "guess"):
        if do(k).count():
            shot(page, who, k)
            do(k).first.click()
            return True
    if do("yes").count():
        shot(page, who, "vote")
        do("yes" if rng.random() < .75 else "no").first.click()
    elif do("success").count():
        shot(page, who, "card")
        do("success").first.click()
    elif do("say-good").count():
        shot(page, who, "peek")
        do("say-good").first.click()
    elif do("toguess").count():
        shot(page, who, "result")
        do("toguess").first.click()
    elif do("ready").count():
        label = do("ready").first.inner_text()
        if label == VOTE:
            shot(page, who, "talk")
            if chat and rng.random() < .4:
                page.fill("#say input", rng.choice(["为什么是这队？", "我觉得3号有问题", "可以"] if zh else ["Why this team?", "I don't trust whoever sat on that failed quest", "That works for me"]))
                page.press("#say input", "Enter")
                page.wait_for_timeout(1500)
        if label in READY and do("ready").count():
            do("ready").first.click()
    return True


with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    phone = b.new_context(viewport=dict(width=390, height=780), device_scale_factor=2, is_mobile=True, has_touch=True).new_page()
    mac = b.new_context(viewport=dict(width=1280, height=800), color_scheme="dark").new_page()
    errors = []
    for pg in (phone, mac):
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.set_default_timeout(8000)
    mac.goto(url)
    mac.click(f'#lang [data-lang="{"zh" if zh else "en"}"]')
    mac.fill("input[name=name]", "Ann")
    if passphrase:
        mac.fill("input[name=passphrase]", passphrase)
    shot(mac, "mac", "home")
    mac.click("#enter .main")
    code = mac.locator(".code").inner_text()
    phone.goto(f"{url}/#j={code}")
    phone.fill("input[name=name]", "Bo")
    shot(phone, "phone", "home")
    phone.click("#enter .main")
    mac.wait_for_selector("text=Bo")
    mac.click(f'#sizes [data-n="{seats}"]')
    mac.wait_for_selector(f'#sizes [data-n="{seats}"][aria-selected=true]')
    if EVIL is not None:
        chosen = set(filter(None, EVIL.split(",")))
        for r in sorted({"morgana", "mordred", "assassin"}, key=lambda r: r in chosen):  # take away before adding
            on = mac.get_attribute(f'#evil [data-r="{r}"]', "aria-pressed") == "true"
            if on != (r in chosen):
                mac.click(f'#evil [data-r="{r}"]')
                mac.wait_for_selector(f'#evil [data-r="{r}"][aria-pressed={str(not on).lower()}]')
        phone.wait_for_function("n => document.querySelectorAll('#evil [aria-pressed=true]').length === n", arg=len(chosen))
    if PICK:
        phone.select_option("#want", PICK)
        phone.wait_for_selector(f'#want option[value="{PICK}"][selected]', state="attached")
        assert not mac.locator('#want option[selected]:not([value=""])').count(), "the other player can see a pick"
    mac.wait_for_timeout(500)
    shot(mac, "mac", "lobby"), shot(phone, "phone", "lobby")
    mac.click("#start")
    phone.wait_for_selector("#seats .seat")
    cast = mac.locator("#cast").inner_text()
    for r in (set(filter(None, EVIL.split(","))) if EVIL is not None else set()) | {"merlin", "percival"}:
        assert ROLE[r] in cast, f"the banner leaves out {r}: {cast}"
    if EVIL is not None:
        for r in {"morgana", "mordred", "assassin"} - set(EVIL.split(",")):
            assert ROLE[r] not in mac.locator("#cast .bad").inner_text(), f"the banner shows {r}, which isn't in play: {cast}"
    print("banner:", cast.replace("\n", " | "))
    box = phone.locator("#role").bounding_box()
    phone.mouse.move(box["x"] + 10, box["y"] + 10)
    phone.mouse.down()
    assert phone.locator("#secret").is_visible()
    if PICK:
        got = phone.locator("#secret h2").inner_text()
        assert got.startswith(ROLE[PICK]), f"picked {PICK} but was dealt {got}"
        print("role panel:", phone.locator("#secret").inner_text().replace("\n", " "))
    check_secret(phone)
    shot(phone, "phone", "role")
    phone.mouse.up()
    mac.hover("#role")
    mac.mouse.down()
    known = check_secret(mac)
    mac.mouse.up()
    assert not phone.locator("#secret").is_visible()
    t0, live, n = time.time(), True, 0
    while live and time.time() - t0 < 2400:
        live = False
        for pg, who in ((phone, "phone"), (mac, "mac")):
            try:
                live = step(pg, who, chat=True) or live
            except Exception as e:  # the table moved between looking and clicking
                if "Timeout" not in str(e):
                    raise
                live = True
        for pg, who in ((phone, "phone"), (mac, "mac")):
            turns = check_next(pg)
            if zh:
                check_words(pg, who)
        n += 1
        if n == 40:  # a phone that reloads must come back to the same seat
            phone.reload()
            phone.wait_for_selector("#seats .seat")
        mac.wait_for_timeout(250)
    for pg, who in ((phone, "phone"), (mac, "mac")):
        shot(pg, who, "reveal")
        if zh:
            check_words(pg, who)
        with pg.expect_download() as d:  # both players can keep the game log
            pg.click("#savelog")
        log = json.loads(open(d.value.path()).read())
        assert log["winner"] and len(log["roles"]) == seats and log["chat"], "the saved log is incomplete"
        print(who, "saved", d.value.suggested_filename)
    print("finished:", mac.locator("#reveal h2").inner_text(), "|", mac.locator("#reveal p").first.inner_text(),
          f"| {time.time() - t0:.0f}s | next leader right {turns} times | {known} seats checked in the role panel | page errors: {errors}")
    b.close()
