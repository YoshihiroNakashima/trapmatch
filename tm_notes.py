# -*- coding: utf-8 -*-
"""野帳（カメラの設置と回収の記録。Excel のブック）を読み、動画の日時と照らす。

野帳は 1 行が 1 回の訪問で、1 枚目のシートの見出しの名前で列を探す。
  Date（訪問日）、Time（時刻）、Season（6 桁の数字。調査の回の名前）、Station（数字）、Type（N など）、
  State、InstallationSD、RetrievalSD、InstallationCM、RetrievalCM、Remarks
ある Season の Station の動画は、その Season の訪問で回収した SD カードに入っていたもので、
その SD カードを入れたのは、同じ Station の一つ前の訪問（設置）。Season の名前は調査の初日の日付なので、
回収の日とは数日ずれる。設置の日時は、回収より前の、同じ Station の最後の訪問の日時とする。

.xlsx は zip に入った XML なので、標準ライブラリだけで読む（ブックは開くだけで、書き換えない）。
"""
import os
import re
import threading
import zipfile
from datetime import date, datetime, time, timedelta
from xml.etree import ElementTree as ET

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
PKG_REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'

# 見出しの名前（英数字だけを小文字にして比べる）-> この中での名前
COLUMNS = {
    'date': 'date', 'time': 'time', 'season': 'season', 'station': 'station', 'type': 'type', 'state': 'state',
    'installationsd': 'isd', 'retrievalsd': 'rsd', 'installationcm': 'icm', 'retrievalcm': 'rcm',
    'remarks': 'remarks',
}
NEEDED = ('date', 'season', 'station')
TOLERANCE = 3600        # 野帳の時刻と動画の日時が、この秒数より近ければ「合っている」とする（1 時間）


class NotesError(ValueError):
    """野帳を読めなかった（利用者に知らせる文を持つ）。"""


# ---------------------------------------------------------------- .xlsx を読む
def _col_index(ref):
    """セルの番地（'AB12'）から、列の番号（0 始まり）。"""
    n = 0
    for ch in ref:
        if 'A' <= ch <= 'Z':
            n = n * 26 + ord(ch) - 64
        elif 'a' <= ch <= 'z':
            n = n * 26 + ord(ch) - 96
        else:
            break
    return n - 1


def _shared_strings(z):
    try:
        f = z.open('xl/sharedStrings.xml')
    except KeyError:
        return []
    out = []
    with f:
        for _ev, el in ET.iterparse(f):
            if el.tag == NS + 'si':
                # ふりがな（rPh）は文字列に含めない
                parts = []
                for child in el:
                    if child.tag == NS + 't':
                        parts.append(child.text or '')
                    elif child.tag == NS + 'r':
                        parts.extend(t.text or '' for t in child.findall(NS + 't'))
                out.append(''.join(parts))
                el.clear()
    return out


def _first_sheet(z):
    """1 枚目のシートの、zip の中での名前と、日付の数え方（1904 年始まりか）。"""
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    pr = wb.find(NS + 'workbookPr')
    date1904 = pr is not None and pr.get('date1904') in ('1', 'true')
    sheets = wb.find(NS + 'sheets')
    first = sheets[0] if sheets is not None and len(sheets) else None
    if first is None:
        raise NotesError('ブックにシートがありません')
    rid = first.get(REL + 'id')
    target = None
    try:
        rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        for r in rels.findall(PKG_REL + 'Relationship'):
            if r.get('Id') == rid:
                target = r.get('Target')
    except KeyError:
        pass
    if not target:
        target = 'worksheets/sheet1.xml'
    name = target.lstrip('/') if target.startswith('/') else 'xl/' + target
    return name, date1904, first.get('name') or ''


