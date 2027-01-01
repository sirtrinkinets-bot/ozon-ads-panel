"""Сборщик Ozon. Только чтение: ни один вызов ничего не меняет в магазине."""
import json, os, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import db
from db import MSK, now, put, get
E = lambda k: os.environ[k].strip()
SELLER, PERF = 'https://api-seller.ozon.ru', 'https://api-performance.ozon.ru'
_tok = [None, 0]
num = lambda s: float(str(s or 0).replace(',', '.'))

def http(url, body=None, head=None):
    data = None if body is None else json.dumps(body).encode()
    for i in range(6):
        try:
            rq = urllib.request.Request(url, data, {'Content-Type': 'application/json', **(head or {})})
            return json.load(urllib.request.urlopen(rq, timeout=60))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == 5:
                raise RuntimeError(f'{e.code} {url.split("?")[0]} {e.read().decode()[:150]}')
        except (urllib.error.URLError, TimeoutError):
            if i == 5: raise
        time.sleep(2 ** i)   # Ozon просит притормозить: ждём 1, 2, 4… сек
def seller(p, b): return http(SELLER + p, b, {'Client-Id': E('OZON_SELLER_CLIENT_ID'), 'Api-Key': E('OZON_SELLER_API_KEY')})
def perf(p, b=None):
    if time.time() > _tok[1]:   # токен живёт 30 минут, берём новый через 20
        r = http(PERF + '/api/client/token', {'client_id': E('OZON_PERF_CLIENT_ID'), 'client_secret': E('OZON_PERF_CLIENT_SECRET'), 'grant_type': 'client_credentials'})
        _tok[:] = [r['access_token'], time.time() + 1200]
    return http(PERF + p, b, {'Authorization': 'Bearer ' + _tok[0]})

def day_orders(d):
    a = datetime(d.year, d.month, d.day, tzinfo=MSK); z = lambda t: t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    rows = []
    for path in ('/v3/posting/fbo/list', '/v4/posting/fbs/list'):
        cur = ''
        while True:
            r = seller(path, {'filter': {'since': z(a), 'to': z(a + timedelta(days=1, seconds=-1))}, 'limit': 100, 'sort_dir': 'DESC', 'cursor': cur, 'with': {'financial_data': True}})
            for p in r['postings']:
                fin = {str(x['product_id']): x for x in ((p.get('financial_data') or {}).get('products') or [])}
                ts = p.get('created_at') or p['in_process_at']
                for x in p['products']:
                    s = str(x['sku']); m = lambda k: num((x.get(k) or {}).get('amount'))
                    rows.append((p['posting_number'], s, x['offer_id'], x['quantity'], m('price'), m('selling_price'), num(fin.get(s, {}).get('payout')), p['status'], ts, d.isoformat()))
            cur = r.get('cursor')
            if not r.get('has_next') or not cur: break
    return rows
def orders(c, days=2):
    t = now().date()
    with ThreadPoolExecutor(3) as ex:
        for rows in ex.map(day_orders, [t - timedelta(days=i) for i in range(days)]):
            c.executemany('INSERT OR REPLACE INTO orders VALUES(?,?,?,?,?,?,?,?,?,?)', rows); c.commit()
def ads(c, days=2):
    t = now(); d = t.date()
    r = perf(f'/api/client/statistics/daily/json?dateFrom={d - timedelta(days=days - 1)}&dateTo={d}')
    c.executemany('INSERT INTO camp_day(day,id,title,views,clicks,spend,orders,money) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(day,id) DO UPDATE SET title=excluded.title,views=excluded.views,clicks=excluded.clicks,spend=excluded.spend,orders=excluded.orders,money=excluded.money', [(x['date'], x['id'], x['title'], int(x['views']), int(x['clicks']), num(x['moneySpent']), int(x['orders']), num(x['ordersMoney'])) for x in r['rows']])
    s = c.execute('SELECT total(spend), total(orders), total(money) FROM camp_day WHERE day=?', (d.isoformat(),)).fetchone()
    c.execute('INSERT OR REPLACE INTO ad_snap VALUES(?,?,?,?,?)', (t.isoformat(timespec='seconds'), d.isoformat(), *s))
