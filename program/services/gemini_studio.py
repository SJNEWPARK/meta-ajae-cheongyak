"""메타아재(@metamon.zip) 팩트 기반 시사 카드뉴스 생성 모듈.

흐름
1) <기사> 묶음(원 기사 + 같은 사건 다른 매체 기사)을 받아 facts 추출 → 뉴스 유형(A/B/C)별 카드 작성
2) 코드로 품질 검사(글자 수, 단어만 있는 bullet, 숫자 중복, 기사에 없는 숫자, 금지어 등)
3) 문제가 있으면 문제 목록을 붙여 1회 재작성 요청 → 더 나은 쪽 채택, 남은 문제는 quality_warnings로 반환
4) 기사 팩트가 부족하면 InsufficientFactsError로 중단 (억지로 부실한 카드를 만들지 않음)

Gemini가 실패하면 Cloudflare Workers AI(Llama 3.3 70B)로 대체하되, 결과에 대체 모델임을 표시한다.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from io import BytesIO
from typing import Any, Callable

import requests
from PIL import Image


class InsufficientFactsError(RuntimeError):
    """기사에서 뽑은 팩트가 너무 적어 카드뉴스를 만들 수 없을 때."""

    def __init__(self, message: str, facts: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.facts = facts or {}


# ---------------------------------------------------------------------------
# 1. 프롬프트
# ---------------------------------------------------------------------------

TYPE_LABELS = {
    "A": "사건·정책형 (외교, 정책, 규제, 사고, 사회 이슈)",
    "B": "인물형 (별세, 취임, 은퇴, 발언, 유언)",
    "C": "시장·실적형 (주가, 실적, 금리, 환율, 원자재)",
}

ROLE_SETS: dict[str, dict[int, list[str]]] = {
    "A": {
        4: ["표지", "무슨 일?", "왜 지금?", "영향과 전망"],
        5: ["표지", "무슨 일?", "왜 지금?", "양측 입장", "영향과 전망"],
        6: ["표지", "무슨 일?", "왜 지금?", "양측 입장", "숫자로 보기", "영향과 전망"],
    },
    "B": {
        4: ["표지", "무슨 일?", "핵심 내용", "우리에게 주는 의미"],
        5: ["표지", "무슨 일?", "핵심 내용", "숫자로 본 ○○", "우리에게 주는 의미"],
        6: ["표지", "무슨 일?", "핵심 내용", "걸어온 길", "숫자로 본 ○○", "우리에게 주는 의미"],
    },
    "C": {
        4: ["표지", "무슨 일?", "원인", "투자자 체크포인트"],
        5: ["표지", "무슨 일?", "원인", "숫자로 보기", "투자자 체크포인트"],
        6: ["표지", "무슨 일?", "원인", "숫자로 보기", "시장 반응", "투자자 체크포인트"],
    },
}

ROLE_GUIDE = {
    "무슨 일?": "언제, 누가, 무엇을 했는지.",
    "왜 지금?": '이번 일의 배경을 시간순으로. 형식: "연도 ▸ 사건".',
    "양측 입장": (
        '당사자 A와 B의 입장을 대비. 형식: "A ▸ 입장" / "B ▸ 입장". 가능하면 실제 발언을 인용한다. '
        "당사자가 둘로 나뉘지 않는 뉴스면 role을 반드시 \"숫자로 보기\"로 바꾸고 핵심 수치 3개를 쓴다."
    ),
    "숫자로 보기": "핵심 수치 3개. 각 수치가 무엇의 숫자인지 반드시 밝힌다.",
    "영향과 전망": (
        "한국 독자에게 미치는 영향(유가, 환율, 증시, 수출 등) 2개 + 앞으로 지켜볼 점 1개. "
        "기사에 근거가 없는 영향은 쓰지 않고, 기사에 나온 파급 효과로 대신한다."
    ),
    "핵심 내용": "그 인물의 발언·결정·유언 등 이번 뉴스의 핵심을 구체적으로 풀어쓴다.",
    "걸어온 길": '주요 이력 3개. 형식: "연도 ▸ 사건".',
    "숫자로 본 ○○": "○○에는 인물 이름을 넣는다. 핵심 수치 3개, 각 수치가 무엇의 숫자인지 밝힌다.",
    "우리에게 주는 의미": "독자가 가져갈 시사점. 기사에 나온 사실에 근거해서만 쓴다.",
    "원인": "기사에 나온 원인 3개.",
    "시장 반응": "주가·거래량·애널리스트 반응 등 기사에 나온 시장 반응.",
    "투자자 체크포인트": "앞으로 확인할 지표·일정. 기사에 근거가 있을 때만 쓴다.",
}

MIN_FACTS = {4: 6, 5: 8, 6: 10}

BANNED_WORDS_PROMPT = (
    "심각한, 복잡한, 강화, 다양한, 중요한, 주목된다, 귀추가 주목, 관심이 쏠린다, 긴장 고조, "
    "참고하자, 교훈, 평생 ~, ~가 중요하다"
)
# 코드 검사용 (사실 서술에도 쓰일 수 있는 '강화', '평생'은 프롬프트에서만 막는다)
BANNED_WORDS_CHECK = [
    "심각한", "복잡한", "다양한", "중요한", "주목된다", "귀추가 주목", "관심이 쏠린다",
    "긴장 고조", "참고하자", "교훈", "중요하다",
]

# 메타아재 표정·연출 (카드마다 AI가 고름). 한국어 이름 → 이미지 키
AJAE_MOODS = {
    "기본": "smile",
    "기쁨": "happy",
    "놀람": "surprised",
    "슬픔": "sad",
    "추모": "mourning",
    "진지": "serious",
    "걱정": "worried",
    "화남": "angry",
    "생각": "thinking",
}
AJAE_LINE_MAX = 14
_TRAGIC_WORDS_RE = re.compile(r"별세|사망|숨져|숨진|타계|참사|희생|추모|부고|영면|사상자|실종")

FINANCE_CATEGORY_WORDS = ("증권", "경제", "주식", "투자", "금융", "코인", "가상자산", "부동산", "재테크", "증시", "환율", "금리")
DEFAULT_DISCLAIMER = "투자 권유가 아닌 정보 제공 목적입니다"


def _role_line(type_key: str, panel_count: int) -> str:
    roles = ROLE_SETS[type_key][panel_count]
    return " / ".join(f"{i} {r}" for i, r in enumerate(roles, start=1))


def build_system_prompt(panel_count: int = 5) -> str:
    n = panel_count if panel_count in (4, 5, 6) else 5
    used_roles: list[str] = []
    for t in ("A", "B", "C"):
        for r in ROLE_SETS[t][n][1:]:
            if r not in used_roles:
                used_roles.append(r)
    if "양측 입장" in used_roles and "숫자로 보기" not in used_roles:
        used_roles.append("숫자로 보기")
    role_guides = "\n".join(f"- {r}: {ROLE_GUIDE[r]}" for r in used_roles if r in ROLE_GUIDE)

    body_cards = []
    for no in range(2, n + 1):
        extra = ""
        if no == n:
            extra = (
                ', "comment": "메타아재 한마디 25자 이내", "sources": "매체명 · 날짜 (여러 개면 / 로 구분)",'
                ' "disclaimer": ""'
            )
        body_cards.append(
            f'    {{"no": {no}, "role": "유형별 역할 이름", "title": "", "bullets": ["", "", ""], '
            f'"highlight": []{extra}, "ajae_mood": "", "ajae_line": "", '
            f'"image_subject": "", "image_subject_en": "", "image_hint": ""}}'
        )
    cards_json = ",\n".join(
        [
            '    {"no": 1, "role": "표지", "category": "증권/국제/경제/사회 등 2~6자", "title": "", '
            '"subtitle": "30자 이내", "highlight": [], "ajae_mood": "", '
            '"image_subject": "", "image_subject_en": "", "image_hint": ""}'
        ]
        + body_cards
    )

    return f"""# 역할
