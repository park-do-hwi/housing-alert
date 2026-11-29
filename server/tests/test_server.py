from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import api, db
from app.classify import pushable, sido_for, tags_for
from app.collectors import lh, sh
from app.collectors.base import RawNotice, decode
from app.ingest import upsert
from app.models import Device, Notice, Subscription
from app.push import notify_new, notify_reminders

FIX = Path(__file__).parent / "fixtures"


class Capture:
    def __init__(self):
        self.sent = []

    def send(self, token, title, body, data):
        self.sent.append((token, title, body, data))


@pytest.fixture()
def session():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    db.init_db(eng)
    S = sessionmaker(bind=eng, expire_on_commit=False)
    with S() as s:
        yield s


# ---- 파서 (실제 페이지 스냅샷) ----
def test_lh_parser():
    items = lh.parse(decode((FIX / "lh_list.html").read_bytes()))
    assert len(items) >= 10
    a = items[0]
    assert a.source == "LH" and a.ext_id and a.title and a.announce_date and a.apply_end
    assert "전" not in a.title[-3:] or not a.title.endswith("일전")


def test_sh_parser():
    items = sh.parse(decode((FIX / "sh_list.html").read_bytes()))
    assert len(items) >= 5
    assert all(i.source == "SH" and i.ext_id.isdigit() and i.title for i in items)
    assert not any(i.title.startswith("NEW") for i in items)


# ---- 분류 ----
def test_classify():
    assert "장기전세" in tags_for("제50차 장기전세주택1 모집")
    assert {"무순위", "분양"} <= set(tags_for("OO단지 무순위 공공분양 모집"))
    assert "결과" in tags_for("장기전세 당첨자 발표")
    assert not pushable(tags_for("장기전세 당첨자 발표"))
    assert not pushable(tags_for("용역 입찰 공고"))
    assert sido_for("경기도") == "경기" and sido_for("서울특별시") == "서울" and sido_for("충청남도") == "충남"


# ---- 수집 → 저장 → 변경 감지 ----
def test_upsert_new_then_changed(session):
    r = RawNotice("LH", "1", "A단지 무순위 모집", region="경기도", apply_end=date(2026, 12, 1))
    new, ch = upsert(session, [r])
    assert len(new) == 1 and not ch
    new, ch = upsert(session, [r])
    assert not new and not ch
    r2 = RawNotice("LH", "1", "A단지 무순위 모집", region="경기도", apply_end=date(2026, 12, 5))
    new, ch = upsert(session, [r2])
    assert not new and len(ch) == 1


# ---- 푸시 ----
def _sub(session, **kw):
    dev = Device(fcm_token="tok-abcdefgh", platform="android")
    session.add(dev)
    session.flush()
    session.add(Subscription(device_id=dev.id, **kw))
    session.commit()


def test_push_matching_and_dedup(session):
    _sub(session, sido=["서울"], categories=["장기전세"])
    new, _ = upsert(session, [
        RawNotice("SH", "10", "제51차 장기전세주택 모집", region="서울"),
        RawNotice("SH", "11", "제50차 장기전세주택 당첨자 발표", region="서울"),   # 결과 → 제외
        RawNotice("LH", "12", "OO 무순위 공공분양", region="경기도"),               # 지역 불일치
    ])
    cap = Capture()
    assert notify_new(session, cap, new) == 1
    assert notify_new(session, cap, new) == 0  # 중복 방지
    assert len(cap.sent) == 1


def test_reminder(session):
    _sub(session)
    upsert(session, [RawNotice("LH", "20", "OO 행복주택 입주자 모집", region="서울", apply_end=date(2026, 11, 8))])
    cap = Capture()
    assert notify_reminders(session, cap, today=date(2026, 11, 5)) == 1   # D-3
    assert notify_reminders(session, cap, today=date(2026, 11, 5)) == 0
    assert notify_reminders(session, cap, today=date(2026, 11, 7)) == 1   # D-1
    assert notify_reminders(session, cap, today=date(2026, 11, 6)) == 0   # D-2는 대상 아님


# ---- API ----
def test_api_flow(session):
    def override():
        yield session

    api.app.dependency_overrides[api.get_session] = override
    c = TestClient(api.app)
    did = c.post("/devices", json={"fcm_token": "t", "platform": "ios"}).json()["device_id"]
    r = c.put(f"/devices/{did}/subscription", json={"sido": ["서울"], "categories": ["무순위"]})
    assert r.status_code == 200 and c.get(f"/devices/{did}/subscription").json()["sido"] == ["서울"]
    upsert(session, [RawNotice("SH", "30", "무순위 장기전세 모집", region="서울", apply_end=date(2026, 11, 20))])
    assert len(c.get("/notices", params={"category": "무순위"}).json()) == 1
    assert c.get("/calendar", params={"month": "2026-11"}).json()["days"]["2026-11-20"]
    assert c.get("/notices/9999").status_code == 404
    api.app.dependency_overrides.clear()


