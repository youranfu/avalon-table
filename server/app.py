"""Web server. One process serves the page and the game.

Browsers send moves with POST and wait for news with a long poll. No WebSockets, so it behaves the same on home
Wi-Fi, behind the course portal's proxy, and on a phone that just woke up.
"""
import asyncio
import io
import logging
import os
import secrets
import socket
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import segno
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from brain.llm import LLM

from .game import RuleError
from .room import DATA, Room, clean_settings

ROOT = Path(__file__).resolve().parent.parent


def load_env(path=ROOT / ".env"):
    if path.exists():
        for line in path.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() and v and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip())


load_env()
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
PASS = os.environ.get("ROOM_PASS", "")
SPEED = float(os.environ.get("TABLE_SPEED", 1))  # below 1 shortens reading pauses, for tests
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ"
rooms: dict[str, Room] = {}
llm = LLM()
tries = defaultdict(deque)


@asynccontextmanager
async def life(_):
    for f in sorted((DATA / "rooms").glob("*.pkl")) if (DATA / "rooms").exists() else []:
        if time.time() - f.stat().st_mtime > 86400:
            f.unlink()
            continue
        try:
            r = Room.restore(f, llm, SPEED)
            rooms[r.code] = r
            if r.game.phase != "over":
                r.launch()
        except Exception:  # a save from older code is not worth crashing over
            logging.getLogger("avalon").warning("could not restore %s", f.name)
    yield


app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RuleError)
async def rule_error(_, e):
    return JSONResponse({"error": str(e)}, 409)


@app.middleware("http")
async def headers(request, call_next):
    r = await call_next(request)
    r.headers.setdefault("Cache-Control", "no-cache")
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


def slow_down(request, limit=20, window=60, who=None):
    """Guessing room codes or the passphrase gets slow quickly."""
    who = who or request.headers.get("x-forwarded-for", request.client.host).split(",")[0]
    q, now = tries[who], time.time()
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many tries. Wait a minute.")
    q.append(now)


def find(token):
    for r in rooms.values():
        if any(secrets.compare_digest(p["token"], str(token)) for p in r.players):
            return r
    raise HTTPException(404, "This table is gone")


async def body(request):
    try:
        d = await request.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise HTTPException(400, "Bad request")
    return d


def home_address():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # no packet is sent; this only asks which network card would be used
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


@app.get("/api/info")
async def info(request: Request):
    host = request.url.hostname
    lan = home_address() if host in ("localhost", "127.0.0.1") else None
    return dict(passphrase=bool(PASS), llm=llm.on,
                base=f"http://{lan}:{request.url.port}" if lan and request.url.port else None)


@app.post("/api/rooms")
async def create(request: Request):
    slow_down(request)
    d = await body(request)
    if PASS and not secrets.compare_digest(str(d.get("passphrase", "")).encode(), PASS.encode()):
        slow_down(request, 40, 600, "wrong passphrase")  # shared by everyone, since addresses can be faked
        raise HTTPException(403, "That passphrase is not right")
    for code in [c for c, r in rooms.items() if time.time() - r.touched > 43200]:
        rooms.pop(code)
    if len(rooms) >= 12:
        raise HTTPException(503, "Too many open tables")
    code = "".join(secrets.choice(LETTERS) for _ in range(5))
    r = Room(code, llm, clean_settings(d), SPEED)
    token = r.join(d.get("name", ""))
    rooms[code] = r
    return dict(code=code, token=token)


@app.post("/api/rooms/{code}/join")
async def join(code: str, request: Request):
    slow_down(request)
    r = rooms.get(code.upper())
    if not r:
        raise HTTPException(404, "No table with that code")
    d = await body(request)
    return dict(code=r.code, token=r.join(d.get("name", "")))


@app.get("/api/poll")
async def poll(request: Request, v: int = 0):
    token = request.headers.get("x-token", "")  # in a header so it never lands in an access log
    r = find(token)
    if r.version == v:
        try:
            await asyncio.wait_for(r.changed.wait(), 20)
        except asyncio.TimeoutError:
            return dict(v=v, same=True)
        await asyncio.sleep(.03)  # let a burst of changes settle into one update
    return r.view(token)


@app.get("/api/log")
async def game_log(request: Request):
    return Response(find(request.headers.get("x-token", "")).log(), media_type="application/json")


@app.post("/api/act")
async def act(request: Request):
    d = await body(request)
    r = find(d.get("token", ""))
    try:
        r.act(d["token"], d.get("type"), d)
    except (TypeError, ValueError) as e:
        if isinstance(e, RuleError):
            raise
        raise HTTPException(400, "Bad request")
    return dict(ok=True)


@app.post("/api/qr")
async def qr(request: Request):
    text = str((await body(request)).get("text", ""))
    if not 0 < len(text) <= 300:
        raise HTTPException(400, "Bad request")
    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=5, border=2, dark="#1b2233", light="#ffffff")
    return Response(out.getvalue(), media_type="image/svg+xml")


@app.get("/health")
async def health():
    return dict(ok=True)


@app.get("/")
async def index():
    return FileResponse(ROOT / "web" / "index.html")


app.mount("/", StaticFiles(directory=ROOT / "web"), name="web")
