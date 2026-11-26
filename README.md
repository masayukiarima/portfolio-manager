# portfolio-manager

SBI証券・楽天証券の「保有商品一覧」「注文照会」画面を **ブラウザで保存したHTML** から読み取り、SQLite に蓄積するツール。

- ログイン自動化はしない（認証情報を保持せず、規約上も通常のブラウザ利用の範囲）。ページの取得だけは Playwright で自動化できる（`portfolio fetch`）
- LLM に読ませず決定的にパースする（列ズレを起こさない）
- 日付ごとのスナップショットとして保存し、証券会社・口座区分（NISA フラグ）で分析できる

## セットアップ

[uv](https://docs.astral.sh/uv/) を使う。Python 3.11 以上。

```bash
uv sync --extra dev   # .venv 作成 + 依存関係 + portfolio コマンドをインストール
uv run pytest         # 動作確認
```

`uv run <コマンド>` で仮想環境を有効化せずに実行できる。

## 使い方

### 1. 画面を保存する

証券会社サイトの対象ページを HTML として `imports/` 配下に置く（`imports/` は git 管理外）。SBI証券の5画面は **A. 自動取得**（`portfolio fetch`）で取れる。**楽天証券は当面 B. 手動保存のみ**（ページ URL にセッション ID が含まれ、メニュー遷移の自動化が未実装）。Playwright を入れたくない場合も B を使う。つまり日次の作業は「`portfolio fetch` 1回 + 楽天2画面を Ctrl+S」になる。

| 画面 | 保存先 | `fetch` キー | SBI証券 | 楽天証券 |
|---|---|---|---|---|
| 資産残高サマリ（現金含む） | `imports/assets/` | `sbi-assets` | My資産 → 資産残高（手動時は「詳細を表示する」を開いてから保存） | 保有商品一覧の上部から自動取得（別ページ不要） |
| 保有一覧（株式） | `imports/` | `sbi-foreign` | 口座管理 → 外国株式 → 保有銘柄 | 口座管理 → 保有商品一覧 → すべて |
| 保有一覧（国内株式・ETF + 投資信託） | `imports/funds/` | `sbi-account` | 口座管理 → 口座(円建) → 保有証券一覧（旧サイト） | （未対応） |
| 保有ファンド（投資信託のみ） | `imports/funds/` | `sbi-funds` | 投資信託 → 保有ファンド ※任意 | （未対応） |
| 注文照会 | `imports/orders/` | `sbi-orders` | 取引 → 外国株式 → 注文照会 | 米国株式取引 → 注文照会・訂正・取消 |

- SBI の「保有証券一覧」は国内株式と投資信託の両方を含むので、これ1枚で `holdings`（国内株式）と `funds` の両方に入る。「保有ファンド」ページは同じ投信データに **前日比と積立設定中フラグ** を足すだけなので、不要なら保存しなくてよい（両方取り込んだ場合は同じ行が上書きされ、後から取り込んだ方が残る。`fetch` はこの順で取り込む）
- SBI の保有証券一覧・保有ファンド画面には日付が表示されないため、保存ファイルの更新日時が `snapshot_date` になる。別の日に取り込む場合は `--date` で指定する

#### A. 自動取得: `portfolio fetch`（SBI証券）

Playwright がブラウザを開き、上の SBI 5画面を順に表示して DOM を保存し、そのまま取り込む。**ログインは手動**（ID・パスワード・デバイス認証コードはスクリプトに渡さない）。ログイン状態は永続プロファイル（既定 `tmp/pw-sbi`、git 管理外）に残るので、2回目以降はログインだけ、あるいはセッションが生きていれば操作なしで完走する。

```bash
uv sync --extra dev --extra fetch          # playwright を追加
uv run playwright install chromium         # 初回のみ（ブラウザ本体の取得）
uv run portfolio fetch --login-check       # 初回: ログイン + デバイス認証を済ませてプロファイルに保存

uv run portfolio fetch                     # 日次: SBI 5画面を保存 → DB に取込（ブラウザが開いたらログイン）
uv run portfolio fetch sbi-assets sbi-foreign   # 画面を指定
uv run portfolio fetch --no-import         # 保存だけ（後で portfolio import）
uv run portfolio fetch && uv run portfolio report --open   # 取込からレポート表示まで
```

- ログイン完了はページ内容（「ログアウト」リンクの出現）で自動検知する（最大5分）。1画面が取れなくても残りは続行し、終了コード 1 と警告で知らせる
- 保存先は `imports/<種別>/<キー>.html`。日付を入れない固定名で毎回上書きするので、毎日取得してもファイルは増えない（取り込んだ原本は DB の `raw_imports` に残る）。画像や CSS は保存せず DOM だけ（`page.content()`）なので手動保存の半分以下のサイズ
- 注文照会は「現地営業日」のボタン2つ（前の営業日と現在の約定日）を両方押して、`sbi-orders-1.html`（前の営業日）と `sbi-orders-2.html`（現在の約定日）の2ファイルに保存する。開いた直後は現在の約定日しか表示されず、前夜に約定した注文は前の営業日のボタンを押さないと出ないため。手動保存（B）で前夜の注文を残すときも、このボタンを押してから保存する。1ページ目だけを保存するので、1日の注文が1ページに収まらない場合は2ページ目以降が入らない
- 対応画面は `src/portfolio/fetch.py` の `PAGES`。URL と「描画完了とみなす本文の文字列」を1エントリ足せば増やせる（SPA のページはこの目印が出るまで待ってから保存する）。日付ボタンで表示が切り替わる画面は `day_buttons`（ボタンのセレクタ）と `day_response`（押したときに届く明細の URL の一部）も指定する
- 別のスクリプトで作ったプロファイルを使い回すには `--profile <dir>` か環境変数 `PORTFOLIO_PW_PROFILE`。同じプロファイルを2つのブラウザで同時には開けない
- 共有PCではプロファイルを残さないこと
- 楽天証券は未対応。楽天の保有商品一覧・注文照会は引き続き B の手動保存で `imports/` に置き、`portfolio fetch` の後に `portfolio import` を全件で走らせる（または `fetch --no-import` → 楽天を保存 → `import`）

#### B. 手動保存: `Ctrl+S`

証券会社サイトにログインし、対象ページを開いて `Ctrl+S` →「ウェブページ、完全」で保存する（ファイル名は任意）。ページ種別は内容から自動判定するので置き場所は自由だが、整理のため上の表の保存先を推奨。楽天証券は現状この方法だけ。SBI証券も A が使えない環境ではこちらで同じ結果になる。

### 2. 取り込む

```bash
uv run portfolio import                   # imports/ 配下の HTML をすべて取込（保有/注文は自動判定）
uv run portfolio import imports/*.html    # ファイル指定
uv run portfolio import --dry-run         # DBに書かず解析結果だけ表示
uv run portfolio import x.html --date 2026-08-29   # 日付を明示して取込
```

**保存は平日 21:00〜22:30 が最適。** 3つの市場のタイミングが同時に満たされる唯一の時間帯:

| | 15:30 | 21:00〜22:30 | 22:30以降 |
|---|---|---|---|
| 国内株式（東証 15:30 引け） | 当日終値 | 当日終値 | 当日終値 |
| 投資信託（基準価額は夕方公表） | 前日公表分 | 当日公表分 | 当日公表分 |
| 米国株式（22:30 寄り付き、冬時間 23:30） | 前夜の終値 | 前夜の終値 | **場中の値** |

取込日はファイルの更新日時から決まるので、保存し直し忘れると前の日に入る。それと、上の時間帯を外れて
その画面の値が当日分でない場合は `[note]` で知らせる（該当する資産を含むページにだけ出る）。

```
[note] 保有商品一覧…楽天証券[PC].html: 09/10 17:12 保存のファイルです。2026-09-10 分として取り込みました。今日の値にするには保存し直してください
[note] 口座管理｜SBI証券.html: 08:49 保存なので国内株式は前営業日の終値です（東証は 15:30 引け）。当日の終値を入れるなら 平日 21:00〜22:30 に保存し直してください
[note] 口座管理｜SBI証券.html: 08:49 保存なので投資信託は当日公表分の基準価額ではない可能性があります。平日 21:00〜22:30 に保存し直すと揃います
```

**注文照会は、注文が無ければ保存し直さなくてよい。** 引数なしの `portfolio import`（`imports/` 全体）で、
保有一覧などは新しい日付なのにその日の注文照会が無い証券会社は、その日を注文なし（0件）として記録する。
古い注文照会が `imports/orders/` に残っていても、フォルダが空でも同じ。前回の注文が残っていた場合は件数も出す。

```
[note] rakuten: imports/orders に 2026-10-02 分の注文照会が無いため、注文なし（0件）として処理しました
[note] sbi: imports/orders に 2026-10-02 分の注文照会が無いため、注文なし（0件）として処理しました。2026-10-01 取込の 2 件は最新の注文から外れます
```

注文を出している間は注文照会も保存し直すこと（保存し忘れると、その注文は最新の注文から外れる）。
ファイルを指定した取込（`portfolio fetch` からの取込を含む）ではこの推測をしない。

**銘柄を全部売った日も、保有一覧はいつも通り保存して取り込む。** 画面に載らなくなった銘柄は、その日までに
売ったものとして `show` / `funds` の最新からも、レポートの推移の引き継ぎからも外れる。これは画面が全件を載せている
範囲の中だけで判断する（範囲外の資産クラスは、別ページの取込が古くても前回値を引き継ぐ）:

| 画面 | 全件を載せている範囲 |
|---|---|
| 楽天 保有商品一覧（「すべて」タブ） | 楽天の全資産クラス。明細が無く「保有商品の評価額合計」が 0 円なら保有なし |
| SBI 外国株式 保有銘柄 | SBI の米国株式・外国株式・外貨建MMF・預り金 |
| SBI 保有証券一覧 | SBI の国内株式と投資信託 |
| SBI 保有ファンド | SBI の投資信託 |

解析に失敗した行がある画面や、明細が1件も読めない画面（警告が出る）では判断しない。保有が0件になった範囲は
`holdings 0件` / `funds 0件` と表示する。

```
[ok] 保有商品一覧…楽天証券[PC].html: rakuten 2026-11-26 holdings 0件, balances 5件 取込
```

同じ日付・同じ銘柄（注文）は上書きされるので、何度実行しても重複しない。

### 3. 見る

```bash
uv run portfolio show                    # 証券会社ごとの最新の保有状況 + 集計
uv run portfolio orders                  # 証券会社ごとの最新の注文状況
uv run portfolio funds                   # 証券会社ごとの最新の保有ファンド + 集計
uv run portfolio balances                # 商品区分別の評価額・預り金・銀行残高 + 現金同等物の合計
uv run portfolio show --date 2026-08-29  # 指定日（orders / funds / balances も同様）
uv run portfolio dates                   # 取込済みの日付一覧
```

全コマンド共通で `--db path/to/file.db` を付けると DB ファイルを変更できる（既定: `./portfolio.db`）。

### 4. 画面から取れない資産を手入力する

別口座の現金や暗号資産など。日付付きのスナップショットなので、値が変わったら同じ名前で追加すれば履歴になる。

```bash
uv run portfolio manual add "別口座現金" 1800000                                  # 既定: 現金同等物 / JPY / 今日
uv run portfolio manual add "BTC/ETH" 2700000 --class 暗号資産 --currency BTC
uv run portfolio manual add "別口座現金" 1500000 --date 2026-09-15                # 更新（履歴として残る）
uv run portfolio manual list
uv run portfolio manual delete "BTC/ETH" --date 2026-08-30
```

資産クラスは `米国株式 / 投資信託 / 金 / 国内株式 / 暗号資産 / 現金同等物 / その他`。

### 5. まとまった入出金を記録する

利回りを「相場で増えた分」と「自分で入れた分」に分けるために使う。**資産全体が増減したときだけ**記録し、
口座間の移動（別口座 → SBI など）は合計が動かないので入れない。出金は負値。日々の少額は追わなくてよい。

```bash
uv run portfolio flow add "ボーナス入金" 900000 --date 2026-07-08
uv run portfolio flow add "住宅ローン繰上返済" -2000000 --date 2026-07-24   # 出金は負値
uv run portfolio flow list
uv run portfolio flow delete "ボーナス入金" --date 2026-07-08
```

入出金は、その日以降で最初に取込のある日に載る（入金日に取込があるとは限らないため）。レポートの時系列
タブに `入出金` 列と期間リターン（運用損益 = 期末 − 期初 − 入出金、および修正ディーツ利回り）が出る。

### 6. 銘柄の資産クラスを上書きする

分析では保有銘柄を上の資産クラスに振り分ける。既定で金 ETF（GLDM, GLD, IAU, 1540, 1326）は「金」。それ以外を変えたいとき:

```bash
uv run portfolio classify              # 既定と上書きの一覧
uv run portfolio classify PBR その他    # 上書き
uv run portfolio classify PBR --reset  # 上書きを削除
```

### 7. 分析レポート（HTML）

```bash
uv run portfolio report                 # report.html を生成（git 管理外）
uv run portfolio report --open          # 生成してブラウザで開く
uv run portfolio report -o docs/2026-08-30.html
```

外部依存なしの単一 HTML。内容:
- 総資産・含み益・NISA 残高・特定口座含み益（税額目安）・米国株比率・現金比率・逆指値カバー率
- **資産配分**（ドーナツ）と **通貨エクスポージャ**、現金同等物の内訳
- **資産推移**（積み上げ面グラフ + 合計線、ホバーで日付ごとの内訳、表切替）
- 上位ポジション（証券会社・口座横断）

推移は「各日付時点で、証券会社×テーブルごとの最新スナップショットを合算」する。取込していない日は前回値を引き継ぐので、ページによって保存日がずれても総資産が欠けない。

**突合。** 最新日について、明細（保有・投信）から積み上げた評価額を、証券会社自身の残高サマリ（楽天は保有商品一覧の上部、
SBI は My資産の資産残高）と区分ごとに比べる。ずれるとレポートの先頭と `portfolio report` の出力に警告が出る。
全部売った銘柄が残っている、明細を読み落とした、画面を保存し直し忘れた、といった誤りがここで分かる。

```
[warn] rakuten: 明細の積み上げが証券会社の残高サマリとずれています: 米国株式 明細 1,386,287円 / 残高サマリ 0円（+1,386,287円）。明細に残高サマリ（2026-11-26）と違う日付の行があります（2026-11-25）。…
```

預り金・銀行残高は証券会社ごとに合計への含め方が違うので比べない。ずれの許容は区分ごとに 1%（最低 1万円）、投資信託だけ
10%（SBI の My資産は夜でも投資信託を前日の基準価額で出すため、1日分の値動きはずれる）。

### 8. SQL で直接確認する

#### `portfolio sql`（sqlite3 CLI 不要）

Python 内蔵の SQLite で任意の SQL を実行する。

```bash
uv run portfolio sql "SELECT name FROM sqlite_master WHERE type IN ('table','view')"   # テーブル・ビュー一覧
uv run portfolio sql "PRAGMA table_info(orders)"                                        # 列定義
uv run portfolio sql "SELECT * FROM latest_orders WHERE broker = 'sbi'"
uv run portfolio sql --csv "SELECT * FROM latest_holdings" > holdings.csv               # CSV 出力
uv run portfolio sql -f query.sql                                                       # ファイルから実行
```

#### sqlite3 CLI を使う場合

対話的に触りたければ公式 CLI を入れる（Git Bash からは `winpty` を付けると対話モードが安定する）。

```bash
winget install SQLite.SQLite          # インストール（PowerShell/コマンドプロンプトで一度だけ）
winpty sqlite3 portfolio.db           # 対話モード
sqlite3 -header -column portfolio.db "SELECT * FROM latest_orders"   # ワンライナー
```

対話モードでよく使うメタコマンド:

```
.tables                  テーブル・ビュー一覧
.schema orders           テーブル定義
.headers on / .mode column   見やすい表形式
.mode csv / .output x.csv    CSV に書き出し（.output stdout で戻す）
.quit
```

#### GUI

[DB Browser for SQLite](https://sqlitebrowser.org/)（`winget install DBBrowserForSQLite.DBBrowserForSQLite`）で `portfolio.db` を開くと、テーブル閲覧・SQL 実行・CSV エクスポートが GUI でできる。取込中に GUI 側で書き込みロックを掴んでいると `import` が失敗するので、閲覧専用で開くこと。

## データ

`portfolio.db`（SQLite、git 管理外）

### `holdings` テーブル — 保有状況

1行 = スナップショット日 × 証券会社 × 口座区分 × 商品種別 × 銘柄。

| 列 | 内容 |
|---|---|
| `snapshot_date` | 画面上の日付（YYYY-MM-DD） |
| `broker` | `sbi` / `rakuten` |
| `account_type` | `特定` / `一般` / `NISA` / `NISA成長` … 画面表記そのまま。預り金は `-` |
| `is_nisa` | NISA 口座なら 1 |
| `asset_class` | `米国株式` / `国内株式` / `投資信託` / `外貨建MMF` / `現金` … |
| `symbol` | ティッカー・銘柄コード（無い商品は銘柄名） |
| `name` / `market` / `currency` | 銘柄名 / 市場 / 通貨（`USD`, `JPY` …） |
| `quantity` | 保有数量（株数・口数） |
| `price`, `avg_cost`, `acquisition_amount`, `market_value`, `unrealized_pnl` | 現在値・平均取得単価・取得金額・評価額・評価損益（外貨建て商品は外貨） |
| `*_jpy` | 上記の円換算 |
| `unrealized_pnl_pct` | 評価損益率（%） |
| `source_file`, `imported_at` | 取込元ファイル名・取込日時 |

### `orders` テーブル — 注文状況

1行 = スナップショット日 × 証券会社 × 注文。同じ注文でも日付ごとに行が残るので、状況（執行待ち → 約定など）の推移を追える。

| 列 | 内容 |
|---|---|
| `snapshot_date`, `broker`, `account_type`, `is_nisa`, `asset_class`, `symbol`, `name`, `market`, `currency` | `holdings` と同じ |
| `order_key` | 証券会社内で注文を識別するキー。楽天は注文番号、SBI は画面に番号が無いため `注文日時|銘柄|売買|数量|単価` の合成 |
| `order_no` / `linked_order_no` | 注文番号 / 関連注文番号（楽天の `(a-0324-2)` など） |
| `ordered_at` / `expires_on` | 注文日時 / 有効期限 |
| `status` | `注文中` / `待機中`（SBI）、`執行待ち` / `執行待ち（繰越）`（楽天）など画面表記そのまま |
| `side` | `買` / `売` |
| `quantity` / `filled_quantity` | 注文数量 / 約定数量 |
| `order_type` | `指値` / `成行` / `逆指値` / `逆指値/成行` |
| `limit_price` / `trigger_price` | 指値 / 逆指値のトリガー価格（条件文から抽出） |
| `current_price` / `avg_fill_price` | 現在値・平均約定単価（SBI のみ） |
| `settlement` | `外貨決済` / `円貨決済` |
| `condition` | 逆指値条件・IFD などの補足テキスト（複数行は ` / ` で連結） |

### `funds` テーブル — 保有ファンド（投資信託）

1行 = スナップショット日 × 証券会社 × 口座区分 × ファンド名。すべて円建て。

| 列 | 内容 |
|---|---|
| `snapshot_date`, `broker`, `is_nisa` | `holdings` と同じ |
| `account_type` | `特定` / `NISAつみたて` / `NISA成長` / `旧つみたてNISA` … |
| `name` | ファンド名（画面表記そのまま、全角） |
| `units` / `selling_units` | 保有口数 / 売却注文中の口数 |
| `nav` / `avg_cost` | 基準価額 / 取得単価（いずれも 1万口あたり・円） |
| `market_value_jpy`, `acquisition_amount_jpy`, `unrealized_pnl_jpy`, `unrealized_pnl_pct` | 評価額・取得金額・評価損益・損益率 |
| `day_change_jpy` / `day_change_pct` | 前日比 |
| `is_accumulating` | 積立設定中なら 1 |

### `balances` テーブル — 資産残高サマリ（現金・銀行残高を含む）

1行 = スナップショット日 × 証券会社 × 区分。SBI は My資産ページから、楽天は保有商品一覧の上部テーブルから取る。

| 列 | 内容 |
|---|---|
| `category` | 正規化した区分: `国内株式` / `米国株式` / `投資信託` / `外貨建MMF` / `預り金(JPY)` / `預り金(USD)` / `預り金(外貨)` / `預り金合計` / `銀行口座` / `合計` / `保有商品合計` … |
| `label` | 画面表記そのまま（`スィープ専用銀行口座`、`楽天銀行普通預金残高` など） |
| `market_value_jpy`, `unrealized_pnl_jpy`, `unrealized_pnl_pct` | 評価額・評価損益・損益率 |
| `day_change_jpy` / `day_change_pct`, `month_change_jpy` / `month_change_pct` | 前日比・前月比 |
| `realized_pnl_jpy` | 実現損益（楽天のみ） |
| `is_cash` | 現金同等物（預り金・MMF・MRF・銀行残高・保証金）なら 1 |
| `is_total` | 合計行なら 1（集計時は除外する） |

保有ゼロの区分は取り込まない。楽天の保有一覧を取り込むと `holdings` と同時に `balances` にも入る。

分析では、銘柄明細（`holdings` / `funds`）のある証券会社は明細を使い、**明細を持たない証券会社だけ
`balances` の区分行から資産クラス別の金額を組み立てる**。銘柄単位の記録が無い過去の期間を、証券会社
ごとの残高だけで埋められるようにするため。明細が入った日からは自動的にそちらが優先される。

### その他

- `cash_flows` … まとまった入出金（`snapshot_date` + `label` で一意、出金は負値）。修正ディーツ利回りの計算に使う
- `raw_imports` … 取り込んだ HTML 原本（sha256 で重複排除、`kind` = holdings/orders/funds/balances）。パーサ修正後に再処理するための保険。
  DB のほとんどを占めるので `content` は zlib で圧縮して持つ（HTML は約 1/8 になる。`sha256` は圧縮前の内容）。
  取り出すには `portfolio.db.unpack_raw(content)`。無圧縮で入っている古い DB は、最初に開いたときに一度だけ圧縮し直す。
  `covers` はその画面が全件を載せている範囲（`holdings` = 全資産クラス / `holdings:<資産クラス>` / `funds` のカンマ区切り、
  空なら判断しない）。`covers` の無かった頃の DB は、最初に開いたときに原本を今のパーサで読み直して一度だけ埋める（数分かかる）
- `latest_holdings` / `latest_orders` / `latest_funds` / `latest_balances` ビュー … 証券会社ごとの最新日付の行だけを返す。
  `latest_orders` だけは「注文0件」を扱うため、`raw_imports` に残る注文画面の取込日より古い行を除く
  （全部約定・取消した日は行が1件も入らないので、それだけだと前回の注文が最新のまま残ってしまう）。
  注文照会を保存せず注文なしとした日は、`source_file` が `(注文照会の保存なし)` の行として `raw_imports` に残る（HTML 原本は無い）。
  `latest_holdings` / `latest_funds` は、その資産クラス（投信）を全件載せた画面（`covers`）をより新しい日に取り込んでいれば、
  そこに載っていない古い行を除く（全部売った銘柄は行が入らないので、それだけだと売る前の行が最新のまま残ってしまう）

### クエリ例

```sql
-- NISA 口座の評価額を証券会社別に
SELECT broker, SUM(market_value_jpy) FROM latest_holdings WHERE is_nisa = 1 GROUP BY broker;

-- 同一銘柄を証券会社・口座横断で合算
SELECT symbol, name, SUM(quantity) qty, SUM(market_value_jpy) mv
FROM latest_holdings WHERE asset_class = '米国株式' GROUP BY symbol ORDER BY mv DESC;

-- 評価額の推移
SELECT snapshot_date, broker, SUM(market_value_jpy) FROM holdings GROUP BY 1, 2 ORDER BY 1;

-- 現金同等物（預り金・MMF・銀行残高）の合計
SELECT broker, SUM(market_value_jpy) FROM latest_balances WHERE is_cash = 1 AND is_total = 0 GROUP BY broker;

-- 証券会社が計算した総資産（合計行）の推移
SELECT snapshot_date, broker, market_value_jpy FROM balances WHERE category = '合計' ORDER BY 1, 2;

-- 株式 + 投資信託を合わせた総資産（証券会社 × NISA 区分）
SELECT broker, is_nisa, SUM(mv) AS market_value_jpy FROM (
  SELECT broker, is_nisa, market_value_jpy AS mv FROM latest_holdings
  UNION ALL
  SELECT broker, is_nisa, market_value_jpy FROM latest_funds
) GROUP BY 1, 2;

-- 逆指値（損切り）が現在値からどれだけ下にあるか
SELECT o.broker, o.symbol, h.price, o.trigger_price,
       ROUND((o.trigger_price / h.price - 1) * 100, 1) AS pct
FROM latest_orders o
JOIN latest_holdings h ON h.broker = o.broker AND h.symbol = o.symbol AND h.asset_class = '米国株式'
WHERE o.side = '売' AND o.trigger_price IS NOT NULL ORDER BY pct;
```

## 注意

- 楽天証券の画面は年を表示しないため、保存ファイルの更新日時から年を補完する。古いファイルを後から取り込む場合は `--date` を指定する
- 楽天証券の「時価評価額合計」は画面側が行ごとに円未満を丸めているため、行の合計と数円ずれることがある
- 対応済みは **米国株式（外国株式）ページ、SBI の保有証券一覧（国内株式 + 投資信託）、SBI の保有ファンド・My資産**。楽天の投資信託ページ・国内株式注文照会は別構造なので未対応
- 楽天証券の保有一覧の国内株式・投資信託行は実サンプル未確認（列構成が同じ前提で実装）
- 同じ日付の取込は上書きされる（行は増えない）。ただし同日中に売却して銘柄が減った場合、前回取込の行は残るので、その日の行を `portfolio sql "DELETE FROM holdings WHERE snapshot_date = '...' AND broker = '...'"` で消してから再取込する
- 対象外のページを渡すと「証券会社・画面種別を判定できません」で読み飛ばす。「ウェブページ、完全」が作る `*_files/` フォルダ内の HTML は自動的に無視する

## 開発

```
src/portfolio/
  models.py                  Holding / Order / Fund / Balance … 証券会社横断の共通レコード
  parsers/__init__.py        文字コード判定・ページ種別判定（broker × holdings/orders）
  parsers/sbi.py             SBI 外国株式 保有銘柄（div 構造）
  parsers/sbi_orders.py      SBI 外国株式 注文照会
  parsers/sbi_account.py     SBI 保有証券一覧（旧サイト、国内株式 + 投資信託 → holdings と funds）
  parsers/sbi_funds.py       SBI 投資信託 保有ファンド
  parsers/sbi_assets.py      SBI My資産 資産残高（商品区分別・預り金・スイープ口座）
  parsers/rakuten.py         楽天 保有商品一覧（EUC-JP、table 構造）+ 上部の資産残高テーブル
  parsers/rakuten_orders.py  楽天 米国株式 注文照会
  db.py                      SQLite スキーマ・冪等 UPSERT・原本保存・列追加マイグレーション・手入力資産・銘柄分類
  analysis.py                資産クラス別の配分・推移・指標（NISA、税、通貨、逆指値カバー率）の計算
  report.py                  分析結果を自己完結 HTML（インライン SVG）に描画
  cli.py                     import / show / orders / funds / balances / dates / manual / flow / classify / report / sql
tests/                       個人データを含まない合成フィクスチャでのテスト
```

```bash
uv run pytest
```

pytest の一時フォルダは `.pytest_tmp/`（`pyproject.toml` で指定、git 管理外）。
