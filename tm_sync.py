# -*- coding: utf-8 -*-
"""TrapMatch: 同期の実行。判断どおりに、HDD、NAS、CSV をそろえる。

- 「残す」と判断した動画: ない保存場所へコピーする。
- 「削除する」と判断した動画: 退避先（HDD の DeleteBackup フォルダ）へ、Season からの階層を保ったまま移し、
  元のフォルダからは消す。
- CSV: 現存する動画の行を足し、「削除する」と判断した動画の行の DeleteFlag を TRUE にする（tm_core.csv_apply）。
  どの保存場所にも動画がない行（CSV にしかない行）も、「削除する」と判断したものは DeleteFlag を TRUE にする
  （削除した動画の記録にする）。ほかの判断のものは、そのまま残す（DeleteFlag も変えない）。
- CSV の保存場所の列: 動画がどの保存場所にあるか（HDD はボリューム名、NAS はドライブ文字）を、
  走査をやり直した結果から書く（write_places）。

守ること:
- コピーは上書きしない。一時的な名前で書き、大きさを確かめてから本来の名前にする。更新日時は元のままにする。
- 元のファイルを消すのは、退避先に同じ内容（SHA-256 が同じ）があることを確かめたあとだけ。
- 実行の直前に、ファイルが走査のときと同じ大きさでそこにあるかを確かめ、違えば何もせずに知らせる。
- 「参照のみ」の保存場所には、書き込みも削除もしない。
- すべての操作を、操作の記録（logs/operations.jsonl）と、実行ごとの一覧（CSV）に残す。
"""
import csv
import hashlib
import json
import os
import re
import shutil
import stat
from datetime import datetime

import tm_core
import tm_csv

CHUNK = 1 << 20
PART = '.trapmatch-part'       # コピーの途中のファイルに付ける名前
MARGIN = 64 << 20              # 空き容量の余裕


WHY_DELETE = '削除すると判断'


class Cancelled(Exception):
    """利用者が中止した。"""


def fmt_bytes(n):
    if n is None:
        return '不明'
    for unit, size in (('GB', 1 << 30), ('MB', 1 << 20), ('KB', 1 << 10)):
        if n >= size:
            return '%.1f %s' % (n / float(size), unit)
    return '%d バイト' % n


# ---------------------------------------------------------------- 退避先

def list_volumes():
    """つながっているドライブの {ボリューム名: 直下のパス}。

    試験用に、環境変数 TRAPMATCH_VOLUMES（「名前=パス」を | で区切る）があればそれを使う。
    """
    env = os.environ.get('TRAPMATCH_VOLUMES')
    out = {}
    if env is not None:
        for part in env.split('|'):
            name, _, path = part.partition('=')
            if name.strip() and path:
                out[name.strip()] = path
        return out
    if os.name == 'nt':
        import ctypes
        k32 = ctypes.windll.kernel32
        old = k32.SetErrorMode(1)       # 空のカードリーダーなどで、確認の窓を出さない
        try:
            mask = k32.GetLogicalDrives()
            for i in range(26):
                if not (mask >> i) & 1:
                    continue
                root = '%s:\\' % chr(65 + i)
                if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) not in (2, 3):   # 取り外しできるドライブと固定ドライブだけ
                    continue
                buf = ctypes.create_unicode_buffer(261)
                if k32.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0) \
                        and buf.value.strip():
                    out.setdefault(buf.value.strip(), root)
        finally:
            k32.SetErrorMode(old)
        return out
    for base in ('/Volumes', '/media', '/run/media', '/mnt'):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for n in names:
            p = os.path.join(base, n)
            if base in ('/media', '/run/media'):       # /media/<利用者>/<名前>
                try:
                    for m in os.listdir(p):
                        if os.path.isdir(os.path.join(p, m)):
                            out.setdefault(m, os.path.join(p, m))
                except OSError:
                    pass
            if os.path.isdir(p):
                out.setdefault(n, p)
    return out


def find_volume(label):
    want = (label or '').strip().casefold()
    if not want:
        return None
    for name, root in list_volumes().items():
        if name.casefold() == want and os.path.isdir(root):
            return root
    return None


def backup_location(settings):
    """退避先のフォルダ。(パス, None) か (None, 理由)。フォルダそのものは、まだなくてもよい。"""
    vol = (settings.get('backup_volume') or '').strip()
    folder = (settings.get('backup_folder') or '').strip()
    if not vol or not folder:
        return None, '退避先（HDD のボリューム名とフォルダ名）が設定されていません。'
    if os.path.isabs(vol) or re.match(r'^[A-Za-z]:', vol) or vol.startswith('\\\\'):
        base = vol if not re.match(r'^[A-Za-z]:$', vol) else vol + '\\'
        if not os.path.isdir(base):
            return None, '退避先の場所「%s」が見つかりません。接続を確かめてください。' % base
    else:
        base = find_volume(vol)
        if base is None:
            return None, 'ボリューム名「%s」の HDD が見つかりません。接続を確かめてください。' % vol
    return os.path.join(base, folder), None


# ---------------------------------------------------------------- 保存場所の名前（CSV に書く値）

def _under(path, base):
    p = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(base)).rstrip('\\/')
    return p == b or p.startswith(b + os.sep) or (os.altsep is not None and p.startswith(b + os.altsep))


def place_label(root):
    """フォルダがあるドライブを、CSV に書く名前にする。分からなければ ''。

    - 外付けや内蔵のドライブ（HDD）: ボリューム名（エクスプローラーでドライブ名の前に出る名前）
    - ネットワークドライブ（NAS）: ドライブ文字（Y:\\PRM_N なら Y）
    - ドライブ文字のない共有フォルダ: \\\\サーバー\\共有名
    試験用に、環境変数 TRAPMATCH_VOLUMES があれば、その「名前=パス」の対応を使う。
    """
    if os.environ.get('TRAPMATCH_VOLUMES') is not None:
        best = ('', '')
        for name, base in list_volumes().items():
            if _under(root, base) and len(base) > len(best[1]):
                best = (name, base)
        return best[0]
    p = os.path.abspath(root)
    if os.name == 'nt':
        drive = os.path.splitdrive(p)[0]
        if drive.startswith('\\\\'):
            return drive                     # \\\\サーバー\\共有名
        if not re.match(r'^[A-Za-z]:$', drive):
            return ''
        import ctypes
        k32 = ctypes.windll.kernel32
        old = k32.SetErrorMode(1)
        try:
            top = drive + '\\'
            if k32.GetDriveTypeW(ctypes.c_wchar_p(top)) == 4:        # ネットワークドライブ
                return drive[0].upper()
            buf = ctypes.create_unicode_buffer(261)
            if k32.GetVolumeInformationW(ctypes.c_wchar_p(top), buf, 261, None, None, None, None, 0):
                return buf.value.strip()
            return ''
        finally:
            k32.SetErrorMode(old)
    while p and not os.path.ismount(p):
        q = os.path.dirname(p)
        if q == p:
            break
        p = q
    return os.path.basename(p.rstrip('/'))


