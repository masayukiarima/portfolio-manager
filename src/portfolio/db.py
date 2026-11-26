from __future__ import annotations

import hashlib
import sqlite3
import sys
import zlib
from datetime import datetime
from pathlib import Path

from portfolio.models import Balance, Fund, Holding, Order

DEFAULT_DB = Path("portfolio.db")
NO_ORDERS_SOURCE = "(注文照会の保存なし)"   # raw_imports.source_file。原本なしで注文0件とした日の目印
SCHEMA_VERSION = 2   # PRAGMA user_version。1: raw_imports.content を zlib 圧縮 / 2: raw_imports.covers を埋める

SCHEMA = """
CREATE TABLE IF NOT EXISTS holdings (
    id                     INTEGER PRIMARY KEY,
    snapshot_date          TEXT NOT NULL,
    broker                 TEXT NOT NULL,
    account_type           TEXT NOT NULL,
    is_nisa                INTEGER NOT NULL DEFAULT 0,
    asset_class            TEXT NOT NULL,
    symbol                 TEXT NOT NULL,
    name                   TEXT NOT NULL,
    market                 TEXT,
    currency               TEXT NOT NULL,
    quantity               REAL,
    price                  REAL,
    price_jpy              REAL,
    avg_cost               REAL,
    avg_cost_jpy           REAL,
    acquisition_amount     REAL,
    acquisition_amount_jpy REAL,
    market_value           REAL,
    market_value_jpy       REAL,
    unrealized_pnl         REAL,
    unrealized_pnl_jpy     REAL,
    unrealized_pnl_pct     REAL,
    source_file            TEXT,
    imported_at            TEXT NOT NULL,
    UNIQUE (snapshot_date, broker, account_type, asset_class, symbol)
);
CREATE INDEX IF NOT EXISTS idx_holdings_symbol ON holdings (symbol, snapshot_date);
CREATE INDEX IF NOT EXISTS idx_holdings_date   ON holdings (snapshot_date);

CREATE TABLE IF NOT EXISTS orders (
    id               INTEGER PRIMARY KEY,
    snapshot_date    TEXT NOT NULL,
    broker           TEXT NOT NULL,
    order_key        TEXT NOT NULL,
    order_no         TEXT,
    ordered_at       TEXT,
    status           TEXT NOT NULL,
    symbol           TEXT NOT NULL,
    name             TEXT NOT NULL,
    side             TEXT NOT NULL,
    account_type     TEXT NOT NULL,
    is_nisa          INTEGER NOT NULL DEFAULT 0,
    asset_class      TEXT NOT NULL,
    market           TEXT,
    currency         TEXT NOT NULL,
    quantity         REAL,
    filled_quantity  REAL,
    order_type       TEXT,
    limit_price      REAL,
    trigger_price    REAL,
    current_price    REAL,
    avg_fill_price   REAL,
    expires_on       TEXT,
    settlement       TEXT,
    condition        TEXT,
    linked_order_no  TEXT,
    source_file      TEXT,
    imported_at      TEXT NOT NULL,
    UNIQUE (snapshot_date, broker, order_key)
);
CREATE INDEX IF NOT EXISTS idx_orders_symbol ON orders (symbol, snapshot_date);
CREATE INDEX IF NOT EXISTS idx_orders_date   ON orders (snapshot_date);

CREATE TABLE IF NOT EXISTS funds (
    id                     INTEGER PRIMARY KEY,
    snapshot_date          TEXT NOT NULL,
    broker                 TEXT NOT NULL,
    account_type           TEXT NOT NULL,
    is_nisa                INTEGER NOT NULL DEFAULT 0,
    name                   TEXT NOT NULL,
    units                  REAL,
    selling_units          REAL,
    nav                    REAL,
    avg_cost               REAL,
    market_value_jpy       REAL,
    acquisition_amount_jpy REAL,
    unrealized_pnl_jpy     REAL,
    unrealized_pnl_pct     REAL,
    day_change_jpy         REAL,
    day_change_pct         REAL,
    is_accumulating        INTEGER NOT NULL DEFAULT 0,
    source_file            TEXT,
    imported_at            TEXT NOT NULL,
    UNIQUE (snapshot_date, broker, account_type, name)
);
CREATE INDEX IF NOT EXISTS idx_funds_date ON funds (snapshot_date);

CREATE TABLE IF NOT EXISTS balances (
    id                 INTEGER PRIMARY KEY,
    snapshot_date      TEXT NOT NULL,
    broker             TEXT NOT NULL,
    category           TEXT NOT NULL,
    label              TEXT NOT NULL,
    market_value_jpy   REAL,
    unrealized_pnl_jpy REAL,
    unrealized_pnl_pct REAL,
    day_change_jpy     REAL,
    day_change_pct     REAL,
    month_change_jpy   REAL,
    month_change_pct   REAL,
    realized_pnl_jpy   REAL,
    is_cash            INTEGER NOT NULL DEFAULT 0,
    is_total           INTEGER NOT NULL DEFAULT 0,
    source_file        TEXT,
    imported_at        TEXT NOT NULL,
    UNIQUE (snapshot_date, broker, category)
);
CREATE INDEX IF NOT EXISTS idx_balances_date ON balances (snapshot_date);

-- 画面から取れない資産（別口座の現金、暗号資産など）を手入力で持つ。日付ごとのスナップショット。
CREATE TABLE IF NOT EXISTS manual_assets (
    id            INTEGER PRIMARY KEY,
    snapshot_date TEXT NOT NULL,
    name          TEXT NOT NULL,
    asset_class   TEXT NOT NULL,
    amount_jpy    REAL NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'JPY',
    note          TEXT,
    updated_at    TEXT NOT NULL,
    UNIQUE (snapshot_date, name)
);

-- まとまった入出金。運用利回りを「相場で増えた分」と「入れた分」に分けるために使う。
-- 記録するのは資産全体が増減したときだけ。口座間の移動（別口座 → SBI など）は
-- 合計が動かないので入れない。出金は負値。日々の少額は追わず、大きな増減だけでよい。
CREATE TABLE IF NOT EXISTS cash_flows (
    snapshot_date TEXT NOT NULL,
    label         TEXT NOT NULL,
    amount_jpy    REAL NOT NULL,
    note          TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, label)
);

-- 銘柄の資産クラス上書き（例: GLDM → 金）。分析・レポートで使う。
CREATE TABLE IF NOT EXISTS symbol_classes (
    symbol      TEXT PRIMARY KEY,
    asset_class TEXT NOT NULL,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS raw_imports (
    id            INTEGER PRIMARY KEY,
    snapshot_date TEXT NOT NULL,
    broker        TEXT NOT NULL,
    source_file   TEXT NOT NULL,
    sha256        TEXT NOT NULL UNIQUE,
    row_count     INTEGER NOT NULL,
    imported_at   TEXT NOT NULL,
    content       BLOB NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'holdings',
    -- その画面が全件を載せている範囲（ParseResult.covers をカンマ区切り）。空なら何も言えない画面
    covers        TEXT NOT NULL DEFAULT ''
);
"""

