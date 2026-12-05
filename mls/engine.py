"""ポジションの値動き処理（純粋関数。DB・API に触らない）。

ライブ運用と過去データの再現確認（replay/）の両方で同じコードを使う。
"""
from dataclasses import dataclass, field, asdict
from typing import Optional

from . import config as C


@dataclass
class PathState:
    """エントリー後の値動きから積み上げる状態。"""
    entry_price: float
    entry_time: int
    max_high: float = 0.0          # エントリー後の最高値（MAE 用）
    min_low: float = 0.0           # エントリー後の最安値（MFE 用）
    last_candle_t: Optional[int] = None
    # センサスと同じ物差し：高値から -30%（記録用。売買判断には使わない）
    census_run_max: float = 0.0
    census_peak_t: Optional[int] = None
    census_dd30_t: Optional[int] = None
    census_peak_before_dd30: Optional[float] = None
    census_peak_t_before_dd30: Optional[int] = None
    # 決済
    exit_price: Optional[float] = None
    exit_time: Optional[int] = None
    exit_reason: Optional[str] = None   # tp | timeout | delisted

    def __post_init__(self):
        if not self.max_high:
            self.max_high = self.entry_price
        if not self.min_low:
            self.min_low = self.entry_price

    @property
    def tp_level(self) -> float:
        return self.entry_price * (1 - C.TP_DROP)

    @property
    def deadline(self) -> int:
        return self.entry_time + C.TIMEOUT_MS

    @property
    def closed(self) -> bool:
        return self.exit_reason is not None

    @property
    def mae_pct(self) -> float:
        """最大逆行（空売りなので上方向）。"""
        return (self.max_high / self.entry_price - 1) * 100

    @property
    def mfe_pct(self) -> float:
        """最大順行（下方向）。"""
        return (1 - self.min_low / self.entry_price) * 100

    def census_metrics(self, t0: int) -> dict:
        """census_hl.py の analyze() と同じ定義の指標（t0 起点の時間）。"""
        if self.census_dd30_t is not None:
            runup = self.census_peak_before_dd30 / self.entry_price - 1
            h_peak = (self.census_peak_t_before_dd30 - t0) / C.HOUR
            h_dd30 = (self.census_dd30_t - t0) / C.HOUR
        else:
            runup = self.census_run_max / self.entry_price - 1 if self.census_run_max else 0.0
            h_peak = (self.census_peak_t - t0) / C.HOUR if self.census_peak_t is not None else None
            h_dd30 = None
        return {'runup_pct': runup * 100, 'hours_to_peak': h_peak,
                'dd30': self.census_dd30_t is not None, 'hours_to_dd30': h_dd30}

    def to_dict(self) -> dict:
        return asdict(self)


def apply_candles(st: PathState, candles: list) -> PathState:
    """足（t, h, l, c）を古い順に流し込み、利確・時間切れを判定する。

    - 利確：足の安値がエントリー × 0.70 以下に届いたら、その水準で約定したとみなす
      （指値を置いておく想定）。決済時刻はその足の開始時刻。
    - 時間切れ：期限（エントリー + 7日）以降の足は処理しない。期限での決済は
      呼び出し側が板の売り気配で行う（close_timeout）。
    - 同じ足の中では、高値を先に、安値を後に処理する（センサスと同じ順。逆行を
      大きめに数える保守的な扱い）。
    """
    for c in sorted(candles, key=lambda x: x['t']):
        if st.closed:
            break
        t = int(c['t'])
        if st.last_candle_t is not None and t <= st.last_candle_t:
            continue
        if t >= st.deadline:
            break
        hi, lo = float(c['h']), float(c['l'])
        st.max_high = max(st.max_high, hi)
        st.min_low = min(st.min_low, lo)
        # センサスの物差し
        if hi > st.census_run_max:
            st.census_run_max = hi
            st.census_peak_t = t
        if st.census_dd30_t is None and lo <= (1 - C.CENSUS_DD) * st.census_run_max:
            st.census_dd30_t = t
            st.census_peak_before_dd30 = st.census_run_max
            st.census_peak_t_before_dd30 = st.census_peak_t
        st.last_candle_t = t
        if lo <= st.tp_level:
            st.exit_price = st.tp_level
            st.exit_time = t
            st.exit_reason = 'tp'
    return st


def close_at(st: PathState, price: float, time_ms: int, reason: str) -> PathState:
    st.exit_price = price
    st.exit_time = time_ms
    st.exit_reason = reason
    return st


def pnl_usd(entry_price: float, exit_price: float, size: float,
            fee_rate: float = C.TAKER_FEE, funding_usd: float = 0.0) -> dict:
    """空売りの損益。手数料はエントリー・決済の両方に掛かる。"""
    gross = size * (entry_price - exit_price)
    fees = size * entry_price * fee_rate + size * exit_price * fee_rate
    return {'gross': gross, 'fees': fees, 'funding': funding_usd,
            'net': gross - fees + funding_usd}


def short_fill_from_book(book: dict) -> Optional[dict]:
    """空売りのエントリー価格 = 最良買い気配（スプレッドを負担）。"""
    return _fill(book, side='bid')


def cover_fill_from_book(book: dict) -> Optional[dict]:
    """買い戻し（時間切れ）の価格 = 最良売り気配。"""
    return _fill(book, side='ask')


def _fill(book: dict, side: str) -> Optional[dict]:
    try:
        bids, asks = book['levels']
        bid, ask = float(bids[0]['px']), float(asks[0]['px'])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if bid <= 0 or ask <= 0:
        return None
    mid = (bid + ask) / 2
    return {'price': bid if side == 'bid' else ask, 'mid': mid,
            'spread_bps': (ask - bid) / mid * 1e4}


def funding_usd(size: float, rates_and_prices: list) -> float:
    """空売り側のファンディング受け払い。rate > 0 なら受け取り（+）。"""
    return sum(size * px * rate for rate, px in rates_and_prices)