# ---- 청약홈 ----
def test_applyhome_parse_and_tags(session):
    from app.collectors import applyhome
    rows = [
        {"HOUSE_MANAGE_NO": "2026000111", "PBLANC_NO": "2026000111", "HOUSE_NM": "래미안 OO",
         "SUBSCRPT_AREA_CODE_NM": "서울", "RCRIT_PBLANC_DE": "2026-11-03", "RCEPT_ENDDE": "2026-11-12",
         "PBLANC_URL": "https://www.applyhome.co.kr/x", "HOUSE_SECD_NM": "APT"},
        {"HOUSE_NM": "관리번호 없음"},  # 건너뜀
    ]
    items = applyhome.parse_rows(rows, "APT 무순위 잔여세대", "getRemndrLttotPblancDetail")
    assert len(items) == 1 and items[0].apply_end == date(2026, 11, 12)
    new, _ = upsert(session, items)
    n = new[0]
    assert n.sido == "서울" and {"무순위"} <= set(n.tags) and pushable(n.tags)


def test_applyhome_without_key_is_skipped(monkeypatch):
    from app.collectors import applyhome
    monkeypatch.delenv("DATA_GO_KR_KEY", raising=False)
    assert applyhome.collect() == []


# ---- 관심 공고 ----
def test_favorites(session):
    def override():
        yield session

    api.app.dependency_overrides[api.get_session] = override
    c = TestClient(api.app)
    did = c.post("/devices", json={}).json()["device_id"]
    other = c.post("/devices", json={}).json()["device_id"]
    upsert(session, [
        RawNotice("LH", "f1", "A 무순위", region="서울", apply_end=date(2026, 12, 20)),
        RawNotice("LH", "f2", "B 무순위", region="서울", apply_end=date(2026, 12, 10)),
        RawNotice("LH", "f3", "C 무순위", region="서울"),  # 마감일 없음 → 맨 뒤
    ])
    ids = {n["title"][0]: n["id"] for n in c.get("/notices").json()}
    for k in "ACB":
        assert c.put(f"/devices/{did}/favorites/{ids[k]}").status_code == 200
    assert c.put(f"/devices/{did}/favorites/{ids['A']}").status_code == 200   # 멱등
    favs = c.get(f"/devices/{did}/favorites").json()
    assert [f["title"][0] for f in favs] == ["B", "A", "C"]                   # 마감 임박순
    assert c.get(f"/devices/{other}/favorites").json() == []                   # 기기별 분리
    assert c.delete(f"/devices/{did}/favorites/{ids['B']}").status_code == 200
    assert [f["title"][0] for f in c.get(f"/devices/{did}/favorites").json()] == ["A", "C"]
    assert c.put(f"/devices/{did}/favorites/99999").status_code == 404
    assert c.put(f"/devices/nope/favorites/{ids['A']}").status_code == 404
    api.app.dependency_overrides.clear()


# ---- 상세 · 주택형 · 비교 ----
def test_parse_types_normalizes_fields():
    from app.collectors import applyhome
    rows = [
        {"HOUSE_TY": "074.9823B", "LTTOT_TOP_AMOUNT": "49,392", "SUPLY_HSHLDCO": 5, "SPSPLY_HSHLDCO": 0, "SUPLY_AR": None},
        {"TP": "59A-1", "EXCLUSE_AR": "59.8947", "SUPLY_AR": "82.8550", "SUPLY_AMOUNT": "19380",
         "SUPLY_HSHLDCO": 34, "SPSPLY_YGMN_HSHLDCO": 2, "SPSPLY_NEW_MRRG_HSHLDCO": 3},
    ]
    a, b = applyhome.parse_types(rows)
    assert a["exclusive_area"] == 74.98 and a["price_man"] == 49392 and a["total"] == 5 and a["supply_area"] is None
    assert b["type"] == "59A-1" and b["supply_area"] == 82.86 and b["special"] == 5 and b["total"] == 39