def carts(c, days=2):
    """Корзины есть только в отчёте по товарным кампаниям, запрашиваем по одному дню."""
    t = now().date()
    for i in range(days):
        d = (t - timedelta(days=i)).isoformat()
        for x in perf(f'/api/client/statistics/campaign/product/json?dateFrom={d}&dateTo={d}')['rows']:
            if int(x['toCart']): c.execute('UPDATE camp_day SET carts=? WHERE day=? AND id=?', (int(x['toCart']), d, x['id']))
        c.commit()
def accr(c, days=3):
    """Начисления Ozon по видам: здесь видна и оплата за заказ, которой нет в статистике рекламы."""
    names = {t['id']: t['description'] for t in seller('/v1/finance/accrual/types', {})['accrual_types']}
    def walk(x, s):
        if isinstance(x, dict):
            if x.get('type_id') in names and 'accrued' in x: s[x['type_id']] = s.get(x['type_id'], 0) + num(x['accrued']['amount'])
            else: [walk(v, s) for v in x.values()]
        elif isinstance(x, list): [walk(v, s) for v in x]
    def one(d):
        s, cur = {}, ''
        while True:
            r = seller('/v1/finance/accrual/by-day', {'date': d, **({'last_id': cur} if cur else {})}); walk(r['accruals'], s); cur = r.get('last_id')
            if not cur or len(r['accruals']) < 1000: return d, s
    t = now().date()
    with ThreadPoolExecutor(3) as ex:
        for d, s in ex.map(one, [(t - timedelta(days=i)).isoformat() for i in range(1, days + 1)]):
            c.execute('DELETE FROM accr WHERE day=?', (d,)); c.executemany('INSERT INTO accr VALUES(?,?,?,?)', [(d, k, names[k], v) for k, v in s.items()]); c.commit()
def bids(c):
    """Текущие ставки и бюджеты. В журнал пишем только изменения."""
    ts = now().isoformat(timespec='seconds'); first = get(c, 'types') is None
    seen = set()     # кампании, где мы сами увидели, что именно изменилось
    def lg(kind, camp, *a):
        if first: return
        seen.add(camp); c.execute('INSERT INTO log VALUES(?,?,?,?,?,?)', (ts, kind, camp, *a))
    msk = lambda z: datetime.fromisoformat(z.replace('Z', '+00:00')).astimezone(MSK).isoformat(timespec='seconds')
    old = {r['id']: r for r in c.execute('SELECT * FROM camp')}
    lst = [x for x in perf('/api/client/campaign')['list'] if x['advObjectType'] != 'REF_VK']
    for x in lst:
        st, wk = x['state'].replace('CAMPAIGN_STATE_', ''), num(x.get('weeklyBudget')) / 1e6; dy = num(x.get('dailyBudget')) / 1e6
        o = old.get(x['id'])
        if o is None: lg('new', x['id'], '', '', st)
        else:
            if o['state'] != st: lg('state', x['id'], '', o['state'], st)
            if o['weekly'] != wk: lg('budget', x['id'], '', o['weekly'], wk)
            if o['daily'] is not None and o['daily'] != dy: lg('daily', x['id'], '', o['daily'], dy)
            if o['strat'] and o['strat'] != x['productAutopilotStrategy']: lg('strategy', x['id'], '', o['strat'], x['productAutopilotStrategy'])
        c.execute('INSERT OR REPLACE INTO camp(id,title,type,state,weekly,pay,strat,place,daily,upd) VALUES(?,?,?,?,?,?,?,?,?,?)', (x['id'], x['title'], x['advObjectType'], st, wk, x['PaymentType'], x['productAutopilotStrategy'], ','.join(x['placement']), dy, x.get('updatedAt') or ''))
    put(c, 'types', 1)
    for x in lst:
        if x['state'] != 'CAMPAIGN_STATE_RUNNING' or x['advObjectType'] != 'SKU': continue
        cur = {str(p['sku']): num(p['bid']) / 1e6 for p in perf(f"/api/client/campaign/{x['id']}/v2/products").get('products', [])}
        was = {r['sku']: r['bid'] for r in c.execute('SELECT sku,bid FROM bids WHERE camp=?', (x['id'],))}
        if x['id'] in old and was:
            for s in cur.keys() | was.keys():
                if cur.get(s) != was.get(s): lg('bid', x['id'], s, was.get(s, ''), cur.get(s, ''))
        c.execute('DELETE FROM bids WHERE camp=?', (x['id'],))
        c.executemany('INSERT INTO bids VALUES(?,?,?)', [(x['id'], s, b) for s, b in cur.items()])
    # Ozon сообщает время последней правки, но не её суть. Пишем её, если сами изменений не увидели.
    month = (now() - timedelta(days=30)).isoformat()
    for x in lst:
        o, u = old.get(x['id']), x.get('updatedAt') or ''
        if first or o is None or not u or o['upd'] == u or x['id'] in seen: continue
        if o['upd'] is None and (u == x.get('createdAt') or msk(u) < month): continue   # первое знакомство: берём правки за месяц
        c.execute('INSERT INTO log VALUES(?,?,?,?,?,?)', (msk(u), 'edit', x['id'], '', '', ''))