def place_columns(store, meta):
    """保存場所の列（CSV に、動画がどの保存場所にあるかを書く列）の一覧。走査に使ったフォルダ型の保存場所ごとに 1 つ。

    [{'id', 'name', 'col', 'labels': {場所の番号: 名前}, 'found': [この Season がある場所の名前],
      'note': 書かない理由（書くなら ''）}]
    labels は、その保存場所のすべての場所（走査のときに、すべてつながっていることを確かめてある）の名前。
    列の名前が空の保存場所は含めない。書かない保存場所の列は、すでに入っている値をそのままにする。
    """
    cols = {s['id']: s.get('col', '') for s in store.config()['sources'] if s['type'] == 'folder'}
    info = meta.get('info') or {}
    if 'season_roots' not in info:
        return []                   # 0.4.0 以前の走査結果: Season がどの場所にあるかの記録がない（走査のやり直しが要る）
    enc = tm_csv.text_encoding((meta.get('csv') or {}).get('encoding') or 'utf-8')
    out = []
    for s in meta['sources']:
        if s['type'] != 'folder' or not cols.get(s['id']):
            continue
        e = {'id': s['id'], 'name': s['name'], 'col': cols[s['id']], 'labels': {}, 'found': [], 'note': ''}
        pairs = (info.get('season_roots') or {}).get(s['id']) or []
        ps = tm_core.roots(s)
        if not pairs:
            # 別の HDD をつないでいるときなど。この保存場所については何も分からないので、列に触れない
            e['note'] = 'この Season のフォルダがないので、書きません（すでに入っている値は、そのままにします）'
        for ri in (range(len(ps)) if pairs else ()):
            label = place_label(ps[ri]) if os.path.isdir(ps[ri]) else ''
            if not label:
                e['note'] = ('%s があるドライブの名前を読めないので、書きません（HDD には、ボリューム名を付けてください）'
                             % (ps[ri] if ri < len(ps) else s['name']))
                break
            try:
                label.encode(enc)
            except UnicodeEncodeError:
                e['note'] = '名前「%s」が CSV の文字コードで表せないので、書きません' % label
                break
            e['labels'][ri] = label
        if not e['note']:
            e['found'] = [e['labels'][ri] for ri in sorted(set(p[0] for p in pairs))]
        out.append(e)
    return out


def place_value(old, present, attached):
    """保存場所の列の新しい値を決める。

    old:      いま入っている値（T01H03、Y/Z、NA、空欄など。複数は / で区切る）
    present:  今回の走査で、この動画があった場所の名前
    attached: 今回の走査で確かめた場所の名前すべて（その保存場所の、つながっているドライブ）
    確かめた場所については、あれば名前を入れ、なければ名前を除く。確かめていない場所の名前
    （Season が複数の HDD に分かれていて、別の HDD をつないだときに書いた名前）は、そのまま残す。
    どこにもなければ NA。
    """
    checked = set(x.casefold() for x in attached)
    names = {}
    for x in old.split('/'):
        x = x.strip()
        if x and x.casefold() != tm_core.PLACE_ABSENT.casefold() and x.casefold() not in checked:
            names.setdefault(x.casefold(), x)
    for x in present:
        names[x.casefold()] = x
    return '/'.join(names[k] for k in sorted(names)) or tm_core.PLACE_ABSENT


# ---------------------------------------------------------------- 計画