def test_applyhome_extra_saved_and_detail_endpoint(session):
    from app.collectors import applyhome
    raw = applyhome.parse_rows([{
        "HOUSE_MANAGE_NO": "M1", "PBLANC_NO": "P1", "HOUSE_NM": "상세 단지", "SUBSCRPT_AREA_CODE_NM": "경기",
        "RCRIT_PBLANC_DE": "2026-11-03", "RCEPT_ENDDE": "2026-11-12", "RCEPT_BGNDE": "2026-11-11",
        "HSSPLY_ADRES": "경기도 OO", "TOT_SUPLY_HSHLDCO": 32, "PRZWNER_PRESNATN_DE": "2026-11-19",
        "MVN_PREARNGE_YM": "202808",
    }], "APT 무순위 잔여세대", "getRemndrLttotPblancDetail")
    upsert(session, raw)
    calls = []

    def fake_fetch(op, manage_no, pblanc_no):
        calls.append((op, manage_no, pblanc_no))
        return [{"type": "84A", "exclusive_area": 84.0, "supply_area": None, "price_man": 50000,
                 "general": 3, "special": 0, "total": 3}]

    def override():
        yield session

    api.app.dependency_overrides[api.get_session] = override
    api.app.dependency_overrides[api.get_type_fetcher] = lambda: fake_fetch
    c = TestClient(api.app)
    nid = c.get("/notices").json()[0]["id"]
    d = c.get(f"/notices/{nid}/detail").json()
    assert d["info"]["address"] == "경기도 OO" and d["info"]["total_households"] == 32
    assert d["info"]["apply_start"] == "2026-11-11" and "op" not in d["info"]
    assert d["types"][0]["type"] == "84A" and d["types_error"] is False
    c.get(f"/notices/{nid}/detail")
    assert calls == [("getRemndrLttotPblancDetail", "M1", "P1")]   # 두 번째는 캐시

    # 재수집해도 주택형 캐시가 지워지지 않는다
    upsert(session, raw)
    assert c.get(f"/notices/{nid}/detail").json()["types"][0]["type"] == "84A"
    assert len(calls) == 1
    api.app.dependency_overrides.clear()


def test_detail_fetch_failure_and_compare_validation(session):
    from app.collectors import applyhome
    raw = applyhome.parse_rows([
        {"HOUSE_MANAGE_NO": f"M{i}", "PBLANC_NO": f"P{i}", "HOUSE_NM": f"단지{i}", "SUBSCRPT_AREA_CODE_NM": "서울"}
        for i in range(1, 5)], "APT 분양", "getAPTLttotPblancDetail")
    upsert(session, raw)

    def boom(*a):
        raise RuntimeError("down")

    def override():
        yield session

    api.app.dependency_overrides[api.get_session] = override
    api.app.dependency_overrides[api.get_type_fetcher] = lambda: boom
    c = TestClient(api.app)
    ids = [n["id"] for n in c.get("/notices").json()]
    d = c.get(f"/notices/{ids[0]}/detail").json()
    assert d["types"] is None and d["types_error"] is True       # 오류여도 기본 정보는 내려준다
    ok = c.get("/compare", params={"ids": f"{ids[0]},{ids[1]}"})
    assert ok.status_code == 200 and len(ok.json()) == 2
    assert c.get("/compare", params={"ids": str(ids[0])}).status_code == 400            # 1개
    assert c.get("/compare", params={"ids": ",".join(map(str, ids))}).status_code == 400  # 4개
    assert c.get("/compare", params={"ids": "a,b"}).status_code == 400
    assert c.get("/compare", params={"ids": f"{ids[0]},99999"}).status_code == 404
    api.app.dependency_overrides.clear()


def test_is_relevant_filters_noise():
    from app.classify import is_relevant
    def rel(t):
        return is_relevant(t, tags_for(t))
    assert rel("제50차 장기전세주택 모집")
    assert rel("옥정중앙역 무순위 분양 잔여세대 모집")
    assert not rel("조직활성화 교육으로 인한 휴무 안내")
    assert not rel("2026년 제1차 건설약정방식 매입임대주택 매입공고(수정)")
    assert not rel("장기안심주택 2027년 4월 재계약 대상자 심사서류 제출 안내")
    assert not rel("인천계양 A3블록 가정어린이집 운영예정자 모집공고(1회차)")


def test_file_list_parsers():
    from app.collectors.files import parse_lh, parse_sh
    lh_rows = [
        {"cmnAhflSn": 2, "cmnAhflNm": "공고문.hwpx", "cmnAhflSz": 100},
        {"cmnAhflSn": 3, "cmnAhflNm": "공고문.pdf", "cmnAhflSz": 200},
        {"cmnAhflSn": None, "cmnAhflNm": "깨진.pdf"},
    ]
    got = parse_lh(lh_rows)
    assert [f["name"] for f in got] == ["공고문.pdf", "공고문.hwpx"]  # PDF 먼저, 깨진 항목 제외
    assert got[0]["url"].endswith("lhFile.do?fileid=3")

    html = ('x initParam.downList = [{"brdId":"GS0401","seq":"1","fileSeq":"2","fileSize":"86528",'
            '"oriFileNm":"추천서.hwp","fileTp":"A"},{"brdId":"GS0401","seq":"1","fileSeq":"1",'
            '"fileSize":"368185","oriFileNm":"공고문.pdf","fileTp":"A"}];  initInnorix();')
    sh = parse_sh(html)
    assert [f["name"] for f in sh] == ["공고문.pdf", "추천서.hwp"]
    assert "innoFD.do?brdId=GS0401&seq=1&fileTp=A&fileSeq=1" in sh[0]["url"]
    assert parse_sh("<html>첨부 없음</html>") == []


