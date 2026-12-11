"""Publish a minimal public Muqawil feed from a workstation that can reach the listing."""
import asyncio
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rased import markets, timeutil


async def read_feed():
    now = timeutil.now()
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, verify=ssl.create_default_context()) as client:
        offers = await markets.collect(client, "muqawil", now.date())
    return {"checked": timeutil.iso(now), "items": [
        {"key": o.key, "title": o.title, "city": o.city, "end": o.end.isoformat()}
        for o in offers if markets.is_open("muqawil", o, now.date())]}


def publish():
    feed = asyncio.run(read_feed())
    remote = subprocess.check_output(["git", "-C", str(ROOT), "remote", "get-url", "origin"], text=True).strip()
    if remote.rstrip("/").removesuffix(".git") != "https://github.com/anm2r/anm2r.github.io":
        raise ValueError("Unexpected feed destination")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    with tempfile.TemporaryDirectory() as folder:
        def git(*args, check=True):
            return subprocess.run(["git", *args], cwd=folder, env=env, check=check)
        branch = "market-feed"
        git("init", "-q", "-b", branch)
        git("remote", "add", "origin", remote)
        check = git("ls-remote", "--exit-code", "--heads", "origin", branch, check=False)
        if check.returncode == 0:
            git("fetch", "-q", "--depth=1", "origin", branch)
            git("merge", "--ff-only", "FETCH_HEAD")
        elif check.returncode != 2:
            raise RuntimeError("Could not check remote feed")
        (Path(folder) / "muqawil.json").write_text(json.dumps(feed, ensure_ascii=False), encoding="utf8")
        git("add", "--", "muqawil.json")
        git("-c", "user.name=Rased", "-c", "user.email=rased@users.noreply.github.com",
            "commit", "-qm", "Refresh verified public Muqawil listings")
        git("push", "-q", "origin", "HEAD:refs/heads/market-feed")
    print(f"Published {len(feed['items'])} verified public listings at {feed['checked']}")


if __name__ == "__main__":
    publish()
