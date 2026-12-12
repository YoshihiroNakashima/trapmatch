# -*- coding: utf-8 -*-
"""野帳（設置と回収の日時）との照合、日時の修正、正とするファイルの一括選択の試験。

野帳は、実物（1 行が 1 回の訪問。Date、Time、Season、Station、Type、InstallationSD、RetrievalSD など）に
似せた小さなブックを作って使う。実物の訪問の日時の例（N240128 の BSN0734: 設置 2023/10/10 12:17、
回収 2024/02/01 12:39。時計を合わせていないカメラの補正は +2473 日 12:17:00）を、そのまま使っている。
"""
import csv
import json
import os
import sys
from datetime import date, datetime, time, timedelta

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import fixture  # noqa: E402
import tm_core  # noqa: E402
import tm_notes  # noqa: E402
import tm_sync  # noqa: E402
from test_core import REAL_DEFAULT_TAIL, REAL_HEADER, by_name  # noqa: E402

S = 'N240128'
FMT = '%Y-%m-%dT%H:%M:%SZ'
OFF734 = timedelta(days=2473, hours=12, minutes=17)

# 野帳の行: (Date, Time, Season, State, Station, Type, InstallationSD, RetrievalSD)
NOTE_HEADER = ['rows', 'Date', 'Time', 'Season', 'State', 'Station', 'Type', 'AZW', 'StationHistory',
               'InstallationCM', 'InstallationSD', 'InstallationGB', 'InstallationModel', 'RetrievalCM',
               'RetrievalSD', 'RetrievalGB', 'RetrievalModel', 'ChangeOfLoaction', 'CameraTrapper', 'Remarks']
VISITS = [
    (date(2023, 7, 8), time(10, 9), 230707, '継続', 734, 'N', 77, 60),
    (date(2023, 10, 10), time(12, 17), 231006, '継続', 734, 'N', 131, 77),      # N240128 の設置
    (date(2024, 2, 1), time(12, 39), 240128, '継続', 734, 'N', 200, 131),       # N240128 の回収
    (date(2023, 10, 10), time(9, 0), 231006, '継続', 734, 'W', 500, 501),       # 同じ番号の、別の Type のカメラ
    (date(2024, 2, 1), time(9, 5), 240128, '継続', 734, 'W', 502, 500),
    (date(2023, 10, 15), time(15, 45), 231015, '継続', 870, 'N', 366, 12),
    (date(2024, 1, 31), time(10, 22), 240128, '継続', 870, 'N', 367, 366),
    (date(2023, 10, 7), time(17, 12), 231006, '継続', 762, 'N', 173, 11),
    (date(2024, 1, 31), time(14, 34), 240128, '継続', 762, 'N', 174, 173),
    (date(2023, 10, 6), None, 231006, '継続', 513, 'N', 354, 10),               # 時刻の記録がない
    (date(2024, 1, 28), time(12, 23), 240128, '継続', 513, 'N', 355, 999),      # SD カードの番号が合わない
    (date(2024, 1, 29), time(11, 0), 240128, '新規', 600, 'N', 1, None),        # 前の訪問がない
    ('2024/1/30', time(13, 0), 240128, '継続', 610, 'N', 2, 3),                 # 動画も CSV の行もない Station
    (date(2023, 10, 9), time(13, 0), 231006, '継続', 610, 'N', 3, 4),
]

# Station -> [(ファイル名, カメラの時計での日時, CSV の行があるか)]
VIDEOS = {
    # 時計を合わせていないカメラ: 2017/01/01 00:00 から数え始めている
    'BSN0734': [('IMG_0001', datetime(2017, 1, 1, 0, 2), True), ('IMG_0002', datetime(2017, 3, 16, 10, 15), True),
                ('IMG_0003', datetime(2017, 4, 10, 5, 35), False), ('IMG_0004', datetime(2017, 4, 10, 17, 10), True),
                ('IMG_0005', datetime(2017, 4, 24, 23, 50), True), ('IMG_0006', datetime(2017, 4, 25, 0, 20), False)],
    # 時計が合っているカメラ
    'BSN0870': [('IMG_0001', datetime(2023, 10, 15, 15, 50), True), ('IMG_0002', datetime(2023, 12, 1, 3, 0), True),
                ('IMG_0003', datetime(2024, 1, 31, 10, 20), True)],
    # 途中で時計が初期値に戻ったカメラ: はじめの 3 本は合っていて、あとの 3 本は 2017 年
    'BSN0762': [('IMG_0001', datetime(2023, 10, 7, 17, 15), True), ('IMG_0002', datetime(2023, 11, 20, 6, 0), True),
                ('IMG_0003', datetime(2023, 12, 24, 22, 30), True), ('IMG_0004', datetime(2017, 1, 1, 0, 5), True),
                ('IMG_0005', datetime(2017, 1, 20, 4, 0), True), ('IMG_0006', datetime(2017, 2, 10, 9, 0), True)],
    # 設置の時刻の記録がない Station
    'BSN0513': [('IMG_0001', datetime(2023, 10, 6, 14, 55), True), ('IMG_0002', datetime(2024, 1, 28, 12, 20), True)],
    # 前の訪問がない Station、野帳にない Station
    'BSN0600': [('IMG_0001', datetime(2024, 1, 29, 11, 5), True)],
    'BSN0999': [('IMG_0001', datetime(2024, 1, 20, 1, 0), True)],
}


