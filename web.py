"""Сайт панели: вход по логину и паролю + данные из базы. Ключей Ozon здесь нет."""
import hashlib, hmac, json, os, re, secrets, time
from collections import defaultdict
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import db
from db import MSK, now, get, put
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = lambda n: open(os.path.join(HERE, n), encoding='utf-8').read()
sha = lambda s: hashlib.sha256(s.encode()).hexdigest()
kdf = lambda p, s: hashlib.scrypt(p.encode(), salt=s, n=2**14, r=8, p=1)
def item(o): return (o.rsplit('_', 1)[0] if '_' in o else o).replace('_', ' ')
def size(o): return o.rsplit('_', 1)[1] if '_' in o else '—'

def period(c, p):
    """Показатели за период и за такой же период до него. Неполный сегодняшний день в 7/14/28 не входит."""
    t = now(); td = t.date()
    S = lambda a, b, cut='9': c.execute("SELECT total(price*qty) rev,total(qty) n,total(CASE WHEN status='cancelled' THEN qty END) can FROM orders WHERE day BETWEEN ? AND ? AND ts<=?", (a, b, cut)).fetchone()
    A = lambda a, b: c.execute('SELECT total(spend) s,total(orders) o,total(money) m FROM camp_day WHERE day BETWEEN ? AND ?', (a, b)).fetchone()
    if p == 't':
        ok = get(c, 'upto') or get(c, 'ok:orders')     # сравниваем до минуты последней загрузки, а не до «сейчас»
        if ok and ok[:10] == td.isoformat(): t = datetime.fromisoformat(ok)
        yd = td - timedelta(days=1); cut = (t - timedelta(days=1)).astimezone(db.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        n = t.hour // 2 + 1
        def bins(d, lim):
            b = [0] * n
            for r in c.execute('SELECT ts,qty FROM orders WHERE day=? AND ts<=?', (d.isoformat(), lim)):
                h = datetime.fromisoformat(r['ts'].replace('Z', '+00:00')).astimezone(MSK).hour // 2
                if h < n: b[h] += r['qty']
            return b
        def snaps(d, lim):     # расход внутри дня виден только из наших почасовых снимков
            r = c.execute('SELECT * FROM ad_snap WHERE day=? AND ts<=? ORDER BY ts', (d.isoformat(), lim)).fetchall(); b = [0] * n; last = 0
            for x in r:
                h = min(int(x['ts'][11:13]) // 2, n - 1); b[h] += max(0, x['spend'] - last); last = max(last, x['spend'])
            return b, (r[-1] if r else None), bool(r) and int(r[0]['ts'][11:13]) < 3
        a, b = td.isoformat(), yd.isoformat(); cb, ylast, full = snaps(yd, (t - timedelta(days=1)).isoformat(timespec='seconds')); ca, _, okA = snaps(td, '9')
        cur, prev, ac = S(a, a), S(b, b, cut), A(a, a); ap = ({'s': ylast['spend'], 'o': ylast['orders'], 'm': ylast['money']} if full else None)
        lab = [f'{2*i}–{2*i+2}' for i in range(n)]; full_l = [f'сегодня, {x} ч' for x in lab]
        o, s = [bins(td, '9'), bins(yd, cut)], [ca if okA else None, cb if full else None]
        rng = f'{td:%d.%m}, до {t:%H:%M}'
    else:
        n = int(p); d1 = td - timedelta(days=n); e = td - timedelta(days=1); p1 = d1 - timedelta(days=n); pe = d1 - timedelta(days=1); I = lambda d: d.isoformat()
        cur, prev, ac, ap = S(I(d1), I(e)), S(I(p1), I(pe)), A(I(d1), I(e)), A(I(p1), I(pe))
        od = dict(c.execute('SELECT day,sum(qty) FROM orders GROUP BY day').fetchall()); sd = dict(c.execute('SELECT day,sum(spend) FROM camp_day GROUP BY day').fetchall())
        L = lambda m, a: [m.get(I(a + timedelta(days=i)), 0) for i in range(n)]
        o, s = [L(od, d1), L(od, p1)], [L(sd, d1), L(sd, p1)]
        ds = [d1 + timedelta(days=i) for i in range(n)]; lab = [str(d.day) for d in ds]
        W = 'Понедельник Вторник Среда Четверг Пятница Суббота Воскресенье'.split(); full_l = [f'{W[d.weekday()]}, {d:%d.%m}' for d in ds]
        rng = f'{d1:%d.%m} – {e:%d.%m}'
    D = lambda r: dict(r) if r is not None else None
    return {'cur': D(cur), 'prev': D(prev), 'ad': D(ac), 'adPrev': D(ap), 'o': o, 's': s, 'lab': lab, 'full': full_l, 'range': rng, 'days': [] if p == 't' else [d.isoformat() for d in ds]}

def analysis(c):
    """Запас и решения. Всегда по 7 полным дням: за один день заказов слишком мало."""
    rules = rule_settings(c)
    wb = get(c, 'market') == 'wb'; td = now().date(); a, b = (td - timedelta(days=7)).isoformat(), (td - timedelta(days=1)).isoformat()
    sold = dict(c.execute('SELECT sku,sum(qty) FROM orders WHERE day BETWEEN ? AND ? GROUP BY sku', (a, b)).fetchall())
    prod = {r['sku']: dict(r) for r in c.execute('SELECT * FROM products')}
    dz = lambda q, s: None if not s else round(q / (s / 7))
    g = defaultdict(lambda: [0, 0, []])
    for k, p in prod.items():
        x = g[item(p['offer'])]; s = sold.get(k, 0); x[0] += p['stock']; x[1] += s; x[2].append((size(p['offer']), p['stock'], s))
    top = sorted(g.items(), key=lambda x: -x[1][1])[:8]
    rows = [{'name': n, 'days': dz(q, s), 'stock': q, 'perDay': round(s / 7, 1), 'out': sorted(z for z, zq, zs in L if zq == 0 and zs > 0)} for n, (q, s, L) in top if s]
    rows.sort(key=lambda r: r['days'])
    camps = []; st = {r['id']: r for r in c.execute('SELECT * FROM camp')}
    # Доля неотменённых денег по заказам возрастом 14–41 день: свежие заказы ещё не успели отмениться.
    ripe = {r['sku']: r for r in c.execute("SELECT sku,total(CASE WHEN status!='cancelled' THEN price*qty END) ok,total(price*qty) al,count(*) n FROM orders WHERE day BETWEEN ? AND ? GROUP BY sku", ((td - timedelta(days=41)).isoformat(), (td - timedelta(days=14)).isoformat()))}
    al_ = sum(r['al'] for r in ripe.values()); shop = sum(r['ok'] for r in ripe.values()) / al_ if al_ else 1
    in_c = defaultdict(list)
    for x in c.execute('SELECT * FROM bids'): in_c[x['camp']].append(x)
    def keep(cid):      # мало заказов по товарам кампании — берём среднее по магазину
        L = [ripe[x['sku']] for x in in_c[cid] if x['sku'] in ripe]
        return sum(r['ok'] for r in L) / sum(r['al'] for r in L) if sum(r['n'] for r in L) >= 30 else shop
    shares = defaultdict(lambda: shop, {k: keep(k) for k in st})
    stat = [dict(r) for r in c.execute('SELECT id,max(title) t,sum(spend) s,sum(orders) o,sum(money) m,sum(views) v,sum(clicks) cl,sum(carts) ca FROM camp_day WHERE day BETWEEN ? AND ? GROUP BY id HAVING s>0 ORDER BY s DESC', (a, b))]
    seen = {r['id'] for r in stat}
    stat += [dict(id=k, t=r['title'], s=0, o=0, m=0, v=0, cl=0, ca=0) for k, r in st.items() if r['state'] == 'RUNNING' and k not in seen]
    pay = lambda k: (st[k]['pay'] if k in st else None) or 'CPC'
    cpc = [r for r in stat if wb or pay(r['id']) == 'CPC']; tot = sum(r['m'] * shares[r['id']] for r in cpc); avg = sum(r['s'] for r in cpc) / tot if tot else 0
    pc = lambda v: f'{v*100:.1f}%'.replace('.', ','); rb = lambda v: f'{round(v):,} ₽'.replace(',', ' ')
    for r in stat:
        k = r['id']; info = st.get(k); auto = bool(info) and (info['strat'] or '').startswith('MAX')
        ss = [dict(sku=x['sku'], bid=x['bid'], offer=prod[x['sku']]['offer'], stock=prod[x['sku']]['stock']) for x in in_c[k] if x['sku'] in prod]
        q = sum(x['stock'] for x in ss); s = sum(sold.get(x['sku'], 0) for x in ss); days = dz(q, s)
        real = r['m'] * shares[k]; drr = r['s'] / real if real else None; run = info is not None and info['state'] == 'RUNNING'
        # на WB в карточке бывают размеры, которых не было в продаже: их закончившимися не считаем
        out = [size(x['offer']) for x in ss if x['stock'] == 0 and (not wb or x['sku'] in sold or x['sku'] in ripe)]; wk = info['weekly'] if info else 0
        # на «Максимум кликов» ставку назначает Ozon, у продавца в руках только бюджет
        step = rules['boost_step_pct']
        less, more = (('Уменьшить недельный бюджет', f'Прибавлять к недельному бюджету на {step}%') if auto else ('Понизить ставку', f'Поднимать ставку на {step}%'))
        now_ = f' Сейчас бюджет {rb(wk)} в неделю.' if auto and wk else ''
        if not run: dec, why = 'Выключена', 'Кампания сейчас не работает. Цифры за прошлые 7 дней.'
        elif not r['s']: dec, why = 'Без расхода', 'Кампания включена, но в статистике рекламы расхода за 7 дней нет.' + (' Списания за заказ смотрите в строке «За заказ» вверху экрана.' if pay(k) == 'CPO' else '')
        elif pay(k) == 'CPM' and not wb: dec, why = 'Держать', 'Баннер платит за показы и работает на узнаваемость. По ДРР его с кампаниями за клик не сравниваем.'
        elif ss and (q == 0 or (days is not None and days < rules['wait_stock_days'])): dec, why = 'Ждать товар', f'Товара осталось на {days or 0} дн. при текущих продажах. Сначала поставка, потом реклама.'
        elif drr is None or drr > rules['stop_mult'] * avg: dec, why = ('Остановить', 'Товар есть, а отдачи почти нет' + ('.' if drr is None else f': ДРР с отменами {pc(drr)} при среднем {pc(avg)}.')) if r['s'] >= rules['stop_spend_min'] else ('Держать', 'Потрачено слишком мало, чтобы делать вывод.')
        elif drr > rules['cut_mult'] * avg: dec, why = 'Срезать', f'ДРР с отменами {pc(drr)}, среднее {pc(avg)}. {less}.{now_}'
        elif drr < rules['boost_mult'] * avg and days and days >= rules['boost_stock_days']: dec, why = 'Усилить', f'ДРР с отменами {pc(drr)}, среднее {pc(avg)}, запаса на {days} дн. {more}.{now_}'
        else: dec, why = 'Держать', f'ДРР с отменами {pc(drr)}, среднее {pc(avg)}. Менять нечего.'
        if out and run: why += ' Закончились размеры: ' + ', '.join(sorted(out)) + '.'
        camps.append({'id': k, 'name': r['t'].replace('_', ' ').strip(), 'pay': pay(k), 'strat': info['strat'] if info else '', 'place': info['place'] if info else '', 'weekly': wk,
            'spend': r['s'], 'ord': r['o'], 'money': r['m'], 'real': real, 'lost': 1 - shares[k], 'views': r['v'], 'clicks': r['cl'], 'carts': r['ca'], 'days': days, 'dec': dec, 'why': why,
            'sizes': sorted([{'n': size(x['offer']), 'q': x['stock'], 'd': dz(x['stock'], sold.get(x['sku'], 0)), 'bid': None if auto else x['bid']} for x in ss], key=lambda z: z['n'])})
    al = []; r100 = lambda v: f'{round(v):,}'.replace(',', ' ')
    pr = {r['day']: r for r in c.execute('SELECT day,sum(price*qty)/sum(qty) p,sum(payout)/sum(CASE WHEN payout>0 THEN qty END) w FROM orders WHERE day>=? GROUP BY day', (a,))}
    ks = sorted(k for k in pr if k <= b)
    if len(ks) >= 4:
        x, y = pr[ks[-1]], [pr[k] for k in ks[:3]]; P0, W0 = sum(z['p'] for z in y) / 3, sum(z['w'] or 0 for z in y) / 3   # выплата известна только у доставленных
        if abs(x['p'] / P0 - 1) > .15: al.append(('Средняя цена', f"Была {r100(P0)} ₽, вчера {r100(x['p'])} ₽." + (f" За доставленный заказ после комиссии: {r100(W0)} → {r100(x['w'])} ₽" if x['w'] and W0 else ''), 'Проверить'))
    ad = [(k['name'], k['why'], k['dec']) for want in ('Остановить', 'Срезать', 'Ждать товар', 'Усилить') for k in camps if k['dec'] == want]
    for r in rows:
        if r['days'] < 10: al.append((r['name'], f"Запаса на {r['days']} дн., продаётся {round(r['perDay'])} шт. в день", 'Отгрузить'))
        elif r['out']: al.append((r['name'], 'Закончились размеры: ' + ', '.join(r['out']), 'Отгрузить'))
    stop = [x for x in ad if x[2] == 'Остановить']
    return {'rows': rows, 'camps': camps, 'alerts': (al[:1] + stop[:2] + al[1:])[:5], 'adAlerts': ad[:5], 'lost': 1 - shop, 'shares': shares}

RULE_DEFAULTS = {'stop_mult': 2.5, 'stop_spend_min': 1500, 'cut_mult': 1.4, 'boost_mult': .75,
                 'boost_stock_days': 20, 'wait_stock_days': 7, 'boost_step_pct': 20}
RULE_BOUNDS = {'stop_mult': (1, 10), 'stop_spend_min': (0, 10000000), 'cut_mult': (1, 10),
               'boost_mult': (0, 1), 'boost_stock_days': (0, 365), 'wait_stock_days': (0, 365),
               'boost_step_pct': (1, 100)}

def rule_settings(c):
    result = {}
    for key, default in RULE_DEFAULTS.items():
        try: value = float(get(c, 'rule:' + key, default))
        except (TypeError, ValueError): value = default
        lo, hi = RULE_BOUNDS[key]
        result[key] = max(lo, min(hi, value))
        if key in ('stop_spend_min', 'boost_stock_days', 'wait_stock_days', 'boost_step_pct'):
            result[key] = int(result[key])
    return result

def save_rule_settings(c, form):
    values = {}
    for key, (lo, hi) in RULE_BOUNDS.items():
        raw = form.get(key, '')
        try: value = float(raw)
        except (TypeError, ValueError): raise ValueError('Некорректное значение: ' + key)
        if not lo <= value <= hi: raise ValueError('Значение вне допустимого диапазона: ' + key)
        if key in ('stop_spend_min', 'boost_stock_days', 'wait_stock_days', 'boost_step_pct') and not value.is_integer():
            raise ValueError('Нужно целое число: ' + key)
        values[key] = int(value) if value.is_integer() else value
    if values['stop_mult'] <= values['cut_mult']:
        raise ValueError('Порог остановки должен быть выше порога снижения')
    for key, value in values.items(): put(c, 'rule:' + key, value)
    c.commit()
    return values

def split(c, p, shares):
    """Расход по типам оплаты и продажи рекламы за вычетом обычных отмен."""
    td = now().date(); n = 0 if p == 't' else int(p); a, b = ((td, td) if not n else (td - timedelta(days=n), td - timedelta(days=1))); ar = (a.isoformat(), b.isoformat())
    pay = {r['id']: r['pay'] for r in c.execute('SELECT id,pay FROM camp')}; by = defaultdict(float); real = 0
    for r in c.execute('SELECT id,sum(spend) s,sum(money) m FROM camp_day WHERE day BETWEEN ? AND ? GROUP BY id', ar): by[pay.get(r['id']) or 'CPC'] += r['s']; real += r['m'] * shares[r['id']]
    # 41 — клики, 130 — баннеры, они уже посчитаны выше; остальное продвижение видно только в начислениях
    x = c.execute('SELECT total(-amount) v,count(DISTINCT day) d FROM accr WHERE type IN (3,4,19,23,33,49,54,87) AND day BETWEEN ? AND ?', ar).fetchone()
    return {'CPC': by['CPC'], 'CPM': by['CPM'], 'CPO': x['v'] + by['CPO'], 'known': bool(n), 'real': real}

def jumps(c):
    """Резкие скачки дневного расхода кампании: два дня после против двух дней до."""
    end = (now().date() - timedelta(days=1)).isoformat(); g = defaultdict(dict)
    for r in c.execute('SELECT id,day,spend FROM camp_day WHERE day<=?', (end,)): g[r['id']][r['day']] = r['spend']
    ti = {r['id']: r for r in c.execute('SELECT * FROM camp')}
    wb = get(c, 'market') == 'wb'; what = 'ставка' if wb else 'бюджет'; same = 'ставку не меняли' if wb else 'бюджет не меняли'
    log_kinds = "'bid','bidr'" if wb else "'budget','daily'"
    bud = {(r['camp'], r['ts'][:10]): r for r in c.execute(f"SELECT * FROM log WHERE kind IN ({log_kinds}) ORDER BY ts")}
    start = (get(c, 'start') or '9') if wb else '2026-12-25'      # с этого дня бюджеты проверяем каждые 30 минут, раньше можем только предполагать
    rb = lambda v: f'{round(float(v)):,} ₽'.replace(',', ' '); out = []
    for k, m in g.items():
        sh = lambda d, i: (datetime.fromisoformat(d) + timedelta(days=i)).date().isoformat(); hit = {}
        for d in m:
            if sh(d, -2) < min(m): continue
            b = (m.get(sh(d, -1), 0) + m.get(sh(d, -2), 0)) / 2; L = [m.get(sh(d, i), 0) for i in (0, 1) if sh(d, i) <= end]; a = sum(L) / len(L)
            if abs(a - b) >= 700 and (not b or not a or max(a / b, b / a) >= 1.25): hit[d] = (abs(a - b), b, a)
        for d, (w, b, a) in hit.items():
            if any(hit.get(sh(d, i), (0,))[0] > w for i in (-1, 1)): continue     # соседние дни — тот же скачок
            x = next((bud[k, q] for q in (d, sh(d, -1)) if (k, q) in bud), None)
            i = ti.get(k); u = (i['upd'] or '') if i else ''
            if x: why = f"{what} {rb(x['old'])} → {rb(x['new'])}"
            elif u and u[:10] < sh(d, -1): why = 'кампанию в этот день не правили'      # последняя правка была раньше скачка
            elif i and i['state'] != 'RUNNING' and a < b / 2: why = 'вероятно, кампанию выключали' if wb and d < start else 'кампанию выключили'
            elif d >= start: why = same
            else: why = 'вероятно, меняли бюджет или ставку' if wb or i and i['strat'] == 'TARGET_BIDS' else 'вероятно, меняли бюджет'
            out.append({'day': d, 'id': k, 'name': (ti[k]['title'] if k in ti else k).replace('_', ' ').strip(), 'a': b, 'b': a, 'why': why})
    return sorted(out, key=lambda r: (r['day'], abs(r['b'] - r['a'])), reverse=True)

def journal(c):
    """Записи журнала. Короткие паузы около полуночи помечаем, чтобы страница могла их спрятать."""
    rows = c.execute('SELECT rowid,* FROM log ORDER BY ts DESC,rowid DESC LIMIT 1000').fetchall(); night, last = set(), {}
    for r in reversed(rows):
        if r['kind'] != 'state': continue
        t = datetime.fromisoformat(r['ts']); p = last.get(r['camp'])
        if p and r['new'] == 'RUNNING' and p[1]['old'] == 'RUNNING' and p[0].hour in (23, 0) and t - p[0] <= timedelta(minutes=70): night |= {r['rowid'], p[1]['rowid']}
        last[r['camp']] = (t, r)
    ti = {r['id']: r['title'] for r in c.execute('SELECT id,title FROM camp')}; of = {r['sku']: r['offer'] for r in c.execute('SELECT sku,offer FROM products')}
    cnt = defaultdict(lambda: defaultdict(int))      # артикул кампании: тот, чьих размеров в ней больше
    for b in c.execute('SELECT camp,sku FROM bids'):
        if b['sku'] in of: cnt[b['camp']][item(of[b['sku']])] += 1
    nice = lambda v: v.replace('_', ' ').strip()
    def one(r):
        name = nice(ti.get(r['camp'], r['camp'])) if r['camp'] else ''; g = cnt.get(r['camp'])
        art = max(g, key=g.get) if g else name or item(of.get(r['sku'], r['sku']))
        return {'ts': r['ts'], 'kind': r['kind'], 'art': nice(art), 'camp': name, 'cid': r['camp'], 'sku': r['sku'], 'size': size(of.get(r['sku'], '')) if r['sku'] else '', 'old': r['old'], 'new': r['new'], 'night': r['rowid'] in night}
    return [one(r) for r in rows]

def camp_page(c, cid, p):
    """Всё по одной кампании: настройки, дни, размеры, запросы с позициями, изменения."""
    i = c.execute('SELECT * FROM camp WHERE id=?', (cid,)).fetchone()
    if not i: return None
    td = now().date(); n = 7 if p == 't' else int(p); sh = lambda k: (td - timedelta(days=k)).isoformat()   # за сегодня подробностей у Ozon ещё нет
    a, b, a0, b0 = sh(n), sh(1), sh(2 * n), sh(n + 1); days = [sh(k) for k in range(n, 0, -1)]
    F = ('spend', 'views', 'clicks', 'carts', 'orders', 'money'); zero = dict.fromkeys(F, 0)
    dd = {r['day']: {k: r[k] or 0 for k in F} for r in c.execute('SELECT * FROM camp_day WHERE id=? AND day BETWEEN ? AND ?', (cid, a0, b))}
    tot = lambda x, y: {k: sum(v[k] for d, v in dd.items() if x <= d <= y) for k in F}
    bid = dict(c.execute('SELECT sku,bid FROM bids WHERE camp=?', (cid,)).fetchall()); cb = dict(c.execute('SELECT sku,bid FROM comp WHERE camp=?', (cid,)).fetchall())
    ad = {r['sku']: r for r in c.execute('SELECT sku,sum(spend) spend,sum(views) views,sum(clicks) clicks,sum(carts) carts,sum(orders) orders,sum(money) money FROM ad_sku WHERE camp=? AND day BETWEEN ? AND ? GROUP BY sku', (cid, a, b))}
    skus = sorted(bid.keys() | ad.keys()); M = ','.join('?' * len(skus)); pr = {r['sku']: r for r in c.execute(f'SELECT * FROM products WHERE sku IN ({M})', skus)}
    sold = dict(c.execute(f'SELECT sku,sum(qty) FROM orders WHERE sku IN ({M}) AND day BETWEEN ? AND ? GROUP BY sku', (*skus, sh(7), b)).fetchall()); nm = lambda s: size(pr[s]['offer']) if s in pr else s
    auto = (i['strat'] or '').startswith(('MAX', 'TOP_MAX'))
    new = lambda: {'w': [0, 0], 'p': [0, 0], 'seen': 0, 'ord': 0, 'av': 0, 'ac': 0}
    def add(x, r, k):      # среднюю позицию взвешиваем числом людей, которые видели товар
        w = max(r['seen'], 1); x['w'][k] += w; x['p'][k] += w * r['pos']
        if k == 0: x['seen'] += r['seen']; x['ord'] += r['orders']
    Q, S, D, srch = defaultdict(new), defaultdict(new), defaultdict(new), defaultdict(dict); Z = defaultdict(new)
    for r in c.execute(f'SELECT * FROM q_day WHERE sku IN ({M}) AND day BETWEEN ? AND ?', (*skus, a0, b)):
        k = 0 if r['day'] >= a else 1; add(Q[r['q']], r, k); add(S[r['q'], r['sku']], r, k); add(Z[r['sku']], r, k)
        if k == 0: add(D[r['q'], r['day']], r, 0); srch[r['q']][r['day']] = max(srch[r['q']].get(r['day'], 0), r['searched'])
    for r in c.execute('SELECT sku,q,sum(views) v,sum(clicks) c FROM ph_day WHERE camp=? AND day BETWEEN ? AND ? GROUP BY sku,q', (cid, a, b)):
        for x in (Q[r['q']], S[r['q'], r['sku']]): x['av'] += r['v']; x['ac'] += r['c']
    ps = lambda x, k: round(x['p'][k] / x['w'][k], 1) if x['w'][k] else None
    o = lambda x: {'pos': ps(x, 0), 'was': ps(x, 1), 'seen': x['seen'], 'ord': x['ord'], 'av': x['av'], 'ac': x['ac']}
    top = sorted((q for q in Q if Q[q]['seen'] or Q[q]['av']), key=lambda q: -(Q[q]['seen'] + Q[q]['av']))[:60]
    qs = [{'q': q, **o(Q[q]), 'srch': round(sum(srch[q].values()) / len(srch[q])) if srch[q] else None, 'd': [ps(D[q, d], 0) if (q, d) in D else None for d in days],
        'sz': sorted([{'n': nm(s), **o(S[q, s])} for s in skus if (q, s) in S and (S[q, s]['seen'] or S[q, s]['av'])], key=lambda z: z['n'])} for q in top]
    szs = sorted([{'n': nm(s), 'stock': pr[s]['stock'] if s in pr else None, 'days': round(pr[s]['stock'] / (sold[s] / 7)) if s in pr and sold.get(s) else None, 'price': pr[s]['price'] if s in pr else None,
        'bid': None if auto else bid.get(s), 'comp': cb.get(s), 'on': s in bid, 'pos': ps(Z[s], 0), 'was': ps(Z[s], 1), **({k: ad[s][k] or 0 for k in F} if s in ad else zero)} for s in skus], key=lambda z: z['n'])
    jr = [r for r in journal(c) if r['cid'] == cid or (r['kind'] == 'price' and r['sku'] in skus)]
    have = [r[0] for r in c.execute("SELECT substr(k,5) FROM meta WHERE k LIKE 'pos:%'")]
    bal = c.execute('SELECT v FROM wbud WHERE camp=?', (cid,)).fetchone(); rates = [dict(r) for r in c.execute('SELECT nm,f,r FROM wbid WHERE camp=?', (cid,))]
    return {'bal': bal and bal[0], 'rates': rates, 'id': cid, 'p': p, 'n': n, 'name': i['title'].replace('_', ' ').strip(), 'pay': i['pay'], 'strat': i['strat'], 'place': i['place'], 'state': i['state'], 'weekly': i['weekly'], 'daily': i['daily'], 'upd': i['upd'],
        'days': days, 'cur': tot(a, b), 'prev': tot(a0, b0), 'rows': [dd.get(d, zero) for d in days], 'old': [dd.get(sh(k), zero)['spend'] for k in range(2 * n, n, -1)],
        'sizes': szs, 'q': qs, 'log': jr, 'posDays': sum(a <= d <= b for d in have), 'posPrev': sum(a0 <= d <= b0 for d in have), 'phr': i['place'] == 'PLACEMENT_TOP_PROMOTION'}

class H(BaseHTTPRequestHandler):
    server_version = 'panel'; sys_version = ''
    def log_message(self, *a): pass       # адреса с кодом настройки в журнал не пишем
    def out(self, code, body='', typ='text/html; charset=utf-8', head=()):
        b = body.encode(); self.send_response(code)
        for k, v in (('Content-Type', typ), ('Content-Length', len(b)), ('Cache-Control', 'no-store'), ('X-Frame-Options', 'DENY'), ('X-Content-Type-Options', 'nosniff'), ('Referrer-Policy', 'no-referrer'), ('X-Robots-Tag', 'noindex'), *head): self.send_header(k, str(v))
        self.end_headers(); self.wfile.write(b)
    def go(self, to, head=()): self.out(303, '', head=[('Location', to), *head])
    def js(self, o, code=200): self.out(code, json.dumps(o, ensure_ascii=False), 'application/json; charset=utf-8')
    def sid(self):
        m = re.search(r'(?:^|; )sid=([\w-]+)', self.headers.get('Cookie', '')); return sha(m[1]) if m else None
    def user(self, c):
        s = self.sid(); r = s and c.execute('SELECT login FROM sessions WHERE h=? AND exp>?', (s, now().isoformat())).fetchone(); return r and r[0]
    def form(self, title, act, btn, msg='', new=False):
        esc = lambda s: s.replace('&', '&amp;').replace('<', '&lt;').replace('"', '&quot;')
        return PAGE('login.html').replace('%TITLE%', title).replace('%ACT%', esc(act)).replace('%BTN%', btn).replace('%MSG%', msg).replace('%AC%', 'new-password' if new else 'current-password')
    def token_ok(self, c, t):
        v = get(c, 'setup'); return bool(v and t) and hmac.compare_digest(v.split('|')[0], sha(t)) and v.split('|')[1] > now().isoformat()
    def do_HEAD(self): self.out(200)
    def do_GET(self): self.safe(self._get)
    def do_POST(self): self.safe(self._post)
    def safe(self, f):
        c = db.connect()
        try: f(c, urlparse(self.path))
        except BrokenPipeError: pass
        except Exception as e:
            print('ошибка', type(e).__name__, e, flush=True); self.js({'error': 'server'}, 500)
        finally: c.close()
    def _get(self, c, u):
        q = {k: v[0] for k, v in parse_qs(u.query).items()}; me = self.user(c)
        if u.path == '/login': return self.go('/') if me else self.out(200, self.form('Вход в панель', '/login', 'Войти'))
        if u.path == '/setup':
            if not self.token_ok(c, q.get('t', '')): return self.out(403, self.form('Ссылка больше не действует', '/login', 'Войти', 'Если логин уже создан, просто войдите.'))
            return self.out(200, self.form('Придумайте логин и пароль', '/setup?t=' + q['t'], 'Сохранить и войти', 'Пароль: не короче 10 символов.', True))
        if not me: return self.js({'error': 'auth'}, 401) if u.path.startswith('/api/') else self.go('/login')
        if u.path in ('/api/data', '/api/camp') and q.get('m') == 'wb':      # вход проверен по общей базе, данные берём из базы WB
            w = db.connect(db.WB)
            try: return self.data(w, u, q)
            finally: w.close()
        if u.path == '/': return self.out(200, PAGE('app.html'))
        return self.data(c, u, q)
    def data(self, c, u, q):
        if u.path == '/api/data':
            p = q.get('p', '7')
            if p not in ('t', '7', '14', '28'): return self.js({'error': 'period'}, 400)
            m = {r['k']: r['v'] for r in c.execute("SELECT * FROM meta WHERE k LIKE 'ok:%' OR k LIKE 'err:%' OR k LIKE 'req:%' OR k='filled'")}
            an = analysis(c); sh = an.pop('shares')
            return self.js({**period(c, p), **an, 'rules': rule_settings(c), 'split': split(c, p, sh), 'log': journal(c), 'jumps': jumps(c), 'meta': m})
        if u.path == '/api/camp':
            p = q.get('p', '7')
            if p not in ('t', '7', '14', '28'): return self.js({'error': 'period'}, 400)
            r = camp_page(c, q.get('id', ''), p); return self.js(r) if r else self.js({'error': 'not found'}, 404)
        self.js({'error': 'not found'}, 404)
    def _post(self, c, u):
        n = int(self.headers.get('Content-Length') or 0)
        if n > 4000: return self.out(413)
        f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}; q = {k: v[0] for k, v in parse_qs(u.query).items()}
        def enter(login):
            t = secrets.token_urlsafe(32); c.execute('INSERT INTO sessions VALUES(?,?,?)', (sha(t), login, (now() + timedelta(days=60)).isoformat())); c.commit()
            self.go('/', [('Set-Cookie', f'sid={t}; Path=/; Max-Age={60*86400}; HttpOnly; Secure; SameSite=Lax')])
        login, pw = f.get('login', '').strip().lower(), f.get('password', '')
        if u.path == '/login':
            r = c.execute('SELECT * FROM users WHERE login=?', (login,)).fetchone(); ok = hmac.compare_digest(kdf(pw, r['salt'] if r else b'x' * 16), r['hash'] if r else b'0' * 64)
            if r and ok: return enter(login)
            return self.out(401, self.form('Вход в панель', '/login', 'Войти', 'Логин или пароль не подходят.'))
        if u.path == '/setup':
            if not self.token_ok(c, q.get('t', '')): return self.go('/login')
            if not login or len(pw) < 10: return self.out(400, self.form('Придумайте логин и пароль', '/setup?t=' + q['t'], 'Сохранить и войти', 'Нужен логин и пароль не короче 10 символов.', True))
            s = secrets.token_bytes(16); c.execute('INSERT OR REPLACE INTO users VALUES(?,?,?)', (login, s, kdf(pw, s))); c.execute("DELETE FROM meta WHERE k='setup'")
            return enter(login)
        if not self.user(c) or self.headers.get('X-Panel') != '1': return self.js({'error': 'auth'}, 401)
        if u.path == '/api/rules':
            if q.get('m') == 'wb': c.close(); c = db.connect(db.WB)
            try: return self.js({'rules': save_rule_settings(c, f)})
            except ValueError as e: return self.js({'error': str(e)}, 400)
        if u.path == '/api/logout': c.execute('DELETE FROM sessions WHERE h=?', (self.sid(),)); c.commit(); return self.js({'ok': 1})
        if u.path == '/api/refresh':
            if q.get('m') == 'wb': c.close(); c = db.connect(db.WB)
            w = 'stock' if q.get('w') == 'stock' else 'main'; last = float(get(c, 'last:' + w, 0))
            if time.time() - last > 60: put(c, 'req:' + w, '1'); put(c, 'last:' + w, time.time()); c.commit()   # не чаще раза в минуту
            return self.js({'ok': 1})
        self.js({'error': 'not found'}, 404)
if __name__ == '__main__':
    db.init().close(); db.init(db.WB).close(); ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('PORT', 8080))), H).serve_forever()
