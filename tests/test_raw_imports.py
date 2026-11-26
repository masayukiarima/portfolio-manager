"""取り込んだ HTML 原本（raw_imports）を圧縮して持つ部分のテスト。"""
import hashlib
import sqlite3

from portfolio import db as dbmod

HTML = ("<html><body>" + "<li class='table-row'>注文照会</li>" * 500 + "</body></html>").encode()


def _record(conn, content=HTML, source="a.html"):
    return dbmod.record_raw_import(conn, snapshot_date="2026-10-02", broker="sbi", source_file=source,
                                   content=content, row_count=1, kind="orders")


def test_original_is_stored_compressed_and_comes_back_intact(tmp_path):
    conn = dbmod.connect(tmp_path / "t.db")
    assert _record(conn) is True
    stored, digest = conn.execute("SELECT content, sha256 FROM raw_imports").fetchone()
    assert len(stored) < len(HTML) / 8
    assert dbmod.unpack_raw(stored) == HTML
    assert digest == hashlib.sha256(HTML).hexdigest()   # ハッシュは圧縮前の内容
    assert _record(conn, source="b.html") is False       # 同じ内容は二重登録しない


def test_existing_uncompressed_originals_are_compressed_once(tmp_path):
    """無圧縮で入っている既存の DB は、開いたときに一度だけ圧縮し直す。"""
    path = tmp_path / "old.db"
    conn = dbmod.connect(path)
    for i, content in enumerate((HTML, b"no orders: sbi 2026-10-02")):
        conn.execute("INSERT INTO raw_imports (snapshot_date, broker, source_file, sha256, row_count, "
                     "imported_at, content, kind) VALUES ('2026-10-02', 'sbi', ?, ?, 0, 'x', ?, 'orders')",
                     (f"{i}.html", hashlib.sha256(content).hexdigest(), content))
    conn.execute("PRAGMA user_version = 0")
    conn.commit()
    conn.close()
    before = path.stat().st_size

    conn = dbmod.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION
    rows = conn.execute("SELECT content, sha256 FROM raw_imports ORDER BY id").fetchall()
    assert [dbmod.unpack_raw(r["content"]) for r in rows] == [HTML, b"no orders: sbi 2026-10-02"]
    assert all(hashlib.sha256(dbmod.unpack_raw(r["content"])).hexdigest() == r["sha256"] for r in rows)
    stored = [bytes(r["content"]) for r in rows]
    conn.close()
    assert path.stat().st_size < before   # ファイルも実際に小さくなる

    # 途中で止まって版数が上がらなかった場合にやり直しても、二重には圧縮しない
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 0")
    raw.commit()
    raw.close()
    conn = dbmod.connect(path)
    assert [bytes(r[0]) for r in conn.execute("SELECT content FROM raw_imports ORDER BY id")] == stored
