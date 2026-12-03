"""입주자모집공고문을 내려받아 Gemini로 카드에 필요한 항목만 뽑는다.

API에 없는 것(납부 비율, 중도금 대출 조건, 전매·실거주·재당첨, 거주 요건, 소득·자산 기준,
총 세대수, 판상형/타워형, 임대 보증금 등)을 공고문 글자에서만 찾는다.
공고문에 없는 항목은 null 로 두게 하고, 숫자는 공고문 글자와 대조해 확인한다.
결과는 drafts/cache/ 에 저장해 다음 날 다시 부르지 않는다.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from .common import SourceError, data_go_kr_key, http_get, strip_tags

MAX_CHARS = 60000

SYSTEM_PROMPT = """너는 한국 아파트 '입주자모집공고문'에서 정보를 뽑는 꼼꼼한 사무원이다.
규칙:
1. <공고문>에 글자로 적힌 내용만 옮긴다. 추측·일반 상식·다른 단지 정보로 채우지 않는다.
2. 공고문에 없으면 반드시 null. 애매하면 null.
3. 날짜는 YYYY-MM-DD, 입주예정은 YYYY-MM. 금액은 '원' 단위 정수.
4. 퍼센트는 숫자만 (예: 10).
5. 문장 값은 25자 이내로 짧게, 공고문 표현을 살려서.
5-1. 임대 공고면 '임대조건'(보증금·월임대료) 표에서 주택형(면적)별로 최대 4개까지 rents에 넣는다.
     표 단위가 '천원'이면 1000을, '만원'이면 10000을 곱해 원으로 바꾸고, deposit_text에는 표의 숫자를 그대로 적는다.
6. JSON 하나만 출력한다.