def build_plan(store, season):
    """判断から、同期で行う動画の操作の一覧を作る。保存場所は読まない（走査の結果と判断だけから決める）。

    戻り値: {'ops': [...], 'skips': [...], 'summary': {...}, 'meta': 走査の記録}
    ops の 1 件:
      act   'copy'（コピー）か 'move'（退避先へ移す）
      src   元のファイル        size  走査のときの大きさ
      dst   コピー先（copy）    rel   退避先の中での相対パス（move。Season/Station/ファイル名）
      after この操作の前に済んでいなければならない操作の番号（置き換えのとき。なければ None）
    """
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = tm_core.get_meta(con)
        items = list(tm_core._iter_items(con))
    finally:
        con.close()
    used = meta['sources']
    folders = [s for s in used if s['type'] == 'folder']
    info = meta.get('info') or {}
    ssn = meta['season']
    if 'season_roots' not in info:
        raise ValueError('この Season は、以前の版で走査した結果です。「走査」をやり直してから実行してください。')
    ops, skips = [], []
    # new_station: コピー先に Station フォルダがなく、新しく作ることになるコピー。保存場所の名前 -> [本数, Station の数]
    # （Season が複数の HDD に分かれているときは、別の HDD にある Station かもしれないので、画面で知らせる）
    summary = {'copy': {}, 'move': {}, 'skip': {}, 'undecided': 0, 'keep': 0, 'delete': 0, 'new_station': {}}
    new_stations = {}

    def skip(it, reason, where=''):
        skips.append({'station': it['station'], 'stem': it['stem'], 'reason': reason, 'where': where})
        summary['skip'][reason] = summary['skip'].get(reason, 0) + 1

    def add(op):
        op['n'] = len(ops)
        ops.append(op)
        if op['act'] == 'copy':
            c = summary['copy'].setdefault(op['dst_name'], [0, 0])
        else:
            c = summary['move'].setdefault(op['src_name'], [0, 0])
        c[0] += 1
        c[1] += op['size']
        return op['n']

    def base(it, act, s, f, why):
        return {'act': act, 'item': it['id'], 'key': it['key'], 'station': it['station'], 'stem': it['stem'],
                'name': f[0], 'src_id': s['id'], 'src_name': s['name'], 'src': tm_core.file_path(s, ssn, f),
                'size': f[1], 'why': why, 'after': None}

    def copy_dest(s, it, f, from_dir):
        """コピー先のパス。決められないときは (None, 理由)。"""
        ps = tm_core.roots(s)
        known = (info.get('station_dirs') or {}).get(s['id'], {}).get(it['station'].casefold())
        if known:
            ri = known[2] if len(known) > 2 else 0
            return os.path.join(ps[ri], known[0], known[1], f[0]), ''
        pairs = (info.get('season_roots') or {}).get(s['id']) or []
        if not pairs:
            return None, 'コピー先に Season フォルダがありません'
        if len(pairs) > 1:
            pairs = [p for p in pairs if p[1].casefold() == from_dir.casefold()]
            if len(pairs) != 1:
                return None, 'コピー先の Season フォルダが複数あり、入れる先を決められません'
        ri, d = pairs[0]
        return os.path.join(ps[ri], d, it['station'], f[0]), ''

    def move(it, s, g, why):
        if s.get('readonly'):
            skip(it, '参照のみの保存場所なので、移しません', s['name'])
            return None
        op = base(it, 'move', s, g, why)
        op['rel'] = os.path.join(tm_core.season_dir_of(g, ssn), g[3], g[0])
        return add(op)

    for it in items:
        if it['flags'] & tm_core.F_NEEDS and not it['decision']:
            summary['undecided'] += 1
        if it['decision'] == 'keep':
            if not any(it['files'].values()):
                continue
            summary['keep'] += 1
            pick = tm_core.picked_file(it['files'], used, it['pick'])
            if it['flags'] & (tm_core.F_SIZE | tm_core.F_DUP) and pick is None:
                skip(it, '正とするファイルが選ばれていません')
                continue
            src, f = pick if pick else tm_core.ref_file(it['files'], used, 'auto')
            for s in folders:
                fl = it['files'].get(s['id']) or []
                if not fl:
                    if s.get('readonly'):
                        skip(it, '参照のみの保存場所なので、コピーしません', s['name'])
                        continue
                    dst, why_not = copy_dest(s, it, f, tm_core.season_dir_of(f, ssn))
                    if dst is None:
                        skip(it, why_not, s['name'])
                        continue
                    op = base(it, 'copy', src, f, '欠けを補う')
                    op.update(dst_id=s['id'], dst_name=s['name'], dst=dst)
                    add(op)
                    if it['station'].casefold() not in ((info.get('station_dirs') or {}).get(s['id']) or {}):
                        new_stations.setdefault(s['name'], set()).add(it['station'].casefold())
                        c = summary['new_station'].setdefault(s['name'], [0, 0])
                        c[0] += 1
                        c[1] = len(new_stations[s['name']])
                elif pick is not None:
                    for g in fl:
                        if s['id'] == src['id'] and g is f:
                            continue
                        same = tm_core.ext_of(g[0]).lower() == tm_core.ext_of(f[0]).lower()
                        if (same and g[1] != f[1]) or s['id'] == src['id']:
                            n = move(it, s, g, '正としなかったファイル')
                            if n is not None and same and s['id'] != src['id']:
                                # 置き換え: 退避したファイルと同じフォルダへ、正とするファイルを入れる
                                op = base(it, 'copy', src, f, '正とするファイルに置き換える')
                                op.update(dst_id=s['id'], dst_name=s['name'], after=n,
                                          dst=os.path.join(os.path.dirname(tm_core.file_path(s, ssn, g)), f[0]))
                                add(op)
        elif it['decision'] == 'delete':
            if any(it['files'].values()):
                summary['delete'] += 1
            for s in folders:
                for g in it['files'].get(s['id']) or []:
                    move(it, s, g, WHY_DELETE)
    return {'ops': ops, 'skips': skips, 'summary': summary, 'meta': meta}


def csv_counts(store, season, undecided_rows=False, mark=True):
    """同期で CSV に行う変更の件数（保存場所も CSV も読まない）。"""
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = tm_core.get_meta(con)
        csv_meta = meta.get('csv')
        if not csv_meta:
            return None
        cols = [h.strip().casefold() for h in csv_meta['header']]
        has_delflag = 'deleteflag' in cols
        i_mark = tm_core.mark_column(csv_meta, cfg['settings']) if mark else -1
        # flag: DeleteFlag を TRUE にする動画（「削除する」と判断した、CSV に行がある動画）。flag_lost は、そのうち
        #       どの保存場所にも動画がないもの（CSV にしかない行。判断に従って、削除した動画の記録にする）
        # lost: どの保存場所にも動画がない行の動画（削除済みを除く）のうち、行を変えずに残すもの
        #       （「削除する」のほかの判断。DeleteFlag 列がない CSV では、「削除する」と判断したものも含む）
        out = {'add_keep': 0, 'add_delete': 0, 'add_undecided': 0, 'flag': 0, 'flag_rows': 0, 'flag_lost': 0, 'mark': 0,
               'lost': 0, 'has_delflag': has_delflag, 'path': csv_meta['path']}
        for decision, files_json, csv_json in con.execute('SELECT decision, files, csv FROM items'):
            has_video = any(json.loads(files_json).values())
            if csv_json:
                cj = json.loads(csv_json)
                is_true = tm_core.csv_tags(cj, csv_meta)[1] == tm_core.DF_TRUE
                lost = not has_video and not (has_delflag and is_true)
                if decision == 'delete' and has_delflag:
                    if not is_true:
                        out['flag'] += 1
                        out['flag_rows'] += cj.get('n', 1)
                        out['flag_lost'] += lost
                    continue
                out['lost'] += lost
                if decision == 'keep' and not has_video and i_mark >= 0 and cfg['settings'].get('mark_text'):
                    out['mark'] += 1
            elif has_video:
                if decision == 'keep':
                    out['add_keep'] += 1
                elif decision == 'delete':
                    out['add_delete'] += 1
                elif not decision:
                    out['add_undecided'] += 1
        out['exists'] = os.path.isfile(csv_meta['path'])
        out['mark_text'] = cfg['settings'].get('mark_text', '')
        out['mark_col'] = csv_meta['header'][i_mark] if i_mark >= 0 else ''
        # 足す行の DateTimeCorrected: いまの入れ方と、「一つ前の動画の補正を適用」にしたときの内訳
        out['dtc'] = tm_core.dtc_preview(con, meta, cfg['settings'])
        # 日時の修正: DateTimeCorrected を書き換える動画（CSV に行があるもの）の数と行数、その Station の数。
        # new は、行を足す動画に入っている修正の数
        fixes = tm_core.load_fixes(con)
        sets = tm_core.dtc_fix_sets(con, meta, fixes)
        fix = {'items': len(sets), 'rows': 0, 'stations': 0, 'new': 0, 'by': []}
        if fixes:
            by = {}
            for key, station, csv_json in con.execute('SELECT key, station, csv FROM items'):
                if key in sets:
                    fix['rows'] += json.loads(csv_json).get('n', 1)
                    by.setdefault(station, {})[sets[key]] = by.setdefault(station, {}).get(sets[key], 0) + 1
                elif not csv_json and key in fixes:
                    fix['new'] += 1
            fix['stations'] = len(by)
            lines = sorted(((st, off, n) for st, d in by.items() for off, n in d.items()),
                           key=lambda x: (tm_core.natural_key(x[0]), x[1]))
            fix['by'] = [[st, tm_core.offset_text(off), n] for st, off, n in lines[:12]]
            fix['by_more'] = max(0, len(lines) - 12)
        out['dtfix'] = fix
        return out
    finally:
        con.close()


