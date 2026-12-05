"""偽の取引所で worker を時間送りし、検知 → t0 → 系列A/B → 決済 → 集計 までを通す。"""
import os

import pytest

from mls import config as C
from mls import report
from mls.db import DB
from mls.worker import Worker
from tests.fakes import FakeHL, flat, path

T_START = 1_800_000_000_000


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(C, 'MODE', 'live')
    hl = FakeHL()
    hl.now = T_START
    # MLS_TEST_DB=postgresql://... を渡すと Postgres でも同じテストを回す
    db = DB(os.environ.get('MLS_TEST_DB') or f'sqlite:///{tmp_path}/t.db')
    db.drop_all()
    msgs = []
    w = Worker(db, hl, notify=msgs.append, clock=lambda: hl.now)
    w.start()
    return hl, db, w, msgs


def run(hl, w, minutes, step_min=1):
    for _ in range(0, minutes, step_min):
        hl.now += step_min * C.MINUTE
        w.tick()


def positions(db):
    return db.all('SELECT p.*, l.coin FROM meme_positions p JOIN meme_listings l ON l.id = p.listing_id '
                  'ORDER BY p.id')


def test_baseline_is_not_a_listing(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    assert db.all('SELECT * FROM meme_listings') == []
    assert {r['coin'] for r in db.all('SELECT coin FROM meme_assets')} == {'BTC', 'ETH'}


def test_full_cycle_tp_and_timeout(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    t0 = hl.now + 30_000
    # 初日に +50% 跳ねてから、2日目に −60% まで落ちる
    hl.list_coin('NEWMEME', t0, path([(0, 1.0), (600, 1.5), (1500, 1.4), (2880, 0.4), (20000, 0.4)]),
                 funding=0.0001)
    run(hl, w, 3)
    li = db.one("SELECT * FROM meme_listings WHERE coin = 'NEWMEME'")
    assert li['seq'] == 1 and li['admitted'] == 1 and li['status'] == 'trading'
    assert li['t0'] == t0 and li['detect_lag_s'] < 120
    ps = positions(db)
    a = next(p for p in ps if p['series'] == 'A')
    b = next(p for p in ps if p['series'] == 'B')
    assert a['status'] == 'open' and a['bucket'] == 'main'
    assert a['entry_price'] < a['entry_mid']            # 買い気配で空売り
    assert b['status'] == 'scheduled' and b['scheduled_at'] == t0 + C.SERIES_B_DELAY_MS

    run(hl, w, 3 * 24 * 60, step_min=5)
    ps = {p['series']: p for p in positions(db)}
    a, b = ps['A'], ps['B']
    assert a['status'] == 'closed' and a['exit_reason'] == 'tp'
    assert a['exit_price'] == pytest.approx(a['entry_price'] * 0.7)
    assert a['mae_pct'] > 45
    assert a['funding_usd'] > 0
    assert a['pnl_usd'] > 0
    assert b['status'] == 'closed' and b['exit_reason'] == 'tp'
    assert any('決済' in m for m in msgs)


def test_timeout_after_7_days(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    hl.list_coin('STAY', hl.now + 10_000, flat(2.0))
    run(hl, w, 9 * 24 * 60, step_min=30)
    for p in positions(db):
        assert p['status'] == 'closed' and p['exit_reason'] == 'timeout'
        assert p['pnl_usd'] < 0      # スプレッドと手数料の分だけ負け


def test_cap_three_per_series_and_shadow(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    for i in range(4):
        hl.list_coin(f'C{i}', hl.now + 10_000, flat(1.0))
        run(hl, w, 2)
    a = [p for p in positions(db) if p['series'] == 'A']
    assert [p['bucket'] for p in a] == ['main', 'main', 'main', 'shadow']


def test_hip3_recorded_separately(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    hl.list_coin('xyz:ABC', hl.now + 10_000, flat(1.0), dex='xyz')
    run(hl, w, 2)
    w.next_at['hip3'] = 0
    run(hl, w, 3)
    li = db.one("SELECT * FROM meme_listings WHERE coin = 'xyz:ABC'")
    assert li['is_main'] == 0 and li['seq'] is None
    assert [p['bucket'] for p in positions(db) if p['series'] == 'A'] == ['hip3']


def test_end_after_20_listings_and_final_report(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    for i in range(21):
        hl.list_coin(f'L{i}', hl.now + 10_000, path([(0, 1.0), (60, 0.5), (1500, 0.5), (1560, 0.2)]))
        run(hl, w, 2)
    rows = db.all('SELECT seq, admitted FROM meme_listings ORDER BY id')
    assert rows[19] == {'seq': 20, 'admitted': 1}
    assert rows[20] == {'seq': None, 'admitted': 0}
    run(hl, w, 28 * 60, step_min=10)
    assert db.get_state('final_sent')
    assert any('終了' in m for m in msgs)


def test_detect_mode_holds_no_positions(env, monkeypatch):
    hl, db, w, msgs = env
    monkeypatch.setattr(C, 'MODE', 'detect')
    run(hl, w, 2)
    hl.list_coin('D1', hl.now + 10_000, flat(1.0))
    run(hl, w, 3)
    li = db.one("SELECT * FROM meme_listings WHERE coin = 'D1'")
    assert li['mode'] == 'detect' and li['admitted'] == 0 and li['t0'] is not None
    assert positions(db) == []


def test_daily_report_text(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    hl.list_coin('R1', hl.now + 10_000, path([(0, 1.0), (60, 0.5)]))
    run(hl, w, 30 * 60, step_min=10)
    text = report.build(db, hl.now)
    assert '系列A：決済 1件' in text and '勝率 100%' in text


def test_stats_mdd():
    rows = [{'id': 1, 'exit_time': 1, 'pnl_usd': 100.0, 'tp_hit': 1, 'funding_usd': 0, 'mae_pct': 1},
            {'id': 2, 'exit_time': 2, 'pnl_usd': -202.0, 'tp_hit': 0, 'funding_usd': 0, 'mae_pct': 120},
            {'id': 3, 'exit_time': 3, 'pnl_usd': 50.0, 'tp_hit': 1, 'funding_usd': 0, 'mae_pct': 3}]
    s = report.stats(rows)
    assert s['n'] == 3 and s['win_rate'] == pytest.approx(2 / 3)
    assert s['mdd_pct'] == pytest.approx(202 / 10100 * 100)


def test_transient_api_error_is_quiet_then_alerts_and_recovers(env):
    hl, db, w, msgs = env
    run(hl, w, 2)
    real_meta = hl.meta
    def broken(dex=''):
        raise RuntimeError('HL API failed: meta 502')
    hl.meta = broken
    run(hl, w, 3)                         # 3分の障害：通知しない
    assert not any('失敗' in m for m in msgs)
    run(hl, w, 9)                         # 合計10分を超えたら1回だけ通知
    assert sum('detect が' in m for m in msgs) == 1
    hl.meta = real_meta
    run(hl, w, 1)
    assert any('detect は復旧' in m for m in msgs)
    assert db.one("SELECT COUNT(*) AS n FROM meme_events WHERE kind = 'error'")['n'] >= 10
