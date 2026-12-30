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
    # Fix the start time so a 26-hour window ends on the next calendar day.
    monkeypatch.setattr(timeutil, "now", lambda: T(2026, 12, 1, 10))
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


def test_feedback_from_github_variable_drives_learning_and_reminders(con, monkeypatch):
    from rased.ci import import_feedback
    from rased.rounds import applying_refs
    from rased.scoring import train
    _insert(con, "F1", "2027-01-01T10:00:00+03:00")
    _insert(con, "F2", "2027-01-01T10:00:00+03:00")
    monkeypatch.setenv("RASED_FEEDBACK", json.dumps({
        "F1": {"d": "applying", "r": "agency_fit"}, "F2": {"d": "not_fit", "r": "bogus"}, "F3": {"d": "x"}}))
    assert import_feedback(con) == 2                       # قرار غير معروف يُتجاهل
    rows = {r["ref"]: (r["decision"], r["reason"]) for r in con.execute("SELECT * FROM feedback")}
    assert rows == {"F1": ("applying", "agency_fit"), "F2": ("not_fit", None)}   # سبب غير معروف ← بلا سبب
    assert "F1" in applying_refs(con)
    assert train(con).n == 2                               # يتعلم منها الترتيب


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


def test_public_export_hides_reasons_learned_from_decisions(con):
    from rased.db import row_to_dict
    from rased.scoring import evaluate, train
    _insert(con, "L1", "2027-01-01T10:00:00+03:00")
    _insert(con, "L2", "2027-01-01T10:00:00+03:00")
    for sign, decision in (("قبلتَ", "applying"), ("رفضتَ", "not_fit")):
        con.execute("INSERT OR REPLACE INTO feedback(ref,decision,reason,created_at,updated_at) VALUES('L1',?,NULL,'x','x')",
                    (decision,))
        t = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref='L2'").fetchone())
        reasons = evaluate(t, settings_mod.get_all(con), train(con)).reasons
        assert any(sign in r for r in reasons)                      # تبقى في الراصد الخاص على جهازك
        out = _public({"items": [{"fit_reasons": reasons + ["في منطقة مكة المكرمة"]}]})
        assert "في منطقة مكة المكرمة" in out["items"][0]["fit_reasons"]
        assert "سابقًا" not in json.dumps(out, ensure_ascii=False)


def test_exported_site_contains_no_learned_reasons(con, infra, tmp_path, monkeypatch):
    from rased.ci import export_site
    monkeypatch.setenv("RASED_AUTH", "off")                         # يضبطه export_site؛ يُعاد بعد الاختبار
    at = "2026-12-01T10:00:00+03:00"
    _insert(con, "2611", "2099-01-01T10:00:00+03:00")
    _insert(con, "2612", "2099-01-01T10:00:00+03:00")
    con.execute("INSERT INTO feedback(ref,decision,reason,created_at,updated_at) VALUES('2611','applying',NULL,?,?)", (at, at))
    assert export_site(infra, tmp_path / "site") == 2
    text = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "site" / "api").rglob("*.json"))
    assert "2612" in text and "ما يشبهها" not in text and '"applying"' not in text.replace('"applying": "', "")


class _Http:
    def __init__(self, values, status=200):
        self.values, self.status, self.auth = values, status, []

    def get(self, url, headers):
        import httpx
        self.auth.append(headers["Authorization"])
        name = url.rsplit("/", 1)[1]
        code = self.status if self.status != 200 else 200 if name in self.values else 404
        return httpx.Response(code, json={"name": name, "value": self.values.get(name)}, request=httpx.Request("GET", url))


def _on_github(monkeypatch, token="t0ken"):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("RASED_VARS_TOKEN", token)
    for k in ("RASED_FEEDBACK", "RASED_FOLLOWED"):
        monkeypatch.setenv(k, "")                                   # يعيد monkeypatch القيمة بعد الاختبار


def test_decisions_read_from_api_without_printing_them(con, monkeypatch, capsys, caplog):
    from rased.ci import import_feedback, load_decisions
    caplog.set_level("DEBUG")
    _on_github(monkeypatch)
    _insert(con, "F1", "2027-01-01T10:00:00+03:00")
    http = _Http({"RASED_FEEDBACK": '{"F1":{"d":"applying","r":"agency_fit"}}'})
    assert load_decisions(http) and import_feedback(con) == 1
    assert http.auth[0] == "Bearer t0ken"
    printed = "".join(capsys.readouterr()) + caplog.text
    assert "F1" not in printed and "applying" not in printed and "t0ken" not in printed


def test_missing_token_or_failed_read_keeps_saved_decisions(con, monkeypatch, capsys):
    from rased.ci import import_feedback, load_decisions
    con.execute("INSERT INTO feedback(ref,decision,created_at,updated_at) VALUES('F1','applying','x','x')")
    for token, http in (("", _Http({})), ("t", _Http({}, 401)), ("t", _Http({}))):
        _on_github(monkeypatch, token)
        assert load_decisions(http) is False
        assert "::warning::" in capsys.readouterr().out
        import_feedback(con)
        assert con.execute("SELECT COUNT(*) n FROM feedback").fetchone()["n"] == 1


def test_workflow_never_passes_decisions_through_env():
    from pathlib import Path
    for f in (Path(__file__).parents[1] / ".github" / "workflows").glob("*.yml"):
        assert "vars." not in f.read_text(encoding="utf-8"), f.name
