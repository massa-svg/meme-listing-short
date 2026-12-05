"""Railway で常駐させる本体ループ。`python -m mls.worker`

MLS_MODE=detect：検知と t0 確定だけ（検知遅延の測定期間）。ポジションは持たない。
MLS_MODE=live  ：本番。初めて live で起動した時刻が検証の開始（3か月の起点）になる。
"""
import datetime as dt
import time
import traceback

from . import config as C
from . import detector, report, trader
from .db import DB
from .hl import HLClient
from .notify import send


def now_ms() -> int:
    return int(time.time() * 1000)


class Worker:
    def __init__(self, db, hl, notify=send, clock=now_ms):
        self.db, self.hl, self.notify, self.clock = db, hl, notify, clock
        self.next_at = {}
        self.fail_since = {}    # 処理名 -> 失敗が続いている最初の時刻
        self.alerted = set()    # 通知済みの処理名

    def due(self, name: str, interval_s: int, now: int) -> bool:
        if now >= self.next_at.get(name, 0):
            self.next_at[name] = now + interval_s * 1000
            return True
        return False

    def start(self):
        self.db.init()
        now = self.clock()
        if C.MODE == 'live' and not self.db.get_state('live_started_at'):
            self.db.set_state('live_started_at', now)
            self.db.log('live_start', '', now)
            self.notify('▶️ ミーム上場空売り ペーパー検証：本番を開始しました（ルールは SPEC v1 で固定）')
        else:
            self.notify(f'🔄 worker 起動（モード：{C.MODE}）')

    def tick(self):
        now = self.clock()
        steps = [
            ('detect', C.DETECT_INTERVAL_S,
             lambda: detector.scan(self.db, self.hl, now, include_hip3=self.due('hip3', C.HIP3_INTERVAL_S, now),
                                   notify=self.notify)),
            ('t0', C.TICK_S, lambda: detector.confirm_t0(self.db, self.hl, now, self.notify)),
            ('entries', C.TICK_S, lambda: trader.process_entries(self.db, self.hl, now, self.notify)),
            ('positions', C.POSITION_INTERVAL_S, lambda: trader.update_positions(self.db, self.hl, now, self.notify)),
            ('funding', C.FUNDING_INTERVAL_S, lambda: trader.update_funding(self.db, self.hl, now)),
        ]
        for name, interval, fn in steps:
            if self.due(name, interval, now):
                try:
                    fn()
                except Exception:  # noqa: BLE001 - 1つの処理の失敗で他を止めない
                    self.on_error(name, now)
                else:
                    self.on_success(name)
        try:
            self.maybe_report(now)
        except Exception:  # noqa: BLE001
            self.on_error('report', now)

    def maybe_report(self, now: int):
        t = dt.datetime.fromtimestamp(now / 1000, dt.timezone.utc)
        today = t.strftime('%Y-%m-%d')
        if t.hour >= C.REPORT_HOUR_UTC and self.db.get_state('last_report_day') != today:
            self.db.set_state('last_report_day', today)
            self.notify(report.build(self.db, now))
        exp = detector.experiment(self.db, now)
        ended = exp['main_listings'] >= C.END_LISTINGS or exp['over_time']
        if C.MODE == 'live' and exp['started_at'] and ended and not self.db.get_state('final_sent'):
            busy = self.db.one("SELECT COUNT(*) AS n FROM meme_positions WHERE status IN ('open', 'scheduled')")['n']
            pending = self.db.one("SELECT COUNT(*) AS n FROM meme_listings WHERE status = 'pending' "
                                  "AND admitted = 1")['n']
            if busy == 0 and pending == 0:
                self.db.set_state('final_sent', now)
                self.notify(report.build_final(self.db))

    def on_success(self, name: str):
        self.fail_since.pop(name, None)
        if name in self.alerted:
            self.alerted.discard(name)
            self.notify(f'✅ {name} は復旧しました')

    def on_error(self, name: str, now: int):
        """失敗は毎回ログに残すが、Discord へは同じ処理が ERROR_ALERT_MIN 分以上
        続けて失敗したときに1回だけ知らせる（取引所 API の数十秒の障害で鳴らさない）。"""
        tb = traceback.format_exc()
        print(tb, flush=True)
        try:
            self.db.log('error', f'{name}: {tb[-500:]}', now)
        except Exception:  # noqa: BLE001
            pass
        since = self.fail_since.setdefault(name, now)
        if name not in self.alerted and now - since >= C.ERROR_ALERT_MIN * 60_000:
            self.alerted.add(name)
            mins = (now - since) / 60_000
            self.notify(f'⚠️ {name} が {mins:.0f}分続けて失敗しています：```{tb[-600:]}```')

def main():
    w = Worker(DB(C.DATABASE_URL), HLClient())
    w.start()
    while True:
        w.tick()
        time.sleep(C.TICK_S)


if __name__ == '__main__':
    main()
