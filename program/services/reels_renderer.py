"""메타아재 릴스(9:16 MP4) 렌더러 — 대본 JSON 하나로 나레이션·자막·캐릭터가 있는 영상을 만든다.

구성 (1080×1920 / 30fps / H.264 + AAC)
- 배경: 카드뉴스·사진(없으면 브랜드 그라데이션) Ken Burns 줌·팬, 장면 전환 크로스페이드
  · 카드뉴스(4:5·1:1)는 화면 가운데에 **원본 선명도 그대로** 패널로 보여주고,
    뒤 배경만 같은 색으로 흐리게 깐다 — 카드 안의 정보가 읽히게
  · 사진은 흐리게 죽이지 않고 원본 선명도 유지, 글자 뒤에만 그라데이션 스크림
- 상단: 2줄 대형 헤드라인 고정, 시작선 y=210 (인스타 상단 UI와 겹치지 않는 안전 여백)
- 중앙/하단: 문장별 하이라이트 자막 (숫자 노란색). 헤드라인과 같은 말을 반복하는 자막은 건너뛴다
- 하단: 문장별 메타아재 표정 (팝 등장 + 바운스), 진행 바, 출처
- 소리: edge-tts 한국어 음성 → 문장 앞뒤 무음 제거 → 문장 사이 짧은 간격 → loudnorm

대본 형식(script)
{
  "headline": ["줄1", "줄2"],
  "sentences": [
    {"text": "나레이션", "caption": ["자막1", "자막2"], "emotion": "surprised", "badge": "3억"}
  ],
  "backgrounds": ["cards/20261206/draft01_bg1.jpg"],
  "background_blur": 0,          # 사진 배경을 흐리게 할 때만 (0이면 원본). 카드뉴스는 자동 판별
  "credit": "자료: 연합뉴스 · 사진 CC BY-SA",
  "brand": "메타아재 · 1분 요약"
}
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

W, H, FPS = 1080, 1920, 30
YELLOW = (255, 209, 64)

# ── 화면 배치 ────────────────────────────────────────────────────────────
SAFE_TOP = 210          # 제목 시작선: 인스타 릴스 상단 프로필·UI와 겹치지 않게
PANEL_MAX_W = 960       # 카드뉴스 슬라이드 최대 폭(선명하게 보여주는 영역)
PANEL_RADIUS = 26
PANEL_PAD = 26          # 그림자 여백
CAP_RESERVE = 232       # 자막 상자 두 줄을 남겨둘 높이
CARD_MIN_RATIO, CARD_MAX_RATIO = 0.72, 1.08   # 4:5(0.8)~1:1이면 카드뉴스로 본다
CAP_BOTTOM_PHOTO, CAP_PT_PHOTO = 1312, 66
CAP_BOTTOM_CARD, CAP_PT_CARD = 1726, 54
WHITE = (255, 255, 255)
EMOTIONS = ("surprised", "thinking", "serious", "angry", "worried", "happy", "smile", "sad")
# 폰트에 없는 단위 글자는 화면에서 읽히는 형태로 바꿔 그린다 (나레이션·원문은 그대로 둠)
_UNIT_MAP = str.maketrans({"㎡": "m²", "㎥": "m³", "㎞": "km", "㎏": "kg", "㎝": "cm", "㎜": "mm",
                           "℃": "°C", "％": "%", "～": "~"})


def _display(text: str) -> str:
    return str(text or "").translate(_UNIT_MAP)
DEFAULT_VOICE = "ko-KR-InJoonNeural"
DEFAULT_RATE = "+15%"

HERE = Path(__file__).resolve().parent
ASSET_DIR = HERE.parent / "static" / "assets"
AJAE_DIR = ASSET_DIR / "ajae"

_FONT_XB_CANDIDATES = [
    "NanumGothic-ExtraBold.ttf",
    "NanumGothicBold.ttf",
    "Pretendard-ExtraBold.ttf",
    "Pretendard-Bold.ttf",
]
_FONT_SYSTEM_CANDIDATES = [
    "/usr/share/fonts/truetype/nanum/NanumGothicExtraBold.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/Library/Fonts/NanumGothicBold.ttf",
    "C:/Windows/Fonts/malgunbd.ttf",
]

_font_cache: dict[int, ImageFont.FreeTypeFont] = {}


# ---------------------------------------------------------------------------
# 0. 공통 유틸
# ---------------------------------------------------------------------------

def _font_candidates() -> list[str]:
    """폰트 후보: REELS_FONT_DIR(또는 REELS_FONT) → 저장소 fonts/ → 시스템."""
    out: list[str] = []
    explicit = os.getenv("REELS_FONT", "").strip()
    if explicit:
        out.append(explicit)
    dirs = [os.getenv("REELS_FONT_DIR", "").strip(), str(HERE.parent / "fonts")]
    for d in dirs:
        if d:
            out += [str(Path(d) / name) for name in _FONT_XB_CANDIDATES]
    return out + _FONT_SYSTEM_CANDIDATES


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    size = max(12, int(size))
    if size in _font_cache:
        return _font_cache[size]
    for path in _font_candidates():
        if path and Path(path).exists():
            try:
                font = ImageFont.truetype(path, size)
                _font_cache[size] = font
                return font
            except Exception:
                continue
    # 마지막 수단: Pillow 기본 폰트 (한글이 깨질 수 있음)
    font = ImageFont.load_default(size)
    _font_cache[size] = font
    return font


def _cover_crop(im: Image.Image, sw: int, sh: int) -> Image.Image:
    w, h = im.size
    s = max(sw / w, sh / h)
    nw, nh = int(w * s + 0.5), int(h * s + 0.5)
    im = im.resize((nw, nh), Image.LANCZOS)
    return im.crop(((nw - sw) // 2, (nh - sh) // 2, (nw - sw) // 2 + sw, (nh - sh) // 2 + sh))


def _ease_out(p: float) -> float:
    return 1 - (1 - max(0.0, min(1.0, p))) ** 3


_FALLBACK_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "C:/Windows/Fonts/malgun.ttf",
]
_fallback_cache: dict[int, ImageFont.FreeTypeFont | None] = {}


def _fallback_font(size: int) -> ImageFont.FreeTypeFont | None:
    """기본 폰트에 없는 글자(㎡·→·² 등)를 그릴 때 쓰는 보조 폰트."""
    size = max(12, int(size))
    if size in _fallback_cache:
        return _fallback_cache[size]
    paths = [os.getenv("REELS_FALLBACK_FONT", "").strip()] + _FALLBACK_FONT_CANDIDATES
    for path in paths:
        if path and Path(path).exists():
            try:
                font = ImageFont.truetype(path, size)
                _fallback_cache[size] = font
                return font
            except Exception:
                continue
    _fallback_cache[size] = None
    return None


def _has_glyph(font, ch: str) -> bool:
    if ch.isspace():
        return True
    try:
        return font.getmask(ch).size[1] > 0
    except Exception:
        return False


def _font_for_char(ch: str, font, size: int):
    if _has_glyph(font, ch):
        return font
    fb = _fallback_font(size)
    if fb is not None and _has_glyph(fb, ch):
        return fb
    return font


def _text_length(text: str, font, size: int) -> float:
    total = 0.0
    for ch in text:
        total += _font_for_char(ch, font, size).getlength(ch)
    return total


def _text_width(parts: list[tuple[str, tuple[int, int, int]]], font, size: int = 0) -> float:
    size = size or getattr(font, "size", 40)
    return sum(_text_length(t, font, size) for t, _ in parts)


def format_duration(sec: float) -> str:
    return f"{sec:.1f}초"


# ---------------------------------------------------------------------------
# 1. 대본 정규화
# ---------------------------------------------------------------------------

def _as_caption_lines(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    lines = [re.sub(r"\s+", " ", str(v)).strip() for v in value if str(v).strip()]
    return lines[:2]


def normalize_script(script: dict[str, Any], fallback_title: str = "") -> dict[str, Any]:
    """대본 JSON을 렌더러가 바로 쓸 수 있는 형태로 다듬는다. 잘못된 값은 안전하게 보정."""
    sentences_in = script.get("sentences") or []
    sentences: list[dict[str, Any]] = []
    for i, s in enumerate(sentences_in, start=1):
        if isinstance(s, str):
            s = {"text": s}
        if not isinstance(s, dict):
            continue
        text = re.sub(r"\s+", " ", str(s.get("text") or "")).strip()
        if not text:
            continue
        emotion = str(s.get("emotion") or "").strip().lower()
        if emotion not in EMOTIONS:
            emotion = EMOTIONS[(i - 1) % len(EMOTIONS)]
        caption = [_display(x) for x in _as_caption_lines(s.get("caption") or s.get("subtitle") or "")]
        if not caption:
            caption = _auto_caption(text)
        sentences.append(
            {
                "text": text,
                "caption": caption,
                "emotion": emotion,
                "badge": _display(str(s.get("badge") or "").strip())[:16],
            }
        )
    if not sentences:
        title = fallback_title or str(script.get("headline") or "오늘의 소식")
        sentences = [{"text": f"{title}. 자세한 내용은 카드뉴스에서 확인하세요.",
                      "caption": _auto_caption(title), "emotion": "serious", "badge": ""}]

    headline_in = script.get("headline") or []
    if isinstance(headline_in, str):
        headline_in = [headline_in]
    headline = [_display(re.sub(r"\s+", " ", str(x)).strip()) for x in headline_in if str(x).strip()][:2]
    if not headline:
        headline = [(fallback_title or sentences[0]["text"])[:18]]

    backgrounds = [str(b) for b in (script.get("backgrounds") or []) if str(b).strip()]
    return {
        "headline": headline,
        "sentences": sentences[:6],
        "backgrounds": backgrounds,
        "background_blur": int(script.get("background_blur") or 0),
        "credit": _display(str(script.get("credit") or "").strip()),
        "brand": str(script.get("brand") or "메타아재 · 1분 요약").strip(),
    }


def _shorten(text: str, max_len: int) -> str:
    """자막·배지용으로 자를 때 숫자 중간이나 단어 중간을 자르지 않는다."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= max_len:
        return text
    cut = text[:max_len]
    # 숫자·단위 중간이면 그 숫자 앞까지만
    m = re.search(r"\d[\d,.]*\s*[%억조만천원달러명채건세대]*$", cut)
    if m and m.start() > 4:
        cut = cut[: m.start()]
    if " " in cut[max_len // 2:]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,·-~…") or text[:max_len]


def _auto_caption(text: str, max_len: int = 18) -> list[str]:
    """문장을 자막 2줄로 나눈다 (쉼표·가운뎃점 우선, 숫자는 자르지 않음)."""
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    if len(text) <= max_len:
        return [text]
    for sep in (", ", " · ", " 그리고 ", "지만", "는데"):
        if sep in text:
            left, _, right = text.partition(sep)
            if 4 <= len(left) <= max_len + 6:
                return [_shorten(left, max_len), _shorten(right, max_len)]
    mid = len(text) // 2
    cut = text.rfind(" ", 0, mid + 4)
    if cut < 6:
        cut = mid
    return [_shorten(text[:cut], max_len), _shorten(text[cut:], max_len + 4)]


# ---------------------------------------------------------------------------
# 2. 나레이션 (edge-tts)
# ---------------------------------------------------------------------------

_TRIM = (
    "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,"
    "areverse,"
    "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.06,"
    "areverse"
)


def _dur(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


def _require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not _which(tool):
            raise RuntimeError(
                f"{tool}가 없습니다. 우분투에서는 'sudo apt-get install -y ffmpeg' 로 설치하세요."
            )


def _which(name: str) -> str | None:
    for d in os.getenv("PATH", "").split(os.pathsep):
        p = Path(d) / name
        if p.exists() and os.access(p, os.X_OK):
            return str(p)
    return None


async def _synth(text: str, path: Path, voice: str, rate: str, attempts: int = 4) -> None:
    try:
        import edge_tts  # 지연 임포트: 영상 만들 때만 필요
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("edge-tts가 설치되지 않았습니다. 'pip install edge-tts' 후 다시 실행하세요.") from exc
    last: Exception | None = None
    for i in range(attempts):
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate)
            with open(path, "wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
            if path.exists() and path.stat().st_size > 2000:
                return
        except Exception as exc:  # 네트워크 오류는 잠깐 쉬고 재시도
            last = exc
        await asyncio.sleep(1.5 + i)
    raise RuntimeError(f"음성 생성에 실패했습니다: {text[:40]}… ({last})")


def _silence(path: Path, sec: float) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-t", f"{sec:.3f}", str(path)],
        check=True,
    )


def build_narration(
    script: dict[str, Any],
    work_dir: Path,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
    gap: float = 0.16,
    head: float = 0.30,
    tail: float = 0.60,
) -> dict[str, Any]:
    """문장별 음성을 만들어 타이밍과 최종 오디오(mix.wav)를 돌려준다."""
    _require_ffmpeg()
    work_dir.mkdir(parents=True, exist_ok=True)
    timing: list[dict[str, Any]] = []
    files: list[Path] = []
    t = head
    for i, s in enumerate(script["sentences"], start=1):
        mp3, wav = work_dir / f"raw{i}.mp3", work_dir / f"s{i}.wav"
        asyncio.run(_synth(s["text"], mp3, voice, rate))
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "48000", "-ac", "2",
             "-af", _TRIM, str(wav)],
            check=True,
        )
        d = _dur(wav)
        timing.append({"idx": i, "text": s["text"], "start": round(t, 3), "dur": round(d, 3),
                       "end": round(t + d, 3)})
        files.append(wav)
        t += d + gap

    _silence(work_dir / "head.wav", head)
    _silence(work_dir / "gap.wav", gap)
    _silence(work_dir / "tail.wav", tail)
    lines = ["file 'head.wav'"]
    for i in range(1, len(files) + 1):
        lines += [f"file 's{i}.wav'", "file 'gap.wav'"]
    lines.append("file 'tail.wav'")
    (work_dir / "list.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    mix = work_dir / "mix.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(work_dir / "list.txt"),
         "-af", "loudnorm=I=-15:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", str(mix)],
        check=True,
    )
    total = _dur(mix)
    return {"voice": voice, "rate": rate, "total": total, "sentences": timing, "mix": str(mix)}


