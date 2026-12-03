"""청약·임대 공고 수집기 (수도권만).

경로                         키 필요   내용
청약홈 분양정보 (odcloud)     O        APT 분양(민영·국민), 무순위(줍줍), 임의공급, 공공지원민간임대 + 주택형별 가격
LH 분양임대공고문             O        LH 임대·분양·신혼희망타운 (+ 상세 API를 신청했으면 일정·첨부)
마이홈 공공주택 모집공고      O        공공임대(국민·행복·영구·전세임대 등)·공공분양, 보증금·월임대료
서울 SH (웹 수집)             X        서울주거포털 'SH 공공임대·공공분양' 목록 → SH 공고 상세 (장기전세·미리내집 등)

각 경로는 실패해도 다른 경로는 계속 돈다 (키가 없거나 활용신청 전이면 건너뜀).
모든 공고는 같은 모양의 dict(Notice)로 정리한다.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Callable
from urllib.parse import urljoin

from .common import (
    CAPITAL,
    SourceError,
    data_go_kr_key,
    explain_api_error,
    hide_key,
    http_get,
    iso,
    parse_date,
    parse_region,
    parse_ym,
    sido_of,
    strip_tags,
    to_float,
    to_int,
    today_kst,
    won_to_manwon,
)

ODCLOUD = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1"
ODCLOUD_CMPET = "https://api.odcloud.kr/api/ApplyhomeInfoCmpetRtSvc/v1"
LH_LIST = "https://apis.data.go.kr/B552555/lhLeaseNoticeInfo1/lhLeaseNoticeInfo1"
LH_DETAIL = "https://apis.data.go.kr/B552555/lhLeaseNoticeDtlInfo1/getLeaseNoticeDtlInfo1"
MYHOME = "https://apis.data.go.kr/1613000/HWSPR02"
SEOUL_HOUSING = "https://housing.seoul.go.kr"
SH_BASE = "https://www.i-sh.co.kr"

BRTC = {"서울": "11", "경기": "41", "인천": "28"}


def new_notice(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": "",
        "source": "",
        "kind": "sale",            # sale(분양) / rent(임대)
        "category": "",            # 무순위 / APT 민영 / 공공분양 / 임의공급 / 장기전세 / 행복주택 ...
        "name": "",
        "title": "",
        "provider": "",
        "region": {},
        "supply_total": None,
        "total_households": None,
        "dates": {},
        "flags": {},
        "builder": "",
        "developer": "",
        "phone": "",
        "homepage": "",
        "url": "",
        "doc_urls": [],
        "units": [],
        "rents": [],
        "ids": {},
        "status": "",
        "data_notes": [],
    }
    base.update(kw)
    return base


def receipt_window(n: dict[str, Any]) -> tuple[str | None, str | None]:
    """청약(접수) 첫날과 마지막 날."""
    d = n.get("dates", {})
    starts, ends = [], []
    for key, val in d.items():
        if key in ("announce", "winner", "contract", "move_in", "docs"):
            continue
        if key == "deadline":
            if val:
                ends.append(val)
            continue
        if isinstance(val, (list, tuple)):
            if val and val[0]:
                starts.append(val[0])
            if len(val) > 1 and val[1]:
                ends.append(val[1])
            elif val and val[0]:
                ends.append(val[0])
        elif val:
            starts.append(val)
            ends.append(val)
    starts = sorted(x for x in starts if x)
    ends = sorted(x for x in ends if x)
    return (starts[0] if starts else None, ends[-1] if ends else None)


def is_active(n: dict[str, Any], today: date | None = None) -> bool:
    today = today or today_kst()
    _, end = receipt_window(n)
    if end:
        return parse_date(end) >= today
    ann = parse_date(n.get("dates", {}).get("announce"))
    return bool(ann and ann >= today - timedelta(days=21) and "마감" not in (n.get("status") or ""))


# ======================================================================
# 청약홈 (한국부동산원) — odcloud
# ======================================================================

def _odcloud(path: str, params: dict[str, Any], *, base: str = ODCLOUD, max_pages: int = 10) -> list[dict[str, Any]]:
    key = data_go_kr_key()
    if not key:
        raise SourceError("DATA_GO_KR_KEY 없음")
    rows: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        q = {"page": page, "perPage": 500, "returnType": "JSON", "serviceKey": key, **params}
        resp = http_get(f"{base}/{path}", q)
        try:
            body = resp.json()
        except ValueError:
            raise SourceError(f"청약홈 {path}: {explain_api_error(hide_key(resp.text))}") from None
        if resp.status_code != 200 or not isinstance(body, dict) or "data" not in body:
            msg = body.get("msg") if isinstance(body, dict) else resp.text
            raise SourceError(f"청약홈 {path}: {explain_api_error(hide_key(str(msg)))} (HTTP {resp.status_code})")
        batch = body.get("data") or []
        rows.extend(batch)
        total = body.get("matchCount") or body.get("totalCount") or 0
        if len(batch) < 500 or page * 500 >= int(total or 0):
            break
    return rows


def _odcloud_recent(path: str, since: date, extra: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """공고일 조건으로 최근 것만 받는다. 조건 형식이 안 맞으면 조건 없이 받아 걸러낸다."""
    extra = extra or {}
    try:
        rows = _odcloud(path, {"cond[RCRIT_PBLANC_DE::GTE]": since.isoformat(), **extra})
        if rows:
            return rows
    except SourceError as exc:
        if "활용신청" in str(exc) or "키" in str(exc):
            raise
    rows = _odcloud(path, extra, max_pages=20)
    return [r for r in rows if (parse_date(r.get("RCRIT_PBLANC_DE")) or date.min) >= since]


def _yn(value: Any) -> bool | None:
    v = str(value or "").strip().upper()
    if v in ("Y", "YES", "1"):
        return True
    if v in ("N", "NO", "0"):
        return False
    return None


def _pair(a: Any, b: Any) -> list[str | None] | None:
    s, e = iso(a), iso(b)
    if not s and not e:
        return None
    return [s, e or s]


def _applyhome_common(r: dict[str, Any], category: str, kind: str = "sale") -> dict[str, Any]:
    region = parse_region(r.get("HSSPLY_ADRES"), r.get("SUBSCRPT_AREA_CODE_NM"))
    hm, pb = str(r.get("HOUSE_MANAGE_NO") or ""), str(r.get("PBLANC_NO") or "")
    n = new_notice(
        key=f"applyhome-{hm}-{pb}",
        source="청약홈",
        kind=kind,
        category=category,
        name=str(r.get("HOUSE_NM") or "").strip(),
        title=str(r.get("HOUSE_NM") or "").strip(),
        provider=str(r.get("BSNS_MBY_NM") or "").strip(),
        region=region,
        supply_total=to_int(r.get("TOT_SUPLY_HSHLDCO")),
        builder=str(r.get("CNSTRCT_ENTRPS_NM") or "").strip(),
        developer=str(r.get("BSNS_MBY_NM") or "").strip(),
        phone=str(r.get("MDHS_TELNO") or "").strip(),
        homepage=str(r.get("HMPG_ADRES") or "").strip(),
        url=str(r.get("PBLANC_URL") or "").strip(),
        ids={"house_manage_no": hm, "pblanc_no": pb},
    )
    n["dates"]["announce"] = iso(r.get("RCRIT_PBLANC_DE"))
    n["dates"]["winner"] = iso(r.get("PRZWNER_PRESNATN_DE"))
    n["dates"]["contract"] = _pair(r.get("CNTRCT_CNCLS_BGNDE"), r.get("CNTRCT_CNCLS_ENDDE"))
    n["dates"]["move_in"] = parse_ym(r.get("MVN_PREARNGE_YM"))
    return n


def _apt_notice(r: dict[str, Any]) -> dict[str, Any]:
    secd = str(r.get("HOUSE_SECD") or "")
    dtl = str(r.get("HOUSE_DTL_SECD") or "")
    if secd == "10":
        category = "신혼희망타운"
    elif secd == "09":
        category = "민간사전청약"
    elif dtl == "03":
        category = "공공분양"
    else:
        category = "APT 민영"
    n = _applyhome_common(r, category)
    d = n["dates"]
    d["special"] = _pair(r.get("SPSPLY_RCEPT_BGNDE"), r.get("SPSPLY_RCEPT_ENDDE"))
    d["rank1_local"] = _pair(r.get("GNRL_RNK1_CRSPAREA_RCPTDE"), r.get("GNRL_RNK1_CRSPAREA_ENDDE"))
    d["rank1_gg"] = _pair(r.get("GNRL_RNK1_ETC_GG_RCPTDE"), r.get("GNRL_RNK1_ETC_GG_ENDDE"))
    d["rank1_etc"] = _pair(r.get("GNRL_RNK1_ETC_AREA_RCPTDE"), r.get("GNRL_RNK1_ETC_AREA_ENDDE"))
    d["rank2_local"] = _pair(r.get("GNRL_RNK2_CRSPAREA_RCPTDE"), r.get("GNRL_RNK2_CRSPAREA_ENDDE"))
    d["rank2_etc"] = _pair(r.get("GNRL_RNK2_ETC_AREA_RCPTDE"), r.get("GNRL_RNK2_ETC_AREA_ENDDE"))
    if not any(d.get(k) for k in ("special", "rank1_local", "rank1_etc", "rank2_local")):
        d["receipt"] = _pair(r.get("RCEPT_BGNDE"), r.get("RCEPT_ENDDE"))
    n["flags"] = {
        "speculative": _yn(r.get("SPECLT_RDN_EARTH_AT")),
        "adjusted": _yn(r.get("MDAT_TRGET_AREA_SECD")),
        "price_cap": _yn(r.get("PARCPRC_ULS_AT")),
        "redevelopment": _yn(r.get("IMPRMN_BSNS_AT")),
        "public_land": _yn(r.get("PUBLIC_HOUSE_EARTH_AT")),
        "large_site": _yn(r.get("LRSCL_BLDLND_AT")),
        "public_housing_act": _yn(r.get("PUBLIC_HOUSE_SPCLW_APPLC_AT")),
        "public": dtl == "03" or secd == "10",
    }
    n["ids"]["op"] = "APT"
    return n


def _remndr_notice(r: dict[str, Any]) -> dict[str, Any]:
    secd = str(r.get("HOUSE_SECD") or "")
    category = "불법행위 재공급" if secd == "06" else "무순위(줍줍)"
    n = _applyhome_common(r, category)
    d = n["dates"]
    d["special"] = _pair(r.get("SPSPLY_RCEPT_BGNDE"), r.get("SPSPLY_RCEPT_ENDDE"))
    d["general"] = _pair(r.get("GNRL_RCEPT_BGNDE"), r.get("GNRL_RCEPT_ENDDE"))
    if not d.get("special") and not d.get("general"):
        d["receipt"] = _pair(r.get("SUBSCRPT_RCEPT_BGNDE"), r.get("SUBSCRPT_RCEPT_ENDDE"))
    n["ids"]["op"] = "Remndr"
    return n


def _opt_notice(r: dict[str, Any]) -> dict[str, Any]:
    n = _remndr_notice(r)
    n["category"] = "임의공급"
    n["ids"]["op"] = "OPT"
    return n


def _pvt_rent_notice(r: dict[str, Any]) -> dict[str, Any]:
    n = _applyhome_common(r, "공공지원민간임대", kind="rent")
    n["dates"]["receipt"] = _pair(r.get("SUBSCRPT_RCEPT_BGNDE"), r.get("SUBSCRPT_RCEPT_ENDDE"))
    n["ids"]["op"] = "PblPvtRent"
    return n


def unit_area_from_type(house_ty: Any) -> float | None:
    """주택형 '084.9800A' → 84.98 (주택형 숫자 = 전용면적)"""
    m = re.match(r"\s*0*(\d+(?:\.\d+)?)", str(house_ty or ""))
    if not m:
        return None
    v = float(m.group(1))
    return round(v, 2) if 10 < v < 400 else None


def unit_label(house_ty: Any) -> str:
    """'084.9800A' → '84A'"""
    text = str(house_ty or "").strip()
    m = re.match(r"0*(\d+)(?:\.\d+)?\s*([A-Za-z가-힣]*)", text)
    if not m:
        return text[:8]
    return f"{int(m.group(1))}{m.group(2).upper()}"


SPECIAL_KEYS = {
    "NWWDS_HSHLDCO": "신혼부부",
    "LFE_FRST_HSHLDCO": "생애최초",
    "MNYCH_HSHLDCO": "다자녀",
    "OLD_PARNTS_SUPORT_HSHLDCO": "노부모",
    "NWBB_HSHLDCO": "신생아",
    "YGMN_HSHLDCO": "청년",
    "INSTT_RECOMEND_HSHLDCO": "기관추천",
    "TRANSR_INSTT_ENFSN_HSHLDCO": "이전기관",
    "ETC_HSHLDCO": "기타",
}


def load_units(n: dict[str, Any]) -> None:
    """주택형별 공급세대·가격(최고가)을 채운다."""
    op = n.get("ids", {}).get("op")
    path = {
        "APT": "getAPTLttotPblancMdl",
        "Remndr": "getRemndrLttotPblancMdl",
        "OPT": "getOPTLttotPblancMdl",
        "PblPvtRent": "getPblPvtRentLttotPblancMdl",
    }.get(op or "")
    if not path:
        return
    rows = _odcloud(path, {
        "cond[HOUSE_MANAGE_NO::EQ]": n["ids"]["house_manage_no"],
        "cond[PBLANC_NO::EQ]": n["ids"]["pblanc_no"],
    }, max_pages=2)
    units = []
    for r in rows:
        if op == "PblPvtRent":
            area = to_float(r.get("EXCLUSE_AR"))
            label = f"{int(area)}{str(r.get('TP') or '').strip()}" if area else str(r.get("TP") or "")
            special = {
                "청년": to_int(r.get("SPSPLY_YGMN_HSHLDCO")) or 0,
                "신혼": to_int(r.get("SPSPLY_NEW_MRRG_HSHLDCO")) or 0,
                "고령자": to_int(r.get("SPSPLY_AGED_HSHLDCO")) or 0,
            }
            units.append({
                "type": label, "area": area,
                "general": to_int(r.get("GNSPLY_HSHLDCO")) or 0,
                "special": sum(special.values()),
                "special_breakdown": {k: v for k, v in special.items() if v},
                "price": to_float(r.get("SUPLY_AMOUNT")),
                "price_kind": "임대보증금(최고)",
            })
            continue
        special_breakdown = {}
        for k, label in SPECIAL_KEYS.items():
            v = to_int(r.get(k)) or 0
            if v:
                special_breakdown[label] = v
        units.append({
            "type": unit_label(r.get("HOUSE_TY")),
            "raw_type": str(r.get("HOUSE_TY") or ""),
            "area": unit_area_from_type(r.get("HOUSE_TY")),
            "supply_area": to_float(r.get("SUPLY_AR")),
            "general": to_int(r.get("SUPLY_HSHLDCO")) or 0,
            "special": to_int(r.get("SPSPLY_HSHLDCO")) or 0,
            "special_breakdown": special_breakdown,
            "price": to_float(r.get("LTTOT_TOP_AMOUNT")),
            "price_kind": "분양가(최고)",
        })
    n["units"] = [u for u in units if u.get("type")]


def collect_applyhome(lookback_days: int = 75) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(수도권 공고, 전국 APT·무순위 공고[발표일 겹침 확인용])"""
    since = today_kst() - timedelta(days=lookback_days)
    everything: list[dict[str, Any]] = []
    for path, builder in (
        ("getAPTLttotPblancDetail", _apt_notice),
        ("getRemndrLttotPblancDetail", _remndr_notice),
        ("getOPTLttotPblancDetail", _opt_notice),
        ("getPblPvtRentLttotPblancDetail", _pvt_rent_notice),
    ):
        rows = _odcloud_recent(path, since)
        for r in rows:
            try:
                everything.append(builder(r))
            except Exception:
                continue
    capital = [n for n in everything if n["region"].get("sido") in CAPITAL]
    return capital, everything


