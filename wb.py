"""Сборщик Wildberries. Только чтение: с токеном на запись не запускается. База своя, Ozon не затрагивает."""
import base64, json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
import db
from db import MSK, now, put, get
from collector import run
HOST = 'https://%s-api.wildberries.ru'
STATE = {9: 'RUNNING', 11: 'STOPPED', 4: 'READY', 7: 'INACTIVE', 8: 'INACTIVE', -1: 'INACTIVE'}
GAP = {'/adv/v3/fullstats': 21, '/api/v1/supplier/orders': 61, '/api/advert/v2/budget': 3.2, '/adv/v1/upd': 1.1, '/api/analytics/v1/stocks-report/wb-warehouses': 21}
_last = {}

def token():
    t = os.environ['WB_TOKEN_READ'].strip(); p = t.split('.')[1]
    if not json.loads(base64.urlsafe_b64decode(p + '=' * (-len(p) % 4)))['s'] >> 30 & 1: raise SystemExit('Токен WB умеет менять кабинет. Нужен «Только чтение», сборщик остановлен.')
    return t
def wb(host, path, body=None):
    """Запрос с паузой под лимит метода. На 429 ждём столько, сколько просит WB."""
    key = path.split('?')[0]
    for i in range(5):
        w = _last.get(key, 0) + GAP.get(key, .3) - time.time()
        if w > 0: time.sleep(w)
        _last[key] = time.time(); wait = 2 ** i
        try:
            rq = urllib.request.Request(HOST % host + path, None if body is None else json.dumps(body).encode(), {'Content-Type': 'application/json', 'Authorization': token()})
            b = urllib.request.urlopen(rq, timeout=90).read(); return json.loads(b) if b else None
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == 4: raise RuntimeError(f'{e.code} {key} {e.read().decode()[:150]}')
            if e.code == 429: wait = min(90, float(e.headers.get('X-Ratelimit-Retry') or 20) + 1)
        except (urllib.error.URLError, TimeoutError):
            if i == 4: raise
        time.sleep(wait)
day = lambda n: (now().date() - timedelta(days=n)).isoformat()
part = lambda L, n: [L[i:i + n] for i in range(0, len(L), n)]

def orders(c, days=2):
    """Отдаёт всё, что изменилось с даты, поэтому поздние отмены старых заказов тоже приходят."""
    R = wb('statistics', f'/api/v1/supplier/orders?dateFrom={day(days)}&flag=0') or []; edge = get(c, 'edge') or day(58); put(c, 'edge', edge)
    z = lambda s: datetime.fromisoformat(s).replace(tzinfo=MSK).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    c.executemany('INSERT OR REPLACE INTO orders VALUES(?,?,?,?,?,?,?,?,?,?)', [(x['srid'], f"{x['nmId']}:{x['techSize']}", f"{x['supplierArticle']}_{x['techSize']}", 1, x['priceWithDisc'], x['finishedPrice'], 0,
        'cancelled' if x['isCancel'] else 'ok', z(x['date']), x['date'][:10]) for x in R if x['date'][:10] >= edge])
    if R: put(c, 'upto', max(x['lastChangeDate'] for x in R)[:19] + '+03:00')     # до какой минуты WB отдал данные
def ads(c, days=2):
    t = now(); ids = {r['id'] for r in c.execute("SELECT id FROM camp WHERE state='RUNNING'")}; rng = []; a = days - 1
    while a >= 0: rng.append((day(a), day(max(0, a - 29)))); a -= 30      # WB отдаёт не больше 31 дня за раз
    for x, y in rng:
        I = sorted(ids | {str(r['advertId']) for r in wb('advert', f'/adv/v1/upd?from={x}&to={y}') or []}); name = {r['id']: r['title'] for r in c.execute('SELECT id,title FROM camp')}
        for p in part(I, 50):
            for k in wb('advert', f"/adv/v3/fullstats?ids={','.join(p)}&beginDate={x}&endDate={y}") or []:
                i = str(k['advertId'])
                c.executemany('INSERT OR REPLACE INTO camp_day(day,id,title,views,clicks,spend,orders,money,carts) VALUES(?,?,?,?,?,?,?,?,?)', [(d['date'][:10], i, name.get(i, i), d['views'], d['clicks'], d['sum'], d['orders'], d['sum_price'], d['atbs']) for d in k.get('days') or []])
        c.commit()
    s = c.execute('SELECT total(spend), total(orders), total(money) FROM camp_day WHERE day=?', (day(0),)).fetchone()
    c.execute('INSERT OR REPLACE INTO ad_snap VALUES(?,?,?,?,?)', (t.isoformat(timespec='seconds'), day(0), *s))
