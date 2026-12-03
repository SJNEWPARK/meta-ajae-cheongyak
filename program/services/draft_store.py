"""카드뉴스 '초안'을 저장소에 보관하고, GitHub에서 눈으로 확인할 수 있는 목록(DRAFTS.md)을 만드는 모듈.

흐름
1) cli_draft.py 가 초안을 만들어 drafts/pending/NN.json 과 cards/<날짜>/*.png 에 저장
2) GitHub에서 DRAFTS.md 를 열면 카드 사진과 캡션이 보임
3) cli_publish.py 가 고른 번호만 인스타에 발행하고 drafts/published/ 로 옮김
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))
PENDING_DIR = "drafts/pending"
PUBLISHED_DIR = "drafts/published"
DRAFTS_MD = "DRAFTS.md"

# 초안 목록 종류: news(뉴스 카드, DRAFTS.md) / housing(청약 공고 카드, HOUSING.md)
QUEUES = {
    "news": {"pending": PENDING_DIR, "published": PUBLISHED_DIR, "md": DRAFTS_MD},
    "housing": {"pending": "drafts/pending", "published": "drafts/published", "md": "README.md"},
}


def queue_cfg(queue: str = "news") -> dict[str, str]:
    return QUEUES.get(queue or "news", QUEUES["news"])


def repo_root(start: str | Path | None = None) -> Path:
    """저장소 최상위 폴더(.git 이 있는 곳)를 찾는다. 못 찾으면 program의 상위 폴더."""
    here = Path(start or Path(__file__).resolve().parent.parent)
    for path in [here, *here.parents]:
        if (path / ".git").exists():
            return path
    return here.parent


def now_kst() -> datetime:
    return datetime.now(KST)


def pending_path(root: Path, queue: str = "news") -> Path:
    return root / queue_cfg(queue)["pending"]


def load_pending(root: Path, queue: str = "news") -> list[dict[str, Any]]:
    folder = pending_path(root, queue)
    if not folder.exists():
        return []
    drafts = []
    for file in sorted(folder.glob("*.json")):
        try:
            drafts.append(json.loads(file.read_text(encoding="utf-8")))
        except Exception:
            continue
    return sorted(drafts, key=lambda d: d.get("number", 0))


def clear_pending(root: Path, queue: str = "news") -> int:
    folder = pending_path(root, queue)
    if not folder.exists():
        return 0
    removed = 0
    for file in folder.glob("*.json"):
        file.unlink()
        removed += 1
    return removed


def save_draft(root: Path, draft: dict[str, Any], queue: str = "news") -> Path:
    folder = pending_path(root, queue)
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{draft['number']:02d}.json"
    out.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def move_to_published(root: Path, draft: dict[str, Any], media_id: str, queue: str = "news") -> None:
    src = pending_path(root, queue) / f"{draft['number']:02d}.json"
    folder = root / queue_cfg(queue)["published"]
    folder.mkdir(parents=True, exist_ok=True)
    draft = {**draft, "published_at": now_kst().isoformat(timespec="seconds"), "media_id": media_id}
    stamp = now_kst().strftime("%Y%m%d_%H%M%S")
    (folder / f"{stamp}_{draft['number']:02d}.json").write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if src.exists():
        src.unlink()


def raw_url(root: Path, rel_path: str) -> str:
    """저장소 안 파일의 공개 이미지 주소 (raw.githubusercontent.com)."""
    repo = os.getenv("GITHUB_IMAGE_REPO", "").strip()
    branch = (os.getenv("GITHUB_IMAGE_BRANCH", "") or "main").strip()
    if not repo:
        return rel_path
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{rel_path}"


def write_drafts_md(root: Path) -> Path:
    """GitHub에서 보는 초안 목록 파일을 다시 만든다."""
    drafts = load_pending(root)
    repo = os.getenv("GITHUB_IMAGE_REPO", "").strip()
    actions_url = f"https://github.com/{repo}/actions" if repo else "Actions 탭"

    lines: list[str] = [
        f"# 오늘의 카드뉴스 초안 ({now_kst().strftime('%Y-%m-%d %H:%M')} 기준)",
        "",
    ]
    if not drafts:
        lines += [
            "지금은 기다리는 초안이 없습니다.",
            "",
            f"[Actions]({actions_url}) → **카드뉴스 초안 만들기** → Run workflow 를 누르면 새 초안이 만들어집니다.",
            "",
        ]
        out = root / DRAFTS_MD
        out.write_text("\n".join(lines), encoding="utf-8")
        return out

    lines += [
        f"**초안 {len(drafts)}개**가 발행을 기다리고 있습니다.",
        "",
        "## 올리는 방법",
        "",
        f"1. [Actions]({actions_url}) → **카드뉴스 발행** → **Run workflow** 클릭",
        "2. 올리고 싶은 번호를 적습니다. 예: `1,3,7` / 전부 올리려면 `all`",
        "3. 초록색 **Run workflow** 클릭",
        "",
        "> 올린 초안은 이 목록에서 사라집니다. 올리지 않은 초안은 다음 초안이 만들어질 때 교체됩니다.",
        "",
        "---",
        "",
    ]

    for d in drafts:
        warn = d.get("warnings") or []
        lines += [
            f"## {d['number']}. [{d.get('keyword', '')}] {d.get('series_title') or d.get('title', '')}",
            "",
            f"- 기사: [{d.get('title', '')}]({d.get('link', '')}) · {d.get('source', '')}",
            f"- 작성 모델: `{d.get('used_model', '')}` · 기사 {d.get('article_count', 1)}건 / 본문 {d.get('article_chars', 0)}자",
        ]
        if warn:
            lines.append(f"- ⚠️ 확인 필요 {len(warn)}건: " + " / ".join(str(w)[:60] for w in warn[:3]))
        lines += ["", "<p>"]
        for url in d.get("image_urls", []):
            lines.append(f'<img src="{url}" width="150">')
        lines += ["</p>", ""]

        titles = d.get("card_titles") or []
        if titles:
            lines += ["| 장 | 제목 |", "| --- | --- |"]
            lines += [f"| {i + 1} | {t} |" for i, t in enumerate(titles)]
            lines.append("")

        lines += [
            "<details><summary>인스타 캡션 보기</summary>",
            "",
            "```",
            str(d.get("caption", "")).strip(),
            "```",
            "",
            "</details>",
            "",
            "---",
            "",
        ]

    out = root / DRAFTS_MD
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
