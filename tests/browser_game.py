"""Plays a whole game in real browser windows: one phone, one laptop. Needs Google Chrome and playwright.

  python tests/browser_game.py 7 http://localhost:8100 shots/
"""
import json
import random
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

seats, url = int(sys.argv[1]), sys.argv[2]
out = Path(sys.argv[3]) if len(sys.argv) > 3 else None
passphrase = sys.argv[4] if len(sys.argv) > 4 else ""
rng, shots = random.Random(3), set()


def shot(page, who, name):
    if out and (who, name) not in shots:
        shots.add((who, name))
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=out / f"{seats}-{name}-{who}.png")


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
        do("toguess").first.click()
    elif do("ready").count():
        label = do("ready").first.inner_text()
        if label == "Ready to vote":
            shot(page, who, "talk")
            if chat and rng.random() < .4:
                page.fill("#say input", rng.choice(["Why this team?", "I don't trust whoever sat on that failed quest", "That works for me"]))
                page.press("#say input", "Enter")
                page.wait_for_timeout(1500)
        if label in ("Ready to vote", "Continue", "I've had my say") and do("ready").count():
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
    mac.wait_for_timeout(500)
    shot(mac, "mac", "lobby"), shot(phone, "phone", "lobby")
    mac.click("#start")
    phone.wait_for_selector("#seats .seat")
    box = phone.locator("#role").bounding_box()
    phone.mouse.move(box["x"] + 10, box["y"] + 10)
    phone.mouse.down()
    assert phone.locator("#secret").is_visible()
    shot(phone, "phone", "role")
    phone.mouse.up()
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
        n += 1
        if n == 40:  # a phone that reloads must come back to the same seat
            phone.reload()
            phone.wait_for_selector("#seats .seat")
        mac.wait_for_timeout(250)
    for pg, who in ((phone, "phone"), (mac, "mac")):
        shot(pg, who, "reveal")
        with pg.expect_download() as d:  # both players can keep the game log
            pg.click("#savelog")
        log = json.loads(open(d.value.path()).read())
        assert log["winner"] and len(log["roles"]) == seats and log["chat"], "the saved log is incomplete"
        print(who, "saved", d.value.suggested_filename)
    print("finished:", mac.locator("#reveal h2").inner_text(), "|", mac.locator("#reveal p").first.inner_text(),
          f"| {time.time() - t0:.0f}s | page errors: {errors}")
    b.close()