def _device(path):
    """パスがあるドライブを表す値（同じドライブなら同じ値）。分からなければ None。"""
    p = path
    while p and not os.path.exists(p):
        q = os.path.dirname(p)
        if q == p:
            return None
        p = q
    try:
        return os.stat(p).st_dev
    except OSError:
        return None


def space_needs(plan, backup, opts):
    """書き込み先ごとに、必要な容量と空き容量を調べる。[{'where', 'need', 'free', 'ok'}]"""
    need = {}

    def top(path):
        p = path
        while p and not os.path.isdir(p):
            q = os.path.dirname(p)
            if q == p:
                break
            p = q
        return p

    bdev = _device(backup) if backup else None
    for op in plan['ops']:
        if op['act'] == 'copy' and opts.get('copy', True):
            t = top(os.path.dirname(op['dst']))
        elif op['act'] == 'move' and opts.get('move', True) and backup:
            if bdev is not None and _device(op['src']) == bdev:
                continue                    # 同じドライブの中の移動は、容量を使わない
            t = top(backup)
        else:
            continue
        dev = _device(t)
        e = need.setdefault(dev if dev is not None else t, {'where': t, 'need': 0})
        e['need'] += op['size']
    out = []
    for e in need.values():
        try:
            free = shutil.disk_usage(e['where']).free
        except OSError:
            free = None
        out.append({'where': e['where'], 'need': e['need'], 'free': free,
                    'ok': free is None or free >= e['need'] + MARGIN})
    return out


def sync_counts(store, season):
    """「同期を実行する」の前に見せる内容。"""
    cfg = store.config()
    settings = cfg['settings']
    blocks = []
    plan = None
    con = store.connect(season)
    try:
        meta = tm_core.get_meta(con)
    finally:
        con.close()
    if tm_core.sources_changed(cfg, meta):
        blocks.append('保存場所の登録が、走査のあとに変わっています。「走査」をやり直してから実行してください。')
    try:
        plan = build_plan(store, season)
    except ValueError as e:
        blocks.append('%s' % e)
    backup, why = backup_location(settings)
    summary = plan['summary'] if plan else {'copy': {}, 'move': {}, 'skip': {}, 'undecided': 0, 'new_station': {}}
    n_move = sum(v[0] for v in summary['move'].values())
    space = space_needs(plan, backup, {}) if plan and not blocks else []
    used = meta['sources']
    offline = sorted(tm_core.offline_roots(used))
    places = None
    if meta.get('csv'):
        have = [h.strip().casefold() for h in meta['csv']['header']]
        places = {'absent': tm_core.PLACE_ABSENT, 'rows': meta['csv'].get('rows', 0),
                  'cols': [{'name': c['name'], 'col': c['col'], 'note': c['note'],
                            'labels': c['found'],
                            'exists': c['col'].casefold() in have} for c in place_columns(store, meta)]}
    return {
        'summary': summary, 'ops': len(plan['ops']) if plan else 0,
        'skips': (plan['skips'][:50] if plan else []),
        'csv': csv_counts(store, season), 'places': places,
        'backup': backup or '', 'backup_error': (why or '') if n_move else '',
        'backup_volume': settings.get('backup_volume', ''), 'backup_folder': settings.get('backup_folder', ''),
        'space': space, 'offline': offline, 'blocks': blocks,
        'sources': [{'name': s['name'], 'type': s['type'], 'readonly': s.get('readonly', False)} for s in used],
        'dt_source': settings.get('dt_source', ''),
    }


# ---------------------------------------------------------------- 実行

def _sha256(path, job=None, count=None):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            if job is not None and job.cancel:
                raise Cancelled()
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
            if count is not None:
                count(len(b))
    return h.hexdigest()


def _remove(path):
    """ファイルを消す。読み取り専用の印が付いていれば、外してから消す。"""
    try:
        os.remove(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.remove(path)


def copy_file(src, dst, size, job=None, count=None, want_hash=False):
    """src を dst にコピーする。dst がすでにあれば FileExistsError（上書きしない）。

    一時的な名前で書き、大きさが size と同じことを確かめてから dst の名前にする。更新日時は元のままにする。
    want_hash のときは、読んだ内容の SHA-256 を返す。
    """
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + PART
    if os.path.lexists(tmp):
        os.remove(tmp)              # 以前の実行が途中で止まったときの残り
    h = hashlib.sha256() if want_hash else None
    try:
        n = 0
        with open(src, 'rb') as fi, open(tmp, 'xb') as fo:
            while True:
                if job is not None and job.cancel:
                    raise Cancelled()
                b = fi.read(CHUNK)
                if not b:
                    break
                fo.write(b)
                n += len(b)
                if h is not None:
                    h.update(b)
                if count is not None:
                    count(len(b))
            fo.flush()
            os.fsync(fo.fileno())
        if n != size or os.path.getsize(tmp) != size:
            raise OSError('コピーした大きさ（%d バイト）が、元の大きさ（%d バイト）と違います' % (os.path.getsize(tmp), size))
        st = os.stat(src)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))      # 更新日時は元のままにする
        if os.path.lexists(dst):
            raise FileExistsError(dst)
        os.rename(tmp, dst)
    except BaseException:
        try:
            if os.path.lexists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    return h.hexdigest() if h is not None else None