def build(base):
    hdd, nas = os.path.join(base, 'hdd'), os.path.join(base, 'nas', 'PRM_N')
    lines = [REAL_HEADER]
    for st, vids in VIDEOS.items():
        for name, t, has_row in vids:
            for root in (hdd, nas):
                p = os.path.join(root, S, st, name + '.AVI')
                fixture.put(p, (st + name).encode('ascii') * 50)
                os.utime(p, (t.timestamp(), t.timestamp()))
            if has_row:
                # まだ直していない行: DateTimeCorrected は DateTime と同じ
                lines.append('%s,%s,%s,%s.AVI,%s,%s,TRUE,FALSE,%s' % (
                    S, S, st, name, t.strftime(FMT), t.strftime(FMT), REAL_DEFAULT_TAIL))
    # 1 本の動画に行が 2 つあり、DateTime が違う（BSN0734 の IMG_0005）
    lines.append('%s,%s,BSN0734,IMG_0005.AVI,2017-04-24T23:51:00Z,2017-04-24T23:51:00Z,TRUE,FALSE,%s' % (
        S, S, REAL_DEFAULT_TAIL))
    lines.append('N250103,N250103,BSN0734,IMG_0001.AVI,2025-01-06T06:07:00Z,2025-01-06T06:07:00Z,TRUE,FALSE,'
                 + REAL_DEFAULT_TAIL)
    path = os.path.join(base, 'PRM_N.csv')
    with open(path, 'w', encoding='cp932', newline='') as f:
        f.write('\n'.join(lines) + '\n')
    notes = os.path.join(base, 'box', '14_最新のカメラデータ', '野帳写し.xlsx')
    rows = [NOTE_HEADER]
    for n, (d, t, season, state, station, typ, isd, rsd) in enumerate(VISITS, 1):
        rows.append([n, d, t, season, state, station, typ, None, None, 600 + n, isd, 6, 'Browning', 700 + n, rsd, 6,
                     None, None, '中島，学生', '2025/12 に時刻修正' if station == 734 else None])
    rows.append([None] * 6)
    fixture.write_xlsx(notes, rows, phonetic=('中島，学生',))
    return {'hdd': hdd, 'nas': nas, 'csv': path, 'notes': notes}