def nearby_scores(n: dict[str, Any], months: int = 24, limit: int = 3) -> list[dict[str, Any]]:
    """같은 시군구 최근 APT 분양 단지의 1순위 당첨 가점·경쟁률 (청약홈 경쟁률 API, 별도 활용신청 필요)."""
    region = n.get("region") or {}
    sigungu = region.get("sigungu")
    if not sigungu:
        return []
    since = today_kst() - timedelta(days=months * 30)
    past = _odcloud("getAPTLttotPblancDetail", {
        "cond[RCRIT_PBLANC_DE::GTE]": since.isoformat(),
        "cond[HSSPLY_ADRES::LIKE]": sigungu.split()[-1],
    }, max_pages=3)
    sido = region.get("sido")
    past = [
        p for p in past
        if sido_of(p.get("HSSPLY_ADRES")) == sido
        and str(p.get("HOUSE_MANAGE_NO")) != n.get("ids", {}).get("house_manage_no")
        and (parse_date(p.get("PRZWNER_PRESNATN_DE")) or date.max) < today_kst()
    ]
    past.sort(key=lambda p: str(p.get("RCRIT_PBLANC_DE") or ""), reverse=True)
    out = []
    for p in past[:6]:
        cond = {"cond[HOUSE_MANAGE_NO::EQ]": str(p["HOUSE_MANAGE_NO"]), "cond[PBLANC_NO::EQ]": str(p["PBLANC_NO"])}
        scores = _odcloud("getAptLttotPblancScore", cond, base=ODCLOUD_CMPET, max_pages=1)
        cmpet = _odcloud("getAPTLttotPblancCmpet", cond, base=ODCLOUD_CMPET, max_pages=1)
        local = [s for s in scores if str(s.get("RESIDE_SECD", "")).zfill(2) == "01"] or scores
        best = None
        for s in local:
            lo = to_float(s.get("LWET_SCORE"))
            area = unit_area_from_type(s.get("HOUSE_TY"))
            if lo is None or lo <= 0:
                continue
            cand = {"type": unit_label(s.get("HOUSE_TY")), "area": area, "min": lo,
                    "avg": to_float(s.get("AVRG_SCORE")), "max": to_float(s.get("TOP_SCORE"))}
            if best is None or abs((area or 84) - 84) < abs((best["area"] or 84) - 84):
                best = cand
        rates = [to_float(c.get("CMPET_RATE")) for c in cmpet if str(c.get("SUBSCRPT_RANK_CODE")) == "1"]
        rates = [r for r in rates if r]
        if best or rates:
            out.append({
                "name": str(p.get("HOUSE_NM") or "").strip(),
                "announce": iso(p.get("RCRIT_PBLANC_DE")),
                "score": best,
                "max_rate": max(rates) if rates else None,
                "avg_rate": round(sum(rates) / len(rates), 1) if rates else None,
            })
        if len(out) >= limit:
            break
    return out


