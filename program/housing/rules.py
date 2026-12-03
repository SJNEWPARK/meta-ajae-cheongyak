"""대출·전매제한·실거주의무·재당첨제한·1순위 자격 판정 (config/rules.json 기준).

청약홈 공고에 '투기과열지구·조정대상지역·분양가상한제' 표시가 있으면 그것을 먼저 쓰고,
없으면(무순위·임대 등) 주소로 규제지역 여부를 판단한다.
결과는 '추정' 성격이므로 카드에 항상 '공고문 확인' 문구를 함께 쓴다.
"""

from __future__ import annotations

from typing import Any

from .common import in_area_list, money, parse_date, rules, today_kst


def _years(v: float | int | None) -> str:
    if v is None:
        return "-"
    if v == 0:
        return "없음"
    if v < 1:
        return f"{int(round(v * 12))}개월"
    return f"{int(v) if float(v).is_integer() else v}년"


def region_status(n: dict[str, Any]) -> dict[str, Any]:
    cfg = rules()
    region = n.get("region") or {}
    sido, sigungu = region.get("sido"), region.get("sigungu")
    flags = n.get("flags") or {}
    by_addr = in_area_list(cfg["regulated_areas"], sido, sigungu)
    speculative = flags.get("speculative")
    adjusted = flags.get("adjusted")
    regulated = bool(speculative or adjusted) if (speculative is not None or adjusted is not None) else by_addr
    # 시군구(또는 규제가 구 단위로 갈리는 시의 구)를 모르는 경기·인천 공고는 판단 불가
    entries = cfg["regulated_areas"].get(sido or "", []) or []
    split_city = bool(sigungu) and " " not in sigungu and any(e.startswith(sigungu + " ") for e in entries)
    unknown = speculative is None and adjusted is None and sido != "서울" and (not sigungu or split_city)
    lp_cfg = cfg["land_permit_areas"].get(sido or "", {})
    land_permit = in_area_list(cfg["land_permit_areas"], sido, sigungu)
    until = lp_cfg.get("until") if isinstance(lp_cfg, dict) else None
    extra = lp_cfg.get("extra") if isinstance(lp_cfg, dict) else None
    if not land_permit and extra and in_area_list({sido: extra.get("areas", [])}, sido, sigungu):
        land_permit, until = True, extra.get("until")
    return {
        "regulated": regulated,
        "speculative": bool(speculative) if speculative is not None else regulated,
        "adjusted": bool(adjusted) if adjusted is not None else regulated,
        "unknown": unknown,
        "overcrowded": in_area_list(cfg["overcrowded_areas"], sido, sigungu) or sido in ("서울",),
        "land_permit": land_permit,
        "land_permit_until": until,
        "price_cap": bool(flags.get("price_cap")),
        "public_land": bool(flags.get("public_land") or flags.get("large_site")),
        "public": bool(flags.get("public")) or n.get("category") in ("공공분양", "신혼희망타운"),
    }


def loan_cap(price: float | None) -> float | None:
    if not price:
        return None
    for tier in rules()["loan"]["cap_tiers"]:
        if tier["max_price"] is None or price <= tier["max_price"]:
            return float(tier["cap"])
    return None


def deposit_need(area: float | None) -> dict[str, int] | None:
    if not area:
        return None
    for row in rules()["deposit_table"]["rows"]:
        if row["max_area"] is None or area <= row["max_area"]:
            return {k: row[k] for k in ("서울", "인천", "경기")}
    return None


def payment_plan(n: dict[str, Any], price: float | None, doc: dict[str, Any] | None) -> dict[str, Any]:
    """계약금·중도금·잔금 비율과 금액. 공고문에서 읽었으면 그 비율, 아니면 통상 비율(표시에 '예시')."""
    pay = (doc or {}).get("payment") or {}
    c, m, b = pay.get("contract_pct"), pay.get("middle_pct"), pay.get("balance_pct")
    source = "공고문"
    if not all(isinstance(x, (int, float)) for x in (c, m, b)) or abs((c or 0) + (m or 0) + (b or 0) - 100) > 1:
        move_in = n.get("dates", {}).get("move_in")
        soon = False
        if move_in:
            y, mo = map(int, move_in.split("-"))
            t = today_kst()
            soon = (y - t.year) * 12 + (mo - t.month) <= 8
        if soon:
            c, m, b, source = 20, 0, 80, "예시(준공 임박 단지 흔한 구조)"
        else:
            c, m, b, source = 10, 60, 30, "예시(통상 비율)"
    out = {"contract_pct": c, "middle_pct": m, "balance_pct": b, "source": source,
           "middle_count": pay.get("middle_count")}
    if price:
        out.update({"contract": price * c / 100, "middle": price * m / 100, "balance": price * b / 100})
    return out


