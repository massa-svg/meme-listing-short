#!/usr/bin/env python3
"""Meme listing-goal short: pattern census v2 (inventory only) — Hyperliquid.
Venue: Hyperliquid public API (api.hyperliquid.xyz/info, no key).
Events: first-ever traded day (daily candles, real trade counts) of a main-DEX perp
in 2024-01-01..2026-11-30 UTC. Universe: meta = 235 names ever listed
(179 live + 56 isDelisted at run time); delisted names' candles still respond.

Intraday data quirks handled here (measured, see report_hl.md):
- Some coins' intraday series have trade-count/volume fields zeroed in early
  segments while OHLC prices are genuine -> t0 is NOT filtered by n>0.
- Intraday series may start up to ~1.5 days after the listing day at fine
  granularity -> granularity (1h/4h/12h) is chosen by smallest lag from the
  listing day, tie-broken by fineness; lag > 24h is flagged in the note.
- t0 = first intraday candle at/after the listing day (00:00 UTC).
Window: first 14 days. Metrics/classification identical to v1 (OKX).
"""
import requests, time, csv, json, datetime as dt

API = 'https://api.hyperliquid.xyz/info'
S = requests.Session()
S.headers.update({'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'})

SCAN_START = int(dt.datetime(2023, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
START = int(dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
END = int(dt.datetime(2026, 11, 30, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp() * 1000)
HOUR = 3600 * 1000
DAY = 24 * HOUR
WIN = 14 * DAY

MEME = {
    'PEPE','SHIB','BONK','FLOKI','NEIRO','DOGE','WIF','BOME','POPCAT','MEW',
    'GOAT','PNUT','MOODENG','TURBO','MEME','PENGU','TRUMP','MELANIA','FARTCOIN',
    'SPX','PUMP','BRETT','MYRO','CHILLGUY','AI16Z','ZEREBRO','VINE','JELLY',
    'DOGS','HPOS','PURR','LAUNCHCOIN','YZY','CASHCAT','USELESS','NEIROETH',
}
K_PREFIX = ('PEPE', 'SHIB', 'BONK', 'FLOKI', 'NEIRO', 'DOGS', 'LUNC')

def post(payload, retries=5):
    for i in range(retries):
        try:
            r = S.post(API, json=payload, timeout=40)
            if r.status_code == 429:
                time.sleep(15)
                continue
            j = r.json()
            if j:
                return j
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    return None

def candles(coin, interval, start, end):
    j = post({'type': 'candleSnapshot',
              'req': {'coin': coin, 'interval': interval, 'startTime': start, 'endTime': end}})
    return j or []

def first_trade_day(coin, now):
    cs = candles(coin, '1d', SCAN_START, now)
    for c in cs:
        if int(c.get('n', 0)) > 0:
            return int(c['t'])
    return None

def fetch_series(coin, interval, day_start):
    cs = candles(coin, interval, day_start - 12 * HOUR, day_start + 17 * DAY)
    out = [{'t': int(c['t']), 'o': float(c['o']), 'h': float(c['h']),
            'l': float(c['l']), 'c': float(c['c']), 'n': int(c.get('n', 0))}
           for c in cs if int(c['t']) >= day_start]
    out.sort(key=lambda x: x['t'])
    return out

def choose_series(coin, day_start):
    """Pick granularity: smallest lag bucket from listing day, then finest."""
    cands = []
    for rank, iv in enumerate(('1h', '4h', '12h')):
        s = fetch_series(coin, iv, day_start)
        time.sleep(0.15)
        if not s:
            continue
        lag_h = (s[0]['t'] - day_start) / HOUR
        bucket = 0 if lag_h <= 12 else 1 if lag_h <= 24 else 2 if lag_h <= 48 else 3
        cands.append((bucket, rank, iv, s, lag_h))
    if not cands:
        return [], None, None
    cands.sort(key=lambda x: (x[0], x[1]))
    _, _, iv, s, lag_h = cands[0]
    return s, iv, lag_h

def fetch_funding(coin, t0):
    j = post({'type': 'fundingHistory', 'coin': coin, 'startTime': t0})
    if not j:
        return []
    end = t0 + 7 * DAY
    return [float(d['fundingRate']) for d in j if t0 < int(d['time']) <= end]

def analyze(cs):
    if len(cs) < 24:
        return None
    t0_ts = cs[0]['t']; t0_open = cs[0]['o']
    if t0_open <= 0:
        return None
    run_max = 0.0; peak_ts = None
    dd30_ts = None; dd50_ts = None
    peak_before_dd30 = None; peak_ts_before_dd30 = None
    for c in cs:
        ts, hi, lo = c['t'], c['h'], c['l']
        if hi > run_max:
            run_max = hi; peak_ts = ts
        if dd30_ts is None and lo <= 0.70 * run_max:
            dd30_ts = ts; peak_before_dd30 = run_max; peak_ts_before_dd30 = peak_ts
        if dd50_ts is None and lo <= 0.50 * run_max:
            dd50_ts = ts
    def close_at(hours):
        target = t0_ts + hours * HOUR
        best = None
        for c in cs:
            if c['t'] <= target:
                best = c['c']
            else:
                break
        return best
    c24, c7, c14 = close_at(23), close_at(24 * 7 - 1), close_at(24 * 14 - 1)
    if dd30_ts is not None:
        runup = peak_before_dd30 / t0_open - 1
        h_peak = (peak_ts_before_dd30 - t0_ts) / HOUR
        h_dd30 = (dd30_ts - t0_ts) / HOUR
    else:
        runup = run_max / t0_open - 1
        h_peak = (peak_ts - t0_ts) / HOUR
        h_dd30 = None
    return {'t0_ts': t0_ts, 't0_open': t0_open, 'n': len(cs),
            'runup_pct': runup * 100, 'hours_to_peak': h_peak,
            'dd30': dd30_ts is not None, 'hours_to_dd30': h_dd30,
            'dd50': dd50_ts is not None,
            'hours_to_dd50': ((dd50_ts - t0_ts) / HOUR) if dd50_ts else None,
            'ret24': (c24 / t0_open - 1) * 100 if c24 else None,
            'ret7d': (c7 / t0_open - 1) * 100 if c7 else None,
            'ret14d': (c14 / t0_open - 1) * 100 if c14 else None}

def classify(a):
    if not a['dd30']:
        return '失敗'
    r = a['runup_pct']; hp = a['hours_to_peak']
    if r > 50:
        return '吹き上げ型'
    if hp >= 24 and 20 <= r <= 50:
        return '高原型'
    if r < 20:
        return '寄り天'
    return 'その他'

def iso(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime('%Y-%m-%d %H:%M')

def base_name(name):
    if name.startswith('k') and name[1:] in K_PREFIX:
        return name[1:]
    return name

def main():
    now = int(time.time() * 1000)
    meta = post({'type': 'meta'})
    universe = meta['universe']
    print(f'universe: {len(universe)} names', flush=True)
    fields = ['venue', 'symbol', 'base', 'delisted', 'list_time_utc', 'meme', 't0_utc',
              't0_open', 'n_candles_14d', 'runup_pct', 'hours_to_peak', 'dd30_reached',
              'hours_to_dd30', 'dd50_reached', 'hours_to_dd50', 'ret_24h_pct',
              'ret_7d_pct', 'ret_14d_pct', 'funding_n_7d', 'funding_mean_pct',
              'funding_sum_pct_7d', 'type', 'note']
    out_path = '/home/hatch/workspace/meme-listing-short/events_hl.csv'
    log = {'pre_window': 0, 'no_trade_data': [], 'delisted_attempted': 0,
           'delisted_recovered': 0, 'events': 0}
    with open(out_path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for a in universe:
            name = a['name']
            is_dl = 1 if a.get('isDelisted') else 0
            if is_dl:
                log['delisted_attempted'] += 1
            day = first_trade_day(name, now)
            time.sleep(0.15)
            if day is None:
                log['no_trade_data'].append(name)
                continue
            if is_dl:
                log['delisted_recovered'] += 1
            if not (START <= day <= END):
                log['pre_window'] += 1
                continue
            log['events'] += 1
            row = {k: '' for k in fields}
            row['venue'] = 'Hyperliquid'
            row['symbol'] = name
            b = base_name(name)
            row['base'] = b
            row['delisted'] = is_dl
            row['list_time_utc'] = iso(day)
            row['meme'] = 1 if (b in MEME or name in MEME) else 0
            series, gran, lag_h = choose_series(name, day)
            win = []
            if series:
                t0 = series[0]['t']
                win = [c for c in series if t0 <= c['t'] <= t0 + WIN]
            an = analyze(win) if win else None
            if an is None:
                row['note'] = f'insufficient candles ({len(win)})'
                row['type'] = 'その他'
            else:
                note = f'granularity={gran}'
                if lag_h is not None and lag_h > 24:
                    note += f'; intraday series starts +{lag_h:.0f}h after listing day'
                row['note'] = note
                row['t0_utc'] = iso(an['t0_ts']); row['t0_open'] = an['t0_open']
                row['n_candles_14d'] = an['n']
                row['runup_pct'] = round(an['runup_pct'], 2)
                row['hours_to_peak'] = round(an['hours_to_peak'], 1)
                row['dd30_reached'] = int(an['dd30'])
                row['hours_to_dd30'] = round(an['hours_to_dd30'], 1) if an['hours_to_dd30'] is not None else ''
                row['dd50_reached'] = int(an['dd50'])
                row['hours_to_dd50'] = round(an['hours_to_dd50'], 1) if an['hours_to_dd50'] is not None else ''
                row['ret_24h_pct'] = round(an['ret24'], 2) if an['ret24'] is not None else ''
                row['ret_7d_pct'] = round(an['ret7d'], 2) if an['ret7d'] is not None else ''
                row['ret_14d_pct'] = round(an['ret14d'], 2) if an['ret14d'] is not None else ''
                row['type'] = classify(an)
                fr = fetch_funding(name, an['t0_ts'])
                time.sleep(0.15)
                if fr:
                    row['funding_n_7d'] = len(fr)
                    row['funding_mean_pct'] = round(sum(fr) / len(fr) * 100, 4)
                    row['funding_sum_pct_7d'] = round(sum(fr) * 100, 3)
            w.writerow(row); f.flush()
            print(f"event {log['events']}: {name} dl={is_dl} gran={gran} type={row['type']}", flush=True)
    print('LOG:', json.dumps(log), flush=True)
    print('ALL DONE', flush=True)

if __name__ == '__main__':
    main()
