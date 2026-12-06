"""골라 놓은 청약 카드를 릴스(9:16 MP4)로 만드는 CLI. 인스타에는 올리지 않는다.

사용 예)
    python make_reels.py --numbers 1           # 1번 카드 세트 → 릴스 1개
    python make_reels.py --numbers 1,3         # 여러 개 (한 번에 3개 권장)
    python make_reels.py                       # 기다리는 카드 중 앞 3개
    python make_reels.py --numbers 1 --preview    # 음성 없이 화면만 (PNG)
    python make_reels.py --numbers 1 --script-only  # 대본 JSON만 확인

영상은 reels/<날짜>/draftNN.mp4 로 저장되고, 초안 JSON에 주소가 기록돼
publish.py --media reels 로 인스타 릴스에 올릴 수 있다. (ffmpeg 필요)
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from dotenv import load_dotenv

from housing.reels import build_script
from housing.store import write_housing_md
from services.draft_store import load_pending, now_kst, raw_url, repo_root, save_draft
from services.reels_renderer import normalize_script, render_preview, render_reels

MAX_PER_RUN = 3


def parse_numbers(spec: str, available: list[int]) -> list[int]:
    spec = (spec or "").strip().lower()
    if spec in ("all", "전체", "*"):
        return available
    picked: list[int] = []
    for chunk in spec.replace(" ", "").split(","):
        if not chunk:
            continue
        if "-" in chunk:
            start, _, end = chunk.partition("-")
            try:
                picked.extend(range(int(start), int(end) + 1))
            except ValueError:
                continue
            continue
        try:
            picked.append(int(chunk))
        except ValueError:
            continue
    return [n for n in dict.fromkeys(picked) if n in available]


def main() -> None:
    parser = argparse.ArgumentParser(description="청약 카드를 릴스(9:16 MP4)로 만들기")
    parser.add_argument("--numbers", type=str, default="", help="예: 1 / 1,3 / all (비우면 앞 3개)")
    parser.add_argument("--preview", action="store_true", help="음성 없이 화면 PNG만 만들기")
    parser.add_argument("--script-only", action="store_true", help="대본 JSON만 출력")
    args = parser.parse_args()

    load_dotenv()
    root = repo_root()
    drafts = load_pending(root, "housing")
    if not drafts:
        print("[릴스] 기다리는 카드가 없습니다. 먼저 '청약 카드 만들기'를 실행하세요.", flush=True)
        sys.exit(2)

    available = [d["number"] for d in drafts]
    targets = available[:MAX_PER_RUN] if not (args.numbers or "").strip() else parse_numbers(args.numbers, available)
    if not targets:
        print(f"[릴스] 번호를 찾지 못했습니다. 지금 있는 번호: {', '.join(map(str, available))}", flush=True)
        sys.exit(2)
    if len(targets) > MAX_PER_RUN and not (args.preview or args.script_only):
        print(f"[릴스] 한 번에 {MAX_PER_RUN}개까지만 만듭니다. 이번엔 {', '.join(map(str, targets[:MAX_PER_RUN]))}번.", flush=True)
        targets = targets[:MAX_PER_RUN]

    by_number = {d["number"]: d for d in drafts}
    date_dir = now_kst().strftime("%Y%m%d")
    made, failed = 0, 0
    for num in targets:
        draft = by_number[num]
        script = draft.get("reels") if isinstance(draft.get("reels"), dict) else None
        if not script or not script.get("sentences"):
            script = build_script(draft)
            draft["reels"] = script
        if not script.get("backgrounds"):
            script["backgrounds"] = [p for p in (draft.get("image_paths") or [])[:3] if p]
            script.setdefault("background_blur", 26)
        if args.script_only:
            print(json.dumps(script, ensure_ascii=False, indent=2), flush=True)
            continue

        script = normalize_script(script, draft.get("series_title") or draft.get("title") or "")
        out_dir = root / "reels" / date_dir
        mp4 = out_dir / f"draft{num:02d}.mp4"
        cover = out_dir / f"draft{num:02d}_cover.jpg"
        print(f"\n[{num}] {draft.get('series_title')} · {len(script['sentences'])}문장", flush=True)
        try:
            if args.preview:
                paths = render_preview(script, out_dir / f"preview{num:02d}", root=root)
                print(f"[{num}] 화면 {len(paths)}장 → {paths[0].parent}", flush=True)
                continue
            t0 = time.time()
            info = render_reels(script, mp4, cover, root=root, log=lambda m: print("  " + m, flush=True))
            reels = dict(draft.get("reels") or {})
            reels.update({
                "video_path": f"reels/{date_dir}/draft{num:02d}.mp4",
                "video_url": raw_url(root, f"reels/{date_dir}/draft{num:02d}.mp4"),
                "cover_path": f"reels/{date_dir}/draft{num:02d}_cover.jpg",
                "cover_url": raw_url(root, f"reels/{date_dir}/draft{num:02d}_cover.jpg"),
                "duration": info["duration"],
                "rendered_at": now_kst().isoformat(timespec="seconds"),
            })
            draft["reels"] = reels
            save_draft(root, draft, "housing")
            made += 1
            print(f"[{num}] 완료: {info['duration']}초 · {mp4.name} ({time.time() - t0:.0f}초 걸림)", flush=True)
        except Exception as exc:
            failed += 1
            print(f"[{num}] 실패: {exc}", flush=True)

    write_housing_md(root)
    if not (args.preview or args.script_only):
        print(f"\n[릴스] 성공 {made}개 / 실패 {failed}개", flush=True)
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
