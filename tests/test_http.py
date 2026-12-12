# -*- coding: utf-8 -*-
"""サーバーを実際に起動して、画面が使う API を試す。"""
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import time

import pytest
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import fixture  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client(object):
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        h = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            h.setdefault('Content-Type', 'application/json')
        con.request(method, path, body=data, headers=h)
        r = con.getresponse()
        raw = r.read()
        con.close()
        return r, raw

    def get(self, path, **kw):
        r, raw = self.request('GET', path, **kw)
        return r.status, json.loads(raw.decode('utf-8'))

    def post(self, path, body, **kw):
        r, raw = self.request('POST', path, body=body, **kw)
        return r.status, json.loads(raw.decode('utf-8'))

    def wait_job(self):
        for _ in range(400):
            st, j = self.get('/api/job')
            if j['job'] and j['job']['state'] != 'running':
                return j['job']
            time.sleep(0.05)
        raise AssertionError('job did not finish')


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    base = str(tmp_path_factory.mktemp('http'))
    tree = fixture.build(os.path.join(base, 'tree'))
    port = free_port()
    env = dict(os.environ, TRAPMATCH_NO_OPEN='1', PYTHONIOENCODING='utf-8')
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'app.py'), '--port', str(port),
                             '--data-dir', os.path.join(base, 'data'), '--no-browser', '--allow-quit'],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    c = Client(port)
    for _ in range(100):
        try:
            c.get('/api/ping')
            break
        except OSError:
            time.sleep(0.05)
    st, cfg = c.post('/api/config', {'sources': [
        {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': tree['hdd']},
        {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': tree['nas']},
        {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': tree['csv']},
    # この試験の動画には撮影日時を埋め込んであるので、DateTime の取得元を「埋め込まれた撮影日時、なければ更新日時」にする
    # （既定は、動画を開かずにファイルの更新日時を使う）
    ], 'settings': {'exts': ['avi', 'mp4', 'mov', 'webm'], 'dt_source': 'embedded_mtime'}})
    assert st == 200
    yield c, tree
    try:
        c.post('/api/quit', {})
    except OSError:
        pass
    proc.wait(timeout=10)


def ids(c):
    st, p = c.get('/api/items?season=' + fixture.SEASON)
    assert st == 200 and p['scanned']
    return {(p['stations'][a[1]], a[2]): a for a in p['items']}, p


def test_state_and_seasons(server):
    c, tree = server
    st, s = c.get('/api/state')
    assert st == 200 and s['app'] == 'TrapMatch' and len(s['config']['sources']) == 3
    st, s = c.get('/api/seasons')
    assert s['seasons'] == ['N260101', 'N250101']
    st, p = c.get('/api/items?season=N260101')
    assert p == {'season': 'N260101', 'scanned': False}


def test_scan_and_items(server):
    c, tree = server
    st, r = c.post('/api/scan', {'season': fixture.SEASON})
    assert st == 200
    job = c.wait_job()
    assert job['state'] == 'done' and job['result']['items'] == 19
    items, p = ids(c)
    assert len(items) == 19 and items[('BSN0001', 'IMG_0007')][3] == 5
    st, d = c.get('/api/item?season=%s&id=%d' % (fixture.SEASON, items[('BSN0001', 'IMG_0008')][0]))
    assert d['embedded']['text'] == '2026/01/02 03:04:05'
    st, e = c.get('/api/item?season=%s&id=99999' % fixture.SEASON)
    assert st == 404 and 'error' in e


def test_scan_with_suffix_is_the_same_season(server):
    """Season 名の後ろに文字を付けて走査しても、先頭の英字と数字 6 桁が同じなら同じ Season になる。"""
    c, tree = server
    st, r = c.post('/api/scan', {'season': fixture.SEASON + '_P01'})
    assert st == 200 and r['job']['season'] == fixture.SEASON
    job = c.wait_job()
    assert job['state'] == 'done' and job['result'] == {'season': fixture.SEASON, 'items': 19}
    st, s = c.get('/api/seasons')
    assert [x['season'] for x in s['projects']] == [fixture.SEASON]
    st, p = c.get('/api/items?season=' + fixture.SEASON)
    assert p['season_prefix'] is True and [x['dirs'] for x in p['sources']] == [[fixture.SEASON], [fixture.SEASON], []]
    st, cfg = c.get('/api/state')
    assert cfg['config']['settings']['season_prefix'] is True


def test_media_range(server):
    c, tree = server
    items, p = ids(c)
    i = items[('BSN0001', 'IMG_0008')][0]
    path = os.path.join(tree['nas'], fixture.SEASON, 'BSN0001', 'IMG_0008.MP4')
    raw_all = open(path, 'rb').read()
    url = '/media?season=%s&id=%d&src=nas&n=0' % (fixture.SEASON, i)
    r, raw = c.request('GET', url)
    assert r.status == 200 and raw == raw_all and r.getheader('Content-Type') == 'video/mp4'
    assert r.getheader('Accept-Ranges') == 'bytes'
    r, raw = c.request('GET', url, headers={'Range': 'bytes=100-299'})
    assert r.status == 206 and raw == raw_all[100:300]
    assert r.getheader('Content-Range') == 'bytes 100-299/%d' % len(raw_all)
    r, raw = c.request('GET', url, headers={'Range': 'bytes=-50'})
    assert r.status == 206 and raw == raw_all[-50:]
    r, raw = c.request('GET', url, headers={'Range': 'bytes=%d-' % (len(raw_all) - 10)})
    assert r.status == 206 and raw == raw_all[-10:]
    r, raw = c.request('GET', url, headers={'Range': 'bytes=%d-' % (len(raw_all) + 5)})
    assert r.status == 416
    r, raw = c.request('GET', '/media?season=%s&id=%d&src=hdd&n=0' % (fixture.SEASON, i))
    assert r.status == 404      # HDD にはない


def test_avi_frames_and_transcode(server):
    c, tree = server
    items, p = ids(c)
    i = items[('BSN0001', 'IMG_0001')][0]
    st, info = c.get('/api/avinfo?season=%s&id=%d&src=hdd&n=0' % (fixture.SEASON, i))
    assert st == 200 and info['mjpeg'] and info['n'] == 30 and abs(info['fps'] - 15) < 1e-6 and info['token']
    for k in (0, 29, 500):
        r, raw = c.request('GET', '/frame?t=%s&i=%d' % (info['token'], k))
        assert r.status == 200 and r.getheader('Content-Type') == 'image/jpeg'
        im = Image.open(io.BytesIO(raw))
        im.load()
        assert im.size == (160, 120)
    r, raw = c.request('GET', '/frame?t=nope&i=0')
    assert r.status == 404
    if info['ffmpeg']:
        r, raw = c.request('GET', '/transcode?season=%s&id=%d&src=hdd&n=0' % (fixture.SEASON, i))
        assert r.status == 200 and raw[4:8] == b'ftyp' and len(raw) > 1000


def test_decide_field_and_exports(server):
    c, tree = server
    items, p = ids(c)
    S = fixture.SEASON
    k = [items[('BSN0001', n)][0] for n in ('IMG_0008', 'IMG_0009')]
    st, r = c.post('/api/decide', {'season': S, 'ids': k, 'decision': 'keep'})
    assert r == {'ok': True, 'count': 2}
    st, r = c.post('/api/decide', {'season': S, 'ids': k, 'decision': 'bogus'})
    assert st == 400
    st, r = c.post('/api/field', {'season': S, 'id': k[0], 'field': 'memo', 'value': 'メモ'})
    assert st == 200
    st, r = c.post('/api/decide', {'season': S, 'pairs': [[k[1], '']]})
    assert st == 200
    items, p = ids(c)
    assert items[('BSN0001', 'IMG_0008')][5:7] == ['k', 'メモ'] and items[('BSN0001', 'IMG_0009')][5] == ''
    st, r = c.post('/api/export', {'season': S, 'kind': 'result'})
    assert st == 200 and os.path.isfile(r['path']) and r['rows'] == 19
    st, r2 = c.post('/api/openpath', {'path': r['path']})
    assert st == 200
    st, r2 = c.post('/api/openpath', {'path': tree['csv']})
    assert st == 400
    st, r = c.post('/api/export', {'season': S, 'kind': 'plan'})
    assert st == 200 and os.path.isfile(r['path'])
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv_counts'})
    assert r['add'] == 1 and r['ext'] == 1
    assert r['add_defaults'] == [['Species', 'Add']] and p['csv']['defaults'] == {'4': 'Add'}
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv', 'options': {}})
    assert st == 200
    job = c.wait_job()
    assert job['state'] == 'done' and job['result']['added'] == 1 and job['result']['ext_updated'] == 1
    assert os.path.isfile(job['result']['path'])
    out = open(job['result']['path'], encoding='utf-8-sig', newline='').read().split('\r\n')
    assert 'N260101,BSN0001,IMG_0008.MP4,2026/01/02 03:04:05,Add,' in out
    # 追加する行の既定値は設定で変えられ、設定のほかの項目を保存し直しても消えない
    st, state = c.get('/api/state')
    conf = state['config']
    assert conf['settings']['add_defaults']['Species'] == 'Add'
    saved = json.loads(json.dumps(conf))
    conf['settings']['add_defaults'] = {'Species': 'New', 'Note': 'added in {Season}'}
    st, r = c.post('/api/config', conf)
    assert st == 200 and r['config']['settings']['add_defaults'] == {'Species': 'New', 'Note': 'added in {Season}'}
    conf2 = r['config']
    conf2['settings']['autoplay'] = False
    st, r = c.post('/api/config', conf2)
    assert r['config']['settings']['add_defaults'] == {'Species': 'New', 'Note': 'added in {Season}'}
    items, p = ids(c)
    assert p['csv']['defaults'] == {'4': 'New', '5': 'added in N260101'}
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv', 'options': {}})
    job = c.wait_job()
    out = open(job['result']['path'], encoding='utf-8-sig', newline='').read().split('\r\n')
    assert 'N260101,BSN0001,IMG_0008.MP4,2026/01/02 03:04:05,New,added in N260101' in out
    c.post('/api/config', saved)
    st, r = c.post('/api/export', {'season': S, 'kind': 'dtcheck'})
    job = c.wait_job()
    assert job['state'] == 'done' and job['result']['sampled'] == 15


def test_memo_for_the_whole_station(server):
    """メモを、同じ Station の動画すべてに入れる。別のメモがある動画は、指定したときだけ書き換える。"""
    c, tree = server
    S = fixture.SEASON
    items, p = ids(c)
    before = {k: a[6] for k, a in items.items()}
    assert before[('BSN0001', 'IMG_0008')] == 'メモ'                 # 前の試験で入れたメモ
    src = items[('BSN0001', 'IMG_0001')][0]
    n_st = sum(1 for k in items if k[0] == 'BSN0001')
    st, r = c.post('/api/memo', {'season': S, 'id': src, 'memo': '時計がずれている'})
    assert st == 200 and (r['station'], r['total'], r['kept'], len(r['changed'])) == ('BSN0001', n_st, 1, n_st - 1)
    now = {k: a[6] for k, a in ids(c)[0].items()}
    assert all(v == ('メモ' if k == ('BSN0001', 'IMG_0008') else '時計がずれている') for k, v in now.items() if k[0] == 'BSN0001')
    assert all(v == before[k] for k, v in now.items() if k[0] != 'BSN0001')
    st, r2 = c.post('/api/memo', {'season': S, 'id': src, 'memo': '時計がずれている', 'overwrite': True})
    assert [x[1] for x in r2['changed']] == ['メモ'] and r2['kept'] == 0
    # 元に戻す（変える前のメモの組を送る）
    st, u = c.post('/api/memo', {'season': S, 'pairs': r2['changed'] + r['changed']})
    assert u == {'ok': True, 'count': n_st}
    assert {k: a[6] for k, a in ids(c)[0].items()} == before
    st, r = c.post('/api/memo', {'season': S, 'id': 99999999, 'memo': 'x'})
    assert st == 404
    # 足す行の DateTimeCorrected の入れ方は、設定として保存される
    st, state = c.get('/api/state')
    conf = state['config']
    assert conf['settings']['dtc_mode'] == 'same'                # 既定は「動画の日時のまま」
    conf['settings']['dtc_mode'] = 'prev'
    st, r = c.post('/api/config', conf)
    assert st == 200 and r['config']['settings']['dtc_mode'] == 'prev'
    conf['settings']['dtc_mode'] = 'same'
    assert c.post('/api/config', conf)[0] == 200
    # Season 全体で動画の日時を読み進める要求（DateTimeCorrected 列のない CSV では、読むものがない）
    st, r = c.post('/api/dtc', {'season': S, 'all': True, 'read': True, 'fresh': True, 'first': 'BSN0001'})
    assert st == 200 and r == {'values': {}, 'pending': 0, 'unreadable': 0}
    st, r = c.post('/api/dtc', {'season': S, 'all': True})
    assert st == 200 and r == {'values': {}, 'pending': 0, 'default': 'same'}


def test_guards(server):
    c, tree = server
    r, raw = c.request('GET', '/api/state', headers={'Host': 'evil.example:80'})
    assert r.status == 403
    r, raw = c.request('POST', '/api/decide', headers={'Content-Type': 'text/plain'})
    assert r.status == 415
    r, raw = c.request('GET', '/static/../app.py')
    assert r.status == 404
    r, raw = c.request('GET', '/')
    assert r.status == 200 and b'TrapMatch' in raw
    st, b = c.get('/api/browse?mode=csv&path=' + os.path.dirname(tree['csv']).replace(' ', '%20'))
    assert st == 200 and any(f['name'] == 'list.csv' for f in b['files'])
    st, b = c.get('/api/browse?path=')
    assert st == 200 and b['parent'] is None and b['dirs']


def test_scan_error_is_reported(server):
    c, tree = server
    st, cfg = c.get('/api/state')
    conf = cfg['config']
    saved = json.loads(json.dumps(conf))
    conf['sources'][1]['path'] = os.path.join(tree['nas'], 'missing')
    c.post('/api/config', conf)
    st, r = c.post('/api/scan', {'season': fixture.SEASON})
    job = c.wait_job()
    assert job['state'] == 'error' and 'NAS' in job['error']
    c.post('/api/config', saved)


def test_transcode_supports_range(server):
    c, tree = server
    items, p = ids(c)
    i = items[('BSN0001', 'IMG_0001')][0]
    st, info = c.get('/api/avinfo?season=%s&id=%d&src=hdd&n=0' % (fixture.SEASON, i))
    if not info['ffmpeg']:
        pytest.skip('ffmpeg がない')
    url = '/transcode?season=%s&id=%d&src=hdd&n=0' % (fixture.SEASON, i)
    r, whole = c.request('GET', url)
    assert r.status == 200 and r.getheader('Content-Length') == str(len(whole))
    r, part = c.request('GET', url, headers={'Range': 'bytes=10-99'})
    assert r.status == 206 and part == whole[10:100]


def test_no_changes_while_scanning(server, monkeypatch):
    c, tree = server
    items, p = ids(c)
    i = items[('BSN0001', 'IMG_0001')][0]
    # 大きめの CSV を足して、走査に少し時間がかかるようにする
    extra = os.path.join(os.path.dirname(tree['csv']), 'big.csv')
    with open(tree['csv'], 'r', encoding='utf-8-sig', newline='') as f:
        base = f.read()
    with open(extra, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(base)
        for k in range(400000):
            f.write('N2%05d,BSN%04d,IMG_%04d.AVI,2025/01/08 10:00:00,deer,\r\n' % (k % 40, k % 200, k % 9000))
    st, cfg = c.get('/api/state')
    conf = cfg['config']
    saved = json.loads(json.dumps(conf))
    conf['sources'][2]['path'] = extra
    c.post('/api/config', conf)
    st, r = c.post('/api/scan', {'season': fixture.SEASON + '_P02'})      # 後ろに文字が付いていても同じ Season
    assert st == 200
    st, r = c.post('/api/decide', {'season': fixture.SEASON, 'ids': [i], 'decision': 'keep'})
    st2, r2 = c.post('/api/field', {'season': fixture.SEASON.lower(), 'id': i, 'field': 'memo', 'value': 'x'})
    job = c.wait_job()
    assert job['state'] == 'done'
    assert st == 409 and st2 == 409, (st, st2)
    st, r = c.post('/api/decide', {'season': fixture.SEASON, 'ids': [i], 'decision': ''})
    assert st == 200
    c.post('/api/config', saved)
    c.post('/api/scan', {'season': fixture.SEASON})
    assert c.wait_job()['state'] == 'done'


def test_mark_csv_only_rows(server):
    """CSV にしかない動画を「残す」とした行に、書き出しで印が付く。"""
    c, tree = server
    S = fixture.SEASON
    items, p = ids(c)
    assert p['csv']['mark'] == {'col': 'Note', 'text': 'csvのみ', 'cols': ['Note', 'Remarks']}
    k = items[('BSN0001', 'IMG_0010')][0]
    st, d = c.get('/api/item?season=%s&id=%d' % (S, k))
    assert st == 200 and not any(s.get('files') for s in d['sources'] if s['type'] == 'folder')
    c.post('/api/decide', {'season': S, 'ids': [k], 'decision': 'keep'})
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv_counts'})
    assert (r['mark'], r['mark_rows']) == (1, 1) and r['mark_info']['col'] == 'Note'
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv', 'options': {'mark': False}})
    job = c.wait_job()
    assert job['state'] == 'done' and job['result']['marked'] == 0
    assert 'csvのみ' not in open(job['result']['path'], encoding='utf-8-sig', newline='').read()
    time.sleep(1.1)                                    # 書き出しのファイル名は秒単位
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv', 'options': {}})
    job = c.wait_job()
    assert job['state'] == 'done' and (job['result']['marked'], job['result']['mark_col']) == (1, 'Note')
    assert 'empty,"line one\nline two; csvのみ"\r\n' in open(job['result']['path'], encoding='utf-8-sig', newline='').read()
    st, r = c.post('/api/export', {'season': S, 'kind': 'plan'})
    assert r['csv']['mark'] == 1
    c.post('/api/decide', {'season': S, 'ids': [k], 'decision': ''})


def test_export_all_seasons(server):
    """走査済みの全 Season をまとめて書き出す。"""
    c, tree = server
    S = fixture.SEASON
    st, r = c.post('/api/export', {'season': S, 'kind': 'all_counts'})
    assert st == 200 and [x['season'] for x in r['seasons']] == [S] and r['skipped'] == []
    assert r['totals']['videos'] == r['seasons'][0]['videos'] > 0 and r['totals']['mismatch'] > 0
    st, r = c.post('/api/export', {'season': S, 'kind': 'all', 'options': {'scope': 'mismatch'}})
    assert st == 200
    job = c.wait_job()
    assert job['state'] == 'done' and job['kind'] == 'export_all'
    res = job['result']
    assert res['seasons'] == 1 and os.path.isfile(res['path']) and os.path.isfile(res['summary_path'])
    lines = open(res['path'], encoding='utf-8-sig', newline='').read().split('\r\n')
    assert lines[0].startswith('Season,Station,File,HDD_file,') and lines[0].endswith(',DecidedAt,ScannedAt')
    assert res['rows'] == len([ln for ln in lines[1:] if ln]) >= r_mismatch(c, S)


def r_mismatch(c, season):
    st, p = c.get('/api/items?season=' + season)
    return sum(1 for a in p['items'] if a[4] & 0x4f)


def test_csv_add_needs_confirmation_and_appends_rows(server):
    """元の CSV への行の追加は、確認を付けた要求だけを受け付ける。"""
    c, tree = server
    S = fixture.SEASON
    c.post('/api/scan', {'season': S})
    assert c.wait_job()['state'] == 'done'
    items, p = ids(c)
    i14 = items[('BSN0001', 'IMG_0014')][0]           # HDD と NAS にあって、CSV にない
    assert items[('BSN0001', 'IMG_0014')][3] == 3
    st, r = c.post('/api/decide', {'season': S, 'ids': [i14], 'decision': 'keep'})
    assert st == 200
    st, cnt = c.post('/api/export', {'season': S, 'kind': 'csv_add_counts'})
    assert st == 200 and [b['name'] for b in cnt['basis']] == ['NAS'] and cnt['target'] >= 1 and cnt['path'] == tree['csv']
    before = open(tree['csv'], 'rb').read()
    for body in ({'season': S, 'kind': 'csv_add'}, {'season': S, 'kind': 'csv_add', 'confirm': 'yes'}):
        st, r = c.post('/api/export', body)
        assert st == 400 and open(tree['csv'], 'rb').read() == before
    st, r = c.post('/api/export', {'season': S, 'kind': 'csv_add', 'confirm': True})
    assert st == 200 and r['job']['kind'] == 'csv_add'
    job = c.wait_job()
    assert job['state'] == 'done', job
    res = job['result']
    assert res['added'] == cnt['target'] and res['verified'] == res['added'] and res['backup_new']
    after = open(tree['csv'], 'rb').read()
    assert after.startswith(before) and len(after) == res['new_size']
    tail = after[len(before):].decode('utf-8')
    assert tail.count('\r\n') == res['added'] and '%s,BSN0001,IMG_0014.AVI,2026/01/05 06:07:08,' % S in tail
    assert open(res['backup'], 'rb').read() == before
    items, p = ids(c)
    assert items[('BSN0001', 'IMG_0014')][3] == 7 and items[('BSN0001', 'IMG_0014')][0] == i14
    st, cnt = c.post('/api/export', {'season': S, 'kind': 'csv_add_counts'})
    assert cnt['target'] == 0 and not cnt['changed']


def test_sync_needs_confirmation_and_can_be_cancelled(server, tmp_path_factory):
    """同期（動画のコピーと移動、CSV の更新）は、確認を付けた要求だけを受け付ける。"""
    c, tree = server
    S = fixture.SEASON
    bk = str(tmp_path_factory.mktemp('backup_hdd'))
    st, cfg = c.get('/api/state')
    conf = cfg['config']
    assert conf['settings']['backup_folder'] == 'DeleteBackup' and conf['settings']['dt_source'] == 'embedded_mtime'
    conf['settings']['backup_volume'] = bk
    c.post('/api/config', conf)
    c.post('/api/scan', {'season': S})
    assert c.wait_job()['state'] == 'done'
    items, p = ids(c)
    # 一覧の各行に、Species、DeleteFlag、DateTimeCorrected と、その値の区分（新しく入る値か）、
    # 正とするファイルに選んだ保存場所（選んでいなければ -1）が付く
    assert len(items[('BSN0001', 'IMG_0001')]) == 13 and items[('BSN0001', 'IMG_0001')][12] == -1
    assert not p['csv']['has_dtc'] and items[('BSN0001', 'IMG_0001')][10] == ''
    assert p['csv']['has_species'] and not p['csv']['has_delflag'] and p['sources'][0]['paths'] == [tree['hdd']]
    i7, i8 = items[('BSN0001', 'IMG_0007')][0], items[('BSN0001', 'IMG_0008')][0]
    for i in [x[0] for x in items.values() if x[5]]:
        c.post('/api/decide', {'season': S, 'ids': [i], 'decision': ''})
    c.post('/api/decide', {'season': S, 'ids': [i7], 'decision': 'keep'})          # HDD にだけある
    c.post('/api/decide', {'season': S, 'ids': [i8], 'decision': 'delete'})        # NAS にだけあり、CSV にない
    st, cnt = c.post('/api/export', {'season': S, 'kind': 'sync_counts'})
    assert st == 200 and cnt['blocks'] == [] and cnt['backup'] == os.path.join(bk, 'DeleteBackup')
    # 保存場所の列: 設定の列名（はじめは保存場所の名前）と、ドライブの名前が届く。CSV のほかの列の名前は保存できない
    assert [(x['name'], x['col'], x['exists']) for x in cnt['places']['cols']] == [('HDD', 'HDD', False), ('NAS', 'NAS', False)]
    assert cnt['places']['absent'] == 'NA' and all(x['labels'] or x['note'] for x in cnt['places']['cols'])
    bad = json.loads(json.dumps(conf))
    bad['sources'][0]['col'] = 'File'
    st, r = c.post('/api/config', bad)
    assert st == 400 and 'File' in r['error'] and c.get('/api/state')[1]['config']['sources'][0]['col'] == 'HDD'
    assert cnt['summary']['copy'] == {'NAS': [1, os.path.getsize(os.path.join(tree['hdd'], S, 'BSN0001', 'IMG_0007.AVI'))]}
    assert cnt['summary']['move']['NAS'][0] == 1 and not cnt['csv']['has_delflag']
    src8 = os.path.join(tree['nas'], S, 'BSN0001', 'IMG_0008.MP4')
    data8 = open(src8, 'rb').read()
    st, r = c.post('/api/cancel', {})
    assert st == 409                                             # 実行中の処理がない
    for body in ({'season': S, 'kind': 'sync'}, {'season': S, 'kind': 'sync', 'confirm': 1}):
        st, r = c.post('/api/export', body)
        assert st == 400 and os.path.isfile(src8) and not os.path.exists(os.path.join(bk, 'DeleteBackup'))
    st, r = c.post('/api/export', {'season': S, 'kind': 'sync', 'confirm': True, 'options': {}})
    assert st == 200 and r['job']['kind'] == 'sync' and r['job']['cancel'] is False
    job = c.wait_job()
    assert job['state'] == 'done', job
    res = job['result']
    assert (res['copied'], res['moved'], res['failed'], res['skipped']) == (1, 1, 0, 0) and res['remaining'] == {'ops': 0, 'skips': 0}
    assert open(os.path.join(tree['nas'], S, 'BSN0001', 'IMG_0007.AVI'), 'rb').read() == \
        open(os.path.join(tree['hdd'], S, 'BSN0001', 'IMG_0007.AVI'), 'rb').read()
    assert not os.path.exists(src8) and open(os.path.join(bk, 'DeleteBackup', S, 'BSN0001', 'IMG_0008.MP4'), 'rb').read() == data8
    assert res['csv']['added'] == cnt['csv']['add_keep'] + cnt['csv']['add_delete'] and res['csv']['no_delflag'] == 1
    assert os.path.isfile(res['report'])
    # 保存場所の列は、ドライブの名前を読めた保存場所の分だけ書く（読めなければ、理由を付けて飛ばす）
    pr = res['places']
    assert pr['error'] == '' and sorted(pr['columns'] + [x['col'] for x in pr['skipped']]) == ['HDD', 'NAS']
    head = open(tree['csv'], encoding='utf-8-sig', newline='').readline().rstrip('\r\n').split(',')
    assert head[len(head) - len(pr['columns']):] == pr['columns'] or not pr['columns']
    items, p = ids(c)
    assert items[('BSN0001', 'IMG_0007')][4] & 1 == 0            # 欠けが解消した
    assert items[('BSN0001', 'IMG_0008')][3] == 4                # 動画はなくなり、CSV の行だけが残る