def bids(c):
    """Кампании, ставки, пополнения бюджета. В журнал пишем только изменения."""
    ts = now().isoformat(timespec='seconds'); first = get(c, 'start') is None
    old = {r['id']: r for r in c.execute('SELECT * FROM camp')}; was = {(r['camp'], r['nm']): r for r in c.execute('SELECT * FROM wbid')}; bal = dict(c.execute('SELECT camp,v FROM wbud').fetchall())
    def lg(kind, k, a, b):
        if not first: c.execute('INSERT INTO log VALUES(?,?,?,?,?,?)', (ts, kind, k, '', a, b))
    ids = {str(a['advertId']) for g in wb('advert', '/adv/v1/promotion/count').get('adverts') or [] if g['status'] in (4, 9, 11) for a in g['advert_list']}
    ids |= {k for k, r in old.items() if r['state'] != 'INACTIVE'} | {r[0] for r in c.execute('SELECT DISTINCT id FROM camp_day')} - old.keys()
    sizes = {}; [sizes.setdefault(r[0].split(':')[0], []).append(r[0]) for r in c.execute('SELECT sku FROM products')]; got = set()
    for p in part(sorted(ids), 50):
        for x in (wb('advert', '/api/advert/v2/adverts?ids=' + ','.join(p)) or {}).get('adverts') or []:
            k = str(x['id']); got.add(k); s = x['settings']; st = STATE.get(x['status'], str(x['status'])); o = old.get(k); pl = ','.join(n for n in ('search', 'recommendations') if s['placements'].get(n))
            if o is None: lg('new', k, '', st)
            else:
                if o['state'] != st: lg('state', k, o['state'], st)
                if o['strat'] != x['bid_type']: lg('strategy', k, o['strat'], x['bid_type'])
            c.execute('INSERT OR REPLACE INTO camp(id,title,type,state,weekly,pay,strat,place,daily,upd) VALUES(?,?,?,?,0,?,?,?,0,?)', (k, s['name'], 'SKU', st, s['payment_type'].upper(), x['bid_type'], pl, ''))
            c.execute('UPDATE camp_day SET title=? WHERE id=?', (s['name'], k)); c.execute('DELETE FROM bids WHERE camp=?', (k,)); c.execute('DELETE FROM wbid WHERE camp=?', (k,))
            for n in x['nm_settings']:
                nm, b = str(n['nm_id']), n['bids_kopecks']; f, r = [(b.get(q) or 0) / 100 if q in pl else 0 for q in ('search', 'recommendations')]; w = was.get((k, nm))
                if w:
                    if w['f'] != f: lg('bid', k, w['f'], f)
                    if w['r'] != r and (w['r'], r) != (w['f'], f): lg('bidr', k, w['r'], r)     # у единой ставки поиск и полки меняются вместе
                c.execute('INSERT INTO wbid VALUES(?,?,?,?)', (k, nm, f, r)); c.executemany('INSERT INTO bids VALUES(?,?,?)', [(k, z, f or r) for z in sizes.get(nm, [])])
    for k in ids - got:
        if k in old and old[k]['state'] != 'INACTIVE': lg('state', k, old[k]['state'], 'INACTIVE'); c.execute("UPDATE camp SET state='INACTIVE' WHERE id=?", (k,))
    c.commit()
    live = [int(r[0]) for r in c.execute("SELECT id FROM camp WHERE state IN ('RUNNING','STOPPED')")]
    for p in part(live, 50):      # остаток бюджета только тратится; если вырос, значит его пополнили
        for x in budget(p):
            k, v = x; 
            if k in bal and v > bal[k]: lg('budget', k, bal[k], v)
            c.execute('INSERT OR REPLACE INTO wbud VALUES(?,?)', (k, v))
    if first: put(c, 'start', now().date().isoformat())
