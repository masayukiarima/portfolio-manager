from __future__ import annotations

import argparse
import glob
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from portfolio import db as dbmod
from portfolio.models import ParseResult
from portfolio.parsers import decode_html, parse_html

DEFAULT_IMPORT_GLOB = "imports/**/*.html"
JP_MARKET_CLOSE = time(15, 30)   # 東証の大引け
NAV_PUBLISHED = time(18, 0)      # 投資信託の基準価額が出そろう目安（17時台はまだ前日分だった）
RECOMMENDED = "平日 21:00〜22:30"  # 国内は引け後、投信は公表後、米国はまだ開いていない時間帯


def us_market_open(d: date) -> time:
    """米国市場の寄り付き（日本時間）。夏時間は22:30、冬時間は23:30。"""
    def nth_sunday(month: int, n: int) -> date:
        first = d.replace(month=month, day=1)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))

    dst = nth_sunday(3, 2) <= d < nth_sunday(11, 1)
    return time(22, 30) if dst else time(23, 30)


def timing_notes(mtime: datetime, result: ParseResult, today: date) -> list[str]:
    """保存時刻から「その画面がいつの値か」を判断して助言する。

    取込日はファイルの更新日時から決まるので、保存し直すのを忘れると前の日に入る。
    国内株式は大引け前だと前営業日の終値、投資信託は夕方の公表前だとその日の基準価額が出ておらず、
    米国株式は寄り付き後だと場中の値になる。3つが揃うのが RECOMMENDED の時間帯。
    """
    notes = []
    if mtime.date() < today:
        # 注文照会は保存し直さなくてよい（その日は注文なしとして扱う。assume_no_orders）
        advice = "" if result.kind == "orders" else "今日の値にするには保存し直してください"
        notes.append(f"{mtime:%m/%d %H:%M} 保存のファイルです。{mtime:%Y-%m-%d} 分として取り込みました。{advice}")
    if mtime.weekday() >= 5:      # 土日は市場が動かないので保存時刻を問わない
        return notes

    at, has = mtime.time(), lambda c: any(h.asset_class == c for h in result.holdings)
    if has("国内株式") and at < JP_MARKET_CLOSE:
        notes.append(f"{mtime:%H:%M} 保存なので国内株式は前営業日の終値です（東証は 15:30 引け）。"
                     f"当日の終値を入れるなら {RECOMMENDED} に保存し直してください")
    if result.funds and at < NAV_PUBLISHED:
        notes.append(f"{mtime:%H:%M} 保存なので投資信託は当日公表分の基準価額ではない可能性があります。"
                     f"{RECOMMENDED} に保存し直すと揃います")
    if has("米国株式") and at >= us_market_open(mtime.date()):
        notes.append(f"{mtime:%H:%M} 保存なので米国株式は場中の値です（寄り付き "
                     f"{us_market_open(mtime.date()):%H:%M}）。前夜の終値で揃えるなら "
                     f"{RECOMMENDED} に保存してください")
    return notes


def parse_path(path: Path, override: date | None = None) -> tuple[bytes, ParseResult]:
    """ファイルを解析し、スナップショット日付を確定させて返す。"""
    raw = path.read_bytes()
    mtime = datetime.fromtimestamp(path.stat().st_mtime)
    # 楽天の画面は年を表示しないため、ファイル更新日時の年で補完する
    result = parse_html(decode_html(raw), year_hint=mtime.year)
    snap = override or result.snapshot_date or mtime.date()
    result.snapshot_date = snap
    for r in result.all_records:
        r.snapshot_date = snap
        r.source_file = path.name
    return raw, result


def _expand(pattern: str) -> list[Path]:
    """引数をファイル一覧に展開する。

    bash はシェル側で glob を展開して実ファイル名を渡し、PowerShell/cmd は展開せずパターンを
    そのまま渡す。ファイル名に '[PC]' のような glob メタ文字が含まれることがあるため、
    まず実在するパスとして扱い、存在しない場合だけ glob パターンとみなす。
    """
    p = Path(pattern)
    if p.exists():
        return [p]
    # 「ウェブページ、完全」で保存すると付随する <name>_files/ 配下の HTML は対象外
    return sorted(
        Path(m) for m in glob.glob(pattern, recursive=True)
        if not any(part.endswith("_files") for part in Path(m).parts[:-1])
    )


