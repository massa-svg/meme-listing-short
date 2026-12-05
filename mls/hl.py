"""Hyperliquid 公開 API（/info、キー不要）の取得部品。

census_hl.py の post()/candles()/fetch_funding() を移植し、次を足した：
- API の重みで数える流量制限（IP あたり 1,200/分の上限に対し、既定 500/分）
- 429 のときは長めに待ってからやり直す
- HIP-3（外部が立てる perp）の dex 指定
"""
import time
import threading
from collections import deque

import requests

from . import config as C

# 重み：l2Book / allMids は 2、それ以外の info は 20（candleSnapshot は返却60本ごとに +1）
LIGHT = {'l2Book', 'allMids'}


class RateLimiter:
    def __init__(self, per_min: int):
        self.per_min = per_min
        self.events = deque()
        self.lock = threading.Lock()

    def acquire(self, weight: int):
        while True:
            with self.lock:
                now = time.monotonic()
                while self.events and now - self.events[0][0] > 60:
                    self.events.popleft()
                used = sum(w for _, w in self.events)
                if used + weight <= self.per_min or not self.events:
                    self.events.append((now, weight))
                    return
                wait = 60 - (now - self.events[0][0]) + 0.05
            time.sleep(max(wait, 0.05))


class HLClient:
    def __init__(self, url: str = C.API_URL, per_min: int = C.WEIGHT_PER_MIN,
                 session=None, sleep=time.sleep):
        self.url = url
        self.s = session or requests.Session()
        self.s.headers.update({'Content-Type': 'application/json'})
        self.limiter = RateLimiter(per_min)
        self.sleep = sleep

    def post(self, payload: dict, retries: int = 5):
        weight = 2 if payload.get('type') in LIGHT else 20
        last_err = None
        for i in range(retries):
            self.limiter.acquire(weight)
            try:
                r = self.s.post(self.url, json=payload, timeout=30)
                if r.status_code == 429:
                    last_err = '429'
                    self.sleep(15 * (i + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa: BLE001 - 通信まわりは全部やり直し対象
                last_err = repr(e)
                self.sleep(1.5 * (i + 1))
        raise RuntimeError(f'HL API failed: {payload.get("type")} {last_err}')

    # ---- 個別の取得 ----
    def meta(self, dex: str = '') -> dict:
        p = {'type': 'meta'}
        if dex:
            p['dex'] = dex
        return self.post(p)

    def meta_and_ctxs(self, dex: str = '') -> list:
        p = {'type': 'metaAndAssetCtxs'}
        if dex:
            p['dex'] = dex
        return self.post(p)

    def perp_dexs(self) -> list:
        """[None, {'name': 'xyz', ...}, ...]。先頭の None は本体。"""
        return self.post({'type': 'perpDexs'}) or []

    def l2_book(self, coin: str) -> dict:
        return self.post({'type': 'l2Book', 'coin': coin})

    def candles(self, coin: str, interval: str, start: int, end: int) -> list:
        """candleSnapshot は範囲内の直近5,000本しか返さない点に注意。"""
        j = self.post({'type': 'candleSnapshot',
                       'req': {'coin': coin, 'interval': interval,
                               'startTime': int(start), 'endTime': int(end)}})
        out = [{'t': int(c['t']), 'T': int(c.get('T', c['t'])), 'o': float(c['o']),
                'h': float(c['h']), 'l': float(c['l']), 'c': float(c['c']),
                'n': int(c.get('n', 0)), 'v': float(c.get('v', 0))}
               for c in (j or [])]
        out.sort(key=lambda x: x['t'])
        return out

    def funding_history(self, coin: str, start: int, end: int = None) -> list:
        p = {'type': 'fundingHistory', 'coin': coin, 'startTime': int(start)}
        if end is not None:
            p['endTime'] = int(end)
        j = self.post(p) or []
        return [{'time': int(d['time']), 'rate': float(d['fundingRate'])} for d in j]


def coin_name(dex: str, name: str) -> str:
    """HIP-3 の銘柄は API 上 'dex:COIN' の形で指定する。"""
    if dex and ':' not in name:
        return f'{dex}:{name}'
    return name
