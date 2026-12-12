# -*- coding: utf-8 -*-
"""CSV の読み書き。

変更しない行は元のテキストのまま（1 バイトも変えずに）書き戻すため、
レコードを「元のテキスト」と「分解した列」の両方で扱う。
"""
import csv
import io
import os


def candidate_encodings(path):
    with open(path, 'rb') as f:
        head = f.read(3)
    if head == b'\xef\xbb\xbf':
        return ['utf-8-sig']
    return ['utf-8', 'cp932']


MAX_RECORD_LINES = 20


def _valid_multiline(text, ctx):
    """複数行にまたがるレコードが、本当に 1 レコードとして読めるかを確かめる。"""
    ncols = ctx.get('ncols')
    if not ncols:
        return True
    try:
        rows = list(csv.reader([text.rstrip('\r\n')], delimiter=ctx.get('delim') or ','))
    except csv.Error:
        return False
    return len(rows) == 1 and len(rows[0]) == ncols


def iter_raw_records(f, ctx=None):
    """CSV の 1 レコードごとに、改行を含む元のテキストを返す。

    引用符の中の改行を 1 レコードとして扱う（引用符の数が偶数になるまで行をつなぐ）。

    引用符が 1 つだけ紛れ込んだ行（「5" long」など）があると、以降の行が 1 つのレコードに
    つながってしまう。そこで、つないだ結果が見出しと同じ列数の 1 レコードとして読めないとき、
    または MAX_RECORD_LINES 行つないでも閉じないときは、対応の取れない引用符とみなして、
    つないだ行を 1 行ずつのレコードに戻す。回数は ctx['malformed'] に数える。
    ctx には、見出しを読んだあとで 'delim' と 'ncols'（列数）を入れておく。
    """
    if ctx is None:
        ctx = {}
    buf = None
    quotes = 0

    def give_up():
        ctx['malformed'] = ctx.get('malformed', 0) + 1

    for line in f:
        if buf is None:
            c = line.count('"')
            if c % 2 == 0:
                yield line
            else:
                buf = [line]
                quotes = c
        else:
            buf.append(line)
            quotes += line.count('"')
            if quotes % 2 == 0:
                text = ''.join(buf)
                if _valid_multiline(text, ctx):
                    yield text
                else:
                    give_up()
                    for one in buf:
                        yield one
                buf = None
            elif len(buf) >= MAX_RECORD_LINES:
                give_up()
                for one in buf:
                    yield one
                buf = None
    if buf is not None:
        if len(buf) > 1:
            give_up()
        for one in buf:
            yield one


def eol_of(raw):
    return raw[len(raw.rstrip('\r\n')):]


def parse_record(raw, delim):
    body = raw.rstrip('\r\n')
    if '"' not in body:
        return body.split(delim)
    try:
        return next(csv.reader([body], delimiter=delim))
    except (csv.Error, StopIteration):
        return body.split(delim)


def serialize(fields, delim, quote_all=False):
    """列の値を 1 行の CSV にする（改行は付けない）。

    quote_all のときは、元の CSV が文字列を引用符で囲む書き方（R の write.csv など）
    なので、空欄と NA 以外を引用符で囲む。
    """
    if quote_all:
        return delim.join(v if v in ('', 'NA') else '"' + v.replace('"', '""') + '"' for v in fields)
    buf = io.StringIO()
    csv.writer(buf, delimiter=delim, lineterminator='\n',
               quoting=csv.QUOTE_MINIMAL).writerow(fields)
    return buf.getvalue()[:-1]


