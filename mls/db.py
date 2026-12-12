"""保存先。本番は Railway の既存 Postgres（表はすべて meme_ 接頭辞）、
テストと手元では SQLite。SQL は ? プレースホルダで書き、Postgres では %s に直す。

検証を畳むときは meme_ で始まる表を消すだけでよい（drop_all）。
"""
import sqlite3
import time

TABLES = ['meme_events', 'meme_positions', 'meme_listings', 'meme_assets', 'meme_state']

SCHEMA = """
CREATE TABLE IF NOT EXISTS meme_state (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS meme_assets (
  dex TEXT NOT NULL,
  coin TEXT NOT NULL,
  first_seen BIGINT NOT NULL,
  delisted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (dex, coin)
);
CREATE TABLE IF NOT EXISTS meme_listings (
  id {PK},
  dex TEXT NOT NULL,
  coin TEXT NOT NULL,
  is_main INTEGER NOT NULL,
  mode TEXT NOT NULL,              -- detect | live
  seq INTEGER,                     -- 本体上場の通し番号（live のみ。20件まで）
  admitted INTEGER NOT NULL DEFAULT 0,  -- ポジションを持つ対象か
  detected_at BIGINT NOT NULL,
  t0 BIGINT,                       -- 初取引の時刻（最初の1分足の開始）
  detect_lag_s DOUBLE PRECISION,   -- 検知時刻 - t0
  meme INTEGER,                    -- 1/0、NULL は未判定（Muse が事後に付ける）
  status TEXT NOT NULL,            -- pending | trading | gave_up
  note TEXT
);
CREATE TABLE IF NOT EXISTS meme_positions (
  id {PK},
  listing_id BIGINT NOT NULL,
  series TEXT NOT NULL,            -- A | B
  bucket TEXT NOT NULL,            -- main | shadow（枠が埋まって見送った分） | hip3
  status TEXT NOT NULL,            -- scheduled | open | closed | failed
  scheduled_at BIGINT NOT NULL,
  entry_time BIGINT,
  entry_price DOUBLE PRECISION,
  entry_mid DOUBLE PRECISION,
  entry_spread_bps DOUBLE PRECISION,
  entry_day_ntl_vlm DOUBLE PRECISION,
  size DOUBLE PRECISION,
  notional DOUBLE PRECISION,
  path TEXT,                       -- engine.PathState（JSON）
  mae_pct DOUBLE PRECISION,
  mfe_pct DOUBLE PRECISION,
  tp_hit INTEGER,
  hours_to_tp DOUBLE PRECISION,
  census_dd30 INTEGER,
  census_hours_to_dd30 DOUBLE PRECISION,
  census_runup_pct DOUBLE PRECISION,
  funding_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
  last_funding_t BIGINT,
  exit_time BIGINT,
  exit_price DOUBLE PRECISION,
  exit_reason TEXT,
  fees_usd DOUBLE PRECISION,
  gross_usd DOUBLE PRECISION,
  pnl_usd DOUBLE PRECISION,
  note TEXT
);
CREATE TABLE IF NOT EXISTS meme_events (
  id {PK},
  ts BIGINT NOT NULL,
  kind TEXT NOT NULL,
  msg TEXT
);
"""


# 接続が切れた後に同じ文を再送しても安全な文（読み取りと IF [NOT] EXISTS の DDL）
_SAFE_RETRY = ('SELECT', 'CREATE TABLE IF NOT EXISTS', 'DROP TABLE IF EXISTS')


class DB:
    """Postgres の接続は長く持ち続けるので、DB の再起動やアイドル切断で切れることがある。
    切れていたら次の文の前に張り直す。送信中に切れた場合は張り直したうえで、
    読み取りなら1回だけ再送し、書き込みは二重登録を避けるため例外のまま返す
    （その処理は次の周回でやり直される）。"""

    def __init__(self, url: str):
        self.url = url
        if url.startswith(('postgres://', 'postgresql://')):
            self.kind = 'pg'
            self.conn = None
            self._connect()
        else:
            path = url.split('sqlite:///', 1)[1] if url.startswith('sqlite:///') else url
            self.kind = 'sqlite'
            self.conn = sqlite3.connect(path, isolation_level=None)
            self.conn.row_factory = sqlite3.Row

    def _connect(self):
        import psycopg
        from psycopg.rows import dict_row
        old, self.conn = self.conn, None
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        self.conn = psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                                    connect_timeout=10, keepalives=1, keepalives_idle=30,
                                    keepalives_interval=10, keepalives_count=3)

    def _dead(self) -> bool:
        c = self.conn
        return c is None or bool(getattr(c, 'closed', False)) or bool(getattr(c, 'broken', False))

    def _run(self, sql: str, params=()):
        if self.kind != 'pg':
            return self.conn.execute(sql, params)
        import psycopg
        if self._dead():
            self._connect()
        try:
            return self.conn.execute(sql, params)
        except psycopg.OperationalError:
            if not self._dead():
                raise
            self._connect()
            if not sql.lstrip().upper().startswith(_SAFE_RETRY):
                raise
            return self.conn.execute(sql, params)

    def init(self):
        pk = 'BIGSERIAL PRIMARY KEY' if self.kind == 'pg' else 'INTEGER PRIMARY KEY'
        for stmt in SCHEMA.replace('{PK}', pk).split(';'):
            if stmt.strip():
                self._run(stmt)

    def drop_all(self):
        for t in TABLES:
            self._run(f'DROP TABLE IF EXISTS {t}')

    def _sql(self, sql: str) -> str:
        return sql.replace('?', '%s') if self.kind == 'pg' else sql

    def execute(self, sql: str, params=()):
        return self._run(self._sql(sql), tuple(params))

    def all(self, sql: str, params=()) -> list:
        return [dict(r) for r in self.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()):
        r = self.execute(sql, params).fetchone()
        return dict(r) if r is not None else None

    def insert(self, table: str, row: dict) -> int:
        cols = ', '.join(row)
        qs = ', '.join('?' for _ in row)
        r = self.execute(f'INSERT INTO {table} ({cols}) VALUES ({qs}) RETURNING id',
                         list(row.values())).fetchone()
        return r['id'] if self.kind == 'pg' else r[0]

    def update(self, table: str, id_: int, fields: dict):
        sets = ', '.join(f'{k} = ?' for k in fields)
        self.execute(f'UPDATE {table} SET {sets} WHERE id = ?', [*fields.values(), id_])

    # ---- 状態（キーと値） ----
    def get_state(self, key: str, default=None):
        r = self.one('SELECT value FROM meme_state WHERE key = ?', (key,))
        return r['value'] if r else default

    def set_state(self, key: str, value):
        self.execute('DELETE FROM meme_state WHERE key = ?', (key,))
        self.execute('INSERT INTO meme_state (key, value) VALUES (?, ?)', (key, str(value)))

    def log(self, kind: str, msg: str, ts: int = None):
        self.execute('INSERT INTO meme_events (ts, kind, msg) VALUES (?, ?, ?)',
                     (ts or int(time.time() * 1000), kind, msg))
