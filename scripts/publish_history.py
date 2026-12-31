"""ينشر ما جُمع من الترسيات السابقة إلى فرع rased-awards ليدمجه الراصد في الصفحة عند كل نشر.

يقرأ نسخة متسقة من القاعدة، فلا يوقف الجمع الجاري. المحتوى إعلانات اعتماد العامة فقط، فلا يحتاج مفتاحًا.
    python -X utf8 scripts/publish_history.py [--dry-run]
"""
import argparse
import gzip
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rased import vault  # noqa: E402

SOURCE = Path.home() / ".rased" / "data" / "history.db"
REF = "refs/heads/rased-awards"


def pack(source: Path) -> tuple[bytes, int]:
    con = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = vault.snapshot(con)
    finally:
        con.close()
    return gzip.compress(json.dumps(rows, ensure_ascii=False).encode(), mtime=0), len(rows)


def git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf8").stdout.strip()


def main(dry_run: bool) -> None:
    data, count = pack(SOURCE)
    print("ترسيات:", count, "· الحجم:", len(data) // 1024, "ك.ب")
    if dry_run or not count:
        return
    url, before = git("remote", "get-url", "origin"), git("ls-remote", "origin", REF).split("\t")[0]
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp)
        (box / "awards.json.gz").write_bytes(data)
        git("init", "-q", "-b", "rased-awards", cwd=box)
        git("add", "awards.json.gz", cwd=box)
        git("-c", "user.name=rased-bot", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-qm", f"Collected awards: {count}", cwd=box)
        git("push", "-q", f"--force-with-lease={REF}:{before}", url, f"HEAD:{REF}", cwd=box)
    print("نُشر إلى", REF)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    main(ap.parse_args().dry_run)
