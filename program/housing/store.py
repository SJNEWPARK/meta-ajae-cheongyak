"""청약 카드 보관함 (drafts/...) 과 저장소 첫 화면 목록(README.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from services.draft_store import load_pending, now_kst, queue_cfg

STATE_FILE = "drafts/state.json"


def load_state(root: Path) -> dict[str, Any]:
    p = root / STATE_FILE
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def save_state(root: Path, state: dict[str, Any]) -> None:
    p = root / STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def published_keys(root: Path) -> set[str]:
    folder = root / queue_cfg("housing")["published"]
    keys = set()
    if folder.exists():
        for f in folder.glob("*.json"):
            try:
                keys.add(json.loads(f.read_text(encoding="utf-8")).get("notice_key", ""))
            except ValueError:
                continue
    return {k for k in keys if k}


def write_housing_md(root: Path, run_info: dict[str, Any] | None = None) -> Path:
    """저장소 첫 화면(README.md)에 오늘의 카드 목록을 쓴다."""
    drafts = load_pending(root, "housing")
    repo = os.getenv("GITHUB_IMAGE_REPO", "").strip()
    actions_url = f"https://github.com/{repo}/actions" if repo else "Actions"
    info = run_info
    info_path = root / "drafts/last_run.json"
    if info is None and info_path.exists():
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except ValueError:
            info = None
    if run_info is not None:
        info_path.parent.mkdir(parents=True, exist_ok=True)
        info_path.write_text(json.dumps(run_info, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [
        "# 메타아재 청약 카드",
        "",
        "수도권(서울·경기·인천) **아파트 청약·줍줍(무순위)·공공분양·공공임대** 공고를 매일 아침 7시 30분에 모아 "
        "공고마다 **4컷 카드**(① 돈 ② 자격 ③ 입지 ④ 일정)로 만듭니다.",
        "뉴스 카드는 [meta-ajae-media](https://github.com/SJNEWPARK/meta-ajae-media) 저장소에 있어요.",
        "",
        "> 처음 설정(키 넣기)과 자세한 사용법은 **[사용법.md](사용법.md)** 를 보세요.",
        "",
        "## 인스타에 올리는 법",
        "",
        f"1. 위쪽 **[Actions]({actions_url})** → 왼쪽 **② 청약 카드 인스타 올리기**",
        "2. 오른쪽 **Run workflow** → 올릴 **번호** 입력 (예: `1` 또는 `1,3` — 한 번에 2개까지, 하루 2~3개 권장)",
        "3. **올릴 형식**에서 `4컷 카드` 또는 `릴스 (9:16 영상)` 선택 (릴스는 먼저 ③ 청약 릴스 만들기)",
        "   - Actions에 ③ 청약 릴스 만들기가 안 보이면 `program/workflows/README.md` 참고",
        "4. 초록색 **Run workflow** 클릭",
        "",
        "> 인스타가 막지 않도록 한 번에 2개까지만, 5분 간격으로 올립니다. 최근 24시간 동안 뉴스를 포함해 5개를 올렸으면 멈춥니다.",
        "> 번호 대신 `확인` 을 넣으면 아무것도 올리지 않고 토큰 상태와 최근 올린 개수만 보여 줍니다.",
        "",
        "> 카드의 대출·규제 문구는 규정으로 계산한 **추정**입니다. 올리기 전에 공고문과 한 번 비교하세요.",
        "",
        "---",
        "",
        f"## 오늘의 카드 ({now_kst().strftime('%Y-%m-%d %H:%M')} 기준)",
        "",
    ]
    if not drafts:
        lines += [
            "지금은 기다리는 카드가 없습니다.",
            "",
            f"새로 만들려면 **[Actions]({actions_url})** → **① 청약 카드 만들기** → **Run workflow** 를 누르세요.",
            "",
        ]
        if (root / "cards" / "sample" / "1.png").exists():
            lines += ["#### 카드 모양 미리보기 (예시 숫자, 실제 공고 아님)", "", "<p>"]
            lines += [f'<img src="cards/sample/{i}.png" width="180">' for i in range(1, 5)]
            lines += ["</p>", ""]
    else:
        lines += [f"**{len(drafts)}세트**가 올리기를 기다리고 있습니다.", ""]
        for d in drafts:
            lines += [
                f"### {d['number']}. [{d.get('badge', '')}] {d.get('region_text', '')} {d.get('series_title', '')}",
                "",
                f"- {d.get('schedule_text', '')}{' · ' + d['dday'] if d.get('dday') else ''} · 출처 {d.get('source', '')}"
                + (f" · [공고 보기]({d['link']})" if d.get("link") else ""),
            ]
            for fact in d.get("facts") or []:
                lines.append(f"- {fact}")
            warn = d.get("warnings") or []
            if warn:
                lines.append("- ⚠️ 확인 필요: " + " / ".join(str(w)[:70] for w in warn[:4]))
            lines += ["", "<p>"]
            for path, url in zip(d.get("image_paths") or [], d.get("image_urls") or []):
                lines.append(f'<img src="{path}" width="180">')
            lines += ["</p>", ""]

            reels = d.get("reels") or {}
            if reels.get("video_url"):
                length = f"{reels['duration']:.0f}초" if isinstance(reels.get("duration"), (int, float)) else ""
                cover = reels.get("cover_url") or ""
                cover_tag = '<img src="%s" width="110">' % cover if cover else ""
                lines += [f"▶ [릴스 {length} 영상 보기]({reels['video_url']}) {cover_tag}", ""]
            elif reels:
                lines += ["▶ 릴스 대본 준비됨 (영상은 아직 안 만듦 — Actions → **③ 청약 릴스 만들기**)", ""]

            if reels.get("sentences"):
                lines += ["<details><summary>🎬 릴스 대본 보기</summary>", ""]
                lines.append(f"- 헤드라인: {' / '.join(reels.get('headline') or []) or '-'}")
                for i, sen in enumerate(reels["sentences"], start=1):
                    caps = " / ".join(sen.get("caption") or [])
                    lines.append(f"- {i}. {sen.get('text', '')}  _(자막: {caps} · 표정: `{sen.get('emotion', '')}`)_")
                lines += ["", "</details>", ""]

            lines += ["<details><summary>인스타 글(캡션) 보기</summary>", "", "```",
                      str(d.get("caption", "")).strip(), "```", "", "</details>", "", "---", ""]

    rest = (info or {}).get("list_only") or []
    if rest:
        lines += ["## 카드 없이 목록만 (정보 부족·개수 제한)", "", "| 유형 | 공고 | 지역 | 일정 | 출처 |", "| --- | --- | --- | --- | --- |"]
        for r in rest[:40]:
            title = str(r.get("name", "")).replace("|", "/")[:40]
            link = f"[{title}]({r['url']})" if r.get("url") else title
            lines.append(f"| {r.get('category', '')} | {link} | {r.get('region', '')} | {r.get('schedule', '')} | {r.get('source', '')} |")
        lines.append("")
    if info:
        lines += ["<details><summary>데이터 연결 상태 (문제가 있을 때만 보세요)</summary>", "", "| 경로 | 상태 |", "| --- | --- |"]
        for k, v in (info.get("status") or {}).items():
            lines.append(f"| {k} | {str(v).replace('|', '/')} |")
        lines += ["", f"공고 {info.get('active', 0)}건 중 카드 {info.get('made', 0)}세트 · 이미 올린 공고 {info.get('skipped_published', 0)}건 제외", "", "</details>", ""]

    out = root / queue_cfg("housing")["md"]
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
