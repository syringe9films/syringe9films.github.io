# -*- coding: utf-8 -*-
"""Обложки фильмов из Википедии -> posters/<id>.jpg, список -> posters/index.json.

Список фильмов берётся прямо из базы (а если она недоступна — из films.json),
поэтому новый фильм получает обложку при ближайшем запуске.

Как ищется обложка
  1. Статьи-кандидаты в русской Википедии: по точному названию и поиском.
  2. Каждого кандидата бот сверяет с его карточкой в Викиданных: это должен быть
     фильм (у него есть режиссёр; не человек, не альбом, не студия, не сериал),
     год выхода не дальше чем на год от года в базе, и совпадает режиссёр
     или название. Если режиссёр в карточке другой, нужно точное совпадение названия;
     если совпали не все слова названия (например, номер части), год должен совпасть точно.
  3. Если в русской Википедии ничего не подошло, бот ищет фильм прямо в Викиданных:
     по названию и по фильмам режиссёра. Картинку берёт из русской статьи,
     а если её нет — из английской.
  Лучше оставить фильм без обложки, чем показать чужую.

Ручная правка: posters/overrides.json
  {"<id фильма>": "Точное название статьи в русской Википедии"}
  {"<id фильма>": "en:Exact English Wikipedia title"}  — если статьи на русском нет
  {"<id фильма>": "skip"}  — не показывать обложку у этого фильма
"""
import hashlib, io, json, os, re, sys, time, urllib.parse, urllib.request

UA = 'Syringe9FilmsPosters/3.0 (https://syringe9films.github.io; github-actions)'
OUT = 'posters'
W = 342
PAUSE = 0.2
MATCHER = 5          # при смене правил сверки все старые обложки проверяются заново
DB = 'https://qpgnsnlfhuttghejoery.supabase.co'
KEY = 'sb_publishable_B7Y0znt949hmxjuEDgwj0w_mEkYg4r8'
RU, EN, WD = 'ru.wikipedia.org', 'en.wikipedia.org', 'www.wikidata.org'


# ---------- сеть ----------

def get(url, binary=False, tries=3, headers=None, data=None):
    h = {'User-Agent': UA}
    if headers: h.update(headers)
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=40) as r:
                raw = r.read()
            return raw if binary else json.loads(raw.decode('utf-8'))
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))

def api(host, **params):
    params.update(format='json', formatversion='2')
    time.sleep(PAUSE)
    return get('https://%s/w/api.php' % host, data=urllib.parse.urlencode(params).encode('utf-8'))


# ---------- сравнение названий и имён ----------

ROMAN = {'1': 'i', '2': 'ii', '3': 'iii', '4': 'iv', '5': 'v', '6': 'vi', '7': 'vii', '8': 'viii', '9': 'ix'}

def norm(s):
    s = (s or '').lower().replace('ё', 'е')
    s = re.sub(r'\(.*?\)', ' ', s)
    return re.sub(r'[^0-9a-zа-я]+', ' ', s).strip()

def words(s):
    return [ROMAN.get(w, w) for w in norm(s).split()]

def same_word(a, b):
    """Одно и то же слово, допуская разные окончания у длинных слов («семь» ≠ «семья»)."""
    if a == b: return True
    if len(a) < 5 or len(b) < 5: return False
    n = max(4, min(len(a), len(b)) - 2)
    return a[:n] == b[:n]

def title_level(title, names):
    """4 — название совпало, 3 — все слова названия есть, 1 — есть половина слов, 0 — нет."""
    fw = words(title)
    if not fw: return 0
    best = 0
    for n in names:
        cw = words(n)
        if not cw: continue
        if len(cw) == len(fw) and all(same_word(a, b) for a, b in zip(fw, cw)):
            return 4
        found = sum(1 for a in fw if any(same_word(a, b) for b in cw))
        if found == len(fw): best = max(best, 3)
        elif len(fw) >= 2 and found * 2 >= len(fw): best = max(best, 1)
    return best

def db_directors(film):
    return [d.strip() for d in re.split(r'[,;]|\sи\s', film.get('director') or '') if d.strip()]


# ---------- Викиданные ----------

