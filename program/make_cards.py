"""수도권 청약·임대 공고 → 4컷 카드 만들기 (목록은 저장소 첫 화면 README.md). 인스타에 올리지 않음.

사용 예)
    python make_cards.py                  # 오늘 접수 중/예정 공고로 카드 최대 6세트
    python make_cards.py --limit 3 --regions 서울,경기
    python make_cards.py --sample         # 예시 데이터로 디자인만 확인 (cards/sample/)
    python make_cards.py --probe          # 어떤 공고가 모이는지만 확인 (카드 안 만듦)

필요한 키 (.env 또는 GitHub Secrets)
    DATA_GO_KR_KEY       공공데이터포털 인증키 (청약홈·LH·마이홈·실거래가 공용, Decoding 키)
    GEMINI_API_KEY       (있으면) 입주자모집공고문을 읽어 납부 비율·중도금 대출·전매 등을 채움
    KAKAO_REST_API_KEY   (선택) 역·학교 거리를 더 정확하게. 없으면 OpenStreetMap 사용
키가 하나도 없어도 서울 SH 공고는 웹에서 모읍니다.
"""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from housing.pipeline import run, run_sample
from services.draft_store import repo_root


def probe() -> int:
    from housing import cards
    from housing.sources import collect_all

    notices, nationwide, status = collect_all()
    print(f"\n수도권 접수 중/예정: {len(notices)}건 (전국 청약홈 비교용 {len(nationwide)}건)")
    for n in sorted(notices, key=lambda x: (x["source"], x.get("category", "")))[:80]:
        print(f"  [{n['source']}] {cards.badge_text(n):<10} {cards.region_text(n):<16} {n.get('name', '')[:34]:<34} {cards.schedule_line(n)}  {n.get('url', '')[:90]}")
    print("\n경로 상태:")
    for k, v in status.items():
        print(f"  {k}: {v}")

    # 서울 SH 공고 상세(본문·첨부 미리보기)를 실제로 읽을 수 있는지 확인
    from housing.sources import sh_detail

    sh = [n for n in notices if n["source"] == "SH"][:2]
    for n in sh:
        try:
            text = sh_detail(n)
            print(f"\n[SH 상세] {n['name'][:40]} → 본문 {len(text):,}자, 공고문 PDF {len(n.get('doc_urls', []))}개")
            print("  " + text[:200].replace("\n", " / "))
            if n.get("doc_urls"):
                from housing.notice_doc import _download_text

                pdf = _download_text(n["doc_urls"][0])
                print(f"  공고문 PDF 글자 {len(pdf):,}자: " + pdf[:300].replace("\n", " / "))
        except Exception as exc:
            print(f"\n[SH 상세] {n['name'][:40]} → 실패: {exc}")

    # 입지 조회(카카오 또는 OpenStreetMap)가 되는지 확인
    from housing import location
    from housing.common import parse_region

    test = {"name": "고덕그라시움", "region": parse_region("서울특별시 강동구 고덕동 217")}
    try:
        print(f"\n[입지 테스트] 서울 강동구 고덕동 → {location.lookup(test)}")
    except Exception as exc:
        print(f"\n[입지 테스트] 실패: {exc}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="수도권 청약·임대 공고 4컷 카드 만들기")
    parser.add_argument("--limit", type=int, default=6, help="카드 세트 최대 개수 (기본 6)")
    parser.add_argument("--regions", type=str, default="", help="서울,경기,인천 중 고르기 (비우면 셋 다)")
    parser.add_argument("--sample", action="store_true", help="예시 데이터로 디자인 확인")
    parser.add_argument("--probe", action="store_true", help="수집만 해서 목록 출력")
    args = parser.parse_args()
    load_dotenv()
    if args.sample:
        paths = run_sample(repo_root())
        print("\n".join(str(p) for p in paths))
        sys.exit(0)
    if args.probe:
        sys.exit(probe())
    regions = [r.strip() for r in args.regions.split(",") if r.strip()] or None
    sys.exit(run(repo_root(), limit=max(1, args.limit), regions=regions))


if __name__ == "__main__":
    main()
