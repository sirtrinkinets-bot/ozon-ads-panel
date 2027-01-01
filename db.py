"""Общая база: сборщик пишет, сайт читает."""
import os, sqlite3
from datetime import datetime, timedelta, timezone  # timezone нужен и сайту
MSK = timezone(timedelta(hours=3))
PATH = os.environ.get('PANEL_DB', '/var/lib/panel/panel.db')
WB = os.environ.get('PANEL_WB_DB', '/var/lib/panel/wb.db')     # Wildberries: та же структура, отдельный файл
SCHEMA = '''
CREATE TABLE IF NOT EXISTS orders(posting TEXT, sku TEXT, offer TEXT, qty INT, price REAL, sell REAL, payout REAL,
  status TEXT, ts TEXT, day TEXT, PRIMARY KEY(posting, sku));
CREATE INDEX IF NOT EXISTS i_day ON orders(day);
CREATE TABLE IF NOT EXISTS products(sku TEXT PRIMARY KEY, offer TEXT, price REAL, stock INT);
CREATE TABLE IF NOT EXISTS stock_day(day TEXT, sku TEXT, stock INT, PRIMARY KEY(day, sku));
CREATE TABLE IF NOT EXISTS camp(id TEXT PRIMARY KEY, title TEXT, type TEXT, state TEXT, weekly REAL);
CREATE TABLE IF NOT EXISTS camp_day(day TEXT, id TEXT, title TEXT, views INT, clicks INT, spend REAL, orders INT, money REAL, PRIMARY KEY(day, id));
CREATE TABLE IF NOT EXISTS ad_snap(ts TEXT PRIMARY KEY, day TEXT, spend REAL, orders INT, money REAL);
CREATE TABLE IF NOT EXISTS bids(camp TEXT, sku TEXT, bid REAL, PRIMARY KEY(camp, sku));
CREATE TABLE IF NOT EXISTS log(ts TEXT, kind TEXT, camp TEXT, sku TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS accr(day TEXT, type INT, name TEXT, amount REAL, PRIMARY KEY(day, type));
CREATE TABLE IF NOT EXISTS q_day(day TEXT, sku TEXT, q TEXT, pos REAL, seen INT, searched INT, orders INT, money REAL, PRIMARY KEY(sku, day, q)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ph_day(day TEXT, camp TEXT, sku TEXT, q TEXT, views INT, clicks INT, PRIMARY KEY(camp, day, sku, q)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ad_sku(day TEXT, camp TEXT, sku TEXT, views INT, clicks INT, carts INT, spend REAL, orders INT, money REAL, PRIMARY KEY(camp, day, sku)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS comp(camp TEXT, sku TEXT, bid REAL, PRIMARY KEY(camp, sku));
CREATE TABLE IF NOT EXISTS wbid(camp TEXT, nm TEXT, f REAL, r REAL, PRIMARY KEY(camp, nm));
CREATE TABLE IF NOT EXISTS wbud(camp TEXT PRIMARY KEY, v REAL);
CREATE TABLE IF NOT EXISTS users(login TEXT PRIMARY KEY, salt BLOB, hash BLOB);
CREATE TABLE IF NOT EXISTS sessions(h TEXT PRIMARY KEY, login TEXT, exp TEXT);
'''
def connect(path=None):
    c = sqlite3.connect(path or PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    return c
def init(path=None):
    c = connect(path); c.executescript(SCHEMA)
    for t, col in (('camp', 'pay TEXT'), ('camp', 'strat TEXT'), ('camp', 'place TEXT'), ('camp_day', 'carts INT DEFAULT 0'), ('camp', 'daily REAL'), ('camp', 'upd TEXT')):
        try: c.execute(f'ALTER TABLE {t} ADD COLUMN {col}')   # колонки, появившиеся позже первой версии
        except sqlite3.OperationalError: pass
    c.commit(); return c
def now(): return datetime.now(MSK)
def get(c, k, d=None):
    r = c.execute('SELECT v FROM meta WHERE k=?', (k,)).fetchone(); return r[0] if r else d
def put(c, k, v): c.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (k, str(v)))