# ---------------------------------------------------------------------------
# 3. 화면 렌더링
# ---------------------------------------------------------------------------

def _brand_gradient() -> Image.Image:
    """배경 사진이 없을 때 쓰는 남색 그라데이션."""
    base = Image.new("RGB", (540, 960))
    d = ImageDraw.Draw(base)
    for y in range(960):
        k = y / 959
        d.line([(0, y), (540, y)], fill=(int(10 + 18 * k), int(14 + 10 * k), int(32 + 46 * k)))
    return base.resize((1400, 2489), Image.BICUBIC)


class _ReelRenderer:
    def __init__(self, script: dict[str, Any], root: Path, timing: dict[str, Any] | None = None,
                 total: float | None = None) -> None:
        self.script = script
        self.root = root
        self.sc = script["sentences"]
        self.n = len(self.sc)
        self.timing = timing["sentences"] if timing else []
        if self.timing:
            self.total = float(total or timing["total"])
            self.starts = [s["start"] for s in self.timing]
            self.ends = [s["end"] for s in self.timing]
        else:  # 미리보기용 가짜 타이밍
            self.starts = [0.25 + i * 3.0 for i in range(self.n)]
            self.ends = [self.starts[i] + 2.8 for i in range(self.n)]
            self.total = self.ends[-1] + 0.8
        self.frames = int(math.ceil(self.total * FPS))

        self.bg_canvas = (1400, 2489)
        self.raw_bgs = self._open_backgrounds()
        self.card_mode = sum(1 for _, k in self.raw_bgs if k == "card") * 2 > len(self.raw_bgs)
        self.bgs = self._prep_backdrops()
        self.overlay = self._build_overlay()
        # 카드뉴스는 카드 안에 이미 메타아재가 그려져 있어 캐릭터를 한 번 더 얹지 않는다
        self.chars = {} if self.card_mode else {name: self._load_char(name) for name in EMOTIONS}
        self._measure_headline()
        self.cap_bottom = CAP_BOTTOM_CARD if self.card_mode else CAP_BOTTOM_PHOTO
        self.cap_pt = CAP_PT_CARD if self.card_mode else CAP_PT_PHOTO
        # 제목과 자막 사이에 들어가는 가장 큰 카드 크기 — 4:5는 꽉 차고 1:1은 위아래 여백 반반
        self.band_top = self.head_y + self.head_h + 26
        self.band_bottom = self.cap_bottom - CAP_RESERVE
        self.band_h = max(240, self.band_bottom - self.band_top)
        first, _kind = self.raw_bgs[0]
        self.panel_ar = first.width / max(1, first.height)
        self.panel_w = int(min(PANEL_MAX_W, self.band_h * self.panel_ar))
        self.panels, self.panel_tops = self._make_panels() if self.card_mode else ([], [])

    # ── 준비 ────────────────────────────────────────────────────────────
    def _open_backgrounds(self) -> list[tuple[Image.Image, str]]:
        """배경 원본을 열어 카드뉴스(card)인지 사진(photo)인지 구분한다.

        카드뉴스는 우리가 만드는 4:5·1:1 PNG, 사진은 보통 촬영본 JPG다.
        (대본에 "background_kind": "card"|"photo"가 있으면 그 값을 따른다.)
        """
        forced = str(self.script.get("background_kind") or "").strip().lower()
        out: list[tuple[Image.Image, str]] = []
        for rel in self.script.get("backgrounds", [])[:3]:
            path = Path(rel)
            if not path.is_absolute():
                path = self.root / rel
            if not path.exists():
                continue
            try:
                im = Image.open(path).convert("RGB")
            except Exception:
                continue
            ratio = im.width / max(1, im.height)
            kind = "card" if CARD_MIN_RATIO <= ratio <= CARD_MAX_RATIO and path.suffix.lower() == ".png" else "photo"
            if forced in ("card", "photo"):
                kind = forced
            out.append((im, kind))
        if not out:
            out = [(_brand_gradient(), "photo")]
        return out

    def _prep_backdrops(self) -> list[Image.Image]:
        """영상 뒤에 까는 배경. 카드뉴스는 정보가 읽히도록 아주 흐리게만 깔고,
        사진은 원본 선명도를 살린다(어둡게 덮는 딤 없음 — 스크림은 overlay가 담당)."""
        explicit = int(self.script.get("background_blur") or 0)
        out: list[Image.Image] = []
        for im, kind in self.raw_bgs:
            base = _cover_crop(im, *self.bg_canvas)
            if kind == "card":
                base = base.filter(ImageFilter.GaussianBlur(80))
                # 브랜드 남색을 섞어 카드 색과 이어지게 (디테일은 남기지 않는다)
                base = Image.blend(base, _cover_crop(_brand_gradient(), *self.bg_canvas), 0.5)
                base = ImageEnhance.Brightness(base).enhance(0.62)
            elif explicit:
                base = base.filter(ImageFilter.GaussianBlur(explicit))
                base = ImageEnhance.Brightness(base).enhance(0.92)
            out.append(base)
        return out

    def _make_panels(self) -> tuple[list[Image.Image], list[int]]:
        """카드뉴스 슬라이드(원본 선명도) — 둥근 모서리·테두리·그림자를 미리 합성해 둔다."""
        panels: list[Image.Image] = []
        tops: list[int] = []
        for im, _kind in self.raw_bgs:
            pw = self.panel_w
            ph = int(round(pw * im.height / max(1, im.width)))
            card = _cover_crop(im, pw, ph)
            mask = Image.new("L", (pw, ph), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=PANEL_RADIUS, fill=255)

            asset = Image.new("RGBA", (W, ph + PANEL_PAD * 2), (0, 0, 0, 0))
            shadow = Image.new("RGBA", asset.size, (0, 0, 0, 0))
            x0 = (W - pw) // 2
            ImageDraw.Draw(shadow).rounded_rectangle(
                [x0, PANEL_PAD + 8, x0 + pw, PANEL_PAD + ph + 14], radius=PANEL_RADIUS, fill=(0, 0, 0, 150)
            )
            asset = Image.alpha_composite(asset, shadow.filter(ImageFilter.GaussianBlur(18)))

            face = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            face.paste(card, (0, 0), mask)
            ImageDraw.Draw(face).rounded_rectangle(
                [0, 0, pw - 1, ph - 1], radius=PANEL_RADIUS, outline=(255, 255, 255, 58), width=2
            )
            asset.alpha_composite(face, (x0, PANEL_PAD))
            panels.append(asset)
            tops.append(max(0, self.band_top + (self.band_h - ph) // 2 - PANEL_PAD))
        return panels, tops

    def _load_char(self, name: str) -> Image.Image | None:
        path = AJAE_DIR / f"{name}.png"
        if name == "mourning" or not path.exists():
            path = AJAE_DIR / ("serious.png" if path.name.startswith("mourning") else "smile.png")
        if not path.exists():
            return None
        im = Image.open(path).convert("RGBA")
        width = 470
        r = width / im.width
        return im.resize((width, int(im.height * r)), Image.LANCZOS)

    def _build_overlay(self) -> Image.Image:
        """글자 뒤 그라데이션 스크림만. 화면 전체를 덮는 딤은 두지 않는다."""
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        if self.card_mode:
            stops = [(0, 430, 130, 0), (1330, 1920, 0, 165)]
        else:
            stops = [(0, 560, 185, 0), (1150, 1920, 0, 205)]
        for (y0, y1, a0, a1) in stops:
            for y in range(y0, y1):
                k = (y - y0) / max(1, (y1 - y0))
                d.line([(0, y), (W, y)], fill=(0, 0, 0, int(a0 + (a1 - a0) * k)))
        return ov

    def _measure_headline(self) -> None:
        lines = self.script["headline"]
        widths = []
        self.head_fonts = []
        self.head_sizes = []
        for i, line in enumerate(lines):
            size = 56 if i == 0 else 64
            font = _load_font(size)
            while _text_length(line, font, size) > W - 190 and size > 30:
                size -= 3
                font = _load_font(size)
            self.head_fonts.append(font)
            self.head_sizes.append(size)
            widths.append(_text_length(line, font, size))
        self.head_w = min(W - 72, int(max(widths) + 92)) if widths else W - 72
        self.head_h = 24 + sum(int(self.head_fonts[i].size * 1.32) for i in range(len(lines))) + 26
        self.head_x = (W - self.head_w) / 2
        self.head_y = SAFE_TOP

    # ── 배경 ────────────────────────────────────────────────────────────
    def _kenburns(self, base: Image.Image, t: float, t0: float, t1: float,
                  z0: float, z1: float, px0: float, px1: float, py0: float, py1: float) -> Image.Image:
        p = 0.0 if t1 <= t0 else min(1.0, max(0.0, (t - t0) / (t1 - t0)))
        e = p * p * (3 - 2 * p)
        z = z0 + (z1 - z0) * e
        px = px0 + (px1 - px0) * e
        py = py0 + (py1 - py0) * e
        cw, ch = self.bg_canvas[0] / z, self.bg_canvas[1] / z
        cx = self.bg_canvas[0] / 2 + px * (self.bg_canvas[0] - cw) / 2
        cy = self.bg_canvas[1] / 2 + py * (self.bg_canvas[1] - ch) / 2
        box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
        return base.resize((W, H), Image.BICUBIC, box=box)

    def _bg_state(self, t: float) -> tuple[int, int, float]:
        """지금 장면의 배경 번호와, 전환 중이면 (이전 번호, 섞는 비율 k)."""
        if len(self.bgs) == 1:
            return 0, 0, 1.0
        # 장면 수에 맞춰 배경을 나눠 쓰고, 문장 시작 0.3초 전부터 크로스페이드
        xf = 0.30
        seg = max(1, self.n // len(self.bgs))
        si = self._scene_at(t + xf)          # 곧 시작할 장면까지 미리 본다
        idx = min(len(self.bgs) - 1, max(0, si // seg))
        if idx == 0 or t >= self.starts[idx]:
            return idx, idx, 1.0
        k = (t - (self.starts[idx] - xf)) / xf
        k = max(0.0, min(1.0, k))
        k = k * k * (3 - 2 * k)
        return idx, idx - 1, k

    def _background(self, t: float) -> Image.Image:
        idx, prev, k = self._bg_state(t)
        if len(self.bgs) == 1:
            return self._kenburns(self.bgs[0], t, 0, self.total, 1.03, 1.16, -0.12, 0.14, -0.04, 0.16)
        if k >= 1.0:
            start = self.starts[idx] - 0.30 if idx > 0 else 0.0
            return self._kenburns(self.bgs[idx], t, start, self.ends[-1],
                                  1.03 + 0.01 * idx, 1.15, -0.12, 0.14, -0.04, 0.16)
        a = self._kenburns(self.bgs[prev], t, self.starts[prev], self.ends[prev],
                           1.06, 1.12, -0.10, 0.10, -0.02, 0.10)
        b = self._kenburns(self.bgs[idx], t, self.starts[idx] - 0.30, self.ends[-1],
                           1.04, 1.14, -0.12, 0.14, -0.04, 0.16)
        return Image.blend(a, b, k)

    def _panel(self, t: float) -> tuple[Image.Image, int] | None:
        """선명한 카드뉴스 슬라이드 (카드 모드가 아니면 None). 장면이 바뀔 때 깔끔하게 교체한다.

        두 장을 겹쳐 섞으면 글자가 겹쳐 보여서, 카드는 자막 시작 시점에 바로 바꾼다.
        """
        if not self.panels:
            return None
        seg = max(1, self.n // len(self.panels))
        idx = min(len(self.panels) - 1, max(0, self._scene_at(t) // seg))
        return self.panels[idx], self.panel_tops[idx]

    def _scene_at(self, t: float) -> int:
        i = 0
        for k in range(self.n):
            if t >= self.starts[k]:
                i = k
        return i

    @staticmethod
    def _draw_line(d: ImageDraw.ImageDraw, x: float, y: float, text: str, font, size: int, fill) -> None:
        _draw_text_fallback(d, x, y, text, font, size, fill)

    # ── 한 프레임 ──────────────────────────────────────────────────────
    def frame(self, t: float) -> Image.Image:
        frame = self._background(t).convert("RGBA")
        frame = Image.alpha_composite(frame, self.overlay)
        panel = self._panel(t)
        if panel is not None:
            frame.alpha_composite(panel[0], (0, panel[1]))
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        si = self._scene_at(t)
        s0 = self.starts[si]
        local = t - s0
        app = _ease_out(local / 0.28)

        # 상단 고정 헤드라인 (인스타 상단 UI 아래 안전 여백부터)
        hin = _ease_out(t / 0.30)
        hy = self.head_y + int((1 - hin) * -14)
        ha = int(255 * hin)
        d.rounded_rectangle([self.head_x, hy, self.head_x + self.head_w, hy + self.head_h], radius=24,
                            fill=(8, 9, 14, int(226 * hin)))
        d.rounded_rectangle([self.head_x, hy, self.head_x + self.head_w, hy + self.head_h], radius=24,
                            outline=YELLOW + (int(90 * hin),), width=2)
        d.rounded_rectangle([self.head_x + 14, hy + 22, self.head_x + 22, hy + self.head_h - 22],
                            radius=4, fill=YELLOW + (int(255 * hin),))
        y = hy + 24
        for i, line in enumerate(self.script["headline"]):
            font = self.head_fonts[i]
            self._draw_line(d, self.head_x + 46, y + 2, line, font, self.head_sizes[i], WHITE + (ha,))
            y += int(font.size * 1.32)

        # 문장 자막 (헤드라인과 같은 말을 되풀이하는 장면은 자막을 건너뛴다)
        lines = self.sc[si]["caption"]
        if _repeats_headline(lines, self.script["headline"]):
            lines = []
        badge = self.sc[si]["badge"]
        if self.card_mode:   # 카드에 이미 라벨이 있어 배지를 겹치지 않는다
            badge = ""
        if badge and _is_part_of(badge, self.script["headline"]):
            badge = ""
        cap_pt = self.cap_pt
        font = _load_font(cap_pt)
        while lines and max(_text_length(x, font, cap_pt) for x in lines) > W - 170 and cap_pt > 40:
            cap_pt -= 4
            font = _load_font(cap_pt)
        lh = int(cap_pt * 1.3)
        pad_x, pad_y = 46, 34
        widths = [_text_length(x, font, cap_pt) for x in lines]
        box_w = min(W - 72, max(widths) + pad_x * 2) if lines else 0
        box_h = lh * len(lines) + pad_y * 2 - 6
        box_x = (W - box_w) / 2
        cap_bottom = self.cap_bottom
        box_y = cap_bottom - box_h + (1 - app) * 26
        if lines:
            d.rounded_rectangle([box_x, box_y, box_x + box_w, box_y + box_h], radius=30, fill=(6, 7, 12, 247))
            d.rounded_rectangle([box_x, box_y, box_x + box_w, box_y + box_h], radius=30,
                                outline=(255, 255, 255, 34), width=2)
            for li, line in enumerate(lines):
                parts = _split_highlight(line)
                lw = _text_width(parts, font, cap_pt)
                _draw_parts(d, (W - lw) / 2, box_y + pad_y + li * lh - 4, parts, font, cap_pt)

        # 배지 (자막 위 작은 노란 라벨)
        if badge:
            bfont = _load_font(30)
            bw = _text_length(badge, bfont, 30) + 34
            bx = (W - bw) / 2
            by = (box_y if lines else cap_bottom) - 56 + (1 - app) * 20
            d.rounded_rectangle([bx, by, bx + bw, by + 44], radius=22, fill=YELLOW + (240,))
            self._draw_line(d, bx + 17, by + 5, badge, bfont, 30, (17, 24, 39, 255))

        # 하단 캐릭터
        char = self.chars.get(self.sc[si]["emotion"])
        if char is not None:
            pop = _ease_out(max(0.0, local) / 0.32)
            scale = 1.0 + 0.14 * (1 - pop)
            bob = math.sin(2 * math.pi * 1.15 * t) * 9
            rot = math.sin(2 * math.pi * 0.55 * t + 0.6) * 2.0
            cw, chh = int(char.width * scale), int(char.height * scale)
            c = char.resize((cw, chh), Image.BICUBIC).rotate(rot, resample=Image.BICUBIC, expand=False)
            cx = W - 58 - cw + int((1 - pop) * 40)
            cy = 1832 - chh + int(bob) + int((1 - pop) * 46)
            layer.alpha_composite(c, (cx, cy))

        # 하단 정보
        f_credit = _load_font(23)
        d.text((60, 1860), "메타아재 · @metamon.zip", font=f_credit, fill=WHITE + (215,))
        credit = self.script.get("credit") or ""
        if credit:
            txt = credit[:56]
            d.text((W - 60 - f_credit.getlength(txt), 1860), txt, font=f_credit, fill=WHITE + (150,))

        frame = Image.alpha_composite(frame, layer)
        d2 = ImageDraw.Draw(frame)
        d2.rectangle([0, H - 10, W, H], fill=(255, 255, 255, 45))
        d2.rectangle([0, H - 10, int(W * min(1.0, t / self.total)), H], fill=YELLOW + (255,))

        fade = min(1.0, max(0.0, (t - (self.total - 0.45)) / 0.45))
        if fade > 0:
            frame = Image.alpha_composite(frame, Image.new("RGBA", (W, H), (0, 0, 0, int(255 * fade))))
        return frame.convert("RGB")


def _plain(text: str) -> str:
    """비교용: 띄어쓰기·문장부호를 지운 글자만."""
    return re.sub(r"[^0-9A-Za-z가-힣]", "", str(text or ""))


def _is_part_of(text: str, lines: list[str]) -> bool:
    """짧은 쪽이 긴 쪽에 그대로 들어 있으면 같은 말로 본다."""
    a = _plain(text)
    b = _plain("".join(lines))
    return bool(a) and len(a) >= 2 and a in b


def _repeats_headline(caption: list[str], headline: list[str]) -> bool:
    """자막이 상단 헤드라인과 같은 말을 되풀이하면 True (같은 내용을 두 번 보여주지 않는다)."""
    parts = [_plain(x) for x in caption if _plain(x)]
    head = _plain("".join(headline))
    if not parts or not head:
        return False
    if _plain("".join(caption)) == head:
        return True
    if not all(p in head for p in parts):
        return False
    return sum(len(p) for p in parts) >= len(head) * 0.55


def _split_highlight(line: str) -> list[tuple[str, tuple[int, int, int]]]:
    """자막 속 숫자·금액을 노란색으로 강조한다."""
    pattern = re.compile(r"(\d[\d,.]*\s*(?:%|퍼센트|억|조|만|천|원|달러|명|채|건|세대|위|배|곳|개|년|월|일)?)")
    out: list[tuple[str, tuple[int, int, int]]] = []
    pos = 0
    for m in pattern.finditer(line):
        if m.start() > pos:
            out.append((line[pos:m.start()], WHITE))
        out.append((m.group(0), YELLOW))
        pos = m.end()
    if pos < len(line):
        out.append((line[pos:], WHITE))
    return out or [(line, WHITE)]


def _draw_text_fallback(d: ImageDraw.ImageDraw, x: float, y: float, text: str, font,
                        size: int, fill) -> float:
    """기본 폰트에 없는 글자만 보조 폰트로 이어 그린다. (㎡·→·² 등)"""
    cx = x
    buf: list[str] = []
    cur = None
    for ch in text:
        f = _font_for_char(ch, font, size)
        if cur is None or f is cur:
            buf.append(ch)
            cur = f
            continue
        d.text((cx, y), "".join(buf), font=cur, fill=fill)
        cx += sum(cur.getlength(c) for c in buf)
        buf = [ch]
        cur = f
    if buf and cur is not None:
        d.text((cx, y), "".join(buf), font=cur, fill=fill)
        cx += sum(cur.getlength(c) for c in buf)
    return cx - x


def _draw_parts(d: ImageDraw.ImageDraw, x: float, y: float,
                parts: list[tuple[str, tuple[int, int, int]]], font, size: int = 0) -> None:
    size = size or getattr(font, "size", 40)
    cx = x
    for txt, col in parts:
        _draw_text_fallback(d, cx, y, txt, font, size, col + (255,))
        cx += _text_length(txt, font, size)


# ---------------------------------------------------------------------------
# 4. 공개 함수
# ---------------------------------------------------------------------------

def render_reels(
    script: dict[str, Any],
    out_mp4: Path,
    out_cover: Path | None = None,
    root: Path | None = None,
    work_dir: Path | None = None,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
    log=print,
) -> dict[str, Any]:
    """대본 → MP4(+커버 JPG). 만든 파일 정보를 돌려준다."""
    _require_ffmpeg()
    root = Path(root or Path.cwd())
    script = normalize_script(script)
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="reels_"))
    tmp.mkdir(parents=True, exist_ok=True)

    log(f"[릴스] 음성 {len(script['sentences'])}문장 만드는 중…")
    nar = build_narration(script, tmp, voice=voice, rate=rate)
    log(f"[릴스] 나레이션 {nar['total']:.1f}초 → 화면 렌더링")

    r = _ReelRenderer(script, root, timing=nar, total=nar["total"])
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", nar["mix"],
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(out_mp4),
    ]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert p.stdin is not None
    try:
        for i in range(r.frames):
            p.stdin.write(r.frame(i / FPS).tobytes())
            if i % 150 == 0:
                log(f"[릴스]   {i}/{r.frames} 프레임")
    finally:
        p.stdin.close()
        p.wait()
    if p.returncode != 0 or not out_mp4.exists():
        raise RuntimeError("영상 인코딩에 실패했습니다 (ffmpeg 오류).")

    if out_cover:
        out_cover = Path(out_cover)
        out_cover.parent.mkdir(parents=True, exist_ok=True)
        r.frame(1.2).save(out_cover, quality=90)

    return {
        "video_path": str(out_mp4),
        "cover_path": str(out_cover) if out_cover else "",
        "duration": round(r.total, 2),
        "width": W,
        "height": H,
        "fps": FPS,
        "sentences": nar["sentences"],
    }


def render_preview(script: dict[str, Any], out_dir: Path, times: list[float] | None = None,
                   root: Path | None = None) -> list[Path]:
    """음성 없이 몇 장면만 PNG로 뽑는다 (빠른 화면 확인·CI 스모크 테스트)."""
    root = Path(root or Path.cwd())
    script = normalize_script(script)
    r = _ReelRenderer(script, root)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    times = times or [0.4, r.starts[-2] if r.n > 1 else 1.0, r.starts[-1]]
    paths: list[Path] = []
    for t in times:
        p = out_dir / f"frame_{t:05.2f}.png"
        r.frame(t).save(p)
        paths.append(p)
    return paths


def write_script_json(script: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