def assess(n: dict[str, Any], market: dict[str, Any] | None = None, doc: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = rules()
    st = region_status(n)
    doc = doc or {}
    out: dict[str, Any] = {"region": st, "basis_date": cfg["기준일"]}
    loan = cfg["loan"]
    is_sale = n.get("kind") == "sale"
    unranked = "무순위" in (n.get("category") or "") or n.get("category") in ("임의공급", "불법행위 재공급")

    # ---------------- 대표 가격 (84㎡ 근처 최고가)
    from .market import unit_groups

    groups = unit_groups(n.get("units") or [])
    main = next((g for g in groups if 80 <= g["area"] <= 86 and g.get("price")), None) or \
        next((g for g in reversed(groups) if g.get("price")), None)
    out["main_unit"] = main
    price = main.get("price") if main else None

    if is_sale:
        ltv = loan["ltv_regulated"] if st["regulated"] else loan["ltv_unregulated"]
        cap = loan_cap(price)
        max_loan = min(price * ltv / 100, cap) if (price and cap) else (price * ltv / 100 if price else None)
        plan = payment_plan(n, price, doc)
        middle_ltv_gap = None
        if plan.get("middle_pct") and st["regulated"]:
            middle_ltv_gap = max(0, plan["middle_pct"] - ltv)
        out["loan"] = {
            "ltv": ltv,
            "cap": cap,
            "max_loan": max_loan,
            "cash_need": (price - max_loan) if (price and max_loan is not None) else None,
            "middle_text": loan["middle_loan_regulated"] if st["regulated"] else loan["middle_loan_unregulated"],
            "middle_gap_pct": middle_ltv_gap,
            "tenant_note": loan["tenant_loan_note"],
            "dsr_note": loan["dsr_note"],
            "first_home_ltv": loan["ltv_first_home"],
        }
        out["payment"] = plan
        mid = (doc.get("middle_loan") or {})
        out["middle_loan_doc"] = {k: v for k, v in mid.items() if v and v not in ("언급없음", "null")}

        # ---------------- 규제 3종
        resale_cfg = cfg["resale"]
        if st["regulated"] or st["public_land"]:
            resale = resale_cfg["regulated_or_public_land"]
        elif st["overcrowded"]:
            resale = resale_cfg["overcrowded"]
        else:
            resale = resale_cfg["other"]
        rw = cfg["rewin"]
        area = main["area"] if main else 84
        if st["speculative"] or st["price_cap"]:
            rewin = rw["speculative_or_price_cap"]
        elif st["adjusted"]:
            rewin = rw["adjusted"]
        elif st["overcrowded"]:
            rewin = rw["overcrowded_small"] if area <= 85 else rw["overcrowded_large"]
        else:
            rewin = rw["other_small"] if area <= 85 else rw["other_large"]
        if st["price_cap"]:
            duty = cfg["residence_duty"]["public_land"] if st["public_land"] else cfg["residence_duty"]["private_land"]
            residence = {"has": True, "text": duty,
                         "jeonse": f"입주가능일부터 {cfg['residence_duty']['grace_years']}년 안에만 들어가면 돼서 그 전 한 번은 전세 가능(공고문 확인)"}
        else:
            residence = {"has": False, "text": "없음", "jeonse": "실거주 의무 없음 → 전세 놓기 가능"}
        from_doc = {k: doc.get(k) for k in ("resale_limit", "residence_duty", "rewin_limit") if doc.get(k)}
        out["limits"] = {
            "resale": from_doc.get("resale_limit") or _years(resale),
            "resale_src": "공고문" if from_doc.get("resale_limit") else "규정 추정",
            "residence": from_doc.get("residence_duty") or residence["text"],
            "residence_has": residence["has"] if not from_doc.get("residence_duty") else ("없" not in str(from_doc.get("residence_duty"))),
            "jeonse": residence["jeonse"],
            "rewin": from_doc.get("rewin_limit") or _years(rewin),
            "land_permit": st["land_permit"],
        }

        # ---------------- 자격
        if unranked:
            u = cfg["unranked"]
            out["eligibility"] = {
                "mode": "무순위",
                "rows": [
                    ("누가", u["who"]),
                    ("거주", doc.get("residence_requirement") or u["residence"]),
                    ("통장", u["account"]),
                    ("재당첨", f"규제지역은 당첨되면 재당첨 제한 {out['limits']['rewin']}" if st["regulated"] else "비규제 지역은 재당첨 제한 없음이 일반적"),
                ],
            }
        else:
            r1 = cfg["rank1"]["regulated" if st["regulated"] else "unregulated"]
            rows = [("통장", f"가입 {r1['months']}개월 이상" + (f" · 납입 {cfg['rank1']['public_payments_regulated' if st['regulated'] else 'public_payments_unregulated']}회" if st["public"] else ""))]
            if r1["householder_only"]:
                rows.append(("세대주", "세대주만 1순위 (세대원 불가)"))
            else:
                rows.append(("세대원", "세대원도 1순위 가능"))
            if st["regulated"]:
                rows.append(("이력", f"세대 전원 {r1['no_win_years']}년 내 당첨 이력 없어야 · {r1['note']}"))
            if st["public"]:
                rows.append(("소득·자산", doc.get("income_asset") or "무주택 세대구성원 + 소득·자산 기준 (공고문)"))
            sido = (n.get("region") or {}).get("sido")
            if sido == "서울" and st["speculative"]:
                rows.append(("거주", f"서울 {cfg['rank1']['seoul_residence_years']}년 이상 거주자 해당지역 우선"))
            elif doc.get("residence_requirement"):
                rows.append(("거주", doc["residence_requirement"]))
            else:
                rows.append(("거주", "해당지역 우선공급 기준은 공고문 확인"))
            dep = deposit_need(main["area"] if main else None) if not st["public"] else None
            out["eligibility"] = {"mode": "1순위", "rows": rows, "deposit": dep,
                                  "deposit_area": main["label"] if main else None}
    else:
        # ---------------- 임대
        out["loan"] = {
            "rent_note": "보증금 대출: 버팀목 등 정책 전세대출 연계 여부는 공고문·은행 확인",
            "dsr_note": "무주택 요건이 있어 1주택자 전세대출 규제와는 무관한 경우가 많음",
        }
        rows = [("누가", doc.get("who") or "무주택 세대구성원 (공급 유형별 대상 다름)")]
        if doc.get("income_asset"):
            rows.append(("소득·자산", doc["income_asset"]))
        else:
            rows.append(("소득·자산", "도시근로자 월평균소득·자산 기준 (공고문)"))
        if doc.get("residence_requirement"):
            rows.append(("거주", doc["residence_requirement"]))
        if doc.get("lease_term"):
            rows.append(("기간", doc["lease_term"]))
        out["eligibility"] = {"mode": "임대", "rows": rows}
        out["limits"] = {
            "lease_term": doc.get("lease_term") or "공고문 확인",
            "conversion": doc.get("conversion") or "보증금↔월세 전환 여부 공고문 확인",
            "sublet": "전대·양도 금지",
        }
    out["unranked"] = unranked
    return out


def same_day_winners(n: dict[str, Any], others: list[dict[str, Any]]) -> list[str]:
    """당첨자 발표일이 같은 다른 단지 (민영끼리 중복 청약하면 모두 부적격 처리될 수 있음)."""
    win = (n.get("dates") or {}).get("winner")
    if not win or n.get("kind") != "sale":
        return []
    names = []
    for o in others:
        if o is n or o.get("key") == n.get("key") or o.get("kind") != "sale":
            continue
        if (o.get("dates") or {}).get("winner") == win and o.get("name"):
            names.append(o["name"])
    return sorted(set(names))[:4]


def headline_numbers(n: dict[str, Any], a: dict[str, Any], market: dict[str, Any] | None) -> dict[str, str]:
    """캡션·목록에 쓰는 한 줄 요약 숫자들."""
    out: dict[str, str] = {}
    main = a.get("main_unit")
    if main and main.get("price"):
        out["price"] = f"{main['label']} 최고 {money(main['price'])}"
    if market and market.get("ok") and main:
        item = next((i for i in market["items"] if i["label"] == main["label"]), None)
        if item and item.get("sale"):
            out["market"] = f"주변 매매 중위 {money(item['sale']['median'])} ({item['sale']['n']}건)"
            if item.get("diff_pct") is not None:
                out["diff"] = f"{item['diff_pct']:+d}%"
    loan = a.get("loan") or {}
    if loan.get("max_loan"):
        out["loan"] = f"잔금대출 최대 {money(loan['max_loan'])}(LTV {loan['ltv']}%)"
        out["cash"] = f"필요 현금 약 {money(loan['cash_need'])}"
    return out


def days_left(value: Any) -> int | None:
    d = parse_date(value)
    return (d - today_kst()).days if d else None
