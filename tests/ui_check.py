# -*- coding: utf-8 -*-
"""画面の動作確認（Playwright が必要）。python tests/ui_check.py [出力フォルダ]

試験用の保存場所を作ってサーバーを起動し、ブラウザで一通りの操作を行う。
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import fixture  # noqa: E402
import test_notes  # noqa: E402
import test_sync  # noqa: E402
import tm_core  # noqa: E402
from test_http import Client, free_port  # noqa: E402


def extend(tree, stations=40, per=30):
    """一覧のスクロールを試すため、ダミーの動画を足す。"""
    rnd = random.Random(1)
    lines = []
    for s in range(10, 10 + stations):
        st = 'BSN%04d' % s
        for i in range(1, per + 1):
            name = 'IMG_%04d.AVI' % i
            r = rnd.random()
            in_h = r > 0.04
            in_n = r < 0.93
            in_c = rnd.random() > 0.05
            if in_h:
                fixture.put(os.path.join(tree['hdd'], tree['season'], st, name), b'a' * 2000)
            if in_n:
                fixture.put(os.path.join(tree['nas'], tree['season'], st, name), b'a' * 2000)
            if in_c:
                lines.append('%s,%s,%s,2026/01/08 10:00:%02d,deer,' % (tree['season'], st, name, i))
    with open(tree['csv'], 'a', encoding='utf-8', newline='') as f:
        f.write('\r\n'.join(lines) + '\r\n')


def add_split_season(tree):
    """HDD では N250102_P01 と N250102_P02 に分かれ、NAS では N250102 にまとまっている Season を足す。"""
    H = lambda d, st, name: os.path.join(tree['hdd'], d, st, name)        # noqa: E731
    N = lambda st, name: os.path.join(tree['nas'], 'N250102', st, name)   # noqa: E731
    a = open(tree['avi'], 'rb').read()                                    # 再生できる AVI
    other = os.path.join(os.path.dirname(tree['avi']), '_short.avi')
    fixture.synth_avi(other, [fixture.strip_dht(f) for f in tree['frames'][:10]])
    b = open(other, 'rb').read()
    fixture.put(H('N250102_P01', 'BSN0001', 'IMG_0001.AVI'), a)
    fixture.put(H('N250102_P01', 'BSN0001', 'IMG_0002.AVI'), a)
    fixture.put(H('N250102_P02', 'BSN0001', 'IMG_0001.AVI'), b)           # 同じ Station の同じ名前（中身が違う）
    fixture.put(H('N250102_P02', 'BSN0003', 'IMG_0001.AVI'), a)
    fixture.put(H('N250102_P02', 'BSN0004', 'IMG_0001.AVI'), a)           # HDD にしかない
    for st, name in (('BSN0001', 'IMG_0001.AVI'), ('BSN0001', 'IMG_0002.AVI'), ('BSN0003', 'IMG_0001.AVI')):
        fixture.put(N(st, name), a)
    fixture.put(N('BSN0003', 'IMG_0002.AVI'), a)                          # NAS にしかなく、CSV にもない
    lines = ['N250102,%s,%s,2025/01/05 06:07:08,deer,' % x for x in
             (('BSN0001', 'IMG_0001.AVI'), ('BSN0001', 'IMG_0002.AVI'), ('BSN0003', 'IMG_0001.AVI'))]
    with open(tree['csv'], 'a', encoding='utf-8', newline='') as f:
        f.write('\r\n'.join(lines) + '\r\n')


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), 'tm_ui')
    os.makedirs(out, exist_ok=True)
    base = tempfile.mkdtemp(prefix='tm_ui_')
    tree = fixture.build(os.path.join(base, 'tree'))
    extend(tree)
    add_split_season(tree)
    # 同期の確認用: 2 台に分かれた NAS、退避先の HDD、DeleteFlag 列のある CSV
    sy = test_sync.build(os.path.join(base, 'sync'))
    port = free_port()
    env = dict(os.environ, TRAPMATCH_NO_OPEN='1', PYTHONIOENCODING='utf-8', TRAPMATCH_VOLUMES=test_sync.volumes(sy))
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'app.py'), '--port', str(port),
                             '--data-dir', os.path.join(base, 'data'), '--no-browser', '--allow-quit'], env=env)
    c = Client(port)
    for _ in range(100):
        try:
            c.get('/api/ping')
            break
        except OSError:
            time.sleep(0.05)
    url = 'http://127.0.0.1:%d/' % port
    problems = []
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={'width': 1500, 'height': 900})
            logs = []
            page.on('console', lambda m: logs.append('%s: %s' % (m.type, m.text)) if m.type in ('error', 'warning') else None)
            page.on('pageerror', lambda e: logs.append('pageerror: %s' % e))
            page.on('response', lambda r: logs.append('http %d: %s %s' % (r.status, r.request.method, r.url)) if r.status >= 400 else None)

            def check(cond, label):
                print(('ok   ' if cond else 'FAIL ') + label)
                if not cond:
                    problems.append(label)

            # 1. はじめての起動: 設定の窓が開く
            page.goto(url)
            page.wait_for_selector('#modalBox h2')
            check('保存場所と設定' in page.inner_text('#modalBox h2'), '初回は設定の窓が開く')
            rows = page.query_selector_all('#modalBox tr[data-i]')
            names = [page.input_value('#modalBox tr[data-i="%d"] [data-k="name"]' % i) for i in range(len(rows))]
            check(names == ['HDD', 'NAS', 'CSV'], 'はじめから HDD、NAS、CSV が登録されている（%s）' % names)
            nas_default = page.input_value('#modalBox tr[data-i="1"] [data-k="path"]').split('\n')
            check(len(nas_default) == 2 and 'PRM_N' in nas_default[0] and 'BOSO' in nas_default[1],
                  'NAS には、2 台のサーバーの場所がはじめから入っている（%s）' % nas_default)
            check(all(page.is_checked('#modalBox tr[data-i="%d"] [data-k="enabled"]' % i) for i in range(3))
                  and page.inner_text('#modalBox table.grid th') == '対象', '保存場所ごとに「対象」のチェックがあり、はじめはすべて対象')
            check(page.input_value('#setBkVol') == 'T03H05' and page.input_value('#setBkDir') == 'DeleteBackup',
                  '退避先の既定は、HDD「T03H05」の DeleteBackup')
            # フォルダを選ぶ窓
            page.click('#modalBox tr[data-i="0"] [data-act="browse"]')
            page.wait_for_selector('#brPath')
            page.fill('#brPath', tree['hdd'])
            page.press('#brPath', 'Enter')
            page.wait_for_function("document.querySelector('#brPath') && document.querySelector('#brPath').value.endsWith('PRM_N')")
            page.screenshot(path=os.path.join(out, '01_browse.png'))
            page.click('#modalBox button.primary[data-act="pick"]')
            page.wait_for_selector('#modalBox tr[data-i="0"]')
            check(page.input_value('#modalBox tr[data-i="0"] [data-k="path"]') == tree['hdd'], 'フォルダを選ぶと場所が入る')
            page.fill('#modalBox tr[data-i="1"] [data-k="path"]', tree['nas'])
            page.click('#modalBox tr[data-i="2"] [data-act="browse"]')
            page.wait_for_selector('#brPath')
            page.fill('#brPath', os.path.dirname(tree['csv']))
            page.press('#brPath', 'Enter')
            page.wait_for_selector('.blist button.file')
            page.click('.blist button.file')
            page.wait_for_selector('#modalBox tr[data-i="2"]')
            check(page.input_value('#modalBox tr[data-i="2"] [data-k="path"]') == tree['csv'], 'CSV を選ぶと場所が入る')
            page.fill('#setExts', 'avi, mp4, mov, webm')
            page.screenshot(path=os.path.join(out, '02_settings.png'))
            page.click('#modalBox [data-act="save"]')
            page.wait_for_selector('#modal', state='hidden')
            st, s = c.get('/api/state')
            check([x['name'] for x in s['config']['sources']] == ['HDD', 'NAS', 'CSV'], '設定が保存される')

            # 2. 走査
            page.fill('#season', tree['season'])
            page.click('#btnScan')
            page.wait_for_selector('.row', timeout=20000)
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(out, '03_main.png'))
            n_all = page.evaluate('TM.S.rows.length')
            n_view = page.evaluate('TM.S.nreal')
            check(n_all == 19 + 40 * 30 - page.evaluate("TM.S.rows.length") + n_all, '走査後に一覧が出る（%d 本）' % n_all)
            check(page.is_checked('#fMismatch'), '走査の直後は「不一致のみ」')
            needs = page.evaluate('TM.S.rows.filter(r => r.flags & 15).length')
            check(n_view == needs and 0 < n_view < n_all, '不一致のみが表示される（%d / %d）' % (n_view, n_all))
            check(page.evaluate("document.querySelectorAll('#rows .row').length") < 80, '一覧は見える分だけ描画する')

            # 2a. 前後の動画（一つ前、一つ後）
            ctx_of = ("TM.S.rows.filter(r => TM.S.ctx.has(r.id) && TM.S.data.stations[r.st] === 'BSN0001')"
                      ".map(r => r.stem + ':' + TM.S.ctx.get(r.id))")
            check(page.is_checked('#fContext'), '「前後の動画も表示」は既定で入っている')
            got = page.evaluate(ctx_of)
            check(got == ['IMG_0006:1', 'IMG_0013:3', 'IMG_0015:2'],
                  '連続する不一致の一つ前と一つ後だけが足される（%s）' % got)
            n_ctx = page.evaluate('TM.S.ctx.size')
            check(page.evaluate('TM.S.view.length') == n_view + n_ctx and n_ctx > 0, '前後の動画は本数に数えない（＋%d 本）' % n_ctx)
            check('＋前後の動画 %d 本' % n_ctx in page.inner_text('#viewCount'), '一覧の上に、足した前後の動画の本数が出る')
            first = page.evaluate("TM.S.rows[TM.S.view[TM.S.cur]].stem + ':' + (TM.S.ctx.has(TM.S.rows[TM.S.view[TM.S.cur]].id) ? 'ctx' : 'real')")
            check(first.endswith(':real'), '最初に選ばれるのは前後の動画ではない（%s）' % first)
            page.click('#stationList .st >> text=BSN0001')
            page.wait_for_timeout(200)
            labels = page.evaluate("Array.from(document.querySelectorAll('#rows .row.ctx')).map(e => e.querySelector('.fn').textContent + ':' + Array.from(e.querySelectorAll('.tag.ctx')).map(t => t.textContent).join('+'))")
            check(labels == ['IMG_0006:一つ前', 'IMG_0013:一つ後+一つ前', 'IMG_0015:一つ後'], '状態の欄に「一つ前」「一つ後」と出る（%s）' % labels)
            page.screenshot(path=os.path.join(out, '03a_context.png'))
            # 前後の動画は再生できるが、判断は変えられない
            page.click('.row.ctx >> text=IMG_0006')
            page.wait_for_function("TM.S.detail && TM.S.detail.stem === 'IMG_0006' && !document.getElementById('detail').classList.contains('stale')")
            page.wait_for_timeout(600)
            check(page.evaluate("!document.getElementById('ctxNote').hidden") and '一つ前にある動画' in page.inner_text('#ctxNote'),
                  '前後の動画を選ぶと、確認用であることが出る')
            check(page.evaluate("Array.from(document.querySelectorAll('#detail .decide button')).every(b => b.disabled) && document.getElementById('memo').disabled"),
                  '前後の動画では、判断のボタンとメモが押せない')
            check(page.evaluate("!!TM.S.detail.sources.find(x => x.type === 'folder' && x.files.length)") and
                  page.evaluate("!document.getElementById('cv').hidden || !document.getElementById('vid').hidden"),
                  '前後の動画も再生の画面に出る')
            page.keyboard.press('k')
            page.wait_for_timeout(400)
            check(page.evaluate("TM.S.rows.filter(r => r.dec).length") == 0 and
                  not [a for a in c.get('/api/items?season=N260101')[1]['items'] if a[5]], '前後の動画には、キーでも判断が付かない')
            page.screenshot(path=os.path.join(out, '03b_context_locked.png'))
            # まとめての判断は、前後の動画を除いた本数になる。1 つの Station の動画に付けるときは、確認を出さない
            n_st = page.evaluate('TM.S.nreal')
            one = page.evaluate("new Set(TM.S.view.map(i => TM.S.rows[i]).filter(r => !TM.S.ctx.has(r.id)).map(r => r.st)).size")
            page.click('#toolbar [data-bulk="e"]')
            page.wait_for_function("TM.S.rows.some(r => r.dec === 'e') && !TM.S.deciding && !document.getElementById('toast').hidden")
            got = page.evaluate("[TM.S.rows.filter(r => r.dec === 'e').length, TM.S.rows.filter(r => r.dec && TM.S.ctx.has(r.id)).length, document.getElementById('modal').hidden]")
            msg = page.inner_text('#toast')
            check(one == 1 and got == [n_st, 0, True] and n_st == 7 and '%d 本を「例外として残す」にしました' % n_st in msg and '元に戻す' in msg,
                  '1 つの Station の動画には、確認を出さずにまとめて判断を付ける。前後の動画は除く（%s、%s）' % (got, msg))
            check(len([a for a in c.get('/api/items?season=N260101')[1]['items'] if a[5] == 'e']) == n_st, 'まとめて付けた判断が保存される')
            page.screenshot(path=os.path.join(out, '03c_bulk_one_station.png'))
            page.click('#btnUndo')
            page.wait_for_function("!TM.S.rows.some(r => r.dec)")
            check(not [a for a in c.get('/api/items?season=N260101')[1]['items'] if a[5]], '「元に戻す」で、まとめて付けた判断を戻せる')
            # 動画を選び直すと、判断できる状態に戻る
            page.click('.row >> text=IMG_0007')
            page.wait_for_function("TM.S.detail && TM.S.detail.stem === 'IMG_0007' && !document.getElementById('detail').classList.contains('stale')")
            check(page.evaluate("document.getElementById('ctxNote').hidden && Array.from(document.querySelectorAll('#detail .decide button')).every(b => !b.disabled)"),
                  '不一致の動画では、判断のボタンが押せる')
            # 検索した動画の前後も出る
            page.fill('#fSearch', 'IMG_0010')
            page.wait_for_timeout(300)
            got = page.evaluate(ctx_of)
            check(got == ['IMG_0009:1', 'IMG_0011:2'], '検索で絞っても前後の動画が出る（%s）' % got)
            page.fill('#fSearch', '')
            page.wait_for_timeout(300)
            page.click('#stationList .st >> text=すべての Station')
            # 以降の確認は、前後の動画を出さない状態で行う
            page.click('#fContext')
            page.wait_for_timeout(200)
            check(page.evaluate('TM.S.ctx.size') == 0 and page.evaluate('TM.S.view.length') == n_view,
                  '「前後の動画も表示」を外すと、絞り込んだ動画だけになる')
            check(page.evaluate("localStorage.getItem('tm.ctx')") == '0', '「前後の動画も表示」の設定を覚える')

            # 3. 絞り込み
            t0 = time.time()
            page.click('#pairs .chip >> nth=0')
            page.wait_for_timeout(50)
            pair = page.evaluate('TM.S.view.length')
            exp = page.evaluate("TM.S.rows.filter(r => (!r.cells[0] !== !r.cells[1]) || (r.cells[0] && r.cells[1] && r.cells[0][0].toLowerCase() === r.cells[1][0].toLowerCase() && r.cells[0][1] !== r.cells[1][1])).length")
            check(pair == exp and pair > 0, '「HDD と NAS」の組で絞れる（%d 本）' % pair)
            page.screenshot(path=os.path.join(out, '04_pair.png'))
            page.click('#pairs .chip >> nth=0')
            ms = page.evaluate("(() => { const t = performance.now(); for (let i = 0; i < 20; i++) { TM.S.filt.mismatch = !TM.S.filt.mismatch; document.getElementById('fMismatch').click(); } return (performance.now() - t) / 20; })()")
            check(ms < 200, '絞り込みの切り替えが速い（1 回 %.1f ms）' % ms)
            if not page.is_checked('#fMismatch'):
                page.click('#fMismatch')
            page.fill('#fSearch', 'IMG_0011')
            page.wait_for_timeout(250)
            check(page.evaluate('TM.S.view.length') >= 1, 'ファイル名で検索できる')
            page.fill('#fSearch', '')
            page.wait_for_timeout(250)

            # 4. AVI の再生（コマ表示）と判断
            page.click('#stationList .st >> text=BSN0001')
            page.wait_for_timeout(200)
            page.click('.row >> text=IMG_0007')
            page.wait_for_selector('#cv:not([hidden])', timeout=5000)
            page.wait_for_timeout(900)
            pos = page.evaluate('TM.MJ.shown')
            lit = page.evaluate("(() => { const cv = document.getElementById('cv'); const d = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data; let s = 0; for (let i = 0; i < d.length; i += 97) s += d[i]; return s; })()")
            check(pos > 3 and lit > 0, 'AVI がアプリ内で再生される（%d コマ目まで進んだ）' % pos)
            page.screenshot(path=os.path.join(out, '05_play_avi.png'))
            page.keyboard.press('Space')
            page.wait_for_timeout(150)
            a = page.evaluate('TM.MJ.playing')
            check(a is False, 'スペースで停止する')
            page.keyboard.press('k')
            page.wait_for_timeout(400)
            st, items = c.get('/api/items?season=' + tree['season'])
            dec = {(items['stations'][x[1]], x[2]): x[5] for x in items['items']}
            check(dec[('BSN0001', 'IMG_0007')] == 'k', 'K で「残す」が保存される')
            cur = page.evaluate("TM.S.rows[TM.S.view[TM.S.cur]].stem")
            check(cur == 'IMG_0008', '判断のあと次の未判断へ進む（%s）' % cur)
            page.wait_for_selector('#vid:not([hidden])', timeout=5000)
            page.keyboard.press('d')
            page.wait_for_timeout(300)
            page.click('#btnUndo')
            page.wait_for_timeout(300)
            st, items = c.get('/api/items?season=' + tree['season'])
            dec = {(items['stations'][x[1]], x[2]): x[5] for x in items['items']}
            check(dec[('BSN0001', 'IMG_0008')] == '', '「元に戻す」で判断が戻る')
            # メモ
            page.fill('#memo', '空撃ち。削除でよい')
            page.wait_for_timeout(800)
            st, items = c.get('/api/items?season=' + tree['season'])
            memos = [x[6] for x in items['items'] if x[6]]
            check(memos == ['空撃ち。削除でよい'], 'メモが保存される')

            # 5. <video> の再生（webm）
            page.click('#btnClear')
            page.wait_for_timeout(200)
            page.fill('#fSearch', 'IMG_0015')
            page.wait_for_timeout(300)
            page.click('.row >> text=IMG_0015')
            page.wait_for_selector('#vid:not([hidden])', timeout=5000)
            page.wait_for_function("document.getElementById('vid').readyState >= 2 && document.getElementById('vid').currentTime > 0.2", timeout=8000)
            check(True, '<video> で再生される（webm）')
            page.keyboard.press('2')
            check(page.evaluate("document.getElementById('vid').playbackRate") == 2, '2 キーで 2 倍速になる')
            page.keyboard.press('1')
            page.screenshot(path=os.path.join(out, '06_play_video.png'))
            page.fill('#fSearch', '')
            page.wait_for_timeout(250)

            # 6. CSV のみの行、重複の行
            page.click('#fMismatch')
            page.click('#states .chip[data-state="2"]')
            page.wait_for_timeout(300)
            check(page.evaluate('TM.S.view.length') == 1, '「CSV のみ」で絞れる')
            names = page.evaluate("[...document.querySelectorAll('#states .chip')].map(b => b.firstChild.textContent)")
            check(names[1:3] == ['CSV のみ（未削除）', 'CSV のみ（削除済み）'] and 'DeleteFlag が TRUE でない' in page.get_attribute('#states .chip[data-state="2"]', 'title'),
                  'CSV にだけある動画の 2 つの状態が、並んで「CSV のみ（未削除）」「CSV のみ（削除済み）」と出る（%s）' % names[1:3])
            page.wait_for_function("document.getElementById('stageMsg').textContent.includes('どのフォルダにもありません')")
            # CSV にしかない動画を「残す」とすると、書き出しで印が付く
            page.wait_for_function("document.getElementById('detail').textContent.includes('CSV にしかない動画')")
            check('Note 列に「csvのみ」と書きます' in page.inner_text('#detail'), 'CSV にしかない動画に、付く印の説明が出る')
            check('DeleteFlag 列がないので、「削除する」と判断しても行は変わりません' in page.inner_text('#detail'),
                  'DeleteFlag 列がない CSV では、「削除する」と判断しても行が変わらないことを知らせる')
            page.keyboard.press('k')
            page.wait_for_timeout(500)
            pl = c.get('/api/items?season=N260101')[1]
            dec10 = [a[5] for a in pl['items'] if a[2] == 'IMG_0010' and pl['stations'][a[1]] == 'BSN0001']
            check(dec10 == ['k'], 'CSV にしかない動画を「残す」にできる（%s）' % dec10)
            page.screenshot(path=os.path.join(out, '06a_csv_only.png'))
            page.click('#states .chip[data-state="2"]')
            page.click('#states .chip >> text=場所内の重複')
            page.wait_for_timeout(400)
            check(page.locator('#detail input[name="pick"]').count() == 3, '重複では「これを正とする」を選べる')
            page.screenshot(path=os.path.join(out, '07_dup.png'))
            page.click('#states .chip >> text=場所内の重複')
            page.click('#fMismatch')

            # 7. CSV に足す行の入力
            page.fill('#fSearch', 'IMG_0014')
            page.wait_for_timeout(300)
            page.wait_for_selector('#addrow input')
            # 既定では、動画を開かずに、ファイルの更新日時を使う（この動画には 2026/01/05 06:07:08 が埋め込んである）
            ph = page.get_attribute('#addrow input[data-col="DateTime"]', 'placeholder')
            hint = page.inner_text('#detail')
            check(ph != '2026/01/05 06:07:08' and ph.startswith('20') and '空欄の DateTime には、ファイルの更新日時から %s が入ります。' % ph in hint,
                  'CSV に足す行の DateTime には、既定でファイルの更新日時が出る（%s）' % ph)
            # 取得元は「書き出しと実行」の窓で変えられる。埋め込みの撮影日時を読むようにすると、その日時が出る
            def set_dt_source(value):
                page.click('#btnExport')
                page.wait_for_selector('#exDtSrc')
                before = page.input_value('#exDtSrc')
                page.select_option('#exDtSrc', value)
                page.wait_for_function("TM.S.cfg.settings.dt_source === '%s'" % value)
                text = page.inner_text('#exDtSrcHint')
                page.keyboard.press('Escape')
                page.wait_for_selector('#modal', state='hidden')
                return before, text
            before, text = set_dt_source('embedded_mtime')
            check(before == 'mtime' and '動画を 1 本ずつ開いて読む' in text, '書き出しの窓で、DateTime の取得元を選べる（はじめは、ファイルの更新日時）')
            page.wait_for_function("document.querySelector('#addrow input[data-col=\"DateTime\"]').placeholder === '2026/01/05 06:07:08'")
            ph = page.get_attribute('#addrow input[data-col="DateTime"]', 'placeholder')
            check(ph == '2026/01/05 06:07:08' and '埋め込まれた撮影日時から' in page.inner_text('#detail'),
                  '埋め込みの撮影日時を読む設定にすると、CSV に足す行の DateTime に埋め込みの日時が出る（%s）' % ph)
            ph = page.get_attribute('#addrow input[data-col="Species"]', 'placeholder')
            check(ph == 'Add', 'CSV に足す行の Species に、既定値が薄い字で出る（%s）' % ph)
            # 既定値を設定で変える
            page.click('#btnSettings')
            page.wait_for_selector('#setAddDefs')
            check('Species=Add' in page.input_value('#setAddDefs').split('\n'), '設定の窓に、追加する行の既定値が出る')
            check(page.input_value('#setMarkText') == 'csvのみ' and page.input_value('#setMarkCols') == 'Note, Remarks',
                  '設定の窓に、CSV にしかない動画の印と書く列が出る')
            page.fill('#setAddDefs', 'Species=New\nNote＝from {Season}\nこの行は形が違う')
            page.click('#modalBox [data-act="save"]')
            page.wait_for_timeout(400)
            check(page.locator('#setAddDefs').count() == 1, '「列名=値」の形でない行があると、保存せずに知らせる')
            page.fill('#setAddDefs', 'Species=New\nNote＝from {Season}\nRemarks=')
            page.screenshot(path=os.path.join(out, '08a_settings_defaults.png'))
            page.click('#modalBox [data-act="save"]')
            page.wait_for_selector('#setAddDefs', state='detached')
            saved_defs = c.get('/api/state')[1]['config']['settings']['add_defaults']
            check(saved_defs == {'Species': 'New', 'Note': 'from {Season}'}, '既定値の変更が保存される（%s）' % saved_defs)
            page.wait_for_timeout(500)
            page.fill('#fSearch', 'IMG_0014')
            page.wait_for_timeout(300)
            page.wait_for_selector('#addrow input')
            ph2 = [page.get_attribute('#addrow input[data-col="%s"]' % col, 'placeholder') for col in ('Species', 'Note')]
            check(ph2 == ['New', 'from N260101'], '変えた既定値が、CSV に足す行に出る（%s）' % ph2)
            check('既定値' in page.inner_text('#detail'), 'CSV に足す行に、既定値の説明が出る')
            page.fill('#addrow input[data-col="Species"]', 'deer')
            page.wait_for_timeout(700)
            page.screenshot(path=os.path.join(out, '08_addrow.png'))
            page.fill('#fSearch', '')
            page.wait_for_timeout(250)

            # 8. 一括判断
            page.click('#patterns .pat >> text=CSV になし')
            page.wait_for_timeout(200)
            nv = page.evaluate('TM.S.view.length')
            page.click('#toolbar [data-bulk="k"]')
            page.wait_for_selector('#modalBox [data-x="1"]')
            msg = page.inner_text('#modalBox')
            check('表示中の %d 本すべて（' % nv in msg and 'Station）を「残す」にします' in msg,
                  'いくつもの Station にまたがるときは、まとめての判断の前に確かめる（%s）' % msg.split('\n')[0])
            page.screenshot(path=os.path.join(out, '09_bulk_confirm.png'))
            page.click('#modalBox [data-x="1"]')
            page.wait_for_timeout(500)
            st, items = c.get('/api/items?season=' + tree['season'])
            kept = sum(1 for x in items['items'] if x[5] == 'k')
            check(kept >= nv, '表示中の動画をまとめて「残す」にできる（%d 本）' % nv)
            page.click('#patterns .pat >> text=CSV になし')

            # 9. 複数選択（Shift）
            page.click('.row >> nth=1')
            page.click('.row >> nth=4', modifiers=['Shift'])
            check(page.evaluate('TM.S.sel.size') == 4, 'Shift で範囲を選べる')
            check('選択した 4 本' in page.inner_text('#bulkLabel'), '選択中は選択した動画が一括判断の対象になる')
            page.click('.row >> nth=0')

            # 9b. 誤操作を防ぐ仕組み
            ready = "TM.S.detail && !document.getElementById('detail').classList.contains('stale') && TM.S.detail.id === TM.S.rows[TM.S.view[TM.S.cur]].id"
            count_dec = "TM.S.rows.filter(r => r.dec).length"
            page.click('#fUndecided')
            page.wait_for_timeout(300)
            page.keyboard.press('Space')
            check(page.is_checked('#fUndecided'), 'チェックを入れた直後のスペースで、チェックが外れない')
            page.wait_for_function(ready)
            n0 = page.evaluate(count_dec)
            page.keyboard.down('k')
            for _ in range(6):
                page.keyboard.down('k')          # 押しっぱなし（キーの自動繰り返し）
            page.keyboard.up('k')
            page.wait_for_timeout(700)
            check(page.evaluate(count_dec) == n0 + 1, 'K を押しっぱなしにしても、判断が付くのは 1 本だけ')
            page.wait_for_function(ready)
            page.keyboard.press('ArrowDown')
            page.keyboard.press('d')             # 右側がまだ前の動画のうちに押す
            page.wait_for_function(ready)
            check(page.evaluate("TM.S.rows[TM.S.view[TM.S.cur]].dec") == '' and page.evaluate(count_dec) == n0 + 1,
                  '動画の表示が切り替わる前の判断は受け付けない')
            page.keyboard.press('d')
            page.wait_for_timeout(400)
            check(page.evaluate(count_dec) == n0 + 2, '表示が切り替わったあとの判断は付く')
            page.click('#btnUndo')
            page.wait_for_timeout(300)
            page.click('#fUndecided')
            page.click('#states .chip >> text=場所内の重複')
            page.wait_for_selector('#detail input[name="pick"]')
            page.wait_for_function(ready)
            page.click('#detail input[name="pick"] >> nth=0')
            page.wait_for_timeout(200)
            page.keyboard.press('ArrowDown')
            page.wait_for_timeout(400)
            st, d12 = c.get('/api/item?season=%s&id=%d' % (tree['season'], page.evaluate('TM.S.detail.id')))
            check(d12['pick'].endswith(':IMG_0012.AVI'), '「これを正とする」を選んだあとの矢印キーで、選択が変わらない（%s）' % d12['pick'])
            page.click('#states .chip >> text=場所内の重複')
            page.click('#fMismatch')
            page.wait_for_timeout(200)
            page.click('.row >> nth=0')
            page.click('.row >> nth=2', modifiers=['Control'])
            page.click('.row >> nth=2', modifiers=['Control'])
            check(page.evaluate('TM.S.sel.size') == 1 and page.evaluate('TM.S.cur') == 0, 'Ctrl で選択を外した行にカーソルが残らない')
            page.click('.row >> nth=0')

            # 10. 集計と書き出し
            page.click('#btnSummary')
            page.wait_for_selector('#modalBox h2')
            page.screenshot(path=os.path.join(out, '10_summary.png'), full_page=False)
            check('想定の階層にない動画' in page.inner_text('#modalBox'), '集計に想定外の階層が出る')
            page.keyboard.press('Escape')
            page.click('#btnExport')
            page.wait_for_selector('#modalBox [data-ex="csv"]')
            extxt = page.inner_text('#modalBox')
            check('Note 列に「csvのみ」と書く' in extxt and page.is_checked('#exMark'),
                  '書き出しの窓に、CSV にしかない動画の印の項目が出る')
            check('追加する行のほかの列に入る既定値' in extxt and 'Species New' in extxt and 'Note from N260101' in extxt,
                  '書き出しの窓に、追加する行の既定値が出る')
            page.click('#modalBox [data-ex="result"]')
            page.wait_for_selector('#exResult .result')
            page.click('#modalBox [data-ex="dtcheck"]')
            page.wait_for_selector('#exCsv .result', timeout=15000)
            check('突き合わせの結果' in page.inner_text('#exCsv'), '撮影日時の突き合わせができる')
            page.screenshot(path=os.path.join(out, '11_dtcheck.png'))
            page.click('#modalBox [data-ex="csv"]')
            page.wait_for_function("document.getElementById('exCsv') && document.getElementById('exCsv').textContent.includes('更新後の CSV を書き出しました')", timeout=15000)
            page.click('#modalBox [data-ex="plan"]')
            page.wait_for_selector('#exSyncOut .result')
            check('何も変更していません' in page.inner_text('#exSyncOut'), '同期の計画を書き出せる（確認用）')
            page.screenshot(path=os.path.join(out, '12_export.png'))
            txt = page.inner_text('#exCsv')
            check('追加' in txt and 'NA' in txt, '更新後の CSV を書き出せる')
            path = page.inner_text('#exCsv .result .path').strip()
            check(os.path.isfile(path), '書き出した CSV が保存先にある')
            body = open(path, encoding='utf-8-sig', newline='').read()
            check('empty,"line one\nline two; csvのみ"\r\n' in body and body.count('csvのみ') == 1,
                  'CSV にしかない動画を「残す」とした行にだけ、印が書き出される')
            check('列に「csvのみ」と書いた行 1 行' in txt, '書き出しの結果に、印を付けた行数が出る')
            added = [ln for ln in open(path, encoding='utf-8-sig', newline='').read().split('\r\n')
                     if ln.endswith(',from N260101')]
            check(any(',IMG_0014.AVI,' in ln and ln.endswith(',deer,from N260101') for ln in added),
                  '行ごとに入力した値は、既定値より優先して書き出される')
            check(any(ln.endswith(',New,from N260101') for ln in added), '入力のない列には、既定値が書き出される（%d 行）' % len(added))
            # 10a. 全 Season をまとめて書き出す
            check('全 Season をまとめて書き出す' in page.inner_text('#modalBox') and '走査済みの 1 Season' in page.inner_text('#modalBox'),
                  '書き出しの窓に、全 Season の書き出しが出る')
            page.click('#modalBox [data-ex="all"]')
            page.wait_for_selector('#exAll .result', timeout=20000)
            txt = page.inner_text('#exAll')
            check('1 Season' in txt and '本を書き出しました' in txt and 'Season ごとの集計' in txt, '全 Season の書き出しの結果が出る')
            paths = [e.strip() for e in page.locator('#exAll .result .path').all_inner_texts()]
            check(len(paths) == 2 and all(os.path.isfile(x) for x in paths), '全 Season の一覧と集計が保存先にある')
            allrows = open(paths[0], encoding='utf-8-sig', newline='').read()
            check(allrows.startswith('Season,Station,File,HDD_file') and 'N260101,BSN0001,IMG_0010,' in allrows
                  and 'N260101,BSN0001,IMG_0003,' not in allrows, '全 Season の一覧は、不一致と判断のある動画だけ')
            page.screenshot(path=os.path.join(out, '12a_export_all.png'), full_page=True)
            page.keyboard.press('Escape')

            # 11. 再読み込みしても判断が残る
            page.reload()
            page.wait_for_selector('.row', timeout=10000)
            check(page.evaluate("TM.S.rows.filter(r => r.dec).length") >= kept, '再読み込みしても判断が残る')
            check(not page.is_checked('#fContext') and page.evaluate('TM.S.ctx.size') == 0, '再読み込みしても「前後の動画も表示」の設定が残る')
            page.set_viewport_size({'width': 1180, 'height': 760})
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(out, '13_small.png'))
            # 12. プログラムを更新したのに、古い版が動いたままのときの案内
            check(page.evaluate("document.getElementById('verNotice').hidden"), '版が合っていれば、起動し直しの案内は出ない')

            def fake_state(route):
                r = route.fetch()
                body = r.json()
                body['version'] = '0.1.3'
                route.fulfill(response=r, json=body)
            page.route('**/api/state', fake_state)
            page.reload()
            page.wait_for_selector('.row', timeout=10000)
            check(page.evaluate("!document.getElementById('verNotice').hidden") and
                  '古い版（0.1.3）が動いたまま' in page.inner_text('#verNotice') and 'TrapMatch を起動し直して' in page.inner_text('#verNotice'),
                  '古い版が動いたままだと、起動し直しの案内が出る')
            page.screenshot(path=os.path.join(out, '14_old_version.png'))
            page.unroute('**/api/state')

            # 13. Season 名は、先頭の英字 1 文字と数字 6 桁だけで照合する
            page.reload()
            page.wait_for_selector('.row', timeout=10000)
            page.fill('#season', 'Ｎ250102_P02')
            page.press('#season', 'Enter')
            page.wait_for_function("document.getElementById('season').value === 'N250102'")
            page.wait_for_function("!document.getElementById('empty').hidden")
            check('「N250102」はまだ走査していません' in page.inner_text('#empty'), '後ろに文字を付けて入力しても、N250102 として扱う')
            opts = page.evaluate("[...document.querySelectorAll('#seasonList option')].map(o => o.value)")
            check('N250102' in opts and not [o for o in opts if o.startswith('N250102_')],
                  'Season の候補は、まとめた名前で出る（%s）' % [o for o in opts if o.startswith('N2501')])
            page.click('#btnScan')
            page.wait_for_function("TM.S.data && TM.S.data.season === 'N250102'", timeout=20000)
            page.wait_for_selector('.row')
            page.wait_for_timeout(400)
            note = page.inner_text('#notice')
            check('2 個のフォルダ（N250102_P01、N250102_P02）を N250102 としてまとめています' in note
                  and '1 個の Station が複数のフォルダにあり' in note, 'まとめたフォルダの名前を知らせる（%s）' % note.replace('\n', ' / '))
            check('NAS' not in note, 'フォルダ名が Season 名と同じ保存場所は、知らせに出さない')
            check('Season フォルダ: N250102_P01、N250102_P02' in page.get_attribute('#thead .src span', 'title'), '見出しの補足にフォルダ名が出る')
            got = page.evaluate("TM.S.rows.map(r => TM.S.data.stations[r.st] + '/' + r.stem + ':' + r.flags)")
            check(got == ['BSN0001/IMG_0001:12', 'BSN0001/IMG_0002:0', 'BSN0003/IMG_0001:0', 'BSN0003/IMG_0002:1', 'BSN0004/IMG_0001:1'],
                  '2 つのフォルダの動画が 1 つの Season として照合される（%s）' % got)
            page.wait_for_selector('#detail input[name="pick"]')
            dtext = page.inner_text('#detail')
            check('フォルダ N250102_P01' in dtext and 'フォルダ N250102_P02' in dtext, '同じ名前のファイルが、どのフォルダのものか分かる')
            picks = page.evaluate("[...document.querySelectorAll('#detail input[name=pick]')].map(e => e.value)")
            check(picks == ['hdd:N250102_P01/BSN0001/IMG_0001.AVI', 'hdd:N250102_P02/BSN0001/IMG_0001.AVI', 'nas:IMG_0001.AVI']
                  or len(set(picks)) == 3, '「これを正とする」は、同じ名前のファイルを区別する（%s）' % picks)
            page.check('#detail input[name="pick"] >> nth=1')
            page.wait_for_timeout(600)
            i1 = page.evaluate('TM.S.detail.id')
            st, d = c.get('/api/item?season=N250102&id=%d' % i1)
            check(d['pick'] == picks[1] and [f['folder'] for f in d['sources'][0]['files']] == ['N250102_P01', 'N250102_P02'],
                  '選んだファイルが保存される（%s）' % d['pick'])
            page.screenshot(path=os.path.join(out, '15_season_prefix.png'))
            page.click('#btnSettings')
            page.wait_for_selector('#setPrefix')
            check(page.is_checked('#setPrefix'), '設定の窓に、Season 名を先頭だけで照合する項目がある')
            page.screenshot(path=os.path.join(out, '16_settings_prefix.png'), full_page=True)
            page.keyboard.press('Escape')
            page.wait_for_timeout(200)

            # 14. 同期: 2 台に分かれた NAS、Species と DeleteFlag の列、動画のコピーと移動、CSV の更新
            n_logs = len(logs)
            st, s0 = c.get('/api/state')
            conf = s0['config']
            conf['sources'] = [
                {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'paths': [sy['hdd']], 'path': sy['hdd'], 'enabled': True},
                {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'paths': [sy['nas_y'], sy['nas_z']], 'path': sy['nas_y'], 'enabled': True},
                {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': sy['csv'], 'enabled': True}]
            conf['settings'].update(exts=['avi', 'mp4'], autoplay=False, add_defaults=dict(tm_core.ADD_ROW_DEFAULTS))
            c.post('/api/config', conf)
            page.reload()
            page.wait_for_selector('#season')
            page.click('#btnSettings')
            page.wait_for_selector('#modalBox tr[data-i="1"] textarea')
            check(page.input_value('#modalBox tr[data-i="1"] [data-k="path"]') == sy['nas_y'] + '\n' + sy['nas_z'],
                  '設定の窓で、NAS の 2 つの場所が 1 行ずつ出る')
            check(page.input_value('#modalBox tr[data-i="0"] [data-k="col"]') == 'HDD'
                  and page.input_value('#modalBox tr[data-i="1"] [data-k="col"]') == 'NAS'
                  and page.locator('#modalBox tr[data-i="2"] [data-k="col"]').count() == 0
                  and 'ボリューム名' in page.inner_text('#modalBox'),
                  '設定の窓で、保存場所を書く CSV の列の名前が出る（HDD と NAS。CSV にはない）')
            page.screenshot(path=os.path.join(out, '16a_settings_place_columns.png'), full_page=True)
            page.fill('#modalBox tr[data-i="0"] [data-k="col"]', 'Station')
            page.click('#modalBox [data-act="save"]')
            page.wait_for_selector('.toast, #toast')
            page.wait_for_timeout(300)
            check(page.locator('#modalBox [data-act="save"]').count() == 1 and c.get('/api/state')[1]['config']['sources'][0]['col'] == 'HDD',
                  'CSV のほかの列と同じ名前は、保存されない')
            page.keyboard.press('Escape')
            page.fill('#season', test_sync.S)
            page.click('#btnScan')
            page.wait_for_function("TM.S.data && TM.S.data.season === '%s'" % test_sync.S, timeout=20000)
            page.wait_for_selector('.row')
            page.wait_for_timeout(1000)            # 走査のあとの読み込みが落ち着くのを待つ
            page.uncheck('#fMismatch')
            page.wait_for_function("TM.S.view.length >= 14")
            head = page.inner_text('#thead')
            check('Species' in head and 'DeleteFlag' in head, '一覧に Species と DeleteFlag の列が出る')
            dtc = page.evaluate("Object.fromEntries(TM.S.rows.filter(r => TM.S.data.stations[r.st] === 'BSN0001').map(r => [r.stem, r.dtc]))")
            page.fill('#fSearch', 'IMG_0001')
            page.wait_for_function("TM.S.view.length === 2")
            page.wait_for_timeout(300)
            shown = page.evaluate("[...document.querySelectorAll('.row .dtc')].map(e => e.textContent)")
            page.set_viewport_size({'width': 1700, 'height': 760})
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(out, '16b_datetime_corrected.png'))
            page.set_viewport_size({'width': 1180, 'height': 760})
            page.wait_for_timeout(300)
            page.evaluate("document.querySelector('#rows').parentElement.scrollLeft = 9999")
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(out, '16c_datetime_corrected_narrow.png'))
            page.evaluate("document.querySelector('#rows').parentElement.scrollLeft = 0")
            page.fill('#fSearch', '')
            page.wait_for_function("TM.S.view.length >= 14")
            check('DateTimeCorrected' in head and dtc['IMG_0001'] == '2025-01-05T07:12:00Z' and dtc['IMG_0003'] == ''
                  and dtc['IMG_0005'] == '2025-01-05T08:00:00Z / 2025-01-05T08:00:30Z' and '2025-01-05T07:12:00Z' in shown,
                  '一覧に DateTimeCorrected の列が出る（%s）' % shown)
            check(sy['nas_z'] in page.get_attribute('#thead .src span >> nth=1', 'title'), 'NAS の見出しの補足に、この Season があったサーバーが出る')

            # 15b. 列の値での絞り込み（Excel のフィルターと同じ使い方）
            def menu_values():
                return page.evaluate("[...document.querySelectorAll('#cmList label')].map(l => l.innerText.replace(/\\s+/g, ' ').trim())")

            def real_rows():
                return page.evaluate("TM.S.view.map(i => TM.S.rows[i]).filter(r => !TM.S.ctx.has(r.id)).map(r => r.stem)")

            def pick_only(col, label):
                page.click('#thead .colf[data-colf="%s"]' % col)
                page.wait_for_selector('#colMenu:not([hidden])')
                page.uncheck('#cmAll')
                page.locator('#cmList label', has_text=label).first.locator('input').check()
                page.click('#cmOk')
                page.wait_for_selector('#colMenu', state='hidden')

            n_all = page.evaluate("TM.S.nreal")
            check(page.locator('#thead .colf').count() == page.locator('#thead .hrow > div').count() == 11,
                  'どの列の見出しにも、絞り込みのボタンがある（%d 個）' % page.locator('#thead .colf').count())
            page.click('#thead .colf[data-colf="sp"]')
            page.wait_for_selector('#colMenu:not([hidden])')
            vals = menu_values()
            check(vals == ['（CSV に行なし） 3', 'NA 1', 'Add 1', 'Others 9'], '列の値と、それぞれの本数が出る（%s）' % vals)
            check(page.is_checked('#cmAll') and '（すべて選択）' in page.inner_text('#colMenu'), 'はじめは、すべての値が選ばれている')
            page.uncheck('#cmAll')
            check(page.is_disabled('#cmOk'), '1 つも選んでいないときは、OK を押せない')
            page.locator('#cmList label', has_text='Add').locator('input').check()
            page.screenshot(path=os.path.join(out, '16d_column_filter.png'))
            page.click('#cmOk')
            page.wait_for_selector('#colMenu', state='hidden')
            check(real_rows() == ['IMG_0009'] and 'on' in page.get_attribute('#thead .colf[data-colf="sp"]', 'class'),
                  '選んだ値の行だけが出て、絞り込んでいる列のボタンの色が変わる（%s）' % real_rows())
            check(page.is_visible('#colClear') and 'Species' in page.inner_text('#colClear'), '絞り込んでいる列の名前が、一覧の上に出る')
            # ほかの列の一覧には、いま出ている行の値だけが出る（Excel と同じ）
            page.click('#thead .colf[data-colf="st"]')
            page.wait_for_selector('#colMenu:not([hidden])')
            check(menu_values() == ['BSN0001 1'], 'ほかの列の値の一覧は、絞り込んだあとの行から作る（%s）' % menu_values())
            page.click('#cmCancel')
            page.click('#colClear')
            page.wait_for_function("TM.S.nreal === %d" % n_all)
            check(page.is_hidden('#colClear') and 'on' not in (page.get_attribute('#thead .colf[data-colf="sp"]', 'class') or ''), '解除すると、元の一覧に戻る')
            # 2 つの列を組み合わせる: HDD にも NAS にもない動画（CSV にだけ行がある）
            pick_only('src0', 'なし')
            pick_only('src1', 'なし')
            check(sorted(real_rows()) == ['IMG_0009', 'IMG_0010'], '2 つの列の絞り込みは、両方に当てはまる行になる（%s）' % real_rows())
            page.click('#thead .colf[data-colf="src0"]')
            page.wait_for_selector('#cmClear')
            page.click('#cmClear')
            page.wait_for_function("!TM.S.filt.cols.src0 && !!TM.S.filt.cols.src1")
            check(page.evaluate("TM.S.nreal") == 4, '列ごとに解除できる（NAS にない 4 本）')
            page.click('#colClear')
            # 値の多い列は、検索してそのまま Enter で絞り込める
            page.click('#thead .colf[data-colf="fn"]')
            page.wait_for_selector('#colMenu:not([hidden])')
            page.fill('#cmSearch', '0005')
            check(menu_values() == ['IMG_0005 1'] and '検索に合う 1 個' in page.inner_text('#colMenu'), '値を検索できる（%s）' % menu_values())
            page.keyboard.press('Enter')
            page.wait_for_selector('#colMenu', state='hidden')
            check(real_rows() == ['IMG_0005'], '検索に合う値だけで絞り込める')
            page.click('#colClear')
            # 日時は、日ごとにまとめて出す（CSV に行がない 3 本の日時も、自動で読み終わると同じ日に数える）
            page.wait_for_function("!TM.S.rows.some(r => r.nw === 3) && !TM.S.dtcProg")
            page.click('#thead .colf[data-colf="dtc"]')
            page.wait_for_selector('#colMenu:not([hidden])')
            vals = menu_values()
            check(any(v.startswith('2025-01-05') and v.endswith('5') for v in vals) and any(v.startswith('NA') for v in vals)
                  and any(v.startswith('（空欄）') for v in vals) and '日ごとにまとめて' in page.inner_text('#colMenu'),
                  'DateTimeCorrected は日ごとにまとめる（%s）' % vals)
            page.keyboard.press('Escape')
            check(page.is_hidden('#colMenu'), 'Esc で閉じる')
            pick_only('dec', '未判断')
            check(page.evaluate("TM.S.nreal") == n_all and not page.evaluate("!!TM.S.filt.cols.dec"),
                  '出ている値をすべて選んだときは、絞り込みにしない')
            rowtext = page.evaluate("[...document.querySelectorAll('.row')].map(r => r.innerText.replace(/\\s+/g, ' '))")
            r9 = [x for x in rowtext if 'IMG_0009' in x]
            check(bool(r9) and 'Add' in r9[0] and 'FALSE' in r9[0], 'Species が Add の行と、DeleteFlag が出る（%s）' % r9)
            codes = page.evaluate("Object.fromEntries(TM.S.rows.filter(r => TM.S.data.stations[r.st] === 'BSN0001').map(r => [r.stem, [r.sp, r.df]]))")
            check(codes['IMG_0001'] == [4, 1] and codes['IMG_0008'] == [1, 1] and codes['IMG_0009'] == [2, 1] and codes['IMG_0004'] == [0, 0],
                  'Species は NA、Add、Others の区分、DeleteFlag は TRUE か FALSE で届く（%s）' % codes)
            check(any('Others' in x for x in rowtext), 'そのほかの種名は Others と出る')
            st, pl = c.get('/api/items?season=' + test_sync.S)
            byname = {(pl['stations'][a[1]], a[2]): a[0] for a in pl['items']}
            ST1 = test_sync.ST
            dec = lambda d, names: c.post('/api/decide', {'season': test_sync.S, 'decision': d,   # noqa: E731
                                                         'ids': [byname[n if isinstance(n, tuple) else (ST1, n)] for n in names]})
            dec('keep', ['IMG_0002', 'IMG_0003', 'IMG_0004', 'IMG_0007', 'IMG_0009', ('BSN0002', 'IMG_0001')])
            dec('delete', ['IMG_0005', 'IMG_0006', 'IMG_0008', 'IMG_0010'])
            c.post('/api/field', {'season': test_sync.S, 'id': byname[(ST1, 'IMG_0007')], 'field': 'pick', 'value': 'hdd:IMG_0007.AVI'})
            c.post('/api/field', {'season': test_sync.S, 'id': byname[(ST1, 'IMG_0003')], 'field': 'memo', 'value': '別のメモ'})
            page.reload()
            page.wait_for_selector('.row', timeout=10000)

            # 15c. メモを、同じ Station の動画すべてに入れる
            def open_row(stem):
                v = page.evaluate("TM.S.view.findIndex(i => TM.S.rows[i].stem === '%s' && TM.S.data.stations[TM.S.rows[i].st] === 'BSN0001')" % stem)
                page.evaluate("document.querySelector('#tbody').scrollTop = %d * 28" % max(0, v - 3))
                page.wait_for_timeout(200)
                page.click('.row[data-v="%d"] .fn' % v)
                # 同じ動画を選び直したときも、読み直した詳細が届くまで待つ（届く前に入力すると、届いた詳細で消える）
                page.wait_for_function("TM.S.detail && TM.S.detail.stem === '%s' && !document.getElementById('detail').classList.contains('stale')" % stem)
                page.wait_for_timeout(150)

            memos = lambda: page.evaluate("Object.fromEntries(TM.S.rows.map(r => [TM.S.data.stations[r.st] + '/' + r.stem, r.memo]))")   # noqa: E731
            open_row('IMG_0002')
            page.fill('#memo', 'カメラの時計がずれている')
            check('BSN0001 の動画すべてに、このメモを入れる' in page.inner_text('#memoStation'), 'メモの下に、Station の動画すべてに入れるボタンがある')
            page.click('#memoStation')
            page.wait_for_selector('#memoGo')
            mtext = page.inner_text('#modalBox')
            check('BSN0001 の動画 13 本' in mtext and 'カメラの時計がずれている' in mtext and 'メモが空の 11 本に入れます' in mtext
                  and '別のメモが入っている 1 本も、このメモに書き換える' in mtext and not page.is_checked('#memoOver'),
                  '入れる前に、本数と、別のメモがある動画の扱いを確かめる（%s）' % mtext.replace('\n', ' ')[:160])
            page.screenshot(path=os.path.join(out, '16e_memo_station.png'))
            page.click('#memoGo')
            page.wait_for_selector('#modal', state='hidden')
            m = memos()
            st, pl2 = c.get('/api/items?season=' + test_sync.S)
            saved = {(pl2['stations'][a[1]], a[2]): a[6] for a in pl2['items']}
            check(sum(1 for k, v in m.items() if k.startswith('BSN0001/') and v == 'カメラの時計がずれている') == 12
                  and m['BSN0001/IMG_0003'] == '別のメモ' and m['BSN0002/IMG_0001'] == ''
                  and saved[(ST1, 'IMG_0013')] == 'カメラの時計がずれている' and saved[(ST1, 'IMG_0003')] == '別のメモ'
                  and saved[('BSN0002', 'IMG_0001')] == '',
                  '同じ Station の動画すべてにメモが入り、別のメモとほかの Station は変わらない')
            check(page.is_enabled('#btnUndo'), 'まとめて入れたメモは、元に戻せる')
            page.click('#btnUndo')
            page.wait_for_function("TM.S.rows.filter(r => r.memo === 'カメラの時計がずれている').length === 1")
            st, pl2 = c.get('/api/items?season=' + test_sync.S)
            check(sorted(a[6] for a in pl2['items'] if a[6]) == ['カメラの時計がずれている', '別のメモ'], '元に戻すと、入れる前のメモに戻る')
            page.fill('#memo', '')
            page.locator('#tbody').focus()
            page.wait_for_timeout(700)
            c.post('/api/field', {'season': test_sync.S, 'id': byname[(ST1, 'IMG_0003')], 'field': 'memo', 'value': ''})
            page.reload()
            page.wait_for_selector('.row', timeout=10000)

            # 15d. 日時の補正を Station ごとに選ぶ。はじめは「動画の日時のまま」で、自動で読んだ日時が青い字で出る
            from datetime import datetime as _dt, timedelta as _td
            dt4 = test_sync.mtime_text(sy, ST1, 'IMG_0004.AVI')
            want4 = (_dt.strptime(dt4, '%Y-%m-%dT%H:%M:%SZ') + _td(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
            cell4 = "(() => { const v = TM.S.view.findIndex(i => TM.S.rows[i].stem === 'IMG_0004'); const e = document.querySelector('.row[data-v=\"' + v + '\"] .dtc'); return e ? [e.textContent, e.className] : null; })()"
            page.set_viewport_size({'width': 1700, 'height': 860})
            open_row('IMG_0004')
            page.wait_for_selector('#addrow')
            dsec = page.inner_text('#dtcStation')
            check('日時の補正（BSN0001）' in dsec and 'CSV に足す 3 本' in dsec and page.is_checked('#dtcStation input[value="same"]')
                  and 'まだ選んでいません' in dsec and '+1:00:00 が 1 本' in dsec and '自動で読み取ります' in dsec,
                  '右側に、Station ごとの日時の補正の欄が出る（%s）' % dsec.replace('\n', ' ')[:120])
            check('空欄の DateTimeCorrected には、DateTime と同じ %s が入ります（動画の日時のまま）' % dt4 in page.inner_text('#detail')
                  and page.get_attribute('#addrow input[data-col="DateTimeCorrected"]', 'placeholder') == dt4,
                  '詳細欄に、足す行の DateTimeCorrected に入る値が出る')
            # 入れ方を選ばなくても、動画の日時を自動で読んで、これから入る値として青い字で出す
            auto = page.evaluate("TM.S.rows.filter(r => !(r.mask & ~TM.S.folderMask)).map(r => [r.stem, r.dtc, r.nw])")
            check(auto == [[n, test_sync.mtime_text(sy, ST1, n + '.AVI'), 1] for n in ('IMG_0004', 'IMG_0006', 'IMG_0011')],
                  'CSV に行がない動画の日時を自動で読んで、DateTimeCorrected に出す（%s）' % auto)
            c4 = page.evaluate(cell4)
            check(c4 == [dt4, 'dtc plan back'], 'これから CSV に入る値が、一覧に色を変えて出る（%s）' % c4)
            # 同じ Station で、ファイル名は進んでいるのに日時が戻っている動画は、薄い赤で出す
            back = page.evaluate("TM.S.rows.filter(r => r.back).map(r => [r.stem, r.dtc, r.back.stem, r.back.dtc])")
            tip4 = page.evaluate("(() => { const v = TM.S.view.findIndex(i => TM.S.rows[i].stem === 'IMG_0004'); const e = document.querySelector('.row[data-v=\"' + v + '\"] .dtc'); return [e.title, getComputedStyle(e).backgroundColor]; })()")
            check(['IMG_0004', dt4, 'IMG_0001', '2025-01-05T07:12:00Z'] in back and '一つ前の動画（IMG_0001: 2025-01-05T07:12:00Z）より前の日時です' in tip4[0]
                  and tip4[1] == 'rgb(248, 226, 221)',
                  '一つ前の動画より日時が前の動画は、薄い赤で出る（%s）' % tip4)
            check('日時 未' in page.inner_text('#stationList') and '戻 %d' % len(back) in page.inner_text('#stationList'),
                  'Station の一覧に、まだ入れ方を選んでいない印と、日時が戻っている動画の本数が出る')
            page.screenshot(path=os.path.join(out, '16e_auto_datetime.png'))
            # 保存場所につながっていなくて読めない動画は「（未読）」のままになり、下の帯に本数と「もう一度読む」が出る
            import sqlite3
            con = sqlite3.connect(os.path.join(base, 'data', 'seasons', test_sync.S + '.sqlite'))
            con.execute("UPDATE items SET dt_emb = NULL, dt_kind = NULL, dt_src = NULL WHERE csv = ''")
            con.commit()
            con.close()
            roots = [sy['hdd'], sy['nas_y'], sy['nas_z']]
            for r in roots:
                os.rename(r, r + '_off')
            try:
                page.focus('#season')
                page.keyboard.press('Enter')
                page.wait_for_function("TM.S.dtcRetry && TM.S.rows.filter(r => r.nw === 3).length === 3", timeout=20000)
                txt = page.inner_text('#dtcProg')
                wait_cells = page.evaluate("[...document.querySelectorAll('.row .dtc.wait')].map(e => e.textContent)")
                check('日時を読めなかった動画 3 本' in txt and 'もう一度読む' in txt and wait_cells == ['（未読）'] * 3,
                      '読めない動画は「（未読）」のままで、下の帯に本数が出る（%s）' % txt)
                page.screenshot(path=os.path.join(out, '16e2_unreadable.png'))
            finally:
                for r in roots:
                    os.rename(r + '_off', r)
            page.click('#dtcRetry')
            page.wait_for_function("!TM.S.rows.some(r => r.nw === 3) && !TM.S.dtcProg", timeout=20000)
            again = page.evaluate("TM.S.rows.filter(r => !(r.mask & ~TM.S.folderMask)).map(r => [r.stem, r.dtc, r.nw])")
            check(again == auto and page.evaluate("document.getElementById('dtcProg').hidden"),
                  'つないでから「もう一度読む」を押すと、日時が入る（%s）' % again)
            # ここまでは、埋め込みの撮影日時を読む設定で確かめた。既定の「ファイルの更新日時」に戻すと、動画を開かずに
            # 同じ値が出る（この試験の動画には撮影日時が埋め込まれていない）。読み取り待ちの動画は残らない
            con = sqlite3.connect(os.path.join(base, 'data', 'seasons', test_sync.S + '.sqlite'))
            con.execute("UPDATE items SET dt_emb = NULL, dt_kind = NULL, dt_src = NULL WHERE csv = ''")
            con.commit()
            con.close()
            before, text = set_dt_source('mtime')
            page.wait_for_function("!TM.S.rows.some(r => r.nw === 3) && !TM.S.dtcProg")
            bytime = page.evaluate("TM.S.rows.filter(r => !(r.mask & ~TM.S.folderMask)).map(r => [r.stem, r.dtc, r.nw])")
            con = sqlite3.connect(os.path.join(base, 'data', 'seasons', test_sync.S + '.sqlite'))
            unread = con.execute("SELECT COUNT(*) FROM items WHERE csv = '' AND dt_emb IS NULL").fetchone()[0]
            con.close()
            check(before == 'embedded_mtime' and '動画を 1 本ずつ開かない' in text and bytime == auto and unread >= 2,
                  'ファイルの更新日時を使う設定では、動画を開かずに日時が出る（開いていない動画 %d 本、%s）' % (unread, bytime))
            open_row('IMG_0004')
            page.wait_for_selector('#addrow')
            check('動画の日時は、ファイルの更新日時です' in page.inner_text('#dtcStation'), '日時の補正の欄に、動画の日時の出どころが出る')
            page.check('#dtcStation input[value="prev"]')
            page.wait_for_function("TM.S.rows.find(r => r.stem === 'IMG_0004').dtc === '%s'" % want4)
            page.wait_for_function("document.querySelector('#dtcStation') && document.querySelector('#dtcStation').innerText.includes('選んだ入れ方')")
            c4 = page.evaluate(cell4)
            st, pl3 = c.get('/api/items?season=' + test_sync.S)
            check(c4 == [want4, 'dtc plan'] and pl3['csv']['dtc_modes'] == {'bsn0001': 'prev'}
                  and '日時 前' in page.inner_text('#stationList'),
                  '入れ方を選ぶと、その Station の足す行に入る日時が一覧に出て、選択が保存される（%s）' % c4)
            back2 = page.evaluate("TM.S.rows.filter(r => r.back).map(r => r.stem)")
            check('IMG_0004' not in back2, '補正を適用して日時が戻らなくなると、薄い赤は消える（%s）' % back2)
            check('一つ前の動画（IMG_0001）の補正（+1:00:00）を適用します' in page.inner_text('#detail')
                  and page.get_attribute('#addrow input[data-col="DateTimeCorrected"]', 'placeholder') == want4,
                  '詳細欄の値も、選んだ入れ方に変わる（%s）' % want4)
            color = page.evaluate("(() => { const v = TM.S.view.findIndex(i => TM.S.rows[i].stem === 'IMG_0004'); const a = getComputedStyle(document.querySelector('.row[data-v=\"' + v + '\"] .dtc')).color; const b = getComputedStyle(document.querySelector('.row .fn')).color; return [a, b]; })()")
            check(color[0] != color[1], '新しく入る日時は、字の色がほかと違う（%s）' % color)
            page.screenshot(path=os.path.join(out, '16f_station_datetime.png'))
            # 選んでいない Station に使う既定の入れ方も、ここで変えられる
            page.select_option('#dtcDefault', 'na')
            page.wait_for_function("TM.S.data.csv.dtc_default === 'na'")
            check(c.get('/api/state')[1]['config']['settings']['dtc_mode'] == 'na'
                  and page.evaluate("TM.S.rows.find(r => r.stem === 'IMG_0004').dtc") == want4,
                  '既定の入れ方を変えても、Station に選んだ入れ方はそのまま')
            page.wait_for_selector('#dtcDefault')
            page.select_option('#dtcDefault', 'same')
            page.wait_for_function("TM.S.data.csv.dtc_default === 'same'")
            page.set_viewport_size({'width': 1180, 'height': 760})
            files_before = test_sync.tree_hashes(sy['hdd'], sy['nas_y'], sy['nas_z'])
            csv_before = open(sy['csv'], 'rb').read()
            check(page.inner_text('#btnExport') == '書き出しと実行', '上のボタンは「書き出しと実行」')
            page.click('#btnExport')
            page.wait_for_selector('#exSyncBox [data-ex="sync"]')
            box = page.inner_text('#exSyncBox')
            backup = os.path.join(sy['bk'], 'DeleteBackup')
            check('行を足す 2 本（残す 1、削除する 1）' in page.inner_text('#syCsvN') and 'DeleteFlag を TRUE にする 3 本（4 行）（うち 1 本は、CSV にしかない行）' in box,
                  '同期の欄に、CSV に行う変更の件数が出る（%s）' % page.inner_text('#syCsvN'))
            check('「削除する」と判断した 1 本は、どの保存場所にも動画がない行' in box and 'DeleteFlag だけを TRUE にします' in box
                  and 'ほかに、どの保存場所にも動画がない行の動画が 1 本' in box,
                  'CSV にしかない行は、「削除する」と判断したものだけ DeleteFlag を TRUE にし、ほかは残すと出る')
            check(page.is_checked('#syPlaces') and page.inner_text('#syPlacesN') == 'HDD 列に「T01H03」、NAS 列に「Z」'
                  and 'HDD、NAS 列はまだないので、CSV の右端に作ります' in box,
                  '同期の欄に、保存場所の列に書く値が出る（%s）' % page.inner_text('#syPlacesN'))
            check('NAS へ 2 本' in page.inner_text('#syCopyN') and 'HDD へ 2 本' in page.inner_text('#syCopyN'), 'コピーの本数が、コピー先ごとに出る')
            check('HDD から 2 本' in page.inner_text('#syMoveN') and 'NAS から 4 本' in page.inner_text('#syMoveN') and backup in box,
                  '退避先へ移す本数と、退避先の場所が出る')
            check('まだ判断していない動画の行も足す' in box and not page.is_checked('#syUndecided'), '未判断の動画の行は、選んだときだけ足す')
            # 同期の欄には、Station ごとの入れ方での内訳が出る
            hint = page.inner_text('#syDtcHint').replace('\n', ' ')
            check('Station ごとに選んだ入れ方で入れます' in hint and '判断済みの 2 本: 一つ前の動画の補正 2 本（補正あり 2、補正なし 0）' in hint
                  and 'BSN0001 +1:00:00 が 2 本' in hint and page.locator('input[name="syDtc"]').count() == 0,
                  '同期の欄に、足す行の DateTimeCorrected の内訳が出る（%s）' % hint)
            page.screenshot(path=os.path.join(out, '16g_sync_datetime_corrected.png'), full_page=True)
            check('HDD に Station のフォルダがない動画が 1 本（1 Station）あります' in box, 'Station のフォルダを新しく作るコピーは、前もって知らせる')
            page.click('#exSyncBox [data-ex="sync"]')
            page.wait_for_selector('#exSyncConfirm')
            ctext = page.inner_text('#exSyncConfirm')
            check('2 行を足し、4 行の DeleteFlag を TRUE にします（うち 1 本は、どの保存場所にも動画がない行）' in ctext and '動画 4 本をコピーします' in ctext
                  and '動画 6 本を、退避先' in ctext, '実行の前に、行う内容の確認が出る')
            check('HDD 列に「T01H03」、NAS 列に「Z」と書きます' in ctext and 'CSV のすべての行に列が増えます' in ctext,
                  '確認に、保存場所の列を作って書くことが出る')
            check('足す行の DateTimeCorrected（Station ごとの入れ方）: 一つ前の動画の補正 2 本（補正あり 2、補正なし 0）。' in ctext,
                  '確認に、DateTimeCorrected の入れ方が出る')
            check(test_sync.tree_hashes(sy['hdd'], sy['nas_y'], sy['nas_z']) == files_before
                  and open(sy['csv'], 'rb').read() == csv_before and not os.path.exists(backup), '確認の段階では、まだ何も変わらない')
            page.screenshot(path=os.path.join(out, '17_sync_confirm.png'), full_page=True)
            page.click('[data-ex="sync-cancel"]')
            page.wait_for_timeout(300)
            check(page.locator('#exSyncConfirm').count() == 0 and not os.path.exists(backup), '「やめる」で何もしない')
            page.click('#exSyncBox [data-ex="sync"]')
            page.click('[data-ex="sync-go"]')
            page.wait_for_selector('#exSyncOut .result', timeout=30000)
            page.wait_for_function("document.getElementById('syCopyN') && document.getElementById('syCopyN').textContent === '0 本'")
            outt = page.inner_text('#exSyncOut')
            check('同期が終わりました' in outt and 'コピー 4 本、退避先へ移動 6 本' in outt
                  and '2 行を足し（うち DeleteFlag が TRUE のもの 1 行）、4 行の DeleteFlag を TRUE にしました（うち 1 本は、どの保存場所にも動画がない行）' in outt
                  and 'そろったことを確かめました' in outt and '同期の記録' in outt and '書き込む前の CSV の控え' in outt,
                  '同期の結果、記録、控えが出る')
            check('保存場所の列: HDD（T01H03 8 本、なし 5 本）、NAS（Z 8 本、なし 5 本）。14 行に書きました（HDD、NAS 列を CSV の右端に作りました）' in outt
                  and '保存場所の列を書く前の CSV の控え' not in outt,
                  '同期の結果に、保存場所の列に書いた内容が出る（控えは 1 つ）: %s' % outt)
            Z = lambda n: os.path.join(sy['nas_z'], test_sync.S, ST1, n)       # noqa: E731
            B = lambda n: os.path.join(backup, test_sync.S, ST1, n)            # noqa: E731
            check(os.path.isfile(Z('IMG_0002.AVI')) and not os.path.exists(Z('IMG_0005.AVI'))
                  and open(B('IMG_0005.AVI'), 'rb').read() == test_sync.body('e')
                  and open(Z('IMG_0007.AVI'), 'rb').read() == test_sync.body('g', 5000),
                  '残す動画はコピーされ、削除する動画は退避先へ移る')
            lines = open(sy['csv'], encoding='cp932', newline='').read().split('\n')
            i_del = test_sync.REAL_HEADER.split(',').index('DeleteFlag')
            flags = sorted(x.split(',')[3] for x in lines if x.startswith(test_sync.S) and x.split(',')[i_del] == 'TRUE')
            check(flags == ['IMG_0005.AVI', 'IMG_0005.AVI', 'IMG_0006.AVI', 'IMG_0008.AVI', 'IMG_0010.AVI'],
                  'CSV の DeleteFlag が TRUE になり、行は消えない（%s）' % flags)
            new4 = [x.split(',') for x in lines if ',IMG_0004.AVI,' in x]
            check(len(new4) == 1 and new4[0][4:6] == [dt4, want4] and '足した行の DateTimeCorrected: 一つ前の動画の補正を足した 2 行' in outt,
                  '足した行の DateTimeCorrected に、一つ前の動画の補正を足した日時が入る（%s）' % (new4[0][4:6] if new4 else None))
            lost = [x for x in lines if ',IMG_0010.AVI,' in x]
            kept9 = [x for x in lines if x.startswith(test_sync.S) and ',IMG_0009.AVI,' in x]
            check(len(lost) == 1 and lost[0].split(',')[i_del] == 'TRUE' and lost[0].endswith(',NA,NA')
                  and len(kept9) == 1 and kept9[0].split(',')[i_del] == 'FALSE',
                  'CSV にしかない行は、削除すると判断したものだけ DeleteFlag が TRUE になる（行は残る。残すと判断した行は FALSE のまま）')
            check(lines[0].endswith(',Species,HDD,NAS') and [x for x in lines if ',IMG_0002.AVI,' in x][0].endswith(',T01H03,Z')
                  and [x for x in lines if ',IMG_0005.AVI,' in x][0].endswith(',NA,NA')
                  and all(x.endswith(',,') for x in lines if x.startswith('N250103,')),
                  'CSV の右端に HDD と NAS の列ができ、動画がある場所が入る')
            page.screenshot(path=os.path.join(out, '18_sync_done.png'), full_page=True)
            page.keyboard.press('Escape')
            page.wait_for_timeout(600)
            page.uncheck('#fMismatch')
            page.fill('#fSearch', 'IMG_0005')
            page.wait_for_timeout(400)
            rowtext = page.evaluate("[...document.querySelectorAll('.row')].map(r => r.innerText.replace(/\\s+/g, ' '))")
            check(len(rowtext) == 1 and '削除済み' in rowtext[0] and 'TRUE' in rowtext[0], '削除した動画は「削除済み」と出る（%s）' % rowtext)
            page.fill('#fSearch', 'IMG_0004')
            page.wait_for_function("TM.S.view.length === 1 && TM.S.rows[TM.S.view[0]].stem === 'IMG_0004'")
            c4 = page.evaluate(cell4)
            check(c4 == [want4, 'dtc newv'], '同期で入れた日時は、同期のあとも色を変えて出る（%s）' % c4)
            page.screenshot(path=os.path.join(out, '18b_entered_datetime.png'))
            page.fill('#fSearch', '')
            page.check('#fMismatch')
            page.wait_for_timeout(400)
            left = page.evaluate("TM.S.view.map(i => TM.S.rows[i]).filter(r => !TM.S.ctx.get(r.id)).map(r => r.stem)")
            check(sorted(left) == ['IMG_0009', 'IMG_0011'], '不一致として残るのは、残すと判断した CSV にしかない動画と、未判断の動画だけ（%s）' % left)
            deleted = page.evaluate("TM.S.rows.filter(r => r.flags & 128).map(r => r.stem).sort()")
            check('IMG_0010' in deleted, '削除すると判断した CSV にしかない行は、同期のあと「削除済み」に移る（%s）' % deleted)
            page.screenshot(path=os.path.join(out, '19_after_sync.png'))

            # ---------------------------------------------------------------- 0.9.0: 野帳と照合、日時の修正、正とするファイルの一括選択
            nt = test_notes.build(os.path.join(base, 'notes'))
            NS = test_notes.S
            # サイズ違いの動画（正とするファイルをまとめて選ぶ）。更新日時は、その Station の動画の並びに合うようにする
            extra = [('BSN0870', 'IMG_0101', 5000, 3000, datetime(2024, 1, 31, 10, 21)),
                     ('BSN0870', 'IMG_0102', 2000, 6000, datetime(2024, 1, 31, 10, 22)),
                     ('BSN0870', 'IMG_0103', 4000, 4100, datetime(2024, 1, 31, 10, 23)),
                     ('BSN0762', 'IMG_0201', 7000, 3000, datetime(2017, 2, 11, 7, 0))]
            for st, name, a_, b_, when in extra:
                for root, size in ((nt['hdd'], a_), (nt['nas'], b_)):
                    fp = os.path.join(root, NS, st, name + '.AVI')
                    fixture.put(fp, b'x' * size)
                    os.utime(fp, (when.timestamp(), when.timestamp()))
            conf = c.get('/api/state')[1]['config']
            conf['sources'] = [{'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'path': nt['hdd'], 'enabled': True},
                               {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'path': nt['nas'], 'enabled': True},
                               {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': nt['csv'], 'enabled': True}]
            conf['settings'].update({'notes_path': os.path.dirname(nt['notes']), 'dt_source': 'mtime', 'dtc_mode': 'same',
                                     'autoplay': False})
            check(c.post('/api/config', conf)[0] == 200, '野帳の場所（フォルダでもよい）を設定に保存できる')
            c.post('/api/scan', {'season': NS})
            c.wait_job()
            page.evaluate("localStorage.setItem('tm.season', '%s')" % NS)
            page.goto(url)
            page.wait_for_selector('.row')
            page.wait_for_timeout(400)
            cellof = "([st, stem]) => { const r = TM.S.rows.find(x => TM.S.data.stations[x.st] === st && x.stem === stem); return [r.dtc, r.nw]; }"
            # 野帳と照合
            page.click('#btnNotes')
            page.wait_for_selector('.ntable')
            ntext = page.inner_text('#modalBox')
            check('合っている 2' in page.inner_text('.ntsum') and '確認が必要 2' in page.inner_text('.ntsum')
                  and '野帳で照らせない 2' in page.inner_text('.ntsum'), '野帳と照らした結果が、Station の数で出る（%s）' % page.inner_text('.ntsum').replace('\n', ' '))
            check('2023/10/10 12:17' in ntext and '2024/02/01 12:39' in ntext and 'BSN0734' in ntext
                  and '最初の動画が、設置の日時と合いません' in ntext, '設置と回収の日時、食い違いが Station ごとに出る')
            check('BSN0870' not in ntext and 'BSN0513' in ntext and 'SD カード（999）' in ntext,
                  '合っている Station は、はじめは出さない（気になる点がある Station は出す）')
            check('動画も CSV の行もない Station が 1 個あります: 610' in ntext, '野帳にあって動画がない Station を知らせる')
            picked = page.evaluate("[...document.querySelectorAll('.nprop input[data-pick]')].map(x => [x.closest('.nprop').classList.contains('rough'), x.checked])")
            check(picked == [[False, True], [True, False]], '確かな提案にははじめからチェックが付き、おおよその提案は選ばせる（%s）' % picked)
            check('+2473 日 12:17:00' in page.inner_text('.nprop >> nth=0') and '2023/10/10 12:19 から 2024/02/01 12:37' in page.inner_text('.nprop >> nth=0'),
                  '時計を合わせていないカメラには、初期値の 0 時を設置の日時に合わせる補正を提案する')
            check('選んだ 1 件の提案を入れる（6 本）' in page.inner_text('#ntFoot'), '入れる提案の件数と本数が、ボタンに出る')
            page.screenshot(path=os.path.join(out, '20_notes.png'), full_page=True)
            # 正しい日時を書き換えると、補正が変わる
            anchor = page.locator('.nprop input[data-time]').first
            anchor.fill('2023/10/10 12:20')
            check('+2473 日 12:20:00' in page.inner_text('.nprop >> nth=0') and '2023/10/10 12:22 から' in page.inner_text('.nprop >> nth=0'),
                  '提案の「正しい日時」を書き換えると、補正と補正後の値が変わる')
            anchor.fill('10/10 12:20')
            check('の形で入れてください' in page.inner_text('.nprop >> nth=0') and page.is_disabled('#ntApply'), '読めない日時では、入れられない')
            anchor.fill('2023/10/10 12:17')
            page.click('#ntApply')
            page.wait_for_function("document.getElementById('toast').textContent.includes('日時の修正を入れました')")
            check('1 Station の 6 本に、日時の修正を入れました' in page.inner_text('#toast'), '提案を入れると、本数を知らせる')
            page.wait_for_function("!document.querySelector('#modalBox').innerText.includes('BSN0734')")
            got = [page.evaluate(cellof, ['BSN0734', n]) for n in ('IMG_0001', 'IMG_0003', 'IMG_0005')]
            check(got == [['2023-10-10T12:19:00Z', 4], ['2024-01-17T17:52:00Z', 1], ['2024-02-01T12:07:00Z / 2024-02-01T12:08:00Z', 4]],
                  '入れた補正が、一覧の値になる（CSV に行がある動画は書き換える値、ない動画はこれから入る値: %s）' % got)
            check(page.is_enabled('#btnUndo') and open(nt['csv'], encoding='cp932').read().count('2023-10-10T12:19:00Z') == 0,
                  '提案を入れても、CSV はまだ変わらない（元に戻せる）')
            # Station の名前を押すと、一覧がその Station の動画になる
            page.click('button[data-goto="BSN0762"]')
            page.wait_for_selector('#dtfix')
            page.wait_for_timeout(300)
            check(page.is_hidden('#modal') and page.evaluate("TM.S.view.length") == 7 and not page.is_checked('#fMismatch')
                  and page.evaluate("TM.S.data.stations[TM.S.filt.station]") == 'BSN0762', 'Station の名前から、その Station の動画の一覧へ移れる')
            # 日時の修正（手動）
            page.click('.row .fn >> text=IMG_0005')
            page.wait_for_function("TM.S.detail && TM.S.detail.stem === 'IMG_0005' && !document.getElementById('detail').classList.contains('stale')")
            page.wait_for_timeout(200)
            ftext = page.inner_text('#dtfix')
            check('日時の修正（BSN0762）' in ftext and '2017-01-20T04:00:00Z' in ftext and page.input_value('#fixTime') == '2017/01/20 04:00'
                  and '途中で 1 回戻っています' in ftext and 'IMG_0004 から IMG_0201' in ftext,
                  '詳細に日時の修正の欄があり、カメラの日時と、時計が戻った区間が出る')
            page.fill('#fixTime', '2024/01/11 09:30')
            btns = page.evaluate("[...document.querySelectorAll('.fixbtns button')].map(b => b.textContent + (b.disabled ? ' x' : ''))")
            check(page.inner_text('#fixOff') == '補正 +2547 日 5:30:00'
                  and btns == ['この動画だけ', 'この動画以降（3 本）', 'この動画以前（2 本）', 'この区間すべて（4 本）'],
                  '正しい日時を入れると、補正と、入れる範囲の本数が出る（%s）' % btns)
            page.uncheck('#fixStop')
            btns = page.evaluate("[...document.querySelectorAll('.fixbtns button')].map(b => b.textContent)")
            check(btns == ['この動画だけ', 'この動画以降（3 本）', 'この動画以前（5 本）', 'Station すべて（7 本）'], '時計が戻ったところを越える範囲も選べる（%s）' % btns)
            page.check('#fixStop')
            page.fill('#fixTime', 'きのう')
            check(page.evaluate("[...document.querySelectorAll('.fixbtns button')].every(b => b.disabled)") and 'の形で入れてください' in page.inner_text('#fixOff'),
                  '読めない日時では、ボタンを押せない')
            page.fill('#fixTime', '2024/01/11 09:30')
            page.click('button[data-fix="before"]')
            page.wait_for_function("document.getElementById('toast').textContent.includes('補正 +2547 日 5:30:00 を入れました')")
            check('BSN0762 の 2 本（IMG_0004 から IMG_0005）' in page.inner_text('#toast'), '「この動画以前」で、時計が戻ったところまでの動画に同じ補正が入る')
            got = [page.evaluate(cellof, ['BSN0762', n]) for n in ('IMG_0003', 'IMG_0004', 'IMG_0005', 'IMG_0006')]
            check(got == [['2023-12-24T22:30:00Z', 0], ['2023-12-23T05:35:00Z', 4], ['2024-01-11T09:30:00Z', 4], ['2017-02-10T09:00:00Z', 0]],
                  '補正を入れた動画だけ、一覧の値が変わる（%s）' % got)
            cls = page.evaluate("(() => { const i = TM.S.view.findIndex(k => TM.S.rows[k].stem === 'IMG_0005'); const el = document.querySelector('.row[data-v=\"' + i + '\"] .dtc'); return [el.className, getComputedStyle(el).fontWeight]; })()")
            check(cls[0] == 'dtc plan fix' and int(cls[1]) >= 600, '書き換える値は、青い斜めの太い字で出る（%s）' % cls)
            page.wait_for_function("document.querySelector('#dtfix') && document.querySelector('#dtfix').innerText.includes('同期で書く値')")
            ftext = page.inner_text('#dtfix')
            check('いまの CSV の値' in ftext and '2024-01-11T09:30:00Z' in ftext and 'この動画の修正を取り消す' in ftext
                  and 'BSN0762 の修正をすべて取り消す（2 本）' in ftext, '修正を入れた動画の詳細に、いまの CSV の値と、同期で書く値が出る')
            page.screenshot(path=os.path.join(out, '21_dtfix.png'))
            page.click('#btnUndo')
            page.wait_for_function("document.getElementById('toast').textContent.includes('日時の修正を元に戻しました')")
            got = [page.evaluate(cellof, ['BSN0762', n]) for n in ('IMG_0004', 'IMG_0005')]
            check(got == [['2017-01-01T00:05:00Z', 0], ['2017-01-20T04:00:00Z', 0]], '「元に戻す」で、入れた補正が消える（%s）' % got)
            # 正とするファイルをまとめて選ぶ
            page.click('#stationList .st[data-st="-1"]')
            page.check('#fMismatch')
            page.wait_for_timeout(300)
            pk = "TM.S.rows.filter(r => r.flags & 12).map(r => r.stem + ':' + r.pk)"
            page.select_option('#bulkPick', 'largest')
            page.wait_for_selector('#modalBox button.primary')
            msg = page.inner_text('#modalBox')
            check('サイズ違いと場所内の重複の 4 本（2 Station）' in msg and '「サイズが大きいほう」を正とします' in msg,
                  'いくつもの Station にまたがるときは、確かめてから選ぶ（%s）' % msg.split('\n')[0])
            page.click('#modalBox button.primary')
            page.wait_for_function("document.getElementById('toast').textContent.includes('正としました')")
            got = page.evaluate(pk)
            check(got == ['IMG_0201:0', 'IMG_0101:0', 'IMG_0102:1', 'IMG_0103:1'] and page.locator('.cell .pk').count() == 4
                  and page.input_value('#bulkPick') == '', 'サイズが大きいほうを、まとめて正とできる。選んだ保存場所に「正」の印が出る（%s）' % got)
            saved = sorted(a[12] for a in c.get('/api/items?season=' + NS)[1]['items'] if a[4] & 12)
            check(saved == [0, 0, 1, 1], 'まとめて選んだ「正とするファイル」が保存される（%s）' % saved)
            page.screenshot(path=os.path.join(out, '22_bulk_pick.png'))
            page.click('#stationList .st >> text=BSN0870')
            page.wait_for_timeout(300)
            page.select_option('#bulkPick', 'src:hdd')
            page.wait_for_function("document.getElementById('toast').textContent.includes('「HDD のファイル」を正としました')")
            got = page.evaluate(pk)
            check(page.is_hidden('#modal') and got == ['IMG_0201:0', 'IMG_0101:0', 'IMG_0102:0', 'IMG_0103:0']
                  and '2 本で「HDD のファイル」を正としました（すでに同じ選択の 1 本はそのまま）' in page.inner_text('#toast'),
                  '1 つの Station の中なら、確認なしで保存場所を正とできる（%s）' % got)
            page.click('#btnUndo')
            page.wait_for_function("document.getElementById('toast').textContent.includes('元に戻しました')")
            check(page.evaluate(pk) == ['IMG_0201:0', 'IMG_0101:0', 'IMG_0102:1', 'IMG_0103:1'], '「元に戻す」で、まとめて選ぶ前の選択に戻る')
            page.click('#stationList .st[data-st="-1"]')
            # 設定の窓に、野帳の場所がある
            page.click('#btnSettings')
            page.wait_for_selector('#setNotes')
            check(page.input_value('#setNotes') == os.path.dirname(nt['notes']) and page.input_value('#setNotesType') == '', '設定の窓に、野帳の場所と Type の欄がある')
            page.click('#modalBox [data-act="cancel"]')
            # 同期で、日時の修正を CSV に書く
            page.click('#btnExport')
            page.wait_for_selector('#syDtfix')
            box = page.inner_text('#exSyncBox')
            check(page.is_checked('#syDtfix') and 'すでにある行 4 本（5 行、1 Station）、これから行を足す動画 2 本' in box
                  and 'BSN0734 の +2473 日 12:17:00 が 4 本' in box and '日時の修正で DateTimeCorrected を書き換える 4 本（5 行）' in page.inner_text('#syCsvN'),
                  '同期の窓に、日時の修正で書き換える本数と内訳が出る')
            page.click('button[data-ex="sync"]')
            page.wait_for_selector('#exSyncConfirm')
            check('日時の修正: すでにある行 4 本（5 行、1 Station）' in page.inner_text('#exSyncConfirm') and '5 行を書き換えます' in page.inner_text('#exSyncConfirm'),
                  '同期の確認に、日時の修正で書き換える行数が出る')
            page.click('button[data-ex="sync-go"]')
            page.wait_for_function("document.getElementById('exSyncOut').innerText.includes('同期が終わりました')", timeout=60000)
            outt = page.inner_text('#exSyncOut')
            check('日時の修正: 4 本（5 行）の DateTimeCorrected を書き換えました' in outt and '日時の修正どおりになっていない' not in outt
                  and 'CSV で書き換えた行の記録' in outt and '書き込む前の CSV の控え' in outt, '同期の結果に、書き換えた行数と、控え、書き換えた行の記録が出る')
            body = open(nt['csv'], encoding='cp932').read()
            check(',BSN0734,IMG_0001.AVI,2017-01-01T00:02:00Z,2023-10-10T12:19:00Z,' in body
                  and ',BSN0734,IMG_0005.AVI,2017-04-24T23:51:00Z,2024-02-01T12:08:00Z,' in body
                  and ',BSN0762,IMG_0004.AVI,2017-01-01T00:05:00Z,2017-01-01T00:05:00Z,' in body,
                  'CSV の DateTimeCorrected が、行ごとの DateTime に補正を足した値になる（DateTime と、ほかの Station は変わらない）')
            page.screenshot(path=os.path.join(out, '23_sync_dtfix.png'), full_page=True)
            page.keyboard.press('Escape')
            page.wait_for_function("TM.S.rows.some(r => r.nw === 2)")
            got = page.evaluate(cellof, ['BSN0734', 'IMG_0001'])
            check(got == ['2023-10-10T12:19:00Z', 2], '書き終えた値は、同期で入れた値として出る（%s）' % got)
            page.click('#btnNotes')
            page.wait_for_selector('.ntsum')
            check('合っている 3' in page.inner_text('.ntsum') and '確認が必要 1' in page.inner_text('.ntsum'), '書いたあとに照らし直すと、合っている Station が増える')
            page.keyboard.press('Escape')
            # この節の試験用の動画は再生できないデータなので、読み込みの失敗は数えない
            logs[n_logs:] = [ln for ln in logs[n_logs:] if 'Failed to load resource' not in ln and not ln.startswith('http ')]
            for ln in logs:
                print('console', ln)
            check(not [ln for ln in logs if 'pageerror' in ln or ln.startswith('error')], 'ブラウザのエラーがない')
            b.close()
    finally:
        try:
            c.post('/api/quit', {})
        except OSError:
            pass
        proc.wait(timeout=10)
        shutil.rmtree(base, ignore_errors=True)
    print('\n%d problem(s)' % len(problems))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