출력 형식:
{
  "address": "공급 위치 주소 (없으면 null)",
  "total_households": 총 세대수(정수, 일반분양 아닌 단지 전체),
  "supply_count": 이번 공고 공급(모집) 세대수 합계(정수),
  "payment": {"contract_pct": 계약금%, "middle_pct": 중도금%, "balance_pct": 잔금%, "middle_count": 중도금 회차수},
  "middle_loan": {"group_loan": "알선|미알선|null", "interest": "이자후불제|무이자|자납|null", "note": "중도금 대출 관련 짧은 원문 요약"},
  "resale_limit": "전매제한 기간 (예: 3년, 없음)",
  "residence_duty": "실거주 의무 기간 (예: 없음, 3년)",
  "rewin_limit": "재당첨 제한 (예: 10년)",
  "residence_requirement": "청약 가능 거주지역·우선공급 기준 짧게",
  "who": "신청 자격 대상 짧게 (임대·무순위)",
  "income_asset": "소득·자산 기준 짧게 (예: 월평균소득 100% 이하·자산 3.45억)",
  "layout": {"bay": "4Bay 등", "type": "판상형/타워형/혼합", "note": null},
  "rents": [{"type": "59A", "area": 전용㎡, "deposit": 임대보증금(원), "monthly": 월임대료(원), "deposit_text": "공고문에 적힌 보증금 글자 그대로"}],
  "lease_term": "임대 기간 (예: 최장 20년)",
  "conversion": "보증금 전환 가능 여부 짧게",
  "schedule": {"announce": "모집공고일", "receipt_start": "접수 시작", "receipt_end": "접수 마감", "docs": "서류제출/서류심사 발표", "winner": "당첨자 발표", "contract_start": "계약 시작", "contract_end": "계약 끝", "move_in": "입주예정 YYYY-MM"},
  "highlights": ["공고문에 있는 눈에 띄는 사실 최대 3개, 20자 이내"]
}"""


def _cache_dir(root: Path) -> Path:
    d = root / "drafts" / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        parts = []
        for page in reader.pages[:40]:
            parts.append(page.extract_text() or "")
            if sum(len(p) for p in parts) > MAX_CHARS:
                break
        return "\n".join(parts)
    except Exception:
        return ""


def _download_text(url: str) -> str:
    resp = http_get(url, timeout=60)
    if resp.status_code != 200:
        return ""
    ctype = resp.headers.get("Content-Type", "").lower()
    if "pdf" in ctype or resp.content[:4] == b"%PDF":
        return _pdf_text(resp.content)
    if "html" in ctype or resp.text.lstrip().startswith("<"):
        return strip_tags(resp.text)
    return ""


def _applyhome_doc_urls(page_url: str) -> list[str]:
    resp = http_get(page_url, timeout=30)
    html = resp.text
    urls = []
    for href, label in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, flags=re.S | re.I):
        text = strip_tags(label)
        if "모집공고" in text or "공고문" in text:
            if href.lower().startswith("javascript") or href == "#":
                continue
            urls.append(urljoin("https://www.applyhome.co.kr", href.replace("&amp;", "&")))
    for m in re.finditer(r"(/ai/aia/getAtchmnfl\.do\?[^\"'\s<>]+)", html):
        urls.append("https://www.applyhome.co.kr" + m.group(1).replace("&amp;", "&"))
    return list(dict.fromkeys(urls))


def fetch_text(n: dict[str, Any]) -> tuple[str, str]:
    """(공고문 글자, 출처 URL). 못 찾으면 ('', '')"""
    src = n.get("source")
    try:
        if src == "청약홈" and n.get("url"):
            for u in _applyhome_doc_urls(n["url"])[:2]:
                text = _download_text(u)
                if len(text) > 800:
                    return text[:MAX_CHARS], u
        if src == "SH":
            from .sources import sh_detail

            text = sh_detail(n)
            src_url = n.get("url", "")
            for u in n.get("doc_urls", [])[:1]:
                pdf = _download_text(u)
                if pdf:
                    text = pdf + "\n" + text
                    src_url = u
            if len(text) > 500:
                return text[:MAX_CHARS], src_url
        if src == "LH":
            if data_go_kr_key():
                from .sources import enrich_lh

                try:
                    enrich_lh(n)
                except SourceError:
                    pass
            urls = list(n.get("doc_urls", []))
            if not urls and n.get("url"):
                page = http_get(n["url"], timeout=30).text
                box = re.search(r"<dt[^>]*>\s*공고문\s*</dt>(.*?)</dl>", page, re.S)
                if box:
                    urls = [f"https://apply.lh.or.kr/lhapply/lhFile.do?fileid={fid}"
                            for fid, name in re.findall(r"fileDownLoad\('(\d+)'\);?\"?\s*>([^<]*)</a>", box.group(1))
                            if name.strip().lower().endswith(".pdf")]
            for u in urls[:2]:
                text = _download_text(u)
                if len(text) > 800:
                    return text[:MAX_CHARS], u
        if src == "마이홈" and n.get("url"):
            text = _download_text(n["url"])
            if len(text) > 800:
                return text[:MAX_CHARS], n["url"]
    except SourceError:
        return "", ""
    return "", ""


def _numbers_in(text: str) -> set[str]:
    return {re.sub(r"[,\s]", "", x) for x in re.findall(r"\d[\d,]*", text)}


def _verify(data: dict[str, Any], text: str) -> dict[str, Any]:
    """공고문에 없는 숫자는 지운다 (환각 방지)."""
    nums = _numbers_in(text)
    compact = re.sub(r"\s+", "", text)

    def ok_num(v: Any) -> bool:
        if v is None:
            return True
        s = str(int(v)) if isinstance(v, (int, float)) and float(v).is_integer() else str(v)
        return s in nums or s in compact

    pay = data.get("payment") or {}
    for k in ("contract_pct", "middle_pct", "balance_pct"):
        if pay.get(k) is not None and not ok_num(pay[k]):
            pay[k] = None
    if data.get("total_households") and not ok_num(data["total_households"]):
        data["total_households"] = None
    def ok_money(v: Any, raw: Any = None) -> bool:
        """원 단위 금액이 공고문에 원·천원·만원 단위 중 하나로 적혀 있으면 통과."""
        try:
            won = int(float(v))
        except (TypeError, ValueError):
            return False
        if raw and re.sub(r"[,\s]", "", str(raw)) in compact:
            return True
        cands = {str(won)}
        for unit in (1000, 10000):
            if won % unit == 0:
                cands.add(str(won // unit))
        return any(c in nums or c in compact for c in cands)

    rents = []
    for r in data.get("rents") or []:
        if isinstance(r, dict) and r.get("deposit") and ok_money(r["deposit"], r.get("deposit_text")):
            if r.get("monthly") and not ok_money(r["monthly"]):
                r["monthly"] = None
            rents.append(r)
    data["rents"] = rents
    if data.get("supply_count") and not ok_num(data["supply_count"]):
        data["supply_count"] = None
    return data


def extract(n: dict[str, Any], root: Path, log=print) -> dict[str, Any] | None:
    """공고문을 읽어 항목을 뽑는다. 캐시가 있으면 그대로 쓴다."""
    cache = _cache_dir(root) / f"{re.sub(r'[^0-9A-Za-z_-]', '_', n['key'])}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except ValueError:
            pass
    text, src_url = fetch_text(n)
    if not text:
        log("      공고문 글자를 찾지 못함 (API 값만 사용)")
        return None
    try:
        from services.gemini_studio import _available_callers
    except Exception:
        return None
    user = (
        f"<단지>{n.get('name')} / {n.get('category')} / {n.get('region', {}).get('address') or ''}</단지>\n"
        f"<공고문>\n{text}\n</공고문>"
    )
    errors = []
    for mode, model, call in _available_callers():
        try:
            data = call(SYSTEM_PROMPT, user)
            if not isinstance(data, dict):
                continue
            data = _verify(data, text)
            data["_model"] = model
            data["_source_url"] = src_url
            data["_hash"] = hashlib.sha1(text[:20000].encode("utf-8")).hexdigest()[:12]
            cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            log(f"      공고문 읽기 완료 ({model}, {len(text):,}자)")
            return data
        except Exception as exc:
            errors.append(f"{model}: {str(exc)[:80]}")
            continue
    log("      공고문 읽기 실패: " + " / ".join(errors[:2]))
    return None


def merge(n: dict[str, Any], doc: dict[str, Any] | None) -> None:
    """공고문에서 읽은 값으로 API에 빈 칸만 채운다 (API 값이 우선)."""
    if not doc:
        return
    from .common import iso, parse_region, parse_ym, to_int

    if doc.get("address") and not (n.get("region") or {}).get("sigungu"):
        region = parse_region(doc["address"], (n.get("region") or {}).get("sido"))
        if region.get("sido") == (n.get("region") or {}).get("sido") or not (n.get("region") or {}).get("sido"):
            n["region"] = region
    if doc.get("total_households") and not n.get("total_households"):
        n["total_households"] = to_int(doc["total_households"])
    if doc.get("supply_count") and not n.get("supply_total"):
        n["supply_total"] = to_int(doc["supply_count"])
    sch = doc.get("schedule") or {}
    d = n.setdefault("dates", {})
    if not d.get("announce") and iso(sch.get("announce")):
        d["announce"] = iso(sch.get("announce"))
    has_receipt = any(d.get(k) for k in ("receipt", "special", "general", "rank1_local", "rank1_etc"))
    if not has_receipt and (iso(sch.get("receipt_start")) or iso(sch.get("receipt_end"))):
        d["receipt"] = [iso(sch.get("receipt_start")), iso(sch.get("receipt_end")) or iso(sch.get("receipt_start"))]
        d.pop("deadline", None)
    if not d.get("winner") and iso(sch.get("winner")):
        d["winner"] = iso(sch.get("winner"))
    if not d.get("docs") and iso(sch.get("docs")):
        d["docs"] = iso(sch.get("docs"))
    if not d.get("contract") and iso(sch.get("contract_start")):
        d["contract"] = [iso(sch.get("contract_start")), iso(sch.get("contract_end")) or iso(sch.get("contract_start"))]
    if not d.get("move_in") and parse_ym(sch.get("move_in")):
        d["move_in"] = parse_ym(sch.get("move_in"))
    if doc.get("rents") and not any(r.get("area") for r in n.get("rents") or []):
        n["rents"] = [
            {"type": str(r.get("type") or ""), "area": r.get("area"),
             "deposit": (r.get("deposit") or 0) / 10000 or None,
             "monthly": (r.get("monthly") or 0) / 10000 or None}
            for r in doc["rents"]
        ]
