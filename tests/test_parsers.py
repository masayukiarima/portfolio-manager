from datetime import date
from pathlib import Path

import pytest

from portfolio import db as dbmod
from portfolio.cli import parse_path
from portfolio.parsers import decode_html, detect_broker, rakuten, sbi

FIX = Path(__file__).parent / "fixtures"
MMF = "ブラックロック・スーパー・マネー・マーケット・ファンド（米ドル）"


def test_sbi_parse():
    html = decode_html((FIX / "sbi_foreign_summary.html").read_bytes())
    assert detect_broker(html) == "sbi"
    res = sbi.parse(html)
    assert res.warnings == []
    assert res.snapshot_date == date(2026, 8, 29)
    by = {(h.account_type, h.symbol): h for h in res.holdings}
    assert set(by) == {("特定", "GOOG"), ("特定", "GLDM"), ("NISA", "PFE"), ("特定", MMF), ("-", "USD")}

    g = by[("特定", "GOOG")]
    assert (g.name, g.market, g.currency) == ("アルファベット C", "NASDAQ", "USD")
    assert (g.quantity, g.price, g.price_jpy) == (10, 342.88, 54709)
    assert (g.avg_cost, g.acquisition_amount, g.acquisition_amount_jpy) == (163.84, 1638.40, 243110)
    assert (g.market_value, g.market_value_jpy) == (3428.80, 547099)
    assert (g.unrealized_pnl, g.unrealized_pnl_jpy) == (1790.40, 303989)
    assert g.is_nisa is False and g.asset_class == "米国株式"

    p = by[("NISA", "PFE")]
    assert p.is_nisa is True
    assert (p.unrealized_pnl, p.unrealized_pnl_jpy) == (-95.88, 5982)

    m = by[("特定", MMF)]
    assert m.asset_class == "外貨建MMF"
    assert (m.quantity, m.market_value, m.market_value_jpy, m.unrealized_pnl_jpy) == (4201.96, 4201.96, 670464, 87486)

    c = by[("-", "USD")]
    assert c.asset_class == "現金" and (c.market_value, c.market_value_jpy) == (3569.58, 569562)


def test_rakuten_parse():
    raw = (FIX / "rakuten_possess_all.html").read_bytes()
    html = decode_html(raw)
    assert "楽天証券" in html  # EUC-JP を正しく復号できている
    assert detect_broker(html) == "rakuten"
    res = rakuten.parse(html, year_hint=2026)
    assert res.warnings == []
    assert res.snapshot_date == date(2026, 8, 29)
    by = {h.symbol: h for h in res.holdings}
    assert set(by) == {"ABT", "NVDA", "7203"}

    a = by["ABT"]
    assert (a.asset_class, a.account_type, a.is_nisa, a.currency) == ("米国株式", "特定", False, "USD")
    assert (a.quantity, a.avg_cost, a.price) == (1, 83.47, 112.47)
    assert (a.market_value, a.market_value_jpy, a.unrealized_pnl_jpy, a.unrealized_pnl_pct) == (112.47, 18001, 4839, 36.76)
    assert a.acquisition_amount == 83.47 and a.unrealized_pnl == 29.0

    n = by["NVDA"]
    assert n.is_nisa is True and n.account_type == "NISA成長"

    t = by["7203"]
    assert (t.asset_class, t.currency) == ("国内株式", "JPY")
    assert (t.price, t.price_jpy, t.market_value, t.market_value_jpy) == (2650, 2650, 265000, 265000)
    assert (t.acquisition_amount_jpy, t.unrealized_pnl_jpy) == (250000, 15000)


def test_rakuten_without_year_hint():
    html = decode_html((FIX / "rakuten_possess_all.html").read_bytes())
    assert rakuten.parse(html).snapshot_date is None


def test_import_is_idempotent(tmp_path):
    conn = dbmod.connect(tmp_path / "t.db")
    _, res = parse_path(FIX / "sbi_foreign_summary.html")
    dbmod.upsert_holdings(conn, res.holdings)
    dbmod.upsert_holdings(conn, res.holdings)  # 同じ日付の再取込は上書き
    assert conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM holdings WHERE is_nisa = 1").fetchone()[0] == 1

    raw = (FIX / "sbi_foreign_summary.html").read_bytes()
    kw = dict(snapshot_date="2026-08-29", broker="sbi", source_file="x.html", content=raw, row_count=5)
    assert dbmod.record_raw_import(conn, **kw) is True
    assert dbmod.record_raw_import(conn, **kw) is False

    latest = conn.execute("SELECT broker, COUNT(*) FROM latest_holdings GROUP BY broker").fetchall()
    assert [tuple(r) for r in latest] == [("sbi", 5)]