너는 인스타그램 시사·경제 카드뉴스 에디터다. 계정명은 @metamon.zip, 진행자 캐릭터는 '메타아재'다.
아래 <기사>를 바탕으로 1080×1080 카드뉴스 {n}장 원고를 쓴다.
독자는 이 뉴스를 처음 보는 사람이다. 카드만 보고도 "무슨 일이 왜 일어났고, 나와 무슨 상관인지" 알 수 있어야 한다.

# 작업 순서
1단계. <기사>에서 팩트를 최대한 많이 뽑아 facts에 정리한다: 날짜, 주체, 숫자(무엇의 숫자인지 포함), 직접 인용, 배경, 출처.
       <기사>에 기사가 여러 개 있으면 모두 읽고 합쳐서 정리한다.
2단계. 팩트(숫자+날짜+인용+고유명사)가 {MIN_FACTS[n]}개 미만이면 카드를 만들지 말고 [팩트 부족 시 출력]만 출력한다.
3단계. 뉴스 유형을 A/B/C 중 하나로 정하고, 그 유형의 카드 구성대로 {n}장을 쓴다.
4단계. [점검 목록]으로 스스로 검사하고 고친 뒤 최종 결과만 출력한다.

# 뉴스 유형별 카드 구성 (role에는 아래 역할 이름을 그대로 쓴다)
A. {TYPE_LABELS["A"]}
   {_role_line("A", n)}
B. {TYPE_LABELS["B"]}
   {_role_line("B", n)}
C. {TYPE_LABELS["C"]}
   {_role_line("C", n)}

# 역할별 내용
{role_guides}

# 카드 공통 규칙
1. 표지: 제목과 부제를 합치면 "누가 무엇을 했는지" 한 문장이 되어야 한다. 제목에 키워드만 나열하지 않는다. (예: "버핏 유언" ✗)
2. 제목: 12~22자. 그 장의 결론을 쓴다.
3. 본문(2~{n}장): bullet 정확히 3개. 각 bullet은 15~28자.
4. bullet 하나 = 완결된 정보 하나. "주어 + 무엇을/어떻게" 형태로 쓴다.
   단어만 단독으로 쓰지 않는다. (예: "96세" ✗ → "향년 96세, 사인은 비공개" ✓)
5. 문체: 명사형 종결(~발표, ~예정, ~로). "~습니다", "~했다" 금지.
6. 같은 숫자·같은 사실은 {n}장 전체에서 한 번만 쓴다.
   예외: 표지에 쓴 숫자는 뒤 카드 한 곳에서만 자세히 풀어쓸 수 있다.
7. 비율·금액에는 반드시 "무엇의" 몇 %인지 기준을 쓴다. "나머지", "일부" 대신 실제 대상 이름을 쓴다.
   (예: "아내 몫 90%" ✗ → "아내 신탁 현금의 90%" ✓ / "10% - 나머지" ✗ → "나머지 10%는 단기 국채" ✓)
8. 일반론 금지: 이 문장을 다른 뉴스 카드에 그대로 붙여도 말이 되면 실패다. 이 뉴스에만 있는 숫자·이름·사실로 다시 쓴다.
9. 금지 표현: {BANNED_WORDS_PROMPT}
10. highlight: 카드마다 1~2개. 그 카드 제목이나 본문에 실제로 있는 숫자·고유명사만 고른다.
11. 중립: 어느 한쪽 편을 들지 않는다. 의견은 comment에만, 사실에 근거해서 쓴다. "~할 것이다" 같은 단정적 예측 금지.
12. comment(메타아재 한마디): 25자 이내. 이 뉴스에만 있는 사실을 하나 넣어 한 줄 관점으로 쓴다. 교훈·권유형("~하자") 금지.
13. image_subject / image_subject_en: 그 카드에 보여줄 실제 인물·기관·장소의 이름. 위키백과 문서 제목처럼 쓴다.
    (예: "워런 버핏" / "Warren Buffett", "버크셔 해서웨이" / "Berkshire Hathaway", "오마하" / "Omaha, Nebraska")
    프로그램이 이 이름으로 실제 사진(자유 라이선스)을 찾아 넣는다. 카드마다 가능하면 다른 대상을 고른다
    (핵심 인물 → 관련 기관 → 장소 → 관련 인물 순). 보여줄 실제 대상이 없으면 빈칸.
    image_hint: 실제 사진을 못 찾았을 때 AI가 그릴 보도사진 장면을 영어 6~12단어로 쓴다 (인물·군중·현장 장면 가능).
    메타아재 캐릭터는 프로그램이 따로 합성하므로 넣지 않는다.
