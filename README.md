# meme-listing-short ― Hyperliquid 新規上場の空売りペーパー検証

Hyperliquid に新しく上場した perp を、上場直後（系列A）と24時間後（系列B）に
**仮想で**空売りし、SPEC v1 のルールどおりに決済して台帳に残す。実弾は扱わない。

- 仕様：[SPEC.md](SPEC.md)（v1 で固定。検証中は変えない）
- 依頼と判断の経緯：ai-handoff の HANDOFF.md（2026-12-05 の3件）

## 動き

| 処理 | 間隔 | 内容 |
|---|---|---|
| 上場検知（本体） | 30秒 | `meta` の銘柄一覧を前回と比べ、新しい名前を上場とみなす |
| 上場検知（HIP-3） | 10分 | `perpDexs` の各 dex の `meta`。20件には数えず別枠で記録 |
| t0 の確定 | 15秒 | 最初の1分足の開始時刻 = t0。検知の遅れ（検知時刻 − t0）を記録 |
| エントリー | 15秒 | 系列A は t0 確定後すぐ、系列B は t0+24h。板の買い気配で空売り |
| 値動きの反映 | 60秒 | 確定した1分足で 最大逆行・最大順行・−30%到達 を更新 |
| ファンディング | 1時間 | 受け払いを累計（空売りは正のレートで受け取り） |
| 日次レポート | 毎日 9時 JST | Discord へ。終了時は判定用の最終レポート |

初回起動時は、その時点の全銘柄を「既知」として登録するだけで、上場扱いはしない。

## ルール（SPEC v1 と Pordo 承認の7点）

- 想定元本：1件 約166.67ドル（= 10,000ドル × 2% ÷ 1.2）。+120% 逆行で資本の2%の損失。
- 利確：エントリー価格から −30% に安値が届いたら、その水準で全決済（指値を置いておく想定）。
- 時間切れ：エントリーから7日で、板の売り気配で買い戻し。価格ストップはなし。
- 上場廃止：保有中に廃止されたら、最後の1分足の終値で決済。
- 手数料：エントリーと決済の両方にテイカー 0.045%（`MLS_TAKER_FEE`）。スプレッドは板から実測。
- 同時保有：系列ごとに3件まで。枠が埋まっていたら `shadow`（枠外・仮想）として同じ規則で記録し、本体の集計には入れない。
- 終了：本体の上場20件、または本番開始から90日の早い方で新規受付を止める。保有分と予約済みの系列Bは最後まで回し、全部決済したら最終レポートを送る。
- ミーム属性：入口では絞らない。Muse が事後に `python -m mls.label set COIN 1|0` で付ける。

### 仕様の解釈で決めたこと（要確認）

- **利確の −30% はエントリー価格起点**にした。センサスの「−30%到達」は *その時点までの高値から* −30% なので、
  定義が違う。センサスの物差しは `census_dd30` / `census_hours_to_dd30` / `census_runup_pct` として別に記録して、
  比較できるようにしてある。
- 系列Bの予約時刻から1時間以上遅れた場合（worker 停止など）は、エントリーせず `failed` として残す。
- 最大ドローダウンは、系列ごとに「10,000ドル + 決済済み損益の累計」を決済順に並べた曲線で測る。

## 表（すべて `meme_` 接頭辞）

- `meme_listings`：上場ごと（t0、検知遅延、通し番号、ミーム属性）
- `meme_positions`：系列A/Bのポジション（エントリー／決済の価格・時刻・理由、MAE・MFE、ファンディング、損益）
- `meme_assets`：既知の銘柄一覧、`meme_state`：開始時刻など、`meme_events`：動作ログ

畳むときは `python -c "from mls.db import DB; from mls import config as C; DB(C.DATABASE_URL).drop_all()"`。

## Railway への配置

1. Railway の既存プロジェクト（Postgres があるもの）で **New → GitHub Repo → meme-listing-short**。
2. 変数を設定：
   - `DATABASE_URL`：既存 Postgres の参照（`${{Postgres.DATABASE_URL}}`）
   - `DISCORD_WEBHOOK_URL`：通知先チャンネルの Webhook（例：#meme-short）
   - `MLS_MODE=detect`（まず検知だけ）
3. デプロイすると `python -m mls.worker` が常駐する（`railway.toml`）。Discord に「worker 起動」が出れば OK。
4. 検知だけの期間（数日）で、検知の遅れを日次レポートで確認する。
5. 本番開始：変数を `MLS_MODE=live` に変えて再デプロイ。この時刻が90日の起点になり、以後ルールは変えない。

## 過去データでの再現確認

Hyperliquid の API に届く環境で（約20分）：

```
pip install -r requirements.txt
python -m replay.replay_census replay/events_hl.csv
```

`replay/out/summary.md` に、センサス指標の一致件数（ok / beyond7d / mismatch）と、
系列A・B を本番と同じ出口ルールで回した参考結果が出る。

## テスト

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
# Postgres でも：MLS_TEST_DB=postgresql://... python -m pytest -q tests/test_flow.py
```