def read_xlsx(path):
    """ブックの 1 枚目のシートを読む。(行のリスト, 1904 年始まりか, シートの名前)。

    行は、セルの値のリスト（文字列か数値か None）。日付や時刻は、Excel の中の数値のまま返す。
    """
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as e:
        raise NotesError('野帳を開けませんでした（%s）: %s' % (getattr(e, 'strerror', None) or e, path))
    with z:
        try:
            sheet, date1904, title = _first_sheet(z)
            strings = _shared_strings(z)
            rows = []
            with z.open(sheet) as f:
                for _ev, el in ET.iterparse(f):
                    if el.tag != NS + 'row':
                        continue
                    row = []
                    for c in el.findall(NS + 'c'):
                        i = _col_index(c.get('r') or '')
                        if i < 0:
                            i = len(row)
                        t = c.get('t')
                        v = c.find(NS + 'v')
                        val = None
                        if t == 'inlineStr':
                            node = c.find(NS + 'is')
                            val = ''.join(x.text or '' for x in node.iter(NS + 't')) if node is not None else None
                        elif v is not None and v.text is not None:
                            if t == 's':
                                k = int(v.text)
                                val = strings[k] if 0 <= k < len(strings) else ''
                            elif t in ('str', 'e', 'd'):
                                val = v.text
                            elif t == 'b':
                                val = v.text == '1'
                            else:
                                try:
                                    val = float(v.text)
                                except ValueError:
                                    val = v.text
                        if val is not None:
                            if i >= len(row):
                                row.extend([None] * (i + 1 - len(row)))
                            row[i] = val
                    rows.append(row)
                    el.clear()
        except (KeyError, ET.ParseError, ValueError) as e:
            raise NotesError('野帳の中身を読めませんでした（%s）: %s' % (e, path))
    return rows, date1904, title


def _serial_to_datetime(v, date1904):
    base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    return base + timedelta(days=float(v))


_RE_DATE = re.compile(r'^\s*(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})')
_RE_TIME = re.compile(r'(\d{1,2})\s*[:：時]\s*(\d{1,2})(?:\s*[:：分]\s*(\d{1,2}))?')