def test_list_parsers_attach_file_refs():
    from app.collectors import lh, sh
    lh_items = lh.parse((FIX / "lh_list.html").read_text(encoding="utf-8", errors="ignore"))
    assert lh_items and lh_items[0].extra["files_ref"]["src"] == "LH"
    assert len(lh_items[0].extra["files_ref"]["p"]) == 5
    sh_items = sh.parse((FIX / "sh_list.html").read_text(encoding="utf-8", errors="ignore"))
    assert sh_items and sh_items[0].extra["files_ref"] == {"src": "SH", "seq": sh_items[0].ext_id}


def test_gh_parser_keeps_housing_rows_with_files():
    from app.collectors import gh
    items = gh.parse((FIX / "gh_list.html").read_text(encoding="utf-8"))
    assert items, "주택 공고가 한 건도 없음"
    assert all(i.source == "GH" and i.region == "경기" and i.ext_id.isdigit() for i in items)
    assert all(i.announce_date and i.announce_date.year >= 2026 for i in items)
    assert all("articleNo=" in i.url for i in items)
    with_files = [f for i in items for f in i.extra.get("files", [])]
    assert with_files and all(f["url"].startswith("https://gh.or.kr/") and f["name"] for f in with_files)
    # PDF 가 HWP 보다 앞
    for i in items:
        names = [f["name"].lower() for f in i.extra.get("files", [])]
        if any(n.endswith(".pdf") for n in names) and any(n.endswith(".hwp") for n in names):
            assert names.index(next(n for n in names if n.endswith(".pdf"))) < names.index(
                next(n for n in names if n.endswith(".hwp")))


def test_applyhome_stage_dates():
    from app.collectors import applyhome
    raw = applyhome.parse_rows([{
        "HOUSE_MANAGE_NO": "M2", "PBLANC_NO": "P2", "HOUSE_NM": "단계 단지", "RCRIT_PBLANC_DE": "2026-11-03",
        "RCEPT_BGNDE": "2026-11-02", "RCEPT_ENDDE": "2026-11-17",
        "SPSPLY_RCEPT_BGNDE": "2026-11-02", "SPSPLY_RCEPT_ENDDE": "2026-11-16",
        "GNRL_RNK1_CRSPAREA_RCPTDE": "2026-11-17", "GNRL_RNK1_CRSPAREA_ENDDE": "2026-11-17",
        "GNRL_RNK2_CRSPAREA_RCPTDE": None, "GNRL_RNK2_CRSPAREA_ENDDE": None,
    }], "APT 분양", "getAPTLttotPblancDetail")
    ex = raw[0].extra
    assert (ex["special_start"].isoformat(), ex["special_end"].isoformat()) == ("2026-11-02", "2026-11-16")
    assert ex["rank1_start"].isoformat() == "2026-11-17"
    assert ex["rank2_start"] is None


def test_geo_search_query_and_fill():
    from app.collectors.geo import search_query
    from app.export import _fill_geo
    from datetime import date

    assert "도청이전신도시" in search_query("도청이전신도시 RH10-2BL 국민임대주택 자격완화 추가모집(2026.10.27)")
    assert "BL" not in search_query("도청이전신도시 RH10-2BL 국민임대주택")
    assert search_query("[부산] 2026년 2차 일반 매입임대주택 입주자 모집 공고") == ""

    today = date(2026, 11, 6)
    items = {
        "a": {"id": "a", "title": "x", "apply_end": "2026-11-20"},
        "b": {"id": "b", "title": "y", "apply_end": "2026-11-21"},
        "c": {"id": "c", "title": "z", "apply_end": "2026-11-22", "geo": {"lat": 1, "lng": 2, "approx": False}},
        "d": {"id": "d", "title": "w", "apply_end": "2026-11-23", "gchk": "2026-11-04"},
    }
    seen = []

    def fake(it):
        seen.append(it["id"])
        return {"lat": 37.5, "lng": 127.0, "approx": True} if it["id"] == "a" else None

    _fill_geo(items, fake, today)
    assert seen == ["a", "b"]          # 이미 있는 것(c)·최근에 못 찾은 것(d)은 건너뜀
    assert items["a"]["geo"]["approx"] is True
    assert items["b"]["gchk"] == "2026-11-06" and "geo" not in items["b"]


