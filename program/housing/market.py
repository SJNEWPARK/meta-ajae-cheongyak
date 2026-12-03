"""주변 실거래가 비교 (국토교통부 아파트 매매·전월세 실거래가 API).

원칙
- 호가가 아니라 '신고된 계약'만 쓴다. 신고는 계약 후 최대 30일 늦게 올라온다.
- 해제(취소)된 거래는 뺀다.
- 비교 기준(지역·면적 범위·기간·건수)을 항상 함께 돌려준다 → 카드에 그대로 표시.
- '시세차익'이라는 말은 쓰지 않는다. '주변 거래가 대비 몇 % 낮음/높음'으로만 표현.
"""

from __future__ import annotations

import statistics
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any

from .common import SourceError, data_go_kr_key, explain_api_error, hide_key, http_get, to_float, to_int, today_kst

TRADE_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
RENT_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"

_CACHE: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
_DISABLED: dict[str, str] = {}


def _months(n: int, end: date | None = None) -> list[str]:
    end = end or today_kst()
    y, m = end.year, end.month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def _fetch(url: str, lawd: str, ym: str) -> list[dict[str, Any]]:
    ck = (url, lawd, ym)
    if ck in _CACHE:
        return _CACHE[ck]
    if url in _DISABLED:
        raise SourceError(_DISABLED[url])
    key = data_go_kr_key()
    if not key:
        raise SourceError("DATA_GO_KR_KEY 없음")
    rows: list[dict[str, Any]] = []
    for page in range(1, 6):
        resp = http_get(url, {"serviceKey": key, "LAWD_CD": lawd, "DEAL_YMD": ym, "pageNo": page, "numOfRows": 1000})
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError:
            raise SourceError(f"실거래가: {explain_api_error(hide_key(resp.text))}") from None
        code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()
        msg = (root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg") or "").strip()
        if code not in ("000", "00", "0"):
            err = f"실거래가: {explain_api_error(msg or code)}"
            if "활용신청" in err or "키" in err:
                _DISABLED[url] = err
            raise SourceError(err)
        items = root.findall(".//item")
        for it in items:
            rows.append({c.tag: (c.text or "").strip() for c in it})
        total = to_int(root.findtext(".//totalCount")) or 0
        if len(items) < 1000 or page * 1000 >= total:
            break
    _CACHE[ck] = rows
    return rows


def _gather(url: str, lawds: list[str], months: int) -> tuple[list[dict[str, Any]], list[str]]:
    rows, errors = [], []
    for lawd in lawds:
        for ym in _months(months):
            try:
                rows.extend(_fetch(url, lawd, ym))
            except SourceError as exc:
                errors.append(str(exc))
                if url in _DISABLED:
                    return rows, errors
    return rows, errors


def trades(lawds: list[str], months: int = 6) -> tuple[list[dict[str, Any]], list[str]]:
    raw, errors = _gather(TRADE_URL, lawds, months)
    out = []
    for r in raw:
        if (r.get("cdealType") or "").strip().upper() in ("O", "Y"):
            continue  # 해제된 거래
        price = to_float(r.get("dealAmount"))
        area = to_float(r.get("excluUseAr"))
        if not price or not area:
            continue
        out.append({
            "apt": r.get("aptNm", ""), "dong": r.get("umdNm", ""), "area": area, "price": price,
            "year": to_int(r.get("buildYear")), "ym": f"{r.get('dealYear')}.{r.get('dealMonth')}",
            "floor": to_int(r.get("floor")),
        })
    return out, errors


def jeonse(lawds: list[str], months: int = 4) -> tuple[list[dict[str, Any]], list[str]]:
    raw, errors = _gather(RENT_URL, lawds, months)
    out = []
    for r in raw:
        if (to_float(r.get("monthlyRent")) or 0) > 0:
            continue  # 월세 제외, 전세만
        dep = to_float(r.get("deposit"))
        area = to_float(r.get("excluUseAr"))
        if not dep or not area:
            continue
        out.append({"apt": r.get("aptNm", ""), "dong": r.get("umdNm", ""), "area": area, "price": dep,
                    "year": to_int(r.get("buildYear"))})
    return out, errors


def _band(area: float) -> float:
    return max(4.0, area * 0.07)


def _stats(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not pool:
        return None
    prices = sorted(p["price"] for p in pool)
    return {
        "median": statistics.median(prices),
        "min": prices[0],
        "max": prices[-1],
        "n": len(prices),
    }


def _pick_pool(rows: list[dict[str, Any]], area: float, dong: str | None, min_n: int = 5) -> tuple[list[dict[str, Any]], str]:
    tol = _band(area)
    near = [r for r in rows if abs(r["area"] - area) <= tol]
    if dong:
        same = [r for r in near if r["dong"] == dong]
        if len(same) >= min_n:
            return same, "dong"
    return near, "sigungu"


def unit_groups(units: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    """59A·59B·84A… 를 면적대(정수)로 묶어 대표 주택형을 고른다 (세대수 많은 순, 84㎡ 우선)."""
    groups: dict[int, dict[str, Any]] = {}
    for u in units:
        if not u.get("area"):
            continue
        k = int(u["area"])
        g = groups.setdefault(k, {"area": u["area"], "label": f"{k}㎡", "types": [], "count": 0, "price": None})
        g["types"].append(u["type"])
        g["count"] += (u.get("general") or 0) + (u.get("special") or 0)
        if u.get("price"):
            g["price"] = max(g["price"] or 0, u["price"])
    ordered = sorted(groups.values(), key=lambda g: (0 if 80 <= g["area"] <= 86 else 1, -g["count"], g["area"]))
    picked = ordered[:limit]
    return sorted(picked, key=lambda g: g["area"])


def compare(notice: dict[str, Any], months: int = 6) -> dict[str, Any]:
    region = notice.get("region") or {}
    lawds = region.get("lawd") or []
    result: dict[str, Any] = {"ok": False, "items": [], "months": months, "errors": []}
    if not lawds:
        result["reason"] = "주소에서 시군구를 찾지 못해 실거래 비교를 못 했습니다"
        return result
    dong = region.get("dong")
    area_name = region.get("sigungu") or ""
    sale_rows, err1 = trades(lawds, months) if notice.get("kind") == "sale" else ([], [])
    rent_rows, err2 = jeonse(lawds, 4)
    result["errors"] = sorted(set(err1 + err2))[:3]
    this_year = today_kst().year

    groups = unit_groups(notice.get("units") or [])
    if notice.get("kind") == "rent" and not groups:
        for r in notice.get("rents") or []:
            if r.get("area"):
                groups.append({"area": r["area"], "label": f"{int(r['area'])}㎡", "price": r.get("deposit"), "count": 0, "types": []})
        groups = groups[:3]

    for g in groups:
        area = g["area"]
        tol = _band(area)
        item: dict[str, Any] = {"label": g["label"], "area": area, "price": g.get("price"), "count": g.get("count")}
        if sale_rows:
            pool, scope = _pick_pool(sale_rows, area, dong)
            st = _stats(pool)
            if st:
                newer = [p for p in pool if p.get("year") and p["year"] >= this_year - 10]
                if len(newer) >= 5:
                    # 새 아파트는 준공 10년 이내 거래와 비교하는 게 더 공정함
                    item["sale"] = {**_stats(newer), "scope": scope, "kind": "준공 10년 이내", "all": st}
                else:
                    item["sale"] = {**st, "scope": scope, "kind": "전체"}
        if rent_rows:
            pool, scope = _pick_pool(rent_rows, area, dong)
            st = _stats(pool)
            if st:
                item["jeonse"] = {**st, "scope": scope}
        base = (item.get("sale") or item.get("jeonse") or {}).get("median") if notice.get("kind") == "sale" else (item.get("jeonse") or {}).get("median")
        if base and g.get("price"):
            item["diff_pct"] = round((g["price"] - base) / base * 100)
            item["diff"] = g["price"] - base
        item["range"] = (round(area - tol), round(area + tol))
        result["items"].append(item)

    scope_word = {"dong": dong, "sigungu": area_name}
    if result["items"]:
        first = next((i for i in result["items"] if i.get("sale") or i.get("jeonse")), None)
        if first:
            st = first.get("sale") or first.get("jeonse")
            place = scope_word.get(st["scope"]) or area_name
            kind = "매매" if first.get("sale") else "전세"
            newer = " 준공 10년 이내" if (first.get("sale") or {}).get("kind") == "준공 10년 이내" else ""
            result["basis"] = (
                f"{region.get('sido', '')} {place}{newer} 아파트 {kind} 실거래, 같은 면적대(±7%), "
                f"최근 {months if kind == '매매' else 4}개월 신고분 중위값 · 국토교통부"
            ).strip()
            result["ok"] = True
    if not result["ok"] and not result.get("reason"):
        result["reason"] = result["errors"][0] if result["errors"] else "비슷한 면적의 최근 거래가 없습니다"
    return result
