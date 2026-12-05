import random

import pytest

from mls import config as C
from mls import engine as E
from tests.fixtures import census_hl


def c(t, h, l, cl=None, o=None):
    return {'t': t, 'o': o if o is not None else l, 'h': h, 'l': l, 'c': cl if cl is not None else l}


def test_notional_matches_spec():
    # 想定元本 × 120% = 資本の2%
    assert C.NOTIONAL_USD * 1.2 == pytest.approx(200.0)


def test_tp_fills_at_level_and_tracks_mae_mfe():
    st = E.PathState(entry_price=100.0, entry_time=0)
    E.apply_candles(st, [c(60_000, 150, 120), c(120_000, 130, 69), c(180_000, 200, 10)])
    assert st.exit_reason == 'tp'
    assert st.exit_price == pytest.approx(70.0)
    assert st.exit_time == 120_000
    assert st.mae_pct == pytest.approx(50.0)       # 決済後の 200 は数えない
    assert st.mfe_pct == pytest.approx(31.0)


def test_no_candles_after_deadline():
    st = E.PathState(entry_price=100.0, entry_time=0)
    E.apply_candles(st, [c(C.TIMEOUT_MS - C.MINUTE, 110, 90), c(C.TIMEOUT_MS, 300, 1)])
    assert not st.closed
    assert st.max_high == 110


def test_incremental_feed_skips_seen_candles():
    st = E.PathState(entry_price=100.0, entry_time=0)
    E.apply_candles(st, [c(60_000, 110, 95)])
    E.apply_candles(st, [c(60_000, 500, 95), c(120_000, 105, 90)])
    assert st.max_high == 110


def test_pnl_short():
    p = E.pnl_usd(100.0, 70.0, size=2.0, fee_rate=0.001, funding_usd=1.0)
    assert p['gross'] == pytest.approx(60.0)
    assert p['fees'] == pytest.approx(0.2 + 0.14)
    assert p['net'] == pytest.approx(60.0 - 0.34 + 1.0)


def test_fills_from_book():
    book = {'levels': [[{'px': '99'}], [{'px': '101'}]]}
    assert E.short_fill_from_book(book)['price'] == 99.0
    assert E.cover_fill_from_book(book)['price'] == 101.0
    assert E.short_fill_from_book(book)['spread_bps'] == pytest.approx(200.0)
    assert E.short_fill_from_book({'levels': [[], []]}) is None


def test_funding_sign():
    # 正のレート = 空売りが受け取る
    assert E.funding_usd(2.0, [(0.001, 100.0), (-0.0005, 50.0)]) == pytest.approx(0.2 - 0.05)


@pytest.mark.parametrize('seed', range(30))
def test_census_metrics_match_census_analyze(seed):
    """engine のセンサス指標が census_hl.analyze() と同じ値になる（7日以内）。"""
    rng = random.Random(seed)
    t0 = 1_700_000_000_000
    px = 1.0
    cs = []
    for i in range(14 * 24):
        o = px
        px *= rng.uniform(0.9, 1.11)
        hi = max(o, px) * rng.uniform(1.0, 1.05)
        lo = min(o, px) * rng.uniform(0.95, 1.0)
        cs.append({'t': t0 + i * C.HOUR, 'o': o, 'h': hi, 'l': lo, 'c': px, 'n': 1})
    ref = census_hl.analyze(cs)
    st = E.PathState(entry_price=cs[0]['o'], entry_time=t0)
    E.apply_candles(st, cs)
    cm = st.census_metrics(t0)
    if ref['dd30'] and ref['hours_to_dd30'] < 168:
        assert cm['dd30']
        assert cm['hours_to_dd30'] == pytest.approx(ref['hours_to_dd30'])
        assert cm['runup_pct'] == pytest.approx(ref['runup_pct'])
    elif not ref['dd30']:
        assert not cm['dd30']
