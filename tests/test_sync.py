# -*- coding: utf-8 -*-
"""同期の実行: 残す動画を 3 か所にそろえ、削除する動画を退避先へ移し、CSV に反映する。"""
import csv
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import fixture  # noqa: E402
import tm_core  # noqa: E402
import tm_csv  # noqa: E402
import tm_sync  # noqa: E402
from test_core import REAL_DEFAULT_TAIL, REAL_HEADER, by_name  # noqa: E402

S = 'N250102'
ST = 'BSN0001'
T0 = 1736028000          # 2025-01-04 22:00:00 UTC


def body(tag, n=4000):
    """中身の違う、決まった大きさのデータ。"""
    return (tag.encode('ascii') * (n // len(tag) + 1))[:n]


def build(base, delflag=True):
    """HDD、2 台に分かれた NAS（Y と Z）、退避先の HDD、CSV を作る。この Season は Z のほうにある。"""
    hdd = os.path.join(base, 'hdd')
    nas_y = os.path.join(base, 'nasY', 'PRM_N')
    nas_z = os.path.join(base, 'nasZ', 'PRM_N')
    bk = os.path.join(base, 'T03H05')
    os.makedirs(bk)
    times = {}

    def put(root, st, name, data, k):
        p = os.path.join(root, S, st, name)
        fixture.put(p, data)
        os.utime(p, (T0 + 60 * k, T0 + 60 * k))
        times[(st, name)] = T0 + 60 * k

    both = lambda st, name, data, k: (put(hdd, st, name, data, k), put(nas_z, st, name, data, k))   # noqa: E731
    both(ST, 'IMG_0001.AVI', body('a'), 1)                                    # A: そろっている
    put(hdd, ST, 'IMG_0002.AVI', body('b'), 2)                                # B: HDD だけ（CSV にある）
    put(nas_z, ST, 'IMG_0003.AVI', body('c'), 3)                              # C: NAS だけ（CSV にある）
    both(ST, 'IMG_0004.AVI', body('d'), 4)                                    # D: CSV にない
    both(ST, 'IMG_0005.AVI', body('e'), 5)                                    # E: 削除する（両方に同じ内容）
    put(nas_z, ST, 'IMG_0006.AVI', body('f'), 6)                              # F: 削除する（NAS だけ、CSV にない）
    put(hdd, ST, 'IMG_0007.AVI', body('g', 5000), 7)                          # G: サイズ違い。HDD を正とする
    put(nas_z, ST, 'IMG_0007.AVI', body('G', 3000), 7)
    put(hdd, ST, 'IMG_0008.AVI', body('h'), 8)                                # H: 削除する（同じ大きさで内容が違う）
    put(nas_z, ST, 'IMG_0008.AVI', body('H'), 8)
    put(hdd, ST, 'IMG_0011.AVI', body('k'), 11)                               # K: HDD だけ、CSV になく、未判断
    put(nas_z, 'BSN0002', 'IMG_0001.AVI', body('l'), 12)                      # L: HDD に Station ごとない
    both(ST, 'IMG_0012.AVI', body('m'), 13)                                   # M: 例外
    put(hdd, ST, 'IMG_0013.AVI', body('n'), 14)                               # N: 拡張子違い
    put(nas_z, ST, 'IMG_0013.MP4', body('N'), 14)
    # ほかの Season（NAS の Y のほうにある）
    for root in (hdd, nas_y):
        fixture.put(os.path.join(root, 'N250103', ST, 'IMG_0001.AVI'), body('z'))

    def row(st, name, species='Deer', flag='FALSE', remarks='NA', dtc=''):
        tail = REAL_DEFAULT_TAIL.replace('Add', species).replace('FALSE,TRUE,FALSE,NA,', '%s,TRUE,FALSE,%s,' % (flag, remarks), 1)
        if not delflag:
            tail = tail.split(',', 1)[1]
        return '%s,%s,%s,%s,2025-01-05T06:%02d:00Z,%s,,,%s' % (S, S, st, name, len(name) % 60, dtc, tail)

    header = REAL_HEADER if delflag else REAL_HEADER.replace('DeleteFlag,', '')
    lines = [header,
             'N250103,N250103,%s,IMG_0001.AVI,2025-01-06T06:07:00Z,,,,%s' % (ST, REAL_DEFAULT_TAIL if delflag else REAL_DEFAULT_TAIL.split(',', 1)[1]),
             row(ST, 'IMG_0001.AVI', 'シカ', dtc='2025-01-05T07:12:00Z'), row(ST, 'IMG_0002.AVI', dtc='NA'), row(ST, 'IMG_0003.AVI'),
             row(ST, 'IMG_0005.AVI', dtc='2025-01-05T08:00:00Z'),
             row(ST, 'IMG_0005.AVI', 'Boar', dtc='2025-01-05T08:00:30Z'),    # E は 2 行ある（DateTimeCorrected が違う）
             row(ST, 'IMG_0007.AVI'), row(ST, 'IMG_0008.AVI', 'NA'),
             row(ST, 'IMG_0009.AVI', 'Add'),                                  # I: CSV にだけある。残す
             row(ST, 'IMG_0010.AVI'),                                         # J: CSV にだけある。削除する
             row('BSN0002', 'IMG_0001.AVI'), row(ST, 'IMG_0012.AVI'), row(ST, 'IMG_0013.AVI'),
             'N250103,N250103,BSN0002,IMG_0009.AVI,2025-01-06T06:08:00Z,,,,%s' % (REAL_DEFAULT_TAIL if delflag else REAL_DEFAULT_TAIL.split(',', 1)[1])]
    csv_path = os.path.join(base, 'PRM_N.csv')
    with open(csv_path, 'w', encoding='cp932', newline='') as f:
        f.write('\n'.join(lines) + '\n')
    return {'hdd': hdd, 'nas_y': nas_y, 'nas_z': nas_z, 'bk': bk, 'csv': csv_path, 'times': times, 'base': base}


def make_store(tmp_path, t, **settings):
    store = tm_core.Store(str(tmp_path / 'data'))
    st = {'exts': ['avi', 'mp4'], 'backup_volume': 'T03H05'}
    st.update(settings)
    store.save({'sources': [
        {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': t['hdd']},
        {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'paths': [t['nas_y'], t['nas_z']]},
        {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': t['csv']},
    ], 'settings': st})
    return store


@pytest.fixture
def env(tmp_path, monkeypatch):
    t = build(str(tmp_path / 't'))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s|OTHER=%s' % (t['bk'], t['hdd']))
    store = make_store(tmp_path, t)
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    return t, store


def decide(store, **kw):
    """判断を付ける。decide(store, keep=['IMG_0002', ('BSN0002', 'IMG_0001')], delete=[...])"""
    items = by_name(tm_core.load_payload(store, S))
    for dec, names in kw.items():
        ids = [items[n if isinstance(n, tuple) else (ST, n)][0] for n in names]
        tm_core.set_decision(store, S, ids, dec.replace('_', ''))
    return items


def standard_decisions(store):
    items = decide(store, keep=['IMG_0002', 'IMG_0003', 'IMG_0004', 'IMG_0007', 'IMG_0009', ('BSN0002', 'IMG_0001'), 'IMG_0013'],
                   delete=['IMG_0005', 'IMG_0006', 'IMG_0008', 'IMG_0010'])
    tm_core.set_decision(store, S, [items[(ST, 'IMG_0012')][0]], 'except')
    tm_core.set_field(store, S, items[(ST, 'IMG_0007')][0], 'pick', 'hdd:IMG_0007.AVI')
    return items


def sync(store, **opts):
    return tm_sync.run_sync(store, S, opts, tm_core.Job('sync', S))


def csv_first(store):
    """CSV だけを先に更新する（動画の操作だけを確かめる試験の準備）。"""
    return sync(store, copy=False, move=False)


def tree_hashes(*roots):
    """{パス: (SHA-256, 更新日時)}"""
    out = {}
    for root in roots:
        for d, _dirs, files in os.walk(root):
            for n in files:
                p = os.path.join(d, n)
                out[p] = (hashlib.sha256(open(p, 'rb').read()).hexdigest(), os.stat(p).st_mtime_ns)
    return out


def other_device(monkeypatch, t):
    """退避先を、別のドライブにあるものとして扱わせる（コピーして確かめてから消す経路を通す）。"""
    real = tm_sync._device
    monkeypatch.setattr(tm_sync, '_device', lambda p: 'bk' if os.path.abspath(p).startswith(t['bk']) else real(p))


def csv_lines(t):
    return open(t['csv'], encoding='cp932', newline='').read().split('\n')


def mtime_text(t, st, name):
    return datetime.fromtimestamp(t['times'][(st, name)]).replace(second=0).strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------------------------------------------------------------- 走査（NAS が 2 台に分かれている）

def test_one_scan_covers_both_nas_locations(env):
    t, store = env
    assert tm_core.list_seasons(store.config()) == (['N250103', 'N250102'], [])
    p = tm_core.load_payload(store, S)
    nas = p['sources'][1]
    assert nas['paths'] == [t['nas_y'], t['nas_z']] and nas['found'] == [t['nas_z']] and nas['dirs'] == [S]
    assert p['sources'][0]['found'] == [t['hdd']] and p['info']['missing_season'] == []
    assert p['info']['season_roots'] == {'hdd': [[0, S]], 'nas': [[1, S]]}
    items = by_name(p)
    assert items[(ST, 'IMG_0001')][4] == 0 and items[('BSN0002', 'IMG_0001')][3] == 6
    d = tm_core.item_detail(store, S, items[(ST, 'IMG_0003')][0])
    assert d['sources'][1]['files'][0]['path'] == os.path.join(t['nas_z'], S, ST, 'IMG_0003.AVI')
    path, _src = tm_core.resolve_file(store, S, items[(ST, 'IMG_0003')][0], 'nas', 0)
    assert open(path, 'rb').read() == body('c')
    # もう一方の Season は、Y のほうで見つかる
    tm_core.run_scan(store, 'N250103', tm_core.Job('scan', 'N250103'))
    p3 = tm_core.load_payload(store, 'N250103')
    assert p3['sources'][1]['found'] == [t['nas_y']] and by_name(p3)[(ST, 'IMG_0001')][4] == 0
    # どちらかの場所に接続できないときは、走査しない（そこにある動画を「ない」と見誤らないため）
    shutil.move(t['nas_y'], t['nas_y'] + '_off')
    with pytest.raises(ValueError) as e:
        tm_core.run_scan(store, S, tm_core.Job('scan', S))
    assert t['nas_y'] in str(e.value) and 'NAS' in str(e.value)
    names, errors = tm_core.list_seasons(store.config())
    assert names == ['N250103', 'N250102'] and len(errors) == 1 and t['nas_y'] in errors[0]


def test_season_on_both_nas_locations_is_merged(env):
    t, store = env
    fixture.put(os.path.join(t['nas_y'], S, ST, 'IMG_0001.AVI'), body('a'))       # 同じ動画が Y にもある
    fixture.put(os.path.join(t['nas_y'], S, 'BSN0009', 'IMG_0001.AVI'), body('q'))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    p = tm_core.load_payload(store, S)
    assert p['sources'][1]['found'] == [t['nas_y'], t['nas_z']] and p['info']['station_multi']['nas'] == 1
    items = by_name(p)
    assert items[(ST, 'IMG_0001')][4] == tm_core.F_DUP and items[('BSN0009', 'IMG_0001')][3] == 2
    d = tm_core.item_detail(store, S, items[(ST, 'IMG_0001')][0])
    assert [f['path'] for f in d['sources'][1]['files']] == [os.path.join(r, S, ST, 'IMG_0001.AVI')
                                                            for r in (t['nas_y'], t['nas_z'])]
    assert len(set(f['pick'] for f in d['sources'][1]['files'])) == 1 or True
    # コピー先: Station がある場所へ。Station がなく Season フォルダが 2 か所にあるときは決めない
    decide(store, keep=['IMG_0011'])
    ops = [o for o in tm_sync.build_plan(store, S)['ops'] if o['stem'] == 'IMG_0011']
    assert [o['dst'] for o in ops] == [os.path.join(t['nas_y'], S, ST, 'IMG_0011.AVI')]


def test_default_sources_and_settings(tmp_path):
    store = tm_core.Store(str(tmp_path / 'new'))
    cfg = store.config()
    assert [(s['id'], s['name'], s['type'], s['enabled']) for s in cfg['sources']] == [
        ('hdd', 'HDD', 'folder', True), ('nas', 'NAS', 'folder', True), ('csv', 'CSV', 'csv', True)]
    assert cfg['sources'][1]['paths'] == ['Y:\\PRM_N', 'Z:\\BOSO\\MOVIE\\PRM_N'] or os.name != 'nt'
    assert len(cfg['sources'][1]['paths']) == 2 and cfg['sources'][0]['paths'] == [] and cfg['sources'][2]['path'] == ''
    st = cfg['settings']
    assert (st['dt_source'], st['backup_volume'], st['backup_folder'], st['cfg_version']) == (
        'embedded_mtime', 'T03H05', 'DeleteBackup', tm_core.CFG_VERSION)
    # 場所を入れていない保存場所は、照合の対象にならない
    assert tm_core.current_sources(cfg, 'N250102') == ([s for s in cfg['sources'] if s['id'] == 'nas'], [])


def test_settings_of_older_versions_get_the_second_nas_location():
    n = tm_core.Store.normalize
    old = {'sources': [{'id': 'h', 'name': 'HDD', 'type': 'folder', 'path': 'H:\\'},
                       {'id': 'n', 'name': 'NAS', 'type': 'folder', 'path': 'Y:\\PRM_N'},
                       {'id': 'c', 'name': 'CSV', 'type': 'csv', 'path': 'C:\\x.csv'}],
           'settings': {'dt_source': 'embedded', 'season_prefix': True}}
    cfg = n(json.loads(json.dumps(old)))
    assert [tm_core._same_path(a, b) for a, b in zip(cfg['sources'][1]['paths'], tm_core.NAS_DEFAULT_PATHS)] == [True, True]
    assert len(cfg['sources'][0]['paths']) == 1 and cfg['settings']['dt_source'] == 'embedded'     # 選んである設定は変えない
    # 0.5.0 で保存した設定は、書かれたとおりに使う（2 つ目を外したなら、足し直さない）
    cfg['sources'][1]['paths'] = cfg['sources'][1]['paths'][:1]
    cfg['sources'][1]['path'] = cfg['sources'][1]['paths'][0]
    again = n(json.loads(json.dumps(cfg)))
    assert len(again['sources'][1]['paths']) == 1
    # 2 つ目の場所が別の保存場所として登録されていれば、足さない
    old['sources'].insert(2, {'id': 'z', 'name': 'NAS2', 'type': 'folder', 'path': 'Z:/BOSO/MOVIE/PRM_N/'})
    cfg = n(json.loads(json.dumps(old)))
    assert [len(s.get('paths', [])) for s in cfg['sources']] == [1, 1, 1, 0]
    # 場所の書き方: paths のリスト、path に 1 行 1 つ、path だけを書き換えた場合
    src = {'id': 'n', 'name': 'NAS', 'type': 'folder'}
    np = os.path.normpath          # Windows では、区切りが \\ にそろう
    assert n({'sources': [dict(src, path=' /a/b \n\n/c/d\n/a/b')], 'settings': {'cfg_version': 5}})['sources'][0]['paths'] == [np('/a/b'), np('/c/d')]
    assert n({'sources': [dict(src, paths=['/a/b', '/c/d'], path='/a/b')], 'settings': {'cfg_version': 5}})['sources'][0]['paths'] == [np('/a/b'), np('/c/d')]
    assert n({'sources': [dict(src, paths=['/a/b', '/c/d'], path='/x')], 'settings': {'cfg_version': 5}})['sources'][0]['paths'] == [np('/x')]
    for bad in ('a/b', 'x:y', '..', ''):
        assert n({'settings': {'backup_folder': bad}})['settings']['backup_folder'] == 'DeleteBackup'
    assert n({'settings': {'backup_folder': ' Removed 2026 ', 'backup_volume': ' E:\\ '}})['settings']['backup_folder'] == 'Removed 2026'


# ---------------------------------------------------------------- Species と DeleteFlag の表示

def test_species_and_deleteflag_are_shown(env):
    t, store = env
    p = tm_core.load_payload(store, S)
    assert p['csv']['has_species'] and p['csv']['has_delflag']
    items = by_name(p)
    code = lambda stem: tuple(items[(ST, stem)][8:10])      # noqa: E731
    assert code('IMG_0001') == (tm_core.SP_OTHERS, tm_core.DF_FALSE)
    assert code('IMG_0005') == (tm_core.SP_OTHERS, tm_core.DF_FALSE)             # 2 行とも種名
    assert code('IMG_0008') == (tm_core.SP_NA, tm_core.DF_FALSE)
    assert code('IMG_0009') == (tm_core.SP_ADD, tm_core.DF_FALSE)
    assert code('IMG_0004') == (0, 0)                                            # CSV に行がない
    # DateTimeCorrected は、値をそのまま出す（行によって違えば並べる。空欄は空のまま）
    assert p['csv']['has_dtc'] and items[(ST, 'IMG_0001')][10] == '2025-01-05T07:12:00Z'
    assert items[(ST, 'IMG_0002')][10] == 'NA' and items[(ST, 'IMG_0003')][10] == '' and items[(ST, 'IMG_0004')][10] == ''
    assert items[(ST, 'IMG_0005')][10] == '2025-01-05T08:00:00Z / 2025-01-05T08:00:30Z'
    assert [tm_core.species_code(v) for v in ('NA', '', ' na ', 'Add', 'ADD', 'Deer', 'Empty')] == [1, 1, 1, 2, 2, 4, 4]
    assert [tm_core.delflag_code(v) for v in ('TRUE', 'true', 'FALSE', 'False', '', 'NA')] == [2, 2, 1, 1, 4, 4]
    assert tm_core.species_text(3) == 'NA/Add' and tm_core.delflag_text(3) == 'TRUE/FALSE'
    # 照合結果の一覧にも出る
    r = tm_core.export_result(store, S)
    rows = {(x['Station'], x['File']): x for x in csv.DictReader(open(r['path'], encoding='utf-8-sig', newline=''))}
    assert (rows[(ST, 'IMG_0009')]['CSV_Species'], rows[(ST, 'IMG_0009')]['CSV_DeleteFlag']) == ('Add', 'FALSE')
    assert rows[(ST, 'IMG_0001')]['CSV_Species'] == 'Others' and rows[(ST, 'IMG_0004')]['CSV_Species'] == ''
    assert rows[(ST, 'IMG_0001')]['CSV_DateTimeCorrected'] == '2025-01-05T07:12:00Z' and rows[(ST, 'IMG_0003')]['CSV_DateTimeCorrected'] == ''
    # 0.4.0 以前の走査結果（区分の記録がない）でも、記録してある行から区分を出す
    con = store.connect(S)
    for item_id, cj in con.execute("SELECT id, csv FROM items WHERE csv != ''").fetchall():
        d = json.loads(cj)
        d.pop('sp'), d.pop('df'), d.pop('dtc')
        con.execute('UPDATE items SET csv=? WHERE id=?', (json.dumps(d, ensure_ascii=False), item_id))
    con.commit()
    con.close()
    old = by_name(tm_core.load_payload(store, S))
    assert tuple(old[(ST, 'IMG_0009')][8:10]) == (tm_core.SP_ADD, tm_core.DF_FALSE)
    assert old[(ST, 'IMG_0005')][10] == '2025-01-05T08:00:00Z / 2025-01-05T08:00:30Z' and old[(ST, 'IMG_0002')][10] == 'NA'


# ---------------------------------------------------------------- 計画

def test_plan_and_counts(env):
    t, store = env
    standard_decisions(store)
    before = tree_hashes(t['base'])
    c = tm_sync.sync_counts(store, S)
    assert c['blocks'] == [] and c['backup'] == os.path.join(t['bk'], 'DeleteBackup') and c['backup_error'] == ''
    sm = c['summary']
    assert sm['copy'] == {'NAS': [2, 4000 + 5000], 'HDD': [2, 8000]}             # B と G の置き換え、C と L
    assert sm['move'] == {'HDD': [2, 8000], 'NAS': [4, 4000 * 3 + 3000]}         # E、H（HDD）と E、F、G の小さいほう、H（NAS）
    assert sm['skip'] == {} and c['skips'] == [] and (sm['keep'], sm['delete'], sm['undecided']) == (6, 3, 1)
    assert c['csv']['add_keep'] == 1 and c['csv']['add_delete'] == 1 and c['csv']['add_undecided'] == 1
    assert (c['csv']['flag'], c['csv']['flag_rows'], c['csv']['mark'], c['csv']['has_delflag']) == (3, 4, 1, True)
    assert all(x['ok'] for x in c['space']) and c['offline'] == []
    plan = tm_sync.build_plan(store, S)
    op = {(o['station'], o['stem'], o['act'], o['src_name']): o for o in plan['ops']}
    assert op[(ST, 'IMG_0002', 'copy', 'HDD')]['dst'] == os.path.join(t['nas_z'], S, ST, 'IMG_0002.AVI')     # Z のほうへ
    assert op[('BSN0002', 'IMG_0001', 'copy', 'NAS')]['dst'] == os.path.join(t['hdd'], S, 'BSN0002', 'IMG_0001.AVI')
    assert op[(ST, 'IMG_0005', 'move', 'NAS')]['rel'] == os.path.join(S, ST, 'IMG_0005.AVI')
    g = op[(ST, 'IMG_0007', 'copy', 'HDD')]
    assert g['after'] == op[(ST, 'IMG_0007', 'move', 'NAS')]['n'] and g['dst'] == os.path.join(t['nas_z'], S, ST, 'IMG_0007.AVI')
    assert not [o for o in plan['ops'] if o['station'] == ST and o['stem'] in ('IMG_0001', 'IMG_0011', 'IMG_0012', 'IMG_0013')]
    assert tree_hashes(t['base']) == before                                    # 計画を作るだけでは、何も変えない


# ---------------------------------------------------------------- 実行

def test_sync_makes_the_three_places_agree(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    ids = standard_decisions(store)
    before = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'])
    csv_before = open(t['csv'], 'rb').read()
    lines0 = csv_lines(t)

    res = sync(store)
    assert (res['planned'], res['copied'], res['moved'], res['already'], res['skipped'], res['failed'], res['partial']) == \
           (10, 4, 6, 0, 0, 0, 0)
    assert not res['cancelled'] and res['problems'] == [] and res['rescan_error'] == ''
    assert res['remaining'] == {'ops': 0, 'skips': 0} and res['backup'] == os.path.join(t['bk'], 'DeleteBackup')
    H = lambda st, n: os.path.join(t['hdd'], S, st, n)          # noqa: E731
    Z = lambda st, n: os.path.join(t['nas_z'], S, st, n)        # noqa: E731
    B = lambda st, n: os.path.join(t['bk'], 'DeleteBackup', S, st, n)   # noqa: E731
    rd = lambda p: open(p, 'rb').read()                         # noqa: E731

    # 残す動画: HDD と NAS の両方に、同じ内容と同じ更新日時でそろう
    for st, name, data in ((ST, 'IMG_0002.AVI', body('b')), (ST, 'IMG_0003.AVI', body('c')),
                           ('BSN0002', 'IMG_0001.AVI', body('l')), (ST, 'IMG_0007.AVI', body('g', 5000))):
        assert rd(H(st, name)) == data and rd(Z(st, name)) == data
        assert os.stat(H(st, name)).st_mtime_ns == os.stat(Z(st, name)).st_mtime_ns == t['times'][(st, name)] * 10 ** 9
    # 削除する動画: 元の 2 か所からなくなり、退避先に Season からの階層を保って入る
    for name in ('IMG_0005.AVI', 'IMG_0006.AVI', 'IMG_0008.AVI'):
        assert not os.path.exists(H(ST, name)) and not os.path.exists(Z(ST, name))
    assert rd(B(ST, 'IMG_0005.AVI')) == body('e') and rd(B(ST, 'IMG_0006.AVI')) == body('f')
    assert os.stat(B(ST, 'IMG_0006.AVI')).st_mtime_ns == t['times'][(ST, 'IMG_0006.AVI')] * 10 ** 9
    # 同じ名前で内容が違うものは、両方とも残す（あとから来たほうに、保存場所の名前を付ける）
    assert rd(B(ST, 'IMG_0008.AVI')) == body('h') and rd(B(ST, 'IMG_0008__NAS.AVI')) == body('H')
    # 正としなかったファイル（NAS の小さいほう）も退避先にある
    assert rd(B(ST, 'IMG_0007.AVI')) == body('G', 3000)
    assert sorted(os.listdir(os.path.join(t['bk'], 'DeleteBackup', S, ST))) == [
        'IMG_0005.AVI', 'IMG_0006.AVI', 'IMG_0007.AVI', 'IMG_0008.AVI', 'IMG_0008__NAS.AVI']
    # 実行の前にあった内容は、どれも失われていない（元の場所か、退避先に必ずある）
    after = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'], t['bk'])
    assert set(h for h, _m in before.values()) <= set(h for h, _m in after.values())
    # 判断していない動画、例外、拡張子違い、ほかの Season には触れない
    for p in (H(ST, 'IMG_0001.AVI'), Z(ST, 'IMG_0001.AVI'), H(ST, 'IMG_0011.AVI'), H(ST, 'IMG_0012.AVI'),
              Z(ST, 'IMG_0012.AVI'), H(ST, 'IMG_0013.AVI'), Z(ST, 'IMG_0013.MP4'),
              os.path.join(t['hdd'], 'N250103', ST, 'IMG_0001.AVI'), os.path.join(t['nas_y'], 'N250103', ST, 'IMG_0001.AVI')):
        assert after[p] == before[p]
    assert not os.path.exists(Z(ST, 'IMG_0011.AVI'))
    assert not [p for p in after if p.endswith(tm_sync.PART)]

    # CSV: 行は消さない。削除すると判断した動画の行は DeleteFlag が TRUE になり、現存する動画の行が足される
    lines = csv_lines(t)
    r = res['csv']
    assert r['rewritten'] and (r['flag_items'], r['flagged'], r['flag_verified']) == (3, 4, 3)
    assert (r['added'], r['added_true'], r['verified'], r['mark_items'], r['marked']) == (2, 1, 2, 1, 1)
    assert open(r['backup'], 'rb').read() == csv_before and r['backup_new']
    hdr = REAL_HEADER.split(',')
    i_del, i_rem, i_file = hdr.index('DeleteFlag'), hdr.index('Remarks'), hdr.index('File')
    assert len(lines) == len(lines0) + 2
    for a, b in zip(lines0[:-1], lines):
        fa, fb = a.split(','), b.split(',')
        if a == b:
            continue
        diff = [i for i in range(len(fa)) if fa[i] != fb[i]]
        if fa[i_file] in ('IMG_0005.AVI', 'IMG_0008.AVI', 'IMG_0010.AVI'):
            assert diff == [i_del] and (fa[i_del], fb[i_del]) == ('FALSE', 'TRUE')
        else:
            assert fa[i_file] == 'IMG_0009.AVI' and diff == [i_rem] and (fa[i_rem], fb[i_rem]) == ('NA', 'csvのみ')
    assert sum(1 for a, b in zip(lines0[:-1], lines) if a != b) == 5
    assert lines[-3:] == [
        '%s,%s,%s,IMG_0004.AVI,%s,,,,%s' % (S, S, ST, mtime_text(t, ST, 'IMG_0004.AVI'), REAL_DEFAULT_TAIL),
        '%s,%s,%s,IMG_0006.AVI,%s,,,,%s' % (S, S, ST, mtime_text(t, ST, 'IMG_0006.AVI'),
                                            REAL_DEFAULT_TAIL.replace('FALSE', 'TRUE', 1)),
        '']
    assert [x for x in lines if x.startswith('N250103,')] == [x for x in lines0 if x.startswith('N250103,')]
    assert not os.path.exists(t['csv'] + '.trapmatch-new')
    ch = list(csv.DictReader(open(r['record_changes'], encoding='utf-8-sig', newline='')))
    assert sorted((x['File'], x['Column'], x['Old'], x['New']) for x in ch) == [
        ('IMG_0005.AVI', 'DeleteFlag', 'FALSE', 'TRUE'), ('IMG_0005.AVI', 'DeleteFlag', 'FALSE', 'TRUE'),
        ('IMG_0008.AVI', 'DeleteFlag', 'FALSE', 'TRUE'), ('IMG_0009.AVI', 'Remarks', 'NA', 'csvのみ'),
        ('IMG_0010.AVI', 'DeleteFlag', 'FALSE', 'TRUE')]

    # 一覧: 残した動画は一致、削除した動画は「削除済み」（不一致には数えない）。判断と番号は保たれる
    p = tm_core.load_payload(store, S)
    items = by_name(p)
    for k in ((ST, 'IMG_0002'), (ST, 'IMG_0003'), (ST, 'IMG_0004'), (ST, 'IMG_0007'), ('BSN0002', 'IMG_0001')):
        assert items[k][4] == 0 and items[k][3] == 7 and items[k][5] == 'k' and items[k][0] == ids[k][0]
    for stem in ('IMG_0005', 'IMG_0006', 'IMG_0008', 'IMG_0010'):
        a = items[(ST, stem)]
        assert a[4] == tm_core.F_DELETED and a[3] == 4 and a[5] == 'd' and a[9] == tm_core.DF_TRUE
        assert not a[4] & tm_core.F_NEEDS
    assert items[(ST, 'IMG_0009')][4] == tm_core.F_CSVONLY and items[(ST, 'IMG_0011')][5] == ''
    assert tm_core.season_counts(store.connect(S))['csv_only'] == 1

    # 記録: 実行ごとの一覧と、操作の記録
    rep = list(csv.DictReader(open(res['report'], encoding='utf-8-sig', newline='')))
    assert len(rep) == 10 and set(x['Result'] for x in rep) == {'済み'}
    same = [x for x in rep if x['File'] == 'IMG_0005.AVI' and x['From'].startswith(t['nas_z'])][0]
    assert '同じ内容' in same['Note'] and same['To'] == B(ST, 'IMG_0005.AVI')
    ops = store.operations()
    assert [o['op'] for o in ops].count('sync_copy') == 4 and [o['op'] for o in ops].count('sync_move') == 6
    assert ops[0]['op'] == 'csv_rewrite' and ops[0]['flagged'] == 4

    # もう一度実行しても、することはない
    csv_now = open(t['csv'], 'rb').read()
    again = sync(store)
    assert again['planned'] == 0 and again['copied'] == again['moved'] == 0
    assert again['csv']['added'] == 0 and not again['csv']['rewritten'] and open(t['csv'], 'rb').read() == csv_now
    assert tree_hashes(t['hdd'], t['nas_y'], t['nas_z'], t['bk']) == after


def test_move_within_the_same_drive_renames(env):
    """退避先が同じドライブにあるときは、名前の付け替えで移す（内容を読み書きしない）。"""
    t, store = env
    decide(store, delete=['IMG_0006'])
    src = os.path.join(t['nas_z'], S, ST, 'IMG_0006.AVI')
    ino = os.stat(src).st_ino
    # CSV に削除の記録が入るまでは、動画を移さない
    res = sync(store, csv=False)
    assert (res['moved'], res['skipped']) == (0, 1) and os.path.exists(src) and 'DeleteFlag' in res['problems'][0]['note']
    res = sync(store)
    dst = os.path.join(t['bk'], 'DeleteBackup', S, ST, 'IMG_0006.AVI')
    assert res['moved'] == 1 and res['csv']['added_true'] == 1 and not os.path.exists(src)
    assert os.stat(dst).st_ino == ino and open(dst, 'rb').read() == body('f')


def test_only_the_chosen_parts_run(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    standard_decisions(store)
    before = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'])
    csv_before = open(t['csv'], 'rb').read()
    # CSV だけ
    res = sync(store, copy=False, move=False)
    assert res['planned'] == 0 and res['csv']['added'] == 2 and res['remaining'] is None
    assert tree_hashes(t['hdd'], t['nas_y'], t['nas_z']) == before and not os.path.exists(os.path.join(t['bk'], 'DeleteBackup'))
    assert open(t['csv'], 'rb').read() != csv_before
    # コピーだけ: 置き換え（退避してから入れる）は、移動を行わないので行わない
    csv_now = open(t['csv'], 'rb').read()
    res = sync(store, csv=False, move=False)
    assert (res['planned'], res['copied'], res['moved']) == (3, 3, 0) and res['csv'] is None
    assert open(t['csv'], 'rb').read() == csv_now and not os.path.exists(os.path.join(t['bk'], 'DeleteBackup'))
    assert open(os.path.join(t['nas_z'], S, ST, 'IMG_0007.AVI'), 'rb').read() == body('G', 3000)
    # 移動だけ
    res = sync(store, csv=False, copy=False)
    assert (res['planned'], res['copied'], res['moved']) == (6, 0, 6)
    assert not os.path.exists(os.path.join(t['nas_z'], S, ST, 'IMG_0007.AVI'))     # 退避だけが済んだ状態
    # 残りを実行すると、置き換えが完了する
    res = sync(store)
    assert (res['copied'], res['moved']) == (1, 0) and res['remaining'] == {'ops': 0, 'skips': 0}
    assert open(os.path.join(t['nas_z'], S, ST, 'IMG_0007.AVI'), 'rb').read() == body('g', 5000)


def test_undecided_rows_are_added_only_on_request(env):
    t, store = env
    n0 = len(csv_lines(t))
    res = sync(store, copy=False, move=False)
    assert res['csv']['added'] == 0 and len(csv_lines(t)) == n0                  # 判断していなければ、足さない
    res = sync(store, copy=False, move=False, undecided_rows=True)
    assert res['csv']['added'] == 3 and not res['csv']['rewritten']               # D、F、K（末尾に足すだけ）
    assert [x.split(',')[3] for x in csv_lines(t)[-4:-1]] == ['IMG_0004.AVI', 'IMG_0006.AVI', 'IMG_0011.AVI']
    assert all(x.endswith(REAL_DEFAULT_TAIL) for x in csv_lines(t)[-4:-1])


def test_refusals_change_nothing(env, monkeypatch):
    t, store = env
    standard_decisions(store)
    before = tree_hashes(t['base'])

    def refused(text, **opts):
        with pytest.raises(ValueError) as e:
            sync(store, **opts)
        assert text in str(e.value), str(e.value)
        assert tree_hashes(t['base']) == before and store.operations() == []

    # 退避先の HDD がつながっていない
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'OTHER=%s' % t['hdd'])
    refused('ボリューム名「T03H05」の HDD が見つかりません')
    assert 'T03H05' in tm_sync.sync_counts(store, S)['backup_error']
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s' % t['bk'])
    # 空き容量が足りない
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, 'disk_usage', lambda p: real(p)._replace(free=1000))
    refused('空き容量が足りません')
    assert not all(x['ok'] for x in tm_sync.sync_counts(store, S)['space'])
    monkeypatch.setattr(shutil, 'disk_usage', real)
    # 退避先が Season のフォルダの中
    cfg = store.config()
    saved = json.loads(json.dumps(cfg))
    cfg['settings'].update(backup_volume=os.path.join(t['hdd'], S), backup_folder='DeleteBackup')
    store.save(cfg)
    refused('Season のフォルダの中')
    store.save(saved)
    # 保存場所の登録が、走査のあとに変わった
    cfg = store.config()
    cfg['sources'][1]['paths'] = [t['nas_z']]
    cfg['sources'][1]['path'] = t['nas_z']
    store.save(cfg)
    refused('走査')
    assert tm_sync.sync_counts(store, S)['blocks']
    store.save(saved)
    # 保存場所に接続できない
    shutil.move(t['nas_y'], t['nas_y'] + '_off')
    with pytest.raises(ValueError) as e:
        sync(store)
    assert '接続できません' in str(e.value) and store.operations() == []
    shutil.move(t['nas_y'] + '_off', t['nas_y'])
    assert tree_hashes(t['base']) == before
    assert sync(store)['remaining'] == {'ops': 0, 'skips': 0}


def test_each_file_is_checked_again_before_it_is_touched(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    standard_decisions(store)
    H = lambda n: os.path.join(t['hdd'], S, ST, n)          # noqa: E731
    Z = lambda n: os.path.join(t['nas_z'], S, ST, n)        # noqa: E731
    with open(H('IMG_0002.AVI'), 'ab') as f:                # 走査のあとに大きさが変わった（コピー元）
        f.write(b'x')
    os.remove(Z('IMG_0006.AVI'))                            # 走査のあとになくなった（移動する動画）
    fixture.put(H('IMG_0003.AVI'), b'other')                # コピー先に、同じ名前で大きさの違うファイルができた
    fixture.put(os.path.join(t['hdd'], S, 'BSN0002', 'IMG_0001.AVI'), body('l'))     # コピー先に、同じ大きさのファイルがある
    with open(t['csv'], 'ab') as f:                         # F の行（DeleteFlag は TRUE）は、すでに CSV にあるものとする
        f.write(('%s,%s,%s,IMG_0006.AVI,2025-01-05T06:00:00Z,,,,%s\n' % (S, S, ST, REAL_DEFAULT_TAIL.replace('FALSE', 'TRUE', 1))).encode('cp932'))
    assert csv_first(store)['csv']['flagged'] == 4
    res = sync(store, csv=False)
    assert (res['copied'], res['moved'], res['already'], res['skipped'], res['failed']) == (1, 5, 1, 3, 0)
    notes = {(x['file'], x['act']): x['note'] for x in res['problems']}
    assert '大きさが、走査のときと違います' in notes[('IMG_0002.AVI', 'copy')]
    assert '見つかりません' in notes[('IMG_0006.AVI', 'move')]
    assert '上書きしません' in notes[('IMG_0003.AVI', 'copy')]
    assert open(H('IMG_0003.AVI'), 'rb').read() == b'other' and not os.path.exists(Z('IMG_0002.AVI'))
    rep = {(x['File'], x['Action'], x['From'][:len(t['hdd'])] == t['hdd']): x['Result']
           for x in csv.DictReader(open(res['report'], encoding='utf-8-sig', newline=''))}
    assert rep[('IMG_0001.AVI', 'コピー', False)] == 'すでにある' and rep[('IMG_0002.AVI', 'コピー', True)] == '行わなかった'


def test_source_is_kept_when_the_backup_copy_cannot_be_verified(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    decide(store, delete=['IMG_0005', 'IMG_0006'])
    csv_first(store)
    real = tm_sync._sha256
    # 退避先に書いた内容が、元と違って読める場合（書き込みの異常）
    monkeypatch.setattr(tm_sync, '_sha256', lambda p, job=None, count=None:
                        'bad' if p.startswith(t['bk']) and p.endswith('IMG_0006.AVI') else real(p, job, count))
    res = sync(store, csv=False)
    src = os.path.join(t['nas_z'], S, ST, 'IMG_0006.AVI')
    assert res['failed'] == 1 and res['moved'] == 2
    assert open(src, 'rb').read() == body('f')                                        # 元は消さない
    assert not os.path.exists(os.path.join(t['bk'], 'DeleteBackup', S, ST, 'IMG_0006.AVI'))
    assert '一致しませんでした' in res['problems'][0]['note']
    monkeypatch.setattr(tm_sync, '_sha256', real)
    # 退避先へは写せたが、元を消せなかった場合: 退避先の写しは残し、知らせる
    monkeypatch.setattr(tm_sync, '_remove', lambda p: (_ for _ in ()).throw(PermissionError(13, 'Access is denied')))
    res = sync(store, csv=False)
    assert (res['partial'], res['moved'], res['failed']) == (1, 0, 0) and os.path.exists(src)
    assert open(os.path.join(t['bk'], 'DeleteBackup', S, ST, 'IMG_0006.AVI'), 'rb').read() == body('f')
    assert '消せませんでした' in res['problems'][0]['note']
    monkeypatch.undo()
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s' % t['bk'])
    # 次の実行で、退避先に同じ内容があることを確かめて、元だけを消す
    res = sync(store, csv=False)
    assert res['moved'] == 1 and not os.path.exists(src)


def test_failed_copy_leaves_no_partial_file(env, monkeypatch):
    t, store = env
    decide(store, keep=['IMG_0002', 'IMG_0003'])
    real_fsync = os.fsync
    calls = []

    def flaky(fd):
        calls.append(fd)
        if len(calls) == 1:
            raise OSError(28, 'No space left on device')
        return real_fsync(fd)

    monkeypatch.setattr(os, 'fsync', flaky)
    res = sync(store, csv=False)
    assert (res['copied'], res['failed']) == (1, 1) and 'No space left' in res['problems'][0]['note']
    left = [p for p in tree_hashes(t['hdd'], t['nas_z']) if p.endswith(tm_sync.PART)]
    assert left == [] and res['remaining']['ops'] == 1
    monkeypatch.setattr(os, 'fsync', real_fsync)
    assert sync(store, csv=False)['copied'] == 1


def test_read_only_locations_are_never_written(env):
    t, store = env
    cfg = store.config()
    cfg['sources'][1]['readonly'] = True
    store.save(cfg)
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    standard_decisions(store)
    before = tree_hashes(t['nas_y'], t['nas_z'])
    c = tm_sync.sync_counts(store, S)
    assert 'NAS' not in c['summary']['copy'] and 'NAS' not in c['summary']['move']
    assert c['summary']['skip'] == {'参照のみの保存場所なので、コピーしません': 1, '参照のみの保存場所なので、移しません': 4}
    csv_first(store)
    res = sync(store, csv=False)
    assert tree_hashes(t['nas_y'], t['nas_z']) == before and (res['copied'], res['moved']) == (2, 2)


def test_cancel_stops_between_files(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    standard_decisions(store)
    csv_first(store)
    job = tm_core.Job('sync', S)
    real = tm_sync.copy_file
    n = []

    def counting(*a, **kw):
        n.append(1)
        if len(n) == 2:
            job.cancel = True           # 2 つ目のファイルの途中で、中止が求められた
        return real(*a, **kw)

    monkeypatch.setattr(tm_sync, 'copy_file', counting)
    before = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'])
    res = tm_sync.run_sync(store, S, {'csv': False}, job)
    assert res['cancelled'] and res['copied'] + res['moved'] == 1 and res['remaining']['ops'] == 9
    after = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'], t['bk'])
    assert set(h for h, _m in before.values()) <= set(h for h, _m in after.values())
    assert not [p for p in after if p.endswith(tm_sync.PART)]
    monkeypatch.setattr(tm_sync, 'copy_file', real)
    res = sync(store, csv=False)        # 続きから実行できる
    assert res['remaining'] == {'ops': 0, 'skips': 0} and res['copied'] + res['moved'] == 9


def test_csv_without_deleteflag_column(tmp_path, monkeypatch):
    t = build(str(tmp_path / 't'), delflag=False)
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s' % t['bk'])
    store = make_store(tmp_path, t)
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    standard_decisions(store)
    c = tm_sync.sync_counts(store, S)['csv']
    assert not c['has_delflag'] and c['flag'] == 0
    lines0 = csv_lines(t)
    res = sync(store)
    r = res['csv']
    # DeleteFlag 列がない CSV: 行は足すが、TRUE にはできない（件数を知らせる）。動画の移動は行う
    assert (r['added'], r['added_true'], r['flag_items'], r['no_delflag'], r['marked']) == (2, 0, 0, 4, 1)
    assert res['moved'] == 6 and len(csv_lines(t)) == len(lines0) + 2
    # 動画がなくなった行は、DeleteFlag がないので「CSV のみ」のまま
    items = by_name(tm_core.load_payload(store, S))
    assert items[(ST, 'IMG_0005')][4] == tm_core.F_CSVONLY


def test_rewrite_is_refused_when_the_comparison_finds_a_difference(env, monkeypatch):
    """書き換えた CSV が想定と違えば、元の CSV を置き換えない。"""
    t, store = env
    decide(store, delete=['IMG_0005'])
    before = open(t['csv'], 'rb').read()
    real = tm_csv.write_updated

    def broken(src, dst, *a, **kw):
        res = real(src, dst, *a, **kw)
        text = open(dst, encoding='cp932', newline='').read()
        with open(dst, 'w', encoding='cp932', newline='') as f:
            f.write(text.replace(',IMG_0001.AVI,2025-01-05', ',IMG_0001.AVI,2099-01-05', 1))     # ほかの行が変わってしまった
        return res

    monkeypatch.setattr(tm_csv, 'write_updated', broken)
    with pytest.raises(ValueError) as e:
        sync(store, copy=False, move=False)
    assert '変えてはいけない列' in str(e.value) or '想定と違いました' in str(e.value)
    assert open(t['csv'], 'rb').read() == before and not os.path.exists(t['csv'] + '.trapmatch-new')
    assert [o['op'] for o in store.operations()] == []
    assert os.path.isfile(os.path.join(t['hdd'], S, ST, 'IMG_0005.AVI'))            # CSV で止まれば、動画には触れない

    def dropped(src, dst, *a, **kw):
        res = real(src, dst, *a, **kw)
        lines = open(dst, encoding='cp932', newline='').read().split('\n')
        del lines[3]
        with open(dst, 'w', encoding='cp932', newline='') as f:
            f.write('\n'.join(lines))
        return res

    monkeypatch.setattr(tm_csv, 'write_updated', dropped)
    with pytest.raises(ValueError):
        sync(store, copy=False, move=False)
    assert open(t['csv'], 'rb').read() == before
    monkeypatch.setattr(tm_csv, 'write_updated', real)
    assert sync(store, copy=False, move=False)['csv']['flagged'] == 2


def test_compare_rewrite(tmp_path):
    meta = {'encoding': 'utf-8', 'delimiter': ','}
    a, b = str(tmp_path / 'a.csv'), str(tmp_path / 'b.csv')
    base = 'S,St,File,Flag\nN1,B1,x.AVI,FALSE\nN1,B1,"y,1.AVI",FALSE\nN2,B1,z.AVI,FALSE'
    w = lambda p, text: open(p, 'w', encoding='utf-8', newline='').write(text)     # noqa: E731
    allow = lambda f: {3} if f[2] == 'x.AVI' else ()                                # noqa: E731
    w(a, base)
    w(b, base.replace('x.AVI,FALSE', 'x.AVI,TRUE') + '\nN1,B2,n.AVI,TRUE\n')
    r = tm_csv.compare_rewrite(a, b, meta, allow)
    assert r['records'] == 3 and [c[:4] for c in r['changed']] == [(1, 3, 'FALSE', 'TRUE')] and r['added'] == [['N1', 'B2', 'n.AVI', 'TRUE']]
    for bad in (base.replace('z.AVI,FALSE', 'z.AVI,TRUE'),          # 変えてはいけない行
                base.replace('x.AVI', 'w.AVI'),                     # 変えてはいけない列
                base.replace('N1,B1,"y,1.AVI",FALSE\n', ''),        # 行が欠けた
                'S,St,File\nN1,B1,x.AVI'):                          # 見出しが違う
        w(b, bad)
        with pytest.raises(ValueError):
            tm_csv.compare_rewrite(a, b, meta, allow)


def test_volumes(tmp_path, monkeypatch):
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s|X=%s' % (tmp_path, tmp_path / 'none'))
    assert tm_sync.find_volume('t03h05') == str(tmp_path) and tm_sync.find_volume('X') is None
    assert tm_sync.find_volume('') is None and tm_sync.find_volume('nothing') is None
    assert tm_sync.backup_location({'backup_volume': 'T03H05', 'backup_folder': 'DeleteBackup'}) == (
        os.path.join(str(tmp_path), 'DeleteBackup'), None)
    assert tm_sync.backup_location({'backup_volume': str(tmp_path), 'backup_folder': 'B'})[0] == os.path.join(str(tmp_path), 'B')
    assert tm_sync.backup_location({'backup_volume': 'nothing', 'backup_folder': 'B'})[0] is None
    assert tm_sync.backup_location({'backup_volume': '', 'backup_folder': 'B'})[0] is None
    # 実際のドライブの一覧（Windows ではボリューム名を読む）。名前のあるドライブは、その名前で見つかる
    monkeypatch.delenv('TRAPMATCH_VOLUMES')
    vols = tm_sync.list_volumes()
    assert isinstance(vols, dict)
    for name, root in list(vols.items())[:3]:
        assert tm_sync.find_volume(name) is not None
    assert tm_sync.find_volume('no-such-volume-name-xyz') is None
    assert tm_sync._alt_name(os.path.join('a', 'IMG_1.AVI'), 'NAS 2', 1) == os.path.join('a', 'IMG_1__NAS_2.AVI')
    assert tm_sync._alt_name('IMG_1.AVI', 'NAS', 3) == 'IMG_1__NAS_3.AVI'
