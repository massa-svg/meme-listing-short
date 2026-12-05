"""ペーパー台帳：エントリー、値動きの反映、決済、ファンディング。"""
import json

from . import config as C
from . import engine as E

ENTRY_GRACE_MS = C.HOUR   # 予約時刻からこれ以上遅れたエントリーはしない（worker 停止時など）


def _listing(db, lid):
    return db.one('SELECT * FROM meme_listings WHERE id = ?', (lid,))


def _path(pos) -> E.PathState:
    return E.PathState(**json.loads(pos['path']))


def _day_volume(hl, dex: str, coin: str):
    try:
        meta, ctxs = hl.meta_and_ctxs(dex)
        for a, ctx in zip(meta['universe'], ctxs):
            name = a['name'] if (not dex or ':' in a['name']) else f'{dex}:{a["name"]}'
            if name == coin:
                return float(ctx.get('dayNtlVlm') or 0)
    except Exception:  # noqa: BLE001 - 出来高は記録属性なので取れなくても進める
        return None
    return None


def process_entries(db, hl, now: int, notify=None):
    for pos in db.all("SELECT * FROM meme_positions WHERE status = 'scheduled' AND scheduled_at <= ? "
                      "ORDER BY scheduled_at, id", (now,)):
        li = _listing(db, pos['listing_id'])
        if now - pos['scheduled_at'] > ENTRY_GRACE_MS:
            db.update('meme_positions', pos['id'], {'status': 'failed', 'note': 'missed entry window'})
            db.log('missed', f"{li['coin']} {pos['series']}", now)
            continue
        if not li['is_main']:
            bucket = 'hip3'
        else:
            n_open = db.one("SELECT COUNT(*) AS n FROM meme_positions WHERE status = 'open' "
                            "AND bucket = 'main' AND series = ?", (pos['series'],))['n']
            bucket = 'main' if n_open < C.MAX_OPEN_PER_SERIES else 'shadow'
        fill = E.short_fill_from_book(hl.l2_book(li['coin']))
        if fill is None:
            continue   # 板が出るまで次の周回で再挑戦
        size = C.NOTIONAL_USD / fill['price']
        st = E.PathState(entry_price=fill['price'], entry_time=now)
        db.update('meme_positions', pos['id'], {
            'status': 'open', 'bucket': bucket, 'entry_time': now,
            'entry_price': fill['price'], 'entry_mid': fill['mid'],
            'entry_spread_bps': fill['spread_bps'],
            'entry_day_ntl_vlm': _day_volume(hl, li['dex'], li['coin']),
            'size': size, 'notional': C.NOTIONAL_USD,
            'path': json.dumps(st.to_dict()), 'last_funding_t': now,
            'mae_pct': 0.0, 'mfe_pct': 0.0})
        db.log('entry', f"{li['coin']} {pos['series']} {bucket} @{fill['price']}", now)
        if notify:
            tag = {'main': '', 'shadow': '（枠外・仮想）', 'hip3': '（HIP-3 別枠）'}[bucket]
            notify(f"📉 系列{pos['series']} 空売り{tag}：**{li['coin']}** @ {fill['price']:.6g}"
                   f"（スプレッド {fill['spread_bps']:.1f}bp、想定元本 ${C.NOTIONAL_USD:.0f}）")