ENT = {}
NONFILM = {'Q5', 'Q482994', 'Q4176708', 'Q134556', 'Q24856', 'Q5398426', 'Q63952888', 'Q1259759',
           'Q21191270', 'Q7725634', 'Q571', 'Q8261', 'Q7889', 'Q4830453', 'Q1762059', 'Q21198342',
           'Q1667921', 'Q117467246', 'Q15416', 'Q47461344'}
FILMISH = {'Q11424', 'Q24869', 'Q202866', 'Q29168811', 'Q20650540', 'Q506240', 'Q17517379', 'Q226730'}

def entities(qids):
    need = [q for q in dict.fromkeys(qids) if q and q not in ENT]
    for i in range(0, len(need), 25):
        r = api(WD, action='wbgetentities', ids='|'.join(need[i:i + 25]),
                props='claims|labels|aliases|sitelinks', languages='ru|en', sitefilter='ruwiki|enwiki')
        for q, e in (r.get('entities') or {}).items():
            ENT[q] = e if 'missing' not in e else {}
    return {q: ENT.get(q) or {} for q in qids if q}

def claim_ids(e, p):
    out = []
    for c in (e.get('claims') or {}).get(p, []):
        v = ((c.get('mainsnak') or {}).get('datavalue') or {}).get('value')
        if isinstance(v, dict) and v.get('id'): out.append(v['id'])
    return out

def claim_years(e):
    out = []
    for c in (e.get('claims') or {}).get('P577', []):
        v = ((c.get('mainsnak') or {}).get('datavalue') or {}).get('value')
        m = re.match(r'[+-](\d{4})', (v or {}).get('time', '')) if isinstance(v, dict) else None
        if m: out.append(int(m.group(1)))
    return out

def names(e, lang):
    out = []
    lab = ((e.get('labels') or {}).get(lang) or {}).get('value')
    if lab: out.append(lab)
    out += [a.get('value') for a in (e.get('aliases') or {}).get(lang, []) if a.get('value')]
    return out

def sitelink(e, site):
    return ((e.get('sitelinks') or {}).get(site) or {}).get('title')

def director_match(film, e):
    """True — режиссёр совпал, False — в карточке другой режиссёр, None — сравнить не с чем."""
    ds = db_directors(film)
    dq = claim_ids(e, 'P57')
    if not ds or not dq: return None
    labs = []
    for q in dq:
        labs += names(entities([q]).get(q) or {}, 'ru')
    if not labs: return None
    for d in ds:
        dt = [w for w in norm(d).split() if len(w) >= 3]
        if not dt: continue
        for lab in labs:
            lt = [w for w in norm(lab).split() if len(w) >= 3]
            common = sum(1 for a in dt if any(same_word(a, b) for b in lt))
            if any(same_word(dt[-1], b) for b in lt) or common >= 2:
                return True
    return False

def verdict(film, e, extra=()):
    """(подходит ли, баллы, пояснение) для карточки фильма в Викиданных."""
    if not e: return False, 0, 'нет карточки'
    p31 = set(claim_ids(e, 'P31'))
    if p31 & NONFILM: return False, 0, 'не фильм (%s)' % ','.join(sorted(p31 & NONFILM))
    if not claim_ids(e, 'P57') and not (p31 & FILMISH): return False, 0, 'не фильм (нет режиссёра)'
    y = str(film.get('year') or '').strip()
    y = int(y) if y.isdigit() else None
    ys = claim_years(e)
    yd = min(abs(v - y) for v in ys) if (y and ys) else None
    if yd is not None and yd > 1: return False, 0, 'другой год (%s)' % min(ys)
    tl = title_level(film['title'], list(extra) + names(e, 'ru') + names(e, 'en'))
    dm = director_match(film, e)
    why = 'название %d, режиссёр %s, год %s' % (tl, {True: 'да', False: 'нет', None: '?'}[dm],
                                               '?' if yd is None else ('точно' if yd == 0 else '±1'))
    if dm is True:
        # не все слова названия совпали (например, номер части) — тогда год должен совпасть точно
        ok = yd == 0 or (tl >= 3 and (yd is None or yd <= 1))
    elif dm is None:
        ok = tl >= 3 and (yd is not None or tl == 4 or not y)
    else:
        ok = tl == 4 and (yd is not None or not y)
    score = tl * 2 + (3 if dm else 0) + (2 if yd == 0 else 1 if yd == 1 else 0)
    return ok, score, why


