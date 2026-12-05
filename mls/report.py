"""日次レポート（Discord）と集計。

集計は「本体（main）」の決済済みポジションが対象。枠外（shadow）と HIP-3 は別に出す。
最大ドローダウンは、系列ごとに 資本10,000ドル + 決済済み損益の累計 を決済順に並べた曲線で測る。
"""
import datetime as dt

from . import config as C
from .detector import experiment

JST = dt.timezone(dt.timedelta(hours=9))


def stats(rows: list) -> dict:
    n = len(rows)
    if n == 0:
        return {'n': 0}
    pnls = [r['pnl_usd'] for r in rows]
    wins = sum(1 for x in pnls if x > 0)
    eq = peak = C.CAPITAL_USD
    mdd = 0.0
    for r in sorted(rows, key=lambda r: (r['exit_time'], r['id'])):
        eq += r['pnl_usd']
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak)
    return {'n': n, 'win_rate': wins / n, 'avg_pnl': sum(pnls) / n, 'total': sum(pnls),
            'expectancy_pct': sum(pnls) / n / C.NOTIONAL_USD * 100,
            'mdd_pct': mdd * 100,
            'tp_rate': sum(1 for r in rows if r['tp_hit']) / n,
            'funding': sum(r['funding_usd'] or 0 for r in rows),
            'max_mae': max(r['mae_pct'] or 0 for r in rows)}


def _closed(db, bucket: str, series: str = None, meme=...):
    sql = ("SELECT p.*, l.meme FROM meme_positions p JOIN meme_listings l ON l.id = p.listing_id "
           "WHERE p.status = 'closed' AND p.bucket = ?")
    args = [bucket]
    if series:
        sql += ' AND p.series = ?'
        args.append(series)
    rows = db.all(sql, args)
    if meme is not ...:
        rows = [r for r in rows if r['meme'] == meme]
    return rows


def _fmt(s: dict) -> str:
    if s['n'] == 0:
        return '決済 0件'
    return (f"決済 {s['n']}件｜勝率 {s['win_rate'] * 100:.0f}%｜平均 ${s['avg_pnl']:+.2f}"
            f"（期待値 {s['expectancy_pct']:+.1f}%/件）｜累計 ${s['total']:+.2f}"
            f"｜最大DD {s['mdd_pct']:.2f}%｜−30%到達 {s['tp_rate'] * 100:.0f}%"
            f"｜ファンディング ${s['funding']:+.2f}｜最大逆行 +{s['max_mae']:.0f}%")


def judge(s: dict) -> str:
    """SPEC の移行判定（事前固定）：ファンディング込み期待値 > 0 かつ 最大DD ≤ 10%。"""
    if s['n'] == 0:
        return '材料なし'
    ok = s['avg_pnl'] > 0 and s['mdd_pct'] <= 10
    return '条件を満たす' if ok else '条件を満たさない'


def build(db, now: int) -> str:
    exp = experiment(db, now)
    day = dt.datetime.fromtimestamp(now / 1000, JST).strftime('%Y-%m-%d')
    lines = [f'**ミーム上場空売り ペーパー検証 日次レポート {day}**']
    if C.MODE != 'live' or not exp['started_at']:
        lines.append('モード：検知のみ（ポジションは持たない）')
    else:
        days = (now - exp['started_at']) / C.DAY
        lines.append(f"本体上場 {exp['main_listings']}/{C.END_LISTINGS}件｜開始から {days:.0f}/{C.END_DAYS}日"
                     + ('｜新規受付は終了' if not exp['open_for_entries'] else ''))

    lags = [r['detect_lag_s'] for r in db.all(
        "SELECT detect_lag_s FROM meme_listings WHERE detect_lag_s IS NOT NULL")]
    if lags:
        lags.sort()
        med = lags[len(lags) // 2]
        lines.append(f'検知の遅れ：中央値 {med / 60:.1f}分、最大 {lags[-1] / 60:.1f}分（{len(lags)}件）')

    since = now - C.DAY
    new = db.all('SELECT coin, dex FROM meme_listings WHERE detected_at > ?', (since,))
    if new:
        lines.append('直近24時間の新規上場：' + '、'.join(r['coin'] for r in new))

    opens = db.all("SELECT p.*, l.coin FROM meme_positions p JOIN meme_listings l ON l.id = p.listing_id "
                   "WHERE p.status = 'open' ORDER BY p.series, p.entry_time")
    if opens:
        lines.append('**保有中**')
        for p in opens:
            age_h = (now - p['entry_time']) / C.HOUR
            tag = {'main': '', 'shadow': '（枠外）', 'hip3': '（HIP-3）'}.get(p['bucket'], '')
            lines.append(f"・{p['series']} {p['coin']}{tag} {age_h:.0f}時間目｜最大逆行 +{p['mae_pct']:.1f}%"
                         f"｜最大順行 {p['mfe_pct']:.1f}%｜ファンディング ${p['funding_usd']:+.2f}")
    sched = db.one("SELECT COUNT(*) AS n FROM meme_positions WHERE status = 'scheduled'")['n']
    if sched:
        lines.append(f'系列Bの予約：{sched}件')

    closed_today = db.all("SELECT p.*, l.coin FROM meme_positions p JOIN meme_listings l ON l.id = p.listing_id "
                          "WHERE p.status = 'closed' AND p.exit_time > ?", (since,))
    if closed_today:
        lines.append('**直近24時間の決済**')
        for p in closed_today:
            lines.append(f"・{p['series']} {p['coin']}（{p['bucket']}）{p['exit_reason']} ${p['pnl_usd']:+.2f}")

    lines.append('**集計（本体）**')
    for s in ('A', 'B'):
        st = stats(_closed(db, 'main', s))
        lines.append(f'系列{s}：{_fmt(st)}')
        for label, m in (('ミーム', 1), ('非ミーム', 0), ('未判定', None)):
            sub = stats(_closed(db, 'main', s, meme=m))
            if sub['n']:
                lines.append(f'　{label}：{_fmt(sub)}')
    for bucket, label in (('shadow', '枠外（仮想）'), ('hip3', 'HIP-3 別枠')):
        for s in ('A', 'B'):
            st = stats(_closed(db, bucket, s))
            if st['n']:
                lines.append(f'{label} 系列{s}：{_fmt(st)}')
    return '\n'.join(lines)


def build_final(db) -> str:
    lines = ['**🏁 ミーム上場空売り ペーパー検証：終了**（全ポジション決済済み）',
             '移行判定の物差し（SPEC 事前固定）：ファンディング込み期待値 > 0 かつ 最大DD ≤ 10%。判定は Pordo。']
    for s in ('A', 'B'):
        st = stats(_closed(db, 'main', s))
        lines.append(f'系列{s}：{_fmt(st)} → {judge(st)}')
    return '\n'.join(lines)
