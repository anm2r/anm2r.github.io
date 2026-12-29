from datetime import timedelta
from rased import markets, scoring, settings, pipeline, timeutil
from rased.db import kv_set
from .conftest import T

def test_platforms():
    page='<section id="projects"><a class="pj" href="/project/demo?id=53"><h3>منزل</h3><span>بناء · جدة</span><b>يستقبل عروض</b></a></section>'
    rows=markets.manaqasa_rows(page+page.replace("يستقبل عروض","مغلق").replace("53","55"))
    assert len(rows)==1 and rows[0].city=="جدة" and rows[0].key=="53"
    a = '<a href="/marketplace/12345678-1234-1234-1234-123456789012"><span opportunity-status="متاحة"></span><h6>بناء</h6>'
    a += ''.join('<div class="MuiTypography-paragraph3Light">'+v+'</div>' for v in ['مقاولات','','مكة','كبيرة'])
    a += '<div class="tile__bidding">4 يوم لتقديم متطلبات التأهيل</div></a>'
    row=next(iter(markets.forsah_rows(a,T(2026,12,29).date()).values()))
    assert row.city=="مكة" and "التأهيل" in row.kind
    detail=markets.forsah_detail(row,"تاريخ اغلاق التأهيل\n2 يناير 2027\nتاريخ الإغلاق\n3 يناير 2027")
    assert detail.end.isoformat()=="2027-01-03" and "2027-01-02" in detail.kind
    assert markets.identity(None,"forsah",row)!=markets.identity(None,"manaqasa",row)

def test_monitor_only_once_per_outage(con,notifier):
    s=settings.get_all(con)
    now=T(2026,12,29)
    for fail in [True,True,True,True,False,True,True,True]:
        kv_set(con,'market-error-saqf',fail)
        markets.monitor_sources(con,s,notifier,"",now)
    assert len(notifier.alerts)==2

def test_windows():
    now=T(2026,12,29)
    for hours,stage in [(168,'d7'),(72,'d3'),(24,'d1'),(3,'h3')]:
        t=dict(deadline=timeutil.iso(now+timedelta(hours=hours)),last_enquiry=None)
        assert list(pipeline.reminder_events(t,now))[0][0].startswith("reminder:"+stage+":")
    t=dict(deadline=timeutil.iso(now+timedelta(days=10)),last_enquiry=timeutil.iso(now+timedelta(hours=48)))
    assert next(pipeline.reminder_events(t,now))[0].startswith("enquiry:")
    assert not list(pipeline.reminder_events(t,now+timedelta(days=12)))

def test_unknown_and_unfunded(con):
    s=settings.get_all(con)
    t=dict(deadline="2027-01-03T09:00:00+03:00",activity="مقاولات",name="صيانة",booklet_price=300,regions=["مكة"])
    now=T(2026,12,29)
    score=scoring.priority(t,s,scoring.evaluate(t,s,ref_time=now),now)
    assert score["coverage"]==60 and not score["eligible"] and score["review"]
    s["max_project_value"]=1000
    assert scoring.priority(t,s,scoring.evaluate(t,s,ref_time=now),now)["coverage"]==60



def test_forsah_missing_year_and_duration():
    now=T(2026,12,29)
    item=markets.Offer("id","عمل","جدة","",None,"تقريبي","مقاولات")
    result=markets.forsah_detail(item,"تاريخ الإغلاق\n30 ديسمبر\n2:59 م\nمدة التسليم\n3 أيام",now.date())
    assert str(result.end)=="2026-12-30"
    assert "2:59 م" in result.kind and "3 أيام" in result.description

def test_stale_market_is_not_an_open_offer(con):
    now=T(2026,12,29)
    row=markets.Offer("1","عمل","جدة","",None,"يستقبل عروض")
    markets.apply_scan(con,"manaqasa",[row],now)
    assert len(markets.snapshot(con,now)["items"])==1
    assert not markets.snapshot(con,now+timedelta(hours=49))["items"]