def update_positions(db, hl, now: int, notify=None):
    open_pos = db.all("SELECT * FROM meme_positions WHERE status = 'open'")
    by_coin = {}
    for p in open_pos:
        by_coin.setdefault(_listing(db, p['listing_id'])['coin'], []).append(p)
    delisted = {r['coin'] for r in db.all('SELECT coin FROM meme_assets WHERE delisted = 1')}

    for coin, plist in by_coin.items():
        paths = {p['id']: _path(p) for p in plist}
        starts = [(st.last_candle_t + 1) if st.last_candle_t is not None
                  else (st.entry_time // C.MINUTE + 1) * C.MINUTE for st in paths.values()]
        cs = hl.candles(coin, '1m', min(starts), now)
        closed_cs = [c for c in cs if c['T'] < now]     # 確定した足だけ
        last_close = closed_cs[-1]['c'] if closed_cs else None
        for p in plist:
            st = paths[p['id']]
            first_ok = (st.entry_time // C.MINUTE + 1) * C.MINUTE
            E.apply_candles(st, [c for c in closed_cs if c['t'] >= first_ok])
            if not st.closed and now >= st.deadline:
                fill = E.cover_fill_from_book(hl.l2_book(coin))
                px = fill['price'] if fill else (last_close or st.entry_price)
                E.close_at(st, px, now, 'timeout')
            elif not st.closed and coin in delisted:
                E.close_at(st, last_close or st.entry_price, now, 'delisted')
            _save_path(db, p, st)
            if st.closed:
                finalize(db, hl, p['id'], now, notify)


def _save_path(db, p, st: E.PathState):
    db.update('meme_positions', p['id'], {
        'path': json.dumps(st.to_dict()), 'mae_pct': st.mae_pct, 'mfe_pct': st.mfe_pct})


def finalize(db, hl, pos_id: int, now: int, notify=None):
    p = db.one('SELECT * FROM meme_positions WHERE id = ?', (pos_id,))
    li = _listing(db, p['listing_id'])
    st = _path(p)
    funding = p['funding_usd'] + _funding_since(hl, li['coin'], p['size'],
                                                p['last_funding_t'], st.exit_time)
    pnl = E.pnl_usd(st.entry_price, st.exit_price, p['size'], funding_usd=funding)
    cm = st.census_metrics(t0=st.entry_time)
    tp = st.exit_reason == 'tp'
    db.update('meme_positions', pos_id, {
        'status': 'closed', 'exit_time': st.exit_time, 'exit_price': st.exit_price,
        'exit_reason': st.exit_reason, 'tp_hit': 1 if tp else 0,
        'hours_to_tp': (st.exit_time - st.entry_time) / C.HOUR if tp else None,
        'census_dd30': 1 if cm['dd30'] else 0, 'census_hours_to_dd30': cm['hours_to_dd30'],
        'census_runup_pct': cm['runup_pct'],
        'funding_usd': funding, 'last_funding_t': st.exit_time,
        'fees_usd': pnl['fees'], 'gross_usd': pnl['gross'], 'pnl_usd': pnl['net'],
        'mae_pct': st.mae_pct, 'mfe_pct': st.mfe_pct})
    reason = {'tp': '−30%到達', 'timeout': '7日で時間切れ', 'delisted': '上場廃止'}[st.exit_reason]
    db.log('exit', f"{li['coin']} {p['series']} {p['bucket']} {st.exit_reason} pnl={pnl['net']:.2f}", now)
    if notify:
        notify(f"✅ 系列{p['series']} 決済（{reason}）：**{li['coin']}** 損益 ${pnl['net']:+.2f}"
               f"（うちファンディング ${funding:+.2f}）、最大逆行 +{st.mae_pct:.1f}%")


def _funding_since(hl, coin: str, size: float, start: int, end: int) -> float:
    if start is None or end is None or end <= start:
        return 0.0
    rates = [r for r in hl.funding_history(coin, start + 1, end) if start < r['time'] <= end]
    if not rates:
        return 0.0
    hourly = hl.candles(coin, '1h', start - C.HOUR, end)
    pairs = []
    for r in rates:
        prior = [c for c in hourly if c['t'] < r['time']]
        if prior:
            pairs.append((r['rate'], prior[-1]['c']))
    return E.funding_usd(size, pairs)


def update_funding(db, hl, now: int):
    for p in db.all("SELECT * FROM meme_positions WHERE status = 'open'"):
        li = _listing(db, p['listing_id'])
        add = _funding_since(hl, li['coin'], p['size'], p['last_funding_t'], now)
        db.update('meme_positions', p['id'], {'funding_usd': p['funding_usd'] + add,
                                              'last_funding_t': now})
