# -*- coding: utf-8 -*-
"""CSV に足す行の DateTimeCorrected の入れ方（動画の日時のまま、一つ前の動画の補正を適用、あとで入力）と、
メモを同じ Station の動画にまとめて入れる操作。入れ方は Station ごとに選び、選んでいない Station には
設定の既定の入れ方を使う。

CSV の行は、実データ（N240128）の形をまねてある。
- BSN0734: カメラの時計が初期値に戻っていた Station。全部の行が +2473 日 12:17:00、DateTimeChange は TRUE
- BSN0762: 時計が合っていた Station。補正は 0、DateTimeChange は FALSE
- BSN0870: 1 本目だけ +2478 日 15:33:00（そのあと時計を合わせた）
"""
import csv
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import fixture  # noqa: E402
import tm_core  # noqa: E402
import tm_sync  # noqa: E402
from test_core import REAL_DEFAULT_TAIL, REAL_HEADER, by_name  # noqa: E402

S = 'N240128'
FMT = '%Y-%m-%dT%H:%M:%SZ'
OFF734 = timedelta(days=2473, hours=12, minutes=17)
OFF870 = timedelta(days=2478, hours=15, minutes=33)

# Station -> [(ファイル名, カメラの時計での日時, CSV の行の補正（None なら行なし）, DateTimeChange)]
VIDEOS = {
    'BSN0734': [('IMG_0001', datetime(2017, 1, 1, 0, 0), OFF734, 'TRUE'),
                ('IMG_0002', datetime(2017, 3, 16, 10, 15), OFF734, 'TRUE'),
                ('IMG_0003', datetime(2017, 4, 10, 5, 35), None, ''),           # 行がない: 足す
                ('IMG_0004', datetime(2017, 4, 10, 17, 10), OFF734, 'TRUE'),
                ('IMG_0005', datetime(2017, 4, 12, 5, 16), None, ''),           # 行がない: 足す
                ('IMG_0006', datetime(2017, 4, 12, 5, 17), None, '')],          # 行がない: 足す（一つ前も行がない）
    'BSN0762': [('IMG_0001', datetime(2024, 1, 29, 8, 0), timedelta(0), 'FALSE'),
                ('IMG_0002', datetime(2024, 1, 30, 9, 30), None, ''),           # 行がない: 足す
                ('IMG_0003', datetime(2024, 1, 31, 7, 45), timedelta(0), 'FALSE')],
    'BSN0870': [('IMG_0000', datetime(2017, 1, 1, 0, 5), None, ''),             # 前に動画がない: 一つ後の補正を使う
                ('IMG_0001', datetime(2017, 1, 1, 0, 10), OFF870, 'TRUE'),
                ('IMG_0002', datetime(2023, 10, 15, 16, 0), timedelta(0), 'FALSE'),
                ('IMG_0003', datetime(2023, 10, 16, 6, 20), None, '')],         # 行がない: 足す（補正は 0）
    'BSN0999': [('IMG_0001', datetime(2024, 2, 1, 12, 0), None, '')],           # Station ごと CSV にない: 決められない
}
NEW = [(st, name) for st, v in VIDEOS.items() for name, _t, off, _c in v if off is None]


def build(base):
    hdd, nas = os.path.join(base, 'hdd'), os.path.join(base, 'nas', 'PRM_N')
    lines = [REAL_HEADER]
    for st, vids in VIDEOS.items():
        for name, t, off, change in vids:
            for root in (hdd, nas):
                p = os.path.join(root, S, st, name + '.AVI')
                fixture.put(p, (st + name).encode('ascii') * 50)
                os.utime(p, (t.timestamp(), t.timestamp()))
            if off is not None:
                lines.append('%s,%s,%s,%s.AVI,%s,%s,TRUE,%s,%s' % (
                    S, S, st, name, t.strftime(FMT), (t + off).strftime(FMT), change,
                    REAL_DEFAULT_TAIL.replace('Add', 'シカ')))
    # 1 本の動画に行が 2 つあって補正が違う（どちらが正しいか分からない）: 基準にしない
    t = datetime(2024, 1, 31, 7, 50)
    for root in (hdd, nas):
        p = os.path.join(root, S, 'BSN0762', 'IMG_0004.AVI')
        fixture.put(p, b'two rows' * 50)
        os.utime(p, (t.timestamp(), t.timestamp()))
        p = os.path.join(root, S, 'BSN0762', 'IMG_0005.AVI')
        fixture.put(p, b'after two rows' * 50)
        os.utime(p, ((t + timedelta(minutes=5)).timestamp(),) * 2)
    for off in (timedelta(0), timedelta(hours=1)):
        lines.append('%s,%s,BSN0762,IMG_0004.AVI,%s,%s,TRUE,FALSE,%s' % (
            S, S, t.strftime(FMT), (t + off).strftime(FMT), REAL_DEFAULT_TAIL))
    lines.append('N250103,N250103,BSN0734,IMG_0001.AVI,2025-01-06T06:07:00Z,2025-01-06T06:07:00Z,TRUE,FALSE,' + REAL_DEFAULT_TAIL)
    path = os.path.join(base, 'PRM_N.csv')
    with open(path, 'w', encoding='cp932', newline='') as f:
        f.write('\n'.join(lines) + '\n')
    return {'base': base, 'hdd': hdd, 'nas': nas, 'csv': path}