# ======================================================================
# LH 분양임대공고문
# ======================================================================

LH_KEEP = {"05": "sale", "06": "rent", "13": "rent", "39": "sale"}
LH_SKIP_WORDS = ("토지", "상가", "어린이집", "용지", "주차장", "점포", "근린")


def _lh_rows(raw: Any, key: str = "PAN_ID") -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        upper = {str(k).upper(): v for k, v in raw.items()}
        if key in upper and ("PAN_NM" in upper or key != "PAN_ID"):
            return [upper]
        for v in raw.values():
            found.extend(_lh_rows(v, key))
    elif isinstance(raw, list):
        for item in raw:
            found.extend(_lh_rows(item, key))
    return found


def _lh_blocks(raw: Any) -> dict[str, list[dict[str, Any]]]:
    blocks: dict[str, list[dict[str, Any]]] = {}
    for block in raw if isinstance(raw, list) else [raw]:
        if isinstance(block, dict):
            for name, rows in block.items():
                if isinstance(rows, list):
                    blocks.setdefault(name, []).extend(
                        {str(k).upper(): v for k, v in r.items()} for r in rows if isinstance(r, dict)
                    )
    return blocks


def _lh_get(url: str, params: dict[str, Any]) -> Any:
    key = data_go_kr_key()
    if not key:
        raise SourceError("DATA_GO_KR_KEY 없음")
    resp = http_get(url, {**params, "serviceKey": key})
    text = resp.text
    if resp.status_code != 200 or text.lstrip().startswith("<"):
        raise SourceError(f"LH: {explain_api_error(hide_key(text))} (HTTP {resp.status_code})")
    import json

    try:
        return json.loads(text, strict=False)
    except ValueError:
        raise SourceError(f"LH: JSON 아님 {hide_key(text)[:120]}") from None


