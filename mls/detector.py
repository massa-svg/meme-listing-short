"""新規上場の検知と、初取引時刻（t0）の確定。

- 本体の meta を DETECT_INTERVAL_S ごと、HIP-3 の各 dex を HIP3_INTERVAL_S ごとに取得し、
  前回までに見た銘柄との差分で新規上場を見つける。
- 初回は、その時点の全銘柄を「既知」として登録するだけ（上場扱いしない）。
- t0 は最初の1分足の開始時刻。取引回数 n は見ない（古い足でゼロ埋めされる銘柄があるため）。
"""
from . import config as C
from .hl import coin_name


def _universe(meta: dict) -> list:
    return [(a['name'], 1 if a.get('isDelisted') else 0) for a in (meta or {}).get('universe', [])]


def fetch_universe(hl, include_hip3: bool) -> dict:
    """{(dex, coin): delisted}。dex は本体なら ''。"""
    out = {('', n): d for n, d in _universe(hl.meta())}
    if include_hip3:
        for d in hl.perp_dexs():
            if not d or not d.get('name'):
                continue
            dex = d['name']
            for n, dl in _universe(hl.meta(dex)):
                out[(dex, coin_name(dex, n))] = dl
    return out


def experiment(db, now: int) -> dict:
    """本番（live）の進み具合。"""
    started = db.get_state('live_started_at')
    started = int(started) if started else None
    n_main = db.one("SELECT COUNT(*) AS n FROM meme_listings WHERE mode = 'live' AND is_main = 1")['n']
    over_time = started is not None and now >= started + C.END_DAYS * C.DAY
    return {'started_at': started, 'main_listings': n_main,
            'open_for_entries': C.MODE == 'live' and started is not None
                                and n_main < C.END_LISTINGS and not over_time,
            'over_time': over_time}


def scan(db, hl, now: int, include_hip3: bool, notify=None) -> list:
    universe = fetch_universe(hl, include_hip3)
    known = {(r['dex'], r['coin']): r['delisted'] for r in db.all('SELECT dex, coin, delisted FROM meme_assets')}
    baseline_main = db.get_state('baseline_main')
    baseline_hip3 = db.get_state('baseline_hip3')

    new = []
    for (dex, coin), dl in universe.items():
        key = (dex, coin)
        if key in known:
            if known[key] != dl:
                db.execute('UPDATE meme_assets SET delisted = ? WHERE dex = ? AND coin = ?', (dl, dex, coin))
                db.log('delist' if dl else 'relist', f'{coin}', now)
            continue
        db.execute('INSERT INTO meme_assets (dex, coin, first_seen, delisted) VALUES (?, ?, ?, ?)',
                   (dex, coin, now, dl))
        is_baseline = (not baseline_main) if dex == '' else (not baseline_hip3)
        if is_baseline or dl:
            continue
        new.append(_record_listing(db, dex, coin, now, notify))

    if not baseline_main:
        db.set_state('baseline_main', now)
        db.log('baseline', f'main: {sum(1 for k in universe if k[0] == "")} coins', now)
    if include_hip3 and not baseline_hip3:
        db.set_state('baseline_hip3', now)
        db.log('baseline', f'hip3: {sum(1 for k in universe if k[0] != "")} coins', now)
    return new


def _record_listing(db, dex: str, coin: str, now: int, notify) -> int:
    is_main = 1 if dex == '' else 0
    exp = experiment(db, now)
    seq = None
    admitted = 0
    if C.MODE == 'live' and exp['open_for_entries']:
        if is_main:
            seq = exp['main_listings'] + 1
        admitted = 1
    lid = db.insert('meme_listings', {
        'dex': dex, 'coin': coin, 'is_main': is_main, 'mode': C.MODE, 'seq': seq,
        'admitted': admitted, 'detected_at': now, 'status': 'pending'})
    label = '本体' if is_main else f'HIP-3（{dex}）'
    tag = f' #{seq}/{C.END_LISTINGS}' if seq else ''
    db.log('detect', f'{coin} {label}{tag}', now)
    if notify:
        notify(f'🆕 新規上場を検知：**{coin}**（{label}{tag}）')
    return lid


def confirm_t0(db, hl, now: int, notify=None) -> list:
    """pending の上場について、最初の1分足が出ていれば t0 を確定し、
    対象なら系列A（すぐ）と系列B（t0+24h）を予約する。"""
    done = []
    for li in db.all("SELECT * FROM meme_listings WHERE status = 'pending'"):
        start = li['detected_at'] - C.DAY
        cs = hl.candles(li['coin'], '1m', start, now)
        if not cs:
            if now - li['detected_at'] > C.PENDING_GIVEUP_MS:
                db.update('meme_listings', li['id'], {'status': 'gave_up', 'note': 'no trades'})
                db.log('gave_up', li['coin'], now)
            continue
        t0 = cs[0]['t']
        note = 'traded before detection window' if t0 <= start else None
        lag_s = (li['detected_at'] - t0) / 1000
        db.update('meme_listings', li['id'], {'t0': t0, 'detect_lag_s': lag_s,
                                              'status': 'trading', 'note': note})
        db.log('t0', f"{li['coin']} t0={t0} lag={lag_s:.0f}s", now)
        if notify:
            notify(f"⏱️ {li['coin']} の初取引を確認。検知の遅れ {lag_s / 60:.1f} 分")
        if li['admitted']:
            for series, at in (('A', now), ('B', t0 + C.SERIES_B_DELAY_MS)):
                db.insert('meme_positions', {
                    'listing_id': li['id'], 'series': series, 'bucket': 'pending',
                    'status': 'scheduled', 'scheduled_at': at})
        done.append(li['id'])
    return done