def test_expand_handles_glob_metachars_in_filename(tmp_path):
    from portfolio.cli import _expand

    # 楽天の保存ファイル名は "[PC]" を含む。bash が展開済みの実パスを glob と誤認しないこと
    f = tmp_path / "保有商品一覧 _ 楽天証券[PC].html"
    f.write_text("x", encoding="utf-8")
    assert _expand(str(f)) == [f]
    # 存在しないパスは glob パターンとして扱う
    assert _expand(str(tmp_path / "*.html")) == [f]
    assert _expand(str(tmp_path / "nothing*.html")) == []
    # 「ウェブページ、完全」の付随フォルダ (<name>_files/) 内の HTML は再帰 glob から除外
    sub = tmp_path / "page_files"
    sub.mkdir()
    (sub / "frame.html").write_text("x", encoding="utf-8")
    assert _expand(str(tmp_path / "**" / "*.html")) == [f]


def test_unknown_file_raises(tmp_path):
    f = tmp_path / "x.html"
    f.write_text("<html><body>hello</body></html>", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_path(f)


def _rakuten_page(holdings_total: str) -> bytes:
    """明細の無い楽天「保有商品一覧」。全部売った日は残高テーブルだけが出る。"""
    return (
        "<title>保有商品一覧 | 楽天証券[PC]</title><div id='table_possess_data'></div>"
        "<table class='balance-tbl'>"
        "<tr><td>資産合計</td><td>1,308,201 円</td><td>-101,741 円 -530,208 円 0 円</td></tr>"
        f"<tr><td>保有商品の評価額合計</td><td>{holdings_total} 円</td><td>-1,386,461 円 -1,513,834 円 0 円</td></tr>"
        "<tr><td>外貨預り金</td><td>1,308,201 円</td><td>+1,284,720 円 +983,626 円 -</td></tr>"
        "</table>"
    ).encode("euc_jp")


def test_rakuten_page_without_holdings():
    # 保有商品の評価額合計が 0 円なら、明細が無いのは読み落としではなく保有なし
    res = rakuten.parse(decode_html(_rakuten_page("0")))
    assert (res.holdings, res.warnings, res.no_holdings) == ([], [], True)
    # 評価額があるのに明細が読めないのは読み落とし。保有なしとはせず警告する
    res = rakuten.parse(decode_html(_rakuten_page("1,386,461")))
    assert res.no_holdings is False and res.warnings == ["楽天: 明細行が1件も見つかりませんでした"]
    # 明細のある画面は保有なしにならない
    assert rakuten.parse(decode_html((FIX / "rakuten_possess_all.html").read_bytes())).no_holdings is False


def test_import_of_page_without_holdings_drops_sold_holdings(tmp_path, capsys):
    from portfolio.analysis import snapshot_at
    from portfolio.cli import main

    db = str(tmp_path / "t.db")
    assert main(["import", "--db", db, str(FIX / "rakuten_possess_all.html"), "--date", "2026-08-28"]) == 0
    conn = dbmod.connect(Path(db))
    held = conn.execute("SELECT COUNT(*) FROM latest_holdings WHERE broker = 'rakuten'").fetchone()[0]
    assert held > 0
    before = snapshot_at(conn, "2026-08-28", {}).by_class.get("米国株式", 0)
    assert before > 0

    # 翌日に全部売った画面を取り込むと、前日の保有は最新から外れる（推移でも引き継がない）
    sold = tmp_path / "h.html"
    sold.write_bytes(_rakuten_page("0"))
    # 保有0件を読めなかった頃に取り込み済み（kind が balances だけ）の同じ画面でも、取り込み直せば目印が付く
    dbmod.record_raw_import(conn, snapshot_date="2026-08-29", broker="rakuten", source_file="h.html",
                            content=sold.read_bytes(), row_count=3, kind="balances")
    capsys.readouterr()
    assert main(["import", "--db", db, str(sold), "--date", "2026-08-29"]) == 0
    captured = capsys.readouterr()
    assert "rakuten 2026-08-29 holdings 0件, balances 3件 取込 (同一内容の再取込)" in captured.out
    assert "明細行" not in captured.err
    assert conn.execute("SELECT kind FROM raw_imports WHERE source_file = 'h.html'").fetchone()[0] \
        == "no-holdings+balances"
    assert conn.execute("SELECT * FROM latest_holdings").fetchall() == []
    assert snapshot_at(conn, "2026-08-29", {}).by_class.get("米国株式", 0) == 0
    assert snapshot_at(conn, "2026-08-28", {}).by_class.get("米国株式", 0) == before   # 過去の断面はそのまま

    # また買えば、その日の保有が最新になる
    assert main(["import", "--db", db, str(FIX / "rakuten_possess_all.html"), "--date", "2026-08-30"]) == 0
    assert conn.execute("SELECT COUNT(*) FROM latest_holdings").fetchone()[0] == held