def field_spans(body, delim):
    """1 レコードの元のテキストを、列ごとの (開始, 終了, 引用符つきか) に分ける。"""
    spans = []
    i = 0
    n = len(body)
    while True:
        if i < n and body[i] == '"':
            j = i + 1
            while j < n:
                if body[j] == '"':
                    if j + 1 < n and body[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            end = min(n, j + 1)
            k = body.find(delim, end)
            if k < 0:
                k = n
            if k == end:
                spans.append((i, end, True))
            else:                      # 引用符のあとに余分な文字がある（規格外）
                spans.append((i, k, False))
            i = k
        else:
            k = body.find(delim, i)
            if k < 0:
                k = n
            spans.append((i, k, False))
            i = k
        if i >= n:
            break
        i += len(delim)
        if i >= n:
            spans.append((n, n, False))
            break
    return spans


def replace_field(raw, delim, index, new_value, force_quote=False):
    """元のテキストの index 番目の列だけを new_value に置き換える。ほかは 1 文字も変えない。

    元の値が引用符で囲まれていれば、新しい値も囲む。force_quote のときは必ず囲む
    （文字列をすべて引用符で囲む書き方の CSV で、空欄や NA を文字列に置き換えるとき）。
    """
    eol = eol_of(raw)
    body = raw[:len(raw) - len(eol)] if eol else raw
    spans = field_spans(body, delim)
    if index >= len(spans):
        return None
    a, b, quoted = spans[index]
    need = (quoted or force_quote or delim in new_value or '"' in new_value
            or '\n' in new_value or '\r' in new_value)
    text = '"' + new_value.replace('"', '""') + '"' if need else new_value
    return body[:a] + text + body[b:] + eol


def _columns(header):
    cols = {}
    for i, h in enumerate(header):
        cols.setdefault(h.strip().casefold(), i)
    return cols


def read_season(path, season, progress=None, match=None):
    """CSV から対象の Season の行だけを読む。

    match を渡すと、Season 列の値がその Season のものかどうかを match(値) で決める
    （Season 名を先頭の文字だけで照合するときなど）。season は、その行に必ず含まれる文字列にする。
    渡さなければ、Season 列の値が season と同じ（大文字と小文字は区別しない）行を読む。
    """
    last = None
    for enc in candidate_encodings(path):
        try:
            return _read_season(path, season, enc, progress, match)
        except UnicodeDecodeError as e:
            last = e
    raise ValueError('CSV の文字コードを判定できません（UTF-8 と Shift_JIS を試しました）: %s' % last)


def _read_season(path, season, enc, progress, match=None):
    size = os.path.getsize(path)
    season_cf = season.strip().casefold()
    if match is None:
        match = lambda value: value.casefold() == season_cf    # noqa: E731
    stats = {}
    with open(path, 'rb') as fb:
        f = io.TextIOWrapper(fb, encoding=enc, newline='')
        it = iter_raw_records(f, stats)
        try:
            header_raw = next(it)
        except StopIteration:
            raise ValueError('CSV が空です')
        eol = eol_of(header_raw) or '\r\n'
        delim = '\t' if header_raw.count('\t') > header_raw.count(',') else ','
        header = [h.strip() for h in parse_record(header_raw, delim)]
        stats['delim'], stats['ncols'] = delim, len(header)
        quote_all = header_raw.lstrip().startswith('"')
        cols = _columns(header)
        missing = [n for n in ('season', 'station', 'file') if n not in cols]
        if missing:
            raise ValueError('CSV に必要な列がありません: %s（見つかった列: %s）' % (
                ', '.join(m.capitalize() for m in missing), ', '.join(header)))
        i_season, i_station, i_file = cols['season'], cols['station'], cols['file']
        i_dt = cols.get('datetime', -1)
        i_dtc = cols.get('datetimecorrected', -1)
        need = max(i_season, i_station, i_file)
        rows = []
        nrec = 0
        # CSV 全体の日時の書式を知るための見本（はじめの 20 レコードと、そのあと 5,000 レコードごと）。
        # この Season の行がまだ 1 つもないときに、足す行の日時の書式を CSV のほかの行に合わせるために使う
        dt_other, dtc_other = [], []
        for raw in it:
            nrec += 1
            if progress is not None and nrec % 20000 == 0:
                progress(fb.tell(), size)
            if (nrec <= 20 or nrec % 5000 == 0) and len(dt_other) < 400:
                sample = parse_record(raw, delim)
                if 0 <= i_dt < len(sample):
                    dt_other.append(sample[i_dt])
                if 0 <= i_dtc < len(sample):
                    dtc_other.append(sample[i_dtc])
            if season_cf not in raw.casefold():
                continue
            fields = parse_record(raw, delim)
            if len(fields) <= need:
                continue
            if not match(fields[i_season].strip()):
                continue
            rows.append(fields)
    return {
        'encoding': enc, 'eol': eol, 'delimiter': delim, 'header': header, 'quote_all': quote_all,
        'i_season': i_season, 'i_station': i_station, 'i_file': i_file, 'i_dt': i_dt,
        'rows': rows, 'records': nrec, 'malformed': stats.get('malformed', 0),
        'dt_other': dt_other, 'dtc_other': dtc_other,
    }


def replace_ext(file_field, new_ext):
    """File 列の値の拡張子だけを置き換える（前後の空白やフォルダ部分は保つ）。"""
    stripped = file_field.strip()
    lead = file_field[:len(file_field) - len(file_field.lstrip())]
    trail = file_field[len(file_field.rstrip()):]
    base, _old = os.path.splitext(stripped)
    return lead + base + '.' + new_ext + trail


def add_mark(old, text):
    """列の値に印（text）を付けた値を返す。すでに印が入っていれば None（変更なし）。

    空欄と NA は印に置き換える。ほかの文字が入っているときは、消さずに「; 」でつないで後ろに足す。
    """
    cur = old.strip()
    if text.casefold() in cur.casefold():
        return None
    if not cur or cur.upper() == 'NA':
        return text
    return cur + '; ' + text


def text_encoding(enc):
    """行を書き足すときの文字コード。先頭に BOM がある UTF-8 でも、途中に BOM は書かない。"""
    return 'utf-8' if enc.lower().replace('_', '-') == 'utf-8-sig' else enc


def rows_text(meta, rows):
    """行（列の値のリスト）を、その CSV の区切り、引用符の付け方、改行にそろえた文字列にする。"""
    eol = meta.get('eol') or '\n'
    qa = meta.get('quote_all', False)
    return ''.join(serialize(fields, meta['delimiter'], qa) + eol for fields in rows)


class CsvChanged(ValueError):
    """書き足そうとした CSV が、確かめたときの状態から変わっていた。"""


class AppendFailed(OSError):
    """書き足しに失敗した。restored は、CSV を書き足す前の長さに戻せたかどうか。"""

    def __init__(self, message, restored):
        OSError.__init__(self, message)
        self.restored = restored


def append_rows(path, meta, rows, expect=None):
    """CSV の末尾に行を書き足す。すでにある内容は 1 バイトも書き換えない。

    expect に (サイズ, 更新日時の秒) を渡すと、その状態から変わっていたら書かずに CsvChanged を出す。
    書いたあと、元の部分の長さと、書き足した内容を読み返して確かめる。
    途中で失敗したときは、書きかけの分だけを取り除いてから AppendFailed を出す。
    戻り値は {'old_size', 'new_size', 'new_mtime', 'added', 'text'}（text は書き足した文字列）。
    """
    st = os.stat(path)
    if expect is not None and (st.st_size, int(st.st_mtime)) != (int(expect[0]), int(expect[1])):
        raise CsvChanged('CSV が、読み込んだあとに変更されています')
    old = st.st_size
    text = ''
    if old:
        with open(path, 'rb') as f:
            f.seek(old - 1)
            if f.read(1) not in (b'\n', b'\r'):
                text = meta.get('eol') or '\n'       # 最後の行に改行がない: 行がつながらないように足す
    text += rows_text(meta, rows)
    data = text.encode(text_encoding(meta['encoding']))
    if not rows:
        return {'old_size': old, 'new_size': old, 'new_mtime': int(st.st_mtime), 'added': 0, 'text': ''}
    try:
        with open(path, 'ab') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with open(path, 'rb') as f:
            f.seek(old)
            back = f.read(len(data) + 1)
        if back != data:
            raise OSError('書き足した内容を読み返したところ、書いた内容と一致しませんでした')
    except OSError as e:
        raise AppendFailed('%s' % (e.strerror or e), _drop_partial(path, old, data))
    except BaseException:
        _drop_partial(path, old, data)
        raise
    st2 = os.stat(path)
    return {'old_size': old, 'new_size': st2.st_size, 'new_mtime': int(st2.st_mtime), 'added': len(rows),
            'text': text}


def _drop_partial(path, old, data):
    """書き足しに失敗したとき、元の長さに戻す。

    元の長さより後ろにあるのが、こちらが書こうとした内容の先頭部分だけのときに限る
    （ほかのプログラムが書いた内容を消さないため）。戻せたら True。
    """
    try:
        size = os.path.getsize(path)
        if size <= old:
            return True
        with open(path, 'rb') as f:
            f.seek(old)
            tail = f.read(len(data) + 1)
        if not data.startswith(tail):
            return False
        with open(path, 'r+b') as f:
            f.truncate(old)
        return True
    except OSError:
        return False


def cell_text(value, delim, quote_all=False):
    """列の値 1 つを、CSV に書く文字列にする（必要なときだけ引用符で囲む）。"""
    if quote_all:
        return value if value in ('', 'NA') else '"' + value.replace('"', '""') + '"'
    if delim in value or '"' in value or '\n' in value or '\r' in value:
        return '"' + value.replace('"', '""') + '"'
    return value


def append_fields(raw, delim, ncols, values, quote_all=False):
    """1 レコードの元のテキストの右端に、列を足す。すでにある部分は 1 文字も変えない。

    列が見出し（ncols 列）より少ないレコードは、空欄の列を補ってから足す。
    空の行（改行だけ）はそのまま返す。見出しより列が多いレコードは、足す位置がずれるので None を返す。
    """
    eol = eol_of(raw)
    body = raw[:len(raw) - len(eol)] if eol else raw
    if not body.strip():
        return raw
    n = body.count(delim) + 1 if '"' not in body else len(parse_record(body, delim))
    if n > ncols:
        return None
    return (body + delim * (ncols - n) + delim
            + delim.join(cell_text(v, delim, quote_all) for v in values) + eol)


class RowValue(object):
    """write_updated の sets に、値の代わりに渡す: その行の列の値のリストから、新しい値を決める関数。

    ほかの列の値から決まる値（DateTime に補正を足した DateTimeCorrected など）を書くときに使う。
    関数が None を返した行は、変えない。
    """

    def __init__(self, fn):
        self.fn = fn


def write_updated(src, dst, meta, season, keyfunc, remove_keys, ext_new, add_rows,
                  removed_path=None, progress=None, marks=None, match=None, sets=None, add_cols=None):
    """src を読みながら、変更を反映した CSV を dst に書く。

    remove_keys: 行を除く照合キーの集合
    ext_new:     照合キー -> 新しい拡張子（File 列の拡張子を書き換える）
    add_rows:    末尾に足す行（列の値のリスト）のリスト
    marks:       (列番号, 印の文字列, 照合キーの集合)。その行の列に印を付ける。None なら付けない
    match:       Season 列の値がこの Season のものかを決める関数（read_season と同じ）
    sets:        照合キー -> [(列番号, 値)]。その動画の行の、その列を値に書き換える（DeleteFlag を TRUE にするなど）。
                 すでにその値（大文字と小文字は区別しない）の行は変えない。
                 値の代わりに関数を渡すと、いまの値から新しい値を決める（関数(いまの値) -> 新しい値）。
                 RowValue を渡すと、その行の列の値のリストから決める（None なら、その行は変えない）
    add_cols:    見出しの右端に足す列名のリスト。すべてのレコードの右端に、空欄の列を足す。
                 足した列の番号（元の列数から順）を sets で指定した行には、その値を入れる。
                 空の行はそのままにする。見出しより列の多いレコードがあれば、ValueError（書かない）
    変更のないレコードは元のテキストのまま書く。戻り値は件数の辞書。
    """
    season_cf = season.strip().casefold()
    if match is None:
        match = lambda value: value.casefold() == season_cf    # noqa: E731
    size = os.path.getsize(src)
    # いったん別の名前（.part）に書き、最後まで書けたときだけ本来の名前にする。
    # 途中で失敗しても、不完全な CSV が「更新後の CSV」として残らないようにするため。
    final_dst, final_removed = dst, removed_path
    dst = dst + '.part'
    if removed_path:
        removed_path = removed_path + '.part'
    try:
        res = _write_updated(src, dst, meta, season_cf, keyfunc, remove_keys, ext_new, add_rows,
                             removed_path, progress, size, marks, match, sets, add_cols)
    except BaseException:
        for p in (dst, removed_path):
            try:
                if p and os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        raise
    os.replace(dst, final_dst)
    if removed_path and os.path.exists(removed_path):
        os.replace(removed_path, final_removed)
    return res


def _write_updated(src, dst, meta, season_cf, keyfunc, remove_keys, ext_new, add_rows,
                   removed_path, progress, size, marks=None, match=None, sets=None, add_cols=None):
    enc, delim, eol = meta['encoding'], meta['delimiter'], meta['eol']
    add_cols = list(add_cols or ())
    qa = meta.get('quote_all', False)
    blank_tail = [''] * len(add_cols)
    i_season, i_station, i_file = meta['i_season'], meta['i_station'], meta['i_file']
    need = max(i_season, i_station, i_file)
    n_removed = n_ext = nrec = n_marked = n_mark_kept = n_set = n_set_kept = 0
    sets = sets or {}
    i_mark, mark_text, mark_keys = marks if marks else (-1, '', ())
    rem = None
    ctx = {}
    with open(src, 'rb') as fb, open(dst, 'w', encoding=enc, newline='') as out:
        f = io.TextIOWrapper(fb, encoding=enc, newline='')
        it = iter_raw_records(f, ctx)
        try:
            header_raw = next(it)
        except StopIteration:
            raise ValueError('CSV が空です')
        # 読み込みのときと同じ規則でレコードを区切る
        ncols = len(parse_record(header_raw, delim))
        ctx['delim'], ctx['ncols'] = delim, ncols
        if add_cols:
            # 見出しの右端に列名を足す。元の見出しの文字は変えない
            heol = eol_of(header_raw)
            header_raw = (header_raw[:len(header_raw) - len(heol)] + delim
                          + delim.join(cell_text(c, delim, qa) for c in add_cols) + (heol or eol))
        out.write(header_raw)
        last = header_raw
        try:
            for raw in it:
                nrec += 1
                if progress is not None and nrec % 20000 == 0:
                    progress(fb.tell(), size)
                tail = blank_tail
                if season_cf in raw.casefold():
                    fields = parse_record(raw, delim)
                    if len(fields) > need and match(fields[i_season].strip()):
                        key, _stem, ext = keyfunc(fields[i_station], fields[i_file])
                        if key is not None and key in remove_keys:
                            n_removed += 1
                            if removed_path:
                                if rem is None:
                                    rem = open(removed_path, 'w', encoding=enc, newline='')
                                    rem.write(header_raw if eol_of(header_raw) else header_raw + eol)
                                rem.write(raw if eol_of(raw) else raw + eol)
                            continue
                        new_ext = ext_new.get(key) if key is not None else None
                        if new_ext and ext and ext.lower() != new_ext.lower():
                            new_file = replace_ext(fields[i_file], new_ext)
                            changed = replace_field(raw, delim, i_file, new_file)
                            if changed is None:
                                fields[i_file] = new_file
                                changed = serialize(fields, delim) + eol_of(raw)
                            raw = changed
                            n_ext += 1
                        if key is not None and i_mark >= 0 and key in mark_keys:
                            if len(fields) <= i_mark:
                                fields += [''] * (i_mark + 1 - len(fields))     # 列が足りない行は、列を補って書く
                            marked = add_mark(fields[i_mark], mark_text)
                            if marked is None:
                                n_mark_kept += 1
                            else:
                                qa = meta.get('quote_all', False)
                                changed = replace_field(raw, delim, i_mark, marked, force_quote=qa)
                                if changed is None:
                                    fields[i_mark] = marked
                                    changed = serialize(fields, delim, qa) + eol_of(raw)
                                raw = changed
                                n_marked += 1
                        for i_set, val in (sets.get(key) or ()) if key is not None else ():
                            if add_cols and i_set >= ncols:
                                # 足した列の値: レコードの右端に足すときに入れる
                                if callable(val):
                                    val = val('')
                                if val:
                                    if tail is blank_tail:
                                        tail = list(blank_tail)
                                    tail[i_set - ncols] = val
                                    n_set += 1
                                continue
                            if len(fields) <= i_set:
                                fields += [''] * (i_set + 1 - len(fields))
                            if isinstance(val, RowValue):
                                val = val.fn(fields)
                                if val is None:
                                    n_set_kept += 1
                                    continue
                            elif callable(val):
                                val = val(fields[i_set])
                            if fields[i_set].strip().casefold() == val.casefold():
                                n_set_kept += 1
                                continue
                            changed = replace_field(raw, delim, i_set, val)
                            if changed is None:
                                # 列が足りない行（ほかのプログラムが、列を足す前の形で書き足した行など）:
                                # 元の文字は変えずに、右端に空欄の列を補ってから値を入れる
                                e = eol_of(raw)
                                body = raw[:len(raw) - len(e)] if e else raw
                                have = len(field_spans(body, delim))
                                changed = body + delim * (i_set - have + 1) + cell_text(val, delim, qa) + e
                            fields[i_set] = val
                            raw = changed
                            n_set += 1
                if add_cols:
                    if raw.count('"') % 2:
                        raise ValueError('CSV の %d 番目のレコードは、引用符（"）の対応が取れていないので、'
                                         '列を足せません。CSV のその行を確かめてください。' % nrec)
                    raw = append_fields(raw, delim, ncols, tail, qa)
                    if raw is None:
                        raise ValueError('CSV の %d 番目のレコードは、見出し（%d 列）より列が多いので、'
                                         '列を足せません。CSV のその行を確かめてください。' % (nrec, ncols))
                out.write(raw)
                last = raw
        finally:
            if rem is not None:
                rem.close()
        if add_rows:
            if not eol_of(last):
                out.write(eol)
            for fields in add_rows:
                out.write(serialize(fields, delim, meta.get('quote_all', False)) + eol)
    return {'removed': n_removed, 'ext_updated': n_ext, 'added': len(add_rows), 'records': nrec,
            'marked': n_marked, 'mark_kept': n_mark_kept, 'set': n_set, 'set_kept': n_set_kept}


def compare_rewrite(old_path, new_path, meta, allowed, progress=None, add_cols=None):
    """書き換えた CSV を、元の CSV と 1 レコードずつ見比べる。書き換えの処理とは別の手順で確かめるためのもの。

    allowed(元の行の列の値) は、その行で変えてよい列番号の集合を返す（変更の対象でない行では空の集合）。
    add_cols は、見出しの右端に足したはずの列名。足した列は、元の値が空欄だったものとして見比べる
    （変えてよい行でなければ、空欄でなければならない）。
    次のどれかに当たれば ValueError を出す。
    - 元のレコードが、新しい CSV で欠けている、順序が違う
    - 変えてよい列のほかが違う
    - 列を足したとき: 列の数が合わない、元の文字が変わっている、空の行が変わっている
    戻り値は {'records': 元のレコード数, 'changed': [(レコード番号, 列番号, 元の値, 新しい値, 新しい行の列の値)],
    'added': [末尾に足されたレコードの列の値]}。
    """
    enc, delim = meta['encoding'], meta['delimiter']
    size = os.path.getsize(old_path)
    changed, added = [], []
    n = 0
    with open(old_path, 'rb') as fa, open(new_path, 'rb') as fb:
        ta = io.TextIOWrapper(fa, encoding=enc, newline='')
        tb = io.TextIOWrapper(fb, encoding=enc, newline='')
        ca, cb = {}, {}
        ia, ib = iter_raw_records(ta, ca), iter_raw_records(tb, cb)
        try:
            ha, hb = next(ia), next(ib)
        except StopIteration:
            raise ValueError('CSV が空です')
        add_cols = list(add_cols or ())
        k_add = len(add_cols)
        ncols = len(parse_record(ha, delim))
        ca['delim'] = cb['delim'] = delim
        ca['ncols'], cb['ncols'] = ncols, ncols + k_add
        prev_a = ha
        if k_add:
            if parse_record(hb, delim) != parse_record(ha, delim) + add_cols \
                    or not hb.startswith(ha.rstrip('\r\n')):
                raise ValueError('見出しの行が、元の見出しに列を足したものになっていません')
        elif ha != hb and ha.rstrip('\r\n') != hb.rstrip('\r\n'):
            raise ValueError('見出しの行が元の CSV と違います')
        for ra in ia:
            n += 1
            if progress is not None and n % 20000 == 0:
                progress(fa.tell(), size)
            try:
                rb = next(ib)
            except StopIteration:
                raise ValueError('元の CSV の %d 番目のレコードから後ろが、新しい CSV にありません' % n)
            prev_a = ra
            if k_add:
                body_a = ra.rstrip('\r\n')
                if not body_a.strip():
                    if rb != ra:
                        raise ValueError('%d 番目のレコード（空の行）が変わっています' % n)
                    continue
                xa, xb = parse_record(ra, delim), parse_record(rb, delim)
                if len(xa) > ncols or len(xb) != ncols + k_add:
                    raise ValueError('%d 番目のレコードの列の数が合いません' % n)
                ok = allowed(xa)
                xa = xa + [''] * (len(xb) - len(xa))
                old_part_changed = False
                for i, (va, vb) in enumerate(zip(xa, xb)):
                    if va != vb:
                        if i not in ok:
                            raise ValueError('%d 番目のレコードの、変えてはいけない列（%d 列目）が変わっています' % (n, i + 1))
                        changed.append((n, i, va, vb, xb))
                        if i < ncols:
                            old_part_changed = True
                if not old_part_changed and not rb.startswith(body_a):
                    raise ValueError('%d 番目のレコードの、元の文字が変わっています' % n)
                continue
            if ra == rb:
                continue
            xa, xb = parse_record(ra, delim), parse_record(rb, delim)
            if xa == xb and ra.rstrip('\r\n') == rb.rstrip('\r\n'):
                continue                    # 最後の行に改行を補っただけ
            ok = allowed(xa)
            if len(xb) < len(xa):
                raise ValueError('%d 番目のレコードの列が減っています' % n)
            xa = xa + [''] * (len(xb) - len(xa))
            for i, (va, vb) in enumerate(zip(xa, xb)):
                if va != vb:
                    if i not in ok:
                        raise ValueError('%d 番目のレコードの、変えてはいけない列（%d 列目）が変わっています' % (n, i + 1))
                    changed.append((n, i, va, vb, xb))
        for rb in ib:
            added.append(parse_record(rb, delim))
    return {'records': n, 'changed': changed, 'added': added}
