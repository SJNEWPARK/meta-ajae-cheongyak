"""CLI 무인 자동 실행용 Pillow 1080x1080 에디토리얼 카드뉴스 합성 모듈 (표지 1 + 요약 N, 메타아재 단독)."""

from __future__ import annotations

import base64
import math
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/Library/Fonts/NanumGothicBold.ttf",
    "C:/Windows/Fonts/malgunbd.ttf",
    "C:/Windows/Fonts/malgun.ttf",
]

PROFILE_ASSET_PATH = Path(__file__).resolve().parent.parent / "static" / "assets" / "meta_ajae_profile.png"
AJAE_DIR = Path(__file__).resolve().parent.parent / "static" / "assets" / "ajae"
CHAR_ASSET_PATH = AJAE_DIR / "smile.png"

# 카드 분위기별 메타아재 연출 (웹 스튜디오 app.js의 AJAE_MOODS와 같은 값)
AJAE_MOODS = {
    "smile": {"face": "smile", "rot": -3, "dy": 0, "fx": []},
    "happy": {"face": "happy", "rot": 7, "dy": -16, "fx": ["sparkles"]},
    "surprised": {"face": "surprised", "rot": -8, "dy": -8, "fx": ["exclaim", "burst"]},
    "sad": {"face": "sad", "rot": 0, "dy": 12, "fx": ["tear", "gloom"]},
    "mourning": {"face": "serious", "rot": 0, "dy": 6, "fx": ["ribbon"]},
    "serious": {"face": "serious", "rot": -2, "dy": 0, "fx": []},
    "worried": {"face": "worried", "rot": 4, "dy": 6, "fx": ["sweat", "gloom"]},
    "angry": {"face": "angry", "rot": -5, "dy": 0, "fx": ["anger", "shake"]},
    "thinking": {"face": "thinking", "rot": 8, "dy": 0, "fx": ["question"]},
}


def _env_on(name: str, default: str = "1") -> bool:
    import os

    return os.getenv(name, default).strip() not in ("0", "false", "False", "no")


def _drop(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, color) -> None:
    draw.ellipse([x - r, y - r, x + r, y + r], fill=color)
    draw.polygon([(x - r * 0.92, y - r * 0.35), (x, y - r * 2.0), (x + r * 0.92, y - r * 0.35)], fill=color)
    draw.ellipse([x - r * 0.55, y - r * 0.45, x - r * 0.2, y + r * 0.2], fill=(255, 255, 255, 190))


def _star(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, color) -> None:
    pts = []
    for i in range(8):
        ang = math.pi / 4 * i - math.pi / 2
        rr = r if i % 2 == 0 else r * 0.32
        pts.append((x + math.cos(ang) * rr, y + math.sin(ang) * rr))
    draw.polygon(pts, fill=color)


