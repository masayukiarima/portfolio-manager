"""明細の積み上げと証券会社の残高サマリの突合（analysis.reconcile）。"""
from portfolio.analysis import reconcile


def _h(broker, cls, mv, day="2026-11-26"):
    return {"broker": broker, "asset_class": cls, "market_value_jpy": mv, "snapshot_date": day}


def _f(broker, mv, day="2026-11-26"):
    return {"broker": broker, "market_value_jpy": mv, "snapshot_date": day}


def _b(broker, cat, mv, day="2026-11-26", total=False):
    return {"broker": broker, "category": cat, "market_value_jpy": mv, "snapshot_date": day, "is_total": total}


def test_sold_holdings_left_in_details_are_reported():
    """2026-11-26: 楽天の NVDA を全部売ったのに前日の明細が残り、預り金と二重に数えた。残高サマリとのずれで分かる。"""
    hold = [_h("rakuten", "米国株式", 1_386_287, day="2026-11-25")]
    bals = [_b("rakuten", "米国株式", 0), _b("rakuten", "保有商品合計", 0, total=True),
            _b("rakuten", "預り金(外貨)", 1_308_201)]
    [w] = reconcile(hold, [], bals)
    assert w.startswith("rakuten: ") and "米国株式 明細 1,386,287円 / 残高サマリ 0円（+1,386,287円）" in w
    assert "違う日付の行があります（2026-11-25）" in w
    assert reconcile([], [], bals) == []   # 明細が残っていなければずれない


def test_details_matching_the_summary_are_quiet():
    hold = [_h("sbi", "米国株式", 18_000_000), _h("sbi", "外国株式", 283_000), _h("sbi", "国内株式", 1_490_750),
            _h("sbi", "外貨建MMF", 672_020), _h("sbi", "現金", 387_471)]   # 預り金は比べない
    # SBI の My資産は投資信託を前日の基準価額で出すので、1日分の値動き程度のずれは許す
    funds = [_f("sbi", 7_286_920)]
    bals = [_b("sbi", "米国株式", 18_283_026 + 5_000), _b("sbi", "国内株式", 1_490_750),
            _b("sbi", "外貨建MMF", 672_020), _b("sbi", "投資信託", 7_331_754),
            _b("sbi", "預り金(USD)", 387_471), _b("sbi", "合計", 29_403_013, total=True)]
    assert reconcile(hold, funds, bals) == []


def test_missing_details_and_unknown_brokers():
    # 残高サマリにある商品の明細が丸ごと無い（読み落とし）
    [w] = reconcile([], [], [_b("sbi", "投資信託", 7_331_754)])
    assert "投資信託 明細 0円 / 残高サマリ 7,331,754円" in w
    # 投信の明細が大きくずれていれば、投資信託の許容幅（10%）でも見つかる
    assert reconcile([], [_f("sbi", 6_000_000)], [_b("sbi", "投資信託", 7_331_754)]) != []
    # 残高サマリの無い証券会社は比べない
    assert reconcile([_h("monex", "米国株式", 100_000)], [], []) == []
