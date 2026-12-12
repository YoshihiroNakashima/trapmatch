# -*- coding: utf-8 -*-
"""設定、走査、照合、作業状態（SQLite）、書き出し。"""
import csv
import json
import ntpath
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
import unicodedata
import uuid
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import tm_csv
import tm_media
import tm_notes

VERSION = '0.9.1'

# 状態のビット
F_MISSING = 1    # 欠け（一部の保存場所にしかない）
F_CSVONLY = 2    # CSV のみ（どのフォルダにも動画がない）
F_SIZE = 4       # サイズ違い（拡張子が同じなのにサイズが異なる）
F_DUP = 8        # 場所内の重複
F_EXTDIFF = 16   # 拡張子違い（保存場所のあいだで拡張子が異なる）
F_CSVEXT = 32    # CSV の拡張子が実ファイルと違う（読み込み時に計算）
F_ZERO = 64      # サイズ 0 のファイルがある
F_DELETED = 128  # 削除済み（CSV の行の DeleteFlag がすべて TRUE で、どのフォルダにも動画がない）。不一致ではない
F_NEEDS = F_MISSING | F_CSVONLY | F_SIZE | F_DUP | F_ZERO   # 判断が必要な状態

# CSV の Species 列の区分（1 本の動画に行が複数あれば、区分を足し合わせる）
SP_NA, SP_ADD, SP_OTHERS = 1, 2, 4
# CSV の DeleteFlag 列の区分
DF_FALSE, DF_TRUE, DF_OTHER = 1, 2, 4


def species_code(value):
    """Species の値を、NA（空欄を含む）、Add、それ以外（種名）に分ける。"""
    v = (value or '').strip().casefold()
    if v in ('', 'na'):
        return SP_NA
    return SP_ADD if v == 'add' else SP_OTHERS


def delflag_code(value):
    """DeleteFlag の値を、TRUE、FALSE、それ以外（空欄や NA）に分ける。"""
    v = (value or '').strip().casefold()
    if v in ('true', 't', '1', 'yes'):
        return DF_TRUE
    return DF_FALSE if v in ('false', 'f', '0', 'no') else DF_OTHER


def csv_tags(cj, csv_meta):
    """動画の CSV の行から、(Species の区分, DeleteFlag の区分) を返す。列がなければ 0。

    0.4.0 以前の走査結果には区分の記録がないので、記録してある行（3 行まで）から求める。
    """
    if not cj:
        return 0, 0
    if 'sp' in cj:
        return cj.get('sp', 0), cj.get('df', 0)
    cols = [h.strip().casefold() for h in (csv_meta or {}).get('header', [])]
    i_sp = cols.index('species') if 'species' in cols else -1
    i_df = cols.index('deleteflag') if 'deleteflag' in cols else -1
    sp = df = 0
    for r in cj.get('rows') or []:
        if 0 <= i_sp < len(r):
            sp |= species_code(r[i_sp])
        if 0 <= i_df < len(r):
            df |= delflag_code(r[i_df])
    return sp, df

def csv_dtc(cj, csv_meta):
    """動画の CSV の行の DateTimeCorrected。行が複数あって値が違えば「 / 」で並べる。列がないか空欄なら ''。

    0.5.0 より前の走査結果には記録がないので、記録してある行（3 行まで）から求める。
    """
    if not cj:
        return ''
    if 'dtc' in cj:
        return ' / '.join(cj['dtc'])
    cols = [h.strip().casefold() for h in (csv_meta or {}).get('header', [])]
    i = cols.index('datetimecorrected') if 'datetimecorrected' in cols else -1
    vals = []
    for r in cj.get('rows') or []:
        v = r[i].strip() if 0 <= i < len(r) else ''
        if v and v not in vals:
            vals.append(v)
    return ' / '.join(vals)


STATE_LABELS = [
    (F_MISSING, '欠け'), (F_CSVONLY, 'CSV のみ'), (F_SIZE, 'サイズ違い'), (F_DUP, '場所内の重複'),
    (F_EXTDIFF, '拡張子違い'), (F_CSVEXT, 'CSV の拡張子違い'), (F_ZERO, 'サイズ 0'),
    (F_DELETED, '削除済み'),
]
DECISION_LABELS = {'': '未判断', 'keep': '残す', 'delete': '削除する', 'except': '例外として残す'}
DECISIONS = ('', 'keep', 'delete', 'except')

# CSV に足す行の、列ごとの既定値。列名は大文字と小文字を区別せずに CSV の見出しと照らし、
# CSV にない列は無視する。Season、Station、File、DateTime はここでは扱わない（別に決まる）。
# ここにない列は空欄になる。設定（add_defaults）で変えられる。
# 値の中の {Season} は Season 名に、{Folder} はその動画（Station）の Season フォルダの名前に置き換わる。
# Season フォルダの名前は、N250102_P01 のように Season 名の後ろに文字が付いていることがある。
ADD_ROW_DEFAULTS = {
    'Season_sub_folder': '{Folder}',
    'DeleteFlag': 'FALSE', 'Pass': 'TRUE', 'Star': 'FALSE', 'Remarks': 'NA', 'PassCount': '0',
    'Indep': 'TRUE', 'LeftCens': 'FALSE', 'RightCens': 'FALSE',
    'StartTime': '999.9', 'EndTime': '999.9', 'Species': 'Add',
}
MAX_ADD_DEFAULTS = 100

DTC_MODES = ('same', 'prev', 'na')

# 野帳の、はじめの場所（研究室の Box。「保存場所と設定」で変えられる）
NOTES_DEFAULT = os.path.join('~', 'Box', 'nakashima.yoshihiro', '森林動物共有', '14_最新のカメラデータ', '野帳写し.xlsx')

DEFAULT_SETTINGS = {
    'ignore_ext': True,
    'exts': ['avi', 'mp4', 'mov'],
    'auto_next': True,
    'autoplay': True,
    'embedded_tz': 'asis',   # 'asis': 記録されたままの時刻 / 'utc': UTC とみなして PC の時刻帯に直す
    # CSV に足す行の DateTime の取得元
    #   'mtime':          ファイルの更新日時（既定。動画を開かない。走査のときに読んだ値を使う）
    #   'embedded_mtime': 動画を開いて、埋め込まれた撮影日時を読む。なければファイルの更新日時
    #   'embedded':       動画を開いて、埋め込まれた撮影日時を読む。なければ NA
    'dt_source': 'mtime',
    # CSV に足す行の DateTimeCorrected（カメラの時計のずれを直した日時）の入れ方
    #   'same': 動画の日時のまま（DateTime と同じ値。既定。動画の日時は、Season を開いたときに自動で読む）
    #   'prev': 同じ Station で一つ前の動画の補正（DateTimeCorrected と DateTime の差）を適用する
    #   'na':   あとで入力する（NA を入れる）
    # Station ごとに選んだ入れ方があれば、そちらを使う。ここは、選んでいない Station に使う入れ方
    'dtc_mode': 'same',
    'add_defaults': dict(ADD_ROW_DEFAULTS),   # CSV に足す行の、列ごとの既定値
    # CSV にしかない動画（どの保存場所にも動画がない）を「残す」と判断した行に付ける印。
    # mark_cols の列名を順に CSV の見出しと照らし、最初に見つかった列に書く。mark_text が空なら付けない。
    'mark_text': 'csvのみ',
    'mark_cols': ['Note', 'Remarks'],
    # Season 名を、先頭の英字 1 文字と数字 6 桁（N250102 など）だけで照合する。
    # N250102_P01 と N250102_P02 のようなフォルダは、どちらも N250102 としてまとめて扱う。
    'season_prefix': True,
    # 「CSV に行を追加する」で、動画があることを確かめる保存場所。auto は、名前に NAS を含む保存場所
    'csv_add_source': 'auto',
    # 「削除する」と判断した動画の移動先（退避先）。HDD をボリューム名で探し、その直下のフォルダに入れる。
    # backup_volume には、ボリューム名の代わりに場所（E:\\ など）も書ける
    'backup_volume': 'T03H05',
    'backup_folder': 'DeleteBackup',
    'ext_ref': 'auto',       # CSV の拡張子をそろえる基準の保存場所（'auto' は優先順）
    'ffmpeg': '',
    # 野帳（カメラの設置と回収の日時を記録した Excel のブック）の場所。ブックの入っているフォルダでもよい。
    # 「~」は、利用者のホームフォルダ。動画の日時を、野帳の訪問の日時と照らすのに使う（読むだけで、書き換えない）
    'notes_path': NOTES_DEFAULT,
    # 野帳の Type の列のうち、照らす対象にするもの。空なら、Season の名前の先頭の英字（N240128 なら N）
    'notes_type': '',
}

# 同期のときに、動画がどの保存場所にあるか（HDD はボリューム名、NAS はドライブ文字）を CSV に書く。
# 列の名前は保存場所ごとに決める（はじめは保存場所の名前と同じ。HDD と NAS）。列がなければ CSV の右端に足す。
# その保存場所に動画がないと分かった行には PLACE_ABSENT を書く（まだ同期していない行は空欄のまま）。
PLACE_ABSENT = 'NA'
# 保存場所の列には使えない名前（CSV のほかの列。書き込むと、その列の内容を壊す）
RESERVED_COLS = frozenset(x.casefold() for x in (
    'Season', 'Season_sub_folder', 'Station', 'File', 'DateTime', 'DateTimeCorrected', 'DateTimeIsOk',
    'DateTimeChange', 'DeleteFlag', 'Pass', 'Star', 'Remarks', 'Note', 'PassCount', 'Indep', 'LeftCens',
    'RightCens', 'StartTime', 'EndTime', 'Species'))


def clean_place_col(value):
    """保存場所の列の名前を整える。使えない文字（区切り、引用符、改行）は除く。"""
    return re.sub(r'[,"\t\r\n\x00]', '', str(value or '')).strip()[:40]


def check_place_cols(sources):
    """保存場所の列の名前が使えるかを確かめる。使えなければ ValueError。"""
    seen = {}
    for s in sources or []:
        if not isinstance(s, dict) or s.get('type') != 'folder' or not isinstance(s.get('col'), str):
            continue
        col = clean_place_col(s['col'])
        if not col:
            continue
        if col.casefold() in RESERVED_COLS:
            raise ValueError('「%s」は CSV のほかの列の名前なので、保存場所を書く列には使えません。'
                             '別の名前にしてください。' % col)
        if col.casefold() in seen:
            raise ValueError('保存場所を書く列の名前「%s」が、2 つの保存場所で重なっています。' % col)
        seen[col.casefold()] = True


# 初めて起動したときに登録しておく保存場所。NAS は 2 台のサーバーに分かれているので、場所を 2 つ持つ
# （Season はどちらか一方にある。1 回の走査で両方を探す）。HDD と CSV の場所は、利用者が入力する。
NAS_DEFAULT_PATHS = ['Y:\\PRM_N', 'Z:\\BOSO\\MOVIE\\PRM_N']
DEFAULT_SOURCES = [
    {'id': 'hdd', 'name': 'HDD', 'type': 'folder', 'paths': []},
    {'id': 'nas', 'name': 'NAS', 'type': 'folder', 'paths': list(NAS_DEFAULT_PATHS)},
    {'id': 'csv', 'name': 'CSV', 'type': 'csv', 'path': ''},
]

# CSV の File 列にあっても照合の対象にしない拡張子
NON_VIDEO_EXTS = {
    'jpg', 'jpeg', 'png', 'gif', 'bmp', 'tif', 'tiff', 'heic', 'txt', 'csv', 'tsv', 'xlsx', 'xls',
    'json', 'xml', 'db', 'ini', 'log', 'pdf', 'zip', 'wav', 'mp3', 'thm',
}

DEFAULT_DT_FORMAT = '%Y/%m/%d %H:%M:%S'

DT_SOURCES = ('mtime', 'embedded_mtime', 'embedded')

# NAS やOS が作る管理用のフォルダ（Synology の @eaDir、#recycle など）は読まない
SKIP_DIR_PREFIXES = ('@', '.', '$', '#recycle', '#snapshot')
# ドライブの直下を親フォルダにしたときに見える、Windows の管理用フォルダ
SKIP_DIR_NAMES = {'system volume information', 'recovery', 'config.msi', 'found.000', 'msdownld.tmp'}


def skip_dir(name):
    low = name.lower()
    return low.startswith(SKIP_DIR_PREFIXES) or low in SKIP_DIR_NAMES


def natural_key(s):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r'(\d+)', s)]


def basename_any(p):
    return re.split(r'[\\/]', p)[-1]


def ext_of(name):
    return os.path.splitext(name)[1][1:]


def split_name(name, exts):
    """(名前, 拡張子)。対象の拡張子でなければ、全体を名前として扱う。"""
    base, e = os.path.splitext(name)
    if e[1:].lower() in exts:
        return base, e[1:]
    return name, ''


def make_key(station, name, ignore_ext, exts):
    """照合キー。(キー, 表示する名前, 拡張子) を返す。"""
    name = name.strip()
    stem, ext = split_name(name, exts)
    st = station.strip().casefold()
    if ignore_ext:
        return st + '\t' + stem.casefold(), stem, ext
    return st + '\t' + name.casefold(), name, ext


def season_path(path, season):
    """CSV の場所に書かれた {Season} を Season 名に置き換える（Season ごとに CSV が分かれている場合）。"""
    return re.sub(r'\{season\}', lambda m: season, path, flags=re.I)


def now_text():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def stamp():
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def safe_name(s):
    return re.sub(r'[^0-9A-Za-z_\-぀-ヿ一-鿿]+', '_', s.strip()) or '_'


# ---------------------------------------------------------------- 日時の書式