def _draw_mood_fx(draw: ImageDraw.ImageDraw, fx: list[str], ox: float, oy: float, w: float, h: float) -> None:
    """캐릭터 왼쪽 위(ox, oy), 폭 w, 높이 h 기준으로 분위기 효과를 그린다."""
    lw = max(3, int(w * 0.018))
    X = lambda fx_: ox + w * fx_  # noqa: E731
    Y = lambda fy_: oy + h * fy_  # noqa: E731
    for name in fx:
        if name == "sparkles":
            _star(draw, X(0.06), Y(0.08), w * 0.075, (253, 224, 71, 255))
            _star(draw, X(0.93), Y(0.02), w * 0.055, (253, 224, 71, 255))
            _star(draw, X(0.99), Y(0.24), w * 0.035, (255, 255, 255, 255))
        elif name == "exclaim":
            font = _load_font(int(h * 0.24))
            draw.text((X(0.84), Y(-0.1)), "!!", font=font, fill=(253, 224, 71, 255), stroke_width=lw, stroke_fill=(17, 24, 39, 255))
        elif name == "burst":
            for fx_, fy_, a in ((0.16, 0.06, -0.9), (0.3, -0.02, -1.2), (0.5, -0.05, -1.57)):
                x0, y0 = X(fx_), Y(fy_)
                draw.line([(x0, y0), (x0 + math.cos(a) * w * 0.07, y0 + math.sin(a) * w * 0.07)], fill=(253, 224, 71, 255), width=lw)
        elif name == "tear":
            _drop(draw, X(0.645), Y(0.4), w * 0.026, (125, 211, 252, 255))
        elif name == "sweat":
            _drop(draw, X(0.83), Y(0.15), w * 0.04, (125, 211, 252, 255))
        elif name == "gloom":
            for fx_ in (0.34, 0.5, 0.66):
                pts = [(X(fx_) + math.sin(i * 1.1) * w * 0.012, Y(-0.16) + h * 0.12 * i / 12) for i in range(13)]
                draw.line(pts, fill=(148, 163, 184, 220), width=max(2, int(lw * 0.8)), joint="curve")
        elif name == "ribbon":
            # 근조 리본: 웹 스튜디오와 같은 베지어 경로를 점으로 근사
            cx, cy, r = X(0.29), Y(0.66), w * 0.06

            def bez(p0, p1, p2, p3, n=16):
                return [
                    (
                        (1 - t) ** 3 * p0[0] + 3 * (1 - t) ** 2 * t * p1[0] + 3 * (1 - t) * t**2 * p2[0] + t**3 * p3[0],
                        (1 - t) ** 3 * p0[1] + 3 * (1 - t) ** 2 * t * p1[1] + 3 * (1 - t) * t**2 * p2[1] + t**3 * p3[1],
                    )
                    for t in (i / n for i in range(n + 1))
                ]

            cross = (cx, cy + r * 0.55)
            top = (cx, cy - r * 1.7)
            pts = [(cx - r * 0.9, cy + r * 2.4), cross]
            pts += bez(cross, (cx + r * 0.9, cy - r * 0.9), (cx + r * 0.7, cy - r * 1.7), top)
            pts += bez(top, (cx - r * 0.7, cy - r * 1.7), (cx - r * 0.9, cy - r * 0.9), cross)
            pts += [(cx + r * 0.9, cy + r * 2.4)]
            draw.line(pts, fill=(17, 17, 17, 255), width=max(3, int(r * 0.62)), joint="curve")
        elif name == "anger":
            cx, cy, r = X(0.84), Y(0.08), w * 0.06
            for k in range(4):
                a = math.pi / 2 * k + math.pi / 4
                px, py = cx + math.cos(a) * r * 0.75, cy + math.sin(a) * r * 0.75
                rr = r * 0.55
                start = math.degrees(a + math.pi * 0.75)
                draw.arc([px - rr, py - rr, px + rr, py + rr], start, start + 90, fill=(239, 68, 68, 255), width=int(lw * 1.2))
        elif name == "shake":
            for fx_, d in ((-0.03, 1), (1.03, -1)):
                for fy_ in (0.3, 0.42):
                    cx, cy, rr = X(fx_) + d * w * 0.05, Y(fy_), w * 0.05
                    start = 135 if d > 0 else -45
                    draw.arc([cx - rr, cy - rr, cx + rr, cy + rr], start, start + 90, fill=(255, 255, 255, 220), width=lw)
        elif name == "question":
            cx, cy, r = X(0.72), Y(-0.03), w * 0.075
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 245))
            for dx, dy, rr in ((-0.9, 1.3, 0.22), (-1.35, 1.85, 0.13)):
                draw.ellipse([cx + dx * r - rr * r, cy + dy * r - rr * r, cx + dx * r + rr * r, cy + dy * r + rr * r], fill=(255, 255, 255, 245))
            font = _load_font(int(r * 1.35))
            tw = draw.textlength("?", font=font)
            draw.text((cx - tw / 2, cy - r * 0.85), "?", font=font, fill=(109, 40, 217, 255))


