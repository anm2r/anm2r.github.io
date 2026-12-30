import asyncio
import json

import pytest
from rased import awards as a, timeutil
from rased.ci import export_site
from .conftest import T

NOW=T(2026,12,30,10)
META=dict(ref="123",id_str="xy+==",name="تطوير المباني",agency="جهة الاختبار")
DOC="""<h4>قائمة الموردين المتقدمين</h4>
<table><thead><tr><th>إسم المورد</th><th>قيمة العرض المالي</th><th>نتائج فحص العروض الفنية</th></tr></thead>
<tbody><tr><td>أ</td><td>٨٠٠٫٠٠</td><td>غير مطابق</td></tr>
<tr><td>ب</td><td>1,100.35</td><td>مطابق</td></tr></tbody></table>
<h4>قائمة الموردين المرسى عليهم - (ترسية جزئية)</h4>
<table><thead><tr><th>إسم المورد</th><th>قيمة العرض المالي</th><th>قيمة الترسية</th></tr></thead>
<tbody><tr><td>ب</td><td>1100.35</td><td>950.45</td></tr></tbody></table>"""

def test_exact_price_and_technical_result():
    r=a.parse_result(DOC)
    assert r[0]["technical"]=="غير مطابق" and r[0]["offer"]==80000
    assert r[2]["role"]=="winner" and r[2]["supplier"]=="ب"
    assert r[2]["offer"]==110035 and r[2]["amount"]==95045
    assert a.money("—") is None and a.money("0.00")==0
    assert a.money("١٬٣٣٣٫٧٠")==133370
    with pytest.raises(ValueError):
        a.money("1,12")
    with pytest.raises(ValueError):
        a.parse_result("<html>تعذر التحقق</html>")

def test_changes_no_duplicating_or_loss(con):
    a.enqueue(con,META,timeutil.iso(NOW))
    r=a.parse_result(DOC)
    a.save(con,"123",r,NOW)
    a.save(con,"123",r[::-1],NOW)
    assert con.execute("SELECT count(*) FROM award_history").fetchone()[0]==1
    with pytest.raises(ValueError):
        a.save(con,"123",r[:2],NOW)
    a.save(con,"123",a.parse_result(DOC.replace("950.45","930.75")),NOW)
    assert con.execute("SELECT count(*) FROM award_history").fetchone()[0]==2
    assert con.execute("SELECT amount FROM award_lines WHERE role='winner'").fetchone()[0]==93075

def test_group_repeats_and_different_winners(con):
    a.enqueue(con,META,timeutil.iso(NOW))
    rows=a.parse_result(DOC,"أول")+a.parse_result(DOC,"ثان")+a.parse_result(DOC.replace(">ب<",">ج<"),"ثالث")
    a.save(con,"123",rows,NOW)
    lines=a.export(con)["items"][0]["lines"]
    assert len(lines)==9 and sum(bool(x.get("repeat")) for x in lines)==1
    assert sum(x["amount"] for x in lines if x["role"]=="winner" and not x.get("repeat"))==190090

def test_public_page_export(con,infra,tmp_path,monkeypatch):
    monkeypatch.setenv("RASED_AUTH","off")
    a.enqueue(con,dict(META,decision="SECRET_USER_CHOICE"),timeutil.iso(NOW))
    a.save(con,"123",a.parse_result(DOC),NOW)
    export_site(infra,tmp_path/"site")
    from rased import vault
    from cryptography.exceptions import InvalidTag
    import pytest
    assert not (tmp_path/"site/api/awards.json").exists()
    key=b"x"*32
    vault.publish(con,key,tmp_path/"site")
    blob=(tmp_path/"site/api/awards.bin").read_bytes()
    with pytest.raises(InvalidTag):
        vault.unpack(b"y"*32,b"reader",blob)
    data=vault.unpack(key,b"reader",blob)
    assert "SECRET_USER_CHOICE" not in str(data)
    assert len(data["items"])==1
    assert (tmp_path/"site/awards/index.html").exists()

def test_scan_keeps_unpublished_pending(con):
    con.execute("INSERT INTO tenders(ref,id_str,deadline,first_seen_at) VALUES('123','xyz','2021-01-01','2020-12-01')")
    class Source:
        async def get(self,path):
            if "AllSupplier" in path:
                return '{"data":[]}'
            return '<div class="etd-item-title">مرحلة فحص العروض</div>'
    assert asyncio.run(a.sync(con,Source()))["waiting"]==1
    assert not a.export(con)["items"]


def test_history_windows():
    from datetime import date,timedelta
    from rased.history_scan import windows,wanted
    spans=windows(date(2026,12,30))
    assert spans[-1][0]==date(2021,12,31)
    assert all(spans[i][0]==spans[i+1][1]+timedelta(days=1) for i in range(4))
    assert wanted({"tenderName":"ترميم مبنى"})
    assert not wanted({"tenderName":"صيانة مركبات"})