def stock(c):
    def pages(path):
        cur = ''
        while True:
            r = seller(path, {'filter': {'visibility': 'ALL'}, 'limit': 1000, 'cursor': cur}); yield from r['items']
            cur = r.get('cursor')
            if not cur or len(r['items']) < 1000: return
    price = {x['offer_id']: num(x['price']['price']) for x in pages('/v5/product/info/prices')}
    ts, d = now().isoformat(timespec='seconds'), now().date().isoformat()
    old = {r['sku']: r['price'] for r in c.execute('SELECT sku,price FROM products')}
    q = {}
    for x in pages('/v4/product/info/stocks'):
        for s in x['stocks']:
            k = str(s['sku']); q[k] = (x['offer_id'], q.get(k, ('', 0))[1] + s['present'])
    for k, (of, n) in q.items():
        p = price.get(of, 0)
        if k in old and old[k] != p: c.execute('INSERT INTO log VALUES(?,?,?,?,?,?)', (ts, 'price', '', k, old[k], p))
        c.execute('INSERT OR REPLACE INTO products VALUES(?,?,?,?)', (k, of, p, n)); c.execute('INSERT OR REPLACE INTO stock_day VALUES(?,?,?)', (d, k, n))

def queries(c, d):
    """Позиции по поисковым запросам за один день: 15 самых частых запросов на каждый размер. Ozon хранит их около 30 дней."""
    skus = [r[0] for r in c.execute("SELECT sku FROM products WHERE stock>0 UNION SELECT sku FROM bids UNION SELECT sku FROM orders WHERE day>=?", ((now().date() - timedelta(days=30)).isoformat(),))]
    rows = []
    for i in range(0, len(skus), 50):
        pg = 0
        while True:
            time.sleep(1.1)      # чаще раза в секунду Ozon не пускает
            r = seller('/v1/analytics/product-queries/details', {'date_from': d + 'T00:00:00Z', 'date_to': d + 'T23:59:59Z', 'skus': skus[i:i + 50], 'page': pg, 'page_size': 100, 'limit_by_sku': 15, 'sort_by': 'BY_SEARCHES', 'sort_dir': 'DESCENDING'})
            rows += [(d, str(x['sku']), x['query'], num(x['position']), int(num(x['unique_view_users'])), int(num(x['unique_search_users'])), int(num(x['order_count'])), num(x['gmv'])) for x in r['queries']]
            pg += 1
            if pg >= int(r['page_count']): break
    c.executemany('INSERT OR REPLACE INTO q_day VALUES(?,?,?,?,?,?,?,?)', rows)
