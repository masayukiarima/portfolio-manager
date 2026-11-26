"""fetch モジュールのうちブラウザ無しで検証できる部分。"""
from pathlib import Path

from portfolio import fetch
from portfolio.parsers import decode_html, detect


def test_pages_registry_is_consistent():
    for key, spec in fetch.PAGES.items():
        assert spec.key == key
        assert spec.url.startswith("https://")
        assert spec.ready and spec.note
        assert spec.subdir in ("", "assets", "funds", "orders")


def test_out_path_is_a_fixed_name_under_subdir():
    """日付を入れない。毎日同じ名前で上書きするので、取得を続けてもファイルが増えない。"""
    assert fetch.out_path(fetch.PAGES["sbi-assets"], Path("imports")) == Path("imports/assets/sbi-assets.html")
    assert fetch.out_path(fetch.PAGES["sbi-foreign"], Path("imports")) == Path("imports/sbi-foreign.html")
    # 日付ボタンで切り替える画面は、日付ではなく並び順の番号を付ける（日付だと毎日別の名前になる）
    assert fetch.out_path(fetch.PAGES["sbi-orders"], Path("imports"), "1") == Path("imports/orders/sbi-orders-1.html")


class _FakeOrdersPage:
    """現地営業日ボタンのある注文照会の代役。

    実画面と同じく、ボタンを押すと選択表示はすぐ切り替わるが、明細は応答が届くまで前の日のまま。
    """

    def __init__(self, days: list[str], active: str):
        self.days, self.active, self.shown, self.clicks = days, active, active, []

    def goto(self, url, **kw): pass
    def wait_for_load_state(self, *a, **kw): pass
    def evaluate(self, js): return f"ログアウト 国内注文日時 {self.shown}"
    def content(self): return f"<html>{self.shown} の注文</html>"

    def locator(self, selector):
        page = self

        class Buttons:
            def all_inner_texts(self): return [f" {d} " for d in page.days] + ["詳細"]

            def filter(self, has_text):
                class Button:
                    first = property(lambda b: b)
                    def get_attribute(b, name): return "rounded active" if page.active == has_text else "rounded"
                    def click(b): page.clicks.append(has_text); page.active = has_text
                return Button()
        return Buttons()

    def expect_response(self, predicate, timeout):
        page = self

        class Waiting:
            def __enter__(w): return w
            def __exit__(w, *exc): page.shown = page.active   # 応答が届いて初めて明細が入れ替わる
        return Waiting()


def test_orders_capture_saves_every_business_day(monkeypatch):
    """既定の表示は現在の約定日だけ。前の営業日のボタンも押し、明細が届いてから日付ごとに保存する。"""
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    page = _FakeOrdersPage(["2026/10/01", "2026/10/02"], active="2026/10/02")
    views = fetch._capture(page, fetch.PAGES["sbi-orders"])
    assert [v for v, _ in views] == ["1", "2"]
    assert "2026/10/01 の注文" in views[0][1] and "2026/10/02 の注文" in views[1][1]
    assert page.clicks == ["2026/10/01", "2026/10/02"]

    # 日付ボタンが無くなっていたら、表示中の画面だけを今までどおり1件で保存する
    page = _FakeOrdersPage([], active="")
    assert [v for v, _ in fetch._capture(page, fetch.PAGES["sbi-orders"])] == [""]
    assert page.clicks == []

    # 日付ボタンを持たない画面は押さずに1件
    page = _FakeOrdersPage(["2026/10/01"], active="")
    page.evaluate = lambda js: "ログアウト 預り金"
    assert [v for v, _ in fetch._capture(page, fetch.PAGES["sbi-foreign"])] == [""]
    assert page.clicks == []


def test_funds_page_comes_after_account_page():
    """保有ファンド（前日比付き）が保有証券一覧を上書きする順で取り込む。"""
    keys = list(fetch.PAGES)
    assert keys.index("sbi-account") < keys.index("sbi-funds")


def test_ready_markers_exist_in_fixtures():
    """描画完了の目印がフィクスチャ（実画面の保存）に実在すること。"""
    fixtures = {
        "sbi-assets": "sbi_my_assets.html", "sbi-foreign": "sbi_foreign_summary.html",
        "sbi-account": "sbi_account.html", "sbi-funds": "sbi_funds.html", "sbi-orders": "sbi_foreign_orders.html",
    }
    for key, name in fixtures.items():
        html = decode_html((Path("tests/fixtures") / name).read_bytes())
        assert any(t in html for t in fetch.PAGES[key].ready), key


def test_orders_page_with_no_orders_counts_as_rendered():
    """注文0件の画面は見出し行が出ない。パーサが注文画面と判定する文言を、描画完了の目印にも含める。"""
    html = ('<html><body class="sbisec"><article class="main-content">'
            '<p>指定された条件での注文履歴は見つかりませんでした。</p></article></body></html>')
    assert detect(html) == ("sbi", "orders")
    assert any(t in html for t in fetch.PAGES["sbi-orders"].ready)


def test_saved_html_prefix_forces_utf8_and_keeps_detection():
    """page.content() の先頭に付ける utf-8 宣言が、既存パーサの判定を壊さないこと。"""
    raw = Path("imports/assets").glob("*.html")
    fixture = next(iter(Path("tests/fixtures").glob("*assets*")), None) or next(raw, None)
    if fixture is None:
        return
    html = fixture.read_text(encoding="utf-8", errors="replace")
    prefixed = '<!-- saved by portfolio fetch --><meta charset="utf-8">\n' + html
    assert detect(decode_html(prefixed.encode("utf-8"))) == ("sbi", "balances")