def test_photo_pick_and_fill():
    from app.collectors.photo import pick_image
    from app.export import _fill_photo, PV_VERSION
    from datetime import date

    ok = '<meta property="og:image" content="/upload/og_img/og_2026.jpg">'
    assert pick_image(ok, "https://a.example/x/") == "https://a.example/upload/og_img/og_2026.jpg"
    assert pick_image('<meta property="og:image" content="/img/sns_img.png">', "https://a.example/") is None  # 로고·png
    assert pick_image('<meta property="og:image" content="/data/logo/1.jpg">', "https://a.example/") is None  # 이름에 logo
    assert pick_image('<meta property="og:image" content="http://a.example/p.jpg">', "https://a.example/") is None  # http
    assert pick_image("<html></html>", "https://a.example/") is None

    today = date(2026, 11, 7)
    items = {
        "a": {"id": "a", "apply_end": "2026-11-20", "info": {"homepage": "https://a.example"}},
        "b": {"id": "b", "apply_end": "2026-11-21", "info": {"homepage": "https://b.example"}},
        "c": {"id": "c", "apply_end": "2026-11-22", "info": {}},                                      # 홈페이지 없음
        "d": {"id": "d", "apply_end": "2026-11-23", "info": {"homepage": "x"}, "pchk": "2026-11-05"},  # 최근에 못 찾음
        "e": {"id": "e", "apply_end": "2026-11-24", "info": {"homepage": "y"}, "photo": "https://y/p.jpg"},
    }
    seen = []

    def fake(hp):
        seen.append(hp)
        if hp.startswith("https://a"):
            return "https://a.example/p.jpg"
        raise RuntimeError("down")

    _fill_photo(items, fake, today)
    assert seen == ["https://a.example", "https://b.example"]
    assert items["a"]["photo"] == "https://a.example/p.jpg"
    assert items["b"]["pchk"] == "2026-11-07" and "photo" not in items["b"]


def test_market_summarize_and_fill():
    from datetime import date
    from app.collectors.market import summarize
    from app.export import _fill_market

    today = date(2026, 11, 7)
    trades = [(84.9, 100000 + i * 1000) for i in range(5)] + [(59.9, 70000 + i * 500) for i in range(8)]
    st = summarize(trades, today)
    assert st["n"] == 13 and st["avg84"] == 102000 and st["n84"] == 5 and st["per_m2"] > 0
    assert summarize(trades[:5], today) is None  # 표본 부족

    items = {"a": {"id": "a", "geo": {"lat": 1, "lng": 2}, "apply_end": "2026-11-20"},
             "b": {"id": "b", "apply_end": "2026-11-21"}}
    calls = []
    _fill_market(items, (lambda lat, lng: "11680", lambda sgg: calls.append(sgg) or {"n": 1, "per_m2": 3000}), today)
    assert items["a"]["sgg"] == "11680" and items["a"]["mkt"]["at"] == "2026-11-07" and "mkt" not in items["b"]


def test_plan_per_type():
    from datetime import date
    from app.export import _fill_plan, _type_label

    assert _type_label("084.9500A") == "84A" and _type_label("059.9900") == "59"
    today = date(2026, 11, 7)
    items = {"a": {"id": "a", "source": "APPLYHOME", "apply_end": "2026-11-20",
                   "types": [{"type": "059.9900A", "exclusive_area": 59.99}, {"type": "084.9500B", "exclusive_area": 84.95}]}}
    asked = []

    def fake(it, label=""):
        asked.append(label)
        return (f"https://x/{label}.jpg", None)

    _fill_plan(items, fake, today)
    assert asked == ["84B", "59A"] and [p["t"] for p in items["a"]["plans"]] == ["84B", "59A"]


def test_photo_validate_drops_map_like():
    from datetime import date
    from app.export import _fill_photo, PV_VERSION

    today = date(2026, 11, 7)
    items = {"a": {"id": "a", "source": "APPLYHOME", "apply_end": "2026-11-20", "photo": "https://search1.kakaocdn.net/m.jpg"},
             "b": {"id": "b", "source": "APPLYHOME", "apply_end": "2026-11-21", "photo": "https://search1.kakaocdn.net/p.jpg"}}
    _fill_photo(items, lambda hp: None, today, search_photo=lambda it: None, validate=lambda u: u.endswith("m.jpg"))
    assert "photo" not in items["a"] and items["b"]["photo"].endswith("p.jpg") and items["b"]["pv"] == PV_VERSION


