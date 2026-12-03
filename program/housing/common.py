"""청약 카드 공통 도구: 설정 읽기, 공공데이터 API 호출, 날짜·주소 정리."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, unquote

import requests

KST = timezone(timedelta(hours=9))
CONFIG_DIR = Path(__file__).resolve().parent / "config"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
CAPITAL = ("서울", "경기", "인천")
WEEKDAYS = "월화수목금토일"


class SourceError(RuntimeError):
    """한 수집 경로가 실패했을 때 (키 없음·미신청·접속 실패). 다른 경로는 계속 진행한다."""


# ---------------------------------------------------------------- 설정

@lru_cache(maxsize=None)
def load_config(name: str) -> dict[str, Any]:
    return json.loads((CONFIG_DIR / f"{name}.json").read_text(encoding="utf-8"))


def rules() -> dict[str, Any]:
    return load_config("rules")


def today_kst() -> date:
    return datetime.now(KST).date()


# ---------------------------------------------------------------- API 키·호출

def data_go_kr_key() -> str:
    """공공데이터포털 인증키 (계정당 하나, 모든 API 공용). 인코딩 키를 넣어도 풀어서 쓴다."""
    raw = (os.getenv("DATA_GO_KR_KEY") or os.getenv("DATA_GO_KR_API_KEY") or os.getenv("PUBLIC_DATA_KEY") or "").strip()
    if not raw or "여기에_" in raw:
        return ""
    return unquote(raw) if "%" in raw else raw


def hide_key(text: str, key: str | None = None) -> str:
    key = key if key is not None else data_go_kr_key()
    if not key:
        return text
    for form in {key, quote(key, safe=""), quote_plus(key)}:
        text = text.replace(form, "<KEY>")
    return text


_SESSION: requests.Session | None = None


def session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
        _SESSION = s
    return _SESSION


def http_get(url: str, params: dict[str, Any] | None = None, *, timeout: int = 25, tries: int = 3, **kw) -> requests.Response:
    """재시도가 있는 GET. 실패하면 SourceError (키는 메시지에서 가린다)."""
    last = ""
    for attempt in range(tries):
        try:
            resp = session().get(url, params=params, timeout=timeout, **kw)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(2 + attempt * 3)
                continue
            return resp
        except requests.RequestException as exc:
            last = str(exc)
            if attempt < tries - 1:
                time.sleep(2 + attempt * 3)
    raise SourceError(hide_key(f"접속 실패: {url.split('?')[0]} ({last[:150]})"))


def explain_api_error(text: str) -> str:
    """공공데이터포털의 흔한 오류를 사람이 읽을 수 있게."""
    t = text or ""
    if "SERVICE_KEY_IS_NOT_REGISTERED" in t or "등록되지 않은" in t or "SERVICE KEY IS NOT REGISTERED" in t:
        return "이 API는 아직 '활용신청'이 안 됐거나 승인 대기 중입니다 (공공데이터포털 → 마이페이지 확인)"
    if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in t or "EXCEEDS" in t:
        return "오늘 호출 한도를 넘었습니다 (내일 다시 시도)"
    if "SERVICE_KEY_IS_NULL" in t or "SERVICE KEY IS NULL" in t:
        return "API 키가 비어 있습니다"
    if "Unauthorized" in t or "인증" in t:
        return "API 키가 맞지 않습니다 (Decoding 키를 넣었는지 확인)"
    return t.strip()[:200]


# ---------------------------------------------------------------- 날짜

_DATE_RE = re.compile(r"(20\d{2})[.\-/년\s]*(\d{1,2})[.\-/월\s]*(\d{1,2})")


def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            return None
    m = _DATE_RE.search(text)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def iso(value: Any) -> str | None:
    d = parse_date(value)
    return d.isoformat() if d else None


def parse_ym(value: Any) -> str | None:
    """입주예정월 '202903' / '2029.03' / '2029-03' → '2029-03'"""
    if not value:
        return None
    text = re.sub(r"[^0-9]", "", str(value))
    if len(text) >= 6:
        y, m = int(text[:4]), int(text[4:6])
        if 2000 < y < 2100 and 1 <= m <= 12:
            return f"{y:04d}-{m:02d}"
    return None


def md(value: Any, weekday: bool = True) -> str:
    """'2026-12-08' → '12.8(화)'"""
    d = parse_date(value)
    if not d:
        return ""
    s = f"{d.month}.{d.day}"
    return f"{s}({WEEKDAYS[d.weekday()]})" if weekday else s


def ymd_short(value: Any) -> str:
    d = parse_date(value)
    return f"{d.year % 100:02d}.{d.month}.{d.day}" if d else ""


def ym_text(value: str | None) -> str:
    if not value:
        return ""
    y, m = value.split("-")[:2]
    return f"{int(y)}년 {int(m)}월"


# ---------------------------------------------------------------- 금액

def money(manwon: float | int | None, digits: int = 1) -> str:
    """만원 → '12.4억' / '8,500만'"""
    if manwon is None:
        return "-"
    v = float(manwon)
    if abs(v) >= 10000:
        eok = v / 10000
        text = f"{eok:.{digits}f}".rstrip("0").rstrip(".")
        return f"{text}억"
    return f"{int(round(v)):,}만"


def won_to_manwon(won: Any) -> float | None:
    try:
        v = float(str(won).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return v / 10000 if v else None


def to_int(value: Any) -> int | None:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return None


def to_float(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 주소·지역

_SIDO_ALIASES = {
    "서울특별시": "서울", "서울시": "서울", "서울": "서울",
    "경기도": "경기", "경기": "경기",
    "인천광역시": "인천", "인천시": "인천", "인천": "인천",
}


def sido_of(text: str | None) -> str | None:
    if not text:
        return None
    t = str(text).strip()
    for alias, sido in _SIDO_ALIASES.items():
        if t.startswith(alias):
            return sido
    for sido in CAPITAL:
        if sido in t[:6]:
            return sido
    return None


def clean_address(addr: str | None) -> str:
    """'서울특별시 강남구 개포동 189 일원 (개포주공5단지)' → '서울특별시 강남구 개포동 189'"""
    if not addr:
        return ""
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", str(addr))
    t = re.split(r"\s(?:일원|일대|외\s*\d|번지\s*일원)", t)[0]
    t = re.sub(r"\s+", " ", t).strip(" ,")
    return t


def parse_region(address: str | None, hint_sido: str | None = None) -> dict[str, Any]:
    """주소에서 시도·시군구·읍면동과 실거래가 지역코드를 뽑는다."""
    addr = clean_address(address)
    tokens = [re.sub(r"특례시$", "시", t) for t in addr.split()]
    sido = sido_of(addr) or sido_of(hint_sido)
    out: dict[str, Any] = {"sido": sido, "sigungu": None, "dong": None, "address": addr, "lawd": []}
    if not sido or not tokens:
        return out
    table = load_config("regions").get(sido, {})
    rest = tokens[1:] if sido_of(tokens[0]) else tokens
    sigungu = None
    if rest:
        first = rest[0]
        second = rest[1] if len(rest) > 1 else ""
        if second.endswith("구") and f"{first} {second}" in table:
            sigungu = f"{first} {second}"
            rest = rest[2:]
        elif first in table:
            sigungu = first
            rest = rest[1:]
        elif first.endswith(("시", "군", "구")):
            sigungu = first
            rest = rest[1:]
    for tok in rest:
        if re.fullmatch(r"[가-힣0-9]+(?:동|읍|면|가)", tok) and not re.search(r"(로|길)\d*$", tok):
            out["dong"] = tok
            break
    # 구가 빠진 주소(예: 화성특례시 반송동) → 동 이름으로 구 찾기
    gu_map = load_config("regions").get("_동_구_매핑", {}).get(sigungu or "", {})
    if gu_map and out["dong"]:
        for gu, dongs in gu_map.items():
            if out["dong"] in dongs:
                sigungu = f"{sigungu} {gu}"
                break
    out["sigungu"] = sigungu
    codes = table.get(sigungu or "", [])
    if not codes and sigungu:  # '수원시'처럼 구 없이 시만 있으면 그 시의 모든 구
        codes = [c for k, v in table.items() if k.startswith(sigungu + " ") for c in ([v] if isinstance(v, str) else v)]
    out["lawd"] = list(dict.fromkeys([codes] if isinstance(codes, str) else list(codes)))
    return out


def area_label(sido: str | None, sigungu: str | None) -> str:
    return " ".join(x for x in (sido, sigungu) if x)


def in_area_list(area_table: dict[str, Any], sido: str | None, sigungu: str | None) -> bool:
    """rules.json 지역 목록에 들어 있는지. '수원시'처럼 시 이름만 있어도 그 시의 구는 포함."""
    if not sido:
        return False
    entry = area_table.get(sido)
    if isinstance(entry, dict):
        entry = entry.get("areas", [])
    entry = entry or []
    if "*" in entry:
        return True
    if not sigungu:
        return False
    city = sigungu.split()[0]
    return sigungu in entry or city in entry


def safe_key(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]+", "_", text).strip("_")[:80]


def strip_tags(html: str) -> str:
    text = re.sub(r"<!--.*?-->", " ", html or "", flags=re.S)
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</tr>|</li>|</h\d>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    import html as _html

    text = _html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"^\s*-->\s*", "", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()