def assume_no_orders(conn, newest: dict[str, date], ordered: dict[str, date], dry_run: bool) -> None:
    """注文照会を保存し直さなかった証券会社は、その日を注文なし（0件）として記録する。

    newest は注文照会以外、ordered は注文照会の、今回取り込んだ最も新しい日付（証券会社ごと）。
    保有一覧だけ新しければ「注文が無いので保存しなかった」とみなす。0件の取込として残すことで、
    前回までの注文が最新のまま残らないようにする（latest_orders）。
    """
    for broker, snap in sorted(newest.items()):
        if ordered.get(broker, date.min) >= snap:
            continue
        # その日の注文照会を取込済みなら（取込後にファイルを片付けた場合など）何もしない
        if conn.execute("SELECT 1 FROM raw_imports WHERE broker = ? AND kind LIKE '%orders%' "
                        "AND snapshot_date >= ? AND source_file != ?",
                        (broker, snap.isoformat(), dbmod.NO_ORDERS_SOURCE)).fetchone():
            continue
        text =f"{broker}: imports/orders に {snap} 分の注文照会が無いため、注文なし（0件）として"
        stale = conn.execute("SELECT COUNT(*) n, MAX(snapshot_date) d FROM latest_orders "
                             "WHERE broker = ? AND snapshot_date < ?", (broker, snap.isoformat())).fetchone()
        dropped = f"。{stale['d']} 取込の {stale['n']} 件は最新の注文から外れます" if stale["n"] else ""
        if dry_run:
            print(f"[dry-run] {text}処理します{dropped}")
            continue
        new = dbmod.record_no_orders(conn, snapshot_date=snap.isoformat(), broker=broker)
        print(f"[note] {text}処理しました{dropped}{'' if new else ' (記録済み)'}")


def cmd_import(args: argparse.Namespace) -> int:
    override = date.fromisoformat(args.date) if args.date else None
    conn = dbmod.connect(Path(args.db))
    status = 0
    patterns = args.files or [DEFAULT_IMPORT_GLOB]
    newest: dict[str, date] = {}    # 証券会社ごとの最も新しい取込日（注文照会以外）
    ordered: dict[str, date] = {}   # 同（注文照会）
    for pattern in patterns:
        paths = _expand(pattern)
        if not paths:
            print(f"[skip] 該当なし: {pattern}", file=sys.stderr)
        for path in paths:
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            try:
                raw, result = parse_path(path, override)
            except Exception as e:  # noqa: BLE001
                print(f"[error] {path}: {e}", file=sys.stderr)
                status = 1
                continue
            for w in result.warnings:
                print(f"[warn] {path.name}: {w}", file=sys.stderr)
            snap = result.snapshot_date
            seen = ordered if result.kind == "orders" else newest
            seen[result.broker] = max(snap, seen.get(result.broker, snap))
            # 1ページに複数種別が載ることがある（楽天: holdings+balances、SBI保有証券一覧: holdings+funds）
            parts = [(k, v) for k, v in (("holdings", result.holdings), ("orders", result.orders),
                                         ("funds", result.funds), ("balances", result.balances)) if v]
            # 全件を載せる画面なのに保有（投信）が無いのは、全部売った（解約した）日
            sold_out = [k for k, v in (("holdings", result.holdings), ("funds", result.funds))
                        if not v and any(c.split(":")[0] == k for c in result.covers)]
            label = f"{result.broker} {snap} " + (
                ", ".join([f"{k} 0件" for k in sold_out] + [f"{k} {len(v)}件" for k, v in parts])
                or f"{result.kind} 0件")
            notes = [] if override else timing_notes(mtime, result, date.today())
            if args.dry_run:
                _print_records(result)
                print(f"[dry-run] {path.name}: {label}")
                for t in notes:
                    print(f"[note] {path.name}: {t}")
                continue
            n = 0
            for k, v in parts:
                n += {"holdings": dbmod.upsert_holdings, "orders": dbmod.upsert_orders,
                      "funds": dbmod.upsert_funds, "balances": dbmod.upsert_balances}[k](conn, v)
            new_raw = dbmod.record_raw_import(
                conn, snapshot_date=snap.isoformat(), broker=result.broker,
                source_file=path.name, content=raw, row_count=n,
                kind="+".join(k for k, _ in parts) or result.kind, covers=",".join(result.covers),
            )
            again = "" if new_raw else " (同一内容の再取込)"
            print(f"[ok] {path.name}: {label} 取込{again}")
            for t in notes:
                print(f"[note] {path.name}: {t}")
    # ファイルを指定した取込では、指定されなかった注文照会が「保存されていない」とは言えない
    if not args.files:
        assume_no_orders(conn, newest, ordered, args.dry_run)
    return status


