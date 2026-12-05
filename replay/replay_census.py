"""過去データでの再現確認（進め方の手順1）。

events_hl.csv（センサス v2）の各上場について、センサスと同じ足（census_hl.py の
choose_series と同じ選び方）を取り直し、ライブと同じ engine に流す。

確認すること：
1. engine が出すセンサス指標（高値から−30%の到達・所要時間・吹き上げ率）が
   events_hl.csv と一致するか。一致すれば、engine の値動き処理はセンサスと同じ物差し。
   ただし engine は7日で打ち切るので、センサスで7日超に−30%到達した件は対象外。
2. 系列A（t0 の始値で空売り）と系列B（t0+24h の足の始値で空売り）を、本番と同じ
   出口ルール（エントリーから−30%で利確／7日で時間切れ）で回した結果。
   足が1h〜12hと粗く、板のスプレッドもないので、参考値として扱う。

実行（Hyperliquid の API に届く環境で。約20〜30分）：
  python -m replay.replay_census path/to/events_hl.csv [--limit N]
結果は replay/out/ に CSV と要約を書く。
"""
import argparse
import csv
import datetime as dt
import os
import sys
import time

from mls import config as C
from mls import engine as E
from mls.hl import HLClient

WIN = 14 * C.DAY


def parse_utc(s: str) -> int:
    return int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def fetch_series(hl, coin, interval, day_start):
    cs = hl.candles(coin, interval, day_start - 12 * C.HOUR, day_start + 17 * C.DAY)
    return [c for c in cs if c['t'] >= day_start]


def choose_series(hl, coin, day_start, sleep=time.sleep):
    """census_hl.py と同じ：上場日からの遅れが小さい区分 → 細かい足の順で選ぶ。"""
    cands = []
    for rank, iv in enumerate(('1h', '4h', '12h')):
        s = fetch_series(hl, coin, iv, day_start)
        sleep(0.15)
        if not s:
            continue
        lag_h = (s[0]['t'] - day_start) / C.HOUR
        bucket = 0 if lag_h <= 12 else 1 if lag_h <= 24 else 2 if lag_h <= 48 else 3
        cands.append((bucket, rank, iv, s))
    if not cands:
        return [], None
    cands.sort(key=lambda x: (x[0], x[1]))
    return cands[0][3], cands[0][2]


def run_series(win: list, entry_idx: int) -> E.PathState:
    c0 = win[entry_idx]
    st = E.PathState(entry_price=c0['o'], entry_time=c0['t'])
    E.apply_candles(st, win[entry_idx:])
    if not st.closed:
        before = [c for c in win if c['t'] < st.deadline]
        E.close_at(st, before[-1]['c'], st.deadline, 'timeout')
    return st


def _f(x):
    return float(x) if x not in ('', None) else None


def compare(row: dict, cm: dict) -> str:
    """engine のセンサス指標と CSV を比べる。ok / beyond7d / mismatch。"""
    csv_dd30 = row['dd30_reached'] == '1'
    csv_h = _f(row['hours_to_dd30'])
    if csv_dd30 and csv_h is not None and csv_h >= 168:
        return 'beyond7d'
    if csv_dd30 != cm['dd30']:
        return 'mismatch'
    if csv_dd30:
        if abs(csv_h - cm['hours_to_dd30']) > 0.051:
            return 'mismatch'
        if abs(_f(row['runup_pct']) - round(cm['runup_pct'], 2)) > 0.011:
            return 'mismatch'
    return 'ok'


def replay(hl, rows: list, sleep=time.sleep) -> list:
    out = []
    for row in rows:
        if not row.get('t0_utc'):
            continue
        coin, day = row['symbol'], parse_utc(row['list_time_utc'])
        series, gran = choose_series(hl, coin, day, sleep)
        if not series:
            out.append({'symbol': coin, 'check': 'no_data'})
            continue
        t0 = series[0]['t']
        win = [c for c in series if t0 <= c['t'] <= t0 + WIN]
        rec = {'symbol': coin, 'meme': row['meme'], 'granularity': gran}
        a = run_series(win, 0)
        cm = a.census_metrics(t0)
        rec['check'] = compare(row, cm)
        rec['engine_runup_pct'] = round(cm['runup_pct'], 2)
        rec['engine_hours_to_dd30'] = cm['hours_to_dd30']
        rec['csv_runup_pct'] = row['runup_pct']
        rec['csv_hours_to_dd30'] = row['hours_to_dd30']
        for name, st in (('A', a), ('B', None)):
            if name == 'B':
                idx = next((i for i, c in enumerate(win) if c['t'] >= t0 + C.SERIES_B_DELAY_MS), None)
                if idx is None:
                    continue
                st = run_series(win, idx)
            pnl = E.pnl_usd(st.entry_price, st.exit_price, C.NOTIONAL_USD / st.entry_price)
            rec[f'{name}_exit'] = st.exit_reason
            rec[f'{name}_hours'] = round((st.exit_time - st.entry_time) / C.HOUR, 1)
            rec[f'{name}_mae_pct'] = round(st.mae_pct, 2)
            rec[f'{name}_pnl_usd'] = round(pnl['net'], 2)
        out.append(rec)
        print(f"{coin}: check={rec['check']} A={rec.get('A_exit')} B={rec.get('B_exit')}", flush=True)
    return out


def summarize(out: list) -> str:
    lines = []
    checks = {}
    for r in out:
        checks[r['check']] = checks.get(r['check'], 0) + 1
    lines.append(f'センサス指標の一致：{checks}')
    for s in ('A', 'B'):
        for label, cond in (('全件', lambda r: True), ('ミーム', lambda r: r.get('meme') == '1')):
            rs = [r for r in out if r.get(f'{s}_exit') and cond(r)]
            if not rs:
                continue
            n = len(rs)
            tp = sum(1 for r in rs if r[f'{s}_exit'] == 'tp')
            pnl = [r[f'{s}_pnl_usd'] for r in rs]
            lines.append(f'系列{s} {label}：{n}件、−30%利確 {tp}件（{tp / n * 100:.0f}%）、'
                         f'平均 ${sum(pnl) / n:+.2f}/件、最大逆行 +{max(r[f"{s}_mae_pct"] for r in rs):.0f}%'
                         f'（ファンディング・スプレッド抜き）')
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('csv_path')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--out', default=os.path.join(os.path.dirname(__file__), 'out'))
    a = ap.parse_args(argv)
    with open(a.csv_path, newline='') as f:
        rows = list(csv.DictReader(f))
    if a.limit:
        rows = rows[:a.limit]
    out = replay(HLClient(), rows)
    os.makedirs(a.out, exist_ok=True)
    keys = sorted({k for r in out for k in r})
    with open(os.path.join(a.out, 'replay.csv'), 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(out)
    summary = summarize(out)
    with open(os.path.join(a.out, 'summary.md'), 'w') as f:
        f.write(summary + '\n')
    print(summary)
    return 0


if __name__ == '__main__':
    sys.exit(main())