def test_good_video_filters_short_and_old():
    from app.collectors.news import good_video

    assert not good_video({"play_time": 30})
    assert not good_video({"play_time": 300, "datetime": "2024-01-01T00:00:00.000+09:00"})
    assert good_video({"play_time": 300, "datetime": "2026-10-01T00:00:00.000+09:00"})
    assert good_video({})


def test_fill_videos_avoids_reusing_a_video():
    from datetime import date

    from app.export import _fill_videos

    merged = {"a": {"id": "a", "apply_end": "2026-11-20"}, "b": {"id": "b", "apply_end": "2026-11-21"}}
    _fill_videos(merged, lambda it: [{"t": "x", "u": "https://youtu.be/1", "img": "https://i/1.jpg"}], date(2026, 11, 7))
    assert merged["a"]["vids"] and "vids" not in merged["b"] and merged["b"]["vchk"]


def test_search_plan_needs_the_complex_homepage(monkeypatch):
    from app.collectors import photo

    assert photo._host("https://www.lhsg-s1.co.kr/a/b") == "lhsg-s1.co.kr"
    assert photo.search_plan({"title": "시흥거모지구 S-1블록", "info": {}}, "84A", key="k") is None

    class R:
        def raise_for_status(self): pass
        def json(self):
            return {"documents": [
                {"thumbnail_url": "https://t/1.jpg", "image_url": "https://x/1.jpg", "width": 900, "doc_url": "https://bus.example.com/x"},
                {"thumbnail_url": "https://t/2.jpg", "image_url": "https://x/2.jpg", "width": 900, "doc_url": "http://www.lhsg-s1.co.kr/plan"}]}

    monkeypatch.setattr(photo.requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(photo, "is_not_floorplan", lambda u: False)
    got = photo.search_plan({"title": "시흥거모지구 S-1블록 공공분양", "info": {"homepage": "https://www.lhsg-s1.co.kr"}}, "84A", key="k")
    assert got and got[0].endswith("2.jpg")


def test_near_trades_picks_same_dong_latest_per_complex():
    from app.collectors.market import near_trades
    rows = [
        {"dong": "광교동", "apt": "A단지", "a": 84.9, "p": 90000, "d": "20260901", "f": "5"},
        {"dong": "광교동", "apt": "A단지", "a": 84.7, "p": 91000, "d": "20260920", "f": "7"},
        {"dong": "광교동", "apt": "B단지", "a": 59.9, "p": 60000, "d": "20260910", "f": "3"},
        {"dong": "다른동", "apt": "C단지", "a": 84.0, "p": 50000, "d": "20260915", "f": "2"},
    ]
    out = near_trades(rows, "광교동")
    assert [o["n"] for o in out] == ["A단지", "B단지"] and out[0]["p"] == 91000
    assert near_trades(rows, "") == []


def test_onbid_parse_and_check():
    import pytest
    from app.collectors.onbid import check, parse
    row = {"cltrMngNo": "X", "onbidCltrno": "1", "onbidPbancNo": "2", "pbctNo": "3", "pbctCdtnNo": "4",
           "onbidCltrNm": "서울특별시 양천구 목동 제504호", "cltrUsgMclsCtgrId": "10200", "cltrUsgSclsCtgrNm": "다세대주택",
           "lctnSdnm": "서울특별시", "lowstBidPrcIndctCont": "123000000", "apslEvlAmt": "200000000",
           "cltrBidEndDt": "202611121600", "cltrBidBgngDt": "299901021000", "usbdNft": "2"}
    ok = {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [row, {**row, "pbctCdtnNo": ""}]}}}}
    (a,) = parse(ok)
    assert a["min"] == 123000000 and a["end"] == "2026-11-12" and a["beg"] == "" and "onbidCltrno=1" in a["u"]
    check(ok)
    with pytest.raises(RuntimeError):
        check({"OpenAPI_ServiceResponse": {"cmmMsgHeader": {"errMsg": "SERVICE_KEY_IS_NOT_REGISTERED", "returnAuthMsg": "x"}}})


