"""One door to the course portal's models. Every call returns parsed JSON, or None so the caller can fall back."""
import asyncio
import json
import logging
import os
import re
import time

import httpx

log = logging.getLogger("avalon.llm")
URL = os.environ.get("AI_BUILDER_URL", "https://space.ai-builders.com/backend") + "/v1/chat/completions"

# Voices are dealt to bot seats at random, independent of role, so a writing style never hints at a side.
# deepseek and grok-4-fast are quicker but misquote the vote record. On three hard moments from a real game they were wrong
# in about half of their lines, against 2 of 72 for these two. gemini-3.8-flash and grok-4.7 take 5-10 s a line.
# Run eval/fact_check.py before adding a voice.
VOICES = ["gpt-6", "gpt-5"]
READER = "gpt-6"  # deepseek believed a false claim about the record; this one holds it against whoever made it
PLANNER = "gpt-6"
ASSASSIN = "gpt-6"
BACKUP = {"gpt-6": "gpt-5"}  # for anything else, gpt-6
SLOW_THINKERS = {"gpt-5", "gpt-6", "kimi-k3"}  # told to think less; grok-4-fast is quicker when not asked


def _json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        return None


class LLM:
    def __init__(self, token=None, game_limit=450, day_limit=6000):
        self.token = token if token is not None else os.environ.get("AI_BUILDER_TOKEN", "")
        self.client = httpx.AsyncClient(timeout=30) if self.token else None
        self.gate = asyncio.Semaphore(8)
        self.game_limit, self.day_limit = game_limit, day_limit
        self.day, self.day_calls = None, 0
        self.stats = []  # (job, model, seconds, ok, tokens in, tokens out)

    @property
    def on(self):
        return self.client is not None

    def _allow(self, meter):
        today = time.strftime("%Y-%m-%d")
        if today != self.day:
            self.day, self.day_calls = today, 0
        if self.day_calls >= self.day_limit or meter.get("calls", 0) >= self.game_limit:
            return False
        self.day_calls += 1
        meter["calls"] = meter.get("calls", 0) + 1
        return True

    async def ask(self, job, model, system, user, meter, effort="low", wait=14.):
        """Try the chosen model, then the backup once. meter: per-game dict that counts calls and misses."""
        if not self.on:
            return None
        for m in (model, BACKUP.get(model, "gpt-6")):
            if not self._allow(meter):
                break
            out = await self._once(job, m, system, user, effort, wait)
            if out is not None:
                return out
        meter["misses"] = meter.get("misses", 0) + 1
        return None

    async def _once(self, job, model, system, user, effort, wait):
        body = dict(model=model, messages=[dict(role="system", content=system), dict(role="user", content=user)],
                    max_tokens=2500, temperature=1.0, response_format={"type": "json_object"})
        if model in SLOW_THINKERS:
            body["reasoning_effort"] = effort
        t0, usage, out, err = time.time(), {}, None, ""
        try:
            async with self.gate:
                r = await asyncio.wait_for(self.client.post(URL, json=body, headers={
                    "Authorization": f"Bearer {self.token}"}), wait)
            if r.status_code == 200:
                d = r.json()
                usage = d.get("usage") or {}
                out = _json(d["choices"][0]["message"].get("content"))
                err = "" if out else "not JSON"
            else:
                err = f"status {r.status_code}"
        except (httpx.HTTPError, asyncio.TimeoutError, KeyError, IndexError, ValueError) as e:
            err = type(e).__name__
        self.stats.append((job, model, round(time.time() - t0, 2), out is not None,
                           usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)))
        del self.stats[:-5000]
        if err:
            log.warning("%s via %s failed: %s", job, model, err)
        return out