def budget(p):
    r = wb('advert', '/api/advert/v2/budget', {'advertIds': p}) or {}; L = r if isinstance(r, list) else next((v for v in r.values() if isinstance(v, list)), [])
    return [(str(x.get('advertId') or x.get('advert_id') or x.get('id')), float(x['total'])) for x in L if x.get('total') is not None]
def stock(c):
    ts, d, name, size, price = now().isoformat(timespec='seconds'), day(0), {}, {}, {}; off = 0
    while True:
        L = wb('discounts-prices', f'/api/v2/list/goods/filter?limit=1000&offset={off}')['data']['listGoods'] or []
        for g in L:
            name[g['nmID']] = g['vendorCode']
            for s in g['sizes']: size[s['sizeID']] = s['techSizeName']; price[f"{g['nmID']}:{s['techSizeName']}"] = s['discountedPrice']
        off += 1000
        if len(L) < 1000: break
    cur = {'limit': 100}
    while True:
        r = wb('content', '/content/v2/get/cards/list', {'settings': {'cursor': cur, 'filter': {'withPhoto': -1}}})
        for g in r['cards']:
            name[g['nmID']] = g['vendorCode']
            for s in g['sizes']: size[s['chrtID']] = s['techSize']
        if r['cursor']['total'] < 100: break
        cur = {'limit': 100, 'updatedAt': r['cursor']['updatedAt'], 'nmID': r['cursor']['nmID']}
    q = {k: 0 for k in price}; off = 0; lost = 0
    while True:
        L = ((wb('seller-analytics', '/api/analytics/v1/stocks-report/wb-warehouses', {'limit': 250000, 'offset': off}) or {}).get('data') or {}).get('items') or []
        for x in L:
            if x['chrtId'] not in size or x['nmId'] not in name: lost += x['quantity']; continue
            k = f"{x['nmId']}:{size[x['chrtId']]}"; q[k] = q.get(k, 0) + x['quantity']
        off += 250000
        if len(L) < 250000: break
    if lost: print('остатки без карточки, шт.:', lost, flush=True)
    old = {r['sku']: r['price'] for r in c.execute('SELECT sku,price FROM products')}
    for k, n in q.items():
        p = price.get(k, 0); nm, z = k.split(':', 1)
        if p and old.get(k) and old[k] != p: c.execute('INSERT INTO log VALUES(?,?,?,?,?,?)', (ts, 'price', '', k, old[k], p))
        c.execute('INSERT OR REPLACE INTO products VALUES(?,?,?,?)', (k, f'{name[int(nm)]}_{z}', p, n)); c.execute('INSERT OR REPLACE INTO stock_day VALUES(?,?,?)', (d, k, n))
    for k in old.keys() - q.keys(): c.execute('UPDATE products SET stock=0 WHERE sku=?', (k,)); c.execute('INSERT OR REPLACE INTO stock_day VALUES(?,?,0)', (d, k))

def fill(c):    # первый запуск: 58 дней; названия завершённых кампаний узнаём после статистики
    run(c, 'stock', stock); run(c, 'orders', orders, 58); run(c, 'ads', ads, 58); run(c, 'bids', bids)
    if not any(get(c, 'err:' + n) for n in ('bids', 'stock', 'ads', 'orders')): put(c, 'filled', 1); c.commit()
def main():
    token(); c = db.init(db.WB); slot = {}; put(c, 'market', 'wb'); c.commit()
    while not get(c, 'filled'):
        fill(c)
        if not get(c, 'filled'): time.sleep(300)
    while True:
        t = now(); h = t.strftime('%d%H')
        def due(n, key):
            if slot.get(n) == key: return False
            slot[n] = key; return True
        if due('bids', h + str(t.minute // 30)): run(c, 'bids', bids)
        if t.minute >= 3 and due('hour', h):
            night = t.hour == 3; run(c, 'ads', ads, 14 if night else 2); run(c, 'orders', orders, 14 if night else 2)
        if t.hour in (8, 12, 16, 20) and due('stock', h): run(c, 'stock', stock)
        for n, jobs in (('main', (('orders', orders), ('ads', ads), ('bids', bids))), ('stock', (('stock', stock),))):
            if get(c, 'req:' + n):
                for k, f in jobs: run(c, k, f)
                put(c, 'req:' + n, ''); c.commit()
        time.sleep(2)
if __name__ == '__main__': main()
