"""再現確認スクリプトを偽の取引所で通す（本物の API には触らない）。"""
import datetime as dt

from mls import config as C
from replay import replay_census as R
from tests.fakes import FakeHL, path
from tests.fixtures import census_hl


def test_replay_matches_census_reference():
    day = int(dt.datetime(2025, 1, 10, tzinfo=dt.timezone.utc).timestamp() * 1000)
    hl = FakeHL()
    hl.now = day + 20 * C.DAY
    hl.list_coin('ZZZ', day, path([(0, 1.0), (300, 1.6), (3000, 1.0), (6000, 0.5), (30000, 0.6)]))
    # センサス本体の analyze() で CSV 行を作る
    series, _ = R.choose_series(hl, 'ZZZ', day, sleep=lambda s: None)
    ref = census_hl.analyze([c for c in series if c['t'] <= series[0]['t'] + 14 * C.DAY])
    row = {'symbol': 'ZZZ', 'meme': '1', 'list_time_utc': '2025-01-10 00:00', 't0_utc': 'x',
           'dd30_reached': '1' if ref['dd30'] else '0',
           'hours_to_dd30': str(round(ref['hours_to_dd30'], 1)) if ref['dd30'] else '',
           'runup_pct': str(round(ref['runup_pct'], 2))}
    out = R.replay(hl, [row], sleep=lambda s: None)
    assert out[0]['check'] == 'ok'
    assert out[0]['A_exit'] == 'tp' and out[0]['B_exit'] == 'tp'
    assert '系列A' in R.summarize(out)