def cmd_show(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    where, params = ("WHERE snapshot_date = ?", (args.date,)) if args.date else ("", ())
    source = "holdings" if args.date else "latest_holdings"
    rows = conn.execute(
        f"SELECT * FROM {source} {where} ORDER BY broker, account_type, asset_class, symbol", params
    ).fetchall()
    print_holdings(rows)
    summary = conn.execute(
        "SELECT broker, snapshot_date, is_nisa, COUNT(*) n, "
        "ROUND(SUM(market_value_jpy)) mv, ROUND(SUM(unrealized_pnl_jpy)) pnl "
        f"FROM {source} {where} GROUP BY broker, snapshot_date, is_nisa ORDER BY broker, is_nisa",
        params,
    ).fetchall()
    print()
    print(f"{'broker':8} {'date':10} {'nisa':4} {'件数':>4} {'評価額(円)':>14} {'損益(円)':>12}")
    for r in summary:
        print(f"{r['broker']:8} {r['snapshot_date']:10} {r['is_nisa']:>4} {r['n']:>4} "
              f"{r['mv'] or 0:>14,.0f} {r['pnl'] or 0:>12,.0f}")
    return 0


def cmd_orders(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    where, params = ("WHERE snapshot_date = ?", (args.date,)) if args.date else ("", ())
    source = "orders" if args.date else "latest_orders"
    rows = conn.execute(
        f"SELECT * FROM {source} {where} ORDER BY broker, ordered_at DESC, order_key", params
    ).fetchall()
    print_orders(rows)
    return 0


def cmd_funds(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    where, params = ("WHERE snapshot_date = ?", (args.date,)) if args.date else ("", ())
    source = "funds" if args.date else "latest_funds"
    rows = conn.execute(
        f"SELECT * FROM {source} {where} ORDER BY broker, account_type, name", params
    ).fetchall()
    print_funds(rows)
    summary = conn.execute(
        "SELECT broker, snapshot_date, is_nisa, COUNT(*) n, "
        "ROUND(SUM(market_value_jpy)) mv, ROUND(SUM(unrealized_pnl_jpy)) pnl "
        f"FROM {source} {where} GROUP BY broker, snapshot_date, is_nisa ORDER BY broker, is_nisa",
        params,
    ).fetchall()
    print()
    print(f"{'broker':8} {'date':10} {'nisa':4} {'件数':>4} {'評価額(円)':>14} {'損益(円)':>12}")
    for r in summary:
        print(f"{r['broker']:8} {r['snapshot_date']:10} {r['is_nisa']:>4} {r['n']:>4} "
              f"{r['mv'] or 0:>14,.0f} {r['pnl'] or 0:>12,.0f}")
    return 0


def print_funds(rows) -> None:
    print(f"{'broker':8} {'口座':12} {'N':1} {'積':1} {'口数':>12} {'基準価額':>9} {'取得単価':>9} "
          f"{'評価額(円)':>12} {'損益(円)':>12} {'損益%':>7} {'前日比(円)':>10} ファンド名")
    for r in rows:
        print(f"{_g(r, 'broker'):8} {_g(r, 'account_type'):12} {'*' if _g(r, 'is_nisa') else ' '} "
              f"{'*' if _g(r, 'is_accumulating') else ' '} {_g(r, 'units') or 0:>12,.0f} "
              f"{_g(r, 'nav') or 0:>9,.0f} {_g(r, 'avg_cost') or 0:>9,.0f} "
              f"{_g(r, 'market_value_jpy') or 0:>12,.0f} {_g(r, 'unrealized_pnl_jpy') or 0:>12,.0f} "
              f"{_g(r, 'unrealized_pnl_pct') or 0:>7,.2f} {_g(r, 'day_change_jpy') or 0:>10,.0f} "
              f"{_g(r, 'name')}")


def cmd_balances(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    where, params = ("WHERE snapshot_date = ?", (args.date,)) if args.date else ("", ())
    source = "balances" if args.date else "latest_balances"
    rows = conn.execute(
        f"SELECT * FROM {source} {where} ORDER BY broker, is_total, is_cash, category", params
    ).fetchall()
    print_balances(rows)
    cash = conn.execute(
        f"SELECT broker, snapshot_date, ROUND(SUM(market_value_jpy)) cash FROM {source} {where} "
        + ("AND" if where else "WHERE") + " is_cash = 1 AND is_total = 0 GROUP BY broker, snapshot_date",
        params,
    ).fetchall()
    print()
    print(f"{'broker':8} {'date':10} {'現金同等物(円)':>14}")
    for r in cash:
        print(f"{r['broker']:8} {r['snapshot_date']:10} {r['cash'] or 0:>14,.0f}")
    return 0


def print_balances(rows) -> None:
    def num(v, fmt=",.0f"):
        return f"{v:{fmt}}" if v is not None else "-"

    print(f"{'broker':8} {'区分':12} {'C':1} {'評価額(円)':>14} {'損益(円)':>12} {'損益%':>7} "
          f"{'前日比(円)':>11} {'前月比(円)':>11} 画面表記")
    for r in rows:
        print(f"{_g(r, 'broker'):8} {_g(r, 'category'):12} {'*' if _g(r, 'is_cash') else ' '} "
              f"{num(_g(r, 'market_value_jpy')):>14} {num(_g(r, 'unrealized_pnl_jpy')):>12} "
              f"{num(_g(r, 'unrealized_pnl_pct'), ',.2f'):>7} {num(_g(r, 'day_change_jpy')):>11} "
              f"{num(_g(r, 'month_change_jpy')):>11} {_g(r, 'label')}")


def cmd_manual(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    if args.action == "add":
        snap = args.date or date.today().isoformat()
        dbmod.upsert_manual_asset(conn, snapshot_date=snap, name=args.name, asset_class=args.asset_class,
                                  amount_jpy=args.amount, currency=args.currency, note=args.note)
        print(f"[ok] {snap} {args.name} ({args.asset_class}, {args.currency}) {args.amount:,.0f}円")
    elif args.action == "delete":
        n = dbmod.delete_manual_asset(conn, snapshot_date=args.date, name=args.name)
        print(f"[ok] {n}件 削除" if n else "[skip] 該当なし")
    else:
        rows = conn.execute("SELECT * FROM manual_assets ORDER BY snapshot_date DESC, name").fetchall()
        print(f"{'date':10} {'名前':20} {'資産クラス':8} {'通貨':4} {'金額(円)':>14} メモ")
        for r in rows:
            print(f"{r['snapshot_date']:10} {r['name']:20} {r['asset_class']:8} {r['currency']:4} "
                  f"{r['amount_jpy']:>14,.0f} {r['note'] or ''}")
    return 0


def cmd_flow(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    if args.action == "add":
        snap = args.date or date.today().isoformat()
        dbmod.upsert_cash_flow(conn, snapshot_date=snap, label=args.label,
                               amount_jpy=args.amount, note=args.note)
        print(f"[ok] {snap} {args.label} {args.amount:+,.0f}円")
    elif args.action == "delete":
        n = dbmod.delete_cash_flow(conn, snapshot_date=args.date, label=args.label)
        print(f"[ok] {n}件 削除" if n else "[skip] 該当なし")
    else:
        rows = conn.execute("SELECT * FROM cash_flows ORDER BY snapshot_date DESC, label").fetchall()
        print(f"{'date':10} {'項目':20} {'金額(円)':>14} メモ")
        for r in rows:
            print(f"{r['snapshot_date']:10} {r['label']:20} {r['amount_jpy']:>+14,.0f} {r['note'] or ''}")
        print()
        print(f"合計 {sum(r['amount_jpy'] for r in rows):+,.0f}円 / {len(rows)}件")
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    from portfolio.analysis import ASSET_CLASSES, DEFAULT_SYMBOL_CLASSES

    conn = dbmod.connect(Path(args.db))
    if args.symbol and args.asset_class:
        if args.asset_class not in ASSET_CLASSES:
            print(f"資産クラスは {' / '.join(ASSET_CLASSES)} のいずれか", file=sys.stderr)
            return 2
        dbmod.set_symbol_class(conn, args.symbol, args.asset_class, args.note)
        print(f"[ok] {args.symbol} → {args.asset_class}")
    elif args.symbol and args.reset:
        dbmod.set_symbol_class(conn, args.symbol, None)
        print(f"[ok] {args.symbol} の上書きを削除")
    else:
        over = dbmod.symbol_classes(conn)
        print("既定:", ", ".join(f"{k}→{v}" for k, v in DEFAULT_SYMBOL_CLASSES.items()))
        print("上書き:", ", ".join(f"{k}→{v}" for k, v in over.items()) or "(なし)")
        print("資産クラス:", " / ".join(ASSET_CLASSES))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    import webbrowser

    from portfolio.analysis import analyze
    from portfolio.report import render

    conn = dbmod.connect(Path(args.db))
    a = analyze(conn)
    out = Path(args.output)
    out.write_text(render(a), encoding="utf-8")
    print(f"[ok] {out} を生成 ({a.as_of} 時点, 総資産 {a.total:,.0f}円, {len(a.history)} 日分の推移)")
    for w in a.warnings:
        print(f"[warn] {w}", file=sys.stderr)
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


def _page_notes() -> list[tuple[str, object]]:
    """fetch の画面一覧（--help 用）。playwright 無しでも import できる。"""
    from portfolio.fetch import PAGES
    return list(PAGES.items())


def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        import playwright  # noqa: F401
    except ImportError:
        print("playwright が入っていません: uv sync --extra fetch && uv run playwright install chromium", file=sys.stderr)
        return 2
    from portfolio import fetch as fetchmod

    if args.login_check:
        fetchmod.login_check(args.profile)
        return 0
    unknown = [k for k in args.pages if k not in fetchmod.PAGES]
    if unknown:
        print(f"[error] 不明な画面: {', '.join(unknown)}（選択肢: {', '.join(fetchmod.PAGES)}）", file=sys.stderr)
        return 2
    saved, failed = fetchmod.fetch(args.pages or None, profile=args.profile, out_dir=args.out)
    status = 1 if failed else 0
    if failed:
        print(f"[warn] 取得できなかった画面: {', '.join(failed)}", file=sys.stderr)
    if args.no_import or not saved:
        return status
    return cmd_import(argparse.Namespace(db=args.db, files=[str(s) for s in saved], date=None, dry_run=False)) or status


def cmd_sql(args: argparse.Namespace) -> int:
    """任意の SQL を実行して結果を表形式（または CSV）で表示する。sqlite3 CLI が無い環境向け。"""
    import csv
    import sqlite3

    conn = dbmod.connect(Path(args.db))
    query = Path(args.file).read_text(encoding="utf-8") if args.file else args.query
    if not query:
        print("SQL を引数か --file で指定してください", file=sys.stderr)
        return 2
    try:
        cur = conn.execute(query)
    except sqlite3.Error as e:
        print(f"SQL error: {e}", file=sys.stderr)
        return 1
    if cur.description is None:  # INSERT/UPDATE 等
        conn.commit()
        print(f"{cur.rowcount} rows affected")
        return 0
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    if args.csv:
        w = csv.writer(sys.stdout, lineterminator="\n")
        w.writerow(cols)
        w.writerows(tuple(r) for r in rows)
        return 0
    cells = [[("" if v is None else f"{v:,.2f}" if isinstance(v, float) else str(v)) for v in r] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) if cells else len(c) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for row in cells:
        print("  ".join(v.ljust(w) for v, w in zip(row, widths)))
    print(f"({len(rows)} rows)")
    return 0


def cmd_dates(args: argparse.Namespace) -> int:
    conn = dbmod.connect(Path(args.db))
    for r in conn.execute(
        "SELECT snapshot_date, broker, 'holdings' kind, COUNT(*) n FROM holdings GROUP BY 1, 2 "
        "UNION ALL "
        "SELECT snapshot_date, broker, 'orders', COUNT(*) FROM orders GROUP BY 1, 2 "
        "UNION ALL "
        "SELECT snapshot_date, broker, 'funds', COUNT(*) FROM funds GROUP BY 1, 2 "
        "UNION ALL "
        "SELECT snapshot_date, broker, 'balances', COUNT(*) FROM balances GROUP BY 1, 2 "
        "ORDER BY 1 DESC, 2, 3"
    ):
        print(f"{r['snapshot_date']}  {r['broker']:8} {r['kind']:8} {r['n']}件")
    return 0


def _g(r, k):
    return r[k] if hasattr(r, "keys") else getattr(r, k)


def _print_records(result: ParseResult) -> None:
    first = True
    for rows, printer in ((result.holdings, print_holdings), (result.orders, print_orders),
                          (result.funds, print_funds), (result.balances, print_balances)):
        if not rows:
            continue
        if not first:
            print()
        printer(rows)
        first = False


def print_holdings(rows) -> None:
    print(f"{'broker':8} {'口座':6} {'N':1} {'種別':8} {'symbol':10} {'数量':>10} "
          f"{'現在値':>10} {'評価額(円)':>12} {'損益(円)':>12} 銘柄名")
    for r in rows:
        print(f"{_g(r, 'broker'):8} {_g(r, 'account_type'):6} {'*' if _g(r, 'is_nisa') else ' '} "
              f"{_g(r, 'asset_class'):8} {_g(r, 'symbol')[:10]:10} {_g(r, 'quantity') or 0:>10,.2f} "
              f"{_g(r, 'price') or 0:>10,.2f} {_g(r, 'market_value_jpy') or 0:>12,.0f} "
              f"{_g(r, 'unrealized_pnl_jpy') or 0:>12,.0f} {_g(r, 'name')}")


def print_orders(rows) -> None:
    print(f"{'broker':8} {'注文番号':6} {'注文日時':16} {'状況':12} {'symbol':6} {'売買':2} {'口座':4} "
          f"{'数量':>6} {'約定':>4} {'種別':10} {'単価':>9} {'逆指値':>9} {'期限':10} 条件")

    def num(v):
        return f"{v:,.2f}" if v is not None else "-"

    for r in rows:
        print(f"{_g(r, 'broker'):8} {(_g(r, 'order_no') or '-'):6} {(_g(r, 'ordered_at') or ''):16} "
              f"{_g(r, 'status'):12} {_g(r, 'symbol'):6} {_g(r, 'side'):2} {_g(r, 'account_type'):4} "
              f"{_g(r, 'quantity') or 0:>6,.0f} {_g(r, 'filled_quantity') or 0:>4,.0f} "
              f"{(_g(r, 'order_type') or ''):10} {num(_g(r, 'limit_price')):>9} "
              f"{num(_g(r, 'trigger_price')):>9} {(_g(r, 'expires_on') or ''):10} {_g(r, 'condition') or ''}")


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=str(dbmod.DEFAULT_DB), help="SQLiteファイル (既定: portfolio.db)")

    p = argparse.ArgumentParser(prog="portfolio", description="保有商品一覧・注文照会のHTMLをSQLiteに取り込む")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("import", help="保存したHTMLを取り込む（保有一覧 / 注文照会 を自動判定）", parents=[common])
    s.add_argument("files", nargs="*", help=f"HTMLファイル (glob可)。省略時は {DEFAULT_IMPORT_GLOB}")
    s.add_argument("--date", help="スナップショット日付を上書き (YYYY-MM-DD)")
    s.add_argument("--dry-run", action="store_true", help="DBに書かず解析結果だけ表示")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("show", help="最新の保有状況を表示", parents=[common])
    s.add_argument("--date", help="表示する日付 (YYYY-MM-DD)")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("orders", help="最新の注文状況を表示", parents=[common])
    s.add_argument("--date", help="表示する日付 (YYYY-MM-DD)")
    s.set_defaults(func=cmd_orders)

    s = sub.add_parser("funds", help="最新の保有ファンド（投資信託）を表示", parents=[common])
    s.add_argument("--date", help="表示する日付 (YYYY-MM-DD)")
    s.set_defaults(func=cmd_funds)

    s = sub.add_parser("balances", help="最新の資産残高サマリ（商品区分別・預り金・銀行残高）を表示", parents=[common])
    s.add_argument("--date", help="表示する日付 (YYYY-MM-DD)")
    s.set_defaults(func=cmd_balances)

    s = sub.add_parser("dates", help="取込済みの日付一覧", parents=[common])
    s.set_defaults(func=cmd_dates)

    s = sub.add_parser("manual", help="画面から取れない資産（別口座の現金・暗号資産など）を手入力", parents=[common])
    ms = s.add_subparsers(dest="action", required=True)
    m = ms.add_parser("add", help="追加・更新（同じ日付・名前は上書き）", parents=[common])
    m.add_argument("name", help="項目名（例: 別口座現金, BTC）")
    m.add_argument("amount", type=float, help="円換算額")
    m.add_argument("--class", dest="asset_class", default="現金同等物",
                   help="資産クラス: 米国株式 / 投資信託 / 金 / 国内株式 / 暗号資産 / 現金同等物 / その他（既定: 現金同等物）")
    m.add_argument("--currency", default="JPY", help="建て通貨（JPY / USD / BTC …。既定: JPY）")
    m.add_argument("--date", help="日付 (YYYY-MM-DD、既定: 今日)")
    m.add_argument("--note")
    m = ms.add_parser("list", help="一覧", parents=[common])
    m = ms.add_parser("delete", help="削除", parents=[common])
    m.add_argument("name")
    m.add_argument("--date", required=True)
    s.set_defaults(func=cmd_manual)

    s = sub.add_parser("flow", help="まとまった入出金を記録（口座間の移動は資産が動かないので入れない）",
                       parents=[common])
    fs = s.add_subparsers(dest="action", required=True)
    m = fs.add_parser("add", help="追加・更新（同じ日付・項目名は上書き）", parents=[common])
    m.add_argument("label", help="項目名（例: ボーナス入金）")
    m.add_argument("amount", type=float, help="円。出金は負値")
    m.add_argument("--date", help="日付 (YYYY-MM-DD、既定: 今日)")
    m.add_argument("--note")
    m = fs.add_parser("list", help="一覧", parents=[common])
    m = fs.add_parser("delete", help="削除", parents=[common])
    m.add_argument("label")
    m.add_argument("--date", required=True)
    s.set_defaults(func=cmd_flow)

    s = sub.add_parser("classify", help="銘柄の資産クラスを上書き（例: GLDM 金）", parents=[common])
    s.add_argument("symbol", nargs="?")
    s.add_argument("asset_class", nargs="?")
    s.add_argument("--reset", action="store_true", help="上書きを削除")
    s.add_argument("--note")
    s.set_defaults(func=cmd_classify)

    s = sub.add_parser("report", help="分析レポート（HTML）を生成", parents=[common])
    s.add_argument("-o", "--output", default="report.html", help="出力先（既定: report.html）")
    s.add_argument("--open", action="store_true", help="生成後にブラウザで開く")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("fetch", help="ブラウザで証券会社の画面を開いて HTML を保存し、そのまま取り込む（要 playwright）", parents=[common])
    s.add_argument("pages", nargs="*", metavar="PAGE",
                   help="取得する画面。省略時はすべて。" + " / ".join(f"{k}: {v.note}" for k, v in _page_notes()))
    s.add_argument("--login-check", action="store_true", help="ログイン・デバイス認証だけ済ませて終了")
    s.add_argument("--profile", type=Path, default=None,
                   help="ブラウザプロファイルの保存先 (既定: tmp/pw-sbi、環境変数 PORTFOLIO_PW_PROFILE でも指定可)")
    s.add_argument("--out", type=Path, default=None, help="保存先ディレクトリ (既定: imports/)")
    s.add_argument("--no-import", action="store_true", help="保存だけ行い DB への取込はしない")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("sql", help="任意の SQL を実行して表示（sqlite3 CLI 不要）", parents=[common])
    s.add_argument("query", nargs="?", help="SQL 文")
    s.add_argument("-f", "--file", help="SQL ファイル")
    s.add_argument("--csv", action="store_true", help="CSV で出力")
    s.set_defaults(func=cmd_sql)

    args = p.parse_args(argv)
    return args.func(args)
