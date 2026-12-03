"""수집 → 보충(주택형·공고문·실거래·입지·인근 가점) → 판정 → 4컷 카드 → 초안 저장."""

from __future__ import annotations

import hashlib
import json
import os
import traceback
from pathlib import Path
from typing import Any, Callable

from services.draft_store import clear_pending, load_pending, now_kst, raw_url, save_draft

from . import cards, location, market as market_mod, notice_doc, rules as rules_mod
from .common import SourceError, data_go_kr_key, md, money, rules, safe_key, today_kst
from .sources import collect_all, load_units, nearby_scores, receipt_window
from .store import load_state, published_keys, save_state, write_housing_md

PRIORITY = {
    "무순위(줍줍)": 0, "불법행위 재공급": 0, "임의공급": 1,
    "APT 민영": 2, "공공분양": 2, "신혼희망타운": 2, "민간사전청약": 3,
    "장기전세": 4, "미리내집": 4, "장기전세주택": 4, "공공지원민간임대": 5,
}


def _env_on(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off")


def priority(n: dict[str, Any]) -> tuple:
    cat = n.get("category") or ""
    p = PRIORITY.get(cat)
    if p is None:
        p = 4 if any(w in cat for w in ("장기전세", "미리내집", "전세")) else (6 if n.get("kind") == "rent" else 3)
    s, e = receipt_window(n)
    return (p, s or e or "9999", n.get("name") or "")


def builder_info(n: dict[str, Any], doc: dict[str, Any] | None) -> dict[str, Any]:
    majors = {k: v for k, v in rules()["major_builders"].items() if not k.startswith("_")}
    who = n.get("builder") or ""
    brand = None
    for name, b in majors.items():
        if name.replace(" ", "") in who.replace(" ", "").replace("(주)", "").replace("㈜", ""):
            brand = f"대형 건설사 · {b}"
            break
    lay = (doc or {}).get("layout") or {}
    layout = " ".join(str(x) for x in (lay.get("bay"), lay.get("type")) if x and x != "null") or None
    return {"builder": who, "brand": brand, "layout": layout}


def enough_data(n: dict[str, Any], doc: dict[str, Any] | None) -> tuple[bool, str]:
    s, e = receipt_window(n)
    has_money = bool(n.get("units") or [r for r in n.get("rents") or [] if r.get("deposit")])
    if not (s or e):
        return False, "접수 일정을 못 찾음"
    if not has_money and not doc:
        return False, "금액·공고문 정보를 못 찾음"
    return True, ""


def dday_text(n: dict[str, Any]) -> str:
    s, e = receipt_window(n)
    t = today_kst()
    from .common import parse_date

    ds, de = parse_date(s), parse_date(e)
    if ds and ds > t:
        return f"접수 D-{(ds - t).days}"
    if de and de >= t:
        return "오늘 마감" if de == t else f"마감 D-{(de - t).days}"
    return ""


def build_caption(n: dict[str, Any], a: dict[str, Any], mk: dict[str, Any] | None, loc: dict[str, Any] | None,
                  extra: dict[str, Any]) -> tuple[str, list[str]]:
    region = cards.region_text(n)
    badge = cards.badge_text(n)
    head = rules_mod.headline_numbers(n, a, mk)
    lim = a.get("limits") or {}
    facts: list[str] = []
    lines = [f"[{badge}] {region} {cards.display_name(n)}", ""]
    lines.append(f"📅 {cards.schedule_line(n)}" + (f" · 발표 {md(n['dates']['winner'])}" if (n.get('dates') or {}).get('winner') else ""))
    if n.get("kind") == "sale":
        money_bits = [x for x in (head.get("price"), head.get("market")) if x]
        if money_bits:
            diff = f" ({head['diff']} 수준)" if head.get("diff") else ""
            lines.append("💰 " + " / ".join(money_bits) + diff)
            facts.append(" · ".join(money_bits) + diff)
        if head.get("loan"):
            lines.append(f"🏦 {head['loan']} → {head.get('cash', '')}")
            facts.append(f"{head['loan']} → {head.get('cash', '')}")
        lines.append(f"🔒 전매 {lim.get('resale', '-')} · 실거주 {lim.get('residence', '-')} · 재당첨 {lim.get('rewin', '-')}")
        facts.append(f"전매 {lim.get('resale', '-')} · 실거주 {lim.get('residence', '-')} · 재당첨 {lim.get('rewin', '-')}")
    else:
        rents = [r for r in n.get("rents") or [] if r.get("deposit")]
        if rents:
            r0 = sorted(rents, key=lambda r: r["deposit"])[0]
            t = f"보증금 {money(r0['deposit'])}~" + (f" · 월 {money(r0['monthly'])}~" if r0.get("monthly") else "")
            lines.append(f"💰 {t}")
            facts.append(t)
    el = a.get("eligibility") or {}
    if el.get("rows"):
        first = " · ".join(v for _, v in el["rows"][:2])
        lines.append(f"✅ {first}")
        facts.append(first)
    if loc and loc.get("station"):
        st = loc["station"]
        t = f"🚇 {st['name']} 직선 {st['m']:,}m"
        lines.append(t)
        facts.append(t[2:])
    if extra.get("same_day"):
        t = "⚠️ 같은 날 발표: " + ", ".join(extra["same_day"][:3]) + " (중복 청약 주의)"
        lines.append(t)
        facts.append(t[3:])
    if mk and mk.get("basis"):
        lines += ["", f"※ 주변 거래가: {mk['basis']}. 호가가 아닌 신고된 계약이며, 차익을 보장하지 않습니다."]
    lines += [
        "※ 대출·규제는 " + rules()["기준일"] + " 기준 규정으로 추정한 값이며 개인 소득·주택 수에 따라 다릅니다.",
        "※ 정보 제공용이며 청약 권유가 아닙니다. 반드시 입주자모집공고문을 확인하세요.",
        "",
    ]
    sources = ["청약홈" if n.get("source") == "청약홈" else n.get("source", "")]
    if mk and mk.get("ok"):
        sources.append("국토교통부 실거래가")
    if loc and loc.get("provider"):
        sources.append(loc["provider"])
    lines.append("출처: " + ", ".join(s for s in sources if s))
    sigungu = ((n.get("region") or {}).get("sigungu") or "").split(" ")[-1]
    tags = ["#청약", "#메타아재", "#내집마련"]
    if "무순위" in (n.get("category") or ""):
        tags += ["#줍줍", "#무순위청약"]
    if n.get("kind") == "rent":
        tags += ["#공공임대", "#임대주택"]
    if (n.get("region") or {}).get("sido"):
        tags.append(f"#{n['region']['sido']}청약")
    if sigungu:
        tags.append(f"#{sigungu}")
    lines += ["", " ".join(dict.fromkeys(tags))]
    return "\n".join(lines).strip(), facts


def _content_hash(*parts: Any) -> str:
    blob = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def process(n: dict[str, Any], root: Path, all_notices: list[dict[str, Any]], log: Callable[[str], None],
            sample: bool = False, prebuilt: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """공고 1건 → 카드 4장 + 초안 dict. 정보가 너무 부족하면 None."""
    warnings: list[str] = []
    doc = None
    if prebuilt:
        doc, mk, loc, nearby = prebuilt.get("doc"), prebuilt.get("market"), prebuilt.get("loc"), prebuilt.get("nearby", [])
    else:
        if n.get("source") == "청약홈":
            try:
                load_units(n)
            except SourceError as exc:
                warnings.append(f"주택형 정보 실패: {exc}")
        if _env_on("HOUSING_READ_DOC") and os.getenv("GEMINI_API_KEY", "").strip():
            try:
                doc = notice_doc.extract(n, root, log)
            except Exception as exc:
                warnings.append(f"공고문 읽기 실패: {str(exc)[:80]}")
        elif n.get("source") == "LH" and data_go_kr_key():
            from .sources import enrich_lh

            try:
                enrich_lh(n)
            except SourceError:
                pass
        notice_doc.merge(n, doc)
        ok, why = enough_data(n, doc)
        if not ok:
            log(f"      카드 보류: {why}")
            return None
        mk = None
        if data_go_kr_key():
            try:
                mk = market_mod.compare(n)
                if not mk.get("ok"):
                    warnings.append(f"주변 실거래: {mk.get('reason')}")
            except Exception as exc:
                warnings.append(f"주변 실거래 실패: {str(exc)[:80]}")
        loc = None
        if _env_on("HOUSING_LOCATION"):
            try:
                loc = location.lookup(n)
                if loc and loc.get("error"):
                    warnings.append(f"입지: {loc['error'][:60]}")
            except Exception as exc:
                warnings.append(f"입지 실패: {str(exc)[:60]}")
        nearby: list[dict[str, Any]] = []
        nearby_reason = None
        unranked = "무순위" in (n.get("category") or "") or n.get("category") == "임의공급"
        if n.get("kind") == "sale" and not unranked and _env_on("HOUSING_NEARBY") and data_go_kr_key():
            try:
                nearby = nearby_scores(n)
                if not nearby:
                    nearby_reason = "같은 구 최근 2년 분양 단지의 가점 자료가 없습니다"
            except SourceError as exc:
                nearby_reason = f"인근 가점·경쟁률: {exc}"[:80]
            except Exception as exc:
                nearby_reason = f"인근 가점 조회 오류: {str(exc)[:50]}"
        prebuilt = {"nearby_reason": nearby_reason}

    a = rules_mod.assess(n, mk, doc)
    if a["region"].get("unknown"):
        warnings.append("시군구를 몰라 규제지역 여부를 확인 못 함 → 대출·규제 문구 직접 확인")
    extra = {
        "same_day": rules_mod.same_day_winners(n, all_notices),
        "nearby": nearby,
        "nearby_reason": (prebuilt or {}).get("nearby_reason"),
        "builder_info": builder_info(n, doc),
    }
    if a.get("payment", {}).get("source", "").startswith("예시"):
        warnings.append("납부 비율은 공고문에서 못 읽어 통상 비율로 표시")

    folder = "sample" if sample else safe_key(n["key"])
    out_dir = root / "cards" / folder
    digest = _content_hash(n, a, mk, loc, extra, cards.W, "v1")
    state = load_state(root)
    rel_paths = [f"cards/{folder}/{i}.png" for i in range(1, 5)]
    if sample or state.get(n["key"], {}).get("hash") != digest or not all((root / p).exists() for p in rel_paths):
        cards.render_all(n, a, mk, loc, extra, out_dir, sample=sample)
        if not sample:
            state[n["key"]] = {"hash": digest, "rendered": today_kst().isoformat()}
            save_state(root, state)
        log("      카드 4장 그림")
    else:
        log("      바뀐 내용 없음 → 이전 카드 재사용")

    caption, facts = build_caption(n, a, mk, loc, extra)
    return {
        "notice_key": n["key"],
        "keyword": "청약",
        "badge": cards.badge_text(n),
        "region_text": cards.region_text(n),
        "series_title": cards.display_name(n),
        "title": n.get("title") or n.get("name"),
        "source": n.get("source"),
        "link": n.get("url"),
        "schedule_text": cards.schedule_line(n),
        "dday": dday_text(n),
        "facts": facts,
        "warnings": warnings,
        "card_titles": ["돈: 분양가·대출·현금" if n.get("kind") == "sale" else "돈: 보증금·월세",
                        "자격·규제", "입지·상품성", "일정"],
        "caption": caption,
        "alt_texts": [f"{cards.display_name(n)} {t}" for t in ("자금 계획", "청약 자격과 규제", "입지와 단지 정보", "청약 일정")],
        "image_paths": rel_paths,
        "image_urls": [raw_url(root, p) for p in rel_paths],
        "created_at": now_kst().isoformat(timespec="seconds"),
        "used_model": (doc or {}).get("_model", ""),
    }


def run(root: Path, limit: int = 6, regions: list[str] | None = None, log: Callable[[str], None] = print) -> int:
    log(f"[청약 카드] 수집 시작 ({now_kst().strftime('%Y-%m-%d %H:%M')})")
    if not data_go_kr_key():
        log("  ※ DATA_GO_KR_KEY(공공데이터포털 키)가 없어 서울 SH 웹 수집만 합니다")
    notices, nationwide, status = collect_all(log)
    if regions:
        notices = [n for n in notices if (n.get("region") or {}).get("sido") in regions]
    done = published_keys(root)
    fresh = [n for n in notices if n["key"] not in done]
    fresh.sort(key=priority)
    log(f"[청약 카드] 수도권 접수 중/예정 {len(notices)}건 (이미 발행 {len(notices) - len(fresh)}건 제외)")

    status["실거래가"] = "키 있음" if data_go_kr_key() else "건너뜀: 키 없음"
    status["공고문 읽기(Gemini)"] = "켜짐" if (os.getenv("GEMINI_API_KEY") and _env_on("HOUSING_READ_DOC")) else "꺼짐 (GEMINI_API_KEY 없음)"
    status["입지"] = "카카오맵" if os.getenv("KAKAO_REST_API_KEY") else "OpenStreetMap (카카오 키 없음)"

    clear_pending(root, "housing")
    made, number = 0, 0
    list_only = []
    all_for_conflict = nationwide + notices
    for idx, n in enumerate(fresh, 1):
        if made >= limit:
            list_only.append(n)
            continue
        log(f"  ({idx}/{len(fresh)}) {cards.badge_text(n)} {cards.region_text(n)} {n.get('name', '')[:30]}")
        try:
            draft = process(n, root, all_for_conflict, log)
        except Exception:
            traceback.print_exc()
            draft = None
        if not draft:
            list_only.append(n)
            continue
        number += 1
        draft["number"] = number
        save_draft(root, draft, "housing")
        made += 1

    info = {
        "status": status,
        "active": len(notices),
        "made": made,
        "skipped_published": len(notices) - len(fresh),
        "list_only": [{
            "category": cards.badge_text(n), "name": cards.display_name(n),
            "region": cards.region_text(n), "schedule": cards.schedule_line(n),
            "source": n.get("source"), "url": n.get("url"),
        } for n in list_only],
    }
    out = write_housing_md(root, info)
    log(f"\n[청약 카드] 카드 {made}세트 완성 → {out.name} 에서 확인하세요")
    return 0


# ====================================================================== 예시(디자인 확인용)

def sample_notice() -> tuple[dict[str, Any], dict[str, Any]]:
    """실제 공고가 아닌 '예시' 데이터. 카드에 '예시 데이터' 워터마크가 찍히고 발행 목록에는 들어가지 않는다."""
    from .sources import new_notice

    n = new_notice(
        key="sample-0001", source="청약홈", kind="sale", category="무순위(줍줍)",
        name="메타아재 시범단지(예시)", title="메타아재 시범단지(예시)",
        region={"sido": "서울", "sigungu": "가상구", "dong": "예시동", "address": "서울특별시 가상구 예시동 1", "lawd": []},
        supply_total=12, total_households=1284, builder="예시건설", phone="1600-0000",
        flags={"speculative": True, "adjusted": True, "price_cap": False},
        units=[
            {"type": "59A", "area": 59.97, "general": 4, "special": 0, "special_breakdown": {}, "price": 98000},
            {"type": "84A", "area": 84.95, "general": 6, "special": 0, "special_breakdown": {}, "price": 128000},
            {"type": "114A", "area": 114.9, "general": 2, "special": 0, "special_breakdown": {}, "price": 162000},
        ],
    )
    t = today_kst()
    from datetime import timedelta

    n["dates"] = {
        "announce": (t - timedelta(days=2)).isoformat(),
        "general": [(t + timedelta(days=5)).isoformat(), (t + timedelta(days=5)).isoformat()],
        "winner": (t + timedelta(days=8)).isoformat(),
        "contract": [(t + timedelta(days=14)).isoformat(), (t + timedelta(days=14)).isoformat()],
        "move_in": f"{t.year + 2}-03",
    }
    mk = {
        "ok": True, "basis": "서울 예시동 아파트 매매 실거래, 같은 면적대(±7%), 최근 6개월 신고분 중위값 · 국토교통부 (예시)",
        "items": [
            {"label": "59㎡", "area": 59.97, "price": 98000, "sale": {"median": 131000, "n": 9, "min": 120000, "max": 140000, "scope": "dong"}, "jeonse": {"median": 62000, "n": 11, "scope": "dong"}, "diff_pct": -25},
            {"label": "84㎡", "area": 84.95, "price": 128000, "sale": {"median": 176000, "n": 14, "min": 160000, "max": 189000, "scope": "dong"}, "jeonse": {"median": 81000, "n": 16, "scope": "dong"}, "diff_pct": -27},
            {"label": "114㎡", "area": 114.9, "price": 162000, "sale": {"median": 215000, "n": 5, "min": 205000, "max": 231000, "scope": "dong"}, "diff_pct": -25},
        ],
    }
    loc = {"provider": "카카오맵", "precise": True,
           "station": {"name": "예시역", "m": 320}, "school": {"name": "예시초등학교", "m": 210},
           "mart": {"name": "예시마트", "m": 870}, "hospital": {"name": "예시대학교병원", "m": 2300}}
    doc = {"payment": {"contract_pct": 20, "middle_pct": 40, "balance_pct": 40, "middle_count": 4},
           "middle_loan": {"group_loan": "알선", "interest": "이자후불제"},
           "layout": {"bay": "4Bay", "type": "판상형 위주"},
           "residence_requirement": "서울 거주 무주택 세대구성원"}
    return n, {"doc": doc, "market": mk, "loc": loc, "nearby": []}


def run_sample(root: Path, log: Callable[[str], None] = print) -> list[Path]:
    n, pre = sample_notice()
    notice_doc.merge(n, pre["doc"])
    draft = process(n, root, [n], log, sample=True, prebuilt=pre)
    log(draft["caption"] if draft else "실패")
    return [root / p for p in (draft or {}).get("image_paths", [])]