def test_attach_parse_table_lh_and_gh():
    from app.collectors.attach import parse_table
    lh = [["단지 (블록)", "주택형", "주택 타입", "발코니 유형", "세대당 주택면적(㎡)", "", "", "", "", "공유 대지 면적 (㎡)", "건설 호수", "잔여 예비 자", "모집 호수 (396)", "최고 층수", "최초 입주"],
          ["", "", "", "", "공급면적", "", "그 밖의 공용면적", "", "계약면적 (계)", "", "", "", "", "", ""],
          ["", "", "", "", "주거 전용", "주거 공용", "기타 공용", "지하 주차장", "", "", "", "", "", "", ""],
          ["소사벌 B 2 -", "0748500A .", "74A", "확장", "7485 .", "238993 .", "36765 .", "278831 .", "1303089 .", "58", "128", "0", "24", "18", "x"],
          ["", "0849700B .", "84B", "확장", "8497 .", "271305 .", "41735 .", "316530 .", "1479270 .", "66", "48", "0", "2", "24", ""]]
    out = parse_table(lh)
    assert [(o["type"], o["total"]) for o in out] == [("74A", 24), ("84B", 2)] and abs(out[0]["exclusive_area"] - 74.85) < 0.01
    gh = [["단지명", "주택형", "주거 전용", "주거 공용", "기타 공용", "합계", "구조/난방", "관리 호수", "대기 예비자", "모집호수", "", ""],
          ["", "", "", "", "", "", "", "", "", "계", "입주자", "예비자"],
          ["탑석 센트럴 자이", "49A", "499285 .", "174208 .", "325564 .", "999057 .", "철근", "164", "0", "70", "14", "56"]]
    (g,) = parse_table(gh)
    assert g["type"] == "49A" and g["total"] == 70 and g["exclusive_area"] == 49.0
    assert parse_table([["연번", "단지명", "성명"], ["1", "a", "b"]]) == []


def test_attach_parse_table_split_cells_and_reserve_count():
    from app.collectors.attach import parse_table
    rows = [["단지명", "주\n택\n형", "세대당 계약면적(㎡)", None, None, None, "구조/난방", "건설\n호수", "대기중인\n예비자수", "모집할\n예비자수", "비고"],
            [None, None, "주거\n전용", "주거\n공용", "기타\n공용", "합계", None, None, None, None, None],
            ["남원노암", "3528\n.\n(14평)", "3528\n.", "1421\n.", "-", "4949\n.", "중앙난방", "118", "0", "30", ""],
            ["", "3600\n.\n(15평)", "3600\n.", "145\n.", "-", "5050\n.", "", "60", "0", "15", ""]]
    out = parse_table(rows)
    assert [(o["type"], o["total"]) for o in out] == [("35.28", 30), ("36", 15)] and out[0]["exclusive_area"] == 35.28
    sup = [["단지명", "금회공급주택형(㎡)", "주거전용", "구조", "공급가능호수(55호)"], ["파주법원1단지", "26A", "2667.", "벽식", "10"]]
    (s,) = parse_table(sup)
    assert s["type"] == "26A" and s["total"] == 10 and s["exclusive_area"] == 26.67


def test_attach_parse_table_supply_type_header():
    from app.collectors.attach import parse_table
    rows = [["공급형별", "공급대상", "공급호수", "", "세대당계약면적(㎡)", "", "", ""],
            ["", "", "", "", "주거전용", "주거공용", "기타공용", "합계"],
            ["46A1-", "일반", "13", "", "4694.", "1000.", "500.", "6194."]]
    (o,) = parse_table(rows)
    assert o["type"] == "46A1" and o["total"] == 13 and o["exclusive_area"] == 46.94


def test_push_topics_and_message():
    from app import topic_push as push
    it = {"id": "LH:1", "sido": "경기", "tags": ["임대", "무순위"], "title": "공고", "url": "u"}
    assert push.topics_for(it) == ["n_1_3", "n_1_1"]
    assert push.condition_for(it) == "'n_1_3' in topics || 'n_1_1' in topics"
    assert push.topics_for({"tags": ["기타"]}) == ["n_x_x"]
    m = push.message_for(it)["message"]
    assert m["data"]["id"] == "LH:1" and "경기" in m["notification"]["title"]
    assert push.notify([it], ["LH:1"], "2026-11-08", raw_account="") == []


def test_push_history_merge():
    from app import topic_push as push
    a = {"id": "A", "title": "a", "sido": "서울", "tags": ["분양", "기타"], "url": "u"}
    b = {"id": "B", "title": "b"}
    h = push.merge_history([{"id": "A", "title": "old"}, {"id": "Z"}], [a, b], "t")
    assert [e["id"] for e in h] == ["A", "B", "Z"] and h[0]["title"] == "a" and h[0]["tags"] == ["분양"]
    assert len(push.merge_history([{"id": str(i)} for i in range(150)], [], "t")) == 100


def test_push_body_details():
    from app import topic_push as push
    it = {"id": "A", "sido": "서울", "tags": ["분양", "결과"], "title": "공고명", "apply_end": "2026-11-12",
          "info": {"apply_start": "2026-11-10", "total_households": "120", "address": "서울 중구"},
          "types": [{"exclusive_area": 59.9, "total": 60}, {"exclusive_area": 84.5, "total": 60}]}
    n = push.message_for(it, "2026-11-08")["message"]["notification"]
    assert n["title"] == "🔔 서울 분양 새 공고"
    assert n["body"].splitlines() == ["공고명", "📅 접수 11/10~11/12 (D-4)", "🏠 전용 60·84㎡ · 총 120세대", "📍 서울 중구"]
    assert push.body_for({"title": "t"}) == "t"