def _paste_meta_char(
    canvas: Image.Image,
    right_x: int,
    bottom_y: int,
    height: int,
    clip_box=None,
    mood_key: str = "smile",
) -> tuple[float, float] | None:
    """분위기에 맞는 표정·기울기·효과로 메타아재를 합성한다. 말풍선용 머리 좌표를 돌려준다.

    META_CHAR=0이면 생략한다.
    """
    mood = AJAE_MOODS.get(mood_key or "smile", AJAE_MOODS["smile"])
    face_path = AJAE_DIR / f"{mood['face']}.png"
    if height < 90 or not face_path.exists() or not _env_on("META_CHAR"):
        return None
    char = Image.open(face_path).convert("RGBA")
    w = int(char.width * height / char.height)
    char = char.resize((w, height), Image.Resampling.LANCZOS)

    pad = int(max(w, height) * 0.35)
    layer = Image.new("RGBA", (w + 2 * pad, height + 2 * pad), (0, 0, 0, 0))
    # 그림자
    shadow = Image.new("RGBA", char.size, (0, 0, 0, 0))
    shadow.putalpha(char.getchannel("A").point(lambda v: int(v * 0.35)))
    layer.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)), (pad, pad + 4))
    layer.alpha_composite(char, (pad, pad))
    _draw_mood_fx(ImageDraw.Draw(layer), mood["fx"], pad, pad, w, height)

    rot = mood["rot"]
    if rot:
        layer = layer.rotate(-rot, resample=Image.Resampling.BICUBIC, center=(pad + w / 2, pad + height))
    sink = (w / 2) * math.sin(math.radians(abs(rot))) + height * 0.04
    x = int(right_x - w - pad)
    y = int(bottom_y + mood["dy"] + sink - height - pad)

    over = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    over.alpha_composite(layer, (max(0, x), max(0, y)), (max(0, -x), max(0, -y)))
    if clip_box:
        mask = Image.new("L", canvas.size, 0)
        ImageDraw.Draw(mask).rectangle(clip_box, fill=255)
        over.putalpha(ImageChops.darker(over.getchannel("A"), mask))
    canvas.alpha_composite(over)
    return (right_x - w * 0.8, bottom_y + mood["dy"] - height * 0.72)


def _draw_speech_bubble(canvas: Image.Image, text: str, anchor: tuple[float, float] | None, bounds) -> None:
    """머리 왼쪽을 가리키는 말풍선. 공간이 부족하면 그리지 않는다."""
    line = (text or "").strip()
    if not line or not anchor:
        return
    ax, ay = anchor
    bx0, by0, bx1, by1 = bounds
    draw = ImageDraw.Draw(canvas)
    lines, font, size = _fit_lines(draw, line, 330, 2, 32, 24)
    lh = int(size * 1.25)
    tw = max(draw.textlength(l, font=font) for l in lines)
    bw, bh = int(tw + 44), len(lines) * lh + 28
    bx = max(bx0 + 12, ax - 26 - bw)
    by = min(max(by0 + 12, ay - bh / 2 - 10), by1 - bh - 12)
    if bx + bw > ax - 8 or bh > (by1 - by0) - 24:
        return
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([bx, by + 4, bx + bw, by + bh + 4], radius=22, fill=(0, 0, 0, 70))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(8)))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=22, fill=(255, 255, 255, 255))
    ty = min(max(ay, by + 18), by + bh - 18)
    draw.polygon([(bx + bw - 2, ty - 12), (ax - 4, ty + 4), (bx + bw - 2, ty + 12)], fill=(255, 255, 255, 255))
    yy = by + 12
    for l in lines:
        draw.text((bx + 22, yy), l, font=font, fill=(31, 41, 55, 255))
        yy += lh


def _draw_ai_label(canvas: Image.Image, x: int, y: int, align: str = "left", text: str = "") -> None:
    """사진 표기: 실제 사진이면 출처(text)를 반드시, AI 사진이면 'AI 생성 이미지'(AI_IMAGE_LABEL=0이면 생략)."""
    if not text:
        if not _env_on("AI_IMAGE_LABEL"):
            return
        text = "AI 생성 이미지"
    draw = ImageDraw.Draw(canvas)
    text, font = _fit_one_line(draw, text, 600, 19, 14)
    tw = int(draw.textlength(text, font=font))
    bx = x - tw - 24 if align == "right" else x
    draw.rounded_rectangle([bx, y - 30, bx + tw + 24, y + 4], radius=17, fill=(15, 17, 26, 160))
    draw.text((bx + 12, y - 26), text, font=font, fill=(255, 255, 255, 235))


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_circular_avatar(diameter: int) -> Image.Image | None:
    if not PROFILE_ASSET_PATH.exists():
        return None
    img = Image.open(PROFILE_ASSET_PATH).convert("RGBA").resize((diameter, diameter), Image.Resampling.LANCZOS)
    mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter, diameter), fill=255)
    out = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _create_editorial_bg(width: int, height: int, panel_number: int) -> Image.Image:
    palettes = [
        ((24, 18, 48), (88, 44, 138)),
        ((20, 34, 62), (46, 86, 138)),
        ((42, 22, 54), (112, 52, 98)),
        ((18, 46, 56), (42, 108, 114)),
        ((38, 28, 66), (98, 66, 148)),
    ]
    top_c, bot_c = palettes[(panel_number - 1) % len(palettes)]
    img = Image.new("RGB", (width, height), top_c)
    draw = ImageDraw.Draw(img)
    for y in range(height):
        r = int(top_c[0] + (bot_c[0] - top_c[0]) * (y / max(height - 1, 1)))
        g = int(top_c[1] + (bot_c[1] - top_c[1]) * (y / max(height - 1, 1)))
        b = int(top_c[2] + (bot_c[2] - top_c[2]) * (y / max(height - 1, 1)))
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return img