@pytest.fixture
def env(tmp_path, monkeypatch):
    t = build(str(tmp_path / 't'))
    monkeypatch.setenv('TRAPMATCH_VOLUMES', 'T02H04=%s|Y=%s' % (t['hdd'], os.path.dirname(t['nas'])))
    store = tm_core.Store(str(tmp_path / 'data'))
    store.save({'sources': [
        {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': t['hdd'], 'col': ''},
        {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': t['nas'], 'col': ''},
        {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': t['csv']},
    ], 'settings': {'exts': ['avi', 'mp4']}})
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    return t, store


def set_mode(store, mode):
    """選んでいない Station に使う、既定の入れ方を変える。"""
    cfg = store.config()
    cfg['settings']['dtc_mode'] = mode
    store.save(cfg)


def read_videos(store):
    """DateTime の取得元を「埋め込まれた撮影日時、なければ更新日時」にする（動画を開いて読む。既定は開かない）。"""
    cfg = store.config()
    cfg['settings']['dt_source'] = 'embedded_mtime'
    store.save(cfg)


def keep_new(store):
    items = by_name(tm_core.load_payload(store, S))
    ids = [items[(st, name)][0] for st, name in NEW] + [items[('BSN0762', 'IMG_0005')][0]]
    tm_core.set_decision(store, S, ids, 'keep')
    return items


def rows_of(t):
    """{(Station, File): 行（列名 -> 値）}。同じ動画に行が複数あるものは、最後の行。"""
    with open(t['csv'], encoding='cp932', newline='') as f:
        return {(r['Station'], r['File'][:-4]): r for r in csv.DictReader(f) if r['Season'] == S}


def sync(store):
    return tm_sync.run_sync(store, S, {'copy': False, 'move': False, 'places': False}, tm_core.Job('sync', S))


def test_fill_in_later(env):
    t, store = env
    assert store.config()['settings']['dtc_mode'] == 'same'       # 既定は「動画の日時のまま」
    set_mode(store, 'na')
    keep_new(store)
    res = sync(store)['csv']
    assert res['added'] == 8 and res['dtc'] == {'same': 0, 'zero': 0, 'shift': 0, 'next': 0,
                                                 'none': 0, 'nodt': 0, 'na': 8, 'typed': 0, 'fix': 0}
    rows = rows_of(t)
    for key in NEW:
        r = rows[key]
        assert (r['DateTimeCorrected'], r['DateTimeIsOk'], r['DateTimeChange']) == ('NA', '', ''), key
    assert rows[('BSN0734', 'IMG_0003')]['DateTime'] == '2017-04-10T05:35:00Z'      # DateTime は、これまでどおり


def test_same_as_the_video(env):
    t, store = env
    set_mode(store, 'same')
    keep_new(store)
    res = sync(store)['csv']
    assert (res['dtc']['same'], res['dtc']['na']) == (8, 0)
    rows = rows_of(t)
    for st, name in NEW:
        r = rows[(st, name)]
        want = dict((n, tt) for n, tt, _o, _c in VIDEOS[st])[name].strftime(FMT)
        assert (r['DateTime'], r['DateTimeCorrected'], r['DateTimeIsOk'], r['DateTimeChange']) == (want, want, '', '')


def test_apply_the_correction_of_the_previous_video(env):
    t, store = env
    set_mode(store, 'prev')
    items = keep_new(store)
    # 実行の前に、内訳が分かる（動画は読まない）
    pv = tm_sync.sync_counts(store, S)['csv']['dtc']
    assert (pv['has'], pv['default'], pv['n'], pv['zero'], pv['shift'], pv['none'], pv['next']) == (True, 'prev', 8, 3, 4, 1, 1)
    assert (pv['same'], pv['prev'], pv['na'], pv['unset'], pv['unset_stations']) == (0, 8, 0, 8, 4)
    assert pv['by'] == [['BSN0734', '+2473 日 12:17:00', 3, 'IMG_0002'], ['BSN0870', '+2478 日 15:33:00', 1, 'IMG_0001']]
    assert pv['by_more'] == 0
    # 詳細欄: この動画に入る値と、基準にした動画
    d = tm_core.item_detail(store, S, items[('BSN0734', 'IMG_0005')][0])['fill_dtc']
    assert d == {'text': '2024-01-19T17:33:00Z', 'origin': 'prev', 'mode': 'prev',
                 'ref': {'stem': 'IMG_0004', 'offset': '+2473 日 12:17:00', 'seconds': int(OFF734.total_seconds()),
                         'isok': 'TRUE', 'change': 'TRUE'}}
    assert tm_core.item_detail(store, S, items[('BSN0999', 'IMG_0001')][0])['fill_dtc']['origin'] == 'none'
    assert tm_core.item_detail(store, S, items[('BSN0734', 'IMG_0001')][0])['fill_dtc'] is None     # 行がある動画

    res = sync(store)['csv']
    assert res['added'] == 8 and res['verified'] == 8
    assert res['dtc'] == {'same': 0, 'zero': 3, 'shift': 4, 'next': 1, 'none': 1, 'nodt': 0, 'na': 0, 'typed': 0, 'fix': 0}
    rows = rows_of(t)

    def got(st, name):
        r = rows[(st, name)]
        return r['DateTime'], r['DateTimeCorrected'], r['DateTimeIsOk'], r['DateTimeChange']

    def want(st, name, off, isok='TRUE', change='TRUE'):
        tt = dict((n, x) for n, x, _o, _c in VIDEOS[st])[name]
        return tt.strftime(FMT), (tt + off).strftime(FMT), isok, change

    # 時計が初期値に戻っていた Station: 一つ前の動画と同じだけずらす。DateTimeIsOk と DateTimeChange も同じ値にする
    assert got('BSN0734', 'IMG_0003') == want('BSN0734', 'IMG_0003', OFF734)
    assert got('BSN0734', 'IMG_0003')[1] == '2024-01-17T17:52:00Z'              # 実データの IMG_0004 と同じ計算
    assert got('BSN0734', 'IMG_0005') == want('BSN0734', 'IMG_0005', OFF734)
    assert got('BSN0734', 'IMG_0006') == want('BSN0734', 'IMG_0006', OFF734)    # 一つ前も足す行: その前の動画の補正
    # 時計が合っていた Station: 補正は 0 なので、DateTime と同じになる
    assert got('BSN0762', 'IMG_0002') == want('BSN0762', 'IMG_0002', timedelta(0), change='FALSE')
    # 行が 2 つあって補正が違う動画（IMG_0004）は基準にせず、その前の動画（IMG_0003）を使う
    assert got('BSN0762', 'IMG_0005')[:2] == ('2024-01-31T07:55:00Z', '2024-01-31T07:55:00Z')
    # 前に動画がないときは、一つ後の動画の補正を使う。途中で時計を合わせた Station では、直前の動画に従う
    assert got('BSN0870', 'IMG_0000') == want('BSN0870', 'IMG_0000', OFF870)
    assert got('BSN0870', 'IMG_0003') == want('BSN0870', 'IMG_0003', timedelta(0), change='FALSE')
    # Station ごと CSV にないときは決められないので NA（DateTimeIsOk と DateTimeChange は空欄のまま）
    assert got('BSN0999', 'IMG_0001') == ('2024-02-01T12:00:00Z', 'NA', '', '')
    # すでにあった行は変えていない
    assert got('BSN0734', 'IMG_0004') == want('BSN0734', 'IMG_0004', OFF734)
    # 操作の記録に、入れ方と行数が残る
    op = [o for o in store.operations() if o.get('op') == 'csv_add'][-1]
    assert op['rows'] == 8 and op['dtc']['shift'] == 4 and op['dtc']['none'] == 1
    # 足した行は、次の走査から一覧の DateTimeCorrected の列に出る
    after = by_name(tm_core.load_payload(store, S))
    assert after[('BSN0734', 'IMG_0005')][10] == '2024-01-19T17:33:00Z' and after[('BSN0999', 'IMG_0001')][10] == 'NA'


def test_typed_values_win_and_the_export_uses_the_same_rule(env):
    t, store = env
    set_mode(store, 'prev')
    items = keep_new(store)
    tm_core.set_field(store, S, items[('BSN0734', 'IMG_0003')][0], 'csv_fields',
                      {'DateTimeCorrected': '2024-01-17T18:00:00Z', 'datetimechange': 'FALSE'})
    # DateTime を行ごとに入力してあれば、その値に補正を足す
    tm_core.set_field(store, S, items[('BSN0734', 'IMG_0005')][0], 'csv_fields', {'DateTime': '2017-04-12T06:00:00Z'})
    assert tm_core.item_detail(store, S, items[('BSN0734', 'IMG_0005')][0])['fill_dtc']['text'] == '2024-01-19T18:17:00Z'
    res = tm_core.export_csv(store, S, {}, tm_core.Job('x', S))     # 更新後の CSV（別名）も同じ入れ方
    assert res['dtc']['typed'] == 1 and res['dtc']['shift'] == 3 and res['dtc']['zero'] == 3
    with open(res['path'], encoding='cp932', newline='') as f:
        rows = {(r['Station'], r['File'][:-4]): r for r in csv.DictReader(f) if r['Season'] == S}
    r = rows[('BSN0734', 'IMG_0003')]
    assert (r['DateTimeCorrected'], r['DateTimeIsOk'], r['DateTimeChange']) == ('2024-01-17T18:00:00Z', '', 'FALSE')
    r = rows[('BSN0734', 'IMG_0005')]
    assert (r['DateTime'], r['DateTimeCorrected'], r['DateTimeChange']) == ('2017-04-12T06:00:00Z', '2024-01-19T18:17:00Z', 'TRUE')
    # 日時として読めない DateTime（NA など）には、補正を足せないので NA
    tm_core.set_field(store, S, items[('BSN0734', 'IMG_0006')][0], 'csv_fields', {'DateTime': 'NA'})
    res = tm_core.export_csv(store, S, {}, tm_core.Job('x', S))
    assert res['dtc']['nodt'] == 1
    with open(res['path'], encoding='cp932', newline='') as f:
        r = [x for x in csv.DictReader(f) if x['File'] == 'IMG_0006.AVI'][0]
    assert (r['DateTime'], r['DateTimeCorrected'], r['DateTimeChange']) == ('NA', 'NA', '')


def test_setting_and_helpers(env):
    t, store = env
    cfg = store.config()
    cfg['settings']['dtc_mode'] = 'bogus'
    store.save(cfg)
    assert store.config()['settings']['dtc_mode'] == 'same'         # 知らない値は既定に戻す
    f = tm_core.offset_text
    assert (f(0), f(60), f(-5400), f(86400 * 2 + 3661), f(-86400 * 14 - 77400)) == (
        'なし', '+0:01:00', '-1:30:00', '+2 日 1:01:01', '-14 日 21:30:00')
    con = store.connect(S)
    try:
        meta = tm_core.get_meta(con)
        refs = tm_core.dtc_refs(con, meta)
        only = tm_core.dtc_refs(con, meta, 'bsn0870')
    finally:
        con.close()
    assert sorted(refs) == ['bsn0734', 'bsn0762', 'bsn0870'] and list(only) == ['bsn0870']
    assert [(r[1], r[3], r[4]) for r in refs['bsn0870']] == [(int(OFF870.total_seconds()), 'TRUE', 'IMG_0001'),
                                                           (0, 'FALSE', 'IMG_0002')]
    assert [r[4] for r in refs['bsn0762']] == ['IMG_0001', 'IMG_0003']        # 補正が行で違う IMG_0004 は入らない
    assert only == {'bsn0870': refs['bsn0870']}
    assert meta['csv']['dtcfmt'] == FMT
    # DateTimeCorrected 列のない CSV では、何もしない
    text = open(t['csv'], encoding='cp932', newline='').read().split('\n')
    cut = lambda line: ','.join(x for i, x in enumerate(line.split(',')) if i != 5)     # noqa: E731
    with open(t['csv'], 'w', encoding='cp932', newline='') as fh:
        fh.write('\n'.join(cut(x) if x else x for x in text))
    set_mode(store, 'prev')
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    keep_new(store)
    assert tm_sync.sync_counts(store, S)['csv']['dtc']['has'] is False
    res = sync(store)['csv']
    assert res['added'] == 8 and res['dtc'] is None
    assert 'DateTimeCorrected' not in open(t['csv'], encoding='cp932').readline()


# ---------------------------------------------------------------- Station ごとに選ぶ、色を変えて出す

def test_the_way_is_chosen_station_by_station(env):
    t, store = env
    set_mode(store, 'na')                         # 選んでいない Station は「あとで入力する」にしておく
    items = keep_new(store)
    ids = lambda st, *names: [items[(st, n)][0] for n in names]      # noqa: E731
    # はじめは、どの Station も既定（あとで入力する）。一覧には、これから入る値として NA が出る（区分 1）
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0734', 'IMG_0003')][10:12] == ['NA', 1] and p[('BSN0999', 'IMG_0001')][10:12] == ['NA', 1]
    assert p[('BSN0734', 'IMG_0001')][10:12] == ['2023-10-10T12:17:00Z', 0]         # CSV にある値は区分 0
    info = tm_core.item_detail(store, S, ids('BSN0734', 'IMG_0001')[0])['dtc_station']
    assert info == {'station': 'BSN0734', 'mode': 'na', 'chosen': False, 'default': 'na', 'n_new': 3,
                    'refs': [['+2473 日 12:17:00', 3]], 'refs_more': 0, 'n_ref': 3}

    # 時計が初期値に戻っていた Station は「一つ前の動画の補正」、合っていた Station は「動画の日時のまま」を選ぶ。
    # その Station の動画ならどれを指しても選べる（行がある動画でもよい）
    r = tm_core.set_station_dtc(store, S, ids('BSN0734', 'IMG_0001')[0], 'prev')
    i3, i5, i6 = ids('BSN0734', 'IMG_0003', 'IMG_0005', 'IMG_0006')
    assert (r['station'], r['pending'], r['unreadable']) == ('BSN0734', 0, 0)
    assert r['values'] == {i3: ['2024-01-17T17:52:00Z', 1], i5: ['2024-01-19T17:33:00Z', 1], i6: ['2024-01-19T17:34:00Z', 1]}
    assert (r['info']['mode'], r['info']['chosen'], r['info']['default']) == ('prev', True, 'na')
    r = tm_core.set_station_dtc(store, S, ids('BSN0762', 'IMG_0002')[0], 'same')
    assert sorted(v[0] for v in r['values'].values()) == ['2024-01-30T09:30:00Z', '2024-01-31T07:55:00Z']
    payload = tm_core.load_payload(store, S)
    assert payload['csv']['dtc_modes'] == {'bsn0734': 'prev', 'bsn0762': 'same'} and payload['csv']['dtc_default'] == 'na'
    p = by_name(payload)
    assert p[('BSN0734', 'IMG_0005')][10:12] == ['2024-01-19T17:33:00Z', 1]
    assert p[('BSN0762', 'IMG_0002')][10:12] == ['2024-01-30T09:30:00Z', 1]
    assert p[('BSN0870', 'IMG_0000')][10:12] == ['NA', 1]                         # 選んでいない Station は既定

    # 実行の前の内訳は、Station ごとの入れ方で数える
    pv = tm_sync.sync_counts(store, S)['csv']['dtc']
    assert (pv['n'], pv['same'], pv['prev'], pv['na'], pv['unset'], pv['unset_stations'], pv['default']) == (8, 2, 3, 3, 3, 2, 'na')
    assert (pv['zero'], pv['shift'], pv['none']) == (0, 3, 0) and pv['by'] == [['BSN0734', '+2473 日 12:17:00', 3, 'IMG_0002']]
    assert tm_core.item_detail(store, S, i5)['fill_dtc']['mode'] == 'prev'
    assert tm_core.item_detail(store, S, ids('BSN0870', 'IMG_0003')[0])['fill_dtc']['origin'] == 'na'

    res = sync(store)['csv']
    assert res['added'] == 8 and res['dtc'] == {'same': 2, 'zero': 0, 'shift': 3, 'next': 0, 'none': 0, 'nodt': 0,
                                                 'na': 3, 'typed': 0, 'fix': 0}
    rows = rows_of(t)
    got = lambda st, n: tuple(rows[(st, n)][k] for k in ('DateTimeCorrected', 'DateTimeIsOk', 'DateTimeChange'))    # noqa: E731
    assert got('BSN0734', 'IMG_0005') == ('2024-01-19T17:33:00Z', 'TRUE', 'TRUE')
    assert got('BSN0762', 'IMG_0002') == ('2024-01-30T09:30:00Z', '', '')         # 動画の日時のまま
    assert got('BSN0870', 'IMG_0000') == ('NA', '', '') and got('BSN0999', 'IMG_0001') == ('NA', '', '')

    # 同期で入れた値は、一覧で区分 2（新しく入れた日時）になる。もとからあった値は区分 0 のまま
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0734', 'IMG_0005')][10:12] == ['2024-01-19T17:33:00Z', 2]
    assert p[('BSN0762', 'IMG_0002')][10:12] == ['2024-01-30T09:30:00Z', 2]
    assert p[('BSN0870', 'IMG_0000')][10:12] == ['NA', 2] and p[('BSN0734', 'IMG_0004')][11] == 0
    # 選んだ入れ方と、入れた値の印は、走査をやり直しても残る
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    payload = tm_core.load_payload(store, S)
    assert payload['csv']['dtc_modes'] == {'bsn0734': 'prev', 'bsn0762': 'same'}
    assert by_name(payload)[('BSN0734', 'IMG_0005')][10:12] == ['2024-01-19T17:33:00Z', 2]
    # CSV の値をあとで手で直した行は、TrapMatch が入れた値ではなくなるので、印を外す
    text = open(t['csv'], encoding='cp932', newline='').read()
    assert text.count(',2024-01-19T17:33:00Z,') == 1
    open(t['csv'], 'w', encoding='cp932', newline='').write(text.replace(',2024-01-19T17:33:00Z,', ',2024-01-19T18:00:00Z,'))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0734', 'IMG_0005')][10:12] == ['2024-01-19T18:00:00Z', 0] and p[('BSN0734', 'IMG_0006')][11] == 2
    # 選択を外すと、既定の入れ方に戻る
    r = tm_core.set_station_dtc(store, S, i5, '')
    assert (r['info']['mode'], r['info']['chosen']) == ('na', False)
    assert tm_core.load_payload(store, S)['csv']['dtc_modes'] == {'bsn0762': 'same'}
    with pytest.raises(ValueError):
        tm_core.set_station_dtc(store, S, i5, 'bogus')
    with pytest.raises(KeyError):
        tm_core.set_station_dtc(store, S, 999999, 'same')


def test_values_wait_until_the_video_time_is_read(env, monkeypatch):
    """「動画の日時のまま」と「一つ前の動画の補正」は、足す行の DateTime が要る。動画の日時を読むまでは未定と出す。"""
    t, store = env
    read_videos(store)
    items = keep_new(store)
    set_mode(store, 'same')                       # 既定を変えただけでは、動画は読まない
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0870', 'IMG_0003')][10:12] == ['', 3] and p[('BSN0999', 'IMG_0001')][10:12] == ['', 3]
    allv = tm_core.dtc_plan_all(store, S)
    assert allv['pending'] == 8 and allv['default'] == 'same' and all(v == ['', 3] for v in allv['values'].values())
    i0, i3 = items[('BSN0870', 'IMG_0000')][0], items[('BSN0870', 'IMG_0003')][0]
    # 時間をかけない指定では読まない。読み進めると、その Station の値が決まる
    r = tm_core.set_station_dtc(store, S, i3, None, budget=0.0)
    assert r['pending'] == 2 and r['values'] == {i0: ['', 3], i3: ['', 3]} and r['info']['chosen'] is False
    r = tm_core.set_station_dtc(store, S, i3, None)
    assert r['pending'] == 0 and r['values'] == {i0: ['2017-01-01T00:05:00Z', 1], i3: ['2023-10-16T06:20:00Z', 1]}
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0870', 'IMG_0003')][10:12] == ['2023-10-16T06:20:00Z', 1]       # 読んだ結果は覚えている
    assert p[('BSN0999', 'IMG_0001')][10:12] == ['', 3]                           # ほかの Station は、まだ読んでいない
    # DateTime を行ごとに入力してある動画は、読まなくても決まる
    i9 = items[('BSN0999', 'IMG_0001')][0]
    tm_core.set_field(store, S, i9, 'csv_fields', {'DateTime': '2024-02-01T12:30:00Z'})
    assert by_name(tm_core.load_payload(store, S))[('BSN0999', 'IMG_0001')][10:12] == ['2024-02-01T12:30:00Z', 1]
    # 動画を読めないとき（接続が切れているなど）は、未定のままにして本数を返す
    import tm_media
    monkeypatch.setattr(tm_media, 'embedded_datetime', lambda path: (_ for _ in ()).throw(OSError(5, 'x')))
    r = tm_core.set_station_dtc(store, S, items[('BSN0734', 'IMG_0003')][0], 'prev')
    assert (r['pending'], r['unreadable']) == (0, 3) and all(v == ['', 3] for v in r['values'].values())
    # 「あとで入力する」は、動画を読まなくても NA と決まる
    r = tm_core.set_station_dtc(store, S, items[('BSN0734', 'IMG_0003')][0], 'na')
    assert (r['pending'], r['unreadable']) == (0, 0) and all(v == ['NA', 1] for v in r['values'].values())


def test_by_default_no_video_is_opened(env, monkeypatch):
    """既定では、足す行の DateTime にファイルの更新日時を使う。一覧を出すときも、同期のときも、動画を開かない。"""
    import tm_media
    t, store = env
    assert store.config()['settings']['dt_source'] == 'mtime'

    def never(path):
        raise AssertionError('動画を開いた: %s' % path)
    monkeypatch.setattr(tm_media, 'embedded_datetime', never)
    want = {(st, n): tt.strftime(FMT) for st, v in VIDEOS.items() for n, tt, _o, _c in v}
    want[('BSN0762', 'IMG_0005')] = '2024-01-31T07:55:00Z'
    new = NEW + [('BSN0762', 'IMG_0005')]
    # 一覧には、読み取りを待たずに、これから入る値が出る
    items = by_name(tm_core.load_payload(store, S))
    assert all(items[k][10:12] == [want[k], 1] for k in new)
    assert tm_core.dtc_read_all(store, S, fresh=True) == {'values': {}, 'pending': 0, 'unreadable': 0}
    r = tm_core.set_station_dtc(store, S, items[('BSN0734', 'IMG_0003')][0], 'prev')
    assert (r['pending'], r['unreadable']) == (0, 0) and r['values'][items[('BSN0734', 'IMG_0003')][0]] == [
        '2024-01-17T17:52:00Z', 1]
    # 同期でも開かない（ファイルがいまもあるかは確かめる）。DateTime は、ファイルの更新日時
    keep_new(store)
    res = sync(store)
    assert res['csv']['added'] == 8 and res['csv']['look_read'] == 0 and res['csv']['added_mtime'] == 8
    rows = rows_of(t)
    assert all(rows[k]['DateTime'] == want[k] for k in new)
    assert rows[('BSN0734', 'IMG_0003')]['DateTimeCorrected'] == '2024-01-17T17:52:00Z'
    assert rows[('BSN0999', 'IMG_0001')]['DateTimeCorrected'] == want[('BSN0999', 'IMG_0001')]


def test_embedded_time_is_used_only_when_asked(tmp_path):
    """撮影日時を埋め込んだ動画でも、既定では更新日時を使う。取得元を変えると、埋め込みの日時を読んで使う。"""
    base = str(tmp_path)
    season = 'N260301'
    when = datetime(2026, 3, 2, 10, 0, 0)
    for root in ('hdd', 'nas'):
        p = os.path.join(base, root, season, 'BSN0001', 'IMG_0001.AVI')
        os.makedirs(os.path.dirname(p))
        fixture.synth_avi(p, [fixture.jpeg_frame(i) for i in range(2)], idit='2026:03:01 09:08:07')
        os.utime(p, (when.timestamp(), when.timestamp()))
    with open(os.path.join(base, 'PRM_N.csv'), 'w', encoding='cp932', newline='') as f:
        f.write(REAL_HEADER + '\n' + 'N250103,N250103,BSN0734,IMG_0001.AVI,2025-01-06T06:07:00Z,2025-01-06T06:07:00Z,TRUE,FALSE,'
                + REAL_DEFAULT_TAIL + '\n')
    store = tm_core.Store(os.path.join(base, 'data'))
    store.save({'sources': [
        {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': os.path.join(base, 'hdd')},
        {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': os.path.join(base, 'nas')},
        {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': os.path.join(base, 'PRM_N.csv')},
    ], 'settings': {'exts': ['avi']}})
    tm_core.run_scan(store, season, tm_core.Job('scan', season))
    value = lambda: tm_core.load_payload(store, season)['items'][0][10:12]       # noqa: E731
    assert value() == ['2026-03-02T10:00:00Z', 1]
    # 詳細を開くと、確かめのために埋め込みの日時も読んで見せるが、既定では DateTime には使わない
    item_id = tm_core.load_payload(store, season)['items'][0][0]
    d = tm_core.item_detail(store, season, item_id)
    assert d['embedded']['text'] == '2026-03-01T09:08:07Z' and d['fill'] == {
        'text': '2026-03-02T10:00:00Z', 'origin': 'mtime', 'minute_only': False, 'dt_source': 'mtime'}
    assert value() == ['2026-03-02T10:00:00Z', 1]
    cfg = store.config()
    cfg['settings']['dt_source'] = 'embedded_mtime'
    store.save(cfg)
    assert value() == ['2026-03-01T09:08:07Z', 1]
    assert tm_core.item_detail(store, season, item_id)['fill']['origin'] == 'embedded'


def test_video_times_are_read_for_the_whole_season(env, monkeypatch):
    """既定の入れ方（動画の日時のまま）では、Season を開いたときに、足す動画の日時を裏で読み進める。"""
    import time
    import tm_media
    t, store = env
    read_videos(store)
    items = by_name(tm_core.load_payload(store, S))
    new = {k: items[k][0] for k in NEW + [('BSN0762', 'IMG_0005')]}
    assert all(items[k][10:12] == ['', 3] for k in new)                           # 読むまでは未定
    # 「あとで入力する」を選んだ Station の動画は、読まない（読まなくても NA と決まる）
    tm_core.set_station_dtc(store, S, new[('BSN0999', 'IMG_0001')], 'na', budget=0.0)

    real = tm_media.embedded_datetime
    seen = []

    def slow(path):
        seen.append(os.path.basename(os.path.dirname(path)) + '/' + os.path.basename(path))
        time.sleep(0.05)
        return real(path)
    monkeypatch.setattr(tm_media, 'embedded_datetime', slow)
    # 動画は何本かを並行して、何本かずつまとめて読む。ここでは 1 本ずつ、2 本ごとに時間を見るようにして確かめる
    monkeypatch.setattr(tm_core, 'READ_WORKERS_BG', 1)
    monkeypatch.setattr(tm_core, 'READ_BATCH', 2)
    # 1 回の呼び出しは、決めた時間だけ読む。読めた動画の値だけを返し、残りの本数を知らせる。
    # first に渡した Station の動画を先に読む
    r = tm_core.dtc_read_all(store, S, budget=0.12, fresh=True, first='BSN0870')
    assert 1 <= len(r['values']) < 7 and r['pending'] == 7 - len(r['values']) and r['unreadable'] == 0
    assert seen[0].startswith('BSN0870/') and new[('BSN0870', 'IMG_0000')] in r['values']
    assert r['values'][new[('BSN0870', 'IMG_0000')]] == ['2017-01-01T00:05:00Z', 1]
    got = dict(r['values'])
    for _n in range(20):                          # 残りがなくなるまで繰り返す（画面がすること）
        if not r['pending']:
            break
        r = tm_core.dtc_read_all(store, S, budget=0.12)
        assert not set(r['values']) & set(got)    # 同じ動画を 2 度返さない
        got.update(r['values'])
    assert r['pending'] == 0 and r['unreadable'] == 0
    want = {(st, n): tt.strftime(FMT) for st, v in VIDEOS.items() for n, tt, _o, _c in v}
    want[('BSN0762', 'IMG_0005')] = '2024-01-31T07:55:00Z'
    assert got == {new[k]: [want[k], 1] for k in new if k[0] != 'BSN0999'}
    p = by_name(tm_core.load_payload(store, S))
    assert all(p[k][10:12] == ([want[k], 1] if k[0] != 'BSN0999' else ['NA', 1]) for k in new)
    assert not any(x.startswith('BSN0999/') for x in seen)
    # HDD と NAS に同じ動画（同じ拡張子、同じ大きさ）があるときは、片方だけを開く。日時が入っていない動画を、
    # もう片方でも開いて確かめることはしない
    assert len(seen) == 7 and len(set(seen)) == 7
    # 読んだ結果は覚えているので、もう一度呼んでも動画を読まない
    n = len(seen)
    assert tm_core.dtc_read_all(store, S, fresh=True) == {'values': {}, 'pending': 0, 'unreadable': 0}
    assert len(seen) == n


def test_reading_in_parallel_keeps_the_order_and_the_values(env, monkeypatch):
    """同期で行を足すときは、動画を並行して確かめる。読み終わる順が前後しても、足す行の順と値は変わらない。"""
    import time
    import tm_media
    t, store = env
    read_videos(store)
    st = 'BSN0500'
    base = datetime(2024, 3, 1, 8, 0, 0)
    names = ['IMG_%04d' % i for i in range(1, 61)]
    for i, n in enumerate(names):
        when = (base + timedelta(minutes=7 * i)).timestamp()
        for root in (t['hdd'], t['nas']):
            p = os.path.join(root, S, st, n + '.AVI')
            fixture.put(p, ('%s/%s ' % (st, n)).encode() * 30)
            os.utime(p, (when, when))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    items = by_name(tm_core.load_payload(store, S))
    tm_core.set_decision(store, S, [items[(st, n)][0] for n in names], 'keep')
    real = tm_media.embedded_datetime
    opened = []

    def uneven(path):
        name = os.path.basename(path)
        opened.append(name)
        time.sleep(0.03 if int(name[4:8]) % 8 == 1 else 0.001)       # 8 本に 1 本は、返事が遅い
        return real(path)
    monkeypatch.setattr(tm_media, 'embedded_datetime', uneven)
    res = sync(store)
    assert res['csv']['added'] == 60 and res['csv']['look_read'] == 60 and res['csv']['look_seconds'] >= 0
    assert sorted(opened) == sorted(n + '.AVI' for n in names)          # 1 本につき 1 回だけ開く
    rows = rows_of(t)
    assert [(n, rows[(st, n)]['DateTime']) for n in names] == [
        (n, (base + timedelta(minutes=7 * i)).strftime(FMT)) for i, n in enumerate(names)]
    with open(t['csv'], 'rb') as f:
        order = [x.split(',')[3] for x in f.read().decode('cp932').split('\n') if ',%s,' % st in x]
    assert order == [n + '.AVI' for n in names]
    # 確かめるのにかかった時間と本数は、操作の記録に残す（遅いときの手がかり）
    look = [e for e in store.operations() if e.get('op') == 'csv_add'][-1]['look']
    assert look[1:] == [60, 60] and look[0] >= 0


def test_the_faster_copy_is_opened_when_one_place_is_slow(env, monkeypatch):
    """同じ動画が HDD と NAS にあって、片方が遅いときは、速いほうの控えを開く（結果は同じ）。"""
    import time
    import tm_media
    t, store = env
    read_videos(store)
    monkeypatch.setattr(tm_core, '_READ_COST', {})
    real = tm_media.embedded_datetime
    opened = {'hdd': 0, 'nas': 0}

    def slow_hdd(path):
        where = 'hdd' if path.startswith(t['hdd'] + os.sep) else 'nas'
        opened[where] += 1
        time.sleep(0.02 if where == 'hdd' else 0.001)
        return real(path)
    monkeypatch.setattr(tm_media, 'embedded_datetime', slow_hdd)
    monkeypatch.setattr(tm_core, 'READ_WORKERS_BG', 1)
    r = tm_core.dtc_read_all(store, S, fresh=True)
    assert len(r['values']) == 8 and r['pending'] == 0
    # はじめの 1 本は HDD で読み、遅いと分かったので NAS を試し、速かったので残りは NAS で読む
    assert opened == {'hdd': 1, 'nas': 7}
    want = {(st, n): tt.strftime(FMT) for st, v in VIDEOS.items() for n, tt, _o, _c in v}
    items = by_name(tm_core.load_payload(store, S))
    assert all(items[k][10] == want[k] for k in NEW)


def test_unreadable_videos_do_not_stall_the_reading(env, monkeypatch):
    """読めない動画（接続が切れているなど）は、読み取りを続けるあいだ繰り返し試さない。開き直したときに、もう一度試す。"""
    import tm_media
    t, store = env
    read_videos(store)
    items = by_name(tm_core.load_payload(store, S))
    real = tm_media.embedded_datetime
    tried = []

    def flaky(path):
        if os.sep + 'BSN0734' + os.sep in path:
            tried.append(path)
            raise OSError(5, 'Input/output error')
        return real(path)
    monkeypatch.setattr(tm_media, 'embedded_datetime', flaky)
    r = tm_core.dtc_read_all(store, S, fresh=True)
    assert (len(r['values']), r['pending'], r['unreadable']) == (5, 0, 3)
    n = len(tried)
    assert n == 6                                                   # 3 本を、HDD と NAS の両方で試した
    r = tm_core.dtc_read_all(store, S)                              # 続きの呼び出しでは、試さない
    assert (r['values'], r['pending'], r['unreadable']) == ({}, 0, 3) and len(tried) == n
    p = by_name(tm_core.load_payload(store, S))
    assert p[('BSN0734', 'IMG_0003')][10:12] == ['', 3] and p[('BSN0870', 'IMG_0003')][10:12] == ['2023-10-16T06:20:00Z', 1]
    # 読めるようになってから開き直すと（fresh）、もう一度試して値が決まる
    monkeypatch.setattr(tm_media, 'embedded_datetime', real)
    r = tm_core.dtc_read_all(store, S, fresh=True)
    assert (r['pending'], r['unreadable']) == (0, 0)
    assert r['values'] == {items[('BSN0734', n)][0]: [v, 1] for n, v in (
        ('IMG_0003', '2017-04-10T05:35:00Z'), ('IMG_0005', '2017-04-12T05:16:00Z'), ('IMG_0006', '2017-04-12T05:17:00Z'))}


def test_the_list_follows_the_detail_and_typed_values(env):
    """一覧に出す「これから入る値」は、詳細を開いて日時を読んだときと、行ごとの入力を変えたときにも変わる。"""
    t, store = env
    read_videos(store)
    items = by_name(tm_core.load_payload(store, S))
    i9 = items[('BSN0999', 'IMG_0001')][0]
    value = lambda: by_name(tm_core.load_payload(store, S))[('BSN0999', 'IMG_0001')][10:12]      # noqa: E731
    assert value() == ['', 3]
    # 詳細を開くと、その動画の日時を読む。一覧の行に出す値も一緒に返る
    d = tm_core.item_detail(store, S, i9)
    assert d['dtc_row'] == ['2024-02-01T12:00:00Z', 1] and d['fill_dtc']['text'] == '2024-02-01T12:00:00Z'
    assert value() == ['2024-02-01T12:00:00Z', 1]
    assert tm_core.item_detail(store, S, items[('BSN0734', 'IMG_0001')][0])['dtc_row'] is None      # 行がある動画
    # DateTimeCorrected を行ごとに入力すると、その値が一覧に出る（同期でも、その値を書く）
    assert tm_core.set_field(store, S, i9, 'csv_fields', {'DateTimeCorrected': '2024-02-01T13:00:00Z'}) == [
        '2024-02-01T13:00:00Z', 1]
    assert value() == ['2024-02-01T13:00:00Z', 1]
    # 入れ方が「あとで入力する」の Station でも、入力した値を使う
    r = tm_core.set_station_dtc(store, S, i9, 'na', budget=0.0)
    assert r['values'] == {i9: ['2024-02-01T13:00:00Z', 1]}
    tm_core.set_decision(store, S, [i9], 'keep')
    sync(store)
    assert rows_of(t)[('BSN0999', 'IMG_0001')]['DateTimeCorrected'] == '2024-02-01T13:00:00Z'


def test_typed_values_can_be_cleared(env):
    t, store = env
    read_videos(store)
    items = by_name(tm_core.load_payload(store, S))
    i9 = items[('BSN0999', 'IMG_0001')][0]
    tm_core.set_field(store, S, i9, 'csv_fields', {'DateTime': '2024-02-01T12:30:00Z'})
    assert tm_core.set_field(store, S, i9, 'csv_fields', {'DateTime': '2024-02-01T12:31:00Z'}) == ['2024-02-01T12:31:00Z', 1]
    # 入力を消すと、動画の日時から決め直す（まだ読んでいなければ未定）
    assert tm_core.set_field(store, S, i9, 'csv_fields', {}) == ['', 3]
    assert tm_core.set_field(store, S, i9, 'memo', 'x') is None                   # メモは、日時に関係しない


def test_a_season_without_rows_uses_the_format_of_the_rest_of_the_csv(env):
    """Season の行が CSV にまだ 1 つもないときは、足す行の日時の書式を、CSV のほかの Season の行に合わせる。"""
    t, store = env
    read_videos(store)
    new_season = 'N250501'
    when = datetime(2025, 5, 2, 3, 4, 5)
    for root in (t['hdd'], t['nas']):
        p = os.path.join(root, new_season, 'BSN0001', 'IMG_0001.AVI')
        fixture.put(p, b'new season' * 40)
        os.utime(p, (when.timestamp(), when.timestamp()))
    tm_core.run_scan(store, new_season, tm_core.Job('scan', new_season))
    con = store.connect(new_season)
    try:
        csv_meta = tm_core.get_meta(con)['csv']
    finally:
        con.close()
    assert (csv_meta['rows'], csv_meta['dtfmt'], csv_meta['dtcfmt']) == (0, FMT, FMT)
    r = tm_core.dtc_read_all(store, new_season, fresh=True)
    assert list(r['values'].values()) == [['2025-05-02T03:04:05Z', 1]] and r['pending'] == 0


def test_settings_saved_by_0_7_are_moved_to_the_new_default(tmp_path):
    """0.6.0 と 0.7.0 の既定は「あとで入力する」だった。0.8.0 で開いたときに、一度だけ「動画の日時のまま」に直す。"""
    data = str(tmp_path / 'data')
    os.makedirs(data)
    path = os.path.join(data, 'config.json')

    def saved(version, mode):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'sources': [], 'settings': {'cfg_version': version, 'dtc_mode': mode}}, f)
        return tm_core.Store(data)
    assert saved(5, 'na').config()['settings']['dtc_mode'] == 'same'
    assert saved(5, 'prev').config()['settings']['dtc_mode'] == 'prev'            # 選んであった入れ方は変えない
    # 0.8.0 で「あとで入力する」を選び直したら、そのまま使う
    store = saved(5, 'na')
    cfg = store.config()
    assert cfg['settings']['cfg_version'] == tm_core.CFG_VERSION == 7
    cfg['settings']['dtc_mode'] = 'na'
    store.save(cfg)
    assert tm_core.Store(data).config()['settings']['dtc_mode'] == 'na'


# ---------------------------------------------------------------- メモをまとめて入れる

def test_memo_for_every_video_of_the_station(env):
    t, store = env
    items = by_name(tm_core.load_payload(store, S))
    i1, i2, i3 = (items[('BSN0734', n)][0] for n in ('IMG_0001', 'IMG_0002', 'IMG_0003'))
    tm_core.set_field(store, S, i2, 'memo', '別のメモ')
    tm_core.set_field(store, S, i1, 'memo', '時計が初期値に戻っている')
    # 別のメモが入っている動画は、指定しないかぎり変えない
    r = tm_core.set_memo_station(store, S, i1, '時計が初期値に戻っている')
    assert (r['station'], r['total'], r['kept'], len(r['changed'])) == ('BSN0734', 6, 1, 4)
    assert all(old == '' for _i, old in r['changed']) and i2 not in [i for i, _o in r['changed']]
    memo = lambda: {k: v[6] for k, v in by_name(tm_core.load_payload(store, S)).items()}      # noqa: E731
    m = memo()
    assert m[('BSN0734', 'IMG_0002')] == '別のメモ' and m[('BSN0734', 'IMG_0006')] == '時計が初期値に戻っている'
    assert all(v == '' for k, v in m.items() if k[0] != 'BSN0734')              # ほかの Station は変えない
    # 書き換えると指定したとき
    r2 = tm_core.set_memo_station(store, S, i3, '時計が初期値に戻っている', overwrite=True)
    assert r2['changed'] == [[i2, '別のメモ']] and r2['kept'] == 0
    assert set(v for k, v in memo().items() if k[0] == 'BSN0734') == {'時計が初期値に戻っている'}
    # 元に戻す
    assert tm_core.set_memos(store, S, r2['changed'] + r['changed']) == 5
    m = memo()
    assert m[('BSN0734', 'IMG_0002')] == '別のメモ' and m[('BSN0734', 'IMG_0001')] == '時計が初期値に戻っている'
    assert m[('BSN0734', 'IMG_0003')] == ''
    # 空のメモを入れる（Station のメモを消す）のも同じ操作
    r3 = tm_core.set_memo_station(store, S, i1, '', overwrite=True)
    assert len(r3['changed']) == 2 and all(v == '' for v in memo().values())
    # メモは走査をやり直しても残る
    tm_core.set_memo_station(store, S, i1, 'x')
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    assert set(v for k, v in memo().items() if k[0] == 'BSN0734') == {'x'}
    assert json.dumps(r, ensure_ascii=False)                                    # 結果は JSON で返せる