# ビューは列の追加（_MIGRATIONS）の後に作る。定義を変えたときに作り直せるよう、毎回 DROP してから作る。
VIEWS = """
-- 全部売った銘柄は行が入らない。その資産クラスを全件載せた画面（raw_imports.covers）を、より新しい日に
-- 取り込んでいれば、そこに載っていない古い行は売った後なので最新から外す（証券会社ごと全部売った日も同じ）。
DROP VIEW IF EXISTS latest_holdings;
CREATE VIEW latest_holdings AS
SELECT h.* FROM holdings h
JOIN (SELECT broker, MAX(snapshot_date) AS d FROM holdings GROUP BY broker) m
  ON h.broker = m.broker AND h.snapshot_date = m.d
WHERE NOT EXISTS (
  SELECT 1 FROM raw_imports r WHERE r.broker = h.broker AND r.snapshot_date > h.snapshot_date
    AND (instr(',' || r.covers || ',', ',holdings,') > 0
         OR instr(',' || r.covers || ',', ',holdings:' || h.asset_class || ',') > 0));

-- 注文は「0件」も意味を持つ（全部約定・取消した）。行が0件だと前回の日付が最新のまま残るので、
-- raw_imports に残る「その証券会社の注文画面を取り込んだ日」より古い行は最新から外す。
DROP VIEW IF EXISTS latest_orders;
CREATE VIEW latest_orders AS
SELECT o.* FROM orders o
JOIN (SELECT broker, MAX(snapshot_date) AS d FROM orders GROUP BY broker) m
  ON o.broker = m.broker AND o.snapshot_date = m.d
LEFT JOIN (SELECT broker, MAX(snapshot_date) AS c FROM raw_imports
           WHERE kind LIKE '%orders%' GROUP BY broker) r ON o.broker = r.broker
WHERE r.c IS NULL OR o.snapshot_date >= r.c;

-- 投信を全部解約した日も、保有と同じく全件を載せた画面（covers に funds）より古い行を外す。
DROP VIEW IF EXISTS latest_funds;
CREATE VIEW latest_funds AS
SELECT f.* FROM funds f
JOIN (SELECT broker, MAX(snapshot_date) AS d FROM funds GROUP BY broker) m
  ON f.broker = m.broker AND f.snapshot_date = m.d
WHERE NOT EXISTS (
  SELECT 1 FROM raw_imports r WHERE r.broker = f.broker AND r.snapshot_date > f.snapshot_date
    AND instr(',' || r.covers || ',', ',funds,') > 0);

CREATE VIEW IF NOT EXISTS latest_balances AS
SELECT b.* FROM balances b
JOIN (SELECT broker, MAX(snapshot_date) AS d FROM balances GROUP BY broker) m
  ON b.broker = m.broker AND b.snapshot_date = m.d;
"""