def next_day(c):
    """Какой день позиций загрузить следующим. Вчерашний берём дважды: сразу и через сутки, когда цифры уже окончательные."""
    t = now(); have = {r['k'][4:]: r['v'] for r in c.execute("SELECT * FROM meta WHERE k LIKE 'pos:%'")}
    for i in range(1, 31):
        d = (t.date() - timedelta(days=i)).isoformat(); v = have.get(d)
        if i == 1 and t.hour < 9: continue
        if v is None or (v == '1' and i > 1): return d, i
def positions(c, d, i):
    try: queries(c, d)
    except RuntimeError as e:
        if 'no data' not in str(e).lower() or i == 1: raise     # за вчера ещё не готово: попробуем позже
    put(c, 'pos:' + d, '1' if i == 1 else '2')
def report(path, camps, a, b):
    """Отчёт рекламы Ozon готовит с задержкой: заказываем, ждём, забираем. Не больше 10 кампаний за раз."""
    u = perf(path, {'campaigns': camps, 'dateFrom': a, 'dateTo': b, 'groupBy': 'DATE'})['UUID']
    for _ in range(100):
        time.sleep(3); s = perf('/api/client/statistics/' + u)
        if s.get('state') == 'OK': return perf('/api/client/statistics/report?UUID=' + u)
        if s.get('state') == 'ERROR': raise RuntimeError('отчёт рекламы: ' + str(s.get('error'))[:120])
    raise RuntimeError('отчёт рекламы не готов за 5 минут')
def details(c, days=14):
    """Реклама по размерам и по фразам. Фразы Ozon отдаёт только для кампаний «Вывод в топ»."""
    t = now().date(); a, b = (t - timedelta(days=days)).isoformat(), (t - timedelta(days=1)).isoformat()
    cs = c.execute("SELECT DISTINCT d.id, k.place FROM camp_day d JOIN camp k ON k.id=d.id WHERE d.day BETWEEN ? AND ? AND d.spend>0 AND k.type='SKU' AND k.pay='CPC'", (a, b)).fetchall()
    iso = lambda s: f'{s[6:]}-{s[3:5]}-{s[:2]}'; n = lambda x, k: num(x.get(k))
    for path, tab, ids in (('/api/client/statistics/json', 'ad_sku', [r['id'] for r in cs]), ('/api/client/statistics/phrases/json', 'ph_day', [r['id'] for r in cs if r['place'] == 'PLACEMENT_TOP_PROMOTION'])):
        for i in range(0, len(ids), 10):
            rep = report(path, ids[i:i + 10], a, b)
            for k, v in rep.items():
                R = v['report'].get('rows') or []
                # orders — заказы самого размера, models — других размеров той же карточки; вместе это заказы кампании
                if tab == 'ad_sku': rows = [(iso(x['date']), k, str(x['sku']), int(n(x, 'views')), int(n(x, 'clicks')), int(n(x, 'toCart')), n(x, 'moneySpent'), int(n(x, 'orders') + n(x, 'models')), n(x, 'ordersMoney') + n(x, 'modelsMoney')) for x in R]
                else: rows = [(iso(x['date']), k, str(x['sku']), x['search_phrase'], int(n(x, 'views')), int(n(x, 'clicks'))) for x in R]
                if not rows: continue
                c.execute(f'DELETE FROM {tab} WHERE camp=? AND day BETWEEN ? AND ?', (k, a, b))
                c.executemany(f"INSERT OR REPLACE INTO {tab} VALUES({','.join('?' * len(rows[0]))})", rows)
            c.commit()
