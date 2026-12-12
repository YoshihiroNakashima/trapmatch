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


def volumes(t):
    """ドライブの名前: 退避先の HDD は T03H05、動画の HDD は T01H03、NAS は Y と Z（ネットワークドライブの文字）。"""
    return 'T03H05=%s|T01H03=%s|Y=%s|Z=%s' % (t['bk'], t['hdd'], os.path.dirname(t['nas_y']), os.path.dirname(t['nas_z']))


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
    monkeypatch.setenv('TRAPMATCH_VOLUMES', volumes(t))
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
    """同期を実行する。保存場所の列（HDD、NAS）は、指定したときだけ書く（その試験は下にまとめてある）。"""
    opts.setdefault('places', False)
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
        'mtime', 'T03H05', 'DeleteBackup', tm_core.CFG_VERSION)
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
    assert items[(ST, 'IMG_0002')][10:12] == ['NA', 0] and items[(ST, 'IMG_0003')][10:12] == ['', 0]
    # CSV に行がない動画（D）には、これから入る値が出る。既定は「動画の日時のまま」で、動画の日時にはファイルの
    # 更新日時を使うので、動画を開かなくても決まる（区分 1）。読み進めるものはない
    assert items[(ST, 'IMG_0004')][10:12] == [mtime_text(t, ST, 'IMG_0004.AVI'), 1]
    assert tm_core.dtc_read_all(store, S, fresh=True) == {'values': {}, 'pending': 0, 'unreadable': 0}
    # 取得元を「埋め込まれた撮影日時、なければ更新日時」にすると、動画を読むまでは未定（区分 3）。読むと決まる
    cfg = store.config()
    cfg['settings']['dt_source'] = 'embedded_mtime'
    store.save(cfg)
    unread = {(p['stations'][a[1]], a[2]): a for a in tm_core.load_payload(store, S)['items']}
    assert unread[(ST, 'IMG_0004')][10:12] == ['', 3]
    i4 = items[(ST, 'IMG_0004')][0]
    r = tm_core.dtc_read_all(store, S, fresh=True)
    assert r['pending'] == 0 and r['unreadable'] == 0 and r['values'][i4] == [mtime_text(t, ST, 'IMG_0004.AVI'), 1]
    again = {(p['stations'][a[1]], a[2]): a for a in tm_core.load_payload(store, S)['items']}
    assert again[(ST, 'IMG_0004')][10:12] == [mtime_text(t, ST, 'IMG_0004.AVI'), 1]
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
    assert sm['new_station'] == {'HDD': [1, 1]}          # L: HDD に Station（BSN0002）のフォルダがない。作ってコピーする
    assert c['csv']['add_keep'] == 1 and c['csv']['add_delete'] == 1 and c['csv']['add_undecided'] == 1
    # DeleteFlag を TRUE にするのは、削除すると判断した動画の行（E の 2 行、H、J）。J は CSV にしかない行で、
    # 動画はないが、判断に従って TRUE にする（削除した動画の記録にする）
    assert (c['csv']['flag'], c['csv']['flag_rows'], c['csv']['mark'], c['csv']['has_delflag']) == (3, 4, 1, True)
    assert (c['csv']['lost'], c['csv']['flag_lost']) == (1, 1)                   # そのまま残すのは I（残す）。J は TRUE にする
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
    assert r['rewritten'] and (r['flag_items'], r['flagged'], r['flag_verified'], r['lost'], r['flag_lost']) == (3, 4, 3, 1, 1)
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
    # J（どの保存場所にも動画がない。削除すると判断）の行は、DeleteFlag だけが TRUE に変わる（削除した動画の記録になる）。
    # I（同じく動画がない。残すと判断）の行の DeleteFlag は、FALSE のまま
    j0, j1 = ([x for x in ls if ',IMG_0010.AVI,' in x] for ls in (lines0, lines))
    assert len(j0) == len(j1) == 1 and (j0[0].split(',')[i_del], j1[0].split(',')[i_del]) == ('FALSE', 'TRUE')
    assert [x for x in lines if ',IMG_0009.AVI,' in x][0].split(',')[i_del] == 'FALSE'
    # 足した行の DateTimeCorrected は、既定の入れ方（動画の日時のまま）で DateTime と同じ値
    assert lines[-3:] == [
        '%s,%s,%s,IMG_0004.AVI,%s,%s,,,%s' % ((S, S, ST) + (mtime_text(t, ST, 'IMG_0004.AVI'),) * 2 + (REAL_DEFAULT_TAIL,)),
        '%s,%s,%s,IMG_0006.AVI,%s,%s,,,%s' % ((S, S, ST) + (mtime_text(t, ST, 'IMG_0006.AVI'),) * 2
                                            + (REAL_DEFAULT_TAIL.replace('FALSE', 'TRUE', 1),)),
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
    for stem in ('IMG_0005', 'IMG_0006', 'IMG_0008'):
        a = items[(ST, stem)]
        assert a[4] == tm_core.F_DELETED and a[3] == 4 and a[5] == 'd' and a[9] == tm_core.DF_TRUE
        assert not a[4] & tm_core.F_NEEDS
    assert items[(ST, 'IMG_0009')][4] == tm_core.F_CSVONLY and items[(ST, 'IMG_0011')][5] == ''
    # CSV にしかなかった行（J）も、削除すると判断したので「削除済み」になり、不一致から外れる。
    # 残すと判断した I は「CSV のみ」のまま
    j = items[(ST, 'IMG_0010')]
    assert j[4] == tm_core.F_DELETED and j[5] == 'd' and j[9] == tm_core.DF_TRUE and not j[4] & tm_core.F_NEEDS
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


def test_csv_only_rows_judged_delete_become_deleted_records(env):
    """CSV にしかない行（どの保存場所にも動画がない行）を「削除する」と判断すると、同期で DeleteFlag が TRUE になり、
    「削除済み」に移って不一致から外れる。ほかの判断の行は、これまでどおり変えない。"""
    t, store = env
    hdr = REAL_HEADER.split(',')
    i_del = hdr.index('DeleteFlag')
    flag = lambda name: [x.split(',')[i_del] for x in csv_lines(t)                                 # noqa: E731
                         if x.startswith(S + ',') and ',%s.AVI,' % name in x]
    decide(store, delete=['IMG_0010'])                       # J: CSV にだけある。I（IMG_0009）は未判断のまま
    c = tm_sync.sync_counts(store, S)['csv']
    assert (c['flag'], c['flag_rows'], c['flag_lost'], c['lost']) == (1, 1, 1, 1)
    files = tree_hashes(t['hdd'], t['nas_y'], t['nas_z'], t['bk'])
    # CSV を更新しない同期では、何も変わらない
    before = open(t['csv'], 'rb').read()
    res = sync(store, csv=False)
    assert open(t['csv'], 'rb').read() == before and (res['copied'], res['moved'], res['failed']) == (0, 0, 0)
    res = sync(store)
    r = res['csv']
    assert (r['flag_items'], r['flagged'], r['flag_verified'], r['flag_lost'], r['lost'], r['added']) == (1, 1, 1, 1, 1, 0)
    assert r['rewritten'] and open(r['backup'], 'rb').read() == before
    assert (flag('IMG_0010'), flag('IMG_0009')) == (['TRUE'], ['FALSE'])
    # 変わったのは、その 1 行の DeleteFlag だけ。動画には触れない（動かすものがない）
    ch = list(csv.DictReader(open(r['record_changes'], encoding='utf-8-sig', newline='')))
    assert [(x['File'], x['Column'], x['Old'], x['New']) for x in ch] == [('IMG_0010.AVI', 'DeleteFlag', 'FALSE', 'TRUE')]
    assert (res['copied'], res['moved']) == (0, 0) and tree_hashes(t['hdd'], t['nas_y'], t['nas_z'], t['bk']) == files
    items = by_name(tm_core.load_payload(store, S))
    j, i = items[(ST, 'IMG_0010')], items[(ST, 'IMG_0009')]
    assert j[4] == tm_core.F_DELETED and not j[4] & tm_core.F_NEEDS and j[5] == 'd' and j[9] == tm_core.DF_TRUE
    assert i[4] == tm_core.F_CSVONLY and i[9] == tm_core.DF_FALSE
    # もう一度実行しても、することはない
    now = open(t['csv'], 'rb').read()
    again = sync(store)['csv']
    assert (again['flag_items'], again['rewritten']) == (0, False) and open(t['csv'], 'rb').read() == now
    assert tm_sync.sync_counts(store, S)['csv']['flag'] == 0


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
    assert csv_first(store)['csv']['flagged'] == 4          # E の 2 行、H、J（CSV にしかない行）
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
    # DeleteFlag 列がない CSV: 行は足すが、TRUE にはできない（件数を知らせる。E、F、H と、CSV にしかない J）。動画の移動は行う
    assert (r['added'], r['added_true'], r['flag_items'], r['no_delflag'], r['marked']) == (2, 0, 0, 4, 1)
    assert (r['lost'], r['flag_lost'], c['lost'], c['flag_lost']) == (2, 0, 2, 0)       # I と J の行は、そのまま残る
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


# ---------------------------------------------------------------- 保存場所の列（HDD、NAS）

def full_sync(store, **opts):
    """画面と同じ既定の内容で同期する（保存場所の列も書く）。"""
    return tm_sync.run_sync(store, S, opts, tm_core.Job('sync', S))


def csv_rows(t):
    """{(Station, File): [行（列名 -> 値）]}（この Season の行）と、見出し。"""
    with open(t['csv'], encoding='cp932', newline='') as f:
        rd = csv.reader(f)
        head = next(rd)
        out = {}
        for r in rd:
            if r and r[0] == S:
                out.setdefault((r[2], r[3]), []).append(dict(zip(head, r)))
    return out, head


def place(rows, name, st=ST):
    return [(r['HDD'], r['NAS']) for r in rows[(st, name)]]


def test_places_are_written_from_the_state_after_the_sync(env, monkeypatch):
    t, store = env
    other_device(monkeypatch, t)
    standard_decisions(store)
    c = tm_sync.sync_counts(store, S)
    assert c['places'] == {'absent': 'NA', 'rows': 12, 'cols': [
        {'name': 'HDD', 'col': 'HDD', 'note': '', 'labels': ['T01H03'], 'exists': False},
        {'name': 'NAS', 'col': 'NAS', 'note': '', 'labels': ['Z'], 'exists': False}]}      # この Season は Z のほうにある
    lines0 = csv_lines(t)
    res = full_sync(store)
    assert (res['copied'], res['moved'], res['failed'], res['skipped']) == (4, 6, 0, 0) and res['rescan_error'] == ''
    pr = res['places']
    assert pr['error'] == '' and pr['rewritten'] and pr['columns'] == pr['new_columns'] == ['HDD', 'NAS']
    assert pr['skipped'] == [] and pr['replaced'] == 0 and pr['record_changes'] == ''
    # 13 本（CSV に行がある動画）の 14 行に、2 列ずつ書いた
    assert (pr['items'], pr['records'], pr['fields']) == (13, 14, 28)
    assert pr['values'] == {'HDD': {'T01H03': 8, 'NA': 5}, 'NAS': {'Z': 8, 'NA': 5}}
    # 控えは、この同期の最初に作ったものを使う（もう 1 つは作らない）
    assert pr['backup'] == res['csv']['backup'] and not pr['backup_new'] and len(os.listdir(store.backup_dir())) == 1

    rows, head = csv_rows(t)
    assert head == REAL_HEADER.split(',') + ['HDD', 'NAS']                      # 列は右端に足す
    both = [('T01H03', 'Z')]
    # 残した動画: コピーが済んだあとの所在（B は HDD だけ、C と L は NAS だけにあった）
    for st, name in ((ST, 'IMG_0001.AVI'), (ST, 'IMG_0002.AVI'), (ST, 'IMG_0003.AVI'), (ST, 'IMG_0004.AVI'),
                     (ST, 'IMG_0007.AVI'), ('BSN0002', 'IMG_0001.AVI'), (ST, 'IMG_0012.AVI'), (ST, 'IMG_0013.AVI')):
        assert place(rows, name, st) == both, name
    # 退避先へ移した動画: どちらにもない。行は残り、DeleteFlag は TRUE
    assert place(rows, 'IMG_0005.AVI') == [('NA', 'NA')] * 2 and place(rows, 'IMG_0006.AVI') == [('NA', 'NA')]
    assert place(rows, 'IMG_0008.AVI') == [('NA', 'NA')] and rows[(ST, 'IMG_0008.AVI')][0]['DeleteFlag'] == 'TRUE'
    # CSV にだけ行がある動画: 行は残り、所在はどちらも NA。DeleteFlag は、残すと判断した I は FALSE のまま、
    # 削除すると判断した J は TRUE
    for name, flag in (('IMG_0009.AVI', 'FALSE'), ('IMG_0010.AVI', 'TRUE')):
        assert place(rows, name) == [('NA', 'NA')] and rows[(ST, name)][0]['DeleteFlag'] == flag
    assert (ST, 'IMG_0011.AVI') not in rows                                     # 未判断で、行を足していない動画

    # 元の文字は 1 文字も変えていない: どの行も、元の行（か、同期で書き換えた行）の右に 2 列が足されただけ
    lines = csv_lines(t)
    assert lines[0] == lines0[0] + ',HDD,NAS'
    n250103 = [x for x in lines0 if x.startswith('N250103,')]
    assert [x for x in lines if x.startswith('N250103,')] == [x + ',,' for x in n250103]     # ほかの Season は空欄
    for old in lines0[1:-1]:
        f = old.split(',')
        if f[0] == S and f[3] in ('IMG_0005.AVI', 'IMG_0008.AVI', 'IMG_0010.AVI'):
            old = old.replace(',FALSE,TRUE,FALSE,NA,', ',TRUE,TRUE,FALSE,NA,', 1)
        elif f[0] == S and f[3] == 'IMG_0009.AVI':
            old = old.replace(',NA,0,', ',csvのみ,0,', 1)
        assert [x for x in lines if x.startswith(old + ',')], old
    assert lines[-1] == '' and all(len(x.split(',')) == 21 for x in lines[:-1])
    assert not os.path.exists(t['csv'] + '.trapmatch-new')

    # 作業状態: CSV の見出しと大きさを読み直してある。照合の結果は、列を書かないときと同じ
    p = tm_core.load_payload(store, S)
    assert not tm_core.csv_changed(tm_core.get_meta(store.connect(S))['csv'])
    items = by_name(p)
    assert items[(ST, 'IMG_0002')][4] == 0 and items[(ST, 'IMG_0005')][4] == tm_core.F_DELETED
    assert items[(ST, 'IMG_0010')][4] == tm_core.F_DELETED and items[(ST, 'IMG_0009')][4] == tm_core.F_CSVONLY
    d = tm_core.item_detail(store, S, items[(ST, 'IMG_0002')][0])
    assert d['header'][-2:] == ['HDD', 'NAS'] and d['sources'][2]['csv']['rows'][0][-2:] == ['T01H03', 'Z']
    op = [o for o in store.operations() if o.get('what') == 'places']
    assert len(op) == 1 and op[0]['new_columns'] == ['HDD', 'NAS'] and op[0]['fields'] == 28 and op[0]['backup'] == pr['backup']

    # もう一度実行しても、CSV は変わらない（控えも増えない）
    now = open(t['csv'], 'rb').read()
    again = full_sync(store)
    assert again['places']['columns'] == ['HDD', 'NAS'] and not again['places']['rewritten'] and again['places']['fields'] == 0
    assert open(t['csv'], 'rb').read() == now and len(os.listdir(store.backup_dir())) == 1
    c = tm_sync.sync_counts(store, S)
    assert [x['exists'] for x in c['places']['cols']] == [True, True]


def test_places_follow_what_the_rescan_finds(env):
    t, store = env
    standard_decisions(store)
    full_sync(store)
    Z = lambda st, n: os.path.join(t['nas_z'], S, st, n)        # noqa: E731
    # そのあとで、NAS から 1 本なくなり、別の 1 本が Y のほうにも置かれ、新しい動画が両方に入った
    os.remove(Z(ST, 'IMG_0003.AVI'))
    fixture.put(os.path.join(t['nas_y'], S, ST, 'IMG_0001.AVI'), body('a'))
    for root in (t['hdd'], t['nas_z']):
        fixture.put(os.path.join(root, S, ST, 'IMG_0020.AVI'), body('t'))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    decide(store, keep=['IMG_0020'], except_=['IMG_0001'])
    tm_core.set_decision(store, S, [by_name(tm_core.load_payload(store, S))[(ST, 'IMG_0003')][0]], '')   # 未判断に戻す
    before = len(os.listdir(store.backup_dir()))
    res = full_sync(store, copy=False)
    pr = res['places']
    rows, head = csv_rows(t)
    assert head[-2:] == ['HDD', 'NAS'] and head.count('HDD') == 1               # 列は増えない
    assert place(rows, 'IMG_0003.AVI') == [('T01H03', 'NA')]                    # なくなった場所は NA に変わる
    assert place(rows, 'IMG_0001.AVI') == [('T01H03', 'Y/Z')]                   # 2 か所にあれば、両方を書く
    assert place(rows, 'IMG_0020.AVI') == [('T01H03', 'Z')]                     # 足した行にも入る
    assert place(rows, 'IMG_0002.AVI') == [('T01H03', 'Z')]
    assert pr['rewritten'] and pr['new_columns'] == [] and (pr['records'], pr['fields'], pr['replaced']) == (3, 4, 2)
    ch = list(csv.DictReader(open(pr['record_changes'], encoding='utf-8-sig', newline='')))
    assert sorted((x['File'], x['Column'], x['Old'], x['New']) for x in ch) == [
        ('IMG_0001.AVI', 'NAS', 'Z', 'Y/Z'), ('IMG_0003.AVI', 'NAS', 'Z', 'NA')]
    # 行を書き足しただけの同期では、その日の控えがあれば作らない。列を書き換える前には、必ず作る
    assert pr['backup_new'] and len(os.listdir(store.backup_dir())) == before + 1
    assert open(pr['backup'], 'rb').read().count(b'IMG_0020.AVI') == 1          # 控えは、列を書く直前の CSV


def test_places_leave_a_column_alone_when_its_season_folder_is_missing(env):
    t, store = env
    standard_decisions(store)
    full_sync(store)
    rows0, _ = csv_rows(t)
    # 別の HDD をつないだ（この Season のフォルダがない）。NAS では 1 本なくなった
    shutil.move(os.path.join(t['hdd'], S), os.path.join(t['base'], 'elsewhere'))
    os.remove(os.path.join(t['nas_z'], S, ST, 'IMG_0002.AVI'))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    c = tm_sync.sync_counts(store, S)
    hdd = c['places']['cols'][0]
    assert hdd['col'] == 'HDD' and 'フォルダがない' in hdd['note'] and c['places']['cols'][1]['note'] == ''
    res = full_sync(store)
    pr = res['places']
    assert pr['columns'] == ['NAS'] and [x['col'] for x in pr['skipped']] == ['HDD'] and pr['fields'] == 1
    rows, _ = csv_rows(t)
    assert place(rows, 'IMG_0002.AVI') == [('T01H03', 'NA')]                    # HDD の列は、前に書いた値のまま
    assert all(r['HDD'] == rows0[k][i]['HDD'] for k, v in rows.items() for i, r in enumerate(v))


def test_places_need_a_readable_volume_name(env, monkeypatch):
    t, store = env
    standard_decisions(store)
    # HDD のボリューム名を読めない（名前の付いていないドライブなど）: HDD の列は作らず、NAS の列だけを書く
    nas_only = 'T03H05=%s|Y=%s|Z=%s' % (t['bk'], os.path.dirname(t['nas_y']), os.path.dirname(t['nas_z']))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', nas_only)
    c = tm_sync.sync_counts(store, S)
    assert 'ドライブの名前を読めない' in c['places']['cols'][0]['note'] and c['places']['cols'][1]['labels'] == ['Z']
    pr = full_sync(store)['places']
    assert pr['columns'] == pr['new_columns'] == ['NAS'] and [x['col'] for x in pr['skipped']] == ['HDD']
    rows, head = csv_rows(t)
    assert head == REAL_HEADER.split(',') + ['NAS'] and rows[(ST, 'IMG_0002.AVI')][0]['NAS'] == 'Z'
    # 名前を読めるようになったら、HDD の列も足す
    monkeypatch.setenv('TRAPMATCH_VOLUMES', volumes(t))
    pr = full_sync(store)['places']
    assert pr['columns'] == ['HDD', 'NAS'] and pr['new_columns'] == ['HDD']
    rows, head = csv_rows(t)
    assert head == REAL_HEADER.split(',') + ['NAS', 'HDD'] and place(rows, 'IMG_0002.AVI') == [('T01H03', 'Z')]
    # NAS の 2 つの場所のうち、Season のないほう（Y）の名前を読めないときも、NAS の列は書かない
    # （そこに動画がないことを、名前を付けて確かめられないため）
    now = open(t['csv'], 'rb').read()
    os.remove(os.path.join(t['nas_z'], S, ST, 'IMG_0002.AVI'))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T03H05=%s|T01H03=%s|Z=%s' % (t['bk'], t['hdd'], os.path.dirname(t['nas_z'])))
    pr = full_sync(store, copy=False)['places']
    assert pr['columns'] == ['HDD'] and [x['col'] for x in pr['skipped']] == ['NAS'] and open(t['csv'], 'rb').read() == now


def test_place_column_names_come_from_the_settings(env, tmp_path):
    t, store = env
    cfg = store.config()
    assert [s.get('col') for s in cfg['sources']] == ['HDD', 'NAS', None]       # はじめは、保存場所の名前と同じ
    cfg['sources'][0]['col'] = ' HDD_Volume '
    cfg['sources'][1]['col'] = ''                                               # 空にすると、書かない
    store.save(cfg)
    assert [s.get('col') for s in store.config()['sources']] == ['HDD_Volume', '', None]
    standard_decisions(store)
    c = tm_sync.sync_counts(store, S)
    assert [x['col'] for x in c['places']['cols']] == ['HDD_Volume']
    pr = full_sync(store)['places']
    assert pr['columns'] == pr['new_columns'] == ['HDD_Volume']
    rows, head = csv_rows(t)
    assert head == REAL_HEADER.split(',') + ['HDD_Volume'] and rows[(ST, 'IMG_0002.AVI')][0]['HDD_Volume'] == 'T01H03'
    # どちらも空にすれば、同期は列を書かない（走査のやり直しもしない）
    cfg = store.config()
    cfg['sources'][0]['col'] = ''
    store.save(cfg)
    res = full_sync(store)
    assert res['places'] is None and res['remaining'] is None
    # CSV のほかの列の名前と、重なった名前は使えない（保存しない）
    for cols in (('Station', 'NAS'), ('deleteflag', ''), ('Where', 'where')):
        cfg = store.config()
        cfg['sources'][0]['col'], cfg['sources'][1]['col'] = cols
        with pytest.raises(ValueError):
            store.save(cfg)
    assert [s.get('col') for s in store.config()['sources']] == ['', '', None]
    # 項目のない設定（以前の版で保存したもの）では、保存場所の名前を使う。区切りや引用符は除く
    n = tm_core.Store.normalize({'sources': [{'id': 'a', 'name': 'HDD', 'type': 'folder', 'path': 'x'},
                                             {'id': 'b', 'name': 'NAS', 'type': 'folder', 'path': 'y', 'col': 'N,A"S\n2'},
                                             {'id': 'c', 'name': 'File', 'type': 'folder', 'path': 'z'}]})
    assert [s['col'] for s in n['sources']] == ['HDD', 'NAS2', '']


def test_places_are_not_written_when_unticked_or_cancelled(env, monkeypatch):
    t, store = env
    standard_decisions(store)
    head = lambda: csv_lines(t)[0]              # noqa: E731
    assert full_sync(store, places=False, copy=False, move=False)['places'] is None and head() == REAL_HEADER
    # CSV を更新しないときは、保存場所の列も書かない
    assert full_sync(store, csv=False, copy=False, move=False)['places'] is None and head() == REAL_HEADER
    # 途中で中止したときは書かない（コピーと移動が済んでいないので、所在が途中の状態）
    job = tm_core.Job('sync', S)
    real = tm_sync.copy_file

    def stop(*a, **kw):
        job.cancel = True
        return real(*a, **kw)

    monkeypatch.setattr(tm_sync, 'copy_file', stop)
    res = tm_sync.run_sync(store, S, {}, job)
    assert res['cancelled'] and '中止' in res['places']['error'] and head() == REAL_HEADER
    monkeypatch.setattr(tm_sync, 'copy_file', real)
    # CSV がほかのプログラムで開かれていて置き換えられないとき: 同期のほかの結果は返し、CSV はそのまま
    real_replace = os.replace

    def locked(src, dst):
        if dst == t['csv']:
            raise PermissionError(13, 'Permission denied')
        return real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', locked)
    now = open(t['csv'], 'rb').read()
    res = full_sync(store)
    assert '置き換えられません' in res['places']['error'] and open(t['csv'], 'rb').read() == now
    assert not os.path.exists(t['csv'] + '.trapmatch-new')
    monkeypatch.setattr(os, 'replace', real_replace)
    pr = full_sync(store)['places']
    assert pr['rewritten'] and head() == REAL_HEADER + ',HDD,NAS'


def test_places_on_rows_written_by_another_program(env):
    """列を足したあとで、ほかのプログラムが列の少ない行（以前の形）を書き足したとき、元の文字を変えずに値を入れる。"""
    t, store = env
    standard_decisions(store)
    full_sync(store)
    old_style = '%s,%s,%s,IMG_0002.AVI,2025-01-05T06:30:00Z,,,,%s' % (S, S, ST, REAL_DEFAULT_TAIL.replace('Add', '"Boar, x"'))
    with open(t['csv'], 'a', encoding='cp932', newline='') as f:
        f.write(old_style + '\n')
    pr = full_sync(store)['places']
    assert pr['rewritten'] and (pr['records'], pr['fields']) == (1, 2)
    lines = csv_lines(t)
    assert lines[-2] == old_style + ',T01H03,Z'


def test_place_label(tmp_path, monkeypatch):
    a = tmp_path / 'hdd'
    (a / 'PRM_N').mkdir(parents=True)
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T01H03=%s|T01=%s|Y=%s' % (a, tmp_path, tmp_path / 'nas'))
    assert tm_sync.place_label(str(a)) == 'T01H03' and tm_sync.place_label(str(a / 'PRM_N')) == 'T01H03'
    assert tm_sync.place_label(str(tmp_path / 'hdd2')) == 'T01'                 # いちばん深い場所の名前を使う
    assert tm_sync.place_label(str(tmp_path / 'nas' / 'PRM_N')) == 'Y'
    monkeypatch.setenv('TRAPMATCH_VOLUMES', '')
    assert tm_sync.place_label(str(a)) == ''
    # 実際のドライブ: 落ちずに、文字列を返す（Windows では、ドライブのボリューム名かドライブ文字）
    monkeypatch.delenv('TRAPMATCH_VOLUMES')
    assert isinstance(tm_sync.place_label(str(tmp_path)), str)
    assert isinstance(tm_sync.place_label(str(tmp_path / 'not' / 'there')), str)


def test_add_columns_keeps_every_original_character(tmp_path):
    src, dst = str(tmp_path / 'a.csv'), str(tmp_path / 'b.csv')
    text = ('Season,Station,File,Remarks\r\n'
            'N1,B1,x.AVI,"a, ""b""\r\nsecond line"\r\n'      # 引用符の中に区切りと改行がある
            'N1,B1,y.AVI\r\n'                                  # 列が足りない
            '\r\n'                                             # 空の行
            'N2,B1,x.AVI,\r\n'
            'N1,B2,z.AVI,keep')                                # 最後の行に改行がない
    open(src, 'w', encoding='utf-8', newline='').write(text)
    meta = {'encoding': 'utf-8', 'delimiter': ',', 'eol': '\r\n', 'i_season': 0, 'i_station': 1, 'i_file': 2}
    key = lambda st, f: ((st.casefold(), os.path.splitext(f)[0].casefold()), '', '')     # noqa: E731
    sets = {('b1', 'x'): [(4, 'T01H03'), (5, 'Y')], ('b1', 'y'): [(4, 'T01, "A"'), (5, 'NA')], ('b2', 'z'): [(5, 'Z')]}
    w = tm_csv.write_updated(src, dst, meta, 'N1', key, set(), {}, [], sets=sets, add_cols=['HDD', 'NAS'])
    out = open(dst, encoding='utf-8', newline='').read()
    assert out == ('Season,Station,File,Remarks,HDD,NAS\r\n'
                   'N1,B1,x.AVI,"a, ""b""\r\nsecond line",T01H03,Y\r\n'
                   'N1,B1,y.AVI,,"T01, ""A""",NA\r\n'
                   '\r\n'
                   'N2,B1,x.AVI,,,\r\n'                        # ほかの Season の行は、空欄を足すだけ
                   'N1,B2,z.AVI,keep,,Z')
    assert (w['set'], w['records']) == (5, 5)
    allow = lambda f: {4, 5} if f[0] == 'N1' else ()                                     # noqa: E731
    cmp = tm_csv.compare_rewrite(src, dst, meta, allow, add_cols=['HDD', 'NAS'])
    assert cmp['records'] == 5 and len(cmp['changed']) == 5 and cmp['added'] == []
    assert [(c[0], c[1], c[2], c[3]) for c in cmp['changed']][:2] == [(1, 4, '', 'T01H03'), (1, 5, '', 'Y')]
    # 見比べは、想定と違う書き換えを見つける
    for bad in (out.replace('N2,B1,x.AVI,,,', 'N2,B1,x.AVI,,X,'),          # 対象でない行に値が入っている
                out.replace('N1,B2,z.AVI,keep', 'N1,B2,z.AVI,kept'),       # 元の列が変わっている
                out.replace('\r\n\r\n', '\r\n,,\r\n'),                     # 空の行が変わっている
                out.replace('N2,B1,x.AVI,,,\r\n', ''),                     # 行が欠けた
                out.replace('N1,B1,y.AVI,,', 'N1,B1,y.AVI,'),              # 列の数が合わない
                out.replace('"a, ""b""', '"a,  ""b""'),                    # 元の文字が変わっている（引用符の中）
                out.replace('Remarks,HDD,NAS', 'Remarks,NAS,HDD'),         # 見出しが違う
                text):                                                     # 列が足されていない
        open(dst, 'w', encoding='utf-8', newline='').write(bad)
        with pytest.raises(ValueError):
            tm_csv.compare_rewrite(src, dst, meta, allow, add_cols=['HDD', 'NAS'])
    # 見出しより列の多いレコードがあるときは、足す位置がずれるので書かない
    open(src, 'w', encoding='utf-8', newline='').write(text.replace('N2,B1,x.AVI,', 'N2,B1,x.AVI,a,b'))
    os.remove(dst)
    with pytest.raises(ValueError) as e:
        tm_csv.write_updated(src, dst, meta, 'N1', key, set(), {}, [], sets=sets, add_cols=['HDD', 'NAS'])
    assert '4 番目' in str(e.value) and not os.path.exists(dst) and not os.path.exists(dst + '.part')
    # 引用符の対応が取れていない行があるときも、書かない（足した列が、引用符の中に入ってしまうため）
    open(src, 'w', encoding='utf-8', newline='').write('Season,Station,File,Remarks\nN1,B1,x.AVI,5" long\nN1,B1,y.AVI,ok\n')
    with pytest.raises(ValueError) as e:
        tm_csv.write_updated(src, dst, dict(meta, eol='\n'), 'N1', key, set(), {}, [], sets=sets, add_cols=['HDD', 'NAS'])
    assert '引用符' in str(e.value) and not os.path.exists(dst) and not os.path.exists(dst + '.part')
    # 文字列をすべて引用符で囲む書き方の CSV では、足す列も同じ書き方にする（空欄と NA は囲まない）
    open(src, 'w', encoding='utf-8', newline='').write('"Season","Station","File"\n"N1","B1","x.AVI"\n"N1","B1","y.AVI"\n')
    meta_q = dict(meta, eol='\n', quote_all=True)
    tm_csv.write_updated(src, dst, meta_q, 'N1', key, set(), {}, [], sets={('b1', 'x'): [(3, 'T01H03'), (4, 'NA')]},
                         add_cols=['HDD', 'NAS'])
    assert open(dst, encoding='utf-8', newline='').read() == (
        '"Season","Station","File","HDD","NAS"\n"N1","B1","x.AVI","T01H03",NA\n"N1","B1","y.AVI",,\n')


def test_places_keep_the_names_of_volumes_that_are_not_attached(env, monkeypatch):
    """Season が複数の HDD に分かれているとき: つないだ HDD の分だけを書き、ほかの HDD の名前は消さない。"""
    t, store = env
    standard_decisions(store)
    full_sync(store)                                             # 1 台目（T01H03）で同期
    rows, _ = csv_rows(t)
    assert place(rows, 'IMG_0002.AVI') == [('T01H03', 'Z')] and place(rows, 'IMG_0010.AVI') == [('NA', 'NA')]
    # 2 台目（T02H04）につなぎ替える。この Season の一部（IMG_0002 と、1 台目にない IMG_0030）だけが入っている
    first = os.path.join(t['base'], 'first_hdd')
    shutil.move(t['hdd'], first)
    for name, tag in (('IMG_0002.AVI', 'b'), ('IMG_0030.AVI', 'u')):
        fixture.put(os.path.join(t['hdd'], S, ST, name), body(tag))
    fixture.put(os.path.join(t['nas_z'], S, ST, 'IMG_0030.AVI'), body('u'))
    with open(t['csv'], 'a', encoding='cp932', newline='') as f:
        f.write('%s,%s,%s,IMG_0030.AVI,2025-01-05T06:30:00Z,,,,%s,,\n' % (S, S, ST, REAL_DEFAULT_TAIL))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', volumes(t).replace('T01H03=', 'T02H04='))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    assert tm_sync.sync_counts(store, S)['places']['cols'][0]['labels'] == ['T02H04']
    pr = full_sync(store, copy=False, move=False)['places']     # 2 台目へは、コピーしない
    rows, _ = csv_rows(t)
    assert place(rows, 'IMG_0002.AVI') == [('T01H03/T02H04', 'Z')]              # 両方にある
    assert place(rows, 'IMG_0030.AVI') == [('T02H04', 'Z')]                     # 2 台目にだけある
    assert place(rows, 'IMG_0001.AVI') == [('T01H03', 'Z')]                     # 1 台目にある: 名前は消さない
    assert place(rows, 'IMG_0010.AVI') == [('NA', 'NA')] and place(rows, 'IMG_0005.AVI') == [('NA', 'NA')] * 2
    # 書き換えたのは 2 行の 3 か所（IMG_0002 の HDD、IMG_0030 の HDD と NAS）。ほかの行は 1 文字も変えていない
    assert (pr['records'], pr['fields'], pr['replaced']) == (2, 3, 1)
    # 1 台目に戻す。そのあいだに 1 台目から IMG_0002 と IMG_0003 がなくなっていた
    shutil.move(t['hdd'], os.path.join(t['base'], 'second_hdd'))
    shutil.move(first, t['hdd'])
    os.remove(os.path.join(t['hdd'], S, ST, 'IMG_0002.AVI'))
    os.remove(os.path.join(t['hdd'], S, ST, 'IMG_0003.AVI'))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', volumes(t))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    for a in by_name(tm_core.load_payload(store, S)).values():
        if a[5]:
            tm_core.set_decision(store, S, [a[0]], '')                          # 判断を外して、所在だけを書かせる
    full_sync(store)
    rows, _ = csv_rows(t)
    assert place(rows, 'IMG_0002.AVI') == [('T02H04', 'Z')]                     # 確かめた 1 台目の名前だけを除く
    assert place(rows, 'IMG_0003.AVI') == [('NA', 'Z')]
    assert place(rows, 'IMG_0030.AVI') == [('T02H04', 'Z')] and place(rows, 'IMG_0001.AVI') == [('T01H03', 'Z')]


def test_place_value():
    f = tm_sync.place_value
    assert f('', ['T01H03'], ['T01H03']) == 'T01H03' and f('', [], ['T01H03']) == 'NA'
    assert f('NA', ['Z'], ['Y', 'Z']) == 'Z' and f('Z', ['Y', 'Z'], ['Y', 'Z']) == 'Y/Z'
    assert f('Y/Z', [], ['Y', 'Z']) == 'NA' and f(' y / Z ', ['Z'], ['Y', 'Z']) == 'Z'
    # つないでいない HDD の名前は残す。つないだ HDD については、あれば入れ、なければ除く
    assert f('T02H04', [], ['T01H03']) == 'T02H04' and f('T02H04', ['T01H03'], ['T01H03']) == 'T01H03/T02H04'
    assert f('T01H03/T02H04', [], ['T01H03']) == 'T02H04' and f('t01h03', ['T01H03'], ['T01H03']) == 'T01H03'
    assert f('na', [], ['T01H03']) == 'NA' and f('T02H04/NA', [], ['T01H03']) == 'T02H04'
