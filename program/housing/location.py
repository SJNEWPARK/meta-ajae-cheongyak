"""입지 정보: 가장 가까운 지하철역·초등학교·대형마트·병원 (직선거리).

1순위: 카카오 로컬 API (KAKAO_REST_API_KEY, 무료) — 주소·단지명 검색이 정확함
2순위: 오픈스트리트맵 (키 없음) — 주소 찾기가 덜 정확해서 동 단위로만 찾으면 '대략'으로 표시
"""

from __future__ import annotations

import math
import os
import re
import time
from typing import Any

from .common import SourceError, clean_address, http_get, session

KAKAO = "https://dapi.kakao.com/v2/local"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
WALK_M_PER_MIN = 67  # 성인 보행 속도 약 4km/h
OSM_UA = "MetaAjaeCardNews/1.0 (+https://github.com/SJNEWPARK/meta-ajae-media)"


def _kakao_key() -> str:
    k = (os.getenv("KAKAO_REST_API_KEY") or "").strip()
    return "" if "여기에_" in k else k


def _dist(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return int(2 * r * math.asin(math.sqrt(a)))


def walk_min(meters: int | None) -> int | None:
    return max(1, round(meters / WALK_M_PER_MIN)) if meters else None


# ---------------------------------------------------------------- 카카오

def _kakao(path: str, params: dict[str, Any]) -> dict[str, Any]:
    resp = http_get(f"{KAKAO}/{path}", params, headers={"Authorization": f"KakaoAK {_kakao_key()}"}, timeout=15)
    if resp.status_code != 200:
        raise SourceError(f"카카오 로컬 API HTTP {resp.status_code}: {resp.text[:120]}")
    return resp.json()


def _kakao_geocode(address: str, name: str) -> tuple[float, float, str, str] | None:
    addr = clean_address(address)
    if addr:
        docs = _kakao("search/address.json", {"query": addr}).get("documents") or []
        if docs:
            d = docs[0]
            dong = ((d.get("address") or {}).get("region_3depth_name")) or ""
            return float(d["y"]), float(d["x"]), "주소", dong
    for q in (name, f"{addr.split(' ')[1] if len(addr.split()) > 1 else ''} {name}".strip()):
        if not q:
            continue
        docs = _kakao("search/keyword.json", {"query": q}).get("documents") or []
        apt = [d for d in docs if "아파트" in (d.get("category_name") or "") or "주거" in (d.get("category_name") or "")]
        d = (apt or docs or [None])[0]
        if d:
            dong = (d.get("address_name") or "").split(" ")[2:3]
            return float(d["y"]), float(d["x"]), "단지명", dong[0] if dong else ""
    return None


def _kakao_nearest(lat: float, lon: float, *, code: str | None = None, query: str | None = None,
                   name_filter: str | None = None, radius: int = 2000) -> dict[str, Any] | None:
    params = {"x": lon, "y": lat, "radius": radius, "sort": "distance"}
    if query:
        params["query"] = query
        if code:
            params["category_group_code"] = code
        docs = _kakao("search/keyword.json", params).get("documents") or []
    else:
        params["category_group_code"] = code
        docs = _kakao("search/category.json", params).get("documents") or []
    for d in docs:
        nm = d.get("place_name") or ""
        if name_filter and not re.search(name_filter, nm):
            continue
        dist = int(d.get("distance") or _dist(lat, lon, float(d["y"]), float(d["x"])))
        return {"name": nm, "m": dist}
    return None


def _via_kakao(address: str, name: str) -> dict[str, Any] | None:
    geo = _kakao_geocode(address, name)
    if not geo:
        return None
    lat, lon, how, dong = geo
    station = _kakao_nearest(lat, lon, code="SW8", radius=3000)
    if station:
        first = next((t for t in station["name"].split() if t.endswith("역")), None)
        station["name"] = first or re.sub(r"\s*\d+호선$", "", station["name"]).strip()
    return {
        "provider": "카카오맵",
        "precise": True,
        "geocode": how,
        "dong": dong,
        "lat": lat, "lon": lon,
        "station": station,
        "school": _kakao_nearest(lat, lon, code="SC4", query="초등학교", name_filter=r"초등학교$", radius=2000),
        "mart": _kakao_nearest(lat, lon, code="MT1", radius=3000),
        "hospital": _kakao_nearest(lat, lon, code="HP8", query="병원", name_filter=r"(대학교|대학|종합|의료원|병원)$", radius=5000),
    }


# ---------------------------------------------------------------- 오픈스트리트맵

def _osm_geocode(address: str, name: str) -> tuple[float, float, bool] | None:
    addr = clean_address(address)
    tries = []
    if addr:
        tries.append((addr, True))
        parts = addr.split()
        if len(parts) >= 3:
            tries.append((" ".join(parts[:3]), False))
    for q, precise in tries:
        resp = http_get(NOMINATIM, {"q": q, "format": "json", "countrycodes": "kr", "limit": 1},
                        headers={"User-Agent": OSM_UA}, timeout=20)
        time.sleep(1.1)  # Nominatim 이용 규칙: 초당 1회
        if resp.status_code == 200 and resp.json():
            d = resp.json()[0]
            return float(d["lat"]), float(d["lon"]), precise
    return None


def _via_osm(address: str, name: str) -> dict[str, Any] | None:
    geo = _osm_geocode(address, name)
    if not geo:
        return None
    lat, lon, precise = geo
    q = f"""[out:json][timeout:25];
(
  node(around:2500,{lat},{lon})[railway=station][station=subway];
  node(around:2500,{lat},{lon})[railway=station][subway=yes];
  nwr(around:2000,{lat},{lon})[amenity=school][name~"초등학교$"];
  nwr(around:3000,{lat},{lon})[shop~"^(supermarket|department_store|mall)$"][name~"이마트|홈플러스|롯데마트|코스트코|트레이더스|백화점|하나로마트"];
  nwr(around:5000,{lat},{lon})[amenity=hospital][name~"병원$|의료원$"];
);
out center tags;"""
    resp = None
    for attempt in range(2):
        for endpoint in OVERPASS_MIRRORS:
            try:
                r = session().post(endpoint, data={"data": q}, timeout=45, headers={"User-Agent": OSM_UA})
            except Exception:
                continue
            if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
                try:
                    has = bool(r.json().get("elements"))
                except ValueError:
                    has = False
                if has:  # 일부 미러는 한국 자료가 없어 빈 결과를 줌 → 다음 서버로
                    resp = r
                    break
        if resp is not None:
            break
        time.sleep(8)
    if resp is None:
        raise SourceError("OSM(Overpass) 응답 없음")
    best: dict[str, dict[str, Any]] = {}
    for el in resp.json().get("elements", []):
        tags = el.get("tags") or {}
        nm = tags.get("name:ko") or tags.get("name") or ""
        la = el.get("lat") or (el.get("center") or {}).get("lat")
        lo = el.get("lon") or (el.get("center") or {}).get("lon")
        if not nm or la is None:
            continue
        if tags.get("railway") == "station":
            kind = "station"
        elif tags.get("amenity") == "school":
            kind = "school"
        elif tags.get("amenity") == "hospital":
            kind = "hospital"
        else:
            kind = "mart"
        d = _dist(lat, lon, float(la), float(lo))
        if kind not in best or d < best[kind]["m"]:
            best[kind] = {"name": re.sub(r"역?$", "역", nm) if kind == "station" else nm, "m": d}
    return {"provider": "OpenStreetMap", "precise": precise, "lat": lat, "lon": lon, **{k: best.get(k) for k in ("station", "school", "mart", "hospital")}}


def lookup(n: dict[str, Any]) -> dict[str, Any] | None:
    address = (n.get("region") or {}).get("address") or ""
    name = n.get("name") or ""
    if not address and not name:
        return None
    errors = []
    if _kakao_key():
        try:
            res = _via_kakao(address, name)
            if res:
                return res
        except SourceError as exc:
            errors.append(str(exc))
    if os.getenv("HOUSING_OSM", "1").strip() not in ("0", "false", "no"):
        try:
            return _via_osm(address, name)
        except (SourceError, ValueError, KeyError) as exc:
            errors.append(str(exc))
    return {"error": " / ".join(errors)} if errors else None