def _alt_name(target, tag, n):
    """退避先に同じ名前の別のファイルがあるときの名前（IMG_0001__NAS.AVI、IMG_0001__NAS_2.AVI ...）。"""
    stem, ext = os.path.splitext(target)
    tag = re.sub(r'[\\/:*?"<>|\s]+', '_', tag)
    return '%s__%s%s%s' % (stem, tag, '' if n < 2 else '_%d' % n, ext)


def move_to_backup(op, backup, job=None, count=None):
    """ファイルを退避先へ移す。戻り値は (結果, 退避先のパス, 補足)。

    退避先に同じ内容のファイルがすでにあれば、元だけを消す。同じ名前で内容の違うファイルがあれば、
    名前の後ろに保存場所の名前を付けて入れる。元を消すのは、退避先の内容が同じ（SHA-256）と確かめたあと。
    """
    src = op['src']
    target = os.path.join(backup, op['rel'])
    src_hash = None
    n = 0
    while os.path.lexists(target):
        if os.path.isfile(target) and os.path.getsize(target) == op['size']:
            if src_hash is None:
                src_hash = _sha256(src, job)
            if _sha256(target, job) == src_hash:
                _remove(src)
                if count is not None:
                    count(op['size'])
                return 'ok', target, '退避先に同じ内容のファイルがあるので、元だけを消しました'
        n += 1
        target = _alt_name(os.path.join(backup, op['rel']), op['src_name'], n)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    note = '' if n == 0 else '退避先に同じ名前で内容の違うファイルがあるので、名前を変えて入れました'
    sdev, bdev = _device(src), _device(backup)
    if sdev is not None and sdev == bdev:
        try:
            os.rename(src, target)          # 同じドライブの中: 名前の付け替えで移す（内容は読み書きしない）
            if count is not None:
                count(op['size'])
            return 'ok', target, note
        except OSError:
            pass                            # 付け替えできないときは、コピーしてから消す
    if src_hash is None:
        src_hash = copy_file(src, target, op['size'], job, count, want_hash=True)
    else:
        copy_file(src, target, op['size'], job, count)
    if _sha256(target, job) != src_hash:
        try:
            os.remove(target)
        except OSError:
            pass
        raise OSError('退避先に書いた内容が、元と一致しませんでした。元のファイルは消していません')
    try:
        _remove(src)
    except OSError as e:
        return 'partial', target, '退避先へ写しましたが、元のファイルを消せませんでした（%s）' % (e.strerror or e)
    return 'ok', target, note


def _unrecorded_deletes(store, season):
    """「削除する」と判断した動画のうち、CSV に削除の記録がまだないものの照合キー。

    記録がある: CSV に行があり、DeleteFlag がすべて TRUE（DeleteFlag 列のない CSV では、行があればよい）。
    """
    con = store.connect(season)
    try:
        csv_meta = tm_core.get_meta(con).get('csv') or {}
        has_col = any(h.strip().casefold() == 'deleteflag' for h in csv_meta.get('header', []))
        out = set()
        for key, cj in con.execute("SELECT key, csv FROM items WHERE decision='delete'"):
            if not cj:
                out.add(key)
            elif has_col and tm_core.csv_tags(json.loads(cj), csv_meta)[1] != tm_core.DF_TRUE:
                out.add(key)
        return out
    finally:
        con.close()


def _check_source(op):
    """元のファイルが、走査のときと同じ大きさでそこにあるか。問題があれば理由を返す。"""
    try:
        st = os.stat(op['src'])
    except OSError:
        return '元のファイルが見つかりません（走査のあとに変わっています）'
    if not stat.S_ISREG(st.st_mode) or st.st_size != op['size']:
        return '元のファイルの大きさが、走査のときと違います'
    return ''