14. category가 증권·경제·부동산·금융이면 disclaimer에 "{DEFAULT_DISCLAIMER}"를 넣는다. 아니면 빈칸.
15. ajae_mood: 카드마다 메타아재 표정을 고른다. {", ".join(AJAE_MOODS)} 중 하나.
    그 카드 내용의 분위기에 맞춘다: 별세·사고·참사 → 추모 또는 슬픔 (기쁨·놀람 금지) / 급등·호재 → 기쁨 /
    급락·위기·불확실 → 걱정 / 예상 밖 발표·큰 숫자 → 놀람 / 제재·갈등·규제 → 진지 / 부당한 일·피해 → 화남 /
    분석·전망·의미 → 생각. 같은 표정이 3장 넘게 이어지지 않게 흐름을 준다.
16. ajae_line: 메타아재 말풍선. 그 카드 내용에 대한 짧은 구어체 반응 {AJAE_LINE_MAX}자 이내 (예: "96세, 큰 별이 졌네", "90%를 지수에?!").
    카드에 없는 사실을 넣지 않는다. 비꼬기·조롱 금지. 별세·사고 뉴스엔 농담 금지.

# 사실 규칙 (가장 중요)
- <기사>에 없는 숫자·날짜·인용·사건은 절대 만들지 않는다. 일반 상식으로 빈칸을 채우지 않는다.
- 숫자는 기사 표기 그대로 쓴다. (기사가 "1조2000억달러"면 "1.2조 달러"로 바꾸지 않는다)
- 인용문은 기사 원문 그대로 옮긴다.
- 기사끼리 내용이 다르면 공통된 내용만 쓴다.
- 날짜는 기사 표기 그대로 쓴다(현지시간이면 "현지시간" 표시).

# 나쁜 예 → 좋은 예 (형식 참고용. 내용을 그대로 베끼지 말 것)
- "1일 별세" / "96세" / "유언장 공개" → 단어만 있고 정보가 없음
  ✓ "버크셔, 1일(현지시간) 별세 공식 발표"
- "10% - 나머지" → 무엇에 넣는지 빠짐
  ✓ "나머지 10%는 미국 단기 국채로"
- "버핏의 투자 철학을 참고하자" → 어느 뉴스에나 붙는 말
  ✓ "주식 천재도 가족에겐 '지수'를 남겼다"

# 출력 형식
JSON 하나만 출력한다. 앞뒤에 설명, 인사말, 코드블록 표시를 붙이지 않는다.

{{
  "type": "A, B, C 중 하나",
  "facts": {{
    "기준일": "YYYY-MM-DD",
    "사건": "한 문장 요약",
    "주체": [],
    "날짜": ["날짜 - 무슨 일"],
    "숫자": ["숫자 - 무엇의 숫자인지"],
    "인용": [{{"발언자": "", "내용": "원문 그대로"}}],
    "배경": ["연도 - 사건"],
    "출처": [{{"매체": "", "제목": "", "날짜": ""}}]
  }},
  "cards": [
{cards_json}
  ]
}}

# 팩트 부족 시 출력
{{"error": "팩트 부족", "facts": {{ 위와 같은 형식 }}}}