_DT_UNPADDED = re.compile(r'^\d{4}/\d{1,2}/\d{1,2} \d{1,2}:\d{2}(:\d{2})?$')
_DT_KNOWN = [
    (re.compile(r'^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}$'), '%Y/%m/%d %H:%M:%S'),
    (re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$'), '%Y-%m-%d %H:%M:%S'),
    (re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$'), '%Y-%m-%dT%H:%M:%SZ'),
    (re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$'), '%Y-%m-%dT%H:%M:%S'),
    (re.compile(r'^\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}$'), '%Y:%m:%d %H:%M:%S'),
    (re.compile(r'^\d{4}/\d{2}/\d{2} \d{2}:\d{2}$'), '%Y/%m/%d %H:%M'),
    (re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$'), '%Y-%m-%d %H:%M'),
]


def detect_dt_format(samples):
    """CSV の既存の DateTime の値から書式を決める。"""
    counts = {}
    unpadded = 0
    unpadded_sec = 0
    for s in samples:
        s = s.strip()
        if not s or s.upper() == 'NA':
            continue
        hit = None
        for rx, fmt in _DT_KNOWN:
            if rx.match(s):
                hit = fmt
                break
        if hit:
            counts[hit] = counts.get(hit, 0) + 1
        elif _DT_UNPADDED.match(s):
            unpadded += 1
            if s.count(':') == 2:
                unpadded_sec += 1
    if unpadded:
        # 「2026/1/5 9:05:21」のような 0 埋めのない書式（Excel で保存した CSV など）
        slash_sec = counts.get('%Y/%m/%d %H:%M:%S', 0) + unpadded_sec
        slash_nosec = counts.get('%Y/%m/%d %H:%M', 0) + (unpadded - unpadded_sec)
        return 'unpadded/sec' if slash_sec >= slash_nosec else 'unpadded/nosec'
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    return DEFAULT_DT_FORMAT


def format_dt(dt, fmt):
    if fmt == 'unpadded/sec':
        return '%d/%d/%d %d:%02d:%02d' % (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    if fmt == 'unpadded/nosec':
        return '%d/%d/%d %d:%02d' % (dt.year, dt.month, dt.day, dt.hour, dt.minute)
    return dt.strftime(fmt or DEFAULT_DT_FORMAT)


# ---------------------------------------------------------------- 設定と保存先

# 設定の形の版。5: 0.5.0 で、保存場所が場所を複数持てるようになった。
# 6: 0.8.0 で、足す行の DateTimeCorrected の既定を「動画の日時のまま」にした
# 7: 0.8.2 で、足す行の DateTime の既定を「ファイルの更新日時（動画を開かない）」にした
CFG_VERSION = 7


def int_or(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def clean_path(p):
    p = str(p or '').strip().strip('"')
    if re.match(r'^[A-Za-z]:$', p):
        p += '\\'       # 「E:」だけだと Windows では別の意味になるため、ドライブの直下にする
    if p:
        p = os.path.normpath(p)    # Windows では E:/PRM_N を E:\PRM_N にそろえる
    return p


def _same_path(a, b):
    return a.replace('/', '\\').rstrip('\\').casefold() == b.replace('/', '\\').rstrip('\\').casefold()


def migrate_nas_paths(sources):
    """NAS の場所が既定の 1 つ目（Y:\\PRM_N）だけの設定に、2 つ目（Z:\\BOSO\\MOVIE\\PRM_N）を足す。

    2 つ目がすでにどこかの保存場所に登録されていれば、何もしない。
    """
    first, second = NAS_DEFAULT_PATHS
    if any(_same_path(p, second) for s in sources for p in s.get('paths', [])):
        return
    for s in sources:
        if s['type'] == 'folder' and len(s.get('paths', [])) == 1 and _same_path(s['paths'][0], first):
            s['paths'].append(second)
            return


def roots(src):
    """フォルダ型の保存場所の場所（1 つとは限らない）。"""
    if src.get('paths'):
        return list(src['paths'])
    return [src['path']] if src.get('path') else []


def root_of(src, f):
    """ファイルの情報から、そのファイルがある保存場所の場所を返す（0.4.0 以前の走査結果は、最初の場所）。"""
    ps = roots(src)
    i = f[5] if len(f) > 5 else 0
    return ps[i] if 0 <= i < len(ps) else (ps[0] if ps else '')


def source_brief(s):
    """走査結果に記録する保存場所の情報。"""
    d = {'id': s['id'], 'name': s['name'], 'type': s['type'], 'path': s['path'],
         'readonly': s.get('readonly', False)}
    if s['type'] == 'folder':
        d['paths'] = roots(s)
    return d


class Store(object):
    def __init__(self, data_dir):
        self.data_dir = os.path.abspath(data_dir)
        for sub in ('seasons', 'exports', 'logs'):
            os.makedirs(os.path.join(self.data_dir, sub), exist_ok=True)
        self.lock = threading.RLock()
        self.cfg_path = os.path.join(self.data_dir, 'config.json')
        self.cfg = self._load()

    def _load(self):
        # 設定がまだないとき: 既定の保存場所（HDD、NAS、CSV）を登録した状態から始める
        cfg = self.normalize({'sources': DEFAULT_SOURCES, 'settings': {'cfg_version': CFG_VERSION}})
        if os.path.isfile(self.cfg_path):
            try:
                with open(self.cfg_path, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
                cfg = self.normalize(raw)
            except (OSError, ValueError):
                pass
        return cfg

    @staticmethod
    def normalize(raw):
        out = {'sources': [], 'settings': json.loads(json.dumps(DEFAULT_SETTINGS))}
        seen = set()
        for s in (raw.get('sources') or []):
            if not isinstance(s, dict):
                continue
            typ = s.get('type')
            if typ not in ('folder', 'csv'):
                continue
            sid = str(s.get('id') or '')
            if not re.match(r'^[A-Za-z0-9_]{1,24}$', sid) or sid in seen:
                sid = 's' + uuid.uuid4().hex[:8]
            seen.add(sid)
            # フォルダ型は、場所を複数持てる（NAS が 2 台のサーバーに分かれている場合など）。
            # paths のリストか、path に 1 行 1 つで書く。path には最初の場所を入れておく
            raw_paths = str(s.get('path') or '').split('\n')
            if isinstance(s.get('paths'), list) and len(raw_paths) == 1 and (
                    'path' not in s or clean_path(raw_paths[0]) == clean_path((s['paths'] or [''])[0])):
                raw_paths = s['paths']      # path が書き換えられていれば（複数行を含む）、path のほうを使う
            paths = []
            for x in raw_paths:
                x = clean_path(x)
                if x and not any(os.path.normcase(x) == os.path.normcase(y) for y in paths):
                    paths.append(x)
            if typ == 'csv':
                paths = paths[:1]
            name = str(s.get('name') or '').strip() or ('CSV' if typ == 'csv' else 'フォルダ')
            src = {
                'id': sid, 'name': name[:40], 'type': typ, 'path': paths[0] if paths else '',
                'enabled': bool(s.get('enabled', True)), 'readonly': bool(s.get('readonly', False)),
            }
            if typ == 'folder':
                src['paths'] = paths[:8]
                # 同期のときに、この保存場所のどこに動画があるかを書く CSV の列名。空なら書かない。
                # 項目がない設定（0.5.0 より前に保存したもの）では、保存場所の名前を使う
                col = clean_place_col(s['col'] if isinstance(s.get('col'), str) else name)
                if col.casefold() in RESERVED_COLS or any(
                        col.casefold() == x.get('col', '').casefold() for x in out['sources'] if col):
                    col = ''
                src['col'] = col
            out['sources'].append(src)
        st = raw.get('settings') or {}
        o = out['settings']
        if int_or(st.get('cfg_version'), 0) < 5:
            # 0.4.0 以前に保存された設定: NAS の場所が Y:\PRM_N だけなら、もう 1 台のサーバーの場所を足す
            migrate_nas_paths(out['sources'])
        o['cfg_version'] = CFG_VERSION
        for k in ('ignore_ext', 'auto_next', 'autoplay'):
            if k in st:
                o[k] = bool(st[k])
        exts = st.get('exts')
        if isinstance(exts, str):
            exts = re.split(r'[\s,;、]+', exts)
        if isinstance(exts, list):
            cleaned = []
            for e in exts:
                e = str(e).strip().lstrip('.').lower()
                if re.match(r'^[a-z0-9]{1,8}$', e) and e not in cleaned:
                    cleaned.append(e)
            if cleaned:
                o['exts'] = cleaned
        if st.get('embedded_tz') in ('asis', 'utc'):
            o['embedded_tz'] = st['embedded_tz']
        if st.get('dt_source') in DT_SOURCES:
            o['dt_source'] = st['dt_source']
        if int_or(st.get('cfg_version'), 0) in (5, 6) and st.get('dt_source') == 'embedded_mtime':
            # 0.5.0 から 0.8.1 で保存した設定は、既定が「埋め込まれた撮影日時、なければ更新日時」だった。使っている
            # カメラの動画には撮影日時が入っておらず、動画を開くのが空振りになるので、0.8.2 からは「ファイルの更新日時」を
            # 既定にした。一度だけそちらに直す（0.8.2 で選び直した値は、そのまま使う）
            o['dt_source'] = 'mtime'
        if st.get('dtc_mode') in DTC_MODES:
            o['dtc_mode'] = st['dtc_mode']
        if int_or(st.get('cfg_version'), 0) == 5 and st.get('dtc_mode') == 'na':
            # 0.6.0、0.7.0 で保存した設定は、既定が「あとで入力する」だった。0.8.0 からは、動画の日時を自動で読んで
            # 入れるのを既定にしたので、一度だけ「動画の日時のまま」に直す（0.8.0 で選び直した値は、そのまま使う）
            o['dtc_mode'] = 'same'
        # 設定に項目がなければ（以前の版の設定など）組み込みの既定値を使う。空の指定は「既定値なし」。
        # season_prefix の項目がない設定は、0.2.0 以前に保存されたもの
        o['add_defaults'] = clean_add_defaults(st['add_defaults'], migrate='season_prefix' not in st) \
            if 'add_defaults' in st else dict(ADD_ROW_DEFAULTS)
        if isinstance(st.get('season_prefix'), bool):
            o['season_prefix'] = st['season_prefix']
        if st.get('csv_add_source') in [x['id'] for x in out['sources'] if x['type'] == 'folder']:
            o['csv_add_source'] = st['csv_add_source']
        if isinstance(st.get('mark_text'), str):
            t = st['mark_text'].strip()
            if len(t) <= 100 and not any(c in t for c in '\r\n\x00'):
                o['mark_text'] = t                       # 空にすると、印を付けない
        mc = st.get('mark_cols')
        if isinstance(mc, str):
            mc = re.split(r'[,;、\n]+', mc)
        if isinstance(mc, list):
            names = []
            for x in mc:
                x = str(x).strip()
                if x and len(x) <= 100 and not any(x.casefold() == y.casefold() for y in names):
                    names.append(x)
            o['mark_cols'] = names[:10]
        if isinstance(st.get('backup_volume'), str):
            v = st['backup_volume'].strip().strip('"')
            if len(v) <= 260 and not any(c in v for c in '\r\n\x00'):
                o['backup_volume'] = v
        if isinstance(st.get('notes_path'), str):
            o['notes_path'] = st['notes_path'].strip().strip('"')
        if isinstance(st.get('notes_type'), str):
            o['notes_type'] = re.sub(r'[^A-Za-z0-9]', '', st['notes_type']).upper()[:8]
        if isinstance(st.get('backup_folder'), str):
            v = st['backup_folder'].strip().strip('"').strip('\\/')
            if v and len(v) <= 100 and not re.search(r'[\\/:*?"<>|\r\n\x00]', v) and v not in ('.', '..'):
                o['backup_folder'] = v
        if isinstance(st.get('ext_ref'), str) and st['ext_ref']:
            o['ext_ref'] = st['ext_ref']
        if isinstance(st.get('ffmpeg'), str):
            o['ffmpeg'] = st['ffmpeg'].strip().strip('"')
        return out

    def config(self):
        with self.lock:
            return json.loads(json.dumps(self.cfg))

    def save(self, raw):
        check_place_cols(raw.get('sources'))
        cfg = self.normalize(raw)
        with self.lock:
            tmp = self.cfg_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.cfg_path)
            self.cfg = cfg
        return self.config()

    def db_path(self, season):
        d = os.path.join(self.data_dir, 'seasons')
        want = safe_name(season) + '.sqlite'
        try:
            for name in os.listdir(d):
                if name.casefold() == want.casefold():
                    return os.path.join(d, name)
        except OSError:
            pass
        return os.path.join(d, want)

    def has_project(self, season):
        return os.path.isfile(self.db_path(season))

    def projects(self):
        out = []
        d = os.path.join(self.data_dir, 'seasons')
        for name in sorted(os.listdir(d)):
            if name.endswith('.sqlite'):
                try:
                    con = sqlite3.connect(os.path.join(d, name))
                    try:
                        row = con.execute("SELECT value FROM meta WHERE key='season'").fetchone()
                        row2 = con.execute("SELECT value FROM meta WHERE key='scanned_at'").fetchone()
                    finally:
                        con.close()
                    if row:
                        out.append({'season': json.loads(row[0]),
                                    'scanned_at': json.loads(row2[0]) if row2 else ''})
                except (sqlite3.Error, ValueError):
                    continue
        return out

    def connect(self, season, create=False):
        path = self.db_path(season)
        if not create and not os.path.isfile(path):
            raise KeyError('この Season はまだ走査されていません: %s' % season)
        con = sqlite3.connect(path, timeout=30)
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=NORMAL')
        if create:
            con.executescript(SCHEMA)
        return con

    def export_dir(self, season):
        d = os.path.join(self.data_dir, 'exports', safe_name(season))
        os.makedirs(d, exist_ok=True)
        return d

    def backup_dir(self):
        return os.path.join(self.data_dir, 'backups')

    def operations_path(self):
        return os.path.join(self.data_dir, 'logs', 'operations.jsonl')

    def log_operation(self, entry):
        """保存場所や CSV を変更した操作を、1 行に 1 件の JSON で記録する。"""
        with self.lock:
            with open(self.operations_path(), 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry, ensure_ascii=False) + '\n')

    def operations(self):
        out = []
        try:
            with open(self.operations_path(), encoding='utf-8') as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        return out


# CSV に行を足したときに DateTimeCorrected へ入れた値の記録（一覧で、新しく入れた日時の色を変えるため）
SCHEMA_ADDED = 'CREATE TABLE IF NOT EXISTS dtc_added(key TEXT PRIMARY KEY, value TEXT, origin TEXT, at TEXT)'
# 日時の修正: 動画ごとの補正（DateTime に足す秒数）。同期で DateTimeCorrected に書くまでの、書く予定の値。
# 照合キーで持つので、走査をやり直しても残る。origin は、どうやって決めたか（JSON）
SCHEMA_FIX = ('CREATE TABLE IF NOT EXISTS dtc_fix(key TEXT PRIMARY KEY, offset INTEGER NOT NULL,'
              ' origin TEXT, at TEXT)')

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, ord INTEGER, station TEXT, stem TEXT,
  mask INTEGER, flags INTEGER, files TEXT, csv TEXT,
  decision TEXT DEFAULT '', memo TEXT DEFAULT '', pick TEXT DEFAULT '', csv_fields TEXT DEFAULT '',
  dt_emb TEXT, dt_kind TEXT, dt_src TEXT, decided_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS gone(
  key TEXT PRIMARY KEY, station TEXT, stem TEXT, decision TEXT, memo TEXT, pick TEXT,
  csv_fields TEXT, decided_at TEXT, gone_at TEXT);
"""


def get_meta(con):
    return {k: json.loads(v) for k, v in con.execute('SELECT key, value FROM meta')}


def set_meta(con, **kw):
    for k, v in kw.items():
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)',
                    (k, json.dumps(v, ensure_ascii=False)))


# ---------------------------------------------------------------- ジョブ

class Job(object):
    def __init__(self, kind, season):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.season = season
        self.state = 'running'
        self.phase = ''
        self.done = 0
        self.total = 0
        self.result = None
        self.error = None
        self.started = time.time()
        self.cancel = False          # 中止の求め（動画のコピーや移動の途中で止めるとき）
        self._lock = threading.Lock()

    def update(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def as_dict(self):
        with self._lock:
            return {'id': self.id, 'kind': self.kind, 'season': self.season, 'state': self.state,
                    'phase': self.phase, 'done': self.done, 'total': self.total,
                    'result': self.result, 'error': self.error, 'cancel': self.cancel,
                    'elapsed': round(time.time() - self.started, 1)}


class JobRunner(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None

    def start(self, kind, season, func):
        with self.lock:
            if self.job is not None and self.job.state == 'running':
                raise RuntimeError('別の処理が実行中です（%s）。終わるまでお待ちください。' % self.job.phase)
            job = Job(kind, season)
            self.job = job

        def run():
            try:
                res = func(job)
                job.update(result=res, state='done')
            except Exception as e:  # noqa: BLE001
                import traceback
                job.update(error='%s' % e, state='error')
                job.trace = traceback.format_exc()

        t = threading.Thread(target=run, name='job-' + kind, daemon=True)
        t.start()
        return job

    def current(self):
        with self.lock:
            return self.job


# ---------------------------------------------------------------- 走査

def list_seasons(cfg):
    """フォルダ型の保存場所の直下にあるフォルダ名（Season の候補）。

    Season 名を先頭だけで照合する設定のときは、N250102_P01 と N250102_P02 を N250102 の 1 つにまとめる。
    """
    by_prefix = bool(cfg['settings'].get('season_prefix', True))
    backup = cfg['settings'].get('backup_folder', '').casefold()     # 退避先のフォルダは Season ではない
    names = {}
    errors = []
    for s in cfg['sources']:
        if s['type'] != 'folder' or not s.get('enabled', True):
            continue
        for root in roots(s):
            try:
                with os.scandir(root) as it:
                    for e in it:
                        try:
                            if e.is_dir() and not skip_dir(e.name) and e.name.casefold() != backup:
                                key = season_key(e.name, by_prefix)
                                names.setdefault(key.casefold(), key)
                        except OSError:
                            continue
            except OSError as err:
                errors.append('%s（%s）: %s' % (s['name'], root, err.strerror or err))
    out = sorted(names.values(), key=natural_key, reverse=True)
    return out, errors


def scan_station(path, exts):
    videos = []
    nontarget = 0
    subdirs = []
    with os.scandir(path) as it:
        for e in it:
            try:
                if e.is_dir():
                    if not skip_dir(e.name):
                        subdirs.append(e.path)
                    continue
                if e.name.startswith('._'):
                    nontarget += 1      # macOS が NAS に作る付属ファイル（._IMG_0001.AVI など）
                elif ext_of(e.name).lower() in exts:
                    st = e.stat()
                    videos.append((e.name, st.st_size, int(st.st_mtime)))
                else:
                    nontarget += 1
            except OSError:
                nontarget += 1
    return videos, nontarget, subdirs


def count_videos_below(path, exts, depth=5):
    """フォルダの中（下の階層を含む）にある動画の本数。想定外の階層の報告用。"""
    n = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_dir():
                        if depth > 0 and not skip_dir(e.name):
                            n += count_videos_below(e.path, exts, depth - 1)
                    elif not e.name.startswith('._') and ext_of(e.name).lower() in exts:
                        n += 1
                except OSError:
                    continue
    except OSError:
        return 0
    return n


def norm_season(season):
    """入力された Season 名を整える（全角の英数字を半角にし、前後の空白を除く）。"""
    return unicodedata.normalize('NFKC', season or '').strip()


_SEASON_PREFIX = re.compile(r'[A-Za-z]\d{6}')


def season_key(name, by_prefix=True):
    """Season を見分ける名前。

    by_prefix のときは、先頭の英字 1 文字と数字 6 桁（N250102 など）だけを使い、その後ろは無視する。
    N250102_P01 も N250102_P02 も N250102 になる。この形で始まらない名前は、全体をそのまま使う。
    """
    s = norm_season(name)
    if by_prefix:
        m = _SEASON_PREFIX.match(s)
        if m:
            return m.group(0)
    return s


def season_dirs(src, season, by_prefix=True):
    """保存場所の直下にある、その Season のフォルダ。(場所の番号, フォルダ名) を、場所の順、名前の自然な順で返す。

    Season 名の後ろに文字が付いたフォルダ（N250102_P01 など）が複数あれば、すべて返す。
    保存場所が場所を複数持つとき（NAS が 2 台に分かれているなど）は、すべての場所を探す。
    """
    cf = season_key(season, by_prefix).casefold()
    out = []
    for ri, root in enumerate(roots(src)):
        names = []
        with os.scandir(root) as it:
            for e in it:
                try:
                    if e.is_dir() and not skip_dir(e.name) and season_key(e.name, by_prefix).casefold() == cf:
                        names.append(e.name)
                except OSError:
                    continue
        names.sort(key=natural_key)
        out.extend((ri, n) for n in names)
    return out


def season_dir_of(f, season):
    """ファイルの情報から、そのファイルが入っている Season フォルダの名前を返す。

    0.2.0 以前の走査結果には記録がないので、そのときは Season 名（当時はフォルダ名と同じ）。
    """
    return f[4] if len(f) > 4 and f[4] else season


def compute_flags(files, cj, nfold, mask, full_mask):
    flags = 0
    folder_mask = mask & ((1 << nfold) - 1)
    if folder_mask == 0:
        # CSV の行の DeleteFlag がすべて TRUE なら、削除した動画の記録であり、不一致ではない
        flags |= F_DELETED if (cj and cj.get('df') == DF_TRUE) else F_CSVONLY
    elif mask != full_mask:
        flags |= F_MISSING
    by_ext = {}
    for fl in files.values():
        if len(fl) > 1:
            flags |= F_DUP
        for f in fl:
            by_ext.setdefault(ext_of(f[0]).lower(), set()).add(f[1])
            if f[1] == 0:
                flags |= F_ZERO
    if any(len(v) > 1 for v in by_ext.values()):
        flags |= F_SIZE
    exts = set(by_ext.keys())
    exts.update(csv_exts(cj))
    if len(exts) > 1:
        flags |= F_EXTDIFF
    return flags


def csv_exts(cj):
    """CSV の行に書かれた拡張子（小文字）と行数。空の拡張子は含めない。"""
    if not cj:
        return {}
    if cj.get('extn'):
        return {e: n for e, n in cj['extn'].items() if e}
    return {cj['ext'].lower(): cj.get('n', 1)} if cj.get('ext') else {}


def current_sources(cfg, season):
    """いまの設定で照合に使う保存場所（フォルダ型すべてと、CSV は最初の 1 つ）。"""
    sources = [s for s in cfg['sources'] if s.get('enabled', True) and s.get('path')]
    folders = [s for s in sources if s['type'] == 'folder']
    csvs = [dict(s, path=season_path(s['path'], season)) for s in sources if s['type'] == 'csv'][:1]
    return folders, csvs


def _source_places(s):
    return roots(s) if s['type'] == 'folder' else [s['path']]


def sources_changed(cfg, meta):
    """走査のあとに、保存場所の登録（どれを使うか、その場所）が変わったか。"""
    folders, csvs = current_sources(cfg, meta['season'])
    now = [(s['id'], s['type'], _source_places(s)) for s in folders + csvs]
    then = [(s['id'], s['type'], _source_places(s)) for s in meta['sources']]
    return now != then


def run_scan(store, season, job, csv_only=False):
    """保存場所を読んで照合し、作業状態に保存する。

    csv_only のときは、フォルダは読まずに前回の走査の結果を使い、CSV だけを読み直す
    （CSV に行を書き足したあとなど）。照合の決まりと保存場所は、前回の走査のときのものを使う。
    """
    cfg = store.config()
    settings = cfg['settings']
    prev_meta = prev_items = None
    if csv_only:
        con = store.connect(season)
        try:
            prev_meta = get_meta(con)
            prev_items = con.execute('SELECT key, station, stem, files FROM items ORDER BY ord').fetchall()
        finally:
            con.close()
        by_prefix = bool(prev_meta.get('season_prefix', False))
        season = prev_meta['season']
    else:
        by_prefix = bool(settings.get('season_prefix', True))
        season = season_key(season, by_prefix)
    if not season:
        raise ValueError('Season を指定してください')
    season_cf = season_key(season, by_prefix).casefold()

    def is_season(value):
        return season_key(value, by_prefix).casefold() == season_cf

    if csv_only:
        exts = set(prev_meta['exts'])
        ignore_ext = bool(prev_meta['ignore_ext'])
        folders = [s for s in prev_meta['sources'] if s['type'] == 'folder']
        csvs = [s for s in prev_meta['sources'] if s['type'] == 'csv']
        if not csvs:
            raise ValueError('CSV が保存場所に登録されていません')
    else:
        exts = set(settings['exts'])
        ignore_ext = bool(settings['ignore_ext'])
        folders, csvs = current_sources(cfg, season)
    used = folders + csvs
    if len(used) < 2:
        raise ValueError('照合には保存場所が 2 つ以上必要です。設定で保存場所を登録してください。')
    for s in folders:
        for root in ([] if csv_only else roots(s)):
            # 場所が複数あるときも、すべてに接続できることを求める（つながっていない場所にある動画を、
            # 「ない」と見誤らないため）
            if not os.path.isdir(root):
                raise ValueError('保存場所「%s」のフォルダが見つかりません: %s\n'
                                 '接続を確かめるか、設定で「対象」のチェックを外してください。' % (s['name'], root))
    for s in csvs:
        if not os.path.isfile(s['path']):
            raise ValueError('保存場所「%s」の CSV が見つかりません: %s' % (s['name'], s['path']))
    bit = {s['id']: i for i, s in enumerate(used)}
    nfold = len(folders)
    full_mask = (1 << len(used)) - 1
    # season_dirs: 保存場所ごとの、この Season のフォルダ名（N250102_P01 と N250102_P02 のように複数のことがある）
    # station_dirs: 保存場所ごとの、Station（小文字にそろえた名前）-> [Season フォルダ名, Station フォルダ名]
    # station_multi: 保存場所ごとの、複数の Season フォルダにある Station の数
    info = {'missing_season': [], 'nontarget': {}, 'exceptions': [], 'files': {}, 'stations': {},
            'season_dirs': {}, 'season_roots': {}, 'station_dirs': {}, 'station_multi': {}}
    tasks = []
    if csv_only:
        # フォルダの情報は、前回の走査の記録をそのまま使う
        info = json.loads(json.dumps(prev_meta.get('info') or info))
        info.setdefault('files', {})
    else:
        job.update(phase='フォルダの一覧を取得中', done=0, total=0)
    spelling = None
    for s in ([] if csv_only else folders):
        info['nontarget'][s['id']] = 0
        info['files'][s['id']] = 0
        info['stations'][s['id']] = 0
        info['station_dirs'][s['id']] = {}
        src_roots = roots(s)
        pairs = season_dirs(s, season, by_prefix)
        info['season_dirs'][s['id']] = [name for _ri, name in pairs]
        # season_roots: (場所の番号, フォルダ名)。場所が複数ある保存場所で、Season がどこにあるかを示す
        info['season_roots'][s['id']] = [[ri, name] for ri, name in pairs]
        if not pairs:
            info['missing_season'].append(s['id'])
            continue
        if spelling is None:
            spelling = season_key(pairs[0][1], by_prefix)   # フォルダの実際の綴り（大文字小文字、全角と半角）
        seen_in = {}
        for ri, dname in pairs:
            with os.scandir(os.path.join(src_roots[ri], dname)) as it:
                for e in it:
                    try:
                        if e.is_dir():
                            if not skip_dir(e.name):
                                tasks.append((s, e.name, e.path, dname, ri))
                                info['station_dirs'][s['id']].setdefault(e.name.casefold(), [dname, e.name, ri])
                                seen_in.setdefault(e.name.casefold(), set()).add((ri, dname))
                        elif ext_of(e.name).lower() in exts:
                            info['exceptions'].append(
                                {'src': s['id'], 'path': e.path, 'kind': 'season', 'count': 1})
                        else:
                            info['nontarget'][s['id']] += 1
                    except OSError:
                        continue
        info['stations'][s['id']] = len(info['station_dirs'][s['id']])
        info['station_multi'][s['id']] = sum(1 for v in seen_in.values() if len(v) > 1)
    if spelling:
        season = spelling

    items = {}

    def get_item(key, station, stem):
        it = items.get(key)
        if it is None:
            it = {'station': station, 'stem': stem, 'files': {}, 'csv': None, 'mask': 0}
            items[key] = it
        return it

    if csv_only:
        # 動画がある動画だけを前回の記録から作る。CSV にしかなかった動画は、CSV を読み直して作り直す
        for key, station, stem, files_json in prev_items:
            fl = json.loads(files_json)
            if not any(fl.values()):
                continue
            it = get_item(key, station, stem)
            it['files'] = fl
            for sid, v in fl.items():
                if v and sid in bit:
                    it['mask'] |= 1 << bit[sid]
    else:
        job.update(phase='動画の一覧を取得中', done=0, total=len(tasks))

    def work(t):
        try:
            return t, scan_station(t[2], exts), None
        except OSError as err:
            return t, None, err

    if tasks:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for n, (t, res, err) in enumerate(ex.map(work, tasks), 1):
                s, stname, spath, dname, ri = t
                if err is not None:
                    info['exceptions'].append(
                        {'src': s['id'], 'path': spath, 'kind': 'error', 'count': 0,
                         'note': '%s' % (err.strerror or err)})
                else:
                    videos, nont, subdirs = res
                    info['nontarget'][s['id']] += nont
                    info['files'][s['id']] += len(videos)
                    for name, size, mtime in videos:
                        key, stem, _ext = make_key(stname, name, ignore_ext, exts)
                        it = get_item(key, stname, stem)
                        it['files'].setdefault(s['id'], []).append([name, size, mtime, stname, dname, ri])
                        it['mask'] |= 1 << bit[s['id']]
                    for sd in subdirs:
                        c = count_videos_below(sd, exts)
                        if c:
                            info['exceptions'].append(
                                {'src': s['id'], 'path': sd, 'kind': 'subdir', 'count': c})
                if n % 5 == 0 or n == len(tasks):
                    job.update(done=n)

    csv_meta = None
    if csvs:
        s = csvs[0]
        job.update(phase='CSV を読み込み中', done=0, total=100)

        def prog(pos, size):
            job.update(done=int(100.0 * pos / max(1, size)))

        st = os.stat(s['path'])
        data = tm_csv.read_season(s['path'], season, prog, match=is_season)
        i_station, i_file, i_dt = data['i_station'], data['i_file'], data['i_dt']
        n_blank = n_nontarget = n_rows = 0
        dt_samples = []
        dtc_samples = []
        station_names = {}
        b = bit[s['id']]
        if not csv_only and data['rows'] and info['missing_season'] == [x['id'] for x in folders]:
            # どのフォルダにもこの Season がないときは、CSV に書かれた綴りを使う
            season = season_key(data['rows'][0][data['i_season']], by_prefix) or season
        # Season 列の綴りと、Season フォルダの名前の列（Season_sub_folder）
        season_names = {}
        cols_cf = [h.strip().casefold() for h in data['header']]
        i_sub = cols_cf.index('season_sub_folder') if 'season_sub_folder' in cols_cf else -1
        i_species = cols_cf.index('species') if 'species' in cols_cf else -1
        i_delflag = cols_cf.index('deleteflag') if 'deleteflag' in cols_cf else -1
        i_dtc = cols_cf.index('datetimecorrected') if 'datetimecorrected' in cols_cf else -1
        station_sub = {}
        station_season = {}
        for fields in data['rows']:
            sname = fields[data['i_season']].strip()
            season_names[sname] = season_names.get(sname, 0) + 1
            station = fields[i_station].strip()
            fname = basename_any(fields[i_file].strip())
            if not station or not fname:
                n_blank += 1
                continue
            if ext_of(fname).lower() in NON_VIDEO_EXTS and ext_of(fname).lower() not in exts:
                n_nontarget += 1
                continue
            key, stem, ext = make_key(station, fname, ignore_ext, exts)
            it = get_item(key, station, stem)
            dt = fields[i_dt].strip() if 0 <= i_dt < len(fields) else ''
            station_names.setdefault(station.casefold(), station)
            # Station ごとの Season 列の綴り（N250102_P01 のように書かれた CSV で、足す行を同じ綴りにするため）
            if station_season.setdefault(station.casefold(), sname) != sname:
                station_season[station.casefold()] = ''
            if 0 <= i_sub < len(fields):
                # Station ごとの Season フォルダ名。行によって違う Station は、決められないので空にする
                sub = fields[i_sub].strip()
                prev = station_sub.setdefault(station.casefold(), sub)
                if prev != sub:
                    station_sub[station.casefold()] = ''
            if it['csv'] is None:
                # sp, df: この動画のすべての行の、Species と DeleteFlag の区分
                # dtc: DateTimeCorrected の値（行によって違えば、違う値を 3 つまで）
                it['csv'] = {'n': 0, 'file': fname, 'ext': ext, 'dt': dt, 'rows': [], 'extn': {}, 'sp': 0, 'df': 0,
                             'dtc': []}
            cj = it['csv']
            cj['n'] += 1
            if 0 <= i_dtc < len(fields):
                v = fields[i_dtc].strip()
                if v and v not in cj['dtc'] and len(cj['dtc']) < 3:
                    cj['dtc'].append(v)
                if v and len(dtc_samples) < 400:
                    dtc_samples.append(v)
            if 0 <= i_species < len(fields):
                cj['sp'] |= species_code(fields[i_species])
            if 0 <= i_delflag < len(fields):
                cj['df'] |= delflag_code(fields[i_delflag])
            cj['extn'][ext.lower()] = cj['extn'].get(ext.lower(), 0) + 1
            if not cj['dt'] and dt:
                cj['dt'] = dt
            if len(cj['rows']) < 3:
                cj['rows'].append(fields)
            it['mask'] |= 1 << b
            n_rows += 1
            if dt and len(dt_samples) < 400:
                dt_samples.append(dt)
        info['files'][s['id']] = n_rows
        # この Season の行に日時が 1 つもないとき（Season がまだ CSV にないなど）は、CSV のほかの行の書式に合わせる
        has_value = lambda xs: any(x.strip() and x.strip().upper() != 'NA' for x in xs)      # noqa: E731
        if not has_value(dt_samples):
            dt_samples = list(data.get('dt_other') or [])
        if not has_value(dtc_samples):
            dtc_samples = list(data.get('dtc_other') or [])
        csv_meta = {
            'path': s['path'], 'size': st.st_size, 'mtime': int(st.st_mtime),
            'encoding': data['encoding'], 'eol': data['eol'], 'delimiter': data['delimiter'],
            'quote_all': data['quote_all'], 'header': data['header'], 'i_season': data['i_season'], 'i_station': i_station,
            'i_file': i_file, 'i_dt': i_dt, 'records': data['records'], 'rows': n_rows,
            'blank': n_blank, 'nontarget': n_nontarget, 'dtfmt': detect_dt_format(dt_samples),
            # DateTimeCorrected の書式（値がなければ DateTime と同じ）
            'dtcfmt': detect_dt_format(dtc_samples) if any(
                x.strip().upper() != 'NA' for x in dtc_samples) else detect_dt_format(dt_samples),
            'malformed': data.get('malformed', 0), 'station_names': station_names,
            # CSV に足す行の Season 列に使う綴り（この Season の行がすべて同じ綴りのときだけ）
            'season_name': list(season_names)[0] if len(season_names) == 1 else '',
            'i_sub': i_sub, 'station_sub': {k: v for k, v in station_sub.items() if v},
            'i_species': i_species, 'i_delflag': i_delflag, 'i_dtc': i_dtc,
            # Season 列の綴りが 1 つでないときに使う、Station ごとの綴り（その Station の行がすべて同じときだけ）
            'station_season': ({k: v for k, v in station_season.items() if v} if len(season_names) > 1 else {}),
        }

    job.update(phase='照合中', done=0, total=len(items))
    ordered = sorted(items.items(), key=lambda kv: (natural_key(kv[1]['station']), natural_key(kv[1]['stem'])))
    for key, it in ordered:
        for fl in it['files'].values():
            fl.sort(key=lambda f: natural_key(f[0]))
        it['flags'] = compute_flags(it['files'], it['csv'], nfold, it['mask'], full_mask)

    if not ordered and not store.has_project(season):
        # 何も見つからない名前（入力違いなど）で、空の作業状態を作らない
        raise ValueError('「%s」という Season の動画は、どの保存場所にも CSV にも見つかりません。'
                         'Season 名を確かめてください。' % season)
    job.update(phase='作業状態を保存中', done=0, total=len(ordered))
    inherit, inherited_from = ({}, [])
    if by_prefix and not csv_only and not store.has_project(season):
        inherit, inherited_from = earlier_decisions(store, season_cf, by_prefix)
    con = store.connect(season, create=True)
    try:
        old = {}
        for r in con.execute('SELECT key, decision, memo, pick, csv_fields, dt_emb, dt_kind, dt_src,'
                             ' decided_at, files, station, stem, id FROM items'):
            old[r[0]] = r
        gone = {r[0]: r for r in con.execute(
            'SELECT key, decision, memo, pick, csv_fields, decided_at FROM gone')}
        # 動画の番号（id）は再走査しても変えない。古い画面から届いた判断が、別の動画に付かないようにするため。
        prev = get_meta(con)
        next_id = max([int(prev.get('next_id') or 1)] + [r[12] + 1 for r in old.values()])
        con.execute('BEGIN')
        con.execute('DELETE FROM items')
        rows = []
        for n, (key, it) in enumerate(ordered):
            files_json = json.dumps(it['files'], ensure_ascii=False, separators=(',', ':'))
            csv_json = json.dumps(it['csv'], ensure_ascii=False, separators=(',', ':')) if it['csv'] else ''
            dec = memo = pick = cf = decided = ''
            dt_emb = dt_kind = dt_src = None
            o = old.pop(key, None)
            if o is not None:
                item_id = o[12]
                dec, memo, pick, cf, decided = o[1] or '', o[2] or '', o[3] or '', o[4] or '', o[8] or ''
                if o[9] == files_json:
                    dt_emb, dt_kind, dt_src = o[5], o[6], o[7]
            else:
                item_id = next_id
                next_id += 1
                if key in gone:
                    g = gone[key]
                    dec, memo, pick, cf, decided = g[1] or '', g[2] or '', g[3] or '', g[4] or '', g[5] or ''
                    con.execute('DELETE FROM gone WHERE key=?', (key,))
                elif key in inherit:
                    g = inherit[key]
                    dec, memo, pick, cf, decided = g[1] or '', g[2] or '', g[3] or '', g[4] or '', g[5] or ''
            rows.append((item_id, key, n, it['station'], it['stem'], it['mask'], it['flags'], files_json,
                         csv_json, dec, memo, pick, cf, dt_emb, dt_kind, dt_src, decided))
        con.executemany(
            'INSERT INTO items(id, key, ord, station, stem, mask, flags, files, csv, decision, memo, pick,'
            ' csv_fields, dt_emb, dt_kind, dt_src, decided_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
        # 走査から消えた動画の判断は、記録として残す
        for key, o in old.items():
            if o[1] or o[2]:
                con.execute('INSERT OR REPLACE INTO gone(key, station, stem, decision, memo, pick,'
                            ' csv_fields, decided_at, gone_at) VALUES(?,?,?,?,?,?,?,?,?)',
                            (key, o[10], o[11], o[1], o[2], o[3], o[4], o[8], now_text()))
        if csv_only:
            # 走査の日時や照合の決まりは変えない。CSV を読み直した日時だけを記録する
            set_meta(con, next_id=next_id, info=info, csv=csv_meta, csv_read_at=now_text())
        else:
            set_meta(con, season=season, scanned_at=now_text(), version=VERSION, next_id=next_id,
                     sources=[source_brief(s) for s in used],
                     ignore_ext=ignore_ext, exts=sorted(exts), info=info, csv=csv_meta,
                     season_prefix=by_prefix, csv_read_at='')
            set_meta(con, inherited_from=inherited_from)      # 引き継ぎの知らせは、次に走査するまで出す
        con.commit()
    finally:
        con.close()
    return {'season': season, 'items': len(ordered)}


def earlier_decisions(store, season_cf, by_prefix):
    """同じ Season に当たる、別の名前の作業状態（N250102_P01 など）にある判断とメモを集める。

    Season 名を先頭だけで照合するようになる前に、フォルダ名のまま走査した分を、初めての走査のときに引き継ぐ。
    元の作業状態は消さない。戻り値は ({動画のキー: 行}, [引き継ぎ元の Season 名])。
    """
    found = {}
    names = []
    for p in store.projects():
        name = p['season']
        if name.casefold() == season_cf or season_key(name, by_prefix).casefold() != season_cf:
            continue
        try:
            con = store.connect(name)
        except (KeyError, OSError, sqlite3.Error):
            continue
        try:
            n = 0
            for r in con.execute("SELECT key, decision, memo, pick, csv_fields, decided_at FROM items"
                                 " WHERE decision != '' OR memo != '' OR pick != '' OR csv_fields != ''"):
                if r[0] not in found:
                    found[r[0]] = r
                    n += 1
            if n:
                names.append(name)
        except sqlite3.Error:
            continue
        finally:
            con.close()
    return found, names


# ---------------------------------------------------------------- 読み出し

def pick_id(sid, f, fl):
    """「これを正とする」で選んだファイルを表す文字列。

    ふつうは「保存場所:ファイル名」。同じ保存場所に同じ名前のファイルが複数あるとき（別の Season フォルダや、
    綴りの違う Station フォルダにある場合）は、「保存場所:Season フォルダ/Station フォルダ/ファイル名」にする。
    """
    if sum(1 for g in fl if g[0] == f[0]) > 1:
        return '%s:%s/%s/%s' % (sid, season_dir_of(f, ''), f[3], f[0])
    return '%s:%s' % (sid, f[0])


def picked_file(files, used, pick):
    """利用者が「これを正とする」で選んだファイル。(保存場所, ファイルの情報) か None。"""
    if not pick:
        return None
    sid, _, name = pick.partition(':')
    where = None
    if '/' in name:
        parts = name.split('/')
        if len(parts) == 3:
            where, name = (parts[0], parts[1]), parts[2]
    for s in used:
        if s['id'] == sid and s['type'] == 'folder':
            for f in files.get(sid) or []:
                if f[0] == name and (where is None or (season_dir_of(f, ''), f[3]) == where):
                    return s, f
    return None


def ref_file(files, used, ext_ref, pick=''):
    """CSV の File と拡張子の基準にするファイル。(保存場所, ファイルの情報) か None。

    利用者が選んだファイルがあればそれを、なければ設定の保存場所、なければ優先順で最初のもの。
    """
    hit = picked_file(files, used, pick)
    if hit is not None:
        return hit
    if ext_ref and ext_ref != 'auto' and files.get(ext_ref):
        for s in used:
            if s['id'] == ext_ref:
                return s, files[ext_ref][0]
    for s in used:
        if s['type'] == 'folder' and files.get(s['id']):
            return s, files[s['id']][0]
    return None


def csvext_rows(files, cj, used, ext_ref, pick=''):
    """拡張子が基準のファイルと違う CSV の行数（0 なら違いなし）。"""
    exts = csv_exts(cj)
    if not exts:
        return 0
    ref = ref_file(files, used, ext_ref, pick)
    if ref is None:
        return 0
    want = ext_of(ref[1][0]).lower()
    return sum(n for e, n in exts.items() if e != want)


def csvext_flag(files, cj, used, ext_ref, pick=''):
    return F_CSVEXT if csvext_rows(files, cj, used, ext_ref, pick) else 0


_DEC_CODE = {'': '', 'keep': 'k', 'delete': 'd', 'except': 'e'}


def load_payload(store, season):
    cfg = store.config()
    ext_ref = cfg['settings'].get('ext_ref', 'auto')
    con = store.connect(season)
    try:
        meta = get_meta(con)
        used = meta['sources']
        csv_meta0 = meta.get('csv')
        stations = []
        st_index = {}
        out = []
        # CSV の値が、入れてある日時の修正どおりになっていれば（CSV をほかの方法で直したあとなど）、その修正は片付ける
        if _settle(con, csv_meta0):
            con.commit()
        src_index = {s['id']: b for b, s in enumerate(used)}
        # これから CSV に行を足す動画の DateTimeCorrected に入る値と、同期で入れた値（一覧で色を変えて出す）
        plan = dtc_plan(con, meta, cfg)[0]
        con.execute(SCHEMA_ADDED)
        entered = dict(con.execute('SELECT key, value FROM dtc_added'))
        for r in con.execute('SELECT id, station, stem, mask, flags, files, csv, decision, memo, pick, key'
                             ' FROM items ORDER BY ord'):
            files = json.loads(r[5])
            cj = json.loads(r[6]) if r[6] else None
            cells = []
            for s in used:
                if s['type'] == 'folder':
                    fl = files.get(s['id'])
                    cells.append([ext_of(fl[0][0]), fl[0][1], len(fl)] if fl else None)
                else:
                    cells.append([cj['ext'], cj['n']] if cj else None)
            si = st_index.get(r[1])
            if si is None:
                si = len(stations)
                st_index[r[1]] = si
                stations.append(r[1])
            sp, df = csv_tags(cj, csv_meta0)
            dtc = csv_dtc(cj, csv_meta0)
            # 区分: 0 = CSV にある値、1 = これから入る値（行を足す動画）、2 = 同期で入れた値、
            #       3 = 動画の日時を読む前で未定、4 = CSV の値を同期で書き換える値（日時の修正）
            new = 0
            if r[0] in plan:
                dtc, new = plan[r[0]]
            elif cj and r[10] in entered and entered[r[10]] in dtc.split(' / '):
                new = 2
            # 「正とするファイル」に選んである保存場所（一覧の列の番号。選んでいなければ -1）
            picked = picked_file(files, used, r[9]) if r[9] else None
            out.append([r[0], si, r[2], r[3], r[4] | csvext_flag(files, cj, used, ext_ref, r[9] or ''),
                        _DEC_CODE.get(r[7] or '', ''), r[8] or '', cells, sp, df, dtc, new,
                        src_index[picked[0]['id']] if picked else -1])
        gone = con.execute('SELECT COUNT(*) FROM gone').fetchone()[0]
    finally:
        con.close()
    csv_meta = meta.get('csv')
    return {
        'season': meta.get('season', season), 'scanned_at': meta.get('scanned_at', ''),
        'sources': [{'id': s['id'], 'name': s['name'], 'type': s['type'], 'path': s['path'],
                     'paths': _source_places(s), 'readonly': s.get('readonly', False),
                     # この Season のフォルダ名（N250102_P01 と N250102_P02 のように複数のことがある）
                     'dirs': (meta.get('info', {}).get('season_dirs') or {}).get(s['id'], []),
                     # この Season があった場所（場所を複数持つ保存場所で、どのサーバーにあるかを示す）
                     'found': season_places(s, meta.get('info', {}))} for s in used],
        'ignore_ext': meta.get('ignore_ext', True), 'exts': meta.get('exts', []),
        # 走査したときに Season 名を先頭だけで照合したか（0.2.0 以前の走査結果は None）
        'season_prefix': meta.get('season_prefix'),
        'inherited_from': meta.get('inherited_from', []),
        'info': meta.get('info', {}),
        'csv': ({'path': csv_meta['path'], 'header': csv_meta['header'], 'rows': csv_meta['rows'],
                 'records': csv_meta['records'], 'blank': csv_meta['blank'],
                 'nontarget': csv_meta['nontarget'], 'dtfmt': csv_meta['dtfmt'],
                 'malformed': csv_meta.get('malformed', 0),
                 'has_dt': csv_meta['i_dt'] >= 0,
                 # Species 列と DeleteFlag 列があるか（一覧に区分を出す）
                 'has_species': any(h.strip().casefold() == 'species' for h in csv_meta['header']),
                 'has_delflag': any(h.strip().casefold() == 'deleteflag' for h in csv_meta['header']),
                 'has_dtc': any(h.strip().casefold() == 'datetimecorrected' for h in csv_meta['header']),
                 # 足す行の DateTimeCorrected の入れ方: Station ごとに選んだもの（Station の小文字 -> 入れ方）と、既定
                 'dtc_modes': {k: v for k, v in (meta.get('dtc_modes') or {}).items() if v in DTC_MODES},
                 'dtc_default': station_dtc_mode({}, cfg['settings'], '')[0],
                 'fixed_cols': [csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file']],
                 # CSV に足す行の既定値（列番号 -> 値）。動画ごとに違う値は、動画の詳細のほうで返す
                 'defaults': {str(i): v for i, v in add_row_defaults(csv_meta, cfg['settings'], meta['season']).items()},
                 # CSV にしかない動画を「残す」とした行に付ける印
                 'mark': mark_info(csv_meta, cfg['settings'])}
                if csv_meta else None),
        'stations': stations, 'items': out, 'gone': gone,
    }


def season_places(s, info):
    """保存場所のうち、この Season のフォルダがあった場所（走査のときの記録から）。"""
    if s['type'] != 'folder':
        return []
    ps = roots(s)
    pairs = (info.get('season_roots') or {}).get(s['id'])
    if pairs is None:        # 0.4.0 以前の走査結果: 場所は 1 つ
        return ps[:1] if (info.get('season_dirs') or {}).get(s['id']) else []
    out = []
    for ri, _name in pairs:
        if 0 <= ri < len(ps) and ps[ri] not in out:
            out.append(ps[ri])
    return out


def _row_dict(con, item_id):
    r = con.execute('SELECT id, key, station, stem, mask, flags, files, csv, decision, memo, pick,'
                    ' csv_fields, dt_emb, dt_kind, dt_src, decided_at, ord FROM items WHERE id=?',
                    (int(item_id),)).fetchone()
    if r is None:
        raise KeyError('動画が見つかりません（再走査で番号が変わった可能性があります）')
    return {
        'id': r[0], 'key': r[1], 'station': r[2], 'stem': r[3], 'mask': r[4], 'flags': r[5],
        'files': json.loads(r[6]), 'csv': json.loads(r[7]) if r[7] else None,
        'decision': r[8] or '', 'memo': r[9] or '', 'pick': r[10] or '',
        'csv_fields': json.loads(r[11]) if r[11] else {},
        'dt_emb': r[12], 'dt_kind': r[13], 'dt_src': r[14], 'decided_at': r[15] or '', 'ord': r[16],
    }


def file_path(src, season, f):
    return os.path.join(root_of(src, f), season_dir_of(f, season), f[3], f[0])


def resolve_file(store, season, item_id, src_id, n=0):
    """(パス, 保存場所) を返す。パスは登録された保存場所の下にあるものだけ。"""
    con = store.connect(season)
    try:
        meta = get_meta(con)
        it = _row_dict(con, item_id)
    finally:
        con.close()
    for s in meta['sources']:
        if s['id'] == src_id and s['type'] == 'folder':
            fl = it['files'].get(src_id) or []
            if 0 <= n < len(fl):
                return file_path(s, meta['season'], fl[n]), s
    raise KeyError('ファイルが見つかりません')


READ_WORKERS = 8        # 動画の撮影日時を並行して読む数（同期、書き出し、突き合わせ）
READ_WORKERS_BG = 4     # Season を開いたときに裏で読む数（再生などの邪魔をしないよう、少なめにする）
READ_BATCH = 16         # 裏で読むときに、まとめて読む本数（この本数ごとに、決めた時間が過ぎたかを見る）


_READ_COST = {}         # {保存場所のフォルダ: 動画 1 本の日時を読むのにかかった時間のならし（秒）}


def _note_cost(root, seconds):
    old = _READ_COST.get(root)
    _READ_COST[root] = seconds if old is None else old * 0.8 + seconds * 0.2


def _by_speed(copies):
    """同じ内容の控え [(保存場所, ファイル, 場所)] を、開く順に並べる。

    ふだんは保存場所の並び順のまま。先頭の場所が遅い（1 本に 5 ミリ秒より多くかかっている）ときだけ、まだ速さを
    知らない場所を一度試し、半分より短い時間で読める場所があれば、そちらを先に開く（HDD より NAS のほうが速い、
    またはその逆、という環境の違いに合わせるため。どの控えを読んでも、結果は同じ）。
    """
    if len(copies) < 2:
        return copies
    base = _READ_COST.get(copies[0][2])
    if base is None or base <= 0.005:
        return copies

    def key(c):
        cost = _READ_COST.get(c[2])
        if cost is None:
            return 0.0
        return cost if cost < base * 0.5 else base
    return sorted(copies, key=key)


def probe_embedded(meta, it, offline=()):
    """動画を開いて、埋め込みの撮影日時を調べる。保存はしない（作業状態に触れないので、スレッドから呼べる）。

    戻り値: (日時か 'NA', 種類, 読んだ場所)。読めなかったときは None。
    offline は、つながっていない場所（保存場所のフォルダのパス）。そこのファイルは読みに行かない。
    同じ拡張子で同じサイズのファイルは、同じ内容の控えとして扱い、そのうちの 1 つだけを開く
    （HDD の動画に日時がなければ、NAS にある同じ動画を開いても同じ結果になる）。開けなかったときは、ほかの控えを試す。
    HDD を外していても、NAS に同じ動画があれば調べられる。どの控えも開けなかった動画は「読めなかった」とする
    （「日時が入っていない」とは区別する）。ただし、別の動画（変換した MP4 など）で日時が読めていれば、その日時で決める。
    """
    groups = {}         # (拡張子, サイズ) -> [(保存場所, ファイル, 場所)]
    order = []
    for s in meta['sources']:
        if s['type'] != 'folder':
            continue
        for f in it['files'].get(s['id']) or []:
            same = (ext_of(f[0]).lower(), f[1])
            if same not in groups:
                groups[same] = []
                order.append(same)
            groups[same].append((s, f, root_of(s, f)))
    unreadable = False
    for same in order:
        read = False
        for s, f, root in _by_speed([c for c in groups[same] if c[2] not in offline]):
            t0 = time.perf_counter()
            try:
                dt, kind = tm_media.embedded_datetime(file_path(s, meta['season'], f))
            except OSError:
                _note_cost(root, max(1.0, time.perf_counter() - t0))    # 開けなかった場所は、あと回しにする
                continue
            _note_cost(root, time.perf_counter() - t0)
            if dt is not None:
                return (dt.strftime('%Y-%m-%d %H:%M:%S'), kind, '%s: %s' % (s['name'], f[0]))
            read = True
            break
        if not read:
            unreadable = True
    return None if unreadable else ('NA', '', '')


def store_embedded(con, it, found):
    """probe_embedded の結果を保存する。読めなかったとき（None）は記録せず、次に読めたときに改めて調べる。"""
    it['dt_unreadable'] = found is None
    if found is not None:
        con.execute('UPDATE items SET dt_emb=?, dt_kind=?, dt_src=? WHERE id=?',
                    (found[0], found[1], found[2], it['id']))
        it['dt_emb'], it['dt_kind'], it['dt_src'] = found
    return it


def ensure_embedded(con, meta, it, offline=()):
    """埋め込みの撮影日時を読んで保存する。読んだあとの it を返す。"""
    it['dt_unreadable'] = False
    if it['dt_emb'] is not None:
        return it
    return store_embedded(con, it, probe_embedded(meta, it, offline))


def parallel_map(fn, items, workers=READ_WORKERS, chunk=256):
    """items を chunk 個ずつ、workers 本のスレッドで fn にかけ、items の順に (item, 結果) を返す。

    動画を 1 本ずつ開く処理は、保存場所からの返事を待つ時間がほとんどなので、並行して頼むと速くなる。
    fn はスレッドで動くので、作業状態（データベース）には触れないこと。
    """
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for k in range(0, len(items), chunk):
            part = items[k:k + chunk]
            yield from zip(part, ex.map(fn, part))


def embedded_text(it, tzmode, fmt):
    """埋め込まれた撮影日時を CSV の書式にした文字列。埋め込みがなければ 'NA'。"""
    if not it['dt_emb'] or it['dt_emb'] == 'NA':
        return 'NA'
    dt = datetime.strptime(it['dt_emb'], '%Y-%m-%d %H:%M:%S')
    return format_dt(tm_media.apply_tz(dt, it['dt_kind'], tzmode), fmt)


def local_time(ts):
    """ファイルの更新日時（PC の時刻帯）。扱えない値なら None。"""
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError):
        return None


def oldest_mtime(files, used):
    """動画の更新日時。(時刻, '保存場所: ファイル名', 保存場所で違うか) か None。

    保存場所のあいだで違うときは、最も古いものを使う。コピーや変換で更新日時が変わるときは
    新しくなるので、最も古いものが元の動画の日時である見込みが高いため。
    """
    best = None
    lo = hi = None
    for s in used:
        if s['type'] != 'folder':
            continue
        for f in files.get(s['id']) or []:
            ts = f[2]
            lo = ts if lo is None else min(lo, ts)
            hi = ts if hi is None else max(hi, ts)
            if best is None or ts < best[0]:
                best = (ts, '%s: %s' % (s['name'], f[0]))
    if best is None:
        return None
    return best[0], best[1], (hi - lo) > 2


def dt_profile(con, meta):
    """この Season の CSV の DateTime の性質を、走査の結果から調べる（動画は読まない）。

    - minute_only: 既存の DateTime が分単位か（秒がすべて 00）
    - mtime:       CSV に行がある動画で、ファイルの更新日時が CSV の DateTime と合う本数
    結果は走査ごとに 1 回だけ計算して覚えておく。
    """
    csv_meta = meta.get('csv')
    if not csv_meta or csv_meta.get('i_dt', -1) < 0:
        return None
    cached = meta.get('dt_profile')
    if cached and cached.get('scanned_at') == meta.get('scanned_at') and cached.get('v') == 1 \
            and (cached.get('csv_read_at') or '') == (meta.get('csv_read_at') or ''):
        return cached
    used = meta['sources']
    n = sec0 = unparsed = 0
    pairs = []
    disagree = 0
    for files_json, csv_json in con.execute("SELECT files, csv FROM items WHERE csv != ''"):
        cj = json.loads(csv_json)
        text = (cj.get('dt') or '').strip()
        if not text or text.upper() == 'NA':
            continue
        cdt = tm_media.parse_date_text(text)
        if cdt is None:
            unparsed += 1
            continue
        n += 1
        if cdt.second == 0:
            sec0 += 1
        m = oldest_mtime(json.loads(files_json), used)
        if m is not None:
            mdt = local_time(m[0])
            if mdt is not None:
                pairs.append((mdt, cdt))
                if m[2]:
                    disagree += 1
    # 秒が記録されていれば 00 になるのは 60 本に 1 本ほど。ほぼすべてが 00 なら分単位の列とみなす
    minute_only = csv_meta.get('dtfmt') in ('%Y/%m/%d %H:%M', '%Y-%m-%d %H:%M', 'unpadded/nosec') \
        or (n >= 20 and sec0 >= 0.95 * n)
    match = near = differ = 0
    for mdt, cdt in pairs:
        if minute_only:
            mdt = mdt.replace(second=0)
        d = abs((mdt - cdt).total_seconds())
        if d <= (0 if minute_only else 2):
            match += 1
        elif d <= 120:
            near += 1
        else:
            differ += 1
    prof = {'v': 1, 'scanned_at': meta.get('scanned_at'), 'csv_read_at': meta.get('csv_read_at') or '',
            'n_dt': n, 'sec0': sec0, 'unparsed': unparsed,
            'minute_only': bool(minute_only),
            'mtime': {'n': len(pairs), 'match': match, 'near': near, 'differ': differ, 'disagree': disagree}}
    set_meta(con, dt_profile=prof)
    con.commit()
    meta['dt_profile'] = prof
    return prof


def clean_add_defaults(raw, migrate=False):
    """設定の add_defaults を {列名: 値} に整える。値が空の列は「既定値なし」なので落とす。

    migrate は、0.2.0 以前に保存された設定を読むとき。そのころの組み込みの既定値だった
    Season_sub_folder={Season} を、{Folder} に読み替える。
    """
    out = {}
    if not isinstance(raw, dict):
        return dict(ADD_ROW_DEFAULTS)
    for k, v in raw.items():
        name = str(k).strip()
        val = '' if v is None else str(v).strip()
        if isinstance(v, bool):
            val = 'TRUE' if v else 'FALSE'
        if not name or not val or len(name) > 100 or len(val) > 500:
            continue
        if any(c in name + val for c in '\r\n\x00'):
            continue
        if any(name.casefold() == x.casefold() for x in out):
            continue
        if migrate and name.casefold() == 'season_sub_folder' and val.casefold() == '{season}':
            # フォルダ名が Season 名と同じなら結果は変わらず、N250102_P01 のようなフォルダのときは、その名前が入る
            val = '{Folder}'
        out[name] = val
        if len(out) >= MAX_ADD_DEFAULTS:
            break
    return out


FOLDER_LABEL = '（Season フォルダの名前）'      # 動画ごとに違う値を、一覧などで示すときの文


def season_folder_for(it, used, csv_meta, season, ext_ref='auto'):
    """その動画（Station）の Season フォルダの名前。既定値の {Folder} に入る。

    CSV に Season_sub_folder 列があり、同じ Station の行がすべて同じ値なら、その値を使う
    （Station のフォルダがどの Season フォルダにあるかを、CSV の記録に合わせる）。
    なければ、CSV に足す行のもとにするファイルが入っている Season フォルダの名前。
    """
    sub = (csv_meta or {}).get('station_sub') or {}
    v = sub.get(it['station'].casefold())
    if v:
        return v
    ref = ref_file(it['files'], used, ext_ref, it.get('pick') or '')
    if ref:
        return season_dir_of(ref[1], season)
    return season


def add_row_defaults(csv_meta, settings, season, folder=FOLDER_LABEL):
    """CSV に足す行の既定値を、列の位置ごとに返す（{列番号: 値}）。

    Season、Station、File、DateTime の列には入れない。CSV の見出しにない列名は無視する。
    同じ見出しが複数あるときは、最初の列に入れる。値の中の {Season} は Season 名に、
    {Folder} は folder（その動画の Season フォルダの名前。season_folder_for で求める）に置き換える。
    """
    header = csv_meta['header']
    cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(header)))}
    skip = {csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file'], csv_meta['i_dt']}
    out = {}
    for name, val in (settings.get('add_defaults') or {}).items():
        i = cols.get(str(name).strip().casefold())
        if i is not None and i not in skip and str(val) != '':
            out[i] = re.sub(r'\{folder\}', lambda m: folder, season_path(str(val), season), flags=re.I)
    return out


def mark_column(csv_meta, settings):
    """「csvのみ」の印を書く列の番号。印が無効か、候補の列が CSV になければ -1。

    候補（mark_cols）を順に見出しと照らし、最初に見つかった列を使う。
    Season、Station、File、DateTime の列には書かない。
    """
    if not csv_meta or not settings.get('mark_text'):
        return -1
    header = csv_meta['header']
    cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(header)))}
    skip = {csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file'], csv_meta['i_dt']}
    for name in settings.get('mark_cols') or []:
        i = cols.get(str(name).strip().casefold())
        if i is not None and i not in skip:
            return i
    return -1


def mark_info(csv_meta, settings):
    """画面に渡す、印の設定（書く列の名前、印の文字列、候補の列名）。"""
    i = mark_column(csv_meta, settings)
    return {'col': csv_meta['header'][i] if i >= 0 else '', 'text': settings.get('mark_text', ''),
            'cols': list(settings.get('mark_cols') or [])}


def reads_embedded(settings):
    """足す行の DateTime を決めるのに、動画を開いて埋め込みの撮影日時を読むか（取得元が「ファイルの更新日時」なら読まない）。"""
    return settings.get('dt_source') != 'mtime'


def fill_datetime(it, used, settings, fmt, minute_only):
    """CSV に足す行の DateTime。(文字列, 由来) を返す。

    由来: 'embedded'（埋め込まれた撮影日時）、'mtime'（ファイルの更新日時）、
          'na'（どちらも使えない）、'unreadable'（動画を読めなかった）
    取得元が「ファイルの更新日時」のときは、埋め込みの撮影日時を読んであっても使わない（動画を読めたかどうかも関係しない）。
    既存の DateTime が分単位の CSV では、秒を 00 に切り捨てて既存の行にそろえる。
    """
    embedded = reads_embedded(settings)
    if embedded and it.get('dt_unreadable'):
        return 'NA', 'unreadable'
    dt = None
    origin = 'na'
    if embedded and it.get('dt_emb') and it['dt_emb'] != 'NA':
        dt = tm_media.apply_tz(datetime.strptime(it['dt_emb'], '%Y-%m-%d %H:%M:%S'),
                               it['dt_kind'], settings.get('embedded_tz', 'asis'))
        origin = 'embedded'
    elif settings.get('dt_source') in ('mtime', 'embedded_mtime'):
        m = oldest_mtime(it['files'], used)
        dt = local_time(m[0]) if m is not None else None
        origin = 'mtime' if dt is not None else 'na'
    if dt is None:
        return 'NA', origin
    if minute_only:
        dt = dt.replace(second=0)
    return format_dt(dt, fmt), origin


# ---------------------------------------------------------------- 足す行の DateTimeCorrected

def col_index(csv_meta, name):
    """見出しが name（小文字）の列の番号。なければ -1。"""
    cols = [h.strip().casefold() for h in (csv_meta or {}).get('header', [])]
    return cols.index(name) if name in cols else -1


def offset_text(seconds):
    """補正（秒）を「+2473 日 12:17:00」の形にする。0 は「なし」。"""
    if not seconds:
        return 'なし'
    n = abs(int(seconds))
    d, rest = divmod(n, 86400)
    return '%s%s%d:%02d:%02d' % ('+' if seconds > 0 else '-', '%d 日 ' % d if d else '',
                                 rest // 3600, rest % 3600 // 60, rest % 60)


def dtc_refs(con, meta, station=None, fixes=None):
    """補正（DateTimeCorrected と DateTime の差）が分かる動画の並びを、Station ごとに返す。

    {Station の小文字: [(並び順, 秒, DateTimeIsOk, DateTimeChange, ファイル名), ...]}（一覧の順）
    CSV の行の DateTime と DateTimeCorrected の両方を日時として読める動画だけ。
    1 本の動画に行が複数あって補正が違うものは、基準にしない。station を渡すと、その Station だけを調べる。
    fixes（日時の修正。{照合キー: 秒}）を渡すと、修正を入れてある動画では、CSV の値の代わりにその補正を使う。
    """
    csv_meta = meta.get('csv') or {}
    i_dt, i_dtc = csv_meta.get('i_dt', -1), col_index(csv_meta, 'datetimecorrected')
    if i_dt < 0 or i_dtc < 0:
        return {}
    i_ok, i_ch = col_index(csv_meta, 'datetimeisok'), col_index(csv_meta, 'datetimechange')
    sql, args = "SELECT ord, station, stem, csv, key FROM items WHERE csv != ''", ()
    if station is not None:
        sql, args = sql + ' AND station = ? COLLATE NOCASE', (station,)
    fixes = fixes or {}
    out = {}
    for ord_, st, stem, csv_json, key in con.execute(sql + ' ORDER BY ord', args):
        if station is not None and st.casefold() != station.casefold():
            continue
        found = None
        same = True
        fix = fixes.get(key)
        for r in json.loads(csv_json).get('rows') or []:
            a = tm_media.parse_date_text(r[i_dt]) if i_dt < len(r) else None
            b = tm_media.parse_date_text(r[i_dtc]) if i_dtc < len(r) else None
            if fix is not None and a is not None:
                b = a + timedelta(seconds=fix)
            if a is None or b is None:
                continue
            sec = int((b - a).total_seconds())
            if found is None:
                found = (sec, r[i_ok].strip() if 0 <= i_ok < len(r) else '',
                         r[i_ch].strip() if 0 <= i_ch < len(r) else '')
            elif found[0] != sec:
                same = False
        if found is not None and same:
            out.setdefault(st.casefold(), []).append((ord_, found[0], found[1], found[2], stem))
    return out


def dtc_lookup(refs, station, ord_):
    """同じ Station で一つ前の、補正の分かる動画（前になければ、一つ後）。

    {'seconds', 'isok', 'change', 'stem', 'side': 'prev' か 'next'} を返す。その Station に 1 本もなければ None。
    """
    lst = refs.get(station.casefold()) or []
    if not lst:
        return None
    i = bisect_left(lst, (ord_,))
    side = 'prev' if i > 0 else 'next'
    r = lst[i - 1] if i > 0 else lst[i]
    return {'seconds': r[1], 'isok': r[2], 'change': r[3], 'stem': r[4], 'side': side}


def station_dtc_mode(meta, settings, station):
    """その Station の、足す行の DateTimeCorrected の入れ方。(入れ方, 利用者がその Station に選んだものか) を返す。

    Station ごとの選択は作業状態（Season ごと）に入っている。選んでいない Station には、設定の既定の入れ方を使う。
    """
    m = (meta.get('dtc_modes') or {}).get(station.casefold())
    if m in DTC_MODES:
        return m, True
    d = settings.get('dtc_mode', 'same')
    return (d if d in DTC_MODES else 'same'), False


def fill_dtc(it, dt_text, csv_meta, mode, refs):
    """CSV に足す行の DateTimeCorrected。(文字列, 由来, 基準にした動画) を返す。

    dt_text は、その行の DateTime に入る文字列。mode は入れ方（station_dtc_mode で求める）。
    refs は dtc_refs の結果（'prev' のときだけ使う）。
    由来: 'same'（動画の日時のまま）、'prev'（一つ前の動画の補正を適用）、'next'（前に基準がなく、一つ後の動画の補正）、
          'none'（同じ Station に、補正の分かる動画がない: NA）、'nodt'（DateTime が NA などで、決められない: NA）、
          'na'（あとで入力する: NA）
    """
    if mode not in ('same', 'prev'):
        return 'NA', 'na', None
    text = (dt_text or '').strip()
    dt = tm_media.parse_date_text(text) if text and text.upper() != 'NA' else None
    if dt is None:
        return 'NA', 'nodt', None
    fmt = csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')
    if mode == 'same':
        # DateTime と書式が違う CSV では、DateTimeCorrected の書式に直す
        return (text if fmt == csv_meta.get('dtfmt') else format_dt(dt, fmt)), 'same', None
    ref = dtc_lookup(refs or {}, it['station'], it['ord'])
    if ref is None:
        return 'NA', 'none', None
    return format_dt(dt + timedelta(seconds=ref['seconds']), fmt), ref['side'], ref


def dtc_tally(counts, info):
    """足した行の DateTimeCorrected の由来を数える（counts は辞書）。"""
    if info is None:
        return
    origin, ref = info
    if origin in ('prev', 'next'):
        counts['shift' if ref['seconds'] else 'zero'] = counts.get('shift' if ref['seconds'] else 'zero', 0) + 1
        if origin == 'next':
            counts['next'] = counts.get('next', 0) + 1
    else:
        counts[origin] = counts.get(origin, 0) + 1


def dtc_result(csv_meta, counts):
    """足した行の DateTimeCorrected の結果（画面と記録に出す）。由来ごとの行数。列がなければ None。"""
    if col_index(csv_meta, 'datetimecorrected') < 0:
        return None
    return {k: counts.get(k, 0) for k in ('same', 'zero', 'shift', 'next', 'none', 'nodt', 'na', 'typed', 'fix')}


def dtc_preview(con, meta, settings, decisions=('keep', 'delete')):
    """これから足す行の DateTimeCorrected が、Station ごとの入れ方でどうなるか（実行の前の確認用。動画は読まない）。

    対象は、動画があって CSV に行がない動画のうち、判断が decisions のもの。
    {'has': 列があるか, 'default': 選んでいない Station に使う入れ方, 'n': 対象の本数,
     'same' / 'prev' / 'na': 入れ方ごとの本数, 'unset': 入れ方を選んでいない Station の動画の本数,
     'unset_stations': その Station の数,
     'zero': 補正なし, 'shift': 補正あり, 'none': 補正の分かる動画が同じ Station にない（一つ前の動画の補正の内訳）,
     'next': 一つ後の動画を基準にする本数（zero と shift の内数）,
     'by': [[Station, 補正の文, 本数, 基準の動画], ...]（補正ありの内訳。多い順に 12 件）, 'by_more': 残りの件数,
     'fix': 日時の修正（動画ごとの補正）を入れてある本数。入れ方にかかわらず、その補正を足した値が入る}
    一つ前の動画の補正は、日時の修正を入れてある動画では、その補正を使う（同期で CSV に書く値に合わせる）。
    """
    csv_meta = meta.get('csv')
    out = {'has': col_index(csv_meta, 'datetimecorrected') >= 0, 'default': station_dtc_mode({}, settings, '')[0],
           'n': 0, 'same': 0, 'prev': 0, 'na': 0, 'unset': 0, 'unset_stations': 0,
           'zero': 0, 'shift': 0, 'none': 0, 'next': 0, 'by': [], 'by_more': 0, 'fix': 0}
    if not out['has']:
        return out
    fixes = load_fixes(con)
    cand = []
    for ord_, st, decision, key in con.execute("SELECT ord, station, decision, key FROM items WHERE csv = '' ORDER BY ord"):
        if (decision or '') not in decisions:
            continue
        if key in fixes:
            out['n'] += 1
            out['fix'] += 1
        else:
            cand.append((ord_, st))
    modes = {}
    for _o, st in cand:
        if st not in modes:
            modes[st] = station_dtc_mode(meta, settings, st)
    refs = dtc_refs(con, meta, fixes=fixes) if any(m == 'prev' for m, _c in modes.values()) else {}
    out['unset_stations'] = sum(1 for _m, chosen in modes.values() if not chosen)
    by = {}
    for ord_, st in cand:
        mode, chosen = modes[st]
        out['n'] += 1
        out[mode] += 1
        out['unset'] += not chosen
        if mode != 'prev':
            continue
        ref = dtc_lookup(refs, st, ord_)
        if ref is None:
            out['none'] += 1
            continue
        out['next'] += ref['side'] == 'next'
        if not ref['seconds']:
            out['zero'] += 1
            continue
        out['shift'] += 1
        k = (st, ref['seconds'])
        if k not in by:
            by[k] = [st, offset_text(ref['seconds']), 0, ref['stem']]
        by[k][2] += 1
    rows = sorted(by.values(), key=lambda x: (-x[2], x[0]))
    out['by'], out['by_more'] = rows[:12], max(0, len(rows) - 12)
    return out


_READ_FAILED = {}       # {(作業状態の保存先, Season): 日時を読めなかった動画の番号の集合}
_READ_LOCK = threading.Lock()


def read_failed(store, season, fresh=False):
    """日時を読めなかった動画の番号の集合。読み取りを続けるあいだ、同じ動画を繰り返し試さないために覚えておく。

    fresh が真なら空にする（Season を開き直したときや、入れ方を選び直したときは、もう一度試す）。
    """
    key = (store.data_dir, season.casefold())
    with _READ_LOCK:
        if fresh or key not in _READ_FAILED:
            _READ_FAILED[key] = set()
        return _READ_FAILED[key]


def _typed_dt(csv_fields, cols, i_col):
    """行ごとに入力してある、列 i_col（DateTime か DateTimeCorrected）の値（なければ ''）。"""
    if i_col < 0:
        return ''
    for k, v in (csv_fields or {}).items():
        if v and cols.get(k.strip().casefold()) == i_col:
            return v
    return ''


def dtc_read(con, meta, cfg, station=None, budget=4.0, failed=None, first=None):
    """足す行の日時を決めるのに要る動画の日時（埋め込みの撮影日時）を、budget 秒のあいだ読む。

    対象は、動画があって CSV に行がなく、入れ方が「あとで入力する」でない Station の、まだ読んでいない動画。
    戻り値: (今回読めた動画の番号, まだ読んでいない本数, 読めなかった本数)
    動画は READ_WORKERS_BG 本を並行して読み、READ_BATCH 本ごとに保存する。保存した結果は、同期のときにもう一度読むことはない。
    failed は、読めなかった動画の番号の集合。そこにある動画は試さず、読めなかった動画は足す。
    station を渡すと、その Station だけを読む。first に Station を渡すと、その Station の動画を先に読む。
    """
    csv_meta = meta.get('csv')
    if not csv_meta or col_index(csv_meta, 'datetimecorrected') < 0 or csv_meta.get('i_dt', -1) < 0:
        return [], 0, 0
    if failed is None:
        failed = set()
    settings = cfg['settings']
    if not reads_embedded(settings):
        return [], 0, 0                 # DateTime はファイルの更新日時から決まるので、動画を開かない
    sql, args = "SELECT id, station, csv_fields FROM items WHERE csv = '' AND dt_emb IS NULL", []
    if station is not None:
        sql += ' AND station = ? COLLATE NOCASE'
        args.append(station)
    if first:
        sql += ' ORDER BY (station = ? COLLATE NOCASE) DESC, ord'
        args.append(first)
    else:
        sql += ' ORDER BY ord'
    cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(csv_meta['header'])))}
    i_dt = csv_meta['i_dt']
    modes = {}
    todo = []
    for item_id, st, cf in con.execute(sql, args).fetchall():
        if st not in modes:
            modes[st] = station_dtc_mode(meta, settings, st)[0]
        if modes[st] != 'na' and not (cf and _typed_dt(json.loads(cf), cols, i_dt)):
            todo.append(item_id)
    rest = [i for i in todo if i not in failed]
    unreadable = len(todo) - len(rest)
    read = []
    done = 0
    if budget and rest:
        offline = offline_roots(meta['sources'])
        t_end = time.time() + budget
        with ThreadPoolExecutor(max_workers=READ_WORKERS_BG) as ex:
            while done < len(rest) and time.time() < t_end:
                batch = [_row_dict(con, i) for i in rest[done:done + READ_BATCH]]
                done += len(batch)
                for it, found in zip(batch, ex.map(lambda x: probe_embedded(meta, x, offline), batch)):
                    store_embedded(con, it, found)
                    if found is None:
                        failed.add(it['id'])
                        unreadable += 1
                    else:
                        read.append(it['id'])
                con.commit()
    pending = len(rest) - done
    return read, pending, unreadable


def dtc_plan(con, meta, cfg, station=None, budget=0.0, failed=None, only=None):
    """これから CSV に行を足す動画（動画があって CSV に行がない）の、DateTimeCorrected に入る値を求める。

    戻り値: ({動画の番号: [値, 区分]}, まだ動画を読んでいない本数, 動画を読めなかった本数)
    区分: 1 = 入る値が決まっている、3 = 動画の日時をまだ読んでいないので未定
    DateTimeCorrected を行ごとに入力してある動画は、その値になる（同期でも、その値を書く）。
    「あとで入力する」の Station は、動画を読まずに NA と決まる。ほかの入れ方では、足す行の DateTime が要るので、
    DateTime の取得元が埋め込みの撮影日時のときは、それを読んだことのない動画は未定になる（取得元がファイルの
    更新日時なら、読まなくても決まる）。budget（秒）を渡すと、先にそのあいだ未読の動画を読む
    （dtc_read）。station を渡すと、その Station だけを調べる。only に動画の番号を渡すと、その動画だけを調べる。
    failed（読めなかった動画の番号の集合）にある未定の動画は、「読めなかった」に数える。
    """
    csv_meta = meta.get('csv')
    if not csv_meta or col_index(csv_meta, 'datetimecorrected') < 0:
        return {}, 0, 0
    if budget:
        if failed is None:
            failed = set()
        dtc_read(con, meta, cfg, station, budget, failed)
    settings = cfg['settings']
    used = meta['sources']
    fixes = load_fixes(con)
    sql = "SELECT id, station, files, csv_fields, dt_emb, dt_kind, ord, key FROM items WHERE csv = ''"
    if only is not None:
        only = [int(x) for x in only]
        cand = []
        for k in range(0, len(only), 500):
            part = only[k:k + 500]
            cand += con.execute(sql + ' AND id IN (%s)' % ','.join('?' * len(part)), part).fetchall()
    elif station is not None:
        cand = con.execute(sql + ' AND station = ? COLLATE NOCASE ORDER BY ord', (station,)).fetchall()
    else:
        cand = con.execute(sql + ' ORDER BY ord').fetchall()
    modes = {}
    for r in cand:
        if r[1] not in modes:
            modes[r[1]] = station_dtc_mode(meta, settings, r[1])[0]
    prev_st = [st for st, m in modes.items() if m == 'prev']
    refs = {}
    if len(prev_st) > 12:
        refs = dtc_refs(con, meta, fixes=fixes)
    else:
        for st in prev_st:
            refs.update(dtc_refs(con, meta, st, fixes))
    out = {}
    pending = unreadable = 0
    minute_only = None
    cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(csv_meta['header'])))}
    i_dt = csv_meta['i_dt']
    i_dtc = col_index(csv_meta, 'datetimecorrected')
    fmt = csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')
    embedded = reads_embedded(settings)
    for item_id, st, files, cf, dt_emb, dt_kind, ord_, key in cand:
        mode = modes[st]
        cf = json.loads(cf) if cf else None
        typed_dtc = _typed_dt(cf, cols, i_dtc)
        if typed_dtc:
            out[item_id] = [typed_dtc, 1]
            continue
        fix = fixes.get(key)
        if fix is None and mode == 'na':
            out[item_id] = ['NA', 1]
            continue
        typed = _typed_dt(cf, cols, i_dt)
        if not typed and i_dt >= 0 and embedded and dt_emb is None:
            if failed and item_id in failed:
                unreadable += 1
            else:
                pending += 1
            out[item_id] = ['', 3]
            continue
        text = typed
        # ファイルの一覧は、埋め込みの撮影日時がなくて更新日時を使うときだけ要る
        it = {'id': item_id, 'station': st, 'ord': ord_, 'dt_emb': dt_emb, 'dt_kind': dt_kind,
              'files': json.loads(files) if (not embedded or not dt_emb or dt_emb == 'NA') else {}}
        if not typed and i_dt >= 0:
            if minute_only is None:
                minute_only = bool((dt_profile(con, meta) or {}).get('minute_only'))
            text = fill_datetime(it, used, settings, csv_meta['dtfmt'], minute_only)[0]
        if fix is not None:
            # 日時の修正が入っている動画: DateTime に、その補正を足した値
            out[item_id] = [shifted_text(text, fix, fmt) or 'NA', 1]
        else:
            out[item_id] = [fill_dtc(it, text, csv_meta, mode, refs)[0], 1]
    if fixes and i_dt >= 0:
        # CSV に行がある動画に入れた日時の修正: いまの CSV の値と違えば、同期で書き換える値として出す（区分 4）
        sql = ("SELECT i.id, i.csv, f.offset FROM items i JOIN dtc_fix f ON f.key = i.key"
               " WHERE i.csv != ''")
        if only is not None:
            rows = []
            for k in range(0, len(only), 500):
                part = only[k:k + 500]
                rows += con.execute(sql + ' AND i.id IN (%s)' % ','.join('?' * len(part)), part).fetchall()
        elif station is not None:
            rows = con.execute(sql + ' AND i.station = ? COLLATE NOCASE', (station,)).fetchall()
        else:
            rows = con.execute(sql).fetchall()
        for item_id, cj_text, offset in rows:
            cj = json.loads(cj_text)
            vals = fixed_values(cj, csv_meta, offset)
            if vals and not same_times(vals, cj.get('dtc') or []):
                out[item_id] = [' / '.join(vals), 4]
    return out, pending, unreadable


def load_fixes(con):
    """日時の修正（動画ごとの補正）を読む。{照合キー: DateTime に足す秒数}"""
    con.execute(SCHEMA_FIX)
    return dict(con.execute('SELECT key, offset FROM dtc_fix'))


def shifted_text(dt_text, offset, fmt):
    """DateTime の文字列に補正（秒）を足して、fmt の書式の文字列にする。日時として読めなければ None。"""
    text = (dt_text or '').strip()
    dt = tm_media.parse_date_text(text) if text and text.upper() != 'NA' else None
    if dt is None:
        return None
    return format_dt(dt + timedelta(seconds=offset), fmt)


def fixed_values(cj, csv_meta, offset):
    """CSV に行がある動画に補正を入れたときの DateTimeCorrected（記録してある行から求める。違う値は並べる）。

    補正は行ごとの DateTime に足すので、1 本の動画に行が複数あって DateTime が違えば、値も行ごとに違う。
    """
    i_dt = csv_meta.get('i_dt', -1)
    fmt = csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')
    texts = [r[i_dt] for r in cj.get('rows') or [] if 0 <= i_dt < len(r)] or [cj.get('dt', '')]
    vals = []
    for t in texts:
        v = shifted_text(t, offset, fmt)
        if v and v not in vals:
            vals.append(v)
    return vals


def same_times(a, b):
    """日時の文字列のリスト 2 つが、同じ日時の集まりか（書式の違いは問わない。日時として読めない値は文字で比べる）。"""
    def norm(xs):
        return set(tm_media.parse_date_text(x) or x.strip() for x in xs if x and x.strip())
    return norm(a) == norm(b)


def item_base_text(cj):
    """CSV に行がある動画の、カメラの日時（DateTime 列の値。最初の行）。"""
    return (cj.get('dt') or '').strip()


def dtc_sequence(con, meta, cfg, station=None):
    """動画の並び（一覧の順）と、カメラの日時（DateTime）、いまの DateTimeCorrected（これから入る値を含む）。

    [{'id', 'key', 'station', 'stem', 'ord', 'has_csv', 'base'（datetime か None）, 'base_text',
      'cur'（datetime か None）, 'cur_text', 'code'（一覧の区分）, 'fix'（入っている補正の秒数か None）}]
    カメラの日時は、CSV に行がある動画ではその行の DateTime、行がない動画では、行を足すときに DateTime に入れる値。
    1 本の動画に行が複数あって値が違うときは、最初の値を使う。
    """
    csv_meta = meta.get('csv')
    if not csv_meta:
        return []
    settings = cfg['settings']
    used = meta['sources']
    plan = dtc_plan(con, meta, cfg, station)[0]
    fixes = load_fixes(con)
    con.execute(SCHEMA_ADDED)
    entered = dict(con.execute('SELECT key, value FROM dtc_added'))
    cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(csv_meta['header'])))}
    i_dt = csv_meta['i_dt']
    embedded = reads_embedded(settings)
    minute_only = None
    sql, args = ('SELECT id, key, station, stem, ord, csv, files, csv_fields, dt_emb, dt_kind FROM items', ())
    if station is not None:
        sql, args = sql + ' WHERE station = ? COLLATE NOCASE', (station,)
    out = []
    for item_id, key, st, stem, ord_, cj_text, files, cf, dt_emb, dt_kind in con.execute(sql + ' ORDER BY ord', args):
        code = 0
        if cj_text:
            cj = json.loads(cj_text)
            base_text = item_base_text(cj)
            cur_text = csv_dtc(cj, csv_meta)
            if key in entered and entered[key] in cur_text.split(' / '):
                code = 2
        else:
            cf = json.loads(cf) if cf else None
            base_text = _typed_dt(cf, cols, i_dt)
            if not base_text and i_dt >= 0 and not (embedded and dt_emb is None):
                if minute_only is None:
                    minute_only = bool((dt_profile(con, meta) or {}).get('minute_only'))
                it = {'id': item_id, 'station': st, 'ord': ord_, 'dt_emb': dt_emb, 'dt_kind': dt_kind,
                      'files': json.loads(files)}
                base_text = fill_datetime(it, used, settings, csv_meta['dtfmt'], minute_only)[0]
            cur_text = ''
        if item_id in plan:
            cur_text, code = plan[item_id]
        base = tm_media.parse_date_text(base_text) if base_text and base_text.upper() != 'NA' else None
        cur = None
        for part in (cur_text or '').split(' / '):
            cur = tm_media.parse_date_text(part) if part.strip() and part.strip().upper() != 'NA' else None
            if cur is not None:
                break
        out.append({'id': item_id, 'key': key, 'station': st, 'stem': stem, 'ord': ord_, 'has_csv': bool(cj_text),
                    'base': base, 'base_text': base_text, 'cur': cur, 'cur_text': cur_text or '', 'code': code,
                    'fix': fixes.get(key)})
    return out


def clock_breaks(seq):
    """カメラの日時が、一つ前の動画（日時の分かるもの）より前になっている動画の位置（seq の添字）。

    カメラの時計が途中で止まって初期値に戻ったところ。そこから先は、時計のずれ（補正）が変わる。
    """
    out = []
    prev = None
    for i, x in enumerate(seq):
        if x['base'] is None:
            continue
        if prev is not None and x['base'] < prev:
            out.append(i)
        prev = x['base']
    return out


def fix_range(seq, index, scope, stop=True):
    """補正を入れる動画の範囲（seq の添字のリスト。カメラの日時が分かる動画だけ）。

    scope: 'one' その動画だけ、'after' その動画から後ろ、'before' その動画から前、'all' Station のすべて。
    stop が真なら、カメラの日時が戻るところ（clock_breaks）を越えない。同じ補正が当てはまるのは、時計が
    止まらずに進んでいたあいだだけなので。
    """
    lo, hi = 0, len(seq) - 1
    if scope == 'one':
        lo = hi = index
    elif scope == 'after':
        lo = index
    elif scope == 'before':
        hi = index
    if stop and scope != 'one':
        for b in clock_breaks(seq):
            if b <= index:
                lo = max(lo, b)
            else:
                hi = min(hi, b - 1)
                break
    return [i for i in range(lo, hi + 1) if seq[i]['base'] is not None]


def parse_user_time(text):
    """利用者が入れた日時（2026/12/12 13:56、秒は任意）を読む。読めなければ ValueError。"""
    t = (text or '').strip().replace('　', ' ')
    dt = tm_media.parse_date_text(t) if t else None
    if dt is None:
        raise ValueError('日時は「2026/12/12 13:56」の形で入れてください（秒まで入れるときは 2026/12/12 13:56:07）。')
    return dt


def station_values(con, meta, cfg, station):
    """Station のすべての動画の、一覧に出す DateTimeCorrected（{動画の番号: [値, 区分]}）。

    日時の修正を入れたり取り消したりしたあとに、画面の一覧をそろえるために返す。
    """
    return {x['id']: [x['cur_text'], x['code']] for x in dtc_sequence(con, meta, cfg, station)}


def _write_fixes(con, pairs, origin):
    """日時の修正を保存する。pairs は [(照合キー, 秒 か None)]（None は取り消し）。"""
    con.execute(SCHEMA_FIX)
    at = now_text()
    text = json.dumps(origin, ensure_ascii=False) if origin is not None else ''
    for key, offset in pairs:
        if offset is None:
            con.execute('DELETE FROM dtc_fix WHERE key = ?', (key,))
        else:
            con.execute('INSERT OR REPLACE INTO dtc_fix(key, offset, origin, at) VALUES(?,?,?,?)',
                        (key, int(offset), text, at))


def set_dtc_fix(store, season, item_id, when, scope='one', stop=True):
    """動画を 1 本選んで正しい日時を入れ、同じ補正を、同じ Station のほかの動画にも入れる。

    when は正しい日時（2026/12/12 13:56）。補正は「正しい日時 − その動画のカメラの日時（DateTime）」で、
    範囲（fix_range）の動画すべてに、同じ補正を入れる。CSV は変えない（同期のときに DateTimeCorrected に書く）。
    戻り値: {'station', 'offset', 'offset_text', 'n', 'first', 'last', 'undo': [[動画の番号, 前の補正か None]],
             'values': その Station の一覧の値}
    """
    if scope not in ('one', 'after', 'before', 'all'):
        raise ValueError('範囲の指定が正しくありません')
    true_time = parse_user_time(when)
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        csv_meta = meta.get('csv')
        if not csv_meta or col_index(csv_meta, 'datetimecorrected') < 0 or csv_meta.get('i_dt', -1) < 0:
            raise ValueError('CSV に DateTime と DateTimeCorrected の列がないので、日時の修正はできません')
        row = con.execute('SELECT station FROM items WHERE id = ?', (int(item_id),)).fetchone()
        if row is None:
            raise KeyError('動画が見つかりません')
        station = row[0]
        seq = dtc_sequence(con, meta, cfg, station)
        index = next(i for i, x in enumerate(seq) if x['id'] == int(item_id))
        me = seq[index]
        if me['base'] is None:
            raise ValueError('この動画は、カメラの日時（DateTime）が分からないので、補正を決められません。')
        offset = int((true_time - me['base']).total_seconds())
        targets = [seq[i] for i in fix_range(seq, index, scope, bool(stop))]
        undo = [[x['id'], x['fix']] for x in targets]
        _write_fixes(con, [(x['key'], offset) for x in targets],
                     {'how': 'manual', 'anchor': me['stem'], 'time': true_time.strftime('%Y/%m/%d %H:%M:%S'),
                      'scope': scope, 'stop': bool(stop)})
        # CSV の値が、すでにその補正どおりの動画には、書くことがない（修正の記録を残さない）
        _settle(con, csv_meta, set(x['key'] for x in targets))
        con.commit()
        values = station_values(con, meta, cfg, station)
    finally:
        con.close()
    return {'station': station, 'offset': offset, 'offset_text': offset_text(offset), 'n': len(targets),
            'first': targets[0]['stem'], 'last': targets[-1]['stem'], 'undo': undo, 'values': values}


def clear_dtc_fix(store, season, item_id, scope='one'):
    """入れてある日時の修正を取り消す（scope: 'one' その動画だけ、'all' その Station のすべて）。"""
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        row = con.execute('SELECT station FROM items WHERE id = ?', (int(item_id),)).fetchone()
        if row is None:
            raise KeyError('動画が見つかりません')
        station = row[0]
        seq = dtc_sequence(con, meta, cfg, station)
        targets = [x for x in seq if x['fix'] is not None and (scope == 'all' or x['id'] == int(item_id))]
        _write_fixes(con, [(x['key'], None) for x in targets], None)
        con.commit()
        values = station_values(con, meta, cfg, station)
    finally:
        con.close()
    return {'station': station, 'n': len(targets), 'undo': [[x['id'], x['fix']] for x in targets], 'values': values}


def restore_dtc_fixes(store, season, pairs):
    """日時の修正を、渡された状態に戻す（「元に戻す」用）。pairs は [[動画の番号, 補正の秒数か None]]。"""
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        keys = {}
        stations = set()
        for item_id, _off in pairs:
            r = con.execute('SELECT key, station FROM items WHERE id = ?', (int(item_id),)).fetchone()
            if r is not None:
                keys[int(item_id)] = r[0]
                stations.add(r[1])
        _write_fixes(con, [(keys[int(i)], off) for i, off in pairs if int(i) in keys], {'how': 'undo'})
        _settle(con, meta.get('csv'), set(keys.values()))
        con.commit()
        values = {}
        for st in stations:
            values.update(station_values(con, meta, cfg, st))
    finally:
        con.close()
    return {'n': len(keys), 'values': values}


def dtfix_info(con, meta, cfg, it):
    """動画の詳細に出す、日時の修正の欄の中身（CSV に DateTime と DateTimeCorrected の列があるときだけ）。"""
    csv_meta = meta.get('csv')
    if not csv_meta or col_index(csv_meta, 'datetimecorrected') < 0 or csv_meta.get('i_dt', -1) < 0:
        return None
    seq = dtc_sequence(con, meta, cfg, it['station'])
    index = next((i for i, x in enumerate(seq) if x['id'] == it['id']), None)
    if index is None:
        return None
    me = seq[index]
    seg = fix_range(seq, index, 'all', True)
    csv_now = csv_dtc(it['csv'], csv_meta) if it['csv'] else ''
    return {
        'base': me['base_text'], 'has_base': me['base'] is not None, 'has_csv': me['has_csv'],
        'csv': csv_now, 'cur': me['cur_text'], 'code': me['code'],
        'fix': me['fix'], 'fix_text': offset_text(me['fix']) if me['fix'] is not None else '',
        # いまの補正（CSV の値とカメラの日時の差）。値がなければ None
        'now': int((me['cur'] - me['base']).total_seconds()) if me['cur'] is not None and me['base'] is not None else None,
        'n_station': sum(1 for x in seq if x['base'] is not None), 'n_fix': sum(1 for x in seq if x['fix'] is not None),
        'n_after': len(fix_range(seq, index, 'after', True)), 'n_before': len(fix_range(seq, index, 'before', True)),
        'n_after_all': len(fix_range(seq, index, 'after', False)),
        'n_before_all': len(fix_range(seq, index, 'before', False)),
        'breaks': len(clock_breaks(seq)),
        # カメラの日時が戻るところで区切った、この動画の区間（最初と最後のファイル名、本数）
        'seg': [seq[seg[0]]['stem'], seq[seg[-1]]['stem']] if seg else None, 'n_all': len(seg),
    }


# ---------------------------------------------------------------- 野帳の訪問の日時と照らす
def _when_text(dt):
    """日時を、画面に出す形（2026/12/12 13:56。秒が 0 でなければ秒も）にする。"""
    if dt is None:
        return ''
    return dt.strftime('%Y/%m/%d %H:%M') if dt.second == 0 else dt.strftime('%Y/%m/%d %H:%M:%S')


def notes_check(store, season):
    """動画の日時を、野帳の設置と回収の日時に照らす（何も変えない）。

    Station ごとに、設置（その回収より前の、同じ Station の最後の訪問）と回収（この Season の訪問）の日時、
    最初と最後の動画の日時、食い違い、補正の提案を返す（tm_notes.analyse）。
    野帳の Season は、Season の名前の 6 桁の数字で、Type は、設定の値か、Season の名前の先頭の英字で照らす。
    Station は、名前の末尾の数字で照らす（BSN0734 なら 734）。
    """
    cfg = store.config()
    settings = cfg['settings']
    # 野帳を先に読む（場所の指定や、ブックの中身に問題があれば、まずそれを知らせる）
    notes = tm_notes.load(settings.get('notes_path', ''))
    con = store.connect(season)
    try:
        meta = get_meta(con)
        csv_meta = meta.get('csv')
        if not csv_meta or col_index(csv_meta, 'datetimecorrected') < 0 or csv_meta.get('i_dt', -1) < 0:
            raise ValueError('CSV に DateTime と DateTimeCorrected の列がないので、野帳と照らせません')
        name = meta.get('season', season)
        typ, digits = tm_notes.season_code(name)
        if not digits:
            raise ValueError('Season の名前（%s）に 6 桁の数字がないので、野帳のどの Season か決められません' % name)
        note_type = (settings.get('notes_type') or typ) if notes['info']['has_type'] else ''
        wins = tm_notes.windows(notes['visits'], note_type, digits)
        seq = dtc_sequence(con, meta, cfg)
    finally:
        con.close()
    by, order = {}, []
    for x in seq:
        if x['station'] not in by:
            by[x['station']] = []
            order.append(x['station'])
        by[x['station']].append(x)
    rows = []
    seen = set()
    count = {'ok': 0, 'check': 0, 'nonote': 0, 'proposals': 0, 'change': 0}
    for st in order:
        num = tm_notes.station_number(st)
        win = wins.get(num) if num is not None else None
        if win is not None:
            seen.add(num)
        a = tm_notes.analyse(by[st], win)
        count[a['status']] += 1
        props = []
        for p in a['proposals']:
            props.append({
                'first_id': p['first_id'], 'last_id': p['last_id'], 'first_stem': p['first_stem'],
                'last_stem': p['last_stem'], 'n': p['n'], 'n_change': p['n_change'], 'offset': p['offset'],
                'offset_text': offset_text(p['offset']), 'how': p['how'], 'sure': p['sure'], 'warn': p['warn'],
                'anchor_base': _when_text(p['anchor_base']), 'anchor_true': _when_text(p['anchor_true']),
                'from': _when_text(p['from']), 'to': _when_text(p['to'])})
            if p['n_change']:
                count['proposals'] += 1
                count['change'] += p['n_change']

        def end(x):
            return {'id': x['id'], 'stem': x['stem'], 'text': _when_text(x['cur']),
                    'base': _when_text(x['base'])} if x else None
        rows.append({
            'station': st, 'n': a['n'], 'status': a['status'], 'issues': a['issues'],
            'install': tm_notes.visit_brief(win['install']) if win else None,
            'retrieval': tm_notes.visit_brief(win['retrieval']) if win else None,
            'sd': win['sd'] if win else '', 'first': end(a['first']), 'last': end(a['last']),
            'first_id': by[st][0]['id'], 'n_seg': a.get('n_seg', 0),
            'n_fix': sum(1 for x in by[st] if x['fix'] is not None), 'proposals': props})
    # 野帳にはこの Season の訪問があるのに、動画も CSV の行もない Station
    absent = sorted(n for n in wins if n not in seen)
    return {'path': notes['path'], 'mtime': notes['mtime'], 'sheet': notes['sheet'], 'type': note_type,
            'season': digits, 'info': notes['info'], 'tolerance': tm_notes.TOLERANCE // 60,
            'stations': rows, 'count': count, 'absent': absent[:60], 'n_absent': len(absent)}


def notes_apply(store, season, picks):
    """野帳からの提案を、日時の修正として入れる（CSV は変えない。同期のときに書く）。

    picks は [{'first_id', 'last_id', 'offset'}]: Station の、first_id から last_id までの動画（一覧の順）に、
    補正 offset（秒）を入れる。カメラの日時が分からない動画には入れない。
    戻り値: {'n', 'stations', 'undo': [[動画の番号, 前の補正か None]], 'values': 一覧の値}
    """
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        undo = []
        values = {}
        stations = []
        for p in picks:
            row = con.execute('SELECT station FROM items WHERE id = ?', (int(p['first_id']),)).fetchone()
            if row is None:
                continue
            station = row[0]
            seq = dtc_sequence(con, meta, cfg, station)
            pos = {x['id']: i for i, x in enumerate(seq)}
            if int(p['first_id']) not in pos or int(p['last_id']) not in pos:
                continue
            lo, hi = sorted((pos[int(p['first_id'])], pos[int(p['last_id'])]))
            targets = [x for x in seq[lo:hi + 1] if x['base'] is not None]
            undo += [[x['id'], x['fix']] for x in targets]
            _write_fixes(con, [(x['key'], int(p['offset'])) for x in targets],
                         {'how': 'notes', 'first': seq[lo]['stem'], 'last': seq[hi]['stem']})
            _settle(con, meta.get('csv'), set(x['key'] for x in targets))
            stations.append(station)
        con.commit()
        for st in dict.fromkeys(stations):
            values.update(station_values(con, meta, cfg, st))
    finally:
        con.close()
    return {'n': len(undo), 'stations': len(set(stations)), 'undo': undo, 'values': values}


# ---------------------------------------------------------------- 正とするファイルをまとめて選ぶ
PICK_RULES = ('largest', 'smallest', 'oldest', 'newest', 'clear')


def choose_pick(files, used, rule):
    """決め方に従って、正とするファイルを選ぶ。(選んだファイルを表す文字列, 選べなかった理由) を返す。

    rule: 'src:<保存場所の id>'（その保存場所のファイル）、'largest' / 'smallest'（サイズ）、
          'oldest' / 'newest'（更新日時）、'clear'（選択を外す）
    同じ大きさのファイルは、同じ内容の控えとして扱う。決め方に当てはまるファイルが、中身の違うものを含めて
    いくつもあるとき（選んだ保存場所に、サイズの違うファイルが複数あるなど）は、選ばない。
    """
    if rule == 'clear':
        return '', ''
    cands = []
    for s in used:
        if s['type'] != 'folder':
            continue
        fl = files.get(s['id']) or []
        for f in fl:
            cands.append((s, f, fl))
    if rule.startswith('src:'):
        cands = [c for c in cands if c[0]['id'] == rule[4:]]
        if not cands:
            return None, 'none'
    elif cands:
        if rule in ('largest', 'smallest'):
            best = (max if rule == 'largest' else min)(c[1][1] for c in cands)
            cands = [c for c in cands if c[1][1] == best]
        else:
            best = (min if rule == 'oldest' else max)(c[1][2] for c in cands)
            cands = [c for c in cands if c[1][2] == best]
    if not cands:
        return None, 'none'
    if len(set((ext_of(c[1][0]).lower(), c[1][1]) for c in cands)) > 1:
        return None, 'several'
    s, f, fl = cands[0]
    return pick_id(s['id'], f, fl), ''


def set_picks(store, season, ids, rule):
    """サイズ違い、場所内の重複の動画について、「正とするファイル」を決め方に従ってまとめて選ぶ。

    戻り値: {'n': 選んだ（または外した）本数, 'undo': [[動画の番号, 前の選択]],
             'skipped': {'notneeded': 選ぶ必要のない動画, 'none': 当てはまるファイルがない, 'several': 決められない}}
    """
    if rule not in PICK_RULES and not rule.startswith('src:'):
        raise ValueError('決め方の指定が正しくありません')
    con = store.connect(season)
    try:
        used = get_meta(con)['sources']
        if rule.startswith('src:') and not any(s['id'] == rule[4:] and s['type'] == 'folder' for s in used):
            raise ValueError('その保存場所は、この Season の走査に入っていません')
        undo = []
        values = {}          # {動画の番号: 選んだ保存場所の、一覧の列の番号（外したら -1）}
        src_index = {s['id']: b for b, s in enumerate(used)}
        skipped = {'notneeded': 0, 'none': 0, 'several': 0}
        for item_id in ids:
            r = con.execute('SELECT flags, files, pick FROM items WHERE id = ?', (int(item_id),)).fetchone()
            if r is None:
                continue
            if not r[0] & (F_SIZE | F_DUP):
                skipped['notneeded'] += 1
                continue
            pick, why = choose_pick(json.loads(r[1]), used, rule)
            if pick is None:
                skipped[why] += 1
                continue
            if pick != (r[2] or ''):
                undo.append([int(item_id), r[2] or ''])
                con.execute('UPDATE items SET pick = ? WHERE id = ?', (pick, int(item_id)))
                values[int(item_id)] = src_index.get(pick.partition(':')[0], -1) if pick else -1
        con.commit()
    finally:
        con.close()
    return {'n': len(undo), 'undo': undo, 'skipped': skipped, 'values': values}


def restore_picks(store, season, pairs):
    """「正とするファイル」の選択を、渡された状態に戻す（「元に戻す」用）。pairs は [[動画の番号, 選択]]。"""
    con = store.connect(season)
    try:
        used = get_meta(con)['sources']
        src_index = {s['id']: b for b, s in enumerate(used)}
        values = {}
        for item_id, pick in pairs:
            con.execute('UPDATE items SET pick = ? WHERE id = ?', (str(pick or ''), int(item_id)))
            r = con.execute('SELECT files FROM items WHERE id = ?', (int(item_id),)).fetchone()
            found = picked_file(json.loads(r[0]), used, str(pick or '')) if r and pick else None
            values[int(item_id)] = src_index[found[0]['id']] if found else -1
        con.commit()
    finally:
        con.close()
    return {'n': len(pairs), 'values': values}


def dtc_station_info(con, meta, cfg, station):
    """Station の日時の補正についての情報（右側の詳細欄で、入れ方を選ぶときに見せる）。"""
    mode, chosen = station_dtc_mode(meta, cfg['settings'], station)
    n_new = con.execute("SELECT COUNT(*) FROM items WHERE csv = '' AND station = ? COLLATE NOCASE",
                        (station,)).fetchone()[0]
    count = {}
    # 日時の修正を入れてある動画は、その補正で数える（「一つ前の動画の補正」で使われる値に合わせる）
    for r in dtc_refs(con, meta, station, load_fixes(con)).get(station.casefold()) or []:
        count[r[1]] = count.get(r[1], 0) + 1
    rows = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
    return {'station': station, 'mode': mode, 'chosen': chosen,
            'default': station_dtc_mode({}, cfg['settings'], '')[0],
            # n_new: この Station で、これから CSV に行を足す候補の動画の本数
            'n_new': n_new,
            # この Station の CSV の行に、いま入っている補正（多い順）。[補正の文, 動画の本数]
            'refs': [[offset_text(sec), n] for sec, n in rows[:4]], 'refs_more': max(0, len(rows) - 4),
            'n_ref': sum(count.values())}


def set_station_dtc(store, season, item_id, mode=None, budget=4.0):
    """動画がある Station の、足す行の DateTimeCorrected の入れ方を決める。

    mode: 'same'、'prev'、'na'。'' なら選択を外す（既定の入れ方に戻す）。None なら入れ方は変えずに、
    まだ読んでいない動画の日時を読み進める。
    その Station の、これから足す動画に入る値（{動画の番号: [値, 区分]}）と、まだ読んでいない本数を返す。
    """
    if mode is not None and mode != '' and mode not in DTC_MODES:
        raise ValueError('入れ方の値が不正です')
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        if col_index(meta.get('csv'), 'datetimecorrected') < 0:
            raise ValueError('CSV に DateTimeCorrected 列がありません')
        station = _row_dict(con, item_id)['station']
        if mode is not None:
            modes = dict(meta.get('dtc_modes') or {})
            if mode:
                modes[station.casefold()] = mode
            else:
                modes.pop(station.casefold(), None)
            set_meta(con, dtc_modes=modes)
            con.commit()
            meta['dtc_modes'] = modes
        # 入れ方を選び直したときは、前に読めなかった動画ももう一度試す
        failed = read_failed(store, season, fresh=mode is not None)
        values, pending, unreadable = dtc_plan(con, meta, cfg, station, budget, failed)
        info = dtc_station_info(con, meta, cfg, station)
        con.commit()
    finally:
        con.close()
    return {'station': station, 'values': values, 'pending': pending, 'unreadable': unreadable, 'info': info}


def dtc_plan_all(store, season):
    """すべての Station の、これから足す動画に入る値（既定の入れ方を変えたあとに、一覧を直すため）。動画は読まない。"""
    cfg = store.config()
    con = store.connect(season)
    try:
        values, pending, _u = dtc_plan(con, get_meta(con), cfg)
        con.commit()
    finally:
        con.close()
    return {'values': values, 'pending': pending, 'default': station_dtc_mode({}, cfg['settings'], '')[0]}


def dtc_read_all(store, season, budget=4.0, fresh=False, first=None):
    """Season 全体で、足す行の日時を決めるのに要る動画の日時を読み進める（Season を開いたときに、画面が裏で繰り返し呼ぶ）。

    今回読めた動画に入る値（{動画の番号: [値, 区分]}）、まだ読んでいない本数、読めなかった本数を返す。
    fresh は、読み取りの始めに真にする（前に読めなかった動画を、もう一度試す）。first は先に読む Station。
    """
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        failed = read_failed(store, season, fresh)
        read, pending, unreadable = dtc_read(con, meta, cfg, None, budget, failed, first)
        values = dtc_plan(con, meta, cfg, only=read)[0] if read else {}
        con.commit()
    finally:
        con.close()
    return {'values': values, 'pending': pending, 'unreadable': unreadable}


def item_detail(store, season, item_id):
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        it = _row_dict(con, item_id)
        if any(it['files'].values()):
            ensure_embedded(con, meta, it)
            con.commit()
        prof = dt_profile(con, meta)
        # CSV に行がない動画: 足す行の DateTimeCorrected に入る値を示すために、同じ Station の補正を調べる
        has_dtc = bool(meta.get('csv')) and col_index(meta['csv'], 'datetimecorrected') >= 0
        need_dtc = has_dtc and not it['csv'] and any(it['files'].values())
        dtc_mode = station_dtc_mode(meta, cfg['settings'], it['station'])[0]
        fixes = load_fixes(con) if has_dtc else {}
        refs = dtc_refs(con, meta, it['station'], fixes) if need_dtc and dtc_mode == 'prev' else {}
        # Station ごとの日時の補正（入れ方を選ぶ欄に出す）
        dtc_station = dtc_station_info(con, meta, cfg, it['station']) if has_dtc else None
        # 一覧の DateTimeCorrected に出す値（[値, 区分]）。この動画の日時をここで読んだときや、行ごとの入力を変えたあとに、
        # 一覧の行を同じ値にそろえるために返す。足す行でなければ None
        # （CSV に行がある動画では、日時の修正で書き換える予定の値があるときだけ）
        dtc_row = dtc_plan(con, meta, cfg, only=[it['id']])[0].get(it['id']) if has_dtc else None
        # 日時の修正の欄（カメラの日時、いまの値、入っている補正、同じ補正を入れられる範囲）
        dtfix = dtfix_info(con, meta, cfg, it) if has_dtc else None
    finally:
        con.close()
    used = meta['sources']
    csv_meta = meta.get('csv')
    fmt = csv_meta['dtfmt'] if csv_meta else DEFAULT_DT_FORMAT
    minute_only = bool(prof and prof['minute_only'])
    has_file = any(it['files'].values())
    mt = oldest_mtime(it['files'], used)
    mt_dt = local_time(mt[0]) if mt is not None else None
    fill = fill_datetime(it, used, cfg['settings'], fmt, minute_only) if has_file else ('', '')
    fdtc = None
    if need_dtc:
        # DateTime に行ごとの入力があれば、それをもとにする
        cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(csv_meta['header'])))}
        typed = [v for k, v in (it['csv_fields'] or {}).items() if cols.get(k.strip().casefold()) == csv_meta['i_dt'] and v]
        text, origin, ref = fill_dtc(it, typed[0] if typed else fill[0], csv_meta, dtc_mode, refs)
        fdtc = {'text': text, 'origin': origin, 'mode': dtc_mode,
                'ref': ({'stem': ref['stem'], 'offset': offset_text(ref['seconds']), 'seconds': ref['seconds'],
                         'isok': ref['isok'], 'change': ref['change']} if ref else None)}
        if it['key'] in fixes:
            # 日時の修正を入れてある動画: 入れ方にかかわらず、DateTime にその補正を足した値が入る
            shifted = shifted_text(typed[0] if typed else fill[0], fixes[it['key']],
                                   csv_meta.get('dtcfmt') or csv_meta.get('dtfmt'))
            fdtc = {'text': shifted or 'NA', 'origin': 'fix' if shifted else 'nodt', 'mode': dtc_mode, 'ref': None,
                    'offset': offset_text(fixes[it['key']])}
    srcs = []
    for s in used:
        if s['type'] == 'folder':
            fl = it['files'].get(s['id']) or []
            srcs.append({'id': s['id'], 'name': s['name'], 'type': 'folder', 'files': [
                {'n': i, 'name': f[0], 'size': f[1], 'mtime': f[2], 'ext': ext_of(f[0]),
                 'folder': season_dir_of(f, meta['season']), 'station_dir': f[3],
                 'pick': pick_id(s['id'], f, fl),
                 'path': file_path(s, meta['season'], f)} for i, f in enumerate(fl)]})
        else:
            srcs.append({'id': s['id'], 'name': s['name'], 'type': 'csv', 'csv': it['csv']})
    ext_ref = cfg['settings'].get('ext_ref', 'auto')
    ref = ref_file(it['files'], used, ext_ref, it['pick'])
    chosen = picked_file(it['files'], used, it['pick'])
    return {
        'id': it['id'], 'station': it['station'], 'stem': it['stem'], 'mask': it['mask'],
        'flags': it['flags'] | csvext_flag(it['files'], it['csv'], used, ext_ref, it['pick']),
        'decision': it['decision'], 'memo': it['memo'],
        # 選ばれているファイルの pick（画面のラジオボタンの値と同じ形にそろえる）
        'pick': (pick_id(chosen[0]['id'], chosen[1], it['files'].get(chosen[0]['id']) or [])
                 if chosen else it['pick']),
        'csv_fields': it['csv_fields'], 'decided_at': it['decided_at'], 'sources': srcs,
        'embedded': {
            'text': embedded_text(it, cfg['settings']['embedded_tz'], fmt) if any(it['files'].values()) else '',
            'src': it['dt_src'] or '', 'kind': it['dt_kind'] or '',
            'unreadable': bool(it.get('dt_unreadable')),
        },
        # ファイルの更新日時（保存場所で違うときは最も古いもの）
        'mtime': ({'text': mt_dt.strftime('%Y/%m/%d %H:%M:%S'), 'src': mt[1], 'differs': mt[2]}
                  if mt_dt is not None else None),
        # CSV に行を足すときに DateTime に入る値と、その由来
        'fill': {'text': fill[0], 'origin': fill[1], 'minute_only': minute_only,
                 'dt_source': cfg['settings'].get('dt_source', 'embedded')},
        # CSV に行を足すときに DateTimeCorrected に入る値と、その由来（列がないか、行があるときは None）
        'fill_dtc': fdtc,
        'dtc_row': dtc_row,
        'dtfix': dtfix,
        'dtc_station': dtc_station,
        'ref': {'src': ref[0]['id'], 'name': ref[1][0]} if ref else None,
        'header': csv_meta['header'] if csv_meta else [],
        # CSV に足す行の既定値（列番号 -> 値）。{Folder} は、この動画の Season フォルダの名前にしてある
        'defaults': ({str(i): v for i, v in add_row_defaults(
            csv_meta, cfg['settings'], meta['season'],
            season_folder_for(it, used, csv_meta, meta['season'], ext_ref)).items()} if csv_meta else {}),
    }


def set_decision(store, season, ids, decision):
    if decision not in DECISIONS:
        raise ValueError('判断の値が不正です')
    con = store.connect(season)
    try:
        t = now_text() if decision else ''
        con.execute('BEGIN')
        con.executemany('UPDATE items SET decision=?, decided_at=? WHERE id=?',
                        [(decision, t, int(i)) for i in ids])
        con.commit()
    finally:
        con.close()
    return len(ids)


def set_decisions_bulk(store, season, pairs):
    """[(id, decision), ...] をまとめて設定する（元に戻す操作用）。"""
    con = store.connect(season)
    try:
        t = now_text()
        con.execute('BEGIN')
        con.executemany('UPDATE items SET decision=?, decided_at=? WHERE id=?',
                        [(d, t if d else '', int(i)) for i, d in pairs if d in DECISIONS])
        con.commit()
    finally:
        con.close()
    return len(pairs)


def set_field(store, season, item_id, field, value):
    if field not in ('memo', 'pick', 'csv_fields'):
        raise ValueError('項目が不正です')
    if field == 'csv_fields':
        value = json.dumps({str(k): str(v) for k, v in (value or {}).items() if str(v) != ''},
                           ensure_ascii=False)
        if value == '{}':
            value = ''
    else:
        value = str(value or '')[:2000]
    dtc_row = None
    con = store.connect(season)
    try:
        con.execute('UPDATE items SET %s=? WHERE id=?' % field, (value, int(item_id)))
        con.commit()
        if field == 'csv_fields':
            # 行ごとの入力（DateTime、DateTimeCorrected）を変えると、一覧に出す「これから入る値」も変わる
            dtc_row = dtc_plan(con, get_meta(con), store.config(), only=[int(item_id)])[0].get(int(item_id))
    finally:
        con.close()
    return dtc_row


def set_memo_station(store, season, item_id, memo, overwrite=False):
    """同じ Station の動画すべてに、同じメモを入れる。

    overwrite が偽なら、別のメモがすでに入っている動画は変えない（メモが空の動画にだけ入れる）。
    戻り値の 'changed' は [[動画の番号, 変える前のメモ], ...]（元に戻すときに set_memos へ渡す）。
    """
    memo = str(memo or '')[:2000]
    con = store.connect(season)
    try:
        st = _row_dict(con, item_id)['station']
        changed = []
        kept = total = 0
        for i, m in con.execute('SELECT id, memo FROM items WHERE station = ? ORDER BY ord', (st,)).fetchall():
            total += 1
            m = m or ''
            if m == memo:
                continue
            if m and not overwrite:
                kept += 1
                continue
            changed.append([i, m])
        con.execute('BEGIN')
        con.executemany('UPDATE items SET memo=? WHERE id=?', [(memo, i) for i, _m in changed])
        con.commit()
    finally:
        con.close()
    return {'station': st, 'memo': memo, 'total': total, 'changed': changed, 'kept': kept}


def set_memos(store, season, pairs):
    """[(動画の番号, メモ), ...] をまとめて設定する（元に戻す操作用）。"""
    con = store.connect(season)
    try:
        con.execute('BEGIN')
        con.executemany('UPDATE items SET memo=? WHERE id=?', [(str(m or '')[:2000], int(i)) for i, m in pairs])
        con.commit()
    finally:
        con.close()
    return len(pairs)


# ---------------------------------------------------------------- 書き出し

def mtime_text(t):
    try:
        return datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M:%S')
    except (OSError, OverflowError, ValueError):
        return ''       # Windows では 1970 年より前の日時を扱えない


def _state_text(flags):
    labels = [lab for bit, lab in STATE_LABELS if flags & bit]
    return '; '.join(labels) if labels else '一致'


def _iter_items(con):
    cur = con.execute('SELECT id FROM items ORDER BY ord')
    ids = [r[0] for r in cur]
    for i in ids:
        yield _row_dict(con, i)


def export_result(store, season):
    """照合結果の一覧（全動画の所在、状態、判断、メモ）を CSV に書き出す。"""
    cfg = store.config()
    ext_ref = cfg['settings'].get('ext_ref', 'auto')
    con = store.connect(season)
    try:
        meta = get_meta(con)
        used = meta['sources']
        path = os.path.join(store.export_dir(season), '照合結果_%s_%s.csv' % (safe_name(season), stamp()))
        header = ['Season', 'Station', 'File']
        for s in used:
            header += _source_columns(s)
        header += ['Pattern', 'Status', 'Decision', 'Memo', 'Pick', 'DecidedAt']
        n = 0
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(header)
            for it in _iter_items(con):
                row = [meta['season'], it['station'], it['stem']]
                pat = []
                for b, s in enumerate(used):
                    present = bool(it['mask'] >> b & 1)
                    pat.append('%s:%s' % (s['name'], 'あり' if present else 'なし'))
                    row += _source_values(it, s, meta['season'], meta.get('csv'))
                flags = it['flags'] | csvext_flag(it['files'], it['csv'], used, ext_ref, it['pick'])
                row += [' '.join(pat), _state_text(flags), DECISION_LABELS.get(it['decision'], ''),
                        it['memo'], it['pick'], it['decided_at']]
                w.writerow(row)
                n += 1
    finally:
        con.close()
    return {'path': path, 'rows': n}


# ---------------------------------------------------------------- 全 Season の書き出し

ALL_SCOPES = ('mismatch', 'all')
_ITEM_COLS = ('id, key, station, stem, mask, flags, files, csv, decision, memo, pick,'
              ' csv_fields, dt_emb, dt_kind, dt_src, decided_at')


def _source_columns(s):
    if s['type'] == 'folder':
        return [s['name'] + '_file', s['name'] + '_folder', s['name'] + '_size', s['name'] + '_mtime']
    return [s['name'] + '_file', s['name'] + '_rows', s['name'] + '_DateTime', s['name'] + '_DateTimeCorrected',
            s['name'] + '_Species', s['name'] + '_DeleteFlag']


def species_text(code):
    return '/'.join(t for b, t in ((SP_NA, 'NA'), (SP_ADD, 'Add'), (SP_OTHERS, 'Others')) if code & b)


def delflag_text(code):
    return '/'.join(t for b, t in ((DF_TRUE, 'TRUE'), (DF_FALSE, 'FALSE'), (DF_OTHER, 'NA')) if code & b)


def _source_values(it, s, season, csv_meta=None):
    """照合結果の一覧の、保存場所ごとの列。_folder は、そのファイルが入っている Season フォルダの名前。

    CSV の _Species は NA、Add、Others（そのほかの種名）の区分、_DeleteFlag は TRUE か FALSE。
    """
    if s['type'] == 'folder':
        fl = it['files'].get(s['id']) or []
        return [' | '.join(x[0] for x in fl), ' | '.join(season_dir_of(x, season) for x in fl),
                ' | '.join(str(x[1]) for x in fl), ' | '.join(mtime_text(x[2]) for x in fl)]
    cj = it['csv']
    if not cj:
        return ['', '', '', '', '', '']
    sp, df = csv_tags(cj, csv_meta)
    return [cj['file'], cj['n'], cj['dt'], csv_dtc(cj, csv_meta), species_text(sp), delflag_text(df)]


def season_counts(con):
    """1 つの Season の本数の集計（不一致、判断、状態ごと）。"""
    r = con.execute(
        "SELECT COUNT(*), SUM((flags & ?) != 0), SUM((flags & ?) != 0 AND decision = ''),"
        " SUM(decision = 'keep'), SUM(decision = 'delete'), SUM(decision = 'except'),"
        " SUM((flags & ?) != 0), SUM((flags & ?) != 0), SUM((flags & ?) != 0),"
        " SUM((flags & ?) != 0), SUM((flags & ?) != 0), SUM((flags & ?) != 0) FROM items",
        (F_NEEDS, F_NEEDS, F_MISSING, F_CSVONLY, F_SIZE, F_DUP, F_ZERO, F_EXTDIFF)).fetchone()
    keys = ('videos', 'mismatch', 'undecided', 'keep', 'delete', 'except',
            'missing', 'csv_only', 'size', 'dup', 'zero', 'extdiff')
    return {k: int(v or 0) for k, v in zip(keys, r)}


def all_seasons_summary(store):
    """走査済みの全 Season について、Season ごとの集計を返す。開けない Season は skipped に入れる。"""
    seasons, skipped = [], []
    for p in store.projects():
        try:
            con = store.connect(p['season'])
            try:
                meta = get_meta(con)
                c = season_counts(con)
            finally:
                con.close()
        except (sqlite3.Error, ValueError, KeyError, OSError) as e:
            skipped.append({'season': p['season'], 'error': '%s' % e})
            continue
        c.update(season=meta.get('season', p['season']), scanned_at=meta.get('scanned_at', ''),
                 sources=[{'name': x['name'], 'type': x['type'], 'path': x.get('path', '')}
                          for x in meta.get('sources', [])])
        seasons.append(c)
    totals = {k: sum(x[k] for x in seasons) for k in ('videos', 'mismatch', 'undecided', 'keep', 'delete', 'except')}
    return {'seasons': seasons, 'skipped': skipped, 'totals': totals}


def export_all(store, opts=None, job=None):
    """走査済みの全 Season の照合結果を 1 つの CSV にまとめ、Season ごとの集計も書き出す。

    opts['scope']: 'mismatch'（既定。不一致の動画と、判断またはメモのある動画）か 'all'（すべての動画）。
    保存場所の名前が Season によって違うときは、列を名前ごとに分け、その Season にない保存場所の列は空欄にする。
    """
    opts = opts or {}
    scope = opts.get('scope') if opts.get('scope') in ALL_SCOPES else 'mismatch'
    cfg = store.config()
    ext_ref = cfg['settings'].get('ext_ref', 'auto')
    summ = all_seasons_summary(store)
    if not summ['seasons']:
        raise ValueError('走査済みの Season がありません')
    # 保存場所の列: 全 Season の保存場所を、種類と名前でまとめる（出てきた順）
    col_of = {}
    src_header = []
    for c in summ['seasons']:
        for x in c['sources']:
            k = (x['type'], x['name'].casefold())
            if k not in col_of:
                col_of[k] = len(src_header)
                src_header += _source_columns(x)
    out_dir = store.export_dir('all_seasons')
    st = stamp()
    path = os.path.join(out_dir, '照合結果_全Season_%s.csv' % st)
    summary_path = os.path.join(out_dir, '集計_全Season_%s.csv' % st)
    header = ['Season', 'Station', 'File'] + src_header + ['Pattern', 'Status', 'Decision', 'Memo', 'Pick',
                                                           'DecidedAt', 'ScannedAt']
    where = '' if scope == 'all' else " WHERE (flags & %d) != 0 OR decision != '' OR memo != ''" % F_NEEDS
    n = 0
    tmp = path + '.part'
    try:
        with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(header)
            for i, c in enumerate(summ['seasons']):
                if job:
                    job.update(phase='全 Season の書き出し（%s）' % c['season'], done=i, total=len(summ['seasons']))
                con = store.connect(c['season'])
                try:
                    meta = get_meta(con)
                    used = meta['sources']
                    rows = con.execute('SELECT ' + _ITEM_COLS + ' FROM items' + where + ' ORDER BY ord').fetchall()
                finally:
                    con.close()
                c['exported'] = len(rows)
                for r in rows:
                    it = {'station': r[2], 'stem': r[3], 'mask': r[4], 'flags': r[5], 'files': json.loads(r[6]),
                          'csv': json.loads(r[7]) if r[7] else None, 'decision': r[8] or '', 'memo': r[9] or '',
                          'pick': r[10] or '', 'decided_at': r[15] or ''}
                    cells = [''] * len(src_header)
                    pat = []
                    for b, x in enumerate(used):
                        pat.append('%s:%s' % (x['name'], 'あり' if it['mask'] >> b & 1 else 'なし'))
                        at = col_of[(x['type'], x['name'].casefold())]
                        vals = _source_values(it, x, meta['season'], meta.get('csv'))
                        cells[at:at + len(vals)] = vals
                    flags = it['flags'] | csvext_flag(it['files'], it['csv'], used, ext_ref, it['pick'])
                    w.writerow([meta['season'], it['station'], it['stem']] + cells +
                               [' '.join(pat), _state_text(flags), DECISION_LABELS.get(it['decision'], ''),
                                it['memo'], it['pick'], it['decided_at'], c['scanned_at']])
                    n += 1
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    with open(summary_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['Season', 'ScannedAt', 'Videos', 'Mismatch', 'Undecided', 'Keep', 'Delete', 'Except',
                    'Missing', 'CsvOnly', 'SizeDiff', 'Duplicate', 'SizeZero', 'ExtDiff', 'Exported', 'Sources'])
        for c in summ['seasons']:
            w.writerow([c['season'], c['scanned_at'], c['videos'], c['mismatch'], c['undecided'], c['keep'],
                        c['delete'], c['except'], c['missing'], c['csv_only'], c['size'], c['dup'], c['zero'],
                        c['extdiff'], c['exported'],
                        ' | '.join('%s=%s' % (x['name'], x['path']) for x in c['sources'])])
    if job:
        job.update(done=len(summ['seasons']), total=len(summ['seasons']))
    return {'path': path, 'summary_path': summary_path, 'rows': n, 'seasons': len(summ['seasons']),
            'scope': scope, 'skipped': summ['skipped'], 'totals': summ['totals'],
            'empty': [c['season'] for c in summ['seasons'] if not c['videos']]}


def season_matcher(meta):
    """CSV の Season 列の値がこの Season のものかを決める関数。走査のときと同じ規則を使う。"""
    by_prefix = bool(meta.get('season_prefix', False))      # 0.2.0 以前の走査結果は、名前の全体で照合している
    cf = season_key(meta['season'], by_prefix).casefold()
    return lambda value: season_key(value, by_prefix).casefold() == cf


def csv_changed(csv_meta):
    """CSV が、最後に読み込んだあとに変わっているか（大きさか更新日時が違う）。見つからなければ ValueError。"""
    p = csv_meta['path']
    if not os.path.isfile(p):
        raise ValueError('CSV が見つかりません: %s' % p)
    st = os.stat(p)
    return st.st_size != csv_meta['size'] or int(st.st_mtime) != csv_meta['mtime']


def csv_change_counts(store, season):
    """更新後の CSV で起こる変更の件数（書き出しの前の確認用）。"""
    cfg = store.config()
    ext_ref = cfg['settings'].get('ext_ref', 'auto')
    con = store.connect(season)
    try:
        meta = get_meta(con)
        if not meta.get('csv'):
            raise ValueError('CSV が保存場所に登録されていません')
        used = meta['sources']
        add = remove = remove_rows = ext = ext_rows = mark = mark_rows = 0
        for r in con.execute('SELECT files, csv, decision, pick FROM items'):
            files = json.loads(r[0])
            cj = json.loads(r[1]) if r[1] else None
            has_file = any(files.values())
            if r[2] == 'delete':
                if cj:
                    remove += 1
                    remove_rows += cj['n']
                continue
            n = csvext_rows(files, cj, used, ext_ref, r[3] or '') if cj else 0
            if n:
                ext += 1
                ext_rows += n
            if r[2] == 'keep' and not cj and has_file:
                add += 1
            if r[2] == 'keep' and cj and not has_file:
                mark += 1
                mark_rows += cj['n']
        prof = dt_profile(con, meta)
    finally:
        con.close()
    return {'add': add, 'remove': remove, 'remove_rows': remove_rows, 'ext': ext, 'ext_rows': ext_rows,
            # CSV にしかない動画を「残す」とした本数と行数、印の設定
            'mark': mark, 'mark_rows': mark_rows, 'mark_info': mark_info(meta['csv'], cfg['settings']),
            'path': meta['csv']['path'], 'has_dt': meta['csv']['i_dt'] >= 0, 'dtfmt': meta['csv']['dtfmt'],
            'dt_source': cfg['settings'].get('dt_source', 'embedded'),
            'has_dtc': col_index(meta['csv'], 'datetimecorrected') >= 0,
            'dt_profile': ({'minute_only': prof['minute_only'], 'n_dt': prof['n_dt'], 'mtime': prof['mtime']}
                           if prof else None),
            # 追加する行に入る既定値（この CSV にある列だけ、見出しの順）
            'add_defaults': [[meta['csv']['header'][i], v] for i, v in
                             sorted(add_row_defaults(meta['csv'], cfg['settings'], meta['season']).items())]}


def added_row(it, meta, settings, cols, minute_only, refs=None, fixes=None):
    """CSV に足す 1 行（列の値のリスト）、DateTime の由来、DateTimeCorrected の由来を返す。

    it は、埋め込みの撮影日時を読み終えたもの（ensure_embedded のあと）。cols は {見出しの小文字: 列番号}。
    DateTime の由来は fill_datetime と同じ。DateTime 列がないか、行ごとに入力された値を使ったときは None。
    DateTimeCorrected の由来は (由来, 基準にした動画)（fill_dtc と同じ。行ごとに入力された値を使ったときは
    ('typed', None)）。DateTimeCorrected 列がなければ None。入れ方は Station ごとに決まる（station_dtc_mode）。
    refs は dtc_refs の結果（入れ方が 'prev' の Station があるときに渡す）。
    fixes は日時の修正（{照合キー: 秒}）。修正を入れてある動画では、DateTime にその補正を足した値を入れる
    （由来は ('fix', None)。行ごとに入力された値のほうが優先）。
    """
    csv_meta = meta['csv']
    used = meta['sources']
    ext_ref = settings.get('ext_ref', 'auto')
    fields = [''] * len(csv_meta['header'])
    defaults = add_row_defaults(csv_meta, settings, meta['season'],
                                season_folder_for(it, used, csv_meta, meta['season'], ext_ref))
    for i, val in defaults.items():
        fields[i] = val
    # 行ごとに入力された値は、既定値より優先する
    for name, val in (it['csv_fields'] or {}).items():
        i = cols.get(name.strip().casefold())
        if i is not None and i not in (csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file']):
            fields[i] = val
    # Season 列は、CSV の既存の行と同じ綴りにする。行によって綴りが違うときは、同じ Station の行の綴り、
    # それも決まらなければ Season 名
    fields[csv_meta['i_season']] = ((csv_meta.get('station_season') or {}).get(it['station'].casefold())
                                    or csv_meta.get('season_name') or meta['season'])
    # Station は、CSV にすでにある綴りがあればそれに合わせる
    fields[csv_meta['i_station']] = (csv_meta.get('station_names') or {}).get(it['station'].casefold(), it['station'])
    fields[csv_meta['i_file']] = ref_file(it['files'], used, ext_ref, it['pick'])[1][0]
    origin = None
    if csv_meta['i_dt'] >= 0 and not fields[csv_meta['i_dt']]:
        text, origin = fill_datetime(it, used, settings, csv_meta['dtfmt'], minute_only)
        fields[csv_meta['i_dt']] = text
    # DateTimeCorrected: 行ごとに入力された値があればそれを使い、なければ設定の入れ方で決める
    i_dtc = col_index(csv_meta, 'datetimecorrected')
    dtc = None
    if i_dtc >= 0:
        typed = set(cols.get(k.strip().casefold()) for k, v in (it['csv_fields'] or {}).items() if v)
        if i_dtc in typed:
            dtc = ('typed', None)
        elif fixes and it['key'] in fixes and csv_meta['i_dt'] >= 0:
            fields[i_dtc] = shifted_text(fields[csv_meta['i_dt']], fixes[it['key']],
                                         csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')) or 'NA'
            dtc = ('fix' if fields[i_dtc] != 'NA' else 'nodt', None)
        else:
            text, how, ref = fill_dtc(it, fields[csv_meta['i_dt']] if csv_meta['i_dt'] >= 0 else '',
                                      csv_meta, station_dtc_mode(meta, settings, it['station'])[0], refs)
            fields[i_dtc] = text
            dtc = (how, ref)
            if ref is not None:
                # 補正を引き継いだ動画の DateTimeIsOk と DateTimeChange も、同じ値にする（行ごとの入力があれば、そちら）
                for name, val in (('datetimeisok', ref['isok']), ('datetimechange', ref['change'])):
                    i = col_index(csv_meta, name)
                    if i >= 0 and val and i not in typed:
                        fields[i] = val
    return fields, origin, dtc


def export_csv(store, season, opts, job):
    """行の追加、行の削除、拡張子の更新を反映した CSV を、別名で書き出す。

    元の CSV は書き換えない。
    """
    cfg = store.config()
    settings = cfg['settings']
    ext_ref = settings.get('ext_ref', 'auto')
    do_add = bool(opts.get('add', True))
    do_remove = bool(opts.get('remove', True))
    do_ext = bool(opts.get('ext', True))
    do_mark = bool(opts.get('mark', True))
    con = store.connect(season)
    try:
        csv_meta = get_meta(con).get('csv')
    finally:
        con.close()
    if not csv_meta:
        raise ValueError('CSV が保存場所に登録されていません')
    # CSV が走査のあとに変わっていれば（ほかの Season の行を書き足したあとなど）、CSV だけを読み直してから書き出す。
    # 0.2.0 以前の走査結果（Station ごとの Season_sub_folder の記録がない）も、読み直してから書き出す
    refreshed = csv_changed(csv_meta) or 'station_sub' not in csv_meta
    if refreshed:
        run_scan(store, season, job, csv_only=True)
    con = store.connect(season)
    try:
        meta = get_meta(con)
        csv_meta = meta['csv']
        used = meta['sources']
        exts = set(meta['exts'])
        ignore_ext = meta['ignore_ext']
        header = csv_meta['header']
        cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(header)))}
        fmt = csv_meta['dtfmt']
        remove_keys = set()
        ext_new = {}
        to_add = []
        i_mark = mark_column(csv_meta, settings) if do_mark else -1
        mark_keys = set()
        for it in _iter_items(con):
            cj = it['csv']
            has_file = any(it['files'].values())
            if i_mark >= 0 and it['decision'] == 'keep' and cj and not has_file:
                mark_keys.add(it['key'])
            if it['decision'] == 'delete':
                if cj and do_remove:
                    remove_keys.add(it['key'])
                continue
            if do_ext and cj and csvext_rows(it['files'], cj, used, ext_ref, it['pick']):
                ext_new[it['key']] = ext_of(ref_file(it['files'], used, ext_ref, it['pick'])[1][0])
            if do_add and it['decision'] == 'keep' and not cj and has_file:
                to_add.append(it)
        job.update(phase='撮影日時を読み取り中', done=0, total=len(to_add))
        add_rows = []
        n_na = n_unreadable = n_emb = n_mtime = 0
        prof = dt_profile(con, meta)
        minute_only = bool(prof and prof['minute_only'])
        fixes = load_fixes(con)
        dtc_sets = dtc_fix_sets(con, meta, fixes)
        refs = dtc_refs(con, meta, fixes=fixes) if any(
            station_dtc_mode(meta, settings, it['station'])[0] == 'prev' for it in to_add) else {}
        dtc_counts = {}
        embedded = reads_embedded(settings)
        probe = lambda x: probe_embedded(meta, x) if embedded and x['dt_emb'] is None else False    # noqa: E731
        for n, (it, found) in enumerate(parallel_map(probe, to_add), 1):
            it['dt_unreadable'] = False
            if found is not False:
                store_embedded(con, it, found)
            if it.get('dt_unreadable'):
                n_unreadable += 1
            if n % 50 == 0:
                con.commit()
                job.update(done=n)
            fields, origin, dtc = added_row(it, meta, settings, cols, minute_only, refs, fixes)
            dtc_tally(dtc_counts, dtc)
            if origin == 'embedded':
                n_emb += 1
            elif origin == 'mtime':
                n_mtime += 1
            elif origin is not None:
                n_na += 1
            add_rows.append(fields)
        con.commit()
    finally:
        con.close()

    def keyfunc(station, filefield):
        fname = basename_any(filefield.strip())
        if not station.strip() or not fname:
            return None, '', ''
        return make_key(station, fname, ignore_ext, exts)

    out_dir = store.export_dir(season)
    base = os.path.splitext(os.path.basename(csv_meta['path']))[0]
    ts = stamp()
    dst = os.path.join(out_dir, '%s_updated_%s.csv' % (base, ts))
    removed_path = os.path.join(out_dir, '%s_removed_%s.csv' % (base, ts))
    job.update(phase='CSV を書き出し中', done=0, total=100)

    def prog(pos, size):
        job.update(done=int(100.0 * pos / max(1, size)))

    try:
        res = tm_csv.write_updated(csv_meta['path'], dst, csv_meta, meta['season'], keyfunc,
                                   remove_keys, ext_new, add_rows, removed_path, prog,
                                   marks=(i_mark, settings['mark_text'], mark_keys) if mark_keys else None,
                                   match=season_matcher(meta),
                                   sets={k: [dtc_row_value(csv_meta, off)] for k, off in dtc_sets.items()})
    except UnicodeEncodeError as e:
        raise ValueError('追加する行に、CSV の文字コード（%s）で表せない文字があります: %r'
                         % (csv_meta['encoding'], e.object[e.start:e.end]))
    res.update({'path': dst, 'removed_path': removed_path if res['removed'] else '',
                'added_na': n_na, 'added_unreadable': n_unreadable, 'added_embedded': n_emb,
                'added_mtime': n_mtime, 'minute_only': minute_only, 'source': csv_meta['path'],
                'mark_col': header[i_mark] if i_mark >= 0 else '', 'mark_text': settings.get('mark_text', ''),
                'mark_items': len(mark_keys), 'refreshed': refreshed,
                'dtc': dtc_result(csv_meta, dtc_counts),
                # 日時の修正で DateTimeCorrected を書き換えた動画の数と行数
                'dtc_fix_items': len(dtc_sets), 'dtc_fixed': res['set']})
    return res


def dtc_fix_sets(con, meta, fixes=None):
    """CSV に行がある動画のうち、日時の修正で DateTimeCorrected が変わるもの。{照合キー: 補正の秒数}

    修正を入れてあっても、CSV の値がすでにその日時になっている動画は入れない。
    """
    csv_meta = meta.get('csv') or {}
    if csv_meta.get('i_dt', -1) < 0 or col_index(csv_meta, 'datetimecorrected') < 0:
        return {}
    if fixes is None:
        fixes = load_fixes(con)
    out = {}
    if fixes:
        for key, cj_text, offset in con.execute(
                "SELECT i.key, i.csv, f.offset FROM items i JOIN dtc_fix f ON f.key = i.key WHERE i.csv != ''"):
            cj = json.loads(cj_text)
            vals = fixed_values(cj, csv_meta, offset)
            # 記録してある行（3 行まで）より行が多い動画は、残りの行が違う値かもしれないので、書き換えの対象にする
            if vals and (cj.get('n', 1) > len(cj.get('rows') or []) or not same_times(vals, cj.get('dtc') or [])):
                out[key] = offset
    return out


def dtc_row_value(csv_meta, offset):
    """CSV の書き換えで、その行の DateTimeCorrected に入れる値を決めるもの（write_updated の sets に渡す）。

    その行の DateTime に補正を足した値。DateTime を日時として読めない行と、すでにその日時になっている行は変えない。
    """
    i_dt, i_dtc = csv_meta['i_dt'], col_index(csv_meta, 'datetimecorrected')
    fmt = csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')

    def value(fields):
        new = shifted_text(fields[i_dt] if i_dt < len(fields) else '', offset, fmt)
        if new is None:
            return None
        old = fields[i_dtc] if i_dtc < len(fields) else ''
        if old.strip() and tm_media.parse_date_text(old) == tm_media.parse_date_text(new):
            return None
        return new
    return (i_dtc, tm_csv.RowValue(value))


# ---------------------------------------------------------------- CSV に行を書き足す（実行）

def add_basis_sources(used, settings):
    """「CSV に行を追加する」で、動画があることを確かめる保存場所（フォルダ型）。

    設定が auto のときは、名前に NAS を含む保存場所すべて（どれか 1 つに動画があればよい）。
    保存場所を選んであれば、その 1 つ。該当がなければ空のリスト。
    """
    folders = [s for s in used if s['type'] == 'folder']
    want = settings.get('csv_add_source', 'auto')
    if want and want != 'auto':
        return [s for s in folders if s['id'] == want]
    return [s for s in folders if 'nas' in s['name'].casefold()]


def csv_add_counts(store, season):
    """「CSV に行を追加する」の対象の本数（実行の前の確認用）。保存場所も CSV も読まない。"""
    cfg = store.config()
    con = store.connect(season)
    try:
        meta = get_meta(con)
        csv_meta = meta.get('csv')
        if not csv_meta:
            raise ValueError('CSV が保存場所に登録されていません')
        used = meta['sources']
        basis = add_basis_sources(used, cfg['settings'])
        ids = [s['id'] for s in basis]
        target = elsewhere = 0
        for (files_json,) in con.execute("SELECT files FROM items WHERE decision='keep' AND csv=''"):
            files = json.loads(files_json)
            if any(files.get(i) for i in ids):
                target += 1
            elif any(files.values()):
                elsewhere += 1
    finally:
        con.close()
    p = csv_meta['path']
    exists = os.path.isfile(p)
    changed = exists and csv_changed(csv_meta)
    return {
        # target: 書き足す対象（残す、基準の保存場所にある、CSV にない）
        # elsewhere: 残すと判断した CSV にない動画のうち、基準の保存場所にないもの（対象外）
        'target': target, 'elsewhere': elsewhere,
        'basis': [{'id': s['id'], 'name': s['name']} for s in basis],
        'choice': cfg['settings'].get('csv_add_source', 'auto'),
        'folders': [{'id': s['id'], 'name': s['name']} for s in used if s['type'] == 'folder'],
        'path': p, 'exists': exists, 'changed': changed, 'sources_changed': sources_changed(cfg, meta),
        'has_dt': csv_meta['i_dt'] >= 0, 'dt_source': cfg['settings'].get('dt_source', 'embedded'),
        'backup_dir': store.backup_dir(),
    }


def offline_roots(used):
    """フォルダ型の保存場所の場所のうち、いまつながっていないもの。"""
    return set(r for s in used if s['type'] == 'folder' for r in roots(s) if not os.path.isdir(r))


def _still_there(it, basis, offline, season):
    """基準の保存場所に、走査のときと同じサイズのファイルがいまもあるか。"""
    for s in basis:
        for f in it['files'].get(s['id']) or []:
            if root_of(s, f) in offline:
                continue
            try:
                st = os.stat(file_path(s, season, f))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size == f[1]:
                return True
    return False


def backup_csv(store, path, st, force=False):
    """CSV を書き換える前の控えを作る。(控えのパス, 新しく作ったか) を返す。

    force は、すでにある行を書き換えるとき（末尾に足すだけではないとき）。必ず全体を写す。

    控えは 1 日に 1 つ。その日の控えがすでにあり、そのあと CSV を変えたのが TrapMatch の書き足しだけなら、
    新しくは作らない（書き足した行は操作の記録に残っていて、控えからの差が分かるため）。
    それ以外（その日の最初の書き足し、ほかのプログラムが CSV を変えたあと）は、全体を写す。
    """
    today = datetime.now().strftime('%Y-%m-%d')
    same = os.path.normcase(os.path.abspath(path))
    last = None
    for e in store.operations():
        if e.get('op') in ('csv_add', 'csv_rewrite') and os.path.normcase(os.path.abspath(e.get('csv', ''))) == same:
            last = e
    if not force and last and (last.get('new_size'), last.get('new_mtime')) == (st.st_size, int(st.st_mtime)) \
            and last.get('backup_day') == today and last.get('backup') and os.path.isfile(last['backup']):
        return last['backup'], False
    d = store.backup_dir()
    os.makedirs(d, exist_ok=True)
    base, ext = os.path.splitext(os.path.basename(path))
    name = '%s_%s' % (base, stamp())
    dst = os.path.join(d, name + (ext or '.csv'))
    n = 1
    while os.path.exists(dst):          # すでにある控えには上書きしない
        n += 1
        dst = os.path.join(d, '%s_%d%s' % (name, n, ext or '.csv'))
    part = dst + '.part'
    try:
        shutil.copyfile(path, part)
        if os.path.getsize(part) != st.st_size:
            raise OSError('控えの大きさが元の CSV と違います')
        os.replace(part, dst)
    except OSError as e:
        try:
            os.remove(part)
        except OSError:
            pass
        raise ValueError('CSV の控えを作れませんでした（%s）。CSV は変更していません。' % (e.strerror or e))
    return dst, True


def csv_add_rows(store, season, opts, job):
    """「残す」と判断した動画のうち、基準の保存場所（NAS）にあって CSV にないものの行を、元の CSV に書き足す。"""
    return csv_apply(store, season, {}, job)


def csv_apply(store, season, opts, job):
    """判断を、元の CSV に反映する。

    opts:
      basis        'setting'（既定）: 行を足すのは、基準の保存場所（NAS）に動画があるもの
                   'any': どれかのフォルダ型の保存場所に動画があるもの（現存するすべての動画）
      decisions    行を足す対象の判断。['keep']（既定）、'delete'、'undecided'（未判断）を並べる
      flag_delete  「削除する」と判断した動画の行の DeleteFlag を TRUE にする（足す行も TRUE にする）。
                   どの保存場所にも動画がない行（CSV にしかない行）も、「削除する」と判断してあれば TRUE にする
      mark         CSV にしかない動画を「残す」と判断した行に、印（csvのみ）を付ける
      fix_dtc      日時の修正（動画ごとの補正）を DateTimeCorrected に書く（既定は書く）。CSV に行がある動画では、
                   その行の DateTime に補正を足した値に書き換える（判断の有無は問わない）。足す行にも使う

    行を足すだけのときは、CSV の末尾に書き足す（すでにある内容は書き換えない）。
    すでにある行を変えるとき（DeleteFlag、印、DateTimeCorrected）は、控えを必ず作り、新しい CSV を別の名前で書いて、
    元の CSV と 1 レコードずつ見比べてから置き換える。どちらも、書いたあとに CSV を読み直して確かめる。
    次の動画の行は足さずに件数を返す。
    - 保存場所に、走査のときと同じサイズのファイルが見つからない動画
    - 撮影日時が必要なのに、動画を読めなかった動画
    """
    basis_mode = opts.get('basis', 'setting')
    decisions = set('' if d == 'undecided' else d for d in (opts.get('decisions') or ['keep']))
    flag_delete = bool(opts.get('flag_delete'))
    do_mark = bool(opts.get('mark'))
    do_fix = bool(opts.get('fix_dtc', True))
    cfg = store.config()
    settings = cfg['settings']
    con = store.connect(season)
    try:
        meta = get_meta(con)
    finally:
        con.close()
    csv_meta = meta.get('csv')
    if not csv_meta:
        raise ValueError('CSV が保存場所に登録されていません')
    if sources_changed(cfg, meta):
        raise ValueError('保存場所の登録が、走査のあとに変わっています。「走査」をやり直してから実行してください。')
    used = meta['sources']
    if basis_mode == 'any':
        basis = [s for s in used if s['type'] == 'folder']
    else:
        basis = add_basis_sources(used, settings)
    if not basis:
        raise ValueError('動画があることを確かめる保存場所が決まっていません。'
                         '名前に NAS を含む保存場所がないので、保存場所を選んでください。')
    path = csv_meta['path']
    if not os.path.isfile(path):
        raise ValueError('CSV が見つかりません: %s' % path)
    offline = offline_roots(used)
    if all(r in offline for s in basis for r in roots(s)):
        raise ValueError('保存場所「%s」に接続できません（%s）。接続を確かめてください。'
                         % ('、'.join(s['name'] for s in basis), '、'.join(r for s in basis for r in roots(s))))

    # 1. CSV が走査のあとに変わっていれば、読み直してから対象を決める。
    #    0.2.0 以前の走査結果には、Station ごとの Season_sub_folder の記録がないので、そのときも読み直す
    #    0.4.0 以前の走査結果には、DeleteFlag の区分の記録がないので、そのときも読み直す
    refreshed = csv_changed(csv_meta) or 'station_sub' not in csv_meta or 'i_delflag' not in csv_meta
    if refreshed:
        run_scan(store, season, job, csv_only=True)

    # 2. 対象の動画を確かめ、足す行を作る
    con = store.connect(season)
    try:
        meta = get_meta(con)
        csv_meta = meta['csv']
        header = csv_meta['header']
        cols = {h.strip().casefold(): i for i, h in reversed(list(enumerate(header)))}
        i_dt = csv_meta['i_dt']
        i_delflag = csv_meta.get('i_delflag', -1)
        i_mark = mark_column(csv_meta, settings) if do_mark else -1
        mark_text = settings.get('mark_text', '')
        targets = []
        elsewhere = 0
        sets = {}            # 照合キー -> [(列番号, 値)]: DeleteFlag を TRUE にする動画
        mark_keys = set()    # 印を付ける動画
        changed_items = {}   # 照合キー -> (Station, ファイル名): すでにある行を変える動画
        n_no_delflag = n_lost = n_flag_lost = 0
        # 日時の修正: fixes は動画ごとの補正、dtc_sets は、そのうち CSV の行の DateTimeCorrected が変わる動画
        fixes = load_fixes(con) if do_fix else {}
        dtc_sets = dtc_fix_sets(con, meta, fixes) if do_fix else {}
        for it in _iter_items(con):
            cj = it['csv']
            if cj:
                if it['key'] in dtc_sets:
                    changed_items[it['key']] = (it['station'], cj['file'])
                has_video = any(it['files'].values())
                # lost: どの保存場所にも動画がない行（CSV にしかない行。削除の記録になっているものを除く）
                lost = not has_video and not it['flags'] & F_DELETED
                if it['decision'] == 'delete' and flag_delete:
                    # 「削除する」と判断した動画の行は、DeleteFlag を TRUE にする。動画がある行は、このあと退避先へ移す。
                    # どの保存場所にも動画がない行も、判断に従って TRUE にする（削除した動画の記録になり、不一致から外れる）
                    if i_delflag < 0:
                        n_no_delflag += 1
                        n_lost += lost
                    elif cj.get('df') != DF_TRUE:
                        sets[it['key']] = [(i_delflag, 'TRUE')]
                        changed_items[it['key']] = (it['station'], cj['file'])
                        n_flag_lost += lost
                    continue
                # 「削除する」のほかの判断では、動画がない行は変えずに残す（「残す」なら印を付ける）
                n_lost += lost
                if it['decision'] == 'keep' and i_mark >= 0 and mark_text and not has_video:
                    # すでに印が付いていると分かる行（記録してある行がすべて）は、書き換えの対象にしない
                    known = [r[i_mark] if i_mark < len(r) else '' for r in cj.get('rows') or []]
                    if not (cj['n'] <= len(known) and all(tm_csv.add_mark(v, mark_text) is None for v in known)):
                        mark_keys.add(it['key'])
                        changed_items[it['key']] = (it['station'], cj['file'])
                continue
            if it['decision'] not in decisions:
                continue
            if any(it['files'].get(s['id']) for s in basis):
                targets.append(it)
            elif any(it['files'].values()):
                elsewhere += 1
        prof = dt_profile(con, meta)
        minute_only = bool(prof and prof['minute_only'])
        # 一つ前の動画の補正は、この書き込みで書く日時の修正を含めて求める（書いたあとの CSV に合わせる）
        refs = dtc_refs(con, meta, fixes=fixes) if any(
            station_dtc_mode(meta, settings, it['station'])[0] == 'prev' for it in targets) else {}
        dtc_counts = {}
        i_dtc = col_index(csv_meta, 'datetimecorrected')
        dtc_marks = []       # (照合キー, 入れた値, 由来): 一覧で、新しく入れた日時の色を変えるための記録
        job.update(phase='動画を確かめ中', done=0, total=len(targets))
        rows = []
        added = []
        n_changed = n_unreadable = n_emb = n_mtime = n_na = n_added_true = n_read = 0
        embedded = reads_embedded(settings)

        def look(it):
            # 行を足す動画を 1 本ずつ確かめる: 走査のときと同じ大きさのファイルがいまもあるか。DateTime の取得元が
            # 埋め込みの撮影日時で、まだ読んでいなければ、動画を開いて読む。スレッドで動くので、ここでは保存しない
            if not _still_there(it, basis, offline, meta['season']):
                return 'changed', None
            typed = any(cols.get(k.strip().casefold()) == i_dt and v for k, v in (it['csv_fields'] or {}).items())
            if i_dt >= 0 and not typed and embedded and it['dt_emb'] is None:
                return 'read', probe_embedded(meta, it, offline)
            return 'ok', None

        t_look = time.time()
        for n, (it, (state, found)) in enumerate(parallel_map(look, targets), 1):
            if n % 20 == 0:
                con.commit()
                job.update(done=n)
            if state == 'changed':
                n_changed += 1
                continue
            it['dt_unreadable'] = False
            if state == 'read':
                n_read += 1
                store_embedded(con, it, found)
                if it.get('dt_unreadable'):
                    n_unreadable += 1
                    continue
            fields, origin, dtc = added_row(it, meta, settings, cols, minute_only, refs, fixes)
            dtc_tally(dtc_counts, dtc)
            if origin == 'embedded':
                n_emb += 1
            elif origin == 'mtime':
                n_mtime += 1
            elif origin is not None:
                n_na += 1
            if it['decision'] == 'delete' and flag_delete:
                if i_delflag >= 0:
                    fields[i_delflag] = 'TRUE'      # 削除と判断した動画の行は、DeleteFlag を TRUE にして足す
                    n_added_true += 1
                else:
                    n_no_delflag += 1
            rows.append(fields)
            added.append((it['key'], it['station'], it['stem']))
            if dtc is not None:
                dtc_marks.append((it['key'], fields[i_dtc], dtc[0]))
        con.commit()
    finally:
        con.close()

    res = {
        # flag_items: DeleteFlag を TRUE に書き換える動画、flagged: 書き換えた行数、
        # added_true: DeleteFlag を TRUE にして足した行数、no_delflag: 列がなくて TRUE にできなかった動画
        # lost: どの保存場所にも動画がない行の動画（削除済みを除く）のうち、行を変えずに残すもの
        # flag_lost: どの保存場所にも動画がない行で、「削除する」の判断に従って DeleteFlag を TRUE にする動画（flag_items の内数）
        'flag_items': len(sets), 'flagged': 0, 'added_true': 0, 'no_delflag': n_no_delflag, 'lost': n_lost,
        'flag_lost': n_flag_lost,
        'mark_items': len(mark_keys), 'marked': 0, 'rewritten': False, 'record_changes': '',
        # dtc_fix_items: 日時の修正で DateTimeCorrected を書き換える動画（CSV に行があるもの）、dtc_fixed: 書き換えた行数
        'dtc_fix_items': len(dtc_sets), 'dtc_fixed': 0, 'dtc_fix_verified': 0, 'dtc_fix_left': 0,
        'added': 0, 'path': path, 'targets': len(targets), 'elsewhere': elsewhere,
        'changed': n_changed, 'unreadable': n_unreadable,
        # 「動画を確かめ中」にかかった秒数と、そのうち撮影日時を読むために開いた動画の本数（遅いときの手がかり）
        'look_seconds': round(time.time() - t_look, 1), 'look_read': n_read,
        'added_embedded': n_emb, 'added_mtime': n_mtime, 'added_na': n_na, 'minute_only': minute_only,
        # 足す行の DateTimeCorrected の入れ方と、由来ごとの行数
        'dtc': dtc_result(csv_meta, dtc_counts),
        'basis': [s['name'] for s in basis], 'refreshed': refreshed,
        'offline': [s['name'] for s in used if s['type'] == 'folder' and any(r in offline for r in roots(s))],
        'backup': '', 'backup_new': False, 'record': '', 'verified': 0, 'unverified': [], 'refresh_error': '',
    }
    if not rows and not sets and not mark_keys and not dtc_sets:
        return res

    # 3. 書ける内容かを先に確かめ、控えを作ってから書き足す
    try:
        tm_csv.rows_text(csv_meta, rows).encode(tm_csv.text_encoding(csv_meta['encoding']))
        mark_text.encode(tm_csv.text_encoding(csv_meta['encoding']))
    except UnicodeEncodeError as e:
        raise ValueError('追加する行に、CSV の文字コード（%s）で表せない文字があります: %r'
                         % (csv_meta['encoding'], e.object[e.start:e.end]))
    changed_msg = 'CSV が、読み込んだあとにほかのプログラムで変更されました。CSV は変更していません。もう一度実行してください。'
    if csv_changed(csv_meta):
        raise ValueError(changed_msg)
    if sets or mark_keys or dtc_sets:
        # すでにある行を変える: 新しい CSV を別の名前で書き、元と見比べてから置き換える
        w = _csv_rewrite(store, meta, settings, rows, sets, mark_keys, i_mark, changed_items, res, job, changed_msg,
                         dtc_sets)
        res['added_true'] = n_added_true
        return _csv_after_write(store, season, meta, rows, added, sets, w, res, job, dtc_marks, dtc_sets, fixes)
    job.update(phase='CSV の控えを作成中', done=0, total=0)
    backup, backup_new = backup_csv(store, path, os.stat(path))
    job.update(phase='CSV に書き足し中', done=0, total=0)
    try:
        w = tm_csv.append_rows(path, csv_meta, rows, (csv_meta['size'], csv_meta['mtime']))
    except tm_csv.CsvChanged:
        raise ValueError(changed_msg)
    except tm_csv.AppendFailed as e:
        raise ValueError('CSV に書き足せませんでした（%s）。%s' % (e, (
            'CSV は書き足す前の状態です。ほかのアプリで CSV を開いていないか確かめてください。' if e.restored else
            'CSV の末尾に書きかけの行が残っている可能性があります。末尾を確かめてください（控え: %s）。' % backup)))
    res.update({'added': w['added'], 'old_size': w['old_size'], 'new_size': w['new_size'],
                'new_mtime': w['new_mtime'],
                'backup': backup, 'backup_new': backup_new, 'added_true': n_added_true})
    w['op'] = 'csv_add'
    return _csv_after_write(store, season, meta, rows, added, sets, w, res, job, dtc_marks, dtc_sets, fixes)


def _csv_rewrite(store, meta, settings, rows, sets, mark_keys, i_mark, changed_items, res, job, changed_msg,
                 dtc_sets=None):
    """すでにある行を変える書き換え。新しい CSV を別の名前で書き、元と見比べてから置き換える。

    置き換えるまでは、元の CSV に触れない。途中で失敗したときは、元の CSV はそのまま。
    dtc_sets は、日時の修正で DateTimeCorrected を書き換える動画（{照合キー: 補正の秒数}）。
    """
    dtc_sets = dtc_sets or {}
    csv_meta = meta['csv']
    path = csv_meta['path']
    ignore_ext = meta.get('ignore_ext', True)
    exts = set(meta.get('exts') or [])
    i_season, i_station, i_file = csv_meta['i_season'], csv_meta['i_station'], csv_meta['i_file']
    i_delflag = csv_meta.get('i_delflag', -1)
    need = max(i_season, i_station, i_file)
    match = season_matcher(meta)
    mark_text = settings.get('mark_text', '')

    def keyfunc(station, filefield):
        fname = basename_any(filefield.strip())
        if not station.strip() or not fname:
            return None, '', ''
        return make_key(station, fname, ignore_ext, exts)

    def allowed(fields):
        # 見比べのときに、その行で変えてよい列
        if len(fields) <= need or not match(fields[i_season].strip()):
            return ()
        key = keyfunc(fields[i_station], fields[i_file])[0]
        ok = set()
        if key in sets:
            ok.add(i_delflag)
        if key in mark_keys:
            ok.add(i_mark)
        if key in dtc_sets:
            ok.add(i_dtc)
        return ok

    i_dtc = col_index(csv_meta, 'datetimecorrected')
    i_dt = csv_meta.get('i_dt', -1)
    dtc_fmt = csv_meta.get('dtcfmt') or csv_meta.get('dtfmt')
    all_sets = {k: list(v) for k, v in sets.items()}
    for k, off in dtc_sets.items():
        all_sets.setdefault(k, []).append(dtc_row_value(csv_meta, off))

    def prog(pos, size):
        job.update(done=int(100.0 * pos / max(1, size)))

    job.update(phase='CSV の控えを作成中', done=0, total=0)
    backup, backup_new = backup_csv(store, path, os.stat(path), force=True)
    tmp = path + '.trapmatch-new'
    try:
        job.update(phase='新しい CSV を作成中', done=0, total=100)
        w = tm_csv.write_updated(path, tmp, csv_meta, meta['season'], keyfunc, set(), {}, rows, None, prog,
                                 (i_mark, mark_text, mark_keys) if mark_keys else None, match, all_sets)
        job.update(phase='書き換えた内容を確かめ中', done=0, total=100)
        cmp = tm_csv.compare_rewrite(path, tmp, csv_meta, allowed, prog)
        problems = []
        if cmp['records'] != w['records']:
            problems.append('レコードの数が合いません')
        if cmp['added'] != [list(r) for r in rows]:
            problems.append('末尾に足した行が、足すはずの行と違います')
        if len(cmp['changed']) != w['set'] + w['marked']:
            problems.append('書き換えた行の数が合いません')
        n_flag = n_dtc = 0
        for _n, i, old, new, fields in cmp['changed']:
            if i == i_delflag:
                n_flag += 1
                if new != 'TRUE':
                    problems.append('DeleteFlag が TRUE になっていない行があります')
            if i == i_mark and i != i_delflag and new != tm_csv.add_mark(old, mark_text):
                problems.append('印の付き方が違う行があります')
            if i == i_dtc and i_dtc >= 0:
                # DateTimeCorrected は、その行の DateTime に、その動画の補正を足した値でなければならない
                n_dtc += 1
                key = keyfunc(fields[i_station], fields[i_file])[0]
                want = shifted_text(fields[i_dt] if 0 <= i_dt < len(fields) else '', dtc_sets.get(key, 0), dtc_fmt)
                if key not in dtc_sets or new != want:
                    problems.append('DateTimeCorrected が、DateTime に補正を足した値になっていない行があります')
        if problems:
            raise ValueError('書き換えた CSV を元の CSV と見比べたところ、想定と違いました（%s）。'
                             'CSV は変更していません。' % '、'.join(sorted(set(problems))))
        if csv_changed(csv_meta):
            raise ValueError(changed_msg)
        try:
            os.replace(tmp, path)
        except OSError as e:
            raise ValueError('CSV を置き換えられませんでした（%s）。CSV は変更していません。'
                             'ほかのアプリで CSV を開いていないか確かめてください。' % (e.strerror or e))
    except BaseException:
        for p in (tmp, tmp + '.part'):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        raise
    st = os.stat(path)
    res.update({'added': w['added'], 'old_size': csv_meta['size'], 'new_size': st.st_size,
                'new_mtime': int(st.st_mtime),
                'backup': backup, 'backup_new': backup_new, 'rewritten': True,
                'flagged': n_flag, 'marked': w['marked'], 'dtc_fixed': n_dtc})
    # 書き換えた行の記録（どの動画の、どの列を、何から何に変えたか）
    try:
        base = os.path.splitext(os.path.basename(path))[0]
        rec = os.path.join(store.export_dir(meta['season']), '%s_changes_%s.csv' % (base, stamp()))
        header = csv_meta['header']
        with open(rec, 'w', encoding='utf-8-sig', newline='') as f:
            wr = csv.writer(f)
            wr.writerow(['Record', 'Station', 'File', 'Column', 'Old', 'New'])
            for n, i, old, new, fields in cmp['changed']:
                wr.writerow([n, fields[i_station] if i_station < len(fields) else '',
                             fields[i_file] if i_file < len(fields) else '',
                             header[i] if i < len(header) else i + 1, old, new])
        res['record_changes'] = rec
    except OSError as e:
        res['record_error'] = '%s' % e
    return {'op': 'csv_rewrite', 'added': w['added'], 'old_size': csv_meta['size'], 'new_size': st.st_size,
            'new_mtime': int(st.st_mtime), 'flagged': n_flag, 'marked': w['marked'], 'dtc_fixed': n_dtc}


def _csv_after_write(store, season, meta, rows, added, sets, w, res, job, dtc_marks=(), dtc_sets=None, fixes=None):
    """CSV を書いたあとの後始末: 操作の記録、足した行の控え、読み直しての確認。

    ここから先で失敗しても、CSV への書き込みは済んでいるので、結果は必ず返す。
    dtc_sets は DateTimeCorrected を書き換えた動画、fixes は使った日時の修正。CSV を読み直して、
    修正どおりの値になった動画の修正は片付ける（書く予定の値ではなくなるので）。
    """
    dtc_sets = dtc_sets or {}
    fixes = fixes or {}
    csv_meta = meta['csv']
    path = csv_meta['path']
    entry = {'at': now_text(), 'op': w['op'], 'version': VERSION, 'season': meta['season'], 'csv': path,
             'old_size': w['old_size'], 'old_mtime': csv_meta['mtime'],
             'new_size': w['new_size'], 'new_mtime': w['new_mtime'], 'rows': w['added'],
             'flagged': w.get('flagged', 0), 'marked': w.get('marked', 0),
             # 日時の修正で DateTimeCorrected を書き換えた行数（どの行を何から何に変えたかは record_changes の一覧）
             'dtc_fixed': w.get('dtc_fixed', 0),
             'backup': res['backup'], 'backup_day': datetime.now().strftime('%Y-%m-%d'), 'record': '',
             'record_changes': res.get('record_changes', ''),
             # 足した行の DateTimeCorrected の入れ方と、由来ごとの行数
             'dtc': res.get('dtc'),
             # 動画を確かめるのにかかった秒数、確かめた本数、撮影日時を読むために開いた本数
             'look': [res.get('look_seconds'), res.get('targets'), res.get('look_read')]}
    if rows:
        try:
            base = os.path.splitext(os.path.basename(path))[0]
            record = os.path.join(store.export_dir(meta['season']), '%s_added_%s.csv' % (base, stamp()))
            with open(record, 'w', encoding=csv_meta['encoding'], newline='') as f:
                f.write(tm_csv.rows_text(csv_meta, [csv_meta['header']] + rows))
            res['record'] = entry['record'] = record
        except (OSError, UnicodeError) as e:
            res['record_error'] = '%s' % e
    try:
        store.log_operation(entry)
    except OSError as e:
        res['log_error'] = '%s' % e
    if dtc_marks:
        # 足した行の DateTimeCorrected に入れた値を覚えておく（一覧で、新しく入れた日時の色を変える）
        try:
            con = store.connect(season)
            try:
                con.execute(SCHEMA_ADDED)
                con.executemany('INSERT OR REPLACE INTO dtc_added(key, value, origin, at) VALUES(?,?,?,?)',
                                [(k, v, o, entry['at']) for k, v, o in dtc_marks])
                con.commit()
            finally:
                con.close()
        except sqlite3.Error as e:
            res['mark_error'] = '%s' % e

    # CSV を読み直して、足した行が動画の行として読めること、DeleteFlag が TRUE になったことを確かめる
    try:
        run_scan(store, season, job, csv_only=True)
        con = store.connect(season)
        try:
            have = {}
            for key, cj in con.execute("SELECT key, csv FROM items WHERE csv != ''"):
                have[key] = json.loads(cj).get('df', 0) if key in sets else 0
        finally:
            con.close()
        res['verified'] = sum(1 for k, _s, _f in added if k in have)
        res['unverified'] = ['%s / %s' % (s, f) for k, s, f in added if k not in have][:10]
        res['flag_verified'] = sum(1 for k in sets if have.get(k) == DF_TRUE)
        if fixes:
            done, left = settle_fixes(store, season, set(dtc_sets) | set(k for k, _s, _f in added), fixes)
            res['dtc_fix_verified'] = sum(1 for k in dtc_sets if k in done)
            res['dtc_fix_left'] = left
    except Exception as e:  # noqa: BLE001  書き込みは済んでいるので、結果は返す
        res['refresh_error'] = '%s' % e
    return res


def _settle(con, csv_meta, keys=None, offsets=None, mark=False):
    """CSV の値が、すでに修正どおりになっている動画を調べ、その修正の記録を消す。片付いた動画の照合キーの集合を返す。

    修正（補正）を入れてある動画のうち、CSV の行の DateTimeCorrected が、DateTime に補正を足した値になっているものは、
    書く予定の値ではなくなるので、修正の記録を消す。keys を渡すと、その動画だけを調べる。
    offsets（{照合キー: 秒}）を渡すと、修正の記録がもうない動画も、その補正で確かめる（書いたあとの確認用）。
    mark が真なら、その値を「同期で入れた値」として覚えておく（一覧で色を変える）。
    """
    csv_meta = csv_meta or {}
    con.execute(SCHEMA_FIX)
    now = dict(con.execute('SELECT key, offset FROM dtc_fix'))
    cand = dict(now)
    for k, v in (offsets or {}).items():
        if keys is None or k in keys:
            cand[k] = v
    done = set()
    if not cand:
        return done
    if mark:
        con.execute(SCHEMA_ADDED)
    at = now_text()
    for key, cj_text in con.execute("SELECT key, csv FROM items WHERE csv != ''").fetchall():
        if key not in cand or (keys is not None and key not in keys):
            continue
        cj = json.loads(cj_text)
        vals = fixed_values(cj, csv_meta, cand[key])
        if vals and same_times(vals, cj.get('dtc') or []):
            done.add(key)
            if key in now:
                con.execute('DELETE FROM dtc_fix WHERE key = ?', (key,))
            if mark:
                con.execute('INSERT OR REPLACE INTO dtc_added(key, value, origin, at) VALUES(?,?,?,?)',
                            (key, (cj.get('dtc') or vals)[0], 'fix', at))
    return done


def settle_fixes(store, season, keys=None, offsets=None):
    """CSV に書いたあと（CSV を読み直したあと）に、書いた修正を片付ける。

    戻り値: (CSV の値が修正どおりになっていると確かめられた動画の照合キーの集合, まだ残っている修正の数)
    """
    con = store.connect(season)
    try:
        done = _settle(con, get_meta(con).get('csv'), keys, offsets, mark=True)
        left = con.execute('SELECT COUNT(*) FROM dtc_fix').fetchone()[0]
        con.commit()
    finally:
        con.close()
    return done, left


def dt_check(store, season, job, limit=300):
    """CSV の既存の DateTime と、動画に埋め込まれた撮影日時を突き合わせる。"""
    cfg = store.config()
    tzmode = cfg['settings']['embedded_tz']
    con = store.connect(season)
    try:
        meta = get_meta(con)
        if not meta.get('csv') or meta['csv']['i_dt'] < 0:
            raise ValueError('CSV に DateTime 列がありません')
        cand = []
        for r in con.execute('SELECT id, files, csv FROM items ORDER BY ord'):
            if not r[2]:
                continue
            cj = json.loads(r[2])
            if cj.get('dt') and cj['dt'].strip().upper() != 'NA' and r[1] != '{}':
                cand.append(r[0])
        step = max(1, len(cand) // limit)
        sample = cand[::step][:limit]
        job.update(phase='撮影日時を突き合わせ中', done=0, total=len(sample))
        res = {'sampled': len(sample), 'candidates': len(cand), 'no_embedded': 0, 'unparsed': 0,
               'unreadable': 0,
               'match': 0, 'within_minute': 0, 'differ': 0, 'offsets': {}, 'kinds': {}, 'tzmode': tzmode,
               'examples': []}
        probe = lambda x: probe_embedded(meta, x) if x['dt_emb'] is None else False       # noqa: E731
        for n, (it, found) in enumerate(parallel_map(probe, [_row_dict(con, i) for i in sample]), 1):
            it['dt_unreadable'] = False
            if found is not False:
                store_embedded(con, it, found)
            if n % 20 == 0:
                con.commit()
                job.update(done=n)
            if it.get('dt_unreadable') or it['dt_emb'] is None:
                res['unreadable'] += 1
                continue
            if it['dt_emb'] == 'NA':
                res['no_embedded'] += 1
                continue
            csv_dt = tm_media.parse_date_text(it['csv']['dt'])
            if csv_dt is None:
                res['unparsed'] += 1
                continue
            emb = tm_media.apply_tz(datetime.strptime(it['dt_emb'], '%Y-%m-%d %H:%M:%S'), it['dt_kind'], tzmode)
            res['kinds'][it['dt_kind']] = res['kinds'].get(it['dt_kind'], 0) + 1
            diff = (emb - csv_dt).total_seconds()
            if abs(diff) < 1:
                res['match'] += 1
            elif abs(diff) < 60:
                res['within_minute'] += 1
            else:
                res['differ'] += 1
                if len(res['examples']) < 5:
                    res['examples'].append({'station': it['station'], 'file': it['stem'],
                                            'csv': it['csv']['dt'], 'embedded': emb.strftime('%Y-%m-%d %H:%M:%S')})
            mins = int(round(diff / 60.0))
            res['offsets'][mins] = res['offsets'].get(mins, 0) + 1
        con.commit()
    finally:
        con.close()
    res['offsets'] = sorted(([k, v] for k, v in res['offsets'].items()), key=lambda kv: -kv[1])[:6]
    return res