def cell_date(v, date1904=False):
    """Date の列の値から日付。読めなければ None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if not 1 <= v < 2958466:
            return None
        return (_serial_to_datetime(v, date1904) + timedelta(seconds=0.5)).date()
    m = _RE_DATE.match(str(v))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def cell_time(v):
    """Time の列の値から時刻。読めなければ None。Excel の時刻は 1 日を 1 とする小数。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        sec = int(round((float(v) % 1.0) * 86400))
        if sec >= 86400:
            sec = 86399
        return time(sec // 3600, sec % 3600 // 60, sec % 60)
    m = _RE_TIME.search(str(v))
    if not m:
        return None
    try:
        return time(int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    except ValueError:
        return None


def _digits(v, width=0):
    """数字だけの値を文字列にする（513.0 -> '513'）。数字でなければ ''。"""
    if isinstance(v, bool) or v is None:
        return ''
    if isinstance(v, (int, float)):
        if float(v) != int(v):
            return ''
        s = str(int(v))
    else:
        s = str(v).strip()
        if not s.isdigit():
            return ''
    return s.zfill(width) if width else s


def _station_number(v):
    """Station の値から番号。数字、または数字で終わる文字列（'BSN0734'、'_045'）。読めなければ None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v) if float(v) == int(v) else None
    m = re.search(r'(\d+)\s*$', str(v))
    return int(m.group(1)) if m else None


def _plain(v):
    """SD カードやカメラの番号などを、比べられる文字列にする（365.0 -> '365'）。空欄は ''。"""
    if v is None or isinstance(v, bool):
        return ''
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v) == int(v) else str(v)
    return str(v).strip()


def parse_visits(rows, date1904=False):
    """シートの行から、訪問のリストと、読み取りの様子を返す。

    訪問: {'row': 表の行番号, 'date', 'time', 'when'（日付と時刻。時刻がなければ None）, 'season': '240128',
           'station': 734, 'type': 'N', 'state', 'isd', 'rsd', 'icm', 'rcm', 'remarks'}
    """
    if not rows:
        raise NotesError('野帳のシートが空です')
    header = rows[0]
    cols = {}
    for i, h in enumerate(header):
        name = COLUMNS.get(re.sub(r'[^a-z0-9]', '', str(h or '').lower()))
        if name and name not in cols:
            cols[name] = i
    missing = [n for n in NEEDED if n not in cols]
    if missing:
        raise NotesError('野帳の 1 行目に、%s の見出しがありません（見出し: %s）' % (
            '、'.join({'date': 'Date', 'season': 'Season', 'station': 'Station'}[n] for n in missing),
            '、'.join(str(h) for h in header if h)))

    def cell(row, name):
        i = cols.get(name, -1)
        return row[i] if 0 <= i < len(row) else None

    visits = []
    info = {'rows': 0, 'no_date': 0, 'no_time': 0, 'no_station': 0, 'no_season': 0,
            'columns': sorted(cols), 'has_type': 'type' in cols, 'has_time': 'time' in cols}
    for n, row in enumerate(rows[1:], 2):
        if not any(v not in (None, '') for v in row):
            continue
        info['rows'] += 1
        d = cell_date(cell(row, 'date'), date1904)
        t = cell_time(cell(row, 'time'))
        season = _digits(cell(row, 'season'), 6)
        station = _station_number(cell(row, 'station'))
        if d is None:
            info['no_date'] += 1
        elif t is None:
            info['no_time'] += 1
        if station is None:
            info['no_station'] += 1
        if not season:
            info['no_season'] += 1
        if d is None or station is None or not season:
            continue
        visits.append({
            'row': n, 'date': d, 'time': t, 'when': datetime.combine(d, t) if t is not None else None,
            'season': season, 'station': station, 'type': _plain(cell(row, 'type')).upper(),
            'state': _plain(cell(row, 'state')), 'isd': _plain(cell(row, 'isd')), 'rsd': _plain(cell(row, 'rsd')),
            'icm': _plain(cell(row, 'icm')), 'rcm': _plain(cell(row, 'rcm')),
            'remarks': _plain(cell(row, 'remarks')),
        })
    info['visits'] = len(visits)
    return visits, info


_CACHE = {}
_CACHE_LOCK = threading.Lock()


def resolve_path(path):
    """設定に書かれた野帳の場所から、実際のブックを決める。フォルダなら、その中の .xlsx を探す。"""
    path = os.path.expanduser((path or '').strip().strip('"'))
    if not path:
        raise NotesError('野帳の場所が設定されていません。「保存場所と設定」で、野帳（Excel のブック）の場所を入れてください。')
    if os.path.isdir(path):
        books = sorted(f for f in os.listdir(path)
                       if f.lower().endswith(('.xlsx', '.xlsm')) and not f.startswith('~$'))
        if not books:
            raise NotesError('野帳のフォルダに、Excel のブック（.xlsx）がありません: %s' % path)
        named = [f for f in books if '野帳' in f]
        if len(named) == 1:
            return os.path.join(path, named[0])
        if len(books) == 1:
            return os.path.join(path, books[0])
        raise NotesError('野帳のフォルダにブックがいくつもあり、どれを読むか決められません（%s）。'
                         '「保存場所と設定」で、ブックの名前まで入れてください。' % '、'.join(books[:6]))
    if not os.path.isfile(path):
        # 「…\\14_最新のカメラデータ.xlsx」のように書かれていて、実際は同じ名前のフォルダがあるとき
        stem = os.path.splitext(path)[0]
        if os.path.isdir(stem):
            return resolve_path(stem)
        raise NotesError('野帳が見つかりません: %s' % path)
    return path


def load(path):
    """野帳を読む。{'path', 'sheet', 'visits', 'info'}。同じファイル（大きさと更新日時が同じ）は、読み直さない。"""
    real = resolve_path(path)
    try:
        st = os.stat(real)
    except OSError as e:
        raise NotesError('野帳を読めませんでした（%s）: %s' % (e.strerror or e, real))
    key = (real, st.st_size, int(st.st_mtime))
    with _CACHE_LOCK:
        hit = _CACHE.get('notes')
        if hit and hit[0] == key:
            return hit[1]
    rows, date1904, title = read_xlsx(real)
    visits, info = parse_visits(rows, date1904)
    notes = {'path': real, 'sheet': title, 'visits': visits, 'info': info,
             'mtime': datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M')}
    with _CACHE_LOCK:
        _CACHE['notes'] = (key, notes)
    return notes


# ---------------------------------------------------------------- 設置と回収の日時
def season_code(season):
    """Season の名前（'N240128'、'N240128_07'）から、(Type の文字, 6 桁の数字)。数字がなければ ('', '')。"""
    m = re.match(r'\s*([A-Za-z]*)(\d{6})', season or '')
    return (m.group(1).upper(), m.group(2)) if m else ('', '')


def station_number(station):
    """Station の名前（'BSN0734'）から番号（734）。数字で終わっていなければ None。"""
    return _station_number(station)


def _order(v):
    # 時刻のない訪問は、その日の正午として並べる
    return (v['when'] or datetime.combine(v['date'], time(12, 0)), v['row'])


def windows(visits, note_type, season_digits):
    """ある Season について、Station の番号ごとの設置と回収の訪問を求める。

    {Station の番号: {'retrieval': 回収の訪問, 'install': 設置の訪問か None, 'sd': 'match' / 'mismatch' / '',
                     'more': 同じ Season の、ほかの訪問の数}}
    回収は、その Season の（Type が合う）訪問のうち最初のもの。設置は、それより前の、同じ Station の最後の訪問。
    'sd' は、回収した SD カードの番号と、設置のときに入れた SD カードの番号が同じかどうか（両方に記録があるとき）。
    note_type が空のときは、Type を問わない。
    """
    note_type = (note_type or '').upper()
    chains = {}
    for v in visits:
        if note_type and v['type'] != note_type:
            continue
        chains.setdefault(v['station'], []).append(v)
    out = {}
    for station, chain in chains.items():
        chain.sort(key=_order)
        mine = [i for i, v in enumerate(chain) if v['season'] == season_digits]
        if not mine:
            continue
        i = mine[0]
        ret = chain[i]
        ins = chain[i - 1] if i > 0 else None
        sd = ''
        if ins is not None and ret['rsd'] and ins['isd']:
            sd = 'match' if ret['rsd'] == ins['isd'] else 'mismatch'
        out[station] = {'retrieval': ret, 'install': ins, 'sd': sd, 'more': len(mine) - 1}
    return out


def visit_brief(v):
    """訪問を、画面に出す形にする。"""
    if v is None:
        return None
    return {'row': v['row'], 'date': v['date'].strftime('%Y/%m/%d'),
            'time': v['time'].strftime('%H:%M') if v['time'] is not None else '',
            'text': v['when'].strftime('%Y/%m/%d %H:%M') if v['when'] is not None else v['date'].strftime('%Y/%m/%d'),
            'season': v['season'], 'state': v['state'], 'isd': v['isd'], 'rsd': v['rsd'], 'remarks': v['remarks']}


# ---------------------------------------------------------------- 動画の日時と照らす
def segments(items):
    """カメラの日時が戻るところで、動画の並びを区切る。

    items は、ファイル名の順の [{'base': カメラの日時（datetime）, ...}]（base が None のものは入れない）。
    カメラの時計は、途中で止まって初期値に戻らないかぎり進み続けるので、一つ前の動画より日時が前になったところを
    区切りとする。区切りの中では、時計のずれ（補正）は同じと考える。
    """
    out = []
    for x in items:
        if out and x['base'] >= out[-1][-1]['base']:
            out[-1].append(x)
        else:
            out.append([x])
    return out


def _epoch(dt):
    """カメラの時計の初期値らしい日時なら、その始まり（その年の 1 月 1 日 0 時）。そうでなければ None。

    時計を合わせていないカメラは、電源を入れたときに初期値（2017/01/01 00:00 など）から数え始める。
    """
    if dt.month == 1 and dt.day == 1:
        return datetime(dt.year, 1, 1)
    return None


def analyse(seq, win, tol=TOLERANCE):
    """1 つの Station の動画の並び（ファイル名の順）を、野帳の設置と回収の日時に照らす。

    seq: [{'id', 'stem', 'base': カメラの日時（DateTime。datetime か None）,
           'cur': いまの DateTimeCorrected（これから入る値を含む。datetime か None）}]
    win: windows() の 1 つ分（なければ None）
    戻り値: {'status': 'ok' / 'check' / 'nonote', 'issues': [文], 'proposals': [提案], 'n', 'n_base', ...}

    いまの値が次のすべてを満たせば 'ok'（すでに手で直してある値を、野帳からのおおよその値で上書きしないため、
    いまの値が野帳と矛盾しないかぎり、提案はしない）。
      - 最初の動画が、設置の日時から tol 秒以内
      - すべての動画が、設置から回収までのあいだ（前後に tol 秒の余裕）
      - ファイル名の順に、日時が戻らない
      - 値のない動画（NA、空欄）がない
    提案は、カメラの日時（base）が戻るところで区切った区間ごとに、「カメラの日時 A を、正しい日時 T に合わせる」の形。
      'asis'  : カメラの時計が合っている（補正 0）
      'epoch' : 最初の区間。時計が初期値（1 月 1 日 0 時）から始まっているので、その 0 時を設置の日時に合わせる
      'first' : 最初の区間。最初の動画を、設置の日時に合わせる（おおよそ）
      'last'  : 最後の区間（時計が途中で戻ったあと）。最後の動画を、回収の日時に合わせる（おおよそ）
    """
    res = {'n': len(seq), 'status': 'nonote', 'issues': [], 'proposals': [], 'n_back': 0, 'n_out': 0, 'n_empty': 0}
    items = [x for x in seq if x.get('base') is not None]
    res['n_base'] = len(items)
    cur = [x for x in seq if x.get('cur') is not None]
    res['first'] = cur[0] if cur else None
    res['last'] = cur[-1] if cur else None
    if win is None or win.get('retrieval') is None:
        res['issues'].append('野帳に、この Season の訪問の記録がありません')
        return res
    ret, ins = win['retrieval'], win.get('install')
    if ins is None:
        res['issues'].append('野帳に、設置の訪問（この回収より前の訪問）の記録がありません')
    if win.get('sd') == 'mismatch':
        res['issues'].append('回収した SD カード（%s）が、一つ前の訪問で入れた SD カード（%s）と違います'
                             % (ret['rsd'], ins['isd']))
    if win.get('more'):
        res['issues'].append('この Season に、訪問の記録が %d 回あります（最初の訪問を回収としました）' % (win['more'] + 1))

    # 設置から回収までの範囲。時刻の記録がない訪問は、その日のうちならよいとする
    lo = hi = None
    if ins is not None:
        lo = (ins['when'] if ins['when'] is not None else datetime.combine(ins['date'], time(0, 0))) - timedelta(seconds=tol)
    hi = (ret['when'] if ret['when'] is not None else datetime.combine(ret['date'], time(23, 59, 59))) + timedelta(seconds=tol)
    bad = []
    if ins is not None and cur:
        d = cur[0]['cur']
        if ins['when'] is not None:
            if abs((d - ins['when']).total_seconds()) >= tol:
                bad.append('最初の動画が、設置の日時と合いません')
        elif d.date() != ins['date']:
            bad.append('最初の動画が、設置の日と合いません')
    n_out = sum(1 for x in cur if (lo is not None and x['cur'] < lo) or x['cur'] > hi)
    n_back = sum(1 for a, b in zip(cur, cur[1:]) if b['cur'] < a['cur'])
    n_empty = len(seq) - len(cur)
    res.update({'n_out': n_out, 'n_back': n_back, 'n_empty': n_empty})
    if n_out:
        bad.append('設置から回収までの範囲の外に、動画が %d 本あります' % n_out)
    if n_back:
        bad.append('一つ前の動画より日時が前の動画が %d 本あります' % n_back)
    if n_empty:
        bad.append('DateTimeCorrected の値がない動画が %d 本あります' % n_empty)
    res['issues'] = bad + res['issues']
    if not bad:
        res['status'] = 'ok' if ins is not None else 'nonote'
        return res
    res['status'] = 'check'
    if not items:
        return res

    def proposal(k, seg, offset, how, anchor_base, anchor_true):
        sec = int(offset.total_seconds())
        change = sum(1 for x in seg if x.get('cur') is None or x['cur'] != x['base'] + offset)
        p = {'seg': k, 'first_id': seg[0]['id'], 'last_id': seg[-1]['id'], 'first_stem': seg[0]['stem'],
             'last_stem': seg[-1]['stem'], 'n': len(seg), 'offset': sec, 'how': how, 'n_change': change,
             'anchor_base': anchor_base, 'anchor_true': anchor_true, 'warn': '',
             'from': seg[0]['base'] + offset, 'to': seg[-1]['base'] + offset}
        if (lo is not None and p['from'] < lo) or p['to'] > hi:
            p['warn'] = '補正しても、設置から回収までの範囲に収まりません'
        # 確かな提案: カメラの時計が合っている、または初期値から始まっていて、補正後も範囲に収まる
        p['sure'] = how in ('asis', 'epoch') and not p['warn']
        return p

    segs = segments(items)
    res['n_seg'] = len(segs)
    for k, seg in enumerate(segs):
        a, b = seg[0]['base'], seg[-1]['base']
        inside = (lo is None or a >= lo) and b <= hi
        if k == 0 and ins is not None:
            if ins['when'] is not None:
                if abs((a - ins['when']).total_seconds()) < tol:
                    res['proposals'].append(proposal(k, seg, timedelta(0), 'asis', a, a))
                elif _epoch(a) is not None:
                    e = _epoch(a)
                    res['proposals'].append(proposal(k, seg, ins['when'] - e, 'epoch', e, ins['when']))
                else:
                    res['proposals'].append(proposal(k, seg, ins['when'] - a, 'first', a, ins['when']))
            elif a.date() == ins['date']:
                res['proposals'].append(proposal(k, seg, timedelta(0), 'asis', a, a))
        elif inside and ins is not None:
            res['proposals'].append(proposal(k, seg, timedelta(0), 'asis', a, a))
        elif k == len(segs) - 1 and k > 0 and ret['when'] is not None:
            res['proposals'].append(proposal(k, seg, ret['when'] - b, 'last', b, ret['when']))
    return res