def _decode_image_cover(image_data_url: str, target_w: int, target_h: int, focus_y: float = 0.5) -> Image.Image:
    raw_b64 = image_data_url.split(",", 1)[1] if "," in image_data_url else image_data_url
    img = Image.open(BytesIO(base64.b64decode(raw_b64))).convert("RGB")
    src_ratio = img.width / img.height
    dst_ratio = target_w / target_h
    if src_ratio > dst_ratio:
        new_w = int(img.height * dst_ratio)
        left = (img.width - new_w) // 2
        img = img.crop((left, 0, left + new_w, img.height))
    else:
        new_h = int(img.width / dst_ratio)
        top = int((img.height - new_h) * focus_y)
        img = img.crop((0, top, img.width, top + new_h))
    return img.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _wrap_px(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    """픽셀 폭 기준 줄바꿈 (띄어쓰기 우선, 긴 단어는 글자 단위)."""
    lines: list[str] = []
    for para in str(text or "").replace("\\n", "\n").split("\n"):
        current = ""
        for word in para.split(" "):
            test = f"{current} {word}".strip()
            if draw.textlength(test, font=font) <= max_w:
                current = test
                continue
            if current:
                lines.append(current)
            if draw.textlength(word, font=font) > max_w:
                chunk = ""
                for ch in word:
                    if draw.textlength(chunk + ch, font=font) > max_w:
                        lines.append(chunk)
                        chunk = ch
                    else:
                        chunk += ch
                current = chunk
            else:
                current = word
        if current:
            lines.append(current)
    return lines


def _fit_lines(draw, text: str, max_w: int, max_lines: int, size: int, min_size: int):
    """max_lines 안에 들어갈 때까지 글자 크기를 줄이고, 그래도 넘치면 말줄임."""
    while True:
        font = _load_font(size)
        lines = _wrap_px(draw, text, font, max_w)
        if len(lines) <= max_lines or size <= min_size:
            break
        size -= 2
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while len(last) > 1 and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines, font, size


def _fit_one_line(draw, text: str, max_w: int, size: int, min_size: int):
    while size > min_size and draw.textlength(text, font=_load_font(size)) > max_w:
        size -= 1
    font = _load_font(size)
    while len(text) > 1 and draw.textlength(text, font=font) > max_w:
        text = text[:-2] + "…"
    return text, font


def render_panel_png(
    panel: dict[str, Any],
    series_title: str,
    total_panels: int,
    image_data_url: str | None = None,
    output_path: str | Path | None = None,
) -> bytes:
    """표지(cover) 또는 요약(summary) 1080x1080 PNG를 합성한다. 글자는 자르지 않고 줄바꿈/축소한다."""
    size = 1080
    panel_num = int(panel.get("panel_number", 1))
    credit = str(panel.get("image_credit") or "").strip()
    focus = 0.18 if panel.get("image_source") == "wikimedia" else 0.5
    is_cover = panel.get("card_type") == "cover" or panel_num == 1

    if is_cover:
        bg = (
            _decode_image_cover(image_data_url, size, size, focus)
            if image_data_url
            else _create_editorial_bg(size, size, panel_num)
        ).convert("RGBA")

        # 전체 다크 비네팅 오버레이로 표지 제목 가시성 확보
        overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        for y in range(size):
            alpha = int(110 + 115 * (y / size))
            odraw.line([(0, y), (size, y)], fill=(12, 14, 24, alpha))
        canvas = Image.alpha_composite(bg, overlay)
        cover_char = CHAR_ASSET_PATH.exists() and _env_on("META_CHAR")
        _paste_meta_char(canvas, size - 44, size - 172, 290, clip_box=(0, 0, size, size - 172), mood_key=panel.get("ajae_mood", "smile"))
        if image_data_url:
            _draw_ai_label(canvas, size - 68, 150, "right", credit)
        draw = ImageDraw.Draw(canvas)
        text_w = size - 140 - 270 if cover_char else size - 140

        font_cat = _load_font(30)
        font_meta = _load_font(28)

        # 상단 카테고리 배지 + 계정명
        cat = str(panel.get("category") or "오늘의 이슈")[:10]
        cat_w = int(draw.textlength(cat, font=font_cat)) + 56
        draw.rounded_rectangle([64, 64, 64 + cat_w, 124], radius=30, fill=(250, 204, 21, 245))
        draw.text((92, 76), cat, font=font_cat, fill=(17, 24, 39, 255))
        draw.text((size - 68 - draw.textlength("@metamon.zip", font=font_meta), 78), "@metamon.zip", font=font_meta, fill=(241, 245, 249, 230))

        # 제목(최대 3줄) + 부제(최대 2줄)
        headline = (panel.get("headline") or series_title).strip()
        t_lines, t_font, t_size = _fit_lines(draw, headline, text_w, 3, 84, 60)
        sub = (panel.get("sub_headline") or "").strip()
        s_lines, s_font, s_size = _fit_lines(draw, sub, text_w - 40, 2, 36, 28) if sub else ([], None, 0)
        t_lh = int(t_size * 1.28)
        s_lh = int(s_size * 1.3)
        block_h = len(t_lines) * t_lh + ((40 + len(s_lines) * s_lh) if s_lines else 0)
        # 실제 인물 사진이면 얼굴을 가리지 않게 제목을 아래쪽에 둔다
        y_title = size - 200 - block_h if panel.get("image_source") == "wikimedia" else min(360, size - 200 - block_h)

        for idx_l, line in enumerate(t_lines):
            fill_color = (250, 204, 21, 255) if idx_l == len(t_lines) - 1 else (255, 255, 255, 255)
            draw.text((68, y_title), line, font=t_font, fill=fill_color)
            y_title += t_lh

        if s_lines:
            box_h = 28 + len(s_lines) * s_lh
            box_right = 68 + text_w if cover_char else size - 68
            draw.rounded_rectangle([68, y_title + 16, box_right, y_title + 16 + box_h], radius=16, fill=(139, 92, 246, 210))
            sy = y_title + 28
            for line in s_lines:
                draw.text((96, sy), line, font=s_font, fill=(255, 255, 255, 255))
                sy += s_lh

        # 하단 메타아재 프로필 바 + 스와이프 안내
        draw.rounded_rectangle([64, size - 170, size - 64, size - 56], radius=28, fill=(15, 23, 42, 215))
        avatar = _load_circular_avatar(84)
        if avatar:
            canvas.paste(avatar, (84, size - 155), avatar)
        draw.text((190, size - 144), "메타아재의 1분 핵심 요약", font=font_cat, fill=(255, 255, 255, 255))
        draw.text((190, size - 102), f"핵심만 {total_panels}장으로 정리", font=_load_font(24), fill=(203, 213, 225, 255))
        draw.text((size - 210, size - 128), "밀어서 보기 →", font=_load_font(26), fill=(250, 204, 21, 255))
    else:
        canvas = Image.new("RGBA", (size, size), (250, 246, 238, 255))
        draw = ImageDraw.Draw(canvas)

        # 1) 글자 영역 높이를 먼저 잰다
        headline = (panel.get("headline") or "").strip()
        t_lines, t_font, t_size = _fit_lines(draw, headline, size - 160, 2, 56, 44)
        t_lh = int(t_size * 1.25)
        font_point = _load_font(34)
        pt_lh = 46
        points = [str(p) for p in (panel.get("points") or [])][:3]
        wrapped_points = [_wrap_px(draw, pt, font_point, size - 170)[:3] for pt in points]
        points_h = sum(len(w) * pt_lh + 18 for w in wrapped_points)

        comment = (panel.get("ajae_comment") or "").strip()
        sources = (panel.get("sources") or "").strip()
        disclaimer = (panel.get("disclaimer") or "").strip()
        comment_h = 128 if comment else 0
        footer_h = (34 if sources else 0) + (30 if disclaimer else 0)
        text_h = 44 + len(t_lines) * t_lh + 30 + points_h

        # 2) 남는 공간만큼 상단 사진 높이를 정한다 (280~540px)
        img_h = max(280, min(540, size - 60 - text_h - comment_h - footer_h))
        top_img = (
            _decode_image_cover(image_data_url, size, img_h, focus)
            if image_data_url
            else _create_editorial_bg(size, img_h, panel_num)
        ).convert("RGBA")
        canvas.paste(top_img, (0, 0))
        head = _paste_meta_char(
            canvas, size - 40, img_h, int(min(360, img_h * 0.66)),
            clip_box=(0, 0, size, img_h), mood_key=panel.get("ajae_mood", "smile"),
        )
        _draw_speech_bubble(canvas, panel.get("ajae_line", ""), head, (0, 100, size, img_h))
        if image_data_url:
            _draw_ai_label(canvas, 28, img_h - 18, "left", credit)
        draw = ImageDraw.Draw(canvas)

        font_badge = _load_font(26)
        stage = str(panel.get("stage") or f"{panel_num:02d} 핵심 요약")
        badge_w = int(draw.textlength(stage, font=font_badge)) + 52
        draw.rounded_rectangle([48, 38, 48 + badge_w, 92], radius=26, fill=(17, 24, 39, 215))
        draw.text((74, 50), stage, font=font_badge, fill=(250, 204, 21, 255))
        draw.rounded_rectangle([size - 160, 38, size - 48, 92], radius=26, fill=(17, 24, 39, 200))
        draw.text((size - 134, 50), f"{panel_num}/{total_panels}", font=font_badge, fill=(255, 255, 255, 255))

        # 3) 소제목 + 보라색 액센트 바
        y = img_h + 44
        draw.rectangle([60, y + 4, 72, y + 4 + len(t_lines) * t_lh - 12], fill=(124, 58, 237, 255))
        for line in t_lines:
            draw.text((92, y), line, font=t_font, fill=(17, 24, 39, 255))
            y += t_lh

        # 4) 요약 bullet
        y += 30
        for lines in wrapped_points:
            draw.ellipse([64, y + 14, 80, y + 30], fill=(124, 58, 237, 255))
            for line in lines:
                draw.text((98, y), line, font=font_point, fill=(31, 41, 55, 255))
                y += pt_lh
            y += 18

        # 5) 마지막 장: 메타아재 한 줄 평 + 출처 + 고지 문구
        if comment:
            box_top = size - 36 - footer_h - comment_h + 10
            draw.rounded_rectangle(
                [56, box_top, size - 56, box_top + comment_h - 20],
                radius=24,
                fill=(237, 233, 254, 255),
                outline=(139, 92, 246, 255),
                width=3,
            )
            avatar = _load_circular_avatar(74)
            if avatar:
                canvas.paste(avatar, (74, box_top + 17), avatar)
            draw.text((170, box_top + 16), "메타아재 한 줄 평 · @metamon.zip", font=_load_font(22), fill=(109, 40, 217, 255))
            c_text, c_font = _fit_one_line(draw, comment, size - 250, 30, 22)
            draw.text((170, box_top + 50), c_text, font=c_font, fill=(24, 24, 27, 255))

        fy = size - 36 - footer_h + 4
        if sources:
            s_text, s_font = _fit_one_line(draw, f"출처: {sources}", size - 120, 24, 16)
            draw.text(((size - draw.textlength(s_text, font=s_font)) / 2, fy), s_text, font=s_font, fill=(100, 116, 139, 255))
            fy += 34
        if disclaimer:
            d_text, d_font = _fit_one_line(draw, f"※ {disclaimer}", size - 120, 20, 15)
            draw.text(((size - draw.textlength(d_text, font=d_font)) / 2, fy), d_text, font=d_font, fill=(148, 163, 184, 255))

    final_img = canvas.convert("RGB")
    buf = BytesIO()
    final_img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(png_bytes)

    return png_bytes