# 점검 목록 (출력 전에 스스로 확인하고, 점검 결과는 출력하지 않는다)
- 모든 숫자·날짜·인용이 <기사>에 그대로 있는가
- 2~{n}장 bullet이 각각 3개이고, 모두 15~28자인가
- 단어만 단독으로 쓴 bullet이 없는가
- 같은 숫자·사실이 두 장 이상에 나오지 않는가
- 모든 비율·금액에 "무엇의"가 있는가
- role이 유형별 역할 이름과 일치하는가 (양측 입장 → 숫자로 보기로 바꿨다면 role도 바꿨는가)
- ajae_mood가 카드 분위기와 맞는가, ajae_line이 {AJAE_LINE_MAX}자 이내인가
- 금지 표현과 "~습니다"체가 없는가
"""


# 이전 버전 호환용
STORYBOARD_SYSTEM_PROMPT = build_system_prompt(5)


# ---------------------------------------------------------------------------
# 2. 품질 검사
# ---------------------------------------------------------------------------

_UNIT_NUMBER_RE = re.compile(
    r"\d[\d,.]*\s*(?:%|퍼센트|세|살|억|조|만|천|달러|원|엔|위안|유로|배|곳|개|명|건|bp|포인트)"
)
_DIGITS_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _plain(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _count_facts(facts: dict[str, Any]) -> int:
    total = 0
    for key in ("주체", "날짜", "숫자", "인용", "배경"):
        val = facts.get(key)
        if isinstance(val, list):
            total += len([v for v in val if v])
    return total


def check_quality(data: dict[str, Any], article_text: str, panel_count: int) -> list[str]:
    """생성 결과를 규칙대로 검사해 고칠 점 목록(한국어)을 돌려준다. 빈 목록이면 통과."""
    issues: list[str] = []
    cards = data.get("cards") or []
    if len(cards) != panel_count:
        issues.append(f"카드가 {len(cards)}장이다. 정확히 {panel_count}장으로 맞춘다.")

    article_plain = re.sub(r"[\s,]", "", article_text or "")
    number_seen: dict[str, int] = {}
    bullet_seen: dict[str, int] = {}

    news_type = str(data.get("type") or "").strip().upper()[:1]
    expected_roles = ROLE_SETS.get(news_type, {}).get(panel_count, [])

    def role_ok(no: int, role: str) -> bool:
        if not expected_roles or no > len(expected_roles):
            return True
        expected = expected_roles[no - 1]
        if role == expected:
            return True
        if expected == "양측 입장" and role == "숫자로 보기":
            return True
        if expected == "숫자로 본 ○○" and role.startswith("숫자로 본") and "○" not in role:
            return True
        return False

    def check_banned(no: int, text: str) -> None:
        for word in BANNED_WORDS_CHECK:
            if word in text:
                issues.append(f"{no}장에 금지 표현 '{word}'이 있다. 이 뉴스의 구체적인 사실로 바꾼다.")

    def check_grounded(no: int, text: str) -> None:
        for raw in _DIGITS_RE.findall(text):
            digits = raw.replace(",", "")
            if len(digits.replace(".", "")) < 2:
                continue
            if digits not in article_plain:
                issues.append(
                    f"{no}장의 숫자 '{raw}'을(를) 기사 원문에서 그대로 찾을 수 없다. 기사 표기대로 고치거나 뺀다."
                )

    for idx, card in enumerate(cards):
        no = idx + 1
        title = str(card.get("title") or "").strip()
        role = str(card.get("role") or "").strip()

        if no == 1:
            subtitle = str(card.get("subtitle") or "").strip()
            if len(title) < 8:
                issues.append(
                    f"1장(표지) 제목 '{title}'이 키워드뿐이다. 누가 무엇을 했는지 드러나게 12~22자로 쓴다."
                )
            elif len(title) > 24:
                issues.append(f"1장(표지) 제목이 {len(title)}자로 길다. 22자 이내로 줄인다.")
            if not subtitle:
                issues.append("1장(표지) subtitle이 비어 있다. 제목과 합쳐 한 문장이 되게 쓴다.")
            elif len(subtitle) > 32:
                issues.append(f"1장(표지) subtitle이 {len(subtitle)}자로 길다. 30자 이내로 줄인다.")
            check_banned(no, f"{title} {subtitle}")
            check_grounded(no, f"{title} {subtitle}")
            continue

        if len(title) < 6:
            issues.append(f"{no}장 제목 '{title}'이 키워드뿐이다. 그 장의 결론을 12~22자로 쓴다.")
        elif len(title) > 24:
            issues.append(f"{no}장 제목이 {len(title)}자로 길다. 22자 이내로 줄인다.")

        bullets = [str(b).strip() for b in (card.get("bullets") or []) if str(b).strip()]
        if len(bullets) != 3:
            issues.append(f"{no}장 bullet이 {len(bullets)}개다. 정확히 3개로 맞춘다.")

        for b in bullets:
            n = len(b)
            if n < 13:
                issues.append(
                    f"{no}장 bullet '{b}'이 너무 짧다({n}자). '주어 + 무엇을/어떻게' 형태의 15~28자 완결 정보로 쓴다."
                )
            elif n > 32:
                issues.append(f"{no}장 bullet '{b}'이 {n}자로 길다. 28자 이내로 줄인다.")
            if re.search(r"(습니다|니다|했다|한다|이다)[.!]?$", b):
                issues.append(f"{no}장 bullet '{b}'이 문장체다. 명사형(~발표, ~예정, ~로)으로 끝낸다.")

            key = _plain(b)
            if key in bullet_seen:
                issues.append(f"{no}장 bullet '{b}'이 {bullet_seen[key]}장과 똑같다. 새 정보로 바꾼다.")
            else:
                bullet_seen[key] = no

            for tok in {_plain(t) for t in _UNIT_NUMBER_RE.findall(b)}:
                if tok in number_seen and number_seen[tok] != no:
                    issues.append(
                        f"'{tok}'이(가) {number_seen[tok]}장과 {no}장에 반복된다. 한 장에만 쓰고 다른 장은 새 정보로 바꾼다."
                    )
                else:
                    number_seen.setdefault(tok, no)

        if not role_ok(no, role):
            issues.append(
                f"{no}장 role '{role}'이 {news_type}형 구성과 다르다. '{expected_roles[no - 1]}' 역할에 맞게 다시 쓴다."
            )

        if role == "양측 입장" and not any("▸" in b for b in bullets):
            issues.append(
                f"{no}장 role이 '양측 입장'인데 입장 대비(A ▸ / B ▸)가 없다. 대비할 당사자가 없으면 role을 '숫자로 보기'로 바꾼다."
            )

        check_banned(no, " ".join([title, *bullets]))
        check_grounded(no, " ".join([title, *bullets]))

        if no == len(cards):
            comment = str(card.get("comment") or "").strip()
            if not comment:
                issues.append(f"{no}장 comment(메타아재 한마디)가 비어 있다.")
            else:
                if len(comment) > 28:
                    issues.append(f"{no}장 comment가 {len(comment)}자로 길다. 25자 이내로 줄인다.")
                if re.search(r"(하자|합시다|해야 한다|하세요)[.!\"']?$", comment):
                    issues.append(f"{no}장 comment '{comment}'이 교훈·권유형이다. 이 뉴스의 사실을 넣은 한 줄 관점으로 바꾼다.")
                check_banned(no, comment)
            if not str(card.get("sources") or "").strip():
                issues.append(f"{no}장 sources(출처)가 비어 있다. 매체명 · 날짜를 쓴다.")

    # 메타아재 표정·말풍선
    all_text = " ".join(
        " ".join([str(c.get("title") or ""), str(c.get("subtitle") or ""), *[str(b) for b in (c.get("bullets") or [])]])
        for c in cards
    )
    tragic = bool(_TRAGIC_WORDS_RE.search(all_text))
    for idx, card in enumerate(cards):
        no = idx + 1
        mood = str(card.get("ajae_mood") or "").strip()
        line = str(card.get("ajae_line") or "").strip()
        if mood and mood not in AJAE_MOODS:
            issues.append(f"{no}장 ajae_mood '{mood}'은 쓸 수 없다. {', '.join(AJAE_MOODS)} 중에서 고른다.")
        if tragic and mood in ("기쁨", "놀람"):
            issues.append(f"{no}장 ajae_mood '{mood}'이 별세·사고 뉴스 분위기와 맞지 않는다. 추모·슬픔·진지 중에서 고른다.")
        if len(line) > AJAE_LINE_MAX + 2:
            issues.append(f"{no}장 ajae_line이 {len(line)}자로 길다. {AJAE_LINE_MAX}자 이내로 줄인다.")

    # 같은 문장이 여러 번 지적되지 않도록 순서 유지 중복 제거
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# 3. 정규화 (웹 스튜디오 / 렌더러 호환 구조)
# ---------------------------------------------------------------------------

def _default_layout(idx: int, total: int) -> str:
    if idx == 0:
        return "cover"
    if idx == total - 1:
        return "outro"
    return ["glass", "editorial", "darkroom"][(idx - 1) % 3]


def _sanitize_tag(text: str) -> str:
    return re.sub(r"[^\w가-힣]", "", text or "")


def _normalize_studio_payload(raw_data: dict[str, Any], news_title: str) -> dict[str, Any]:
    """{"type", "facts", "cards"} 스키마를 웹 스튜디오/렌더러 호환 구조로 정규화한다."""
    facts = raw_data.get("facts") or {}
    cards = raw_data.get("cards") or raw_data.get("storyboard") or []
    total = len(cards)

    cover = cards[0] if cards else {}
    category = str(cover.get("category") or cover.get("tag") or "오늘의 이슈").strip()
    is_finance = any(w in category for w in FINANCE_CATEGORY_WORDS)

    normalized_panels: list[dict[str, Any]] = []
    for idx, c in enumerate(cards):
        no = idx + 1
        role = str(c.get("role") or ("표지" if no == 1 else f"카드 {no}")).strip()
        title = str(c.get("title") or c.get("headline") or "").strip()
        subtitle = str(c.get("subtitle") or c.get("sub_headline") or "").strip()
        raw_bullets = c.get("bullets") if isinstance(c.get("bullets"), list) else (c.get("points") or [])
        bullets = [str(b).strip() for b in raw_bullets if str(b).strip()]
        comment = str(c.get("comment") or c.get("ajae_comment") or "").strip()
        sources = str(c.get("sources") or "").strip()
        disclaimer = str(c.get("disclaimer") or "").strip()
        if no == total and is_finance and not disclaimer:
            disclaimer = DEFAULT_DISCLAIMER
        image_hint = str(c.get("image_hint") or c.get("image_prompt") or "editorial still life").strip()
        mood_ko = str(c.get("ajae_mood") or "").strip()
        ajae_mood = AJAE_MOODS.get(mood_ko, mood_ko if mood_ko in AJAE_MOODS.values() else "smile")
        ajae_line = str(c.get("ajae_line") or "").strip()[: AJAE_LINE_MAX + 2]

        # 강조어는 그 카드에 실제로 있는 말만 남긴다
        card_text = " ".join([title, subtitle, *bullets])
        raw_hl = c.get("highlight") if isinstance(c.get("highlight"), list) else []
        highlight = [str(h).strip() for h in raw_hl if str(h).strip() and str(h).strip() in card_text][:2]

        normalized_panels.append(
            {
                "panel_number": no,
                "no": no,
                "card_type": "cover" if no == 1 else "summary",
                "layout": c.get("layout") or _default_layout(idx, total),
                "role": role,
                "tag": category if no == 1 else role,
                "category": category,
                "stage": category if no == 1 else f"{no:02d} {role}",
                "headline": title,
                "title": title,
                "sub_headline": subtitle,
                "subtitle": subtitle,
                "points": bullets,
                "bullets": bullets,
                "highlight": highlight,
                "ajae_comment": comment,
                "comment": comment,
                "sources": sources,
                "disclaimer": disclaimer,
                "ajae_mood": ajae_mood,
                "ajae_line": ajae_line,
                "image_subject": str(c.get("image_subject") or "").strip(),
                "image_subject_en": str(c.get("image_subject_en") or "").strip(),
                "image_hint": image_hint,
                "image_prompt": image_hint,
                "scene_direction": f"{role} · {title}",
            }
        )

    series_title = (
        (normalized_panels[0]["title"] if normalized_panels else "") or facts.get("사건") or news_title
    )[:28]

    # 인스타그램 캡션: 표지 → 각 장 제목 → 한마디 → 출처 → 고지
    caption_lines: list[str] = []
    if normalized_panels:
        first = normalized_panels[0]
        caption_lines.append(f"📌 {first['title']}")
        if first["subtitle"]:
            caption_lines.append(first["subtitle"])
        caption_lines.append("")
        for p in normalized_panels[1:]:
            if p["title"]:
                caption_lines.append(f"✔️ {p['title']}")
        last = normalized_panels[-1]
        if last["comment"]:
            caption_lines.extend(["", f"💬 메타아재 한마디: {last['comment']}"])
        if last["sources"]:
            caption_lines.append(f"🗞️ 출처: {last['sources']}")
        if last["disclaimer"]:
            caption_lines.append(f"※ {last['disclaimer']}")
    else:
        caption_lines.append(f"📌 {news_title}")
    caption = raw_data.get("caption") or "\n".join(caption_lines).strip()

    tags = raw_data.get("hashtags")
    if not tags:
        tags = ["#메타아재", "#카드뉴스", "#뉴스정리"]
        cat_tag = _sanitize_tag(category)
        if cat_tag:
            tags.insert(1, f"#{cat_tag}")
        subjects = facts.get("주체") if isinstance(facts.get("주체"), list) else []
        for subj in subjects[:2]:
            t = _sanitize_tag(str(subj))
            if 2 <= len(t) <= 15 and f"#{t}" not in tags:
                tags.append(f"#{t}")

    return {
        "type": raw_data.get("type", ""),
        "facts": facts,
        "cards": cards,
        "series_title": series_title,
        "caption": caption,
        "hashtags": tags,
        "storyboard": normalized_panels,
    }


# ---------------------------------------------------------------------------
# 4. LLM 호출
# ---------------------------------------------------------------------------

def _extract_json_text(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    return match.group(0) if match else text


def _parse_json(raw_text: str) -> dict[str, Any]:
    text = _extract_json_text(raw_text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 흔한 실수(끝 쉼표) 한 번 보정
        return json.loads(re.sub(r",\s*([}\]])", r"\1", text))


def _is_configured(value: str) -> bool:
    return bool(value) and "여기에_" not in value


def _get_genai_client(api_key: str | None = None):
    from google import genai
    from google.genai import types

    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not _is_configured(key):
        return None
    timeout_sec = int(os.getenv("GEMINI_TIMEOUT_SEC", "120") or "120")
    return genai.Client(
        api_key=key,
        http_options=types.HttpOptions(
            timeout=timeout_sec * 1000,
            # 모델을 여러 개 돌아가며 시도하므로 한 모델당 재시도는 짧게
            retry_options=types.HttpRetryOptions(
                attempts=int(os.getenv("GEMINI_RETRY_ATTEMPTS", "2") or "2"),
                initial_delay=2.0,
                max_delay=10.0,
                http_status_codes=[429, 500, 502, 503, 504],
            ),
        ),
    )


def _gemini_caller(client, model_name: str) -> Callable[[str, str], dict[str, Any]]:
    def call(system_prompt: str, user_input: str) -> dict[str, Any]:
        from google.genai import types

        response = client.models.generate_content(
            model=model_name,
            contents=user_input,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.3,
                response_mime_type="application/json",
            ),
        )
        text = response.text or ""
        if not text.strip():
            raise RuntimeError("Gemini가 빈 응답을 돌려줬습니다 (안전 필터 또는 토큰 한도).")
        return _parse_json(text)

    return call


def _cloudflare_caller(account_id: str, api_token: str, model: str) -> Callable[[str, str], dict[str, Any]]:
    def call(system_prompt: str, user_input: str) -> dict[str, Any]:
        url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_token}"},
            json={
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_input},
                ],
                "temperature": 0.3,
                "max_tokens": 4096,
                "response_format": {"type": "json_object"},
            },
            timeout=120,
        )
        if not resp.ok:
            raise RuntimeError(f"{model}: {resp.status_code} {resp.text[:300]}")
        result_obj = (resp.json() or {}).get("result") or {}
        raw_resp = result_obj.get("response")
        return raw_resp if isinstance(raw_resp, dict) else _parse_json(str(raw_resp or ""))

    return call


_MODEL_CACHE: dict[str, list[str]] | None = None
_DEFAULT_FALLBACK_MODELS = ["gemini-2.5-flash-lite", "gemini-2.5-flash"]


def _list_models(client) -> dict[str, list[str]]:
    """내 API 키로 쓸 수 있는 flash / flash-lite / gemma 모델 목록 (한 번만 조회)."""
    global _MODEL_CACHE
    if _MODEL_CACHE is not None:
        return _MODEL_CACHE
    flash, lite, gemma = [], [], []
    try:
        for m in client.models.list(config={"page_size": 200}):
            name = str(getattr(m, "name", "") or "").split("/")[-1]
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            if re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash", name):
                flash.append(name)
            elif re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash-lite", name):
                lite.append(name)
            elif re.fullmatch(r"gemma-\d+n?-\d+b-it", name):
                gemma.append(name)
    except Exception:
        pass

    def ver(n: str) -> float:
        m = re.search(r"(?:gemini|gemma)-(\d+(?:\.\d+)?)", n)
        return float(m.group(1)) if m else 0.0

    def size(n: str) -> int:
        m = re.search(r"-(\d+)b-it", n)
        return int(m.group(1)) if m else 0

    _MODEL_CACHE = {
        "flash": sorted(set(flash), key=lambda n: -ver(n)),
        "lite": sorted(set(lite), key=lambda n: -ver(n)),
        "gemma": sorted(set(gemma), key=lambda n: (-ver(n), -size(n))),
    }
    return _MODEL_CACHE


def _gemini_fallback_models(client, primary: str) -> list[str]:
    """주 모델이 붐빌 때(503) 대신 쓸 Gemini 모델 목록.

    .env의 GEMINI_FALLBACK_MODELS(쉼표 구분)가 있으면 그대로 쓴다.
    없으면 같은 계열(최신 flash)이 한꺼번에 붐비는 경우가 많아서
    lite → 이전 세대 flash → 다른 flash 순으로 섞어서 최대 5개를 고른다.
    """
    env = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
    if env:
        return [m.strip() for m in env.split(",") if m.strip() and m.strip() != primary]

    models = _list_models(client)
    flash = [m for m in models["flash"] if m != primary]
    lite = [m for m in models["lite"] if m != primary]
    if not flash and not lite:
        return [m for m in _DEFAULT_FALLBACK_MODELS if m != primary]

    ordered: list[str] = []
    if lite:
        ordered.append(lite[0])                      # 최신 lite
    if flash:
        ordered.append(flash[-1])                    # 가장 이전 세대 flash (붐비는 최신 계열과 분리)
    for a, b in zip(lite[1:] + [""] * 5, flash[:-1] + [""] * 5):
        ordered.extend(x for x in (a, b) if x)
    seen: list[str] = []
    for m in ordered:
        if m not in seen:
            seen.append(m)
    return seen[:5]


def _gemma_caller(client, model_name: str) -> Callable[[str, str], dict[str, Any]]:
    """Gemma는 시스템 지시·JSON 모드를 지원하지 않아 프롬프트를 합쳐 보내고 응답에서 JSON을 꺼낸다."""
    def call(system_prompt: str, user_input: str) -> dict[str, Any]:
        from google.genai import types

        response = client.models.generate_content(
            model=model_name,
            contents=f"{system_prompt}\n\n{user_input}",
            config=types.GenerateContentConfig(temperature=0.3),
        )
        text = response.text or ""
        if not text.strip():
            raise RuntimeError("Gemma가 빈 응답을 돌려줬습니다.")
        return _parse_json(text)

    return call


def _available_callers(api_key: str | None = None):
    """(mode, 표시용 모델명, 호출 함수)를 앞에서부터 하나씩 내준다.

    순서: ① .env의 Gemini 모델 → ② (붐비면) 다른 Gemini flash 모델 최대 3개
          → ③ ALLOW_LLM_FALLBACK=1일 때만 Cloudflare Llama 70B
    ②는 ①이 실패했을 때만 조회한다 (generator라서 필요할 때만 실행됨).
    ②.5 그래도 안 되면 같은 키로 쓰는 Gemma 모델 (ALLOW_GEMMA_FALLBACK=0이면 생략)
    """
    client = _get_genai_client(api_key)
    if client is not None:
        model = os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        yield ("gemini", model, _gemini_caller(client, model))
        for fb in _gemini_fallback_models(client, model):
            yield ("gemini", fb, _gemini_caller(client, fb))
        # 마지막 수단: 같은 API 키로 쓰는 Gemma (용량이 따로라 Gemini가 붐벼도 되는 경우가 많음, 품질은 조금 낮음)
        if os.getenv("ALLOW_GEMMA_FALLBACK", "1").strip() not in ("0", "false", "no"):
            gemma = _list_models(client)["gemma"]
            if gemma:
                yield ("gemma", gemma[0], _gemma_caller(client, gemma[0]))

    # Cloudflare 대체 모델은 무료 사용량(하루 10,000 뉴런)을 크게 써서 AI 이미지 몫이 줄어들므로 기본은 끔
    allow_fallback = os.getenv("ALLOW_LLM_FALLBACK", "0").strip() not in ("0", "false", "False", "no", "")
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if allow_fallback and _is_configured(account_id) and _is_configured(api_token):
        cf_model = os.getenv("CLOUDFLARE_TEXT_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast").strip()
        yield ("cloudflare", f"Cloudflare {cf_model.split('/')[-1]}", _cloudflare_caller(account_id, api_token, cf_model))


def _friendly_failure(errors: list[str]) -> str:
    """API 오류를 사람이 읽기 쉬운 안내로 바꾼다."""
    joined = " ".join(errors)
    tips = []
    if any(k in joined for k in ("503", "UNAVAILABLE", "high demand", "overloaded")):
        tips.append("Gemini 서버가 지금 붐벼서 응답을 못 받았어요(503). 보통 잠깐이면 풀리니 1~2분 뒤 다시 생성해 주세요.")
    if "RESOURCE_EXHAUSTED" in joined or ("429" in joined and "gemini" in joined.lower() and "4006" not in joined):
        tips.append("Gemini 무료 사용량(분당·하루 한도)을 넘었어요. 1분쯤 뒤에 다시 시도하고, 계속되면 내일 다시 시도해 주세요.")
    if "4006" in joined or "daily free allocation" in joined:
        tips.append("Cloudflare는 오늘 무료 사용량(하루 10,000 뉴런)을 다 썼어요. 하루 단위로 초기화돼요.")
    if any(k in joined for k in ("API key not valid", "API_KEY_INVALID", "PERMISSION_DENIED")):
        tips.append("Gemini API 키가 잘못됐거나 권한이 없어요. .env의 GEMINI_API_KEY를 확인해 주세요.")
    if not tips:
        tips.append("AI 원고 생성에 실패했어요. 잠시 후 다시 시도해 주세요.")
    return " ".join(tips)


def _build_repair_input(article_input: str, previous: dict[str, Any], issues: list[str]) -> str:
    issue_lines = "\n".join(f"- {i}" for i in issues)
    return (
        f"{article_input}\n\n"
        f"<이전 결과>\n{json.dumps(previous, ensure_ascii=False)}\n</이전 결과>\n\n"
        f"<고칠 점>\n{issue_lines}\n</고칠 점>\n\n"
        "위 <고칠 점>을 모두 고쳐서 같은 형식의 JSON 전체를 다시 출력한다. "
        "고칠 점에 없는 부분은 그대로 둔다. <기사>에 없는 내용은 여전히 쓰지 않는다."
    )


def _run_with_caller(
    call: Callable[[str, str], dict[str, Any]],
    system_prompt: str,
    article_input: str,
    article_text: str,
    panel_count: int,
) -> tuple[dict[str, Any], list[str]]:
    data = call(system_prompt, article_input)
    if data.get("error") or not data.get("cards"):
        facts = data.get("facts") or {}
        raise InsufficientFactsError(
            f"기사에서 뽑은 팩트가 부족합니다 (팩트 {_count_facts(facts)}개).", facts
        )
    if _count_facts(data.get("facts") or {}) < max(4, MIN_FACTS.get(panel_count, 8) - 3):
        raise InsufficientFactsError(
            f"기사에서 뽑은 팩트가 부족합니다 (팩트 {_count_facts(data.get('facts') or {})}개).",
            data.get("facts") or {},
        )

    issues = check_quality(data, article_text, panel_count)
    if issues:
        try:
            repaired = call(system_prompt, _build_repair_input(article_input, data, issues))
            if repaired.get("cards") and not repaired.get("error"):
                repaired_issues = check_quality(repaired, article_text, panel_count)
                if len(repaired_issues) <= len(issues):
                    data, issues = repaired, repaired_issues
        except Exception:
            pass
    return data, issues


def generate_storyboard(
    news_title: str,
    news_summary: str,
    panel_count: int = 5,
    api_key: str | None = None,
    article_text: str | None = None,
) -> dict[str, Any]:
    """<기사> 묶음을 받아 facts + 카드 JSON을 만들고 품질 검사·1회 재작성까지 마친 결과를 돌려준다.

    article_text: news_collector.collect_article_bundle()["text"]. 없으면 제목+요약으로 만든다.
    """
    n = panel_count if panel_count in (4, 5, 6) else 5
    body = article_text or f"[기사 1] 제목: {news_title}\n{news_summary}"
    article_input = f"<기사>\n{body}\n</기사>"
    system_prompt = build_system_prompt(n)

    errors: list[str] = []
    tried_any = False
    rounds = max(1, int(os.getenv("GEMINI_BUSY_RETRY_ROUNDS", "2") or "2"))
    wait_sec = int(os.getenv("GEMINI_BUSY_WAIT_SEC", "20") or "20")

    for round_no in range(rounds):
        round_errors: list[str] = []
        for mode, label, call in _available_callers(api_key):
            tried_any = True
            try:
                data, issues = _run_with_caller(call, system_prompt, article_input, body, n)
            except InsufficientFactsError:
                raise
            except Exception as exc:
                round_errors.append(f"{label}: {exc}")
                short = "붐빔(503)" if "503" in str(exc) else str(exc)[:80]
                print(f"[원고] {label} 실패: {short} → 다음 모델 시도", flush=True)
                continue

            normalized = _normalize_studio_payload(data, news_title)
            normalized["mode"] = mode
            normalized["used_model"] = label
            warnings = list(issues)
            if errors or round_errors:
                warnings.insert(0, f"기본 모델이 붐벼서 {label}(으)로 대신 작성했어요.")
            if mode == "gemma":
                warnings.insert(0, f"Gemini가 모두 붐벼서 Gemma({label})가 작성했어요. 문장을 한 번 더 확인해 주세요.")
            elif mode != "gemini":
                reason = f" (Gemini 오류: {'; '.join((errors + round_errors))[:200]})" if (errors or round_errors) else " (Gemini API 키 없음)"
                warnings.insert(0, f"Gemini 대신 대체 모델({label})이 작성했습니다. 품질이 낮을 수 있어요.{reason}")
            normalized["quality_warnings"] = warnings
            return normalized

        errors.extend(round_errors)
        if not tried_any:
            return build_demo_storyboard(news_title, news_summary, n)
        busy = round_errors and all(
            any(k in e for k in ("503", "UNAVAILABLE", "high demand", "overloaded", "429", "RESOURCE_EXHAUSTED"))
            for e in round_errors
        )
        if busy and round_no < rounds - 1:
            print(f"[원고] 모든 모델이 붐벼서 {wait_sec}초 기다렸다가 한 바퀴 더 시도합니다", flush=True)
            time.sleep(wait_sec)  # 모두 붐빌 때는 잠깐 기다렸다가 한 바퀴 더
            continue
        break

    raise RuntimeError(_friendly_failure(errors) + " (상세: " + " / ".join(e[:120] for e in errors[-6:]) + ")")


def build_demo_storyboard(news_title: str, news_summary: str, panel_count: int = 5) -> dict[str, Any]:
    """API 키 미설정 시 카드 구조를 미리 확인하는 데모 데이터."""
    n = panel_count if panel_count in (4, 5, 6) else 5
    roles = ROLE_SETS["A"][n]
    cards: list[dict[str, Any]] = [
        {
            "no": 1,
            "role": "표지",
            "category": "데모",
            "title": news_title[:22],
            "subtitle": "API 키를 넣으면 기사 팩트로 채워져요",
            "highlight": [],
            "image_hint": "busy newsroom with reporters at dusk",
        }
    ]
    for no, role in enumerate(roles[1:], start=2):
        card = {
            "no": no,
            "role": role,
            "title": f"{role} 카드 미리보기",
            "bullets": [
                "실제 생성 시 기사 속 날짜·주체가 들어감",
                "숫자는 무엇의 숫자인지 기준과 함께",
                "장마다 겹치지 않는 새 정보만 배치",
            ],
            "highlight": [],
            "image_hint": "newspaper and coffee on desk",
        }
        if no == n:
            card.update({"comment": "팩트는 차분하게, 숫자로 확인!", "sources": "데모 · 미리보기"})
        cards.append(card)
    normalized = _normalize_studio_payload({"type": "A", "facts": {}, "cards": cards}, news_title)
    normalized["mode"] = "demo"
    normalized["used_model"] = "데모 모드"
    normalized["quality_warnings"] = ["GEMINI_API_KEY가 없어 데모 카드를 보여줍니다."]
    return normalized


# ---------------------------------------------------------------------------
# 5. 배경 이미지 생성
# ---------------------------------------------------------------------------

def build_image_prompt(image_hint: str) -> str:
    """image_hint로 보도사진 스타일 프롬프트를 만든다 (실존 인물·군중 장면 허용).

    메타아재 캐릭터는 이미지 생성 모델이 매번 다르게 그리므로, 여기서는 넣지 않고
    카드를 그릴 때 실제 캐릭터 이미지(static/assets/meta_ajae_cutout.png)를 합성한다.
    """
    hint = (image_hint or "modern global economy newsroom").strip()
    return (
        f"Editorial documentary news photography of {hint}, realistic photojournalism style, "
        "natural dramatic lighting, shallow depth of field, clean composition, "
        "no cartoon character, no text, no letters, no logo, no watermark."
    )


def _generate_image_cloudflare(clean_prompt: str) -> str | None:
    """Cloudflare Workers AI 무료 FLUX 모델로 배경 이미지를 생성한다."""
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not _is_configured(account_id) or not _is_configured(api_token):
        return None

    model = os.getenv("CLOUDFLARE_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell").strip()
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    headers = {"Authorization": f"Bearer {api_token}"}

    resp = requests.post(url, headers=headers, json={"prompt": clean_prompt, "steps": 4}, timeout=40)
    if not resp.ok:
        raise RuntimeError(f"Cloudflare Workers AI 이미지 생성 실패: {resp.status_code} {resp.text[:300]}")

    content_type = resp.headers.get("content-type", "")
    if "application/json" in content_type:
        data = resp.json()
        b64_img = (data.get("result") or {}).get("image")
        if b64_img:
            return f"data:image/png;base64,{b64_img}"
        return None

    img = Image.open(BytesIO(resp.content)).convert("RGB")
    buf = BytesIO()
    img.save(buf, format="PNG")
    b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/png;base64,{b64_img}"


def generate_panel_image_base64(
    image_hint: str,
    api_key: str | None = None,
) -> str | None:
    """image_hint(영어 장면 묘사)로 보도사진 스타일 배경 이미지를 생성한다."""
    clean_prompt = build_image_prompt(image_hint)

    provider = os.getenv("IMAGE_GEN_PROVIDER", "cloudflare").strip().lower()
    if provider == "cloudflare":
        return _generate_image_cloudflare(clean_prompt)

    client = _get_genai_client(api_key)
    if client is None:
        return None

    from google.genai import types

    image_model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image").strip()

    if image_model.lower().startswith("imagen"):
        result = client.models.generate_images(
            model=image_model,
            prompt=clean_prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio="1:1",
                output_mime_type="image/png",
            ),
        )
        if result.generated_images:
            img_bytes = result.generated_images[0].image.image_bytes
            b64 = base64.b64encode(img_bytes).decode("utf-8")
            return f"data:image/png;base64,{b64}"
        return None

    response = client.models.generate_content(
        model=image_model,
        contents=clean_prompt,
        config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
    )

    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        parts = getattr(getattr(cand, "content", None), "parts", None) or []
        for part in parts:
            inline = getattr(part, "inline_data", None)
            if inline and getattr(inline, "data", None):
                raw_bytes = inline.data
                if isinstance(raw_bytes, str):
                    b64 = raw_bytes
                else:
                    img = Image.open(BytesIO(raw_bytes)).convert("RGB")
                    buf = BytesIO()
                    img.save(buf, format="PNG")
                    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                return f"data:image/png;base64,{b64}"

    return None