def collect_lh(lookback_days: int = 60) -> list[dict[str, Any]]:
    today = today_kst()
    start = today - timedelta(days=lookback_days)
    end = today + timedelta(days=60)
    notices: dict[str, dict[str, Any]] = {}
    date_variants = [
        {"PAN_ST_DT": start.strftime("%Y%m%d"), "PAN_ED_DT": end.strftime("%Y%m%d")},
        {"PAN_NT_ST_DT": start.strftime("%Y.%m.%d"), "CLSG_DT": end.strftime("%Y.%m.%d")},
    ]
    for code, kind in LH_KEEP.items():
        for sido, cnp in BRTC.items():
            rows: list[dict[str, Any]] = []
            for variant in date_variants:
                for page in range(1, 6):
                    raw = _lh_get(LH_LIST, {"PG_SZ": 100, "PAGE": page, "UPP_AIS_TP_CD": code, "CNP_CD": cnp, **variant})
                    batch = _lh_rows(raw)
                    rows.extend(batch)
                    if len(batch) < 100:
                        break
                if rows:
                    break
            for r in rows:
                title = str(r.get("PAN_NM") or "").strip()
                subtype = str(r.get("AIS_TP_CD_NM") or "").strip()
                if not title or any(w in title + subtype for w in LH_SKIP_WORDS):
                    continue
                status = str(r.get("PAN_SS") or "")
                if any(w in status for w in ("마감", "당첨자", "결과")):
                    continue
                region_name = str(r.get("CNP_CD_NM") or sido)
                if sido_of(region_name) not in CAPITAL:
                    continue
                pan_id = str(r.get("PAN_ID") or "").strip()
                if not pan_id:
                    continue
                n = new_notice(
                    key=f"lh-{pan_id}",
                    source="LH",
                    kind="sale" if (kind == "sale" and "임대" not in subtype and "행복" not in subtype) else "rent",
                    category=subtype or ("LH 분양" if kind == "sale" else "LH 임대"),
                    name=title,
                    title=title,
                    provider="한국토지주택공사(LH)",
                    region=parse_region(f"{region_name}", sido),
                    url=str(r.get("DTL_URL") or ""),
                    status=status,
                    ids={k: str(r.get(k) or "") for k in ("PAN_ID", "SPL_INF_TP_CD", "CCR_CNNT_SYS_DS_CD", "UPP_AIS_TP_CD", "AIS_TP_CD")},
                )
                n["dates"]["announce"] = iso(r.get("PAN_NT_ST_DT") or r.get("PAN_DT"))
                n["dates"]["deadline"] = iso(r.get("CLSG_DT"))
                n["data_notes"].append("LH 목록 API는 일정·가격이 일부만 있어 공고문에서 보충")
                notices[n["key"]] = n
    return list(notices.values())


