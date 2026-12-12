"""Postgres の接続が切れても DB 層が自分で張り直すこと。"""
import os

import psycopg
import pytest

from mls import db as dbmod
from mls.db import DB


class FakeConn:
    def __init__(self, log, fail_next=False):
        self.log, self.closed, self.broken, self.fail_next = log, False, False, fail_next

    def execute(self, sql, params=()):
        if self.closed:
            raise psycopg.OperationalError('the connection is closed')
        if self.fail_next:
            self.fail_next = False
            self.broken = True
            raise psycopg.OperationalError('server closed the connection unexpectedly')
        self.log.append(sql)
        return self

    def close(self):
        self.closed = True


def make_db(monkeypatch, conns):
    made = []

    def fake_connect(self):
        self.conn = conns[len(made)]
        made.append(self.conn)

    monkeypatch.setattr(DB, '_connect', fake_connect)
    return DB('postgresql://fake/db'), made


def test_reconnects_when_connection_already_closed(monkeypatch):
    log = []
    db, made = make_db(monkeypatch, [FakeConn(log), FakeConn(log)])
    made[0].closed = True                       # DB 再起動などで切れた状態
    db.execute('SELECT 1')
    assert len(made) == 2 and log == ['SELECT 1']


def test_read_is_retried_once_after_mid_flight_drop(monkeypatch):
    log = []
    db, made = make_db(monkeypatch, [FakeConn(log, fail_next=True), FakeConn(log)])
    db.execute('SELECT * FROM meme_listings WHERE status = ?', ('pending',))
    assert len(made) == 2 and len(log) == 1


def test_write_is_not_resent_but_next_call_works(monkeypatch):
    log = []
    db, made = make_db(monkeypatch, [FakeConn(log, fail_next=True), FakeConn(log)])
    with pytest.raises(psycopg.OperationalError):
        db.execute('INSERT INTO meme_events (ts, kind, msg) VALUES (?, ?, ?)', (1, 'k', 'm'))
    assert log == []                            # 二重登録を避けて再送しない
    db.execute('SELECT 1')                      # ただし次の文はもう新しい接続で通る
    assert len(made) == 2 and log == ['SELECT 1']


def test_other_errors_are_not_swallowed(monkeypatch):
    class Bad(FakeConn):
        def execute(self, sql, params=()):
            raise psycopg.OperationalError('lock timeout')   # 接続は生きている
    db, made = make_db(monkeypatch, [Bad([]), FakeConn([])])
    with pytest.raises(psycopg.OperationalError):
        db.execute('SELECT 1')
    assert len(made) == 1


@pytest.mark.skipif(not os.environ.get('MLS_TEST_DB'), reason='MLS_TEST_DB（Postgres）が無い')
def test_real_postgres_backend_killed():
    url = os.environ['MLS_TEST_DB']
    db = DB(url)
    db.init()
    pid = db.one('SELECT pg_backend_pid() AS p')['p']
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute('SELECT pg_terminate_backend(%s)', (pid,))
    assert db.one('SELECT 1 AS x')['x'] == 1   # 張り直して通る
    assert db.one('SELECT pg_backend_pid() AS p')['p'] != pid
