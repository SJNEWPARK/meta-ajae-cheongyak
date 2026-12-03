"""청약·임대 공고 4컷 카드 (1080x1350, 인스타 세로형).

1컷 돈      : 분양가 vs 주변 실거래 · 납부 일정 · 대출/필요 현금
2컷 자격    : 공급 구성(특공/일반) · 1순위(또는 무순위) 자격 · 전매/실거주/재당첨 · 인근 가점·경쟁률
3컷 입지    : 역·초등학교·마트·병원 거리 · 단지 규모/브랜드 · 평면(주택형) 구성
4컷 일정    : 모집공고일(자격 기준일) → 접수 → 발표(같은 날 발표 단지 경고) → 계약 → 입주
임대 공고는 1·2컷이 '보증금 vs 주변 전세', '소득·자산 자격'으로 바뀐다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from services.card_renderer import _load_circular_avatar, _paste_meta_char

from .common import md, money, parse_date, today_kst, ym_text
from .location import walk_min

W, H = 1080, 1350
BG = (247, 244, 238)
WHITE = (255, 255, 255)
INK = (17, 24, 39)
SUB = (55, 65, 81)
MUTED = (107, 114, 128)
LINE = (229, 231, 235)
PURPLE = (124, 58, 237)
PURPLE_D = (76, 29, 149)
PURPLE_L = (237, 233, 254)
YELLOW = (250, 204, 21)
YELLOW_L = (254, 249, 195)
GREEN = (22, 163, 74)
GREEN_L = (220, 252, 231)
RED = (220, 38, 38)
RED_L = (254, 226, 226)
GRAY_BAR = (203, 213, 225)
HEAD_TOP = (15, 23, 42)
HEAD_BOT = (55, 48, 163)

BOLD_FONTS = [
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 1),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", 1),
    ("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", 0),
    ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 6),
    ("C:/Windows/Fonts/malgunbd.ttf", 0),
]
REG_FONTS = [
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 1),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 1),
    ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", 0),
    ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 0),
    ("C:/Windows/Fonts/malgun.ttf", 0),
]
_FONT_CACHE: dict[tuple[int, bool], Any] = {}


def font(size: int, bold: bool = True):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for path, idx in (BOLD_FONTS if bold else REG_FONTS) + BOLD_FONTS:
        if Path(path).exists():
            try:
                f = ImageFont.truetype(path, size=size, index=idx)
                _FONT_CACHE[key] = f
                return f
            except Exception:
                try:
                    f = ImageFont.truetype(path, size=size)
                    _FONT_CACHE[key] = f
                    return f
                except Exception:
                    continue
    f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


class Card:
    def __init__(self) -> None:
        self.img = Image.new("RGBA", (W, H), BG + (255,))
        self.d = ImageDraw.Draw(self.img)

    # ---------------------------------------------------------------- 글자
    def tw(self, s: str, size: int, bold: bool = True) -> int:
        return int(self.d.textlength(s, font=font(size, bold)))

    def text(self, xy, s: str, size: int, color=INK, bold: bool = True, anchor: str = "la") -> int:
        self.d.text(xy, s, font=font(size, bold), fill=color, anchor=anchor)
        return self.tw(s, size, bold)

    def wrap(self, s: str, max_w: int, size: int, bold: bool = True) -> list[str]:
        f = font(size, bold)
        lines: list[str] = []
        for para in str(s or "").split("\n"):
            cur = ""
            for word in para.split(" "):
                test = f"{cur} {word}".strip()
                if self.d.textlength(test, font=f) <= max_w:
                    cur = test
                    continue
                if cur:
                    lines.append(cur)
                if self.d.textlength(word, font=f) > max_w:
                    chunk = ""
                    for ch in word:
                        if self.d.textlength(chunk + ch, font=f) > max_w:
                            lines.append(chunk)
                            chunk = ch
                        else:
                            chunk += ch
                    cur = chunk
                else:
                    cur = word
            if cur:
                lines.append(cur)
        return lines

    def fit(self, s: str, max_w: int, max_lines: int, size: int, min_size: int, bold: bool = True) -> tuple[list[str], int]:
        while True:
            lines = self.wrap(s, max_w, size, bold)
            if len(lines) <= max_lines or size <= min_size:
                break
            size -= 2
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while len(last) > 1 and self.tw(last + "…", size, bold) > max_w:
                last = last[:-1]
            lines[-1] = last + "…"
        return lines, size

    def para(self, x: int, y: int, s: str, max_w: int, size: int, color=INK, bold: bool = False,
             max_lines: int = 2, min_size: int | None = None, gap: float = 1.32) -> int:
        lines, sz = self.fit(s, max_w, max_lines, size, min_size or size, bold)
        lh = int(sz * gap)
        for i, line in enumerate(lines):
            self.text((x, y + i * lh), line, sz, color, bold)
        return y + len(lines) * lh

    def one(self, s: str, max_w: int, size: int, min_size: int, bold: bool = True) -> tuple[str, int]:
        while size > min_size and self.tw(s, size, bold) > max_w:
            size -= 1
        while len(s) > 1 and self.tw(s, size, bold) > max_w:
            s = s[:-2] + "…"
        return s, size

    # ---------------------------------------------------------------- 도형
    def panel(self, x0: int, y0: int, x1: int, y1: int, fill=WHITE, radius: int = 28, outline=None) -> None:
        shadow = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle([x0, y0 + 4, x1, y1 + 4], radius=radius, fill=(15, 23, 42, 22))
        self.img.alpha_composite(shadow)
        self.d = ImageDraw.Draw(self.img)
        self.d.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill, outline=outline, width=2 if outline else 0)

    def pill(self, x: int, y: int, s: str, size: int, bg, fg, pad_x: int = 18, pad_y: int = 8, bold: bool = True,
             outline=None) -> int:
        w = self.tw(s, size, bold) + pad_x * 2
        h = size + pad_y * 2 + 4
        self.d.rounded_rectangle([x, y, x + w, y + h], radius=h // 2, fill=bg, outline=outline, width=2 if outline else 0)
        self.text((x + pad_x, y + pad_y - 1), s, size, fg, bold)
        return x + w

    def section(self, x: int, y: int, title: str, right: str | None = None, right_ok: bool | None = None, x1: int = W - 64) -> int:
        self.d.rounded_rectangle([x, y + 6, x + 10, y + 42], radius=5, fill=PURPLE)
        self.text((x + 24, y), title, 34, INK)
        if right:
            bg, fg = (GREEN_L, GREEN) if right_ok else ((241, 245, 249), MUTED)
            w = self.tw(right, 21) + 32
            self.pill(x1 - w, y + 6, right, 21, bg, fg, pad_x=16, pad_y=6)
        return y + 56

    def icon(self, cx: int, cy: int, s: str, bg=PURPLE, fg=WHITE, r: int = 24) -> None:
        self.d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=bg)
        self.text((cx, cy - 1), s, 22 if len(s) == 1 else 18, fg, True, anchor="mm")

    def check(self, cx: int, cy: int, ok: bool = True) -> None:
        r = 15
        self.d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=PURPLE if ok else (148, 163, 184))
        self.d.line([(cx - 7, cy), (cx - 2, cy + 6), (cx + 8, cy - 6)], fill=WHITE, width=4, joint="curve")

    def gradient(self, y0: int, y1: int, top=HEAD_TOP, bot=HEAD_BOT) -> None:
        for y in range(y0, y1):
            t = (y - y0) / max(1, y1 - y0 - 1)
            c = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
            self.d.line([(0, y), (W, y)], fill=c)
        # 은은한 대각선 무늬
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        for i in range(-y1, W, 46):
            ld.line([(i, y1), (i + (y1 - y0), y0)], fill=(255, 255, 255, 10), width=14)
        self.img.alpha_composite(layer.crop((0, 0, W, H)), (0, 0))
        self.d = ImageDraw.Draw(self.img)

    def ajae(self, right_x: int, bottom_y: int, height: int, mood: str, clip_bottom: int) -> None:
        _paste_meta_char(self.img, right_x, bottom_y, height, clip_box=(0, 0, W, clip_bottom), mood_key=mood)
        self.d = ImageDraw.Draw(self.img)

    def save(self, path: Path, sample: bool = False) -> None:
        if sample:
            layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ld = ImageDraw.Draw(layer)
            for y in range(120, H, 300):
                ld.text((W // 2, y), "예시 데이터 · 실제 공고 아님", font=font(54), fill=(220, 38, 38, 70), anchor="mm")
            self.img.alpha_composite(layer.rotate(-18, resample=Image.Resampling.BICUBIC))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.img.convert("RGB").save(path, format="PNG", optimize=True)


# ====================================================================== 공통 머리·꼬리

TYPE_BADGE = {
    "무순위(줍줍)": "무순위 줍줍",
    "APT 민영": "아파트 분양",
    "공공분양": "공공분양",
    "임의공급": "임의공급",
    "신혼희망타운": "신혼희망타운",
    "공공지원민간임대": "공공지원 민간임대",
}


def badge_text(n: dict[str, Any]) -> str:
    cat = n.get("category") or ""
    return TYPE_BADGE.get(cat, cat[:10] or ("분양" if n.get("kind") == "sale" else "임대"))


def display_name(n: dict[str, Any]) -> str:
    """'2026-2차 신내의료안심주택 잔여세대 입주자 모집공고(26. 11. 30.)' → '2026-2차 신내의료안심주택 잔여세대'"""
    import re as _re

    name = (n.get("name") or n.get("title") or "").strip()
    name = _re.sub(r"\(\s*\d{2,4}[.\-/]\s*\d{1,2}[.\-/]\s*\d{1,2}\.?\s*(공고)?\)\s*$", "", name).strip()
    name = _re.sub(r"\s*예비\s*입주자\s*모집\s*공고(?:문)?$", " 예비입주자 모집", name).strip()
    name = _re.sub(r"\s*입주자\s*모집\s*공고(?:문)?$", "", name).strip()
    name = _re.sub(r"\s*모집\s*공고(?:문)?$", "", name).strip()
    name = _re.sub(r"\s*공고(?:문)?$", "", name).strip()
    return name or (n.get("name") or "")


def region_text(n: dict[str, Any]) -> str:
    r = n.get("region") or {}
    parts = [r.get("sido"), r.get("sigungu"), r.get("dong")]
    return " ".join(p for p in parts if p) or "수도권"


def schedule_line(n: dict[str, Any]) -> str:
    from .sources import receipt_window

    s, e = receipt_window(n)
    if s and e and s != e:
        return f"접수 {md(s)}~{md(e)}"
    if e:
        return f"접수 {md(e)}" if s else f"마감 {md(e)}"
    ann = (n.get("dates") or {}).get("announce")
    return f"공고 {md(ann)}" if ann else "일정은 공고문 확인"


def hero(c: Card, n: dict[str, Any], mood: str) -> None:
    c.gradient(0, 330)
    x = 56
    x = c.pill(x, 44, badge_text(n), 28, YELLOW, INK) + 12
    x = c.pill(x, 44, region_text(n), 26, None, WHITE, outline=(255, 255, 255)) + 12
    c.ajae(W - 28, 330, 236, mood, 330)
    name = display_name(n)
    lines, sz = c.fit(name, 700, 1, 64, 50)
    if c.tw(lines[0], sz) > 700 or lines[0].endswith("…"):
        lines, sz = c.fit(name, 700, 2, 54, 40)
    y = 112
    lh = int(sz * 1.18)
    for i, line in enumerate(lines):
        c.text((56, y + i * lh), line, sz, WHITE)
    y_sub = max(236, y + len(lines) * lh + 18)
    total = n.get("supply_total")
    sub1 = " · ".join(x for x in (f"공급 {total:,}세대" if total else "", schedule_line(n)) if x)
    win = (n.get("dates") or {}).get("winner")
    mv = (n.get("dates") or {}).get("move_in")
    sub2 = " · ".join(x for x in (f"발표 {md(win)}" if win else "", f"입주 {ym_text(mv)}" if mv else "") if x)
    s1, z1 = c.one(sub1, 700, 31 if y_sub < 250 else 27, 22, bold=True)
    c.text((56, y_sub), s1, z1, (233, 226, 255))
    if sub2:
        s2, z2 = c.one(sub2, 700, 26 if y_sub < 250 else 23, 18, bold=False)
        c.text((56, min(y_sub + z1 + 14, 296)), s2, z2, (196, 181, 253), bold=False)


def small_header(c: Card, step: int, title: str, n: dict[str, Any], mood: str) -> None:
    c.gradient(0, 200)
    c.ajae(W - 36, 200, 176, mood, 200)
    x = c.pill(56, 36, f"{step}/4", 24, YELLOW, INK, pad_x=16, pad_y=6) + 12
    c.pill(x, 36, badge_text(n), 22, None, WHITE, pad_x=14, pad_y=6, outline=(255, 255, 255))
    t, sz = c.one(title, 720, 52, 40)
    c.text((56, 86), t, sz, WHITE)
    name, nz = c.one(f"{display_name(n)} · {region_text(n)}", 720, 26, 20, bold=False)
    c.text((56, 150), name, nz, (199, 210, 254), bold=False)


def tip_and_footer(c: Card, step: int, tip: str, sources: str) -> None:
    y = 1206
    c.d.rounded_rectangle([40, y, W - 40, y + 66], radius=33, fill=PURPLE_L, outline=(196, 181, 253), width=2)
    av = _load_circular_avatar(52)
    if av:
        c.img.paste(av, (52, y + 7), av)
        c.d = ImageDraw.Draw(c.img)
    t, sz = c.one(f"메타아재: {tip}", W - 200, 28, 20)
    c.text((118, y + 33), t, sz, PURPLE_D, anchor="lm")
    s, z = c.one(f"출처 {sources} · 정보 제공용, 청약 권유 아님 · 공고문 최종 확인", W - 300, 19, 15, bold=False)
    c.text((48, 1300), s, z, MUTED, bold=False, anchor="lm")
    c.text((W - 48, 1300), f"@metamon.zip  {step}/4", 22, PURPLE_D, anchor="rm")


def sources_text(n: dict[str, Any], market: dict[str, Any] | None) -> str:
    parts = [n.get("source") or ""]
    if market and market.get("ok"):
        parts.append("국토부 실거래가")
    return "·".join(p for p in parts if p)


# ====================================================================== 1컷: 돈

def _bar_row(c: Card, y: int, label: str, sub: str, price: float | None, base: float | None,
             base_label: str, diff_pct: int | None, scale: float, price_label: str = "분양",
             base_n: int | None = None) -> None:
    c.text((64, y + 6), label, 34)
    if sub:
        c.text((64, y + 50), sub, 20, MUTED, bold=False)
    x0, max_w = 214, 560
    for i, (val, color, name) in enumerate(((price, PURPLE, price_label), (base, GRAY_BAR, base_label))):
        yy = y + 4 + i * 40
        if val:
            w = max(36, int(max_w * val / scale))
            c.d.rounded_rectangle([x0, yy, x0 + w, yy + 32], radius=10, fill=color)
            txt = f"{name} {money(val)}" if i == 0 or not base_n else f"{name} {money(val)} · {base_n}건"
            tw = c.tw(txt, 24)
            if w > tw + 24:
                c.text((x0 + 14, yy + 2), txt, 24, WHITE if i == 0 else INK)
            else:
                c.text((x0 + w + 10, yy + 2), txt, 24, PURPLE_D if i == 0 else SUB)
        else:
            c.text((x0, yy + 4), f"{name} 정보 없음", 22, MUTED, bold=False)
    if diff_pct is not None:
        good = diff_pct < 0
        bg, fg = (GREEN_L, GREEN) if good else (RED_L, RED)
        s = f"{diff_pct:+d}%"
        w = c.tw(s, 36) + 32
        c.d.rounded_rectangle([W - 64 - w, y + 6, W - 64, y + 62], radius=18, fill=bg)
        c.text((W - 64 - w / 2, y + 33), s, 36, fg, anchor="mm")
        c.text((W - 64 - w / 2, y + 78), "주변 대비", 18, MUTED, bold=False, anchor="mm")


def card_money_sale(c: Card, n: dict[str, Any], a: dict[str, Any], market: dict[str, Any] | None) -> str:
    # --- A. 분양가 vs 주변 실거래
    c.panel(40, 350, W - 40, 736)
    y = c.section(64, 370, "분양가 vs 주변 실거래")
    items = (market or {}).get("items") or []
    from .market import unit_groups

    groups = unit_groups(n.get("units") or [])
    rows = []
    for g in groups:
        it = next((i for i in items if i["label"] == g["label"]), {})
        sale = it.get("sale") or {}
        rows.append((g, sale.get("median"), sale.get("n"), it.get("diff_pct")))
    if market and market.get("basis"):
        y = c.para(64, y - 6, market["basis"], W - 128, 21, MUTED, max_lines=2, min_size=17) + 10
    elif groups:
        reason = (market or {}).get("reason") or "실거래가 API 연결 후 자동 표시"
        y = c.para(64, y - 6, f"주변 실거래: {reason}", W - 128, 21, MUTED, max_lines=2, min_size=17) + 10
    if not rows:
        c.para(64, y + 20, "주택형별 분양가는 공고문에서 확인하세요 (API에 가격 없음)", W - 128, 28, SUB, max_lines=2)
    else:
        scale = max([r[0].get("price") or 0 for r in rows] + [r[1] or 0 for r in rows] + [1]) * 1.08
        row_h = min(104, (730 - y) // max(1, len(rows)))
        for g, base, cnt, diff in rows:
            sub = f"{g['count']}세대" if g.get("count") else ""
            _bar_row(c, y, g["label"], sub, g.get("price"), base, "주변", diff, scale, base_n=cnt)
            y += row_h

    # --- B. 납부 일정
    pay = a.get("payment") or {}
    main = a.get("main_unit")
    c.panel(40, 752, W - 40, 944)
    title = f"납부 일정 · {main['label']} 최고가 기준" if main and main.get("price") else "납부 일정"
    y = c.section(64, 768, title, right=pay.get("source", "")[:12], right_ok=pay.get("source") == "공고문")
    segs = [("계약금", pay.get("contract_pct"), pay.get("contract"), PURPLE_D),
            ("중도금", pay.get("middle_pct"), pay.get("middle"), PURPLE),
            ("잔금", pay.get("balance_pct"), pay.get("balance"), YELLOW)]
    segs = [s for s in segs if s[1]]
    x, total_w = 64, W - 128
    for i, (name, pct, amt, color) in enumerate(segs):
        w = int(total_w * pct / 100)
        if i == len(segs) - 1:
            w = 64 + total_w - x
        c.d.rounded_rectangle([x, y, x + w - 4, y + 30], radius=10, fill=color)
        x += w
    col_w = total_w // max(1, len(segs))
    for i, (name, pct, amt, color) in enumerate(segs):
        cx = 64 + i * col_w
        c.d.ellipse([cx, y + 48, cx + 16, y + 64], fill=color, outline=(148, 163, 184) if color == YELLOW else None)
        extra = f" · {pay['middle_count']}회" if (name == "중도금" and pay.get("middle_count")) else ""
        c.text((cx + 24, y + 42), f"{name} {pct}%{extra}", 22, SUB, bold=False)
        if amt:
            c.text((cx + 24, y + 72), money(amt), 32, INK)

    # --- C. 대출·현금
    loan = a.get("loan") or {}
    c.panel(40, 960, W - 40, 1196)
    y = c.section(64, 976, "대출·현금 체크", right=f"{a.get('basis_date', '')} 규정 기준", right_ok=False)
    mid_doc = a.get("middle_loan_doc") or {}
    if mid_doc:
        mid = " · ".join(x for x in (mid_doc.get("group_loan") and f"집단대출 {mid_doc['group_loan']}",
                                    mid_doc.get("interest"), mid_doc.get("note")) if x)
    else:
        gap = loan.get("middle_gap_pct")
        mid = (f"규제지역 LTV {loan.get('ltv')}% → 중도금 중 {gap}%p는 내 돈" if gap else loan.get("middle_text", ""))
    c.icon(88, y + 18, "중")
    c.para(124, y + 2, mid, W - 200, 25, SUB, max_lines=1, min_size=19)
    y += 46
    c.icon(88, y + 18, "잔")
    if loan.get("max_loan"):
        cap = f" · 한도 {money(loan['cap'])}" if loan.get("cap") else ""
        line = f"잔금대출 LTV {loan['ltv']}%{cap} → 최대 {money(loan['max_loan'])}"
    else:
        line = f"잔금대출 LTV {loan.get('ltv', '-')}% · 수도권 한도 최대 6억 (가격 구간별)"
    c.para(124, y + 2, line, W - 200, 25, SUB, max_lines=1, min_size=19)
    y += 46
    c.icon(88, y + 22, "현", bg=YELLOW, fg=INK)
    if loan.get("cash_need"):
        c.text((124, y), "필요 현금(추정)", 26, INK)
        c.text((340, y - 8), f"약 {money(loan['cash_need'])}", 44, PURPLE_D)
        c.para(124, y + 44, "무주택·첫 집 아님 가정, 소득(DSR)에 따라 대출 더 줄 수 있음", W - 200, 19, MUTED, max_lines=1, min_size=15)
    else:
        c.para(124, y + 6, "필요 현금: 주택형별 분양가 확인 후 계산 (공고문)", W - 200, 25, SUB, max_lines=1)
    tip = f"현금 {money(loan['cash_need'])}은 있어야 해요!" if loan.get("cash_need") else "자금 계획부터 세워요!"
    return tip


def card_money_rent(c: Card, n: dict[str, Any], a: dict[str, Any], market: dict[str, Any] | None) -> str:
    c.panel(40, 350, W - 40, 830)
    y = c.section(64, 370, "보증금·월세 vs 주변 전세")
    rents = [r for r in (n.get("rents") or []) if r.get("deposit")]
    items = (market or {}).get("items") or []
    if market and market.get("basis"):
        y = c.para(64, y - 6, market["basis"], W - 128, 21, MUTED, max_lines=2, min_size=17) + 10
    if not rents:
        units = [u for u in n.get("units") or [] if u.get("price")]
        rents = [{"type": u["type"], "area": u.get("area"), "deposit": u["price"], "monthly": None} for u in units]
    if not rents:
        c.para(64, y + 20, "보증금·월 임대료는 공고문의 '임대조건' 표에서 확인하세요", W - 128, 28, SUB, max_lines=2)
        c.para(64, y + 110, "(이 공고는 API에 금액이 없어 공고문을 읽지 못하면 비워 둡니다)", W - 128, 22, MUTED, bold=False)
    else:
        rents = sorted(rents, key=lambda r: (r.get("area") or 0))[:4]
        bases = []
        for r in rents:
            it = next((i for i in items if r.get("area") and abs(i["area"] - r["area"]) < 2), {})
            bases.append((it.get("jeonse") or {}).get("median"))
        scale = max([r["deposit"] for r in rents] + [b or 0 for b in bases] + [1]) * 1.08
        row_h = min(104, (815 - y) // max(1, len(rents)))
        for r, base in zip(rents, bases):
            label = f"{int(r['area'])}㎡" if r.get("area") else ((r.get("type") or "")[:6] or "보증금")
            sub = f"월 {money(r['monthly'])}" if r.get("monthly") else ""
            diff = round((r["deposit"] - base) / base * 100) if base else None
            _bar_row(c, y, label, sub, r["deposit"], base, "주변 전세", diff, scale, price_label="보증금")
            y += row_h
    loan = a.get("loan") or {}
    c.panel(40, 846, W - 40, 1190)
    y = c.section(64, 864, "보증금 마련 체크")
    rows = [
        ("보", loan.get("rent_note", "")),
        ("전", (a.get("limits") or {}).get("conversion", "")),
        ("기", f"임대 기간: {(a.get('limits') or {}).get('lease_term', '공고문 확인')}"),
        ("세", "보증금은 계약금(일부) → 잔금 순서로 납부, 일정은 공고문"),
    ]
    for ch, s in rows:
        c.icon(88, y + 18, ch)
        c.para(124, y + 2, s, W - 200, 25, SUB, max_lines=1, min_size=18)
        y += 70
    return "보증금 마련 계획부터!"


# ====================================================================== 2컷: 자격

def card_eligibility(c: Card, n: dict[str, Any], a: dict[str, Any], extra: dict[str, Any]) -> str:
    units = n.get("units") or []
    special: dict[str, int] = {}
    general = 0
    for u in units:
        general += u.get("general") or 0
        for k, v in (u.get("special_breakdown") or {}).items():
            special[k] = special.get(k, 0) + v
        if not u.get("special_breakdown") and u.get("special"):
            special["특별공급"] = special.get("특별공급", 0) + u["special"]
    total = general + sum(special.values())

    # --- A. 공급 구성
    c.panel(40, 220, W - 40, 432)
    y = c.section(64, 238, "공급 구성", right=f"총 {total:,}세대" if total else None, right_ok=True)
    if a.get("unranked"):
        cnt = n.get("supply_total") or total
        c.para(64, y - 4, f"무순위 {cnt or '-'}세대 · 특별공급 없음 · 추첨으로 당첨자 선정", W - 128, 30, INK, bold=True, max_lines=1, min_size=22)
        chips = [f"{u['type']} {(u.get('general') or 0) + (u.get('special') or 0)}세대" for u in units if (u.get('general') or u.get('special'))]
        if chips:
            x, yy = 64, y + 52
            for chip in chips[:6]:
                w = c.tw(chip, 22) + 36
                if x + w > W - 64:
                    break
                c.pill(x, yy, chip, 22, PURPLE_L, PURPLE_D, pad_x=18, pad_y=6)
                x += w + 10
        c.para(64, y + 104, "청약가점과 상관없이 무작위 추첨 → 자격만 맞으면 누구나 같은 확률", W - 128, 22, MUTED, max_lines=1, min_size=17)
    elif total:
        palette = [PURPLE_D, PURPLE, (139, 92, 246), (167, 139, 250), (196, 181, 253), (221, 214, 254), (99, 102, 241), (129, 140, 248)]
        parts = sorted(special.items(), key=lambda kv: -kv[1]) + [("일반", general)]
        x, bw = 64, W - 128
        for i, (k, v) in enumerate(parts):
            if not v:
                continue
            w = max(6, int(bw * v / total))
            color = GRAY_BAR if k == "일반" else palette[i % len(palette)]
            c.d.rectangle([x, y, min(x + w, 64 + bw), y + 40], fill=color)
            x += w
        c.d.rounded_rectangle([64, y, 64 + bw, y + 40], radius=12, outline=WHITE, width=3)
        y += 56
        chips = [f"{k} {v}" for k, v in parts if v]
        x = 64
        for i, chip in enumerate(chips):
            k = chip.split(" ")[0]
            color = GRAY_BAR if k == "일반" else palette[i % len(palette)]
            w = c.tw(chip, 22) + 48
            if x + w > W - 64:
                x, y = 64, y + 44
            c.d.ellipse([x, y + 10, x + 16, y + 26], fill=color)
            c.text((x + 22, y + 2), chip, 22, SUB)
            x += w
    elif n.get("rents"):
        sup = n.get("supply_total")
        c.para(64, y - 4, f"공급 {sup:,}세대" if sup else "공급 세대수: 공고문 확인", W - 128, 30, INK, bold=True, max_lines=1)
        x, yy = 64, y + 52
        for r in [r for r in n["rents"] if r.get("deposit")][:5]:
            lab = f"{int(r['area'])}㎡" if r.get("area") else (r.get("type") or "")[:6]
            chip = f"{lab} 보증금 {money(r['deposit'])}" + (f" · 월 {money(r['monthly'])}" if r.get("monthly") else "")
            w = c.tw(chip, 22) + 36
            if x + w > W - 64:
                break
            c.pill(x, yy, chip, 22, PURPLE_L, PURPLE_D, pad_x=18, pad_y=6)
            x += w + 10
    else:
        c.para(64, y + 10, "주택형별 공급 세대수는 공고문에서 확인하세요", W - 128, 28, SUB)

    # --- B. 자격 체크
    el = a.get("eligibility") or {}
    title = {"무순위": "무순위(줍줍) 자격", "1순위": "1순위 자격 체크", "임대": "신청 자격"}.get(el.get("mode"), "자격")
    c.panel(40, 448, W - 40, 842)
    y = c.section(64, 466, title, right="모집공고일 기준", right_ok=False)
    rows = (el.get("rows") or [])[:5]
    dep = el.get("deposit")
    heights = [32 * len(c.fit(v, W - 320, 2, 25, 19, False)[0]) for _, v in rows]
    room = (826 - (60 if dep else 0)) - y
    gap = max(22, min(48, (room - sum(heights)) // max(1, len(rows))))
    for (label, value), h in zip(rows, heights):
        c.check(82, y + 20)
        c.text((110, y + 4), label, 26, PURPLE_D)
        c.para(250, y + 4, value, W - 320, 25, SUB, max_lines=2, min_size=19)
        y += h + gap
    if dep:
        y = max(y, 770)
        s = f"예치금({el.get('deposit_area')}): 서울 {dep['서울']} · 인천 {dep['인천']} · 경기 {dep['경기']}만원 (내 주소지 기준)"
        c.d.rounded_rectangle([64, y + 2, W - 64, y + 46], radius=12, fill=YELLOW_L)
        s, z = c.one(s, W - 160, 22, 16)
        c.text((80, y + 24), s, z, INK, anchor="lm")

    # --- C. 규제
    lim = a.get("limits") or {}
    c.panel(40, 858, W - 40, 1062)
    y = c.section(64, 876, "규제 체크" if n.get("kind") == "sale" else "임대 조건")
    if n.get("kind") == "sale":
        tiles = [
            ("전매제한", lim.get("resale", "-"), lim.get("resale_src", "")),
            ("실거주 의무", lim.get("residence", "-"), "전세 가능" if not lim.get("residence_has") else "전세 제한"),
            ("재당첨 제한", lim.get("rewin", "-"), "당첨 시 적용"),
        ]
    else:
        conv = str(lim.get("conversion") or "")
        if "불가" in conv:
            conv_short = "불가"
        elif "가능" in conv:
            pct = re.search(r"(\d+)\s*%", conv)
            conv_short = f"가능(최대 {pct.group(1)}%)" if pct else "가능"
        else:
            conv_short = "공고문 확인"
        lease = str(lim.get("lease_term") or "-")
        lease_main = re.split(r"[(（]", lease)[0].strip() or lease
        lease_sub = re.search(r"[(（](.*?)[)）]", lease)
        tiles = [
            ("임대 기간", lease_main, (lease_sub.group(1) if lease_sub else "재계약 조건 공고문")),
            ("보증금↔월세 전환", conv_short, "상호 전환 여부"),
            ("전대·양도", "금지", "적발 시 계약 해지"),
        ]
    tw_ = (W - 128 - 32) // 3
    for i, (lab, val, sub) in enumerate(tiles):
        x0 = 64 + i * (tw_ + 16)
        c.d.rounded_rectangle([x0, y, x0 + tw_, y + 112], radius=18, fill=PURPLE_L)
        c.text((x0 + tw_ // 2, y + 22), lab, 22, MUTED, bold=False, anchor="mm")
        v, vz = c.one(str(val), tw_ - 20, 40, 22)
        c.text((x0 + tw_ // 2, y + 62), v, vz, PURPLE_D, anchor="mm")
        s, sz = c.one(str(sub), tw_ - 20, 19, 14, bold=False)
        c.text((x0 + tw_ // 2, y + 96), s, sz, MUTED, bold=False, anchor="mm")

    # --- D. 경쟁률·가점
    c.panel(40, 1078, W - 40, 1190)
    c.text((64, 1092), "인근 단지 가점·경쟁률" if (n.get("kind") == "sale" and not a.get("unranked")) else "당첨자 선정 방식", 26, INK)
    near = extra.get("nearby") or []
    if a.get("unranked") or n.get("kind") == "rent":
        msg = "추첨이라 가점 커트라인 없음 · 인기 단지는 경쟁률 수천 대 1도" if a.get("unranked") else "임대는 소득·순위·추첨으로 선정 (가점제 아님)"
        c.para(64, 1134, msg, W - 128, 23, SUB, bold=False, max_lines=2, min_size=18)
    elif near:
        y = 1130
        for p in near[:2]:
            sc = p.get("score") or {}
            bits = [f"{p['name'][:14]}({(p.get('announce') or '')[2:7].replace('-', '.')})"]
            if sc:
                bits.append(f"{sc['type']} 최저 {sc['min']:.0f}점")
            if p.get("max_rate"):
                bits.append(f"최고 {p['max_rate']:.0f}:1")
            s, z = c.one(" · ".join(bits), W - 128, 23, 17, bold=False)
            c.text((64, y), s, z, SUB, bold=False)
            y += 30
    else:
        reason = extra.get("nearby_reason") or "청약홈 경쟁률 API 연결 시 자동 표시"
        c.para(64, 1134, reason, W - 128, 22, MUTED, bold=False, max_lines=2, min_size=17)
    if a.get("unranked"):
        return "통장 없어도 OK, 대신 무주택!"
    return "모집공고일 기준으로 자격 체크!"


# ====================================================================== 3컷: 입지·상품성

def card_location(c: Card, n: dict[str, Any], a: dict[str, Any], loc: dict[str, Any] | None, builder_info: dict[str, Any]) -> str:
    from .common import rules

    cfg = rules()
    c.panel(40, 220, W - 40, 640)
    y = c.section(64, 238, "입지 프리미엄", right=(loc or {}).get("provider") and f"{loc['provider']} · 직선거리", right_ok=False)
    rows = [("역", "지하철역", "station", cfg["station_walk_m"], "역세권"),
            ("학", "초등학교", "school", cfg["school_walk_m"], "도보 통학권"),
            ("마", "대형마트", "mart", 1000, "마트 가까움"),
            ("병", "병원", "hospital", 1500, "병원 가까움")]
    tip = "입지는 현장 확인이 최고!"
    if not loc or loc.get("error") or not any(loc.get(k) for _, _, k, _, _ in rows):
        if loc is None:
            msg = "위치 정보를 찾지 못했어요 (주소가 공고문에만 있는 경우)"
        else:
            msg = "주변 시설 정보를 가져오지 못했어요. 카카오 키(KAKAO_REST_API_KEY)를 넣으면 역·학교 거리가 정확히 나와요"
        c.para(64, y + 20, msg, W - 128, 26, SUB, max_lines=3)
    else:
        for ch, label, key, walk_m, badge in rows:
            it = loc.get(key)
            c.icon(92, y + 30, ch, r=28)
            c.text((136, y + 4), label, 21, MUTED, bold=False)
            if it:
                nm, z = c.one(it["name"], 470, 30, 22)
                c.text((136, y + 30), nm, z, INK)
                m = it["m"]
                dist = f"{m:,}m" if m < 1000 else f"{m / 1000:.1f}km"
                c.text((W - 64, y + 10), dist, 32, PURPLE_D, anchor="ra")
                c.text((W - 64, y + 50), f"도보 약 {walk_min(m)}분" if m <= 2000 else "차량 이동", 20, MUTED, bold=False, anchor="ra")
                if m <= walk_m:
                    bx = 136 + c.tw(nm, z) + 14
                    if bx < 760:
                        c.pill(bx, y + 33, badge, 18, GREEN_L, GREEN, pad_x=10, pad_y=4)
                if key == "station" and m <= 800:
                    tip = f"{it['name']} 걸어서 {walk_min(m)}분!"
            else:
                c.text((136, y + 30), "반경 안에서 찾지 못함", 26, MUTED, bold=False)
            y += 84
        if not loc.get("precise"):
            c.text((64, 612), "※ 정확한 주소를 못 찾아 동네 중심 기준 (대략)", 19, RED, bold=False)

    # --- B. 단지 규모·브랜드
    c.panel(40, 656, W - 40, 852)
    y = c.section(64, 674, "단지 규모·브랜드")
    half = (W - 128 - 16) // 2
    tot = n.get("total_households")
    sup = n.get("supply_total")
    c.d.rounded_rectangle([64, y, 64 + half, y + 106], radius=18, fill=PURPLE_L)
    big = tot or sup
    c.text((84, y + 14), "총 세대수" if tot else "공급 세대수", 21, MUTED, bold=False)
    c.text((84, y + 44), f"{big:,}세대" if big else "공고문 확인", 38, PURPLE_D)
    if big and big >= cfg["large_complex_households"]:
        c.pill(64 + half - 118, y + 12, "대단지", 20, YELLOW, INK, pad_x=14, pad_y=5)
    elif tot and sup and tot != sup:
        c.text((64 + half - 20, y + 16), f"이번 공급 {sup:,}", 20, MUTED, bold=False, anchor="ra")
    x1 = 64 + half + 16
    c.d.rounded_rectangle([x1, y, W - 64, y + 106], radius=18, fill=PURPLE_L)
    has_builder = bool(builder_info.get("builder") or n.get("builder"))
    label = "시공사" if has_builder else ("사업주체" if n.get("kind") == "sale" else "공급기관")
    c.text((x1 + 20, y + 14), label, 21, MUTED, bold=False)
    who = builder_info.get("builder") or n.get("builder") or n.get("provider") or "공고문 확인"
    s, z = c.one(who, half - 40, 32, 20)
    c.text((x1 + 20, y + 46), s, z, INK)
    if builder_info.get("brand"):
        c.pill(W - 64 - c.tw(builder_info["brand"], 18) - 40, y + 12, builder_info["brand"], 18, YELLOW, INK, pad_x=12, pad_y=5)

    # --- C. 평면 구성
    c.panel(40, 868, W - 40, 1190)
    units = [u for u in (n.get("units") or []) if u.get("area")]
    y = c.section(64, 886, "평면 구성 (주택형별 세대수)" if units or n.get("kind") == "sale" else "주택형별 임대 조건")
    if units:
        agg: dict[str, dict[str, Any]] = {}
        for u in units:
            k = u["type"]
            g = agg.setdefault(k, {"area": u["area"], "count": 0})
            g["count"] += (u.get("general") or 0) + (u.get("special") or 0)
        items = sorted(agg.items(), key=lambda kv: kv[1]["area"])
        if len(items) > 6:
            merged: dict[str, dict[str, Any]] = {}
            for k, g in items:
                kk = f"{int(g['area'])}㎡"
                m = merged.setdefault(kk, {"area": g["area"], "count": 0})
                m["count"] += g["count"]
            items = sorted(merged.items(), key=lambda kv: kv[1]["area"])[:6]
        mx = max(g["count"] for _, g in items) or 1
        row_h = max(34, min(60, (1120 - y) // max(1, len(items))))
        fz = 28 if row_h >= 52 else 24
        bar_h = min(34, row_h - 14)
        for k, g in items:
            nat = 80 <= g["area"] <= 86
            c.text((64, y + (row_h - fz) // 2 - 4), k, fz, PURPLE_D if nat else INK)
            w = int(600 * g["count"] / mx)
            top = y + (row_h - bar_h) // 2
            c.d.rounded_rectangle([210, top, 210 + max(8, w), top + bar_h], radius=8, fill=PURPLE if nat else GRAY_BAR)
            c.text((224 + max(8, w), y + (row_h - 24) // 2 - 3), f"{g['count']}세대" + ("  국민평형" if nat else ""), 24, PURPLE_D if nat else SUB)
            y += row_h
    elif [r for r in n.get("rents") or [] if r.get("area")]:
        rows_ = sorted([r for r in n["rents"] if r.get("area")], key=lambda r: r["area"])[:4]
        for r in rows_:
            nat = 80 <= r["area"] <= 86
            c.text((64, y), f"{int(r['area'])}㎡", 28, PURPLE_D if nat else INK)
            info = f"보증금 {money(r['deposit'])}" if r.get("deposit") else ""
            if r.get("monthly"):
                info += f" · 월 {money(r['monthly'])}"
            c.text((210, y + 2), info, 26, SUB, bold=False)
            y += 46
    else:
        c.para(64, y + 6, "주택형(면적)별 구성은 공고문 확인", W - 128, 26, SUB)
        y += 50
    lay = builder_info.get("layout")
    if lay:
        s, z = c.one(f"구조: {lay} (공고문)", W - 160, 24, 17)
        c.d.rounded_rectangle([64, 1132, W - 64, 1176], radius=14, fill=YELLOW_L)
        c.text((84, 1154), s, z, INK, anchor="lm")
    else:
        s, z = c.one("판상형/타워형·Bay 구조는 견본주택·홈페이지에서 확인", W - 128, 22, 16, bold=False)
        c.text((64, 1144), s, z, MUTED, bold=False)
    return tip


# ====================================================================== 4컷: 일정

def timeline_events(n: dict[str, Any], same_day: list[str]) -> list[dict[str, Any]]:
    d = n.get("dates") or {}

    def rng(v):
        if not v:
            return None
        if isinstance(v, (list, tuple)):
            s, e = v[0], (v[1] if len(v) > 1 else None)
            if s and e and s != e:
                return f"{md(s)}~{md(e, False)}", s, e
            return md(s or e), (s or e), (s or e)
        return md(v), v, v

    ev = []

    def add(key, label, note="", tone="normal"):
        r = rng(d.get(key))
        if r:
            t = today_kst()
            ds, de = parse_date(r[1]), parse_date(r[2])
            if ds and de and ds <= t <= de and key not in ("announce", "winner"):
                note = ("지금 진행 중 · " + note) if note else "지금 진행 중"
                tone = "now" if tone == "normal" else tone
            ev.append({"date": r[0], "sort": r[1], "end": r[2], "label": label, "note": note, "tone": tone})

    add("announce", "입주자 모집공고", "★ 자격 기준일 (나이·거주기간·무주택·통장)", "star")
    add("special", "특별공급 접수")
    if d.get("rank1_local"):
        extra = " · ".join(x for x in (
            d.get("rank1_gg") and f"경기 {md(d['rank1_gg'][0], False)}",
            d.get("rank1_etc") and f"기타 {md(d['rank1_etc'][0], False)}") if x)
        add("rank1_local", "1순위 (해당지역)", extra)
    elif d.get("rank1_etc"):
        add("rank1_etc", "1순위")
    add("rank2_local", "2순위")
    add("general", "일반공급 접수" if d.get("special") else "무순위 접수")
    add("receipt", "청약 접수")
    if not any(d.get(k) for k in ("special", "rank1_local", "rank1_etc", "general", "receipt")):
        add("deadline", "공고 마감", "접수 기간은 공고문 확인")
    add("docs", "서류 제출·심사")
    note = ("같은 날 발표: " + ", ".join(x[:10] for x in same_day) + " → 중복 청약 시 부적격") if same_day else "발표일 같은 단지에 중복 청약하면 부적격"
    add("winner", "당첨자 발표", note, "warn" if same_day else "normal")
    add("contract", "계약")
    mv = d.get("move_in")
    if mv:
        ev.append({"date": ym_text(mv), "sort": f"{mv}-28", "end": f"{mv}-28", "label": "입주 예정", "note": "지금 사는 집 전월세 만기와 맞춰 보세요", "tone": "home"})
    ev.sort(key=lambda e: e["sort"] or "9999")
    return ev


def card_schedule(c: Card, n: dict[str, Any], a: dict[str, Any], same_day: list[str]) -> str:
    ev = timeline_events(n, same_day)
    c.panel(40, 220, W - 40, 1010)
    y = c.section(64, 238, "청약 타임라인", right="지난 일정은 회색", right_ok=False)
    if not ev:
        c.para(64, y + 20, "일정이 공고문에만 있어요 → 아래 공고 보는 곳에서 확인", W - 128, 28, SUB)
    else:
        need = a.get("payment", {}).get("contract") if n.get("kind") == "sale" else None
        bottom = 900 if need else 990
        step = max(64, min(118, (bottom - y) // max(1, len(ev))))
        x_line = 292
        c.d.line([(x_line, y + 20), (x_line, y + step * (len(ev) - 1) + 20)], fill=(196, 181, 253), width=4)
        today = today_kst()
        for e in ev:
            past = (parse_date(e.get("end") or e["sort"]) or today) < today
            color = YELLOW if e["tone"] == "star" else (RED if e["tone"] == "warn" else (GREEN if e["tone"] in ("home", "now") else PURPLE))
            if past:
                color = (203, 213, 225)
            dt, dz = c.one(e["date"], 205, 28, 18)
            c.text((272, y + 6), dt, dz, MUTED if past else INK, anchor="ra")
            c.d.ellipse([x_line - 13, y + 7, x_line + 13, y + 33], fill=color, outline=WHITE, width=3)
            c.text((320, y + 2), e["label"], 30, MUTED if past else INK)
            if e["note"]:
                s, z = c.one(e["note"], W - 400, 21, 15, bold=False)
                c.text((320, y + 42), s, z, RED if e["tone"] == "warn" else (GREEN if e["tone"] == "now" else MUTED), bold=False)
            y += step
        if need:
            main = a.get("main_unit") or {}
            c.d.rounded_rectangle([64, 914, W - 64, 990], radius=18, fill=YELLOW_L)
            c.text((88, 952), "계약 날 필요한 돈", 26, INK, anchor="lm")
            amt = f"계약금 약 {money(need)}"
            c.text((W - 88, 952), amt + (f" ({main.get('label')} 최고가)" if main.get("label") else ""), 26, PURPLE_D, anchor="rm")

    c.panel(40, 1026, W - 40, 1190)
    c.text((64, 1042), "공고문 보는 곳", 28, INK)
    where = {
        "청약홈": f"청약홈(applyhome.co.kr) › 청약일정 및 통계 › 분양정보/경쟁률 › '{display_name(n)[:18]}' 검색",
        "LH": "LH청약플러스(apply.lh.or.kr) › 분양·임대 공고문",
        "마이홈": "마이홈포털(myhome.go.kr) › 공공주택찾기 › 입주자 모집공고",
        "SH": "SH 인터넷청약(i-sh.co.kr) › 고객센터 › 공고 및 공지",
    }.get(n.get("source") or "", "공급기관 홈페이지")
    if "''" in where:
        where = where.replace("''", "")
    c.para(64, 1086, where, W - 128, 23, SUB, bold=False, max_lines=2, min_size=18)
    if n.get("phone"):
        c.text((64, 1150), f"문의 {n['phone']}", 22, PURPLE_D)
    if same_day:
        return "발표일 겹치면 하나만 넣기!"
    return "공고문 원문은 꼭 직접 확인!"


# ====================================================================== 묶어서 그리기

MOODS = {"money_big": "surprised", "money": "thinking", "elig": "serious", "loc": "smile", "sched": "happy"}


def render_all(n: dict[str, Any], a: dict[str, Any], market: dict[str, Any] | None, loc: dict[str, Any] | None,
               extra: dict[str, Any], out_dir: Path, sample: bool = False) -> list[Path]:
    paths = []
    src = sources_text(n, market)

    # 1컷
    c = Card()
    diff = None
    main = a.get("main_unit")
    if market and main:
        it = next((i for i in market.get("items") or [] if i["label"] == main["label"]), None)
        diff = it.get("diff_pct") if it else None
    hero(c, n, MOODS["money_big"] if (diff is not None and diff <= -20) else MOODS["money"])
    tip = card_money_sale(c, n, a, market) if n.get("kind") == "sale" else card_money_rent(c, n, a, market)
    tip_and_footer(c, 1, tip, src)
    p = out_dir / "1.png"
    c.save(p, sample)
    paths.append(p)

    # 2컷
    c = Card()
    small_header(c, 2, "당첨 가능성·청약 자격" if n.get("kind") == "sale" else "신청 자격·임대 조건", n, MOODS["elig"])
    tip = card_eligibility(c, n, a, extra)
    tip_and_footer(c, 2, tip, src)
    p = out_dir / "2.png"
    c.save(p, sample)
    paths.append(p)

    # 3컷
    c = Card()
    small_header(c, 3, "입지·상품성", n, MOODS["loc"])
    tip = card_location(c, n, a, loc, extra.get("builder_info") or {})
    tip_and_footer(c, 3, tip, src + ("·카카오맵" if (loc or {}).get("provider") == "카카오맵" else ("·OpenStreetMap" if loc and not loc.get("error") else "")))
    p = out_dir / "3.png"
    c.save(p, sample)
    paths.append(p)

    # 4컷
    c = Card()
    small_header(c, 4, "꼭 지켜야 할 일정", n, MOODS["sched"])
    tip = card_schedule(c, n, a, extra.get("same_day") or [])
    tip_and_footer(c, 4, tip, src)
    p = out_dir / "4.png"
    c.save(p, sample)
    paths.append(p)
    return paths