@pytest.fixture
def env(tmp_path):
    t = build(str(tmp_path / 'tree'))
    store = tm_core.Store(str(tmp_path / 'data'))
    store.save({'sources': [
        {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': t['hdd']},
        {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': t['nas']},
        {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': t['csv']},
    ], 'settings': {'exts': ['avi', 'mp4'], 'notes_path': t['notes']}})
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    return t, store


def rows_of(t):
    """{(Station, File): [行（列名 -> 値）]}（CSV に書かれている順）。"""
    out = {}
    with open(t['csv'], encoding='cp932', newline='') as f:
        for r in csv.DictReader(f):
            if r['Season'] == S:
                out.setdefault((r['Station'], r['File'][:-4]), []).append(r)
    return out


def items_of(store):
    return by_name(tm_core.load_payload(store, S))


def sync(store, **opts):
    o = {'copy': False, 'move': False, 'places': False}
    o.update(opts)
    return tm_sync.run_sync(store, S, o, tm_core.Job('sync', S))


def fixes_of(store):
    con = store.connect(S)
    try:
        return dict(con.execute('SELECT key, offset FROM dtc_fix'))
    finally:
        con.close()


# ---------------------------------------------------------------- 野帳を読む
def test_reading_the_workbook(env):
    t, store = env
    notes = tm_notes.load(t['notes'])
    info = notes['info']
    assert (info['rows'], info['visits'], info['no_time'], info['no_date']) == (14, 14, 1, 0)
    v = notes['visits'][1]
    assert (v['row'], v['when'], v['season'], v['station'], v['type'], v['isd'], v['rsd'], v['state']) == (
        3, datetime(2023, 10, 10, 12, 17), '231006', 734, 'N', '131', '77', '継続')
    assert notes['visits'][9]['when'] is None and notes['visits'][9]['date'] == date(2023, 10, 6)
    assert notes['visits'][12]['date'] == date(2024, 1, 30)             # 文字列で入っている日付
    assert notes['visits'][1]['remarks'] == '2025/12 に時刻修正'
    # ブックの入っているフォルダを指定してもよい。拡張子を付けたフォルダ名で書かれていても見つける
    folder = os.path.dirname(t['notes'])
    assert tm_notes.resolve_path(folder) == t['notes'] and tm_notes.resolve_path(folder + '.xlsx') == t['notes']
    with pytest.raises(tm_notes.NotesError, match='見つかりません'):
        tm_notes.resolve_path(os.path.join(folder, 'ない.xlsx'))
    with pytest.raises(tm_notes.NotesError, match='設定されていません'):
        tm_notes.resolve_path('')
    # 見出しが足りないブックは、理由を付けて断る
    bad = os.path.join(folder, 'bad', 'x.xlsx')
    fixture.write_xlsx(bad, [['Date', 'Time', 'Station'], [date(2024, 1, 1), time(1, 0), 1]])
    with pytest.raises(tm_notes.NotesError, match='Season の見出しがありません'):
        tm_notes.load(bad)
    with open(os.path.join(folder, 'bad', 'y.xlsx'), 'wb') as f:
        f.write(b'not a workbook')
    with pytest.raises(tm_notes.NotesError, match='開けませんでした'):
        tm_notes.load(os.path.join(folder, 'bad', 'y.xlsx'))


def test_install_is_the_previous_visit_of_the_same_station(env):
    t, store = env
    visits = tm_notes.load(t['notes'])['visits']
    w = tm_notes.windows(visits, 'N', '240128')
    assert sorted(w) == [513, 600, 610, 734, 762, 870]
    assert (w[734]['install']['when'], w[734]['retrieval']['when'], w[734]['sd']) == (
        datetime(2023, 10, 10, 12, 17), datetime(2024, 2, 1, 12, 39), 'match')
    assert w[513]['install']['when'] is None and w[513]['sd'] == 'mismatch'
    assert w[600]['install'] is None and w[600]['sd'] == ''
    # 同じ番号でも、Type が違えば別のカメラ
    assert tm_notes.windows(visits, 'W', '240128')[734]['install']['when'] == datetime(2023, 10, 10, 9, 0)
    assert tm_notes.season_code('N240128_07') == ('N', '240128') and tm_notes.station_number('BSN0734') == 734


# ---------------------------------------------------------------- 野帳と照らす
def test_checking_against_the_notes(env):
    t, store = env
    r = tm_core.notes_check(store, S)
    assert (r['season'], r['type'], r['tolerance'], r['absent']) == ('240128', 'N', 60, [610])
    by = {x['station']: x for x in r['stations']}
    assert {k: v['status'] for k, v in by.items()} == {
        'BSN0513': 'ok', 'BSN0600': 'nonote', 'BSN0734': 'check', 'BSN0762': 'check', 'BSN0870': 'ok',
        'BSN0999': 'nonote'}
    # 時計を合わせていないカメラ: 初期値の 0 時を、設置の日時に合わせる（実データの補正 +2473 日 12:17:00 と同じ）
    a = by['BSN0734']
    assert (a['install']['text'], a['retrieval']['text'], a['sd']) == ('2023/10/10 12:17', '2024/02/01 12:39', 'match')
    assert a['first'] == {'id': a['first_id'], 'stem': 'IMG_0001', 'text': '2017/01/01 00:02', 'base': '2017/01/01 00:02'}
    assert '最初の動画が、設置の日時と合いません' in a['issues'] and len(a['proposals']) == 1
    p = a['proposals'][0]
    assert (p['how'], p['offset'], p['offset_text'], p['n'], p['n_change'], p['sure'], p['warn']) == (
        'epoch', int(OFF734.total_seconds()), '+2473 日 12:17:00', 6, 6, True, '')
    assert (p['anchor_base'], p['anchor_true'], p['from'], p['to']) == (
        '2017/01/01 00:00', '2023/10/10 12:17', '2023/10/10 12:19', '2024/02/01 12:37')
    assert (p['first_stem'], p['last_stem']) == ('IMG_0001', 'IMG_0006')
    # 時計が合っているカメラには、提案しない
    assert by['BSN0870']['issues'] == [] and by['BSN0870']['proposals'] == []
    # 途中で時計が戻ったカメラ: 前の区間はそのまま、後ろの区間は、最後の動画を回収の日時に合わせる（おおよそ）
    b = by['BSN0762']
    assert b['n_seg'] == 2 and [(p['how'], p['first_stem'], p['last_stem'], p['n_change'], p['sure'])
                               for p in b['proposals']] == [('asis', 'IMG_0001', 'IMG_0003', 0, True),
                                                            ('last', 'IMG_0004', 'IMG_0006', 3, False)]
    assert b['proposals'][1]['offset'] == int((datetime(2024, 1, 31, 14, 34) - datetime(2017, 2, 10, 9, 0)).total_seconds())
    assert any('範囲の外' in x for x in b['issues']) and any('日時が前' in x for x in b['issues'])
    # 設置の時刻の記録がない Station は、日付で照らす。日時は合っているので提案はしないが、
    # SD カードの番号が合わないこと（別の Station の SD カードかもしれないこと）は知らせる
    c = by['BSN0513']
    assert c['install']['text'] == '2023/10/06' and c['sd'] == 'mismatch' and c['proposals'] == []
    assert c['issues'] == ['回収した SD カード（999）が、一つ前の訪問で入れた SD カード（354）と違います']
    assert any('設置の訪問' in x for x in by['BSN0600']['issues'])
    assert by['BSN0999']['issues'] == ['野帳に、この Season の訪問の記録がありません']
    assert r['count'] == {'ok': 2, 'check': 2, 'nonote': 2, 'proposals': 2, 'change': 9}


def test_values_that_already_fit_the_notes_are_left_alone(env):
    """すでに手で直してある値（野帳と矛盾しない値）には、提案しない。数分のずれは、野帳の時刻より正確なことがある。"""
    t, store = env
    items = items_of(store)
    # 映像に写ったスマホの時刻から、設置を 12:19 として直してある場合（野帳の 12:17 より 2 分遅い）
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:21', 'all')
    a = {x['station']: x for x in tm_core.notes_check(store, S)['stations']}['BSN0734']
    assert (a['status'], a['issues'], a['proposals'], a['n_fix']) == ('ok', [], [], 6)
    assert a['first']['text'] == '2023/10/10 12:21' and a['first']['base'] == '2017/01/01 00:02'


def test_proposals_go_into_the_csv_through_the_sync(env):
    t, store = env
    before = rows_of(t)
    with open(t['csv'], 'rb') as f:
        raw_before = f.read()
    r = tm_core.notes_check(store, S)
    p = {x['station']: x for x in r['stations']}['BSN0734']['proposals'][0]
    res = tm_core.notes_apply(store, S, [{'first_id': p['first_id'], 'last_id': p['last_id'], 'offset': p['offset']}])
    assert (res['n'], res['stations'], [u[1] for u in res['undo']]) == (6, 1, [None] * 6)
    want = {n: (tt + OFF734).strftime(FMT) for n, tt, _h in VIDEOS['BSN0734']}
    items = items_of(store)
    # CSV に行がある動画は「同期で書き換える値」（区分 4）、行がない動画は「これから入る値」（区分 1）
    assert items[('BSN0734', 'IMG_0001')][10:12] == [want['IMG_0001'], 4]
    assert items[('BSN0734', 'IMG_0003')][10:12] == [want['IMG_0003'], 1]
    assert items[('BSN0734', 'IMG_0005')][10:12] == ['2024-02-01T12:07:00Z / 2024-02-01T12:08:00Z', 4]
    assert items[('BSN0870', 'IMG_0001')][10:12] == ['2023-10-15T15:50:00Z', 0]
    assert res['values'][items[('BSN0734', 'IMG_0001')][0]] == [want['IMG_0001'], 4]
    with open(t['csv'], 'rb') as f:
        assert f.read() == raw_before                                    # CSV は、同期するまで変わらない
    assert {x['station']: x for x in tm_core.notes_check(store, S)['stations']}['BSN0734']['status'] == 'ok'
    # 同期の前の確認に、書き換える本数が出る
    counts = tm_sync.csv_counts(store, S)['dtfix']
    assert (counts['items'], counts['rows'], counts['stations'], counts['new'], counts['by']) == (
        4, 5, 1, 2, [['BSN0734', '+2473 日 12:17:00', 4]])

    tm_core.set_decision(store, S, [items[('BSN0734', 'IMG_0003')][0], items[('BSN0734', 'IMG_0006')][0]], 'keep')
    out = sync(store)['csv']
    assert (out['dtc_fix_items'], out['dtc_fixed'], out['dtc_fix_verified'], out['dtc_fix_left'], out['added']) == (
        4, 5, 4, 0, 2)
    assert out['rewritten'] and os.path.isfile(out['backup']) and out['dtc']['fix'] == 2
    after = rows_of(t)
    for name, tt, has_row in VIDEOS['BSN0734']:
        rows = after[('BSN0734', name)]
        # DateTime（カメラの日時）は変えず、DateTimeCorrected だけを、行ごとの DateTime に補正を足した値にする
        assert [r['DateTime'] for r in rows][0] == tt.strftime(FMT)
        assert all(r['DateTimeCorrected'] == (datetime.strptime(r['DateTime'], FMT) + OFF734).strftime(FMT) for r in rows)
        if has_row:
            assert [dict(r, DateTimeCorrected='') for r in rows] == [dict(r, DateTimeCorrected='') for r in before[('BSN0734', name)]]
    assert [r['DateTimeCorrected'] for r in after[('BSN0734', 'IMG_0005')]] == ['2024-02-01T12:07:00Z', '2024-02-01T12:08:00Z']
    # ほかの Station の行と、ほかの Season の行は変わらない
    assert {k: v for k, v in after.items() if k[0] != 'BSN0734'} == {k: v for k, v in before.items() if k[0] != 'BSN0734'}
    with open(t['csv'], encoding='cp932', newline='') as f:
        assert 'N250103,N250103,BSN0734,IMG_0001.AVI,2025-01-06T06:07:00Z,2025-01-06T06:07:00Z,' in f.read()
    # どの行を何から何に変えたかの一覧が残る
    with open(out['record_changes'], encoding='utf-8-sig', newline='') as f:
        rec = list(csv.DictReader(f))
    assert len(rec) == 5 and rec[0] == {'Record': '1', 'Station': 'BSN0734', 'File': 'IMG_0001.AVI',
                                        'Column': 'DateTimeCorrected', 'Old': '2017-01-01T00:02:00Z',
                                        'New': '2023-10-10T12:19:00Z'}
    log = [e for e in store.operations() if e.get('op') == 'csv_rewrite'][-1]
    assert log['dtc_fixed'] == 5 and log['rows'] == 2
    # 書いた修正は片付き、一覧には「同期で入れた値」として出る。野帳との照合も合う
    assert fixes_of(store) == {}
    items = items_of(store)
    assert items[('BSN0734', 'IMG_0001')][10:12] == [want['IMG_0001'], 2]
    assert items[('BSN0734', 'IMG_0003')][10:12] == [want['IMG_0003'], 2]
    assert {x['station']: x for x in tm_core.notes_check(store, S)['stations']}['BSN0734']['status'] == 'ok'
    # もう一度同期しても、何も書き換えない
    again = sync(store)['csv']
    assert (again['dtc_fix_items'], again['dtc_fixed'], again['added'], again['rewritten']) == (0, 0, 0, False)


def test_a_correction_the_csv_already_has_leaves_nothing_to_write(env):
    """CSV の値が、入れた補正どおりになっている動画には、書くことがない（修正の記録を残さない）。"""
    t, store = env
    items = items_of(store)
    i = {n: items[('BSN0870', n)][0] for n, _t, _h in VIDEOS['BSN0870']}
    # 時計が合っている Station で、カメラの日時と同じ日時を入れる（補正 0）: 何も変わらない
    r = tm_core.set_dtc_fix(store, S, i['IMG_0001'], '2023/10/15 15:50', 'all')
    assert (r['offset'], r['n']) == (0, 3) and fixes_of(store) == {}
    assert r['values'][i['IMG_0001']] == ['2023-10-15T15:50:00Z', 0]
    assert tm_sync.csv_counts(store, S)['dtfix']['items'] == 0
    # 修正を入れたあとで、CSV がほかの方法（R など）で同じ値に直されたら、一覧を開いたときに片付ける
    tm_core.set_dtc_fix(store, S, i['IMG_0001'], '2023/10/15 15:52', 'one')
    assert len(fixes_of(store)) == 1
    with open(t['csv'], encoding='cp932', newline='') as f:
        text = f.read()
    line = '%s,%s,BSN0870,IMG_0001.AVI,2023-10-15T15:50:00Z,2023-10-15T15:50:00Z,' % (S, S)
    assert line in text
    with open(t['csv'], 'w', encoding='cp932', newline='') as f:
        f.write(text.replace(line, line.replace('15:50:00Z,2023-10-15T15:50:00Z', '15:50:00Z,2023-10-15T15:52:00Z')))
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    assert items_of(store)[('BSN0870', 'IMG_0001')][10:12] == ['2023-10-15T15:52:00Z', 0] and fixes_of(store) == {}


def test_correction_and_delete_flag_in_the_same_row(env):
    """「削除する」と判断した動画に日時の修正も入っているとき、同じ行の DeleteFlag と DateTimeCorrected の両方を書く。"""
    t, store = env
    items = items_of(store)
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:19', 'all')
    tm_core.set_decision(store, S, [items[('BSN0734', 'IMG_0002')][0]], 'delete')
    before = rows_of(t)
    out = sync(store)['csv']
    assert (out['flagged'], out['dtc_fixed'], out['dtc_fix_items'], out['dtc_fix_verified'], out['flag_verified']) == (1, 5, 4, 4, 1)
    after = rows_of(t)
    r = after[('BSN0734', 'IMG_0002')][0]
    assert (r['DeleteFlag'], r['DateTime'], r['DateTimeCorrected']) == (
        'TRUE', '2017-03-16T10:15:00Z', (datetime(2017, 3, 16, 10, 15) + OFF734).strftime(FMT))
    assert dict(r, DeleteFlag='', DateTimeCorrected='') == dict(before[('BSN0734', 'IMG_0002')][0], DeleteFlag='', DateTimeCorrected='')
    with open(out['record_changes'], encoding='utf-8-sig', newline='') as f:
        rec = [(x['File'], x['Column']) for x in csv.DictReader(f)]
    assert rec.count(('IMG_0002.AVI', 'DeleteFlag')) == 1 and rec.count(('IMG_0002.AVI', 'DateTimeCorrected')) == 1 and len(rec) == 6


def test_the_sync_can_leave_the_corrections_unwritten(env):
    t, store = env
    items = items_of(store)
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:19', 'all')
    with open(t['csv'], 'rb') as f:
        raw = f.read()
    out = sync(store, dtfix=False)['csv']
    assert (out['dtc_fix_items'], out['dtc_fixed'], out['rewritten']) == (0, 0, False)
    with open(t['csv'], 'rb') as f:
        assert f.read() == raw
    assert len(fixes_of(store)) == 6                                    # 修正は、書く予定のまま残る


# ---------------------------------------------------------------- 日時の手動修正
def test_manual_correction_for_one_video_and_those_after_or_before(env):
    t, store = env
    items = items_of(store)
    i = {n: items[('BSN0762', n)][0] for n, _t, _h in VIDEOS['BSN0762']}
    d = tm_core.item_detail(store, S, i['IMG_0005'])['dtfix']
    assert (d['base'], d['csv'], d['fix'], d['now'], d['breaks'], d['seg']) == (
        '2017-01-20T04:00:00Z', '2017-01-20T04:00:00Z', None, 0, 1, ['IMG_0004', 'IMG_0006'])
    assert (d['n_after'], d['n_before'], d['n_after_all'], d['n_before_all'], d['n_station']) == (2, 2, 2, 5, 6)
    # 正しい日時を入れた動画から後ろへ: 補正は「正しい日時 − カメラの日時」
    r = tm_core.set_dtc_fix(store, S, i['IMG_0005'], '2024/01/11 09:30', 'after')
    off = int((datetime(2024, 1, 11, 9, 30) - datetime(2017, 1, 20, 4, 0)).total_seconds())
    assert (r['station'], r['offset'], r['n'], r['first'], r['last']) == ('BSN0762', off, 2, 'IMG_0005', 'IMG_0006')
    assert r['offset_text'] == tm_core.offset_text(off) and r['undo'] == [[i['IMG_0005'], None], [i['IMG_0006'], None]]
    assert r['values'][i['IMG_0005']] == ['2024-01-11T09:30:00Z', 4]
    assert r['values'][i['IMG_0006']] == [(datetime(2017, 2, 10, 9, 0) + timedelta(seconds=off)).strftime(FMT), 4]
    assert r['values'][i['IMG_0004']] == ['2017-01-01T00:05:00Z', 0]
    # 前へ: カメラの日時が戻るところ（IMG_0004 の前）で止まる。時計が合っていた区間は変えない
    r = tm_core.set_dtc_fix(store, S, i['IMG_0005'], '2024/01/11 09:30', 'before')
    assert (r['n'], r['first'], r['last']) == (2, 'IMG_0004', 'IMG_0005')
    assert r['undo'] == [[i['IMG_0004'], None], [i['IMG_0005'], off]]
    assert sorted(fixes_of(store).values()) == [off] * 3
    d = tm_core.item_detail(store, S, i['IMG_0004'])
    assert (d['dtfix']['fix'], d['dtfix']['fix_text'], d['dtfix']['n_fix']) == (off, tm_core.offset_text(off), 3)
    assert d['dtc_row'] == [(datetime(2017, 1, 1, 0, 5) + timedelta(seconds=off)).strftime(FMT), 4]
    # 止めないことも選べる（Station の最初まで）
    r = tm_core.set_dtc_fix(store, S, i['IMG_0005'], '2024/01/11 09:30', 'before', stop=False)
    assert (r['n'], r['first']) == (5, 'IMG_0001')
    # 元に戻す
    back = tm_core.restore_dtc_fixes(store, S, r['undo'])
    assert back['n'] == 5 and sorted(fixes_of(store).values()) == [off] * 3
    assert back['values'][i['IMG_0001']] == ['2023-10-07T17:15:00Z', 0]
    # その動画だけ。秒まで入れてもよい
    r = tm_core.set_dtc_fix(store, S, i['IMG_0001'], '2023-10-07 17:16:30', 'one')
    assert (r['n'], r['offset'], r['values'][i['IMG_0001']]) == (1, 90, ['2023-10-07T17:16:30Z', 4])
    # 取り消す: その動画だけ、Station のすべて
    c = tm_core.clear_dtc_fix(store, S, i['IMG_0001'], 'one')
    assert (c['n'], c['undo'], c['values'][i['IMG_0001']]) == (1, [[i['IMG_0001'], 90]], ['2023-10-07T17:15:00Z', 0])
    c = tm_core.clear_dtc_fix(store, S, i['IMG_0001'], 'all')
    assert c['n'] == 3 and fixes_of(store) == {}
    # 読めない日時は、入れ方を知らせて断る
    for bad in ('', '12/12 13:56', 'あした'):
        with pytest.raises(ValueError, match='2026/12/12 13:56'):
            tm_core.set_dtc_fix(store, S, i['IMG_0001'], bad, 'one')
    assert fixes_of(store) == {}


def test_corrections_survive_a_rescan_and_follow_the_previous_video(env):
    t, store = env
    items = items_of(store)
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:19', 'all')
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    assert len(fixes_of(store)) == 6
    items = items_of(store)
    assert items[('BSN0734', 'IMG_0003')][10:12] == [(datetime(2017, 4, 10, 5, 35) + OFF734).strftime(FMT), 1]
    # 行ごとに入力した DateTimeCorrected は、修正より優先する
    i3 = items[('BSN0734', 'IMG_0003')][0]
    assert tm_core.set_field(store, S, i3, 'csv_fields', {'DateTimeCorrected': '2024-01-17T18:00:00Z'}) == [
        '2024-01-17T18:00:00Z', 1]
    tm_core.set_field(store, S, i3, 'csv_fields', {})
    # 修正を取り消した動画は、「一つ前の動画の補正」で、直前の動画に入れてある修正に従う
    tm_core.clear_dtc_fix(store, S, i3, 'one')
    tm_core.set_station_dtc(store, S, i3, 'prev', budget=0.0)
    assert items_of(store)[('BSN0734', 'IMG_0003')][10:12] == [(datetime(2017, 4, 10, 5, 35) + OFF734).strftime(FMT), 1]


def test_added_rows_follow_the_corrections_written_in_the_same_sync(env):
    """足す行の「一つ前の動画の補正」は、同じ同期で書く日時の修正に合わせる（確認に出る値と、書く値が同じ）。"""
    t, store = env
    items = items_of(store)
    i3, i6 = items[('BSN0734', 'IMG_0003')][0], items[('BSN0734', 'IMG_0006')][0]
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:19', 'all')
    tm_core.clear_dtc_fix(store, S, i6, 'one')                 # IMG_0006 は、一つ前の動画（IMG_0005）の補正に従わせる
    tm_core.set_station_dtc(store, S, i6, 'prev', budget=0.0)
    off = int(OFF734.total_seconds())
    want3 = (datetime(2017, 4, 10, 5, 35) + OFF734).strftime(FMT)
    want6 = (datetime(2017, 4, 25, 0, 20) + OFF734).strftime(FMT)
    # 詳細に出る「入る値」: 修正を入れてある動画はその補正、入れていない動画は一つ前の動画の（これから書く）補正
    d3, d6 = tm_core.item_detail(store, S, i3)['fill_dtc'], tm_core.item_detail(store, S, i6)['fill_dtc']
    assert (d3['text'], d3['origin'], d3['offset'], d3['ref']) == (want3, 'fix', '+2473 日 12:17:00', None)
    assert (d6['text'], d6['origin'], d6['ref']['stem'], d6['ref']['seconds']) == (want6, 'prev', 'IMG_0005', off)
    assert tm_core.item_detail(store, S, i6)['dtc_station']['refs'] == [['+2473 日 12:17:00', 4]]
    tm_core.set_decision(store, S, [i3, i6], 'keep')
    pre = tm_sync.csv_counts(store, S)['dtc']
    assert (pre['n'], pre['fix'], pre['prev'], pre['shift'], pre['zero']) == (2, 1, 1, 1, 0)
    assert pre['by'] == [['BSN0734', '+2473 日 12:17:00', 1, 'IMG_0005']]
    out = sync(store)['csv']
    assert (out['added'], out['dtc']['fix'], out['dtc']['shift'], out['dtc_fixed']) == (2, 1, 1, 5)
    after = rows_of(t)
    assert after[('BSN0734', 'IMG_0003')][0]['DateTimeCorrected'] == want3
    assert after[('BSN0734', 'IMG_0006')][0]['DateTimeCorrected'] == want6
    assert fixes_of(store) == {}


def test_updated_copy_of_the_csv_gets_the_corrections_too(env):
    t, store = env
    items = items_of(store)
    tm_core.set_dtc_fix(store, S, items[('BSN0734', 'IMG_0001')][0], '2023/10/10 12:19', 'all')
    with open(t['csv'], 'rb') as f:
        raw = f.read()
    res = tm_core.export_csv(store, S, {}, tm_core.Job('x', S))
    assert (res['dtc_fix_items'], res['dtc_fixed']) == (4, 5)
    with open(t['csv'], 'rb') as f:
        assert f.read() == raw
    with open(res['path'], encoding='cp932', newline='') as f:
        rows = [r for r in csv.DictReader(f) if r['Season'] == S and r['Station'] == 'BSN0734']
    assert all(r['DateTimeCorrected'] == (datetime.strptime(r['DateTime'], FMT) + OFF734).strftime(FMT) for r in rows)
    assert len(fixes_of(store)) == 6                                    # 別名の書き出しでは、修正は片付けない


# ---------------------------------------------------------------- 正とするファイルをまとめて選ぶ
def test_choosing_the_file_to_keep_in_bulk(tmp_path):
    base = str(tmp_path / 'tree')
    hdd, nas = os.path.join(base, 'hdd'), os.path.join(base, 'nas')
    sizes = {   # 動画 -> (HDD の大きさ, NAS の大きさ)
        'IMG_0001': (5000, 5000), 'IMG_0002': (5000, 3000), 'IMG_0003': (2000, 6000), 'IMG_0004': (4000, None)}
    for n, (name, (a, b)) in enumerate(sizes.items()):
        for root, size, age in ((hdd, a, 100), (nas, b, 50)):
            if size is not None:
                p = os.path.join(root, S, 'BSN0001', name + '.AVI')
                fixture.put(p, b'x' * size)
                os.utime(p, (1700000000 + n * 1000 - age, 1700000000 + n * 1000 - age))
    # 同じ保存場所に、同じ名前で大きさの違うファイルが 2 つ（Season フォルダが 2 つある）
    for folder, size in ((S + '_P01', 1000), (S + '_P02', 1500)):
        fixture.put(os.path.join(hdd, folder, 'BSN0002', 'IMG_0001.AVI'), b'y' * size)
    fixture.put(os.path.join(nas, S, 'BSN0002', 'IMG_0001.AVI'), b'y' * 1500)
    store = tm_core.Store(str(tmp_path / 'data'))
    store.save({'sources': [{'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': hdd},
                            {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': nas}], 'settings': {'exts': ['avi']}})
    tm_core.run_scan(store, S, tm_core.Job('scan', S))
    items = {(p_['stations'][a[1]], a[2]): a for p_ in [tm_core.load_payload(store, S)] for a in p_['items']}
    ids = [a[0] for a in items.values()]
    i = {k[1] if k[0] == 'BSN0001' else 'DUP': v[0] for k, v in items.items()}

    def picks():
        con = store.connect(S)
        try:
            return {r[0]: r[1] or '' for r in con.execute('SELECT id, pick FROM items')}
        finally:
            con.close()
    # 大きいほう: サイズ違いの 2 本と、重複の 1 本に付く。同じ大きさの動画と、片方にしかない動画は、選ぶ必要がない
    r = tm_core.set_picks(store, S, ids, 'largest')
    assert (r['n'], r['skipped']) == (3, {'notneeded': 2, 'none': 0, 'several': 0})
    assert r['values'] == {i['IMG_0002']: 0, i['IMG_0003']: 1, i['DUP']: 0}      # 選んだ保存場所（一覧の列の番号）
    assert {a[0]: a[12] for a in tm_core.load_payload(store, S)['items']} == {
        i['IMG_0001']: -1, i['IMG_0002']: 0, i['IMG_0003']: 1, i['IMG_0004']: -1, i['DUP']: 0}
    p = picks()
    assert (p[i['IMG_0002']], p[i['IMG_0003']], p[i['IMG_0001']], p[i['IMG_0004']]) == (
        'hdd:IMG_0002.AVI', 'nas:IMG_0003.AVI', '', '')
    assert p[i['DUP']] == 'hdd:%s_P02/BSN0002/IMG_0001.AVI' % S            # HDD と NAS の 1500 は同じ内容。先の保存場所
    assert sorted(u[1] for u in r['undo']) == ['', '', '']
    # 小さいほう、保存場所で
    assert tm_core.set_picks(store, S, ids, 'smallest')['n'] == 3
    p = picks()
    assert (p[i['IMG_0002']], p[i['IMG_0003']], p[i['DUP']]) == (
        'nas:IMG_0002.AVI', 'hdd:IMG_0003.AVI', 'hdd:%s_P01/BSN0002/IMG_0001.AVI' % S)
    r = tm_core.set_picks(store, S, ids, 'src:nas')
    p = picks()
    assert (p[i['IMG_0002']], p[i['IMG_0003']], p[i['DUP']]) == ('nas:IMG_0002.AVI', 'nas:IMG_0003.AVI', 'nas:IMG_0001.AVI')
    assert r['n'] == 2                                                   # IMG_0002 は、もう NAS になっている
    # HDD を選ぶと、HDD に大きさの違うファイルが 2 つある動画は決められないので、そのままにして知らせる
    r = tm_core.set_picks(store, S, ids, 'src:hdd')
    assert (r['n'], r['skipped']['several']) == (2, 1) and picks()[i['DUP']] == 'nas:IMG_0001.AVI'
    # 更新日時が新しいほう（NAS のほうが新しい）、選択を外す、元に戻す
    assert tm_core.set_picks(store, S, [i['IMG_0002']], 'newest')['undo'] == [[i['IMG_0002'], 'hdd:IMG_0002.AVI']]
    r = tm_core.set_picks(store, S, ids, 'clear')
    assert r['n'] == 3 and set(picks().values()) == {''}
    assert set(r['values'].values()) == {-1}
    back = tm_core.restore_picks(store, S, r['undo'])
    assert picks()[i['IMG_0002']] == 'nas:IMG_0002.AVI' and back['values'][i['IMG_0002']] == 1
    with pytest.raises(ValueError):
        tm_core.set_picks(store, S, ids, 'biggest')
    with pytest.raises(ValueError):
        tm_core.set_picks(store, S, ids, 'src:box')
    # 選んだものは、同期の計画に使われる（「正とするファイルが選ばれていません」にならない）
    tm_core.set_decision(store, S, [i['IMG_0002']], 'keep')
    plan = tm_sync.sync_counts(store, S)
    assert not plan['summary'].get('skip')
    assert json.dumps(plan, ensure_ascii=False)


# ---------------------------------------------------------------- 画面が使う API
def test_api_routes(tmp_path):
    import subprocess
    import time as _time
    from test_http import Client, free_port
    t = build(str(tmp_path / 'tree'))
    port = free_port()
    proc = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), 'app.py'), '--port', str(port),
                             '--data-dir', str(tmp_path / 'data'), '--no-browser', '--allow-quit'],
                            env=dict(os.environ, TRAPMATCH_NO_OPEN='1', PYTHONIOENCODING='utf-8'),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    c = Client(port)
    try:
        for _ in range(100):
            try:
                c.get('/api/ping')
                break
            except OSError:
                _time.sleep(0.05)
        sources = [{'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': t['hdd']},
                   {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': t['nas']},
                   {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': t['csv']}]
        st, cfg = c.post('/api/config', {'sources': sources, 'settings': {'exts': ['avi'], 'notes_path': ''}})
        assert st == 200 and cfg['config']['settings']['notes_path'] == ''
        assert c.post('/api/scan', {'season': S})[0] == 200 and c.wait_job()['state'] == 'done'
        # 野帳の場所がない、見つからないときは、理由を返す
        st, e = c.get('/api/notes?season=' + S)
        assert st == 400 and '設定されていません' in e['error']
        st, cfg = c.post('/api/config', {'sources': sources, 'settings': {
            'exts': ['avi'], 'notes_path': os.path.dirname(t['notes'])}})
        assert st == 200
        st, r = c.get('/api/notes?season=' + S)
        assert st == 200 and r['path'] == t['notes'] and r['count']['check'] == 2
        p = {x['station']: x for x in r['stations']}['BSN0734']['proposals'][0]
        st, a = c.post('/api/notes', {'season': S, 'picks': [
            {'first_id': p['first_id'], 'last_id': p['last_id'], 'offset': p['offset']}]})
        assert st == 200 and a['n'] == 6 and a['values'][str(p['first_id'])] == ['2023-10-10T12:19:00Z', 4]
        st, items = c.get('/api/items?season=' + S)
        row = [x for x in items['items'] if x[0] == p['first_id']][0]
        assert row[10:12] == ['2023-10-10T12:19:00Z', 4]
        # 元に戻す
        st, b = c.post('/api/dtfix', {'season': S, 'pairs': a['undo']})
        assert st == 200 and b['n'] == 6 and b['values'][str(p['first_id'])] == ['2017-01-01T00:02:00Z', 0]
        # 手動の修正、取り消し
        st, d = c.post('/api/dtfix', {'season': S, 'id': p['last_id'], 'time': '2024/02/01 12:30', 'scope': 'before'})
        assert st == 200 and (d['n'], d['first'], d['last']) == (6, 'IMG_0001', 'IMG_0006')
        st, det = c.get('/api/item?season=%s&id=%d' % (S, p['last_id']))
        assert det['dtfix']['fix'] == d['offset'] and det['dtc_row'] == ['2024-02-01T12:30:00Z', 1]
        st, d = c.post('/api/dtfix', {'season': S, 'id': p['last_id'], 'clear': 'all'})
        assert st == 200 and d['n'] == 6
        st, e = c.post('/api/dtfix', {'season': S, 'id': p['last_id'], 'time': '13:56', 'scope': 'one'})
        assert st == 400 and '2026/12/12 13:56' in e['error']
        st, e = c.post('/api/dtfix', {'season': S, 'id': p['last_id'], 'time': '2024/02/01 12:30', 'scope': 'some'})
        assert st == 400
        st, e = c.post('/api/dtfix', {'season': S, 'id': 99999, 'time': '2024/02/01 12:30'})
        assert st == 404
        # 正とするファイルの一括選択（この試験の動画は、どれも 2 か所で同じなので、選ぶものはない）
        st, k = c.post('/api/pick', {'season': S, 'ids': [x[0] for x in items['items']], 'rule': 'largest'})
        assert st == 200 and k['n'] == 0 and k['skipped']['notneeded'] == len(items['items'])
        st, e = c.post('/api/pick', {'season': S, 'ids': [1], 'rule': 'x'})
        assert st == 400
        # 同期の前の確認に、書き換える本数が出る
        c.post('/api/dtfix', {'season': S, 'id': p['first_id'], 'time': '2023/10/10 12:19', 'scope': 'all'})
        st, plan = c.post('/api/export', {'season': S, 'kind': 'sync_counts'})
        assert st == 200 and (plan['csv']['dtfix']['rows'], plan['csv']['dtfix']['new']) == (5, 2)
    finally:
        try:
            c.post('/api/quit', {})
        except OSError:
            pass
        proc.wait(timeout=10)