def enrich_lh(n: dict[str, Any]) -> None:
    """LH 상세 API(별도 활용신청)로 접수기간·주소·세대수·공고문 파일을 채운다."""
    params = {k: v for k, v in n.get("ids", {}).items() if v}
    if not params.get("PAN_ID"):
        return
    blocks = _lh_blocks(_lh_get(LH_DETAIL, params))
    sched = blocks.get("dsSplScdl", [])
    starts = sorted(x for x in (iso(r.get("SBSC_ACP_ST_DT") or r.get("ACP_ST_DT")) for r in sched) if x)
    ends = sorted(x for x in (iso(r.get("SBSC_ACP_CLSG_DT") or r.get("ACP_ED_DT")) for r in sched) if x)
    if starts or ends:
        n["dates"]["receipt"] = [starts[0] if starts else None, ends[-1] if ends else None]
        n["dates"].pop("deadline", None)

    def first(block: str, *keys: str) -> str | None:
        for row in blocks.get(block, []):
            for k in keys:
                v = str(row.get(k) or "").strip()
                if v:
                    return v
        return None

    n["dates"]["winner"] = iso(first("dsSplScdl", "PZWR_ANC_DT")) or n["dates"].get("winner")
    cs, ce = first("dsSplScdl", "CTRT_ST_DT"), first("dsSplScdl", "CTRT_ED_DT")
    if cs or ce:
        n["dates"]["contract"] = [iso(cs), iso(ce or cs)]
    docs = first("dsSplScdl", "PPR_SBM_OPE_ANC_DT")
    if docs:
        n["dates"]["docs"] = iso(docs)
    mv = first("dsSbd", "MVIN_XPC_YM", "MVN_XPC_YM")
    if mv:
        n["dates"]["move_in"] = parse_ym(mv)
    addr = first("dsSbd", "LGDN_ADR", "LCT_ARA_ADR")
    if addr:
        dtl = first("dsSbd", "LGDN_DTL_ADR", "LCT_ARA_DTL_ADR") or ""
        n["region"] = parse_region(f"{addr} {dtl}".strip(), n["region"].get("sido"))
    hh = to_int(first("dsSbd", "HSH_CNT", "SUM_TOT_HSH_CNT"))
    if hh:
        n["supply_total"] = hh
    sbd_name = first("dsSbd", "SBD_LGO_NM", "BZDT_NM")
    if sbd_name and len(sbd_name) < 40:
        n["name"] = sbd_name
    tel = first("dsCtrtPlc", "SIL_OFC_TLNO", "CTRT_PLC_TLNO")
    if tel:
        n["phone"] = tel
    for r in blocks.get("dsAhflInfo", []):
        url = str(r.get("AHFL_URL") or "")
        kind = str(r.get("SL_PAN_AHFL_DS_CD_NM") or "")
        name = str(r.get("CMN_AHFL_NM") or "")
        if url and kind.startswith("공고문") and (name.lower().endswith(".pdf") or "PDF" in kind.upper()):
            n["doc_urls"].append(url)