def run_sync(store, season, opts, job):
    """同期を実行する。

    opts: csv（CSV を更新する）、copy（残す動画をコピーする）、move（削除する動画を退避先へ移す）、
          undecided_rows（未判断の動画の行も CSV に足す）、mark（CSV にしかない動画の行に印を付ける）、
          places（CSV の保存場所の列に、動画がどこにあるかを書く。csv を外したときは書かない）
    順序: CSV の更新 → 動画のコピーと移動 → 走査のやり直し → CSV の保存場所の列。
    CSV を先にするのは、行に書く撮影日時を、動画が元の場所にあるうちに読むため。
    保存場所の列を最後にするのは、コピーと移動が済んだあとの、実際の所在を書くため。
    """
    do_csv = bool(opts.get('csv', True))
    do_copy = bool(opts.get('copy', True))
    do_move = bool(opts.get('move', True))
    do_places = do_csv and bool(opts.get('places', True))
    cfg = store.config()
    settings = cfg['settings']
    plan = build_plan(store, season)
    meta = plan['meta']
    if tm_core.sources_changed(cfg, meta):
        raise ValueError('保存場所の登録が、走査のあとに変わっています。「走査」をやり直してから実行してください。')
    used = meta['sources']
    do_places = do_places and bool(meta.get('csv')) and any(
        s.get('col') for s in cfg['sources'] if s['type'] == 'folder' and s['id'] in set(x['id'] for x in used))
    ops = [op for op in plan['ops'] if (op['act'] == 'copy' and do_copy) or (op['act'] == 'move' and do_move)]
    # 置き換えのコピーは、その前の移動を行うときだけ行う
    todo = set(op['n'] for op in ops)
    ops = [op for op in ops if op['after'] is None or op['after'] in todo]
    offline = tm_core.offline_roots(used)
    if offline and (ops or do_csv):
        raise ValueError('保存場所に接続できません（%s）。接続を確かめてから実行してください。' % '、'.join(sorted(offline)))
    backup = None
    if any(op['act'] == 'move' for op in ops):
        backup, why = backup_location(settings)
        if backup is None:
            raise ValueError(why)
        b = os.path.normcase(os.path.abspath(backup))
        for s in used:
            if s['type'] != 'folder':
                continue
            for ri, d in (meta['info'].get('season_roots') or {}).get(s['id'], []):
                sd = os.path.normcase(os.path.abspath(os.path.join(tm_core.roots(s)[ri], d)))
                if b == sd or b.startswith(sd + os.sep):
                    raise ValueError('退避先（%s）が、Season のフォルダの中にあります。別の場所にしてください。' % backup)
    short = [x for x in space_needs({'ops': ops}, backup, {'copy': True, 'move': True}) if not x['ok']]
    if short:
        raise ValueError('空き容量が足りません: ' + '、'.join(
            '%s（必要 %s、空き %s）' % (x['where'], fmt_bytes(x['need']), fmt_bytes(x['free'])) for x in short))

    res = {'season': meta['season'], 'csv': None, 'copied': 0, 'moved': 0, 'already': 0, 'skipped': 0, 'failed': 0,
           'partial': 0, 'bytes': 0, 'planned': len(ops), 'plan_skips': len(plan['skips']), 'cancelled': False,
           'backup': backup or '', 'report': '', 'rescan_error': '', 'remaining': None, 'problems': [],
           'places': None}

    # 1. CSV
    if do_csv and meta.get('csv'):
        decisions = ['keep', 'delete'] + (['undecided'] if opts.get('undecided_rows') else [])
        res['csv'] = tm_core.csv_apply(store, season, {'basis': 'any', 'decisions': decisions, 'flag_delete': True,
                                                       'mark': bool(opts.get('mark', True)),
                                                       'fix_dtc': bool(opts.get('dtfix', True))}, job)

    # 「削除する」動画を元のフォルダから消すのは、CSV にその記録（行があり、DeleteFlag が TRUE）が入ってからにする。
    # CSV を更新しなかったとき、行を足せなかったとき（動画を読めなかったなど）は、その動画を移さない
    not_recorded = _unrecorded_deletes(store, season) if meta.get('csv') else set()

    # 2. 動画のコピーと移動
    total = sum(op['size'] for op in ops)
    state = {'done': 0}

    def count(n):
        state['done'] += n
        job.update(done=state['done'])

    job.update(phase='動画をコピー、移動中（0 / %d 本）' % len(ops), done=0, total=total)
    rows = []
    results = {}
    for k, op in enumerate(ops, 1):
        before = state['done']
        result, to, note = 'failed', op.get('dst', ''), ''
        try:
            if job.cancel:
                raise Cancelled()
            if op['after'] is not None and results.get(op['after']) != 'ok':
                result, note = 'skipped', '先に行う移動が済んでいないので、コピーしません'
            elif op['act'] == 'move' and op['why'] == WHY_DELETE and op['key'] in not_recorded:
                result, note = 'skipped', 'CSV にこの動画の削除の記録（DeleteFlag が TRUE の行）がまだないので、移しません'
            else:
                bad = _check_source(op)
                if bad:
                    result, note = 'skipped', bad
                elif op['act'] == 'copy':
                    if os.path.lexists(op['dst']):
                        if os.path.isfile(op['dst']) and os.path.getsize(op['dst']) == op['size']:
                            result, note = 'already', 'コピー先に、同じ大きさのファイルがすでにあります'
                        else:
                            result, note = 'skipped', 'コピー先に、同じ名前で大きさの違うファイルがあります（上書きしません）'
                    else:
                        copy_file(op['src'], op['dst'], op['size'], job, count)
                        result = 'ok'
                else:
                    result, to, note = move_to_backup(op, backup, job, count)
        except Cancelled:
            res['cancelled'] = True
            break
        except OSError as e:
            result, note = 'failed', '%s' % (e.strerror or e)
        results[op['n']] = result
        state['done'] = before + op['size']          # 途中で止まった分も含めて、進み具合をそろえる
        job.update(done=state['done'], phase='動画をコピー、移動中（%d / %d 本）' % (k, len(ops)))
        key = {'ok': 'copied' if op['act'] == 'copy' else 'moved'}.get(result, result)
        res[key] += 1
        if result in ('ok', 'partial'):
            res['bytes'] += op['size']
        if result in ('failed', 'skipped', 'partial') and len(res['problems']) < 30:
            res['problems'].append({'station': op['station'], 'file': op['name'], 'where': op['src_name'],
                                    'act': op['act'], 'result': result, 'note': note})
        rows.append([{'copy': 'コピー', 'move': '移動（退避）'}[op['act']], op['station'], op['name'], op['src'], to,
                     op['size'], {'ok': '済み', 'already': 'すでにある', 'skipped': '行わなかった',
                                  'failed': '失敗', 'partial': '一部のみ'}[result], note or op['why']])
        try:
            store.log_operation({'at': tm_core.now_text(), 'op': 'sync_' + op['act'], 'version': tm_core.VERSION,
                                 'season': meta['season'], 'src': op['src'], 'dst': to, 'size': op['size'],
                                 'result': result, 'note': note})
        except OSError:
            pass

    # 3. 実行ごとの一覧
    for s in plan['skips']:
        rows.append(['行わない', s['station'], s['stem'], '', s['where'], '', '計画の対象外', s['reason']])
    try:
        path = os.path.join(store.export_dir(meta['season']),
                            '同期の記録_%s_%s.csv' % (tm_core.safe_name(meta['season']), tm_core.stamp()))
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['Action', 'Station', 'File', 'From', 'To', 'Size', 'Result', 'Note'])
            w.writerows(rows)
        res['report'] = path
    except OSError as e:
        res['report_error'] = '%s' % e

    # 4. 走査をやり直して、作業状態を保存場所のいまの状態に合わせる。
    #    保存場所の列を書くときは、動画の操作がなくても走査をやり直す（いまの実際の所在を書くため）
    if ops or (do_places and not res['cancelled']):
        try:
            tm_core.run_scan(store, season, job)
            left = build_plan(store, season)
            res['remaining'] = {'ops': len(left['ops']), 'skips': len(left['skips'])}
        except Exception as e:  # noqa: BLE001  コピーと移動は済んでいるので、結果は返す
            res['rescan_error'] = '%s' % e

    # 5. CSV の保存場所の列（中止したときと、走査をやり直せなかったときは書かない）
    if do_places:
        if res['cancelled']:
            res['places'] = {'error': '中止したので、保存場所の列は書いていません。'}
        elif res['rescan_error']:
            res['places'] = {'error': '走査をやり直せなかったので、保存場所の列は書いていません。'}
        else:
            first = res['csv'] or {}
            reuse = ((first['backup'], first['new_size'], first['new_mtime'])
                     if first.get('backup_new') and first.get('new_mtime') is not None else None)
            try:
                res['places'] = write_places(store, season, job, reuse)
            except Exception as e:  # noqa: BLE001  ここまでの操作は済んでいるので、結果は返す
                res['places'] = {'error': '%s' % e}
    return res


