"""جمع الترسيات السابقة من هذا الجهاز إلى قاعدة محلية مستقلة، بالتتابع وبفواصل بين الطلبات.

يستأنف من حيث توقف: أعد تشغيله في أي وقت. لا يفتح قاعدة الراصد اليومية ولا ينشر شيئًا.
    python -X utf8 scripts/collect_history.py [--hours 10] [--steps N]
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rased import awards, db, history_scan, timeutil  # noqa: E402

DATA = Path.home() / ".rased" / "data"
CHUNK = 60                      # خطوات كل جلسة متصفح
PAUSES = (300, 900, 1800)       # إن رفض اعتماد الطلبات: ننتظر أطول كل مرة، ثم نتوقف


def summary(con) -> dict:
    s = db.kv_get(con, "history_makkah_v2", {})
    return {"at": timeutil.iso(timeutil.now()),
            "results": dict(con.execute("SELECT state,COUNT(*) FROM award_watch GROUP BY state").fetchall()),
            "reached": s.get("through"), "found": s.get("totals"), "queued": [len(q) for q in s.get("pending", [])],
            "skipped_pages": len(s.get("skipped", []))}


async def main(hours: float, steps: int | None, delay: float) -> None:
    con = db.connect(DATA / "history.db")
    until, done, refused = time.monotonic() + hours * 3600, 0, 0
    try:
        while time.monotonic() < until and (steps is None or done < steps):
            n = min(CHUNK, steps - done) if steps else CHUNK
            before = con.total_changes
            try:
                async with awards.EtimadSource(force_browser=True, delay=delay) as src:
                    src.retry_400 = False
                    await asyncio.wait_for(history_scan.batch(con, src, n), min(3600, until - time.monotonic()))
                refused = 0
                if con.total_changes == before:
                    print("اكتمل الجمع", flush=True)
                    break
            except asyncio.TimeoutError:
                pass
            except Exception as exc:  # noqa: BLE001
                if refused == len(PAUSES):
                    print("توقف: اعتماد يرفض الطلبات", type(exc).__name__, flush=True)
                    break
                print(f"انتظار {PAUSES[refused] // 60} دقيقة:", type(exc).__name__, str(exc)[-60:], flush=True)
                await asyncio.sleep(PAUSES[refused])
                refused += 1
            done += n
            print(json.dumps(summary(con), ensure_ascii=False), flush=True)
    finally:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=10)
    ap.add_argument("--steps", type=int)
    ap.add_argument("--delay", type=float, default=5)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    asyncio.run(main(a.hours, a.steps, a.delay))