# ======================================================================
# 마이홈 공공주택 모집공고 (국토교통부)
# ======================================================================

def _myhome_rows(body: Any) -> tuple[list[dict[str, Any]], int | None]:
    if not isinstance(body, dict):
        return [], None
    resp = body.get("response", body)
    head = resp.get("header", {}) if isinstance(resp, dict) else {}
    code = str(head.get("resultCode", "00"))
    if code not in ("00", "000", "0", "INFO-000"):
        raise SourceError(f"마이홈: {explain_api_error(str(head.get('resultMsg')))}")
    b = resp.get("body", resp) if isinstance(resp, dict) else {}
    items = b.get("item") if isinstance(b, dict) else None
    if items is None and isinstance(b, dict):
        items = b.get("items")
        if isinstance(items, dict):
            items = items.get("item")
    if isinstance(items, dict):
        items = [items]
    total = b.get("totalCount") if isinstance(b, dict) else None
    return list(items or []), to_int(total)


def collect_myhome(lookback_months: int = 3) -> list[dict[str, Any]]:
    key = data_go_kr_key()
    if not key:
        raise SourceError("DATA_GO_KR_KEY 없음")
    today = today_kst()
    begin = (today.replace(day=1) - timedelta(days=31 * lookback_months)).strftime("%Y%m")
    end = (today + timedelta(days=62)).strftime("%Y%m")
    out: dict[str, dict[str, Any]] = {}
    for op, kind in (("rsdtRcritNtcList", "rent"), ("ltRsdtRcritNtcList", "sale")):
        for sido, brtc in BRTC.items():
            for page in range(1, 11):
                resp = http_get(f"{MYHOME}/{op}", {
                    "serviceKey": key, "pageNo": page, "numOfRows": 100, "brtcCode": brtc,
                    "yearMtBegin": begin, "yearMtEnd": end, "_type": "json",
                })
                if resp.status_code != 200 or resp.text.lstrip().startswith("<"):
                    raise SourceError(f"마이홈: {explain_api_error(hide_key(resp.text))} (HTTP {resp.status_code})")
                try:
                    rows, total = _myhome_rows(resp.json())
                except ValueError:
                    raise SourceError(f"마이홈: JSON 아님 {hide_key(resp.text)[:120]}") from None
                for r in rows:
                    pid = str(r.get("pblancId") or "").strip()
                    if not pid:
                        continue
                    hsn = str(r.get("houseSn") or "").strip()
                    k = f"myhome-{pid}-{hsn}" if hsn else f"myhome-{pid}"
                    addr = r.get("fullAdres") or " ".join(str(x) for x in (r.get("brtcNm"), r.get("signguNm")) if x)
                    sido_name = sido_of(r.get("brtcNm")) or sido
                    rent_m = won_to_manwon(r.get("rentGtn"))
                    monthly = won_to_manwon(r.get("mtRntchrg"))
                    if k in out:
                        if rent_m and not any(x["deposit"] == rent_m and x.get("monthly") == monthly for x in out[k]["rents"]):
                            out[k]["rents"].append({"type": "", "deposit": rent_m, "monthly": monthly})
                        continue
                    name = str(r.get("hsmpNm") or r.get("pblancNm") or "").strip()
                    n = new_notice(
                        key=k,
                        source="마이홈",
                        kind=kind,
                        category=str(r.get("suplyTyNm") or ("공공분양" if kind == "sale" else "공공임대")).strip(),
                        name=name,
                        title=str(r.get("pblancNm") or name).strip(),
                        provider=str(r.get("suplyInsttNm") or "").strip(),
                        region=parse_region(str(addr), sido_name),
                        supply_total=to_int(r.get("sumSuplyCo") or r.get("suplyHoCo")),
                        total_households=to_int(r.get("totHshldCo")),
                        url=str(r.get("pcUrl") or r.get("url") or r.get("mobileUrl") or ""),
                        status=str(r.get("sttusNm") or ""),
                        ids={"pblancId": pid, "houseSn": hsn, "before": str(r.get("beforePblancId") or "")},
                    )
                    n["dates"]["announce"] = iso(r.get("rcritPblancDe"))
                    n["dates"]["receipt"] = _pair(r.get("beginDe"), r.get("endDe"))
                    n["dates"]["winner"] = iso(r.get("przwnerPresnatnDe"))
                    if rent_m:
                        n["rents"].append({"type": "", "deposit": rent_m, "monthly": monthly})
                    out[k] = n
                if not rows or len(rows) < 100 or (total and page * 100 >= total):
                    break
    # 정정공고가 있으면 이전 공고는 뺀다
    replaced = {f"myhome-{n['ids']['before']}" for n in out.values() if n["ids"].get("before")}
    return [n for k, n in out.items() if not any(k.startswith(r) for r in replaced)]


# ======================================================================
# 서울 SH (웹 수집, 키 필요 없음)
# ======================================================================