def write_places(store, season, job, reuse_backup=None):
    """CSV の保存場所の列に、動画がいまどの保存場所にあるかを書く。

    値は、走査の結果（呼ぶ前にやり直しておく）と、いま入っている値から決める（place_value）。
    - その保存場所に動画がある行: 場所の名前（HDD はボリューム名、NAS はドライブ文字）
    - 動画がない行: NA（tm_core.PLACE_ABSENT）
    - 今回つないでいない HDD の名前が入っている行: その名前は残す（Season が複数の HDD に分かれているとき）
    - ほかの Season の行、Station か File が空欄の行: 変えない（列を足すときは空欄）
    この Season のフォルダがない保存場所と、名前を読めない保存場所の列は、書かない（入っている値はそのまま）。
    列がなければ、CSV の右端に足す（すべてのレコードの右端に、空欄の列が増える）。
    新しい CSV を別の名前で書き、元の CSV と 1 レコードずつ見比べてから置き換える。変わる値がなければ、何も書かない。

    reuse_backup: この同期の中で先に作った控え (パス, そのあとの CSV の大きさ, 更新日時)。
                  CSV がそのときのままなら、控えをもう 1 つは作らない。
    """
    def load():
        con = store.connect(season)
        try:
            return tm_core.get_meta(con)
        finally:
            con.close()

    meta = load()
    res = {'columns': [], 'new_columns': [], 'skipped': [], 'values': {}, 'items': 0, 'fields': 0, 'records': 0,
           'replaced': 0, 'rewritten': False, 'backup': '', 'backup_new': False, 'record_changes': '',
           'absent': tm_core.PLACE_ABSENT, 'error': '', 'refresh_error': ''}
    if not meta.get('csv'):
        return res
    if tm_core.csv_changed(meta['csv']):
        tm_core.run_scan(store, season, job, csv_only=True)
        meta = load()
    csv_meta = meta['csv']
    cols = place_columns(store, meta)
    res['skipped'] = [{'name': c['name'], 'col': c['col'], 'note': c['note']} for c in cols if c['note']]
    active = [c for c in cols if not c['note']]
    if not active:
        return res
    header = csv_meta['header']
    n_old = len(header)
    have = {}
    for i, h in enumerate(header):
        have.setdefault(h.strip().casefold(), i)
    new_cols = []
    for c in active:
        i = have.get(c['col'].casefold())
        if i is None:
            i = n_old + len(new_cols)
            new_cols.append(c['col'])
        c['i'] = i
    sets = {}               # 照合キー -> [(列番号, いまの値から新しい値を決める関数)]
    values = {c['col']: {} for c in active}     # 列 -> {今回あった場所の名前（なければ NA）: 動画の数}
    funcs = {}

    def setter(c, names):
        # 同じ列、同じ所在の動画は、同じ関数を使う（いまの値ごとの結果を覚えておく）
        f = funcs.get((c['i'], names))
        if f is None:
            attached = list(c['labels'].values())
            memo = {}

            def f(old, names=names, attached=attached, memo=memo):
                if old not in memo:
                    memo[old] = place_value(old, names, attached)
                return memo[old]
            funcs[(c['i'], names)] = f
        return f

    con = store.connect(season)
    try:
        for it in tm_core._iter_items(con):
            if not it['csv']:
                continue
            pairs = []
            for c in active:
                names = tuple(sorted(set(c['labels'].get(f[5] if len(f) > 5 else 0, '')
                                         for f in it['files'].get(c['id']) or [])))
                if '' in names:
                    continue            # 名前の分からない場所にある（走査のあとに設定が変わったなど）: 書かない
                pairs.append((c['i'], setter(c, names)))
                shown = '/'.join(names) or tm_core.PLACE_ABSENT
                values[c['col']][shown] = values[c['col']].get(shown, 0) + 1
            if pairs:
                sets[it['key']] = pairs
    finally:
        con.close()
    res.update(columns=[c['col'] for c in active], items=len(sets), values=values)
    if not sets:
        return res

    path = csv_meta['path']
    ignore_ext = meta.get('ignore_ext', True)
    exts = set(meta.get('exts') or [])
    i_season, i_station, i_file = csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file']
    need = max(i_season, i_station, i_file)
    match = tm_core.season_matcher(meta)
    idx = set(c['i'] for c in active)

    def keyfunc(station, filefield):
        fname = tm_core.basename_any(filefield.strip())
        if not station.strip() or not fname:
            return None, '', ''
        return tm_core.make_key(station, fname, ignore_ext, exts)

    def allowed(fields):
        if len(fields) <= need or not match(fields[i_season].strip()):
            return ()
        return idx if keyfunc(fields[i_station], fields[i_file])[0] in sets else ()

    def prog(pos, size):
        job.update(done=int(100.0 * pos / max(1, size)))

    changed_msg = ('CSV が、読み込んだあとにほかのプログラムで変更されました。保存場所の列は書いていません。'
                   'もう一度実行してください。')
    tmp = path + '.trapmatch-new'
    try:
        job.update(phase='保存場所の列を書いた CSV を作成中', done=0, total=100)
        w = tm_csv.write_updated(path, tmp, csv_meta, meta['season'], keyfunc, set(), {}, [], None, prog,
                                 None, match, sets, add_cols=new_cols)
        if not w['set']:
            os.remove(tmp)              # すでに書いてあるとおり: 何も変えない（控えも作らない）
            return res
        job.update(phase='書き換えた内容を確かめ中', done=0, total=100)
        cmp = tm_csv.compare_rewrite(path, tmp, csv_meta, allowed, prog, add_cols=new_cols)
        problems = []
        if cmp['records'] != w['records']:
            problems.append('レコードの数が合いません')
        if cmp['added']:
            problems.append('末尾に行が増えています')
        if len(cmp['changed']) != w['set']:
            problems.append('書き換えた値の数が合いません')
        for _n, i, old, new, fields in cmp['changed']:
            f = dict(sets.get(keyfunc(fields[i_station], fields[i_file])[0]) or ()).get(i)
            if f is None or f(old) != new:
                problems.append('書いた値が、書くはずの値と違う行があります')
                break
        if problems:
            raise ValueError('保存場所の列を書いた CSV を元の CSV と見比べたところ、想定と違いました（%s）。'
                             'CSV は変更していません。' % '、'.join(problems))
        st = os.stat(path)
        if reuse_backup and os.path.isfile(reuse_backup[0]) \
                and (st.st_size, int(st.st_mtime)) == (reuse_backup[1], reuse_backup[2]):
            backup, backup_new = reuse_backup[0], False     # この同期の中で作った控えが、そのまま使える
        else:
            job.update(phase='CSV の控えを作成中', done=0, total=0)
            backup, backup_new = tm_core.backup_csv(store, path, st, force=True)
        if tm_core.csv_changed(csv_meta):
            raise ValueError(changed_msg)
        try:
            os.replace(tmp, path)
        except OSError as e:
            raise ValueError('CSV を置き換えられませんでした（%s）。保存場所の列は書いていません。'
                             'ほかのアプリで CSV を開いていないか確かめてください。' % (e.strerror or e))
    except BaseException:
        for q in (tmp, tmp + '.part'):
            try:
                if os.path.exists(q):
                    os.remove(q)
            except OSError:
                pass
        raise
    st = os.stat(path)
    names = list(header) + new_cols
    replaced = [x for x in cmp['changed'] if x[2].strip()]
    res.update(new_columns=new_cols, fields=w['set'], records=len(set(x[0] for x in cmp['changed'])),
               replaced=len(replaced), rewritten=True, backup=backup, backup_new=backup_new)
    if replaced:
        # すでに入っていた値を書き換えた行の記録（空欄に書いた分は、件数だけを操作の記録に残す）
        try:
            base = os.path.splitext(os.path.basename(path))[0]
            rec = os.path.join(store.export_dir(meta['season']), '%s_places_%s.csv' % (base, tm_core.stamp()))
            with open(rec, 'w', encoding='utf-8-sig', newline='') as f:
                wr = csv.writer(f)
                wr.writerow(['Record', 'Station', 'File', 'Column', 'Old', 'New'])
                for n, i, old, new, fields in replaced:
                    wr.writerow([n, fields[i_station], fields[i_file], names[i], old, new])
            res['record_changes'] = rec
        except OSError as e:
            res['record_error'] = '%s' % e
    try:
        store.log_operation({
            'at': tm_core.now_text(), 'op': 'csv_rewrite', 'what': 'places', 'version': tm_core.VERSION,
            'season': meta['season'], 'csv': path, 'old_size': csv_meta['size'], 'old_mtime': csv_meta['mtime'],
            'new_size': st.st_size, 'new_mtime': int(st.st_mtime), 'rows': 0, 'columns': res['columns'],
            'new_columns': new_cols, 'fields': w['set'], 'records': res['records'], 'values': values,
            'backup': backup, 'backup_day': datetime.now().strftime('%Y-%m-%d'),
            'record_changes': res['record_changes']})
    except OSError as e:
        res['log_error'] = '%s' % e
    try:
        tm_core.run_scan(store, season, job, csv_only=True)      # CSV の大きさと見出しを、作業状態に反映する
    except Exception as e:  # noqa: BLE001  書き込みは済んでいるので、結果は返す
        res['refresh_error'] = '%s' % e
    return res


