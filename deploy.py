"""Deploy this game to the AI Builders portal, or check on it.

  python deploy.py https://github.com/<you>/<repo> <service-name>     deploy or redeploy the main branch
  python deploy.py <service-name>                                     show status

Reads AI_BUILDER_TOKEN and PUBLIC_ROOM_PASS from .env. The portal builds from GitHub, so commit and push first.
"""
import os
import sys

import httpx

from server.app import load_env

load_env()
API = "https://space.ai-builders.com/backend/v1/deployments"
AUTH = {"Authorization": f"Bearer {os.environ['AI_BUILDER_TOKEN']}"}


def main():
    if len(sys.argv) == 3:
        repo, name = sys.argv[1:]
        word = os.environ.get("PUBLIC_ROOM_PASS", "")
        if len(word) < 8:
            sys.exit("Set PUBLIC_ROOM_PASS (8+ characters) in .env first. Without it, strangers could spend your credit.")
        r = httpx.post(API, headers=AUTH, timeout=60, json=dict(
            repo_url=repo, service_name=name, branch="main", port=8000, env_vars={"ROOM_PASS": word}))
    elif len(sys.argv) == 2:
        r = httpx.get(f"{API}/{sys.argv[1]}", headers=AUTH, timeout=60)
    else:
        sys.exit(__doc__)
    d = r.json()
    if r.is_error:
        sys.exit(f"{r.status_code}: {d.get('detail', d)}")
    for k in ("status", "koyeb_status", "message", "public_url", "git_commit_id", "hosting_expires_at"):
        if d.get(k):
            print(f"{k}: {d[k]}")


main()