# ---------- страницы и картинки ----------

def qids_by_titles(host, titles):
    """{исходное название: (qid, итоговое название)} — с учётом перенаправлений."""
    out = {}
    titles = [t for t in dict.fromkeys(titles) if t]
    for i in range(0, len(titles), 40):
        chunk = titles[i:i + 40]
        r = api(host, action='query', titles='|'.join(chunk), redirects='1', prop='pageprops', ppprop='wikibase_item')
        q = r.get('query') or {}
        moved = {}
        for x in (q.get('normalized') or []) + (q.get('redirects') or []):
            moved[x['from']] = x['to']
        final = {p['title']: ((p.get('pageprops') or {}).get('wikibase_item'), p['title'])
                 for p in q.get('pages', []) if not p.get('missing') and 'pageid' in p}
        for t in chunk:
            cur = t
            for _ in range(3):
                if cur in moved: cur = moved[cur]
            if cur in final: out[t] = final[cur]
    return out

def ru_search(q):
    r = api(RU, action='query', list='search', srsearch=q.strip(), srlimit='6', srnamespace='0')
    return [x['title'] for x in (r.get('query') or {}).get('search', [])]

def page_image(host, title):
    r = api(host, action='query', titles=title, redirects='1', prop='pageimages',
            piprop='thumbnail|original', pithumbsize='500', pilicense='any')
    ps = [p for p in (r.get('query') or {}).get('pages', []) if not p.get('missing') and 'pageid' in p]
    if not ps: return None, []
    th, og = ps[0].get('thumbnail') or {}, ps[0].get('original') or {}
    return ps[0]['title'], [u for u in (th.get('source'), og.get('source')) if u]

def wd_search(text, limit=10):
    if not text.strip(): return []
    r = api(WD, action='wbsearchentities', search=text, language='ru', uselang='ru', type='item', limit=str(limit))
    return [x['id'] for x in r.get('search', [])]

def films_of(director):
    people = wd_search(director, 5)
    sur = director.split()[-1] if director.split() else ''
    if not people and len(sur) >= 4:
        people = wd_search(sur, 8)
    people = [q for q, e in entities(people).items() if 'Q5' in claim_ids(e, 'P31')][:3]
    out = []
    for h in people:
        r = api(WD, action='query', list='search', srsearch='haswbstatement:P57=%s' % h, srlimit='100', srnamespace='0')
        out += [x['title'] for x in (r.get('query') or {}).get('search', [])]
    return out

def pick(film, cands):
    """cands: [(qid, [названия страниц])] -> (лучшая карточка, qid, пояснение) или (None, None, отказы)."""
    ents = entities([q for q, _ in cands])
    for e in ents.values():                      # режиссёров одним запросом
        entities(claim_ids(e, 'P57'))
    best, notes = None, []
    for q, extra in cands:
        ok, sc, why = verdict(film, ents.get(q) or {}, extra)
        label = (extra[0] if extra else None) or (names(ents.get(q) or {}, 'ru') or names(ents.get(q) or {}, 'en') or [q])[0]
        notes.append('%s%s: %s' % ('+' if ok else '-', label, why))
        if ok and (not best or sc > best[0]):
            best = (sc, q, label)
    if best:
        return ents[best[1]], best[1], best[2]
    return None, None, notes

def find(film):
    t, y = film['title'], str(film.get('year') or '')
    ds = db_directors(film)
    sn = ds[0].split()[-1] if ds and ds[0].split() else ''
    roman_t = ' '.join(ROMAN.get(w, w) for w in t.split())
    titles = [t, t + ' (фильм)'] + (['%s (фильм, %s)' % (t, y)] if y else [])
    seen = {}
    def add(ts):
        for k, (q, final) in qids_by_titles(RU, ts).items():
            if q and q not in seen: seen[q] = [final]
    add(titles)
    e, q, label = pick(film, list(seen.items()))
    if e and title_level(t, [label]) == 4:
        return e, q, label
    for query in ['%s %s %s' % (t, y, sn), '%s %s фильм' % (t, y), '%s %s %s' % (roman_t, y, sn), '%s фильм' % t]:
        add(ru_search(query))
        e, q, label = pick(film, list(seen.items()))
        if e: return e, q, label
    # в русской Википедии нет — ищем в Викиданных по названию и по фильмам режиссёра
    more = wd_search(t, 10)
    for d in ds[:2]:
        more += films_of(d)
    cands = list(seen.items()) + [(x, []) for x in dict.fromkeys(more) if x not in seen]
    e, q, label = pick(film, cands)
    if e: return e, q, label
    return None, None, label     # label здесь — список отказов для журнала

