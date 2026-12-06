"""청약·임대 공고 초안 → 릴스 대본 (2줄 헤드라인 + 4~5문장 구어체 나레이션).

원칙
- 숫자는 초안에 있는 것만 쓴다. AI로 다듬을 때도 없는 숫자가 나오면 버리고 기본 대본을 쓴다.
- 기본 대본(규칙 기반)은 AI가 없어도 항상 만들 수 있다. 문장은 "무슨 공고 → 돈 → 자격 → 일정 → 주의" 순서.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

EMOTIONS = ["surprised", "thinking", "serious", "angry", "worried", "happy", "smile", "sad"]
_WEEK = {"월": "월요일", "화": "화요일", "수": "수요일", "목": "목요일", "금": "금요일", "토": "토요일", "일": "일요일"}


def _clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    m = re.search(r"\d[\d,.]*\s*[%억조만천원달러명채건세대]*$", cut)
    if m and m.start() > 3:
        cut = cut[: m.start()]
    if " " in cut[n // 2:]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,·-~…") or text[:n]


def spoken_schedule(text: str) -> str:
    """'접수 12.15(화)~12.17(목)' → '접수는 12월 15일 화요일부터 12월 17일 목요일까지입니다.'"""
    s = re.sub(r"(\d{1,2})\.(\d{1,2})", lambda m: f"{int(m.group(1))}월 {int(m.group(2))}일", text or "")
    s = re.sub(r"\(([월화수목금토일])\)", lambda m: " " + _WEEK[m.group(1)], s)
    s = s.replace("접수 ", "접수는 ").replace("발표 ", "발표는 ")
    had_range = "~" in s
    s = s.replace("~", "부터 ").replace(" · ", ", ").strip()
    s = re.sub(r"\s+", " ", s)
    if not s.endswith(("입니다.", "습니다.")):
        s += "까지입니다." if had_range else "입니다."
    return s


def spoken_money(fact: str) -> str:
    """'보증금 992만~ · 월 13만~' → '보증금은 992만 원부터, 월세는 13만 원부터입니다.'"""
    s = (fact or "").strip()
    s = s.replace("보증금 ", "보증금은 ").replace("월 ", "월세는 ")
    s = re.sub(r"(\d[\d,.]*\s*(?:억|만|천)?)\s*~(?=\s*(?:·|,|$))", r"\1 원부터", s)
    s = s.replace(" · ", ", ").strip()
    s = re.sub(r"\s+", " ", s)
    if not s.endswith(("입니다.", "습니다.")):
        s = s.rstrip(".") + "입니다."
    return s


def _headline(draft: dict[str, Any]) -> list[str]:
    region = str(draft.get("region_text") or "").strip()
    badge = str(draft.get("badge") or "").strip()
    line1 = _clip(f"{region} {badge}".strip() or str(draft.get("series_title") or "오늘의 청약"), 18)
    facts = [str(f) for f in (draft.get("facts") or []) if str(f).strip()]
    money_fact = next((f for f in facts if "보증금" in f or "분양가" in f or "최고" in f), "")
    line2 = _clip(money_fact.split(" · ")[0], 22) if money_fact else _clip(str(draft.get("schedule_text") or ""), 22)
    if not line2:
        line2 = _clip(str(draft.get("series_title") or ""), 22)
    return [line1, line2]


def _pick(facts: list[str], keys: tuple[str, ...]) -> str:
    return next((f for f in facts if any(k in f for k in keys)), "")


def _two_lines(text: str) -> list[str]:
    """'보증금 992만~ · 월 13만~' → ['보증금 992만~', '월 13만~'] (자막용, 자르지 않게)"""
    parts = [p.strip() for p in str(text or "").split(" · ") if p.strip()]
    if len(parts) >= 2:
        return [_clip(parts[0], 18), _clip(parts[1], 18)]
    return [_clip(str(text or ""), 18)]


def build_base_script(draft: dict[str, Any]) -> dict[str, Any]:
    """규칙만으로 만드는 기본 대본 (AI 없이도 동작).

    순서: 무슨 공고 → 돈(분양가·보증금, 대출·필요 현금) → 자격 → 일정 → 주의
    초안의 facts는 공고마다 종류와 순서가 달라서, 문장에 넣기 전에 종류를 찾아 쓴다.
    """
    region = str(draft.get("region_text") or "").strip()
    name = str(draft.get("series_title") or draft.get("title") or "").strip()
    badge = str(draft.get("badge") or "").strip()
    facts = [str(f).strip() for f in (draft.get("facts") or []) if str(f).strip()]
    schedule = str(draft.get("schedule_text") or "").strip()
    dday = str(draft.get("dday") or "").strip()

    money_fact = _pick(facts, ("보증금", "분양가", "최고", "매매", "월 "))
    loan_fact = _pick(facts, ("대출", "현금"))
    elig_fact = _pick(facts, ("대상", "무주택", "거주자", "소득", "자산", "가구"))
    if not elig_fact:
        elig_fact = next((f for f in facts if f not in (money_fact, loan_fact)
                          and "전매" not in f and "직선" not in f and "같은 날" not in f), "")

    sentences: list[dict[str, Any]] = []

    hook = f"{region}에서 {name}, {badge} 공고가 나왔습니다.".replace(" ,", ",")
    if dday:
        hook += f" 지금 {dday}입니다."
    sentences.append({"text": _clip(hook, 62), "emotion": "surprised",
                      "caption": [_clip(f"{region} {badge}", 18), _clip(name, 18)],
                      "badge": _clip(dday or badge, 14)})

    if money_fact:
        money_text = spoken_money(money_fact)
        extra = f" 대출과 현금은 {loan_fact}입니다." if loan_fact else ""
        if len(money_text) + len(extra) > 62:  # 너무 길면 대출은 자막에만 남기고 나레이션에서 뺀다
            extra = ""
        sentences.append({"text": _clip(money_text + extra, 62), "emotion": "thinking",
                          "caption": _two_lines(money_fact), "badge": "돈"})
    elif loan_fact:
        sentences.append({"text": _clip(f"자금은 {loan_fact}입니다.", 60), "emotion": "thinking",
                          "caption": _two_lines(loan_fact), "badge": "자금"})
    elif facts:
        sentences.append({"text": _clip(spoken_money(facts[0]), 60), "emotion": "thinking",
                          "caption": _two_lines(facts[0]), "badge": "핵심"})

    if elig_fact:
        parts = [p.strip() for p in elig_fact.split(" · ") if p.strip()]
        elig = f"대상은 {parts[0]}입니다."
        if len(parts) > 1:
            elig += f" {parts[1].replace('·', ', ')} 조건도 맞아야 합니다."
        sentences.append({"text": _clip(elig, 64), "emotion": "serious",
                          "caption": _two_lines(elig_fact), "badge": "자격"})

    if schedule:
        sentences.append({"text": _clip(spoken_schedule(schedule), 58), "emotion": "surprised",
                          "caption": _two_lines(schedule), "badge": _clip(schedule, 14)})

    sentences.append({
        "text": "대출과 규제는 규정으로 계산한 추정입니다. 신청 전에 입주자모집공고문으로 꼭 확인하세요.",
        "emotion": "worried",
        "caption": ["대출·규제는 추정", "공고문으로 꼭 확인"],
        "badge": "확인 필수",
    })

    return {
        "headline": _headline(draft),
        "sentences": sentences[:5],
        "credit": f"자료: {draft.get('source') or '청약홈'}",
        "source": "rules",
    }


def _draft_text(draft: dict[str, Any]) -> str:
    parts = [str(draft.get(k) or "") for k in ("series_title", "title", "badge", "region_text", "schedule_text", "caption", "dday")]
    parts += [str(f) for f in (draft.get("facts") or [])]
    parts += [str(t) for t in (draft.get("card_titles") or [])]
    return "\n".join(parts)


def _digits(text: str) -> str:
    return re.sub(r"[^\d]", "", text or "")


def _rewrite_with_ai(draft: dict[str, Any], base: dict[str, Any]) -> dict[str, Any] | None:
    """AI로 문장을 다듬는다 (없는 숫자가 나오면 실패 처리)."""
    from services.gemini_studio import _available_callers  # 지연 임포트

    system = (
        "너는 인스타그램 릴스(9:16) 청약 해설 대본 작가다. 진행자 캐릭터는 '메타아재'.\n"
        "아래 <공고>의 사실만 써서 20~30초 대본을 쓴다.\n"
        "규칙: ① headline 2줄(1줄 18자, 2줄 22자 이내, 무슨 공고인지 바로) "
        "② 나레이션 4~5문장, '무슨 공고 → 돈(보증금·분양가) → 자격 → 일정 → 주의' 순서로 앞뒤가 이어지게 "
        "③ 구어체 '~습니다/~입니다/~해요', 문장당 25~50자, 명사 나열 금지 "
        "④ 숫자·날짜는 <공고>에 있는 것만 표기 그대로 ⑤ 새 사실·전망·권유 금지.\n"
        "출력은 JSON 하나만: "
        '{"headline":["",""],"sentences":[{"text":"","caption":["",""],"emotion":"surprised|thinking|serious|angry|worried|happy|smile|sad","badge":""}]}'
    )
    user = "<공고>\n" + json.dumps(
        {k: draft.get(k) for k in ("region_text", "badge", "series_title", "schedule_text", "dday", "facts")},
        ensure_ascii=False,
    ) + "\n</공고>"
    source_digits = _digits(_draft_text(draft))

    for mode, label, call in _available_callers():
        try:
            data = call(system, user)
            headline = data.get("headline") if isinstance(data.get("headline"), list) else []
            sentences = data.get("sentences") if isinstance(data.get("sentences"), list) else []
            if not headline or not (4 <= len(sentences) <= 5):
                continue
            cleaned: list[dict[str, Any]] = []
            ok = True
            for i, s in enumerate(sentences, start=1):
                text = re.sub(r"\s+", " ", str(s.get("text") or "")).strip()
                if not text:
                    ok = False
                    break
                for token in re.findall(r"\d[\d,.]*", text):
                    core = _digits(token)
                    if len(core) >= 2 and core not in source_digits:
                        ok = False
                        break
                if not ok:
                    break
                emo = str(s.get("emotion") or "").strip().lower()
                caps = s.get("caption") if isinstance(s.get("caption"), list) else [s.get("caption")]
                cleaned.append({
                    "text": text,
                    "emotion": emo if emo in EMOTIONS else EMOTIONS[min(i - 1, 4)],
                    "caption": [_clip(c, 18) for c in caps if str(c).strip()][:2],
                    "badge": _clip(str(s.get("badge") or ""), 14),
                })
            if not ok or len(cleaned) < 4:
                continue
            return {
                "headline": [_clip(str(h), 22) for h in headline if str(h).strip()][:2],
                "sentences": cleaned,
                "credit": base.get("credit", ""),
                "source": f"ai:{label}",
            }
        except Exception as exc:  # noqa: BLE001 - 모델별 실패는 넘어가고 기본 대본으로
            print(f"[릴스] {label} 대본 실패: {str(exc)[:80]} → 기본 대본", flush=True)
    return None


def build_script(draft: dict[str, Any], use_ai: bool | None = None) -> dict[str, Any]:
    """초안 → 릴스 대본. AI가 있으면 다듬고, 실패하면 규칙 기반 대본."""
    base = build_base_script(draft)
    base["backgrounds"] = [p for p in (draft.get("image_paths") or [])[:3] if p]
    base["background_blur"] = 26
    if use_ai is None:
        use_ai = os.getenv("REELS_SCRIPT_AI", "1").strip().lower() not in ("0", "false", "no") and bool(
            os.getenv("GEMINI_API_KEY", "").strip()
        )
    if not use_ai:
        return base
    refined = _rewrite_with_ai(draft, base)
    if not refined:
        base["warning"] = "AI 대본을 못 만들어 규칙 기반 대본을 썼습니다. 문장을 확인해 주세요."
        return base
    refined["backgrounds"] = base["backgrounds"]
    refined["background_blur"] = 26
    return refined
