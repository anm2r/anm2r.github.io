"""«سأتقدم لها» على GitHub: التذكير قبل الإغلاق، والقائمة من الأسرار، وعدم كشف القرارات في الصفحة العامة."""
import json

from rased import settings as settings_mod
from rased.ci import _public
from rased.pipeline import deadline_reminders
from rased.rounds import RoundResult, monitored_refs
from rased.scoring import class_gate

from .conftest import T, Clock, FakeNotifier, item  # noqa: F401


def _insert(con, ref, deadline):
    con.execute("INSERT INTO tenders(ref,name,agency,deadline,first_seen_at) VALUES(?,?,?,?,?)",
                (ref, "صيانة مبنى", "أمانة جدة", deadline, "2026-11-30T10:00:00+03:00"))


def test_reminder_from_github_list_once_per_stage(con, monkeypatch, notifier):
    from rased import timeutil
    now = timeutil.now()
    from datetime import timedelta
    _insert(con, "R1", timeutil.iso(now + timedelta(days=1, hours=2)))
    _insert(con, "R2", timeutil.iso(now + timedelta(days=20)))
    monkeypatch.setenv("RASED_FOLLOWED", json.dumps(["R1", "R2"]))
    s = settings_mod.get_all(con)
    s["ntfy_enabled"] = True
    sent = deadline_reminders(con, s, notifier, "https://x", 1)
    assert [x["ref"] for x in sent] == ["R1"]                       # R2 بعيد الإغلاق
    assert "غدًا" in notifier.alerts[0]["title"]
    assert deadline_reminders(con, s, notifier, "https://x", 2) == []   # لا تكرار للمرحلة نفسها
    assert set(monitored_refs(con)) >= {"R1", "R2"}               # تُراقب تغييراتها أيضًا


def test_class_label_does_not_reveal_my_classifications():
    t = {"class_required": 1, "classification": "قطاع التشييد والبناء"}
    ok = class_gate(t, ["قطاع التشييد والبناء"])
    blocked = class_gate(t, ["قطاع آخر"])
    assert ok[1] == blocked[1] == "تصنيف المقاولين مطلوب: قطاع التشييد والبناء"
    assert "متوفر" not in ok[1]


def test_public_export_blanks_decisions_and_followed_changes():
    data = {"items": [{"ref": "1", "decision": "applying", "decision_label": "سأتقدم لها"}],
            "changes": [{"ref": "1"}], "feedback": {"decision": "applying"}, "runs": [{"changes": 2}]}
    out = _public(data)
    assert out["items"][0]["decision"] is None and out["items"][0]["decision_label"] is None
    assert out["changes"] == [] and out["feedback"] is None and out["runs"][0]["changes"] == 0
    assert "applying" not in json.dumps(out, ensure_ascii=False)