SEOUL_LISTS = [
    ("/site/main/sh/publicLease/list", "rent"),
    ("/site/main/sh/publicSale/01/list", "sale"),
]
SH_BOARDS = [
    ("/app/lay2/program/S1T294C297/www/brd/m_247", "2", "rent"),
    ("/app/lay2/program/S1T294C296/www/brd/m_244", "1", "sale"),
]
SH_SKIP = re.compile(r"결과|당첨자|발표|계약\s*안내|서류|명단|순위|정정\s*안내|취소|연기|예비입주자\s*발표|동호|입주\s*안내|선정")


def _table_rows(html: str) -> list[dict[str, Any]]:
    """HTML 표를 머리글 이름으로 읽는다. 링크(href)도 함께."""
    tables = re.findall(r"<table\b.*?</table>", html, flags=re.S | re.I)
    out: list[dict[str, Any]] = []
    for t in tables:
        heads = [strip_tags(h) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", t, flags=re.S | re.I)]
        body = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", t, flags=re.S | re.I)
        if not heads or not body:
            continue
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body.group(1), flags=re.S | re.I):
            cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, flags=re.S | re.I)
            if not cells:
                continue
            row = {heads[i] if i < len(heads) else f"col{i}": strip_tags(c) for i, c in enumerate(cells)}
            row["_links"] = re.findall(r"href=[\"']([^\"']+)[\"']", tr, flags=re.I)
            row["_onclick"] = " ".join(re.findall(r"onclick=[\"']([^\"']+)[\"']", tr, flags=re.I))
            out.append(row)
    return out


def _pick(row: dict[str, Any], *names: str) -> str:
    for k, v in row.items():
        if not isinstance(v, str):
            continue
        if any(n in k for n in names):
            return v.strip()
    return ""


