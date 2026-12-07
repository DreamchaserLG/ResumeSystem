from datetime import date

from app.core.moka_name import dates, fingerprint, usable, usable_name
from scripts.audit_moka_release import measure


def test_UT_S04_16_empty_and_protected_names_fall_back():
    for name in (None, "未命名", "王女士", "未知", "ID: 89021", "张*"):
        assert usable_name(name) is None
    assert usable_name("张 三") == "张 三"
    assert usable("仅供招聘专用") is None


def test_UT_S04_15_employment_months_and_normalization():
    assert dates({"startDate":"2020-06","endDate":"2024-09-03"}) == {
        "start_date":date(2020,6,1),"start_period_raw":"2020-06",
        "end_date":date(2024,9,1),"end_period_raw":"2024-09",
    }
    assert dates({"startDate":"2024-09","endDate":"2020-06"}) == {}
    assert fingerprint("示例（中国）公司") == fingerprint("示例(中国) 公司")


def test_accuracy_report_has_independent_denominators():
    row = {
        "completed":True, "name":"张三","schools":["示例大学"],"companies":["示例公司"],
        "phones":[],"avatar":False,"work_paragraphs":True,"has_preview":True,"watermarked":False,
        "name_from_134":True,"parse_path":"watermark","parse_duration_ms":330,
        "source_fields":{"name":"张三","education":[{"school":"示例大学"}],
                         "work":[{"company":"另一家公司"},{"company":"示例公司"}]},
    }
    report=measure([row,{"completed":False}],500)
    assert report["batch"] == 2
    assert report["coverage"]["published"] == 1
    assert report["field_concordance_with_134"]["company"] == {"matches":1,"reference":2,"rate":0.5}
    assert report["field_concordance_with_134"]["phone"]["rate"] is None
    assert report["independent_accuracy"] is None