def export_plan(store, season):
    """同期で行う操作の一覧を、CSV に書き出す（確認用。何も変更しない）。"""
    cfg = store.config()
    plan = build_plan(store, season)
    meta = plan['meta']
    backup, _why = backup_location(cfg['settings'])
    broot = backup or os.path.join('<%s>' % cfg['settings'].get('backup_volume', '退避先'),
                                   cfg['settings'].get('backup_folder', ''))
    rows = []
    for op in plan['ops']:
        if op['act'] == 'copy':
            rows.append(['コピー', op['station'], op['name'], op['src'], op['dst'], op['size'], op['why']])
        else:
            rows.append(['移動（退避）', op['station'], op['name'], op['src'], os.path.join(broot, op['rel']),
                         op['size'], op['why']])
    for s in plan['skips']:
        rows.append(['行わない', s['station'], s['stem'], '', s['where'], '', s['reason']])
    c = csv_counts(store, season)
    if c:
        for label, n in (('CSV に行を追加（残す）', c['add_keep']), ('CSV に行を追加（削除する。DeleteFlag は TRUE）', c['add_delete']),
                         ('CSV の DeleteFlag を TRUE にする', c['flag']),
                         ('CSV の DeleteFlag を TRUE にする（うち、どの保存場所にも動画がない行）', c['flag_lost']),
                         ('CSV の行に印を付ける', c['mark'])):
            if n:
                rows.append([label, '', '', '', c['path'], '', '%d 本' % n])
        if c['lost']:
            rows.append(['CSV の行をそのまま残す（どの保存場所にも動画がない）', '', '', '', c['path'], '',
                         '%d 本' % c['lost']])
        for pc in place_columns(store, meta):
            rows.append(['CSV の %s 列に保存場所を書く' % pc['col'], '', '', pc['name'], c['path'], '',
                         pc['note'] or '値: %s（動画がなければ %s）' % ('、'.join(pc['found']), tm_core.PLACE_ABSENT)])
    path = os.path.join(store.export_dir(season), '実行計画_%s_%s.csv' % (tm_core.safe_name(season), tm_core.stamp()))
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['Action', 'Station', 'File', 'From', 'To', 'Size', 'Note'])
        w.writerows(rows)
    return {'path': path, 'rows': len(rows), 'summary': plan['summary'], 'csv': c}