# 既存DBへの追加列（列名, 定義）。CREATE TABLE 側にも同じ列を入れておくこと。
_MIGRATIONS = [
    ("raw_imports", "kind", "TEXT NOT NULL DEFAULT 'holdings'"),
    ("raw_imports", "covers", "TEXT NOT NULL DEFAULT ''"),
]

_HOLDING_COLS = [
    "snapshot_date", "broker", "account_type", "is_nisa", "asset_class", "symbol", "name",
    "market", "currency", "quantity", "price", "price_jpy", "avg_cost", "avg_cost_jpy",
    "acquisition_amount", "acquisition_amount_jpy", "market_value", "market_value_jpy",
    "unrealized_pnl", "unrealized_pnl_jpy", "unrealized_pnl_pct", "source_file",
]
_ORDER_COLS = [
    "snapshot_date", "broker", "order_key", "order_no", "ordered_at", "status", "symbol", "name",
    "side", "account_type", "is_nisa", "asset_class", "market", "currency", "quantity",
    "filled_quantity", "order_type", "limit_price", "trigger_price", "current_price", "avg_fill_price",
    "expires_on", "settlement", "condition", "linked_order_no", "source_file",
]


_FUND_COLS = [
    "snapshot_date", "broker", "account_type", "is_nisa", "name", "units", "selling_units",
    "nav", "avg_cost", "market_value_jpy", "acquisition_amount_jpy", "unrealized_pnl_jpy",
    "unrealized_pnl_pct", "day_change_jpy", "day_change_pct", "is_accumulating", "source_file",
]


_BALANCE_COLS = [
    "snapshot_date", "broker", "category", "label", "market_value_jpy", "unrealized_pnl_jpy",
    "unrealized_pnl_pct", "day_change_jpy", "day_change_pct", "month_change_jpy", "month_change_pct",
    "realized_pnl_jpy", "is_cash", "is_total", "source_file",
]


def pack_raw(content: bytes) -> bytes:
    """原本 HTML を raw_imports.content に入れる形（zlib 圧縮）にする。HTML は 1/8 ほどになる。"""
    return zlib.compress(content, 9)


def unpack_raw(stored: bytes) -> bytes:
    """raw_imports.content を元の HTML に戻す。"""
    return zlib.decompress(stored)


