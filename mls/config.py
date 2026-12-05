"""検証ルール（SPEC.md v1 で固定）と運用設定。

ルール側の値は検証中に変えないこと（SPEC.md「途中でのルール変更はしない」）。
運用側の値（間隔・接続先）は環境変数で上書きできる。
"""
import os

MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR

# ---- 検証ルール（固定） -------------------------------------------------
CAPITAL_USD = 10_000.0          # ペーパー資本、追加入金なし
RISK_PER_TRADE = 0.02           # 1件の最大損失 = 資本の2%
MAX_ADVERSE = 1.20              # 想定最大逆行 +120%（吹き上げ p90）
NOTIONAL_USD = CAPITAL_USD * RISK_PER_TRADE / MAX_ADVERSE   # 約 166.67 ドル
TP_DROP = 0.30                  # エントリー価格から -30% で全決済
TIMEOUT_MS = 7 * DAY            # 7日で時間切れ全決済
MAX_OPEN_PER_SERIES = 3         # 同時保有は系列ごとに3件
SERIES_B_DELAY_MS = 24 * HOUR   # 系列B = t0 + 24時間
END_LISTINGS = 20               # 本体上場20件で新規受付終了
END_DAYS = 90                   # または開始から3か月
CENSUS_DD = 0.30                # センサスと同じ「高値から -30%」の物差し（記録用）

# 手数料（Hyperliquid の基本ティア）。約定の想定 = 板のスプレッド + テイカー手数料。
TAKER_FEE = float(os.environ.get('MLS_TAKER_FEE', '0.00045'))

# ---- 運用設定 -------------------------------------------------------------
API_URL = os.environ.get('MLS_API_URL', 'https://api.hyperliquid.xyz/info')
DATABASE_URL = os.environ.get('DATABASE_URL', 'sqlite:///mls.db')
DISCORD_WEBHOOK_URL = os.environ.get('DISCORD_WEBHOOK_URL', '')
MODE = os.environ.get('MLS_MODE', 'detect')          # detect | live

TICK_S = int(os.environ.get('MLS_TICK_S', '15'))
DETECT_INTERVAL_S = int(os.environ.get('MLS_DETECT_INTERVAL_S', '30'))
HIP3_INTERVAL_S = int(os.environ.get('MLS_HIP3_INTERVAL_S', '600'))
POSITION_INTERVAL_S = int(os.environ.get('MLS_POSITION_INTERVAL_S', '60'))
FUNDING_INTERVAL_S = int(os.environ.get('MLS_FUNDING_INTERVAL_S', '3600'))
REPORT_HOUR_UTC = int(os.environ.get('MLS_REPORT_HOUR_UTC', '0'))   # 0 UTC = 9時 JST
# API 重みの上限は IP あたり 1,200/分。半分以下に抑える。
WEIGHT_PER_MIN = int(os.environ.get('MLS_WEIGHT_PER_MIN', '500'))
# 同じ処理がこの分数以上続けて失敗したら Discord に知らせる
ERROR_ALERT_MIN = int(os.environ.get('MLS_ERROR_ALERT_MIN', '10'))
# 初取引が確認できないまま検知からこの時間が過ぎたら諦める
PENDING_GIVEUP_MS = int(os.environ.get('MLS_PENDING_GIVEUP_H', '72')) * HOUR