def image_tries(e, ru_title=None):
    out = []
    for host, site, pre, first in ((RU, 'ruwiki', 'ru:', ru_title), (EN, 'enwiki', 'en:', None)):
        title = first or sitelink(e, site)
        if not title: continue
        final, urls = page_image(host, title)
        out += [(u, pre + final) for u in urls]
    return out


# ---------- сохранение ----------

def save_jpeg(raw, path):
    from PIL import Image
    im = Image.open(io.BytesIO(raw)).convert('RGB')
    if im.width < 120 or im.height < im.width:     # не постер: слишком мелко или альбомная картинка
        raise ValueError('картинка не похожа на постер (%dx%d)' % (im.width, im.height))
    if im.width > W:
        im = im.resize((W, round(im.height * W / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=82, optimize=True, progressive=True)
    data = buf.getvalue()
    open(path, 'wb').write(data)
    return im.width, im.height, hashlib.sha1(data).hexdigest()[:8]

def drop(fid, index):
    try: os.remove(os.path.join(OUT, fid + '.jpg'))
    except OSError: pass
    index.pop(fid, None)

def download(f, index, tries):
    fid, old = f['id'], index.get(f['id'])
    if old and os.path.exists(os.path.join(OUT, fid + '.jpg')) and old.get('src') in [s for _, s in tries]:
        old['m'] = MATCHER
        return True
    last = None
    for u, s in tries:
        try:
            w, h, hsh = save_jpeg(get(u, binary=True), os.path.join(OUT, fid + '.jpg'))
            index[fid] = {'w': w, 'h': h, 'src': s, 'h8': hsh, 'm': MATCHER}
            print('%s %-40s ← %s' % ('ЗАМЕНЕНА' if old else 'ок      ', f['title'], s))
            return True
        except Exception as e:
            last = e
    return last or 'у статьи нет картинки'

def fetch_override(f, index, ov):
    host, title = (EN, ov[3:]) if ov.startswith('en:') else (RU, ov)
    final, urls = page_image(host, title)
    if not final:
        print('ПРАВКА НЕ НАЙДЕНА %-32s → «%s»' % (f['title'], ov)); return False
    pre = 'en:' if host == EN else 'ru:'
    tries = [(u, pre + final) for u in urls]
    if host == RU:                      # у русской статьи нет картинки — берём из английской
        q = (qids_by_titles(RU, [final]).get(final) or (None,))[0]
        et = sitelink(entities([q])[q], 'enwiki') if q else None
        if et:
            en_final, en_urls = page_image(EN, et)
            tries += [(u, 'en:' + en_final) for u in en_urls]
    r = download(f, index, tries)
    if r is True:
        index[f['id']]['ov'] = ov
        return True
    print('без картинки %-34s → %s (%s)' % (f['title'], ov, r))
    return f['id'] in index

def fetch_one(f, index):
    fid = f['id']
    e, q, info = find(f)
    if not e:
        if fid in index:
            print('УБРАНА (не подтвердилась) %-26s было %s' % (f['title'], index[fid].get('src')))
            drop(fid, index)
        else:
            print('не найдена  %s (%s)' % (f['title'], f.get('year') or '—'))
        for n in (info or [])[:8]:
            print('      ' + n)
        return False
    ru_title = sitelink(e, 'ruwiki')
    tries = image_tries(e, ru_title)
    r = download(f, index, tries)
    if r is True: return True
    print('без картинки %-34s → %s (%s)' % (f['title'], info, r))
    if fid in index:
        print('      старая обложка %s снята: статья другая' % index[fid].get('src'))
        drop(fid, index)
    return 'retry' if tries else False


# ---------- проверка старых обложек ----------

def recheck(films, index, overrides):
    """Сверяет уже скачанные обложки с новыми правилами. Подтверждённые остаются без
    скачивания, неподтверждённые возвращаются списком — их ищем заново."""
    olds = [f for f in films if f['id'] in index and (index[f['id']].get('m') or 0) < MATCHER
            and not overrides.get(f['id']) and os.path.exists(os.path.join(OUT, f['id'] + '.jpg'))]
    if not olds: return set()
    by_host = {RU: [], EN: []}
    for f in olds:
        src = index[f['id']].get('src') or ''
        if ':' in src:
            by_host[EN if src.startswith('en:') else RU].append(src.split(':', 1)[1])
    qmap = {RU: qids_by_titles(RU, by_host[RU]), EN: qids_by_titles(EN, by_host[EN])}
    allq = [v[0] for m in qmap.values() for v in m.values() if v[0]]
    ents = entities(allq)
    entities([d for e in ents.values() for d in claim_ids(e, 'P57')])
    bad = set()
    for f in olds:
        src = index[f['id']].get('src') or ''
        host = EN if src.startswith('en:') else RU
        q, final = qmap[host].get(src.split(':', 1)[-1], (None, None))
        e = ENT.get(q) or {}
        extra = [final] + ([sitelink(e, 'ruwiki')] if sitelink(e, 'ruwiki') else [])
        ok, sc, why = verdict(f, e, extra)
        if ok:
            index[f['id']]['m'] = MATCHER
        else:
            bad.add(f['id'])
            print('НЕ ПОДТВЕРДИЛАСЬ %-34s %s — %s' % (f['title'], src, why))
    print('старых обложек проверено: %d, под вопросом: %d' % (len(olds), len(bad)))
    return bad


def load_films():
    try:
        rows = get(DB + '/rest/v1/films?select=id,title,year,director&order=created_at.asc',
                   headers={'apikey': KEY, 'Authorization': 'Bearer ' + KEY})
        if isinstance(rows, list) and rows:
            print('список из базы: %d фильмов' % len(rows))
            return rows
    except Exception as e:
        print('база недоступна (%s), беру films.json' % e)
    return json.load(open('films.json', encoding='utf-8'))

def main():
    films = load_films()
    os.makedirs(OUT, exist_ok=True)
    idx_path = os.path.join(OUT, 'index.json')
    index = json.load(open(idx_path, encoding='utf-8')) if os.path.exists(idx_path) else {}
    ov_path = os.path.join(OUT, 'overrides.json')
    overrides = json.load(open(ov_path, encoding='utf-8')) if os.path.exists(ov_path) else {}
    ids = {f['id'] for f in films}
    if index.get('_m') != MATCHER:
        index['_tried'] = {}
        index['_m'] = MATCHER
    for fid in list(index):
        if not fid.startswith('_') and fid not in ids:
            drop(fid, index)
    try:
        recheck(films, index, overrides)
    except Exception as e:
        print('проверка старых обложек не удалась: %s' % e)
    work = 0
    for f in films:
        fid, ov, old = f['id'], overrides.get(f['id']), index.get(f['id'])
        if ov == 'skip':
            if old: drop(fid, index)
            continue
        have = old and os.path.exists(os.path.join(OUT, fid + '.jpg'))
        if ov:
            want = ov if ov.startswith('en:') else 'ru:' + ov
            if have and (old.get('ov') == ov or old.get('src') == want):
                old['m'], old['ov'] = MATCHER, ov
                continue
        elif have and (old.get('m') or 0) >= MATCHER:
            continue
        # без обложки пробуем не чаще раза в сутки, чтобы не дёргать Википедию каждые полчаса
        tried = (index.get('_tried') or {}).get(fid, 0)
        if not old and not ov and time.time() - tried < 86400:
            continue
        work += 1
        try:
            ok = fetch_override(f, index, ov) if ov else fetch_one(f, index)
        except Exception as e:
            print('ОШИБКА %-40s %s' % (f['title'], e)); ok = False
        if ok is not True and fid not in index:
            if ok is False:
                index.setdefault('_tried', {})[fid] = int(time.time())
        elif fid in (index.get('_tried') or {}):
            del index['_tried'][fid]
    if '_tried' in index:
        index['_tried'] = {k: v for k, v in index['_tried'].items() if k in ids}
    json.dump(index, open(idx_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=0, sort_keys=True)
    have = len([k for k in index if not k.startswith('_')])
    print('\nпроверено: %d, с обложкой: %d из %d' % (work, have, len(films)))

if __name__ == '__main__':
    main()
