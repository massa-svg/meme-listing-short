"""テスト用の偽 Hyperliquid。銘柄ごとに1分ごとの価格の関数を持つ。"""
from mls import config as C

IV = {'1m': C.MINUTE, '1h': C.HOUR, '4h': 4 * C.HOUR, '12h': 12 * C.HOUR, '1d': C.DAY}


class FakeHL:
    def __init__(self):
        self.universe = {'': ['BTC', 'ETH']}   # dex -> coins
        self.delisted = set()
        self.markets = {}      # coin -> (t0, price_fn(minutes_since_t0) -> (h, l, c))
        self.funding = {}      # coin -> rate per hour
        self.spread = 0.001
        self.now = 0
        self.calls = []

    def list_coin(self, coin, t0, price_fn, dex='', funding=0.0):
        self.universe.setdefault(dex, []).append(coin)
        self.markets[coin] = (t0, price_fn)
        self.funding[coin] = funding

    # ---- API ----
    def meta(self, dex=''):
        self.calls.append('meta')
        return {'universe': [{'name': n, **({'isDelisted': True} if n in self.delisted else {})}
                             for n in self.universe.get(dex, [])]}

    def meta_and_ctxs(self, dex=''):
        m = self.meta(dex)
        return [m, [{'dayNtlVlm': '12345.6'} for _ in m['universe']]]

    def perp_dexs(self):
        return [None] + [{'name': d} for d in self.universe if d]

    def _minute(self, coin, t):
        t0, fn = self.markets[coin]
        return fn((t - t0) // C.MINUTE)

    def candles(self, coin, interval, start, end):
        self.calls.append(('candles', coin, interval))
        if coin not in self.markets:
            return []
        t0, _ = self.markets[coin]
        step = IV[interval]
        end = min(end, self.now)
        out = []
        t = max(start, t0)
        t = t0 + ((t - t0 + step - 1) // step) * step if t > t0 else t0
        while t <= end:
            mins = [self._minute(coin, m) for m in range(t, min(t + step, self.now), C.MINUTE)]
            if not mins:
                break
            o = mins[0][2]
            out.append({'t': t, 'T': t + step - 1, 'o': o, 'h': max(m[0] for m in mins),
                        'l': min(m[1] for m in mins), 'c': mins[-1][2], 'n': 1, 'v': 1.0})
            t += step
        return out

    def l2_book(self, coin):
        if coin not in self.markets or self.now < self.markets[coin][0]:
            return {'levels': [[], []]}
        mid = self._minute(coin, self.now)[2]
        return {'levels': [[{'px': str(mid * (1 - self.spread / 2))}],
                           [{'px': str(mid * (1 + self.spread / 2))}]]}

    def funding_history(self, coin, start, end=None):
        end = self.now if end is None else end
        t = (start // C.HOUR + 1) * C.HOUR
        out = []
        while t <= end:
            out.append({'time': t, 'rate': self.funding.get(coin, 0.0)})
            t += C.HOUR
        return out


def flat(px):
    return lambda m: (px, px, px)


def path(points):
    """[(minute, price), ...] を線形補間した価格。"""
    def fn(m):
        for (m1, p1), (m2, p2) in zip(points, points[1:]):
            if m1 <= m <= m2:
                p = p1 + (p2 - p1) * (m - m1) / (m2 - m1)
                return (p, p, p)
        p = points[-1][1]
        return (p, p, p)
    return fn
