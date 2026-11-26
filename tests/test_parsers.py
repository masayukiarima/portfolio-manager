from datetime import date
from pathlib import Path

import pytest

from portfolio import db as dbmod
from portfolio.cli import parse_path
from portfolio.parsers import decode_html, detect_broker, parse_html, rakuten, sbi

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



def _rakuten_page(holdings_total: str, tab: str = "すべて") -> bytes:
    """明細の無い楽天「保有商品一覧」。全部売った日は残高テーブルだけが出る。"""
    return (
        f"<title>保有商品一覧-{tab} | 保有商品一覧 | 楽天証券[PC]</title><div id='table_possess_data'></div>"
        "<table class='balance-tbl'>"
        "<tr><td>資産合計</td><td>1,308,201 円</td><td>-101,741 円 -530,208 円 0 円</td></tr>"
        f"<tr><td>保有商品の評価額合計</td><td>{holdings_total} 円</td><td>-1,386,461 円 -1,513,834 円 0 円</td></tr>"
        "<tr><td>外貨預り金</td><td>1,308,201 円</td><td>+1,284,720 円 +983,626 円 -</td></tr>"
        "</table>"
    ).encode("euc_jp")


def test_rakuten_page_without_holdings():
    # 保有商品の評価額合計が 0 円なら、明細が無いのは読み落としではなく保有なし
    res = rakuten.parse(decode_html(_rakuten_page("0")))
    assert (res.holdings, res.warnings, res.covers) == ([], [], ("holdings",))
    # 評価額があるのに明細が読めないのは読み落とし。保有なしとはせず警告する
    res = rakuten.parse(decode_html(_rakuten_page("1,386,461")))
    assert res.covers == () and res.warnings == ["楽天: 明細行が1件も見つかりませんでした"]


def test_pages_say_what_they_list_in_full():
    """全件を載せる画面は covers でその範囲を言う。範囲内で載っていない銘柄は売ったとみなされる。"""
    html = decode_html((FIX / "rakuten_possess_all.html").read_bytes())
    assert rakuten.parse(html).covers == ("holdings",)   # 「すべて」タブは全資産クラス
    # 資産クラス別のタブで保存した画面は、ほかの資産クラスを載せないので範囲を言えない
    assert rakuten.parse(html.replace("保有商品一覧-すべて", "保有商品一覧-米国株式")).covers == ()

    foreign = sbi.parse(decode_html((FIX / "sbi_foreign_summary.html").read_bytes()))
    assert {h.asset_class for h in foreign.holdings} <= {c.split(":")[1] for c in foreign.covers}
    assert "holdings:国内株式" not in foreign.covers    # 国内株式は別ページ
    account = parse_html(decode_html((FIX / "sbi_account.html").read_bytes()))
    assert account.covers == ("holdings:国内株式", "funds")
    assert parse_html(decode_html((FIX / "sbi_funds.html").read_bytes())).covers == ("funds",)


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
    # 保有0件を読めなかった頃に取り込み済み（covers が空）の同じ画面でも、取り込み直せば範囲が付く
    dbmod.record_raw_import(conn, snapshot_date="2026-08-29", broker="rakuten", source_file="h.html",
                            content=sold.read_bytes(), row_count=3, kind="balances")
    capsys.readouterr()
    assert main(["import", "--db", db, str(sold), "--date", "2026-08-29"]) == 0
    captured = capsys.readouterr()
    assert "rakuten 2026-08-29 holdings 0件, balances 3件 取込 (同一内容の再取込)" in captured.out
    assert "明細行" not in captured.err
    row = conn.execute("SELECT kind, covers FROM raw_imports WHERE source_file = 'h.html'").fetchone()
    assert tuple(row) == ("balances", "holdings")
    assert conn.execute("SELECT * FROM latest_holdings").fetchall() == []
    assert snapshot_at(conn, "2026-08-29", {}).by_class.get("米国株式", 0) == 0
    assert snapshot_at(conn, "2026-08-28", {}).by_class.get("米国株式", 0) == before   # 過去の断面はそのまま

    # また買えば、その日の保有が最新になる
    assert main(["import", "--db", db, str(FIX / "rakuten_possess_all.html"), "--date", "2026-08-30"]) == 0
    assert conn.execute("SELECT COUNT(*) FROM latest_holdings").fetchone()[0] == held