def _compress_raw_imports(conn: sqlite3.Connection) -> None:
    """無圧縮で入っている原本を圧縮し直す（user_version 1 未満のとき、一度だけ）。

    DB のほとんどを原本が占め、無圧縮だと毎日数MBずつ増えるため。sha256 は圧縮前の内容のまま。
    途中で止まってもやり直せるよう、すでに圧縮済みの行（展開した内容が sha256 と合う）は飛ばす。
    """
    changed = 0
    with conn:
        for (rid,) in conn.execute("SELECT id FROM raw_imports").fetchall():
            content, digest = conn.execute("SELECT content, sha256 FROM raw_imports WHERE id = ?", (rid,)).fetchone()
            try:
                if hashlib.sha256(zlib.decompress(content)).hexdigest() == digest:
                    continue
            except zlib.error:
                pass
            conn.execute("UPDATE raw_imports SET content = ? WHERE id = ?", (pack_raw(content), rid))
            changed += 1
        conn.execute("PRAGMA user_version = 1")
    if changed:
        conn.execute("VACUUM")  # 空いた領域をファイルから実際に返す


def connect(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, col, ddl in _MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    conn.executescript(VIEWS)
    conn.commit()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        _compress_raw_imports(conn)
    if version < 2:
        _fill_covers(conn)
    return conn


def _fill_covers(conn: sqlite3.Connection) -> None:
    """取込済みの原本を今のパーサで読み直して covers を埋める（user_version 2 未満のとき、一度だけ）。

    covers が無いと、過去に全部売った資産クラスや投信が、推移で前回値として引き継がれたまま残るため。
    読めない原本（注文照会の保存なしの目印など）は空のまま。途中で止まっても最初からやり直せばよい。
    """
    from portfolio.parsers import decode_html, parse_html

    ids = [rid for (rid,) in conn.execute("SELECT id FROM raw_imports WHERE source_file != ?", (NO_ORDERS_SOURCE,))]
    if ids:
        print(f"取込済みの原本 {len(ids)} 件を読み直しています（初回のみ）…", file=sys.stderr, flush=True)
    with conn:
        for rid in ids:
            (content,) = conn.execute("SELECT content FROM raw_imports WHERE id = ?", (rid,)).fetchone()
            try:
                covers = ",".join(parse_html(decode_html(unpack_raw(content))).covers)
            except Exception:  # noqa: BLE001 - 今のパーサで読めない原本は何も言えない画面として扱う
                continue
            conn.execute("UPDATE raw_imports SET covers = ? WHERE id = ?", (covers, rid))
        # 保有0件だけを扱っていた頃の目印（kind の no-holdings）は covers に置き換わった
        conn.execute("UPDATE raw_imports SET kind = REPLACE(REPLACE(kind, 'no-holdings+', ''), "
                     "'no-holdings', 'holdings') WHERE kind LIKE '%no-holdings%'")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _upsert(conn: sqlite3.Connection, table: str, cols: list[str], conflict: str, rows: list[dict]) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}, imported_at) "
        f"VALUES ({', '.join(':' + c for c in cols)}, :imported_at) "
        f"ON CONFLICT({conflict}) DO UPDATE SET "
        + ", ".join(f"{c}=excluded.{c}" for c in cols if c != "snapshot_date")
        + ", imported_at=excluded.imported_at"
    )
    with conn:
        for row in rows:
            row["imported_at"] = now
            conn.execute(sql, row)
    return len(rows)


def upsert_holdings(conn: sqlite3.Connection, holdings: list[Holding]) -> int:
    """同一 (snapshot_date, broker, account_type, asset_class, symbol) は上書き。"""
    return _upsert(conn, "holdings", _HOLDING_COLS,
                   "snapshot_date, broker, account_type, asset_class, symbol",
                   [h.to_row() for h in holdings])


def upsert_orders(conn: sqlite3.Connection, orders: list[Order]) -> int:
    """同一 (snapshot_date, broker, order_key) は上書き。"""
    return _upsert(conn, "orders", _ORDER_COLS, "snapshot_date, broker, order_key",
                   [o.to_row() for o in orders])


def upsert_funds(conn: sqlite3.Connection, funds: list[Fund]) -> int:
    """同一 (snapshot_date, broker, account_type, name) は上書き。"""
    return _upsert(conn, "funds", _FUND_COLS, "snapshot_date, broker, account_type, name",
                   [f.to_row() for f in funds])


def upsert_balances(conn: sqlite3.Connection, balances: list[Balance]) -> int:
    """同一 (snapshot_date, broker, category) は上書き。"""
    return _upsert(conn, "balances", _BALANCE_COLS, "snapshot_date, broker, category",
                   [b.to_row() for b in balances])