def collect_seoul(lookback_days: int = 45) -> list[dict[str, Any]]:
    """서울주거포털 'SH 공공임대/공공분양' 목록에서 모집중 공고를 가져온다. 안 되면 SH 게시판을 직접 읽는다."""
    today = today_kst()
    since = today - timedelta(days=lookback_days)
    found: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    for path, kind in SEOUL_LISTS:
        for cp in (1, 2):
            try:
                resp = http_get(f"{SEOUL_HOUSING}{path}", {"cp": cp})
            except SourceError as exc:
                errors.append(str(exc))
                break
            if resp.status_code != 200:
                errors.append(f"서울주거포털 HTTP {resp.status_code}")
                break
            rows = _table_rows(resp.text)
            if not rows:
                errors.append("서울주거포털 표를 찾지 못함")
                break
            old = 0
            for row in rows:
                title = _pick(row, "공고명", "제목")
                posted = parse_date(_pick(row, "게시일", "공고일", "등록일"))
                status = _pick(row, "상태")
                if not title:
                    continue
                if posted and posted < since:
                    old += 1
                    continue
                if "마감" in status or SH_SKIP.search(title):
                    continue
                links = [l.replace("&amp;", "&") for l in row["_links"]]
                sh_link = next((l for l in links if "i-sh.co.kr" in l), "")
                portal = next((l for l in links if "seq=" in l and "i-sh.co.kr" not in l), "")
                link = sh_link or (urljoin(f"{SEOUL_HOUSING}{path}", portal) if portal else "")
                seq = re.search(r"seq=(\d+)", sh_link or portal)
                key = f"sh-{seq.group(1)}" if sh_link and seq else f"sh-p{seq.group(1) if seq else abs(hash(title)) % 10**8}"
                n = new_notice(
                    key=key, source="SH", kind=kind,
                    category=_pick(row, "청약유형", "유형") or ("SH 공공분양" if kind == "sale" else "SH 공공임대"),
                    name=title, title=title, provider="서울주택도시개발공사(SH)",
                    region={"sido": "서울", "sigungu": None, "dong": None, "address": "", "lawd": []},
                    url=link, status=status,
                )
                n["dates"]["announce"] = iso(posted)
                win = parse_date(_pick(row, "발표일"))
                if win:
                    n["dates"]["winner"] = win.isoformat()
                n["data_notes"].append("서울주거포털 목록 → 공고 상세·첨부에서 일정·금액을 읽음")
                found[key] = n
            if old >= max(3, len(rows) // 2):
                break

    if not found:
        # 예비: SH 게시판 직접 (제목·등록일만 있음)
        for path, multi, kind in SH_BOARDS:
            try:
                resp = http_get(f"{SH_BASE}{path}/list.do", {"multi_itm_seq": multi, "page": 1})
            except SourceError as exc:
                errors.append(str(exc))
                continue
            for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", resp.text, flags=re.S | re.I):
                seq = re.search(r"getDetailView\(\s*['\"]?(\d+)", tr)
                if not seq:
                    continue
                cells = [strip_tags(c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
                if len(cells) < 4:
                    continue
                title = re.sub(r"^NEW\s*", "", cells[1]).strip()
                posted = parse_date(cells[3])
                if not title or (posted and posted < since) or SH_SKIP.search(title) or "모집" not in title:
                    continue
                key = f"sh-{seq.group(1)}"
                n = new_notice(
                    key=key, source="SH", kind=kind,
                    category="SH 공공분양" if kind == "sale" else _guess_rent_type(title),
                    name=title, title=title, provider="서울주택도시개발공사(SH)",
                    region={"sido": "서울", "sigungu": None, "dong": None, "address": "", "lawd": []},
                    url=f"{SH_BASE}{path}/view.do?multi_itm_seq={multi}&seq={seq.group(1)}",
                )
                n["dates"]["announce"] = iso(posted)
                found[key] = n
    if not found and errors:
        raise SourceError("서울 SH 수집 실패: " + " / ".join(errors[:3]))
    return list(found.values())


def _guess_rent_type(title: str) -> str:
    for word in ("장기전세", "미리내집", "행복주택", "국민임대", "영구임대", "매입임대", "전세임대", "청년안심", "공공임대"):
        if word in title:
            return word
    return "SH 공공임대"


def sh_detail(n: dict[str, Any]) -> str:
    """SH 공고 상세 본문 글자를 돌려주고, 첨부 공고문 PDF 주소를 n['doc_urls']에 넣는다.

    SH 게시판 첨부는 페이지 안 downList(JSON)에 있고, 실제 파일은
    /main/com/file/innoFD.do?brdId=..&seq=..&fileSeq=..&fileTp=.. 로 내려받는다.
    """
    import json as _json

    if not n.get("url"):
        return ""
    resp = http_get(n["url"])
    html = resp.text
    if "i-sh.co.kr" not in n["url"]:
        inner = re.search(r'href="(https?://www\.i-sh\.co\.kr/[^"]+seq=\d+[^"]*)"', html)
        if inner:
            n["url"] = inner.group(1).replace("&amp;", "&")
            html = http_get(n["url"]).text
    body = ""
    i = html.find('id="hwpEditorBoardContent"')
    if i >= 0:
        chunk = html[i:i + 150000]
        cut = chunk.find("이전글")
        body = strip_tags("<div " + (chunk[:cut] if cut > 0 else chunk[:20000]))
    files: list[dict[str, Any]] = []
    m = re.search(r"downList\s*=\s*(\[.*?\])\s*;", html, flags=re.S)
    if m:
        try:
            files = [f for f in _json.loads(m.group(1)) if isinstance(f, dict)]
        except ValueError:
            files = []

    def score(f: dict[str, Any]) -> int:
        name = str(f.get("oriFileNm") or "")
        s_ = 0
        if name.lower().endswith(".pdf"):
            s_ += 10
        if "공고" in name:
            s_ += 5
        if any(w in name for w in ("동의서", "위임장", "확인서", "신청서", "서식", "양식")):
            s_ -= 8
        return s_

    for f in sorted(files, key=score, reverse=True):
        name = str(f.get("oriFileNm") or "")
        if not name.lower().endswith(".pdf") or score(f) < 10:
            continue
        url = (f"{SH_BASE}/main/com/file/innoFD.do?brdId={f.get('brdId')}&seq={f.get('seq')}"
               f"&fileSeq={f.get('fileSeq')}&fileTp={f.get('fileTp') or 'A'}")
        if url not in n["doc_urls"]:
            n["doc_urls"].append(url)
    return body


# ======================================================================
# 한 번에 모으기
# ======================================================================

def collect_all(log: Callable[[str], None] = print) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """(수도권 활성 공고, 전국 청약홈 공고[발표일 비교용], 경로별 상태)"""
    status: dict[str, str] = {}
    notices: list[dict[str, Any]] = []
    nationwide: list[dict[str, Any]] = []

    def run(name: str, fn: Callable[[], Any]) -> Any:
        try:
            result = fn()
            count = len(result[0]) if isinstance(result, tuple) else len(result)
            status[name] = f"OK {count}건"
            log(f"  - {name}: {count}건")
            return result
        except SourceError as exc:
            status[name] = f"건너뜀: {exc}"
            log(f"  - {name}: 건너뜀 ({exc})")
        except Exception as exc:  # 예상 못한 형식 등
            status[name] = f"오류: {hide_key(str(exc))[:160]}"
            log(f"  - {name}: 오류 ({hide_key(str(exc))[:160]})")
        return None

    res = run("청약홈", collect_applyhome)
    if res:
        notices.extend(res[0])
        nationwide = res[1]
    for name, fn in (("마이홈", collect_myhome), ("LH", collect_lh), ("서울 SH", collect_seoul)):
        r = run(name, fn)
        if r:
            notices.extend(r)

    today = today_kst()
    active = [n for n in notices if n["region"].get("sido") in CAPITAL and is_active(n, today)]
    return dedupe(active), nationwide, status


def _norm_title(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]|입주자\s*모집\s*공고|모집공고|공고|정정|수정|\s+", "", t or "")
    return t[:30]


def dedupe(notices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """같은 공고가 여러 경로로 들어오면 정보가 많은 쪽을 남기고 링크는 합친다."""
    priority = {"청약홈": 0, "마이홈": 1, "SH": 2, "LH": 3}
    groups: dict[str, dict[str, Any]] = {}
    for n in sorted(notices, key=lambda x: priority.get(x["source"], 9)):
        k = _norm_title(n.get("title") or n.get("name"))
        if k in groups:
            keep = groups[k]
            if n.get("url") and n["url"] != keep.get("url"):
                keep.setdefault("alt_urls", []).append(n["url"])
            if not keep.get("rents") and n.get("rents"):
                keep["rents"] = n["rents"]
            continue
        groups[k] = n
    return list(groups.values())