def comp(c):
    """Конкурентная ставка Ozon по каждому размеру работающих кампаний."""
    g = {}
    for r in c.execute("SELECT b.camp, b.sku FROM bids b JOIN camp k ON k.id=b.camp WHERE k.state='RUNNING' AND k.pay='CPC'"): g.setdefault(r['camp'], []).append(r['sku'])
    for k, s in g.items():
        r = perf(f'/api/client/campaign/{k}/products/bids/competitive?skus=' + '&skus='.join(s))
        c.execute('DELETE FROM comp WHERE camp=?', (k,)); c.executemany('INSERT INTO comp VALUES(?,?,?)', [(k, str(x['sku']), num(x['bid']) / 1e6) for x in r.get('bids') or []])

def run(c, name, fn, *a):
    try:
        t = time.time(); fn(c, *a); put(c, 'ok:' + name, now().isoformat(timespec='seconds')); put(c, 'err:' + name, ''); c.commit()
        print(name, a, 'готово за', round(time.time() - t, 1), 'с', flush=True)
    except Exception as e:
        c.rollback(); put(c, 'err:' + name, str(e)[:200]); c.commit(); print(name, 'ОШИБКА', e, file=sys.stderr, flush=True)
def main():
    c = db.init(); slot = {}
    if not get(c, 'filled'):    # первый запуск: 57 дней, чтобы 4 недели было с чем сравнить
        run(c, 'bids', bids); run(c, 'stock', stock); run(c, 'ads', ads, 58); run(c, 'orders', orders, 58)
        if not any(get(c, 'err:' + n) for n in ('bids', 'stock', 'ads', 'orders')): put(c, 'filled', 1); c.commit()
    if not get(c, 'filled2'):   # разовая дозагрузка корзин и начислений
        run(c, 'bids', bids); run(c, 'carts', carts, 58); run(c, 'accr', accr, 57)
        if not get(c, 'err:carts') and not get(c, 'err:accr'): put(c, 'filled2', 1); c.commit()
    wait = {}
    while True:
        t = now(); h = t.strftime('%d%H')
        def due(n, key):   # одна отметка на один отрезок времени
            if slot.get(n) == key: return False
            slot[n] = key; return True
        if due('bids', h + str(t.minute // 30)): run(c, 'bids', bids)
        if t.minute >= 3 and due('hour', h):
            night = t.hour == 3; deep = night and t.weekday() == 6
            run(c, 'ads', ads, 14 if night else 2); run(c, 'carts', carts, 14 if night else 2); run(c, 'orders', orders, 60 if deep else 14 if night else 2)
            if night or t.hour == 11: run(c, 'accr', accr, 14 if night else 3)
        if t.hour in (8, 12, 16, 20) and due('stock', h): run(c, 'stock', stock); run(c, 'comp', comp)
        if time.time() > wait.get('det', 0) and get(c, 'det') != t.date().isoformat() and (t.hour >= 5 or not get(c, 'det')):
            run(c, 'details', details, 14 if get(c, 'det') else 30); wait['det'] = time.time() + 1800     # не вышло: повтор через полчаса
            if not get(c, 'err:details'):
                if not get(c, 'det'): run(c, 'comp', comp)
                put(c, 'det', t.date().isoformat()); c.commit()
        nd = next_day(c) if time.time() > wait.get('pos', 0) else None      # по одному дню за круг, чтобы не задерживать заказы и ставки
        if nd:
            run(c, 'positions', positions, *nd)
            if get(c, 'err:positions'): wait['pos'] = time.time() + 1800
        for n, jobs in (('main', (('orders', orders), ('ads', ads), ('carts', carts), ('bids', bids))), ('stock', (('stock', stock),))):
            if get(c, 'req:' + n):     # кнопка «обновить» на сайте
                for k, f in jobs: run(c, k, f)
                put(c, 'req:' + n, ''); c.commit()
        time.sleep(2)
if __name__ == '__main__': main()