def upsert_manual_asset(conn: sqlite3.Connection, *, snapshot_date: str, name: str,
                        asset_class: str, amount_jpy: float, currency: str = "JPY",
                        note: str | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO manual_assets (snapshot_date, name, asset_class, amount_jpy, currency, note, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(snapshot_date, name) DO UPDATE SET asset_class=excluded.asset_class, "
            "amount_jpy=excluded.amount_jpy, currency=excluded.currency, note=excluded.note, "
            "updated_at=excluded.updated_at",
            (snapshot_date, name, asset_class, amount_jpy, currency, note,
             datetime.now().isoformat(timespec="seconds")),
        )


def delete_manual_asset(conn: sqlite3.Connection, *, snapshot_date: str, name: str) -> int:
    with conn:
        cur = conn.execute("DELETE FROM manual_assets WHERE snapshot_date = ? AND name = ?", (snapshot_date, name))
    return cur.rowcount


def upsert_cash_flow(conn: sqlite3.Connection, *, snapshot_date: str, label: str,
                     amount_jpy: float, note: str | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO cash_flows (snapshot_date, label, amount_jpy, note, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(snapshot_date, label) DO UPDATE SET amount_jpy=excluded.amount_jpy, "
            "note=excluded.note, updated_at=excluded.updated_at",
            (snapshot_date, label, amount_jpy, note, datetime.now().isoformat(timespec="seconds")),
        )


def delete_cash_flow(conn: sqlite3.Connection, *, snapshot_date: str, label: str) -> int:
    with conn:
        cur = conn.execute("DELETE FROM cash_flows WHERE snapshot_date = ? AND label = ?",
                           (snapshot_date, label))
    return cur.rowcount


def set_symbol_class(conn: sqlite3.Connection, symbol: str, asset_class: str | None, note: str | None = None) -> None:
    """asset_class が None なら上書きを削除する。"""
    with conn:
        if asset_class is None:
            conn.execute("DELETE FROM symbol_classes WHERE symbol = ?", (symbol,))
        else:
            conn.execute(
                "INSERT INTO symbol_classes (symbol, asset_class, note) VALUES (?, ?, ?) "
                "ON CONFLICT(symbol) DO UPDATE SET asset_class=excluded.asset_class, note=excluded.note",
                (symbol, asset_class, note),
            )


def symbol_classes(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["symbol"]: r["asset_class"] for r in conn.execute("SELECT symbol, asset_class FROM symbol_classes")}


def record_raw_import(conn: sqlite3.Connection, *, snapshot_date: str, broker: str,
                      source_file: str, content: bytes, row_count: int,
                      kind: str = "holdings", covers: str = "") -> bool:
    """取込元HTMLを原本として保存する。同一内容 (sha256) は二重登録しない。新規登録なら True。

    content は圧縮して入れる（取り出すときは unpack_raw）。sha256 は圧縮前の内容のハッシュ。
    covers はその画面が全件を載せている範囲（ParseResult.covers をカンマ区切り）。
    同一内容の再取込でも kind と covers は今回の解析結果に合わせる（パーサを直して同じ画面の読み方が
    変わったとき、取込済みの画面にも反映できるように）。
    """
    digest = hashlib.sha256(content).hexdigest()
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO raw_imports "
            "(snapshot_date, broker, source_file, sha256, row_count, imported_at, content, kind, covers) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (snapshot_date, broker, source_file, digest, row_count,
             datetime.now().isoformat(timespec="seconds"), pack_raw(content), kind, covers),
        )
        if cur.rowcount == 0:
            conn.execute("UPDATE raw_imports SET kind = ?, covers = ? WHERE sha256 = ?", (kind, covers, digest))
    return cur.rowcount == 1


def record_no_orders(conn: sqlite3.Connection, *, snapshot_date: str, broker: str) -> bool:
    """注文照会を保存しなかった日を「注文0件の取込」として残す。新規登録なら True。

    原本の HTML が無いので、日付と証券会社を内容の代わりにする（同じ日は二重登録されない）。
    """
    return record_raw_import(conn, snapshot_date=snapshot_date, broker=broker,
                             source_file=NO_ORDERS_SOURCE, row_count=0, kind="orders",
                             content=f"no orders: {broker} {snapshot_date}".encode())