def test_worth_push_skips_results_corrections_noise():
    from app.topic_push import worth_push

    ok = {"title": "OO 무순위 사후접수", "tags": ["무순위"]}
    assert worth_push(ok)
    assert not worth_push({"title": "OO 입주안내문 및 준공인가증", "tags": ["결과"]})
    assert not worth_push({"title": "[정정공고]OO 행복주택", "tags": ["임대", "정정"]})
    assert not worth_push({"title": "OO 국민임대 예비입주자 모집공고문", "tags": ["임대", "결과"]})
    assert not worth_push({"title": "OO 상가 입찰", "tags": ["분양"]})


def test_photo_block_removes_and_skips():
    from datetime import date
    from unittest import mock

    from app import export

    items = {"a": {"id": "a", "source": "APPLYHOME", "apply_end": "2026-11-30", "photo": "https://x/p.jpg", "info": {"homepage": "h.kr"}},
             "b": {"id": "b", "source": "APPLYHOME", "apply_end": "2026-11-30", "info": {"homepage": "h.kr"}}}
    with mock.patch.object(export, "_photo_block", return_value={"a"}):
        export._fill_photo(items, lambda hp: "https://x/new.jpg", date(2026, 11, 12))
    assert "photo" not in items["a"] and items["b"]["photo"].endswith("new.jpg")


def test_reserve_applicant_recruitment_is_not_result():
    from app.classify import tags_for

    assert "결과" not in tags_for("익산 영구임대주택 예비입주자 모집공고")
    assert "결과" in tags_for("OO 예비입주자 명단 발표")
    assert "결과" in tags_for("[입주안내문] 동작보라매역 프리센트(제50차 장기전세)")


def test_push_plan_quiet_hours_and_cap():
    from datetime import datetime, timezone

    from app import topic_push as tp

    def it(i, ann="2026-11-14", end="2026-12-01"):
        return {"id": f"x{i}", "title": f"공고{i} 입주자 모집공고", "tags": ["분양"], "announce_date": ann, "apply_end": end}

    items = [it(i) for i in range(8)] + [it(98, ann="2026-10-01"), it(99, end="2026-11-01")]
    ids = [i["id"] for i in items]
    send, rest = tp.plan(items, ids, [], "2026-11-14", quiet=False)
    assert len(send) == tp.MAX_PER_RUN and len(rest) == 8 - tp.MAX_PER_RUN  # 오래된 공고·마감 공고는 버린다
    send2, rest2 = tp.plan(items, [], rest, "2026-11-14", quiet=False)
    assert send2 == rest and rest2 == []
    assert tp.plan(items, ids, [], "2026-11-14", quiet=True)[0] == []  # 새벽엔 안 보낸다
    assert tp.is_quiet(datetime(2026, 11, 13, 18, 0, tzinfo=timezone.utc))  # KST 03:00
    assert not tp.is_quiet(datetime(2026, 11, 13, 1, 0, tzinfo=timezone.utc))  # KST 10:00


def test_rental_notice_gets_no_search_photo():
    from app.export import _fill_photo
    kakao = "https://search1.kakaocdn.net/x.jpg"
    items = {"r": {"id": "r", "source": "LH", "title": "청주시지역(청주율량9) 국민임대주택 예비입주자", "geo": {"lat": 1}, "photo": kakao},
             "s": {"id": "s", "source": "LH", "title": "시흥거모 S-1블록 공공분양주택", "geo": {"lat": 1}},
             "a": {"id": "a", "source": "APPLYHOME", "title": "신분평 에피트"}}
    _fill_photo(items, lambda hp: None, date(2026, 11, 29), search_photo=lambda it: (kakao, None))
    assert "photo" not in items["r"]
    assert items["s"]["photo"] == items["a"]["photo"] == kakao


def test_leftover_units_are_not_rush():
    from app.classify import drop_false_rush
    sh = "금천구 홀몸어르신주택 잔여세대 입주자 모집 공고"
    assert tags_for(sh) == ["임대"]
    assert tags_for("중동 아파트 잔여세대 일반매각 공고(선착순)", "분양주택") == ["분양"]
    assert "무순위" in tags_for("파주운정 공공임대 예비입주자모집(무순위)")
    assert drop_false_rush("SH", sh, ["무순위"]) == ["임대"]
    assert drop_false_rush("APPLYHOME", "단지", ["무순위"]) == ["무순위"]
