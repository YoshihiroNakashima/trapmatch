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


def test_default_is_to_fill_in_later(env):
    t, store = env
    assert store.config()['settings']['dtc_mode'] == 'na'
    keep_new(store)
    res = sync(store)['csv']
    assert res['added'] == 8 and res['dtc'] == {'same': 0, 'zero': 0, 'shift': 0, 'next': 0,
                                                 'none': 0, 'nodt': 0, 'na': 8, 'typed': 0}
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
    assert res['dtc'] == {'same': 0, 'zero': 3, 'shift': 4, 'next': 1, 'none': 1, 'nodt': 0, 'na': 0, 'typed': 0}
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
    assert store.config()['settings']['dtc_mode'] == 'na'           # 知らない値は既定に戻す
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
                                                 'na': 3, 'typed': 0}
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