def _put(conn, day: str, page: str, covers: str, holdings=(), funds=()) -> None:
    """day に page を取り込んだ状態を作る。holdings は (資産クラス, 銘柄, 評価額)、funds は (名前, 評価額)。"""
    from portfolio.models import Fund, Holding

    d = date.fromisoformat(day)
    dbmod.upsert_holdings(conn, [Holding(snapshot_date=d, broker="sbi", account_type="特定", is_nisa=False,
                                         asset_class=c, symbol=s, name=s, currency="JPY", market_value_jpy=v)
                                 for c, s, v in holdings])
    dbmod.upsert_funds(conn, [Fund(snapshot_date=d, broker="sbi", account_type="特定", is_nisa=False,
                                   name=n, market_value_jpy=v) for n, v in funds])
    dbmod.record_raw_import(conn, snapshot_date=day, broker="sbi", source_file=page, row_count=0,
                            content=f"{page} {day}".encode(), covers=covers)


def test_asset_class_sold_out_on_one_page_is_not_carried_forward(tmp_path):
    """SBI は国内株式・投信（保有証券一覧）と米国株式（外国株式）が別ページ。片方のページで1つの資産クラスを
    全部売ったら、その資産クラスだけ引き継ぎを止める。もう片方のページの取込が古くても消さない。"""
    from portfolio.analysis import snapshot_at

    conn = dbmod.connect(tmp_path / "t.db")
    account = "holdings:国内株式,funds"
    foreign = "holdings:米国株式,holdings:外国株式,holdings:外貨建MMF,holdings:現金"
    _put(conn, "2026-08-28", "account.html", account, [("国内株式", "1320", 300000)], [("eMAXIS", 500000)])
    _put(conn, "2026-08-28", "foreign.html", foreign, [("米国株式", "GOOG", 400000)])

    # 8/29: 国内株式を全部売った。保有証券一覧には投信だけが載る。外国株式ページは取り込んでいない
    _put(conn, "2026-08-29", "account.html", account, funds=[("eMAXIS", 510000)])
    s = snapshot_at(conn, "2026-08-29", {})
    assert "国内株式" not in s.by_class
    assert (s.by_class["米国株式"], s.by_class["投資信託"]) == (400000, 510000)   # 米国株式は 8/28 を引き継ぐ
    assert snapshot_at(conn, "2026-08-28", {}).by_class["国内株式"] == 300000      # 過去の断面はそのまま

    # 8/30: 外国株式ページだけ取り込んだ。投信は 8/29 を引き継ぐ
    _put(conn, "2026-08-30", "foreign.html", foreign, [("米国株式", "GOOG", 410000)])
    s = snapshot_at(conn, "2026-08-30", {})
    assert (s.by_class["米国株式"], s.by_class["投資信託"]) == (410000, 510000)

    # 8/31: 投信を全部解約した（国内株式は買い直した）。投信は推移でも latest_funds でも外れる
    _put(conn, "2026-08-31", "account.html", account, [("国内株式", "1320", 310000)])
    s = snapshot_at(conn, "2026-08-31", {})
    assert "投資信託" not in s.by_class and s.by_class["国内株式"] == 310000
    assert conn.execute("SELECT * FROM latest_funds").fetchall() == []
    assert [r["symbol"] for r in conn.execute("SELECT * FROM latest_holdings")] == ["1320"]


def test_existing_originals_get_covers_when_db_is_opened(tmp_path):
    """covers が無かった頃の DB は、開いたときに原本を読み直して一度だけ埋める。"""
    import sqlite3

    path = tmp_path / "old.db"
    conn = dbmod.connect(path)
    raw = (FIX / "sbi_account.html").read_bytes()
    dbmod.record_raw_import(conn, snapshot_date="2026-08-29", broker="sbi", source_file="a.html",
                            content=raw, row_count=8, kind="holdings+funds")
    dbmod.record_no_orders(conn, snapshot_date="2026-08-29", broker="sbi")
    conn.execute("UPDATE raw_imports SET covers = ''")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    conn = dbmod.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION
    rows = [tuple(r) for r in conn.execute("SELECT source_file, covers FROM raw_imports ORDER BY id")]
    assert rows == [("a.html", "holdings:国内株式,funds"), (dbmod.NO_ORDERS_SOURCE, "")]
    conn.close()

    # 2回目以降は読み直さない
    raw_conn = sqlite3.connect(path)
    raw_conn.execute("UPDATE raw_imports SET covers = 'x'")
    raw_conn.commit()
    raw_conn.close()
    conn = dbmod.connect(path)
    assert {r[0] for r in conn.execute("SELECT covers FROM raw_imports")} == {"x"}
