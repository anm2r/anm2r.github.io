"""سطر الأوامر:  python -m rased <أمر>

  serve            خادم الواجهة وواجهة البرمجة (المنفذ 8080)
  worker           العامل المجدول (الجولات والتقرير والتنبيهات)
  round            تنفيذ جولة يدوية الآن
  report [--test]  إرسال تقرير اليوم الآن (--test: تجريبي لا يغيّر نافذة التقرير)
  fetch-one [REF]  جلب منافسة حقيقية من اعتماد وقراءة تصنيفها ومكان تنفيذها
  doctor           فحص ملاءمة الخادم: الوصول لاعتماد، المتصفح، زمن الجولة، الحفظ، البريد، الإشعارات
  status           وقت آخر رصد ناجح وآخر الجولات والتقارير
  set-password     تعيين كلمة مرور الدخول
  vapid            توليد مفاتيح Web Push
  settings [k=v]   عرض الإعدادات أو تعديلها (قيم JSON)، مثل: settings email_to='"me@x.com"'
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import sys
import time

from . import pipeline, settings as settings_mod, timeutil
from .config import load_infra, mask_email
from .db import connect, kv_get
from .etimad import EtimadSource, details_url, normalize_item
from .rounds import last_success, run_round


def _setup_logging():
    logging.basicConfig(level=os.environ.get("RASED_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def cmd_serve(args):
    import uvicorn
    from .config import auth_disabled
    from .web import create_app
    if auth_disabled() and args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("RASED_AUTH=off يعمل على هذا الجهاز فقط (--host 127.0.0.1)؛ "
                         "للوصول من الشبكة أبقِ كلمة المرور مفعّلة")
    uvicorn.run(create_app(), host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*",
                log_level="info")


def cmd_worker(args):
    from .notify import Notifier
    from .scheduler import run_forever
    infra = load_infra()
    con = connect(infra.db_path)
    asyncio.run(run_forever(con, infra, Notifier(con, infra), lambda: EtimadSource()))


def cmd_round(args):
    from .notify import Notifier
    infra = load_infra()
    con = connect(infra.db_path)
    s = settings_mod.get_all(con)

    async def go():
        async with EtimadSource(force_browser=args.browser) as src:
            return await run_round(con, src, s, kind="manual")
    res = asyncio.run(go())
    if res.ok and not args.no_alerts:
        pipeline.after_round(con, s, res, Notifier(con, infra), infra.public_url, is_final=False)
    print(json.dumps({"ok": res.ok, "fetched": res.fetched, "new": len(res.new_refs), "changes": res.changes,
                      "error": res.error}, ensure_ascii=False, indent=1))
    return 0 if res.ok else 1


def cmd_report(args):
    from .notify import Notifier
    infra = load_infra()
    con = connect(infra.db_path)
    s = settings_mod.get_all(con)
    if args.preview:
        # معاينة تقرير اليوم كما سيصل بالبريد، دون إرسال ودون تسجيله
        from . import report as report_mod
        rep = report_mod.build(con, s, timeutil.now().date(), infra.public_url)
        html, _ = report_mod.render_email(rep, s)
        with open(args.preview, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"الموضوع: {rep.subject}\nحُفظت المعاينة في: {args.preview}")
        return 0
    rep = pipeline.send_daily_report(con, s, timeutil.now().date(), Notifier(con, infra), infra.public_url,
                                     kind="test" if args.test else "daily")
    row = con.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 1").fetchone()
    print(f"الموضوع: {rep.subject}\nالتغطية: {rep.coverage}\nالمستلم: {mask_email(s['email_to'])}\n"
          f"أُرسل: {'نعم' if row['sent_at'] else 'لا'}  القنوات: {row['channels'] or '—'}  الخطأ: {row['error'] or '—'}")
    return 0 if row["sent_at"] else 1


def cmd_fetch_one(args):
    async def go():
        async with EtimadSource(force_browser=args.browser) as src:
            t0 = time.time()
            if args.ref:
                raw = await src.by_ref(args.ref)
                if not raw:
                    raise SystemExit(f"لم يُعثر على المنافسة {args.ref}")
            else:
                items, total = await src.list_page(1, 24)
                prefer = [i for i in items if "مقاولات" in (i.get("tenderActivityName") or "")]
                raw = (prefer or items)[0]
            it = normalize_item(raw)
            rel = await src.relations(it["id_str"])
            return it, rel, time.time() - t0, src.used_browser
    it, rel, dt, browser = asyncio.run(go())
    out = {"الرقم المرجعي": it["ref"], "اسم المنافسة": it["name"], "الجهة": it["agency"], "النشاط": it["activity"],
           "آخر موعد لتقديم العروض": it["deadline"], "مجال التصنيف": rel.classification,
           "التصنيف مطلوب": rel.class_required, "المناطق": rel.regions, "المدن": rel.cities,
           "الرابط": details_url(it["id_str"]), "استُخدم المتصفح": browser, "المدة بالثواني": round(dt, 1)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def cmd_status(args):
    infra = load_infra()
    con = connect(infra.db_path)
    ls = last_success(con)
    print(f"آخر رصد ناجح: {timeutil.ar_datetime(ls) if ls else 'لا يوجد'}")
    print(f"نبض العامل: {kv_get(con, 'worker_heartbeat') or '—'}")
    print("\nآخر الجولات:")
    for r in con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10"):
        print(f"  #{r['id']} {r['slot_date']} {r['slot_time'] or 'يدوي'} [{r['status']}] جديدة={r['new_count']} "
              f"مجلوبة={r['fetched']} {('— ' + r['error'][:90]) if r['error'] else ''}")
    print("\nآخر التقارير:")
    for r in con.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 5"):
        print(f"  {r['report_date']} {r['kind']} تغطية={r['coverage']} جديدة={r['new_count']} مرشحة={r['cand_count']} "
              f"أُرسل={r['sent_at'] or 'لا'} {r['error'] or ''}")


def cmd_set_password(args):
    from .auth import set_password
    pw = os.environ.get("RASED_NEW_PASSWORD") or getpass.getpass("كلمة المرور الجديدة: ")
    set_password(load_infra(), pw)
    print("تم تعيين كلمة المرور وإبطال الجلسات السابقة.")


def cmd_vapid(args):
    from .notify import generate_vapid, vapid_keys
    infra = load_infra()
    if vapid_keys(infra) and not args.force:
        print("المفاتيح موجودة مسبقًا (استخدم --force لتوليد جديدة، وسيلزم إعادة الاشتراك من الجوال).")
        return
    k = generate_vapid(infra, args.contact)
    print("تم توليد مفاتيح VAPID. المفتاح العام:", k["public_key"])


def cmd_settings(args):
    infra = load_infra()
    con = connect(infra.db_path)
    if args.pairs:
        patch = {}
        for p in args.pairs:
            k, _, v = p.partition("=")
            patch[k] = json.loads(v)
        settings_mod.update(con, patch)
    print(json.dumps(settings_mod.get_all(con), ensure_ascii=False, indent=1))


def cmd_ci(args):
    """تشغيل واحد على GitHub Actions: جولة مستحقة أو فورية، ثم الاستكمال، ثم تصدير الصفحة."""
    from pathlib import Path
    from .ci import export_site, run_ci
    infra = load_infra()
    did = asyncio.run(run_ci(infra, manual=args.manual, backlog_minutes=args.backlog_minutes, markets_only=args.markets_only))
    n = export_site(infra, Path(args.site), repo=os.environ.get("GITHUB_REPOSITORY"))
    print(json.dumps({"rounds": did["rounds"], "report": did["report"], "backlog": did.get("backlog"),
                      "cards": n}, ensure_ascii=False))
    # فشل الجولة لا يُفشل التشغيل: الصفحة والقاعدة تُحفظان، والسبب يظهر في «حالة الرصد»
    return 0


def cmd_sync_followed(args):
    from .sync import sync_followed
    print(sync_followed(connect(load_infra().db_path)))


def cmd_awards(args):
    from .awards import scheduled
    limit=max(1,min(60,args.limit))
    con=connect(load_infra().db_path)
    try:
        print(asyncio.run(scheduled(con,limit,limit*30+90)))
    finally:
        con.close()


def cmd_export_site(args):
    from pathlib import Path
    from .ci import export_site
    n = export_site(load_infra(), Path(args.site), repo=args.repo)
    print(f"صُدّرت الصفحة إلى {args.site} ({n} بطاقة)")


def cmd_doctor(args):
    from .doctor import run_doctor
    return run_doctor(load_infra(), rounds_per_day=args.rounds)


def main(argv=None):
    _setup_logging()
    p = argparse.ArgumentParser(prog="rased", description="راصد اعتماد")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("serve"); a.add_argument("--host", default="0.0.0.0"); a.add_argument("--port", type=int, default=8080)
    a.set_defaults(f=cmd_serve)
    sub.add_parser("worker").set_defaults(f=cmd_worker)
    a = sub.add_parser("round"); a.add_argument("--browser", action="store_true"); a.add_argument("--no-alerts", action="store_true")
    a.set_defaults(f=cmd_round)
    a = sub.add_parser("report"); a.add_argument("--test", action="store_true")
    a.add_argument("--preview", metavar="FILE.html", help="حفظ تقرير اليوم في ملف دون إرسال")
    a.set_defaults(f=cmd_report)
    a = sub.add_parser("fetch-one"); a.add_argument("ref", nargs="?"); a.add_argument("--browser", action="store_true")
    a.set_defaults(f=cmd_fetch_one)
    a = sub.add_parser("ci"); a.add_argument("--site", default="site"); a.add_argument("--manual", action="store_true")
    a.add_argument("--markets-only", action="store_true")
    a.add_argument("--backlog-minutes", type=float, default=10); a.set_defaults(f=cmd_ci)
    a = sub.add_parser("awards")
    a.add_argument("--limit",type=int,default=6)
    a.set_defaults(f=cmd_awards)
    sub.add_parser("sync-followed").set_defaults(f=cmd_sync_followed)
    a = sub.add_parser("export-site"); a.add_argument("--site", default="site"); a.add_argument("--repo")
    a.set_defaults(f=cmd_export_site)
    a = sub.add_parser("doctor"); a.add_argument("--rounds", type=int, default=5); a.set_defaults(f=cmd_doctor)
    sub.add_parser("status").set_defaults(f=cmd_status)
    sub.add_parser("set-password").set_defaults(f=cmd_set_password)
    a = sub.add_parser("vapid"); a.add_argument("--force", action="store_true")
    a.add_argument("--contact", default="mailto:admin@localhost"); a.set_defaults(f=cmd_vapid)
    a = sub.add_parser("settings"); a.add_argument("pairs", nargs="*"); a.set_defaults(f=cmd_settings)
    args = p.parse_args(argv)
    rc = args.f(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
