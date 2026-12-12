'use strict';
(function () {
  // ------------------------------------------------------------ 共通
  const $ = (id) => document.getElementById(id);
  const enc = encodeURIComponent;
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ESC[c]);
  const nf = (n) => Number(n || 0).toLocaleString('ja-JP');

  const F = { MISSING: 1, CSVONLY: 2, SIZE: 4, DUP: 8, EXTDIFF: 16, CSVEXT: 32, ZERO: 64, DELETED: 128 };
  const NEEDS = F.MISSING | F.CSVONLY | F.SIZE | F.DUP | F.ZERO;   // 判断が必要な状態
  const OKBIT = 0x1000;
  // [ビット, 名前, 色の種類, 一覧での短い名前, 補足]
  // CSV にだけ行がある動画（どのフォルダにも動画がない）は、2 つに分かれる。DeleteFlag が TRUE でない行は「CSV のみ（未削除）」で、
  // 判断が必要。DeleteFlag がすべて TRUE の行は「CSV のみ（削除済み）」で、削除した動画の記録（不一致ではない）。
  // 2 つを足すと、所在パターンの「（フォルダの保存場所）になし」の本数になる
  const STATE_DEFS = [
    [F.MISSING, '欠け', 'miss', '欠け'],
    [F.CSVONLY, 'CSV のみ（未削除）', 'miss', 'CSV のみ', 'CSV に行があり、どの保存場所にも動画がなく、DeleteFlag が TRUE でない動画です（判断が必要）。「削除する」と判断すると、同期で DeleteFlag を TRUE にして「削除済み」に移します'],
    [F.DELETED, 'CSV のみ（削除済み）', 'info', '削除済み', 'CSV に行があり、どの保存場所にも動画がなく、DeleteFlag がすべて TRUE の動画です。削除した動画の記録で、不一致には数えません'],
    [F.SIZE, 'サイズ違い', 'bad', 'サイズ違い'],
    [F.DUP, '場所内の重複', 'bad', '重複'], [F.EXTDIFF, '拡張子違い', 'info', '拡張子'], [F.CSVEXT, 'CSV の拡張子違い', 'info', 'CSV 拡張子'],
    [F.ZERO, 'サイズ 0', 'bad', 'サイズ 0'],
  ];
  // CSV の Species 列の区分（1: NA、2: Add、4: そのほかの種名）と、DeleteFlag 列の区分（1: FALSE、2: TRUE、4: そのほか）
  function speciesHtml(code) {
    if (!code) return '';
    const p = [];
    if (code & 1) p.push('<span class="sp na">NA</span>');
    if (code & 2) p.push('<span class="sp add">Add</span>');
    if (code & 4) p.push('<span class="sp">Others</span>');
    return p.join('<span class="sp na">/</span>');
  }
  function delflagHtml(code) {
    if (!code) return '';
    const p = [];
    if (code & 2) p.push('<span class="df on">TRUE</span>');
    if (code & 1) p.push('<span class="df">FALSE</span>');
    if (code & 4) p.push('<span class="df">NA</span>');
    return p.join('<span class="df">/</span>');
  }
  const DEC = { '': '未判断', k: '残す', d: '削除する', e: '例外として残す' };
  const DEC_SHORT = { '': '', k: '残す', d: '削除', e: '例外' };
  const DEC_API = { '': '', k: 'keep', d: 'delete', e: 'except' };
  const DEC_CODE = { '': '', keep: 'k', delete: 'd', except: 'e' };
  const ROW_H = 28;
  const UI_VERSION = '0.9.1';      // この画面のプログラムの版（tm_core.py の VERSION と同じにする）

  const S = {
    cfg: null, ffmpeg: false, dataDir: '', season: '', data: null, busy: false,
    rows: [], byId: new Map(), view: [], cur: -1, sel: new Set(), anchor: -1,
    // cols: 列ごとの絞り込み（列の名前 -> 選んだ値の Set）。Excel のフィルターと同じで、選んだ値の行だけを出す
    filt: { mismatch: true, undecided: false, pair: null, states: 0, mask: null, station: null, q: '', cols: {} },
    stCount: null, stLack: [], undo: null, detail: null, detailReq: 0, speed: 1,
    nsrc: 0, full: 0, loadReq: 0, deciding: false, scanning: false,
    // dtcReadReq: 動画の日時の自動読み取りの番号（Season を開き直したら、前の読み取りをやめる）。dtcProg: その途中経過
    // stBack: Station ごとの、日時が戻っている動画の本数
    dtcReadReq: 0, dtcProg: '', dtcRetry: false, stBack: [],
    // fixStop: 日時の修正を前後の動画に入れるとき、カメラの時計が戻ったところを越えない
    fixStop: true,
    // 前後の動画: 絞り込んだ一覧に足した「一つ前」「一つ後」の動画（id -> 1: 一つ前、2: 一つ後、3: 両方）
    ctx: new Map(), nreal: 0, showCtx: true, folderMask: 0,
  };
  const CTX_LABEL = { 1: ['一つ前'], 2: ['一つ後'], 3: ['一つ後', '一つ前'] };
  try { S.showCtx = localStorage.getItem('tm.ctx') !== '0'; } catch (e) { /* 保存できない環境では既定のまま */ }

  async function api(path, body) {
    const opt = body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    const r = await fetch(path, opt);
    let j = null;
    try { j = await r.json(); } catch (e) { /* 本文なし */ }
    if (!r.ok) throw new Error((j && j.error) || ('エラー ' + r.status));
    return j;
  }

  let toastTimer = 0;
  // ms を渡すと、その長さだけ出す（長い知らせ用）
  function toast(text, isErr, ms) {
    const t = $('toast');
    t.textContent = text;
    t.className = isErr ? 'err' : '';
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, ms || (isErr ? 6000 : 2600));
  }

  function fmtSize(b) {
    if (b < 1024) return b + ' B';
    if (b < 1048576) return (b / 1024).toFixed(0) + ' KB';
    if (b < 1073741824) return (b / 1048576).toFixed(1) + ' MB';
    return (b / 1073741824).toFixed(2) + ' GB';
  }
  function fmtTime(t) {
    const d = new Date(t * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }
  function tagsHtml(flags, short) {
    let h = '';
    for (const [bit, label, cls, brief] of STATE_DEFS) if (flags & bit) h += `<span class="tag ${cls}">${short ? brief : label}</span>`;
    return h || '<span class="tag ok">一致</span>';
  }
  function ctxTags(cx) {
    return CTX_LABEL[cx].map((t) => `<span class="tag ctx">${t}</span>`).join('');
  }
  function stateTitle(flags) {
    return STATE_DEFS.filter((s) => flags & s[0]).map((s) => s[1]).join('、') || '一致';
  }

  // ------------------------------------------------------------ 窓
  let modalClose = null;
  function openModal(html, narrow, onClose) {
    const box = $('modalBox');
    box.onclick = null;
    box.oninput = null;
    box.onchange = null;
    box.className = narrow ? 'narrow' : '';
    box.innerHTML = html;
    $('modal').hidden = false;
    modalClose = onClose || null;
    const first = box.querySelector('[autofocus]') || box.querySelector('button.primary');
    if (first) first.focus({ preventScroll: true });
    $('modal').scrollTop = 0;
    return box;
  }
  function closeModal() {
    $('modal').hidden = true;
    $('modalBox').innerHTML = '';
    const cb = modalClose;
    modalClose = null;
    if (cb) cb();
    $('tbody').focus({ preventScroll: true });
  }
  $('modal').addEventListener('mousedown', (e) => { if (e.target === $('modal')) closeModal(); });

  function confirmBox(message, okLabel, danger) {
    return new Promise((resolve) => {
      let done = false;
      const finish = (v) => { if (!done) { done = true; resolve(v); } };
      const box = openModal(
        `<p>${esc(message)}</p><div class="mfoot"><button data-x="0">やめる</button>` +
        `<button data-x="1" class="${danger ? 'danger' : 'primary'}" autofocus>${esc(okLabel || '実行する')}</button></div>`,
        true, () => finish(false));
      box.onclick = (e) => {
        const x = e.target.getAttribute && e.target.getAttribute('data-x');
        if (x === null || x === undefined) return;
        finish(x === '1');
        closeModal();
      };
    });
  }

  // ------------------------------------------------------------ ジョブ
  function setBusy(b) {
    S.busy = b;
    $('btnScan').disabled = b;
    $('btnExport').disabled = b;
    if (!b) setScanning(false);
  }
  // 走査中は判断やメモを受け付けない（走査の最後に作業状態を書き直すので、その間の変更が失われるため）
  function setScanning(on) {
    S.scanning = on;
    document.body.classList.toggle('scanning', on);
  }
  function blockedByScan() {
    if (!S.scanning) return false;
    toast('走査が終わるまで、判断とメモは変更できません');
    return true;
  }
  function watchJob(onDone, onTick) {
    setBusy(true);
    $('jobbar').hidden = false;
    const tick = async () => {
      let j = null;
      try { j = (await api('/api/job')).job; } catch (e) { setTimeout(tick, 1000); return; }
      if (!j) { $('jobbar').hidden = true; setBusy(false); return; }
      const text = j.phase + (j.total ? `  ${nf(j.done)} / ${nf(j.total)}` : '');
      $('jobText').textContent = text;
      if (onTick && j.state === 'running') onTick(text, j);
      $('jobFill').style.width = j.total ? (100 * j.done / j.total).toFixed(1) + '%' : '0%';
      if (j.state === 'running') { setTimeout(tick, 350); return; }
      $('jobbar').hidden = true;
      setBusy(false);
      if (onDone) onDone(j);
    };
    tick();
  }

  // ------------------------------------------------------------ 起動
  async function init() {
    let st;
    try { st = await api('/api/state'); } catch (e) { toast('サーバーに接続できません: ' + e.message, true); return; }
    S.cfg = st.config;
    S.ffmpeg = st.ffmpeg;
    S.dataDir = st.data_dir;
    $('ver').textContent = st.version;
    if (st.version !== UI_VERSION) {
      // プログラムのファイルは更新されたのに、古い版のサーバーが動いたまま（起動し直していない）
      const el = $('verNotice');
      el.textContent = `プログラムは ${UI_VERSION} に更新されていますが、古い版（${st.version}）が動いたままです。` +
        '新しい機能はまだ使えません。黒い窓（タイトルが TrapMatch の窓）を閉じてから、TrapMatch を起動し直してください。';
      el.hidden = false;
    }
    fillSeasons([], st.projects);
    refreshSeasons();
    const last = localStorage.getItem('tm.season') || (st.projects[0] && st.projects[0].season) || '';
    if (st.job && st.job.state === 'running') {
      $('season').value = st.job.season;
      if (st.job.kind === 'scan') { setScanning(true); showEmpty('走査中です。終わると一覧が出ます。'); }
      else loadSeason(st.job.season);
      watchJob((j) => afterJob(j));
    } else if (usableSources() < 2) {
      // はじめての起動（HDD と CSV の場所がまだ入っていない）
      showEmpty('はじめに「保存場所と設定」で、照合する保存場所（HDD、NAS、CSV）の場所を入れてください。');
      openSettings();
    } else if (last) {
      $('season').value = last;
      loadSeason(last);
    } else {
      showEmpty('Season を選んで「走査」を押してください。');
    }
    updateStatus();
  }

  function fillSeasons(seasons, projects) {
    S.projects = (projects || []).map((p) => p.season);      // 走査済みの Season の名前
    const done = new Map((projects || []).map((p) => [p.season.toLowerCase(), p]));
    const names = seasons.slice();
    for (const p of projects || []) if (!names.some((n) => n.toLowerCase() === p.season.toLowerCase())) names.push(p.season);
    $('seasonList').innerHTML = names.map((n) => {
      const p = done.get(n.toLowerCase());
      return `<option value="${esc(n)}">${p ? '走査済み ' + esc(p.scanned_at) : ''}</option>`;
    }).join('');
  }
  async function refreshSeasons() {
    try {
      const r = await api('/api/seasons');
      fillSeasons(r.seasons, r.projects);
    } catch (e) { /* 一覧が取れなくても入力はできる */ }
  }

  function showEmpty(text) {
    const e = $('empty');
    e.textContent = text;
    e.hidden = !text;
  }

  async function loadSeason(season) {
    season = season.trim();
    if (!season) return;
    const req = ++S.loadReq;
    let d;
    try { d = await api('/api/items?season=' + enc(season)); } catch (e) {
      if (req === S.loadReq) toast(e.message, true);
      return;
    }
    if (req !== S.loadReq) return;      // あとから別の Season を選び直した: この応答は使わない
    flushSaves();
    S.season = d.season || season;      // 以後の操作は、いま画面に出ている Season に対して行う
    localStorage.setItem('tm.season', S.season);
    if (!d.scanned) {
      clearData();
      showEmpty(`「${season}」はまだ走査していません。「走査」を押すと、保存場所を読んで照合します（ファイルは変更しません）。`);
      return;
    }
    $('season').value = S.season;
    setData(d);
  }

  function clearData() {
    stopPlayer();
    S.detailReq++;   // 読み込み中の詳細は、戻ってきても描かない（一覧が空のあいだに描くと落ちる）
    S.data = null; S.rows = []; S.byId = new Map(); S.view = []; S.cur = -1; S.sel.clear(); S.detail = null;
    S.ctx = new Map(); S.nreal = 0;
    S.dtcReadReq++; S.dtcProg = ''; S.dtcRetry = false;
    $('detail').classList.remove('stale');
    $('rows').innerHTML = ''; $('spacer').style.height = '0px'; $('thead').innerHTML = '';
    $('detail').innerHTML = ''; $('srcBtns').innerHTML = '';
    $('pairs').innerHTML = ''; $('states').innerHTML = ''; $('patterns').innerHTML = ''; $('stationList').innerHTML = '';
    $('scanInfo').textContent = ''; $('notice').hidden = true;
    closeColMenu();
    stageMsg('一覧の動画を選ぶと、ここで再生します');
    updateToolbar(); updateStatus();
  }

  function setData(d) {
    stopPlayer();
    S.data = d;
    S.nsrc = d.sources.length;
    S.full = (1 << S.nsrc) - 1;
    S.folderMask = 0;
    d.sources.forEach((x, b) => { if (x.type === 'folder') S.folderMask |= 1 << b; });
    S.ctx = new Map(); S.nreal = 0;
    S.rows = d.items.map((a) => ({
      id: a[0], st: a[1], stem: a[2], stemL: a[2].toLowerCase(), mask: a[3], flags: a[4], dec: a[5], memo: a[6], cells: a[7],
      // nw: DateTimeCorrected の値の区分。0 = CSV にある値、1 = これから CSV に入る値、2 = 同期で入れた値、3 = 動画の日時を読む前で未定
      // 4 = 日時の修正で、同期のときに CSV の値を書き換える値
      sp: a[8] || 0, df: a[9] || 0, dtc: a[10] || '', nw: a[11] || 0,
      // pk: 「正とするファイル」に選んだ保存場所（一覧の列の番号。選んでいなければ -1）
      pk: a[12] === undefined ? -1 : a[12],
    }));
    S.showDtc = !!(d.csv && d.csv.has_dtc);
    // CSV に Species 列と DeleteFlag 列があれば、一覧に区分の列を出す
    S.showSp = !!(d.csv && d.csv.has_species);
    S.showDf = !!(d.csv && d.csv.has_delflag);
    S.byId = new Map(S.rows.map((r) => [r.id, r]));
    S.view = []; S.cur = -1; S.sel.clear(); S.anchor = -1; S.detail = null; S.undo = null;
    $('btnUndo').disabled = true;
    $('detail').innerHTML = ''; $('srcBtns').innerHTML = '';
    $('detail').classList.remove('stale');
    stageMsg('一覧の動画を選ぶと、ここで再生します');
    $('scanInfo').textContent = '走査 ' + d.scanned_at;
    // Station ごとに、動画が 1 本もない保存場所を調べる（Station 全体の欠け）
    const per = d.stations.map(() => new Int32Array(S.nsrc));
    for (const r of S.rows) for (let b = 0; b < S.nsrc; b++) if (r.mask >> b & 1) per[r.st][b]++;
    S.stLack = per.map((c) => {
      const lack = [];
      for (let b = 0; b < S.nsrc; b++) if (!c[b]) lack.push(d.sources[b].name);
      return lack.length && lack.length < S.nsrc ? lack : [];
    });
    // Station ごとに、これから CSV に行を足す動画（動画があって CSV に行がない）の本数。日時の補正を選ぶ対象
    S.stNew = new Int32Array(d.stations.length);
    if (S.showDtc) for (const r of S.rows) if (!(r.mask & ~S.folderMask)) S.stNew[r.st]++;
    markBackward();
    S.filt = { mismatch: true, undecided: false, pair: null, states: 0, mask: null, station: null, q: '', cols: {} };
    $('fSearch').value = '';
    closeColMenu();
    buildHead();
    buildFilterUI();
    buildPickMenu();
    applyFilters();
    showNotice();
    if (S.view.length) select(firstReal(), { quiet: true });
    $('tbody').focus({ preventScroll: true });
    autoReadDtc();
  }

  function showNotice() {
    const d = S.data;
    const lines = [];
    if (!d) { $('notice').hidden = true; return; }
    const info = d.info || {};
    const cur = S.cfg;
    // 走査したときに Season 名を先頭だけで照合していなければ、後ろに文字が付いたフォルダは探していない
    const retry = d.season_prefix !== true && cur.settings.season_prefix && seasonKey(d.season, true) === d.season
      ? `「走査」をやり直すと、${d.season}_P01 のように後ろに文字が付いたフォルダも探します。` : '';
    for (const sid of info.missing_season || []) {
      const s = d.sources.find((x) => x.id === sid);
      if (s) lines.push(`「${s.name}」に Season フォルダ「${d.season}」がありません。この保存場所の動画はすべて「なし」として扱っています。${retry}`);
    }
    // 複数のフォルダを 1 つの Season にまとめたとき、名前が Season 名と違うフォルダを使ったとき
    for (const s of d.sources) {
      const dirs = s.dirs || [];
      if (s.type !== 'folder' || !dirs.length || (dirs.length === 1 && dirs[0] === d.season)) continue;
      const names = dirs.length > 4 ? dirs.slice(0, 3).join('、') + ` ほか ${nf(dirs.length - 3)} 個` : dirs.join('、');
      const multi = (info.station_multi || {})[s.id] || 0;
      lines.push(dirs.length > 1
        ? `「${s.name}」では、${nf(dirs.length)} 個のフォルダ（${names}）を ${d.season} としてまとめています。` +
          (multi ? `${nf(multi)} 個の Station が複数のフォルダにあり、同じ Station の同じファイル名は同じ動画として扱っています（「場所内の重複」になります）。` : '')
        : `「${s.name}」では、フォルダ「${names}」を ${d.season} として扱っています。`);
    }
    if ((d.inherited_from || []).length) {
      lines.push(`以前に ${d.inherited_from.join('、')} の名前で走査したときの判断とメモを引き継ぎました（元の作業状態はそのまま残っています）。`);
    }
    if (d.csv && d.csv.malformed) lines.push(`CSV に、引用符（"）の対応が取れない行が ${nf(d.csv.malformed)} か所あります。その付近の行は正しく読めていない可能性があります。`);
    const ex = (info.exceptions || []).length;
    if (ex) lines.push(`想定の階層にない動画が ${nf(ex)} か所あります（「集計」で確認できます。照合の対象にはしていません）。`);
    const used = cur.sources.filter((s) => s.enabled && s.path);
    const folders = used.filter((s) => s.type === 'folder');
    const csvs = used.filter((s) => s.type === 'csv').slice(0, 1);
    const places = (s) => (s.type === 'folder' && s.paths && s.paths.length ? s.paths : [s.path]).join('|');
    const now = folders.concat(csvs).map((s) => s.id + '|' + (s.type === 'csv' ? s.path.replace(/\{season\}/gi, d.season) : places(s))).join('\n');
    const then = d.sources.map((s) => s.id + '|' + places(s)).join('\n');
    const extsNow = cur.settings.exts.slice().sort().join(',');
    const prefixChanged = typeof d.season_prefix === 'boolean' && d.season_prefix !== !!cur.settings.season_prefix;
    if (now !== then || cur.settings.ignore_ext !== d.ignore_ext || extsNow !== d.exts.slice().sort().join(',') || prefixChanged) {
      lines.push('保存場所か照合の設定が、走査のあとに変わっています。「走査」をやり直すと反映されます（判断とメモは保たれます）。');
    }
    $('notice').innerHTML = lines.map((l) => `<div>${esc(l)}</div>`).join('');
    $('notice').hidden = !lines.length;
  }

  // ------------------------------------------------------------ 一覧の見出しと絞り込み
  function buildHead() {
    const d = S.data;
    const extra = (S.showDtc ? ' 160px' : '') + (S.showSp ? ' 82px' : '') + (S.showDf ? ' 96px' : '');
    // 列の順: 所在、状態、判断のあとに、CSV の内容（DateTimeCorrected、Species、DeleteFlag）、最後にメモ。
    // 窓が狭くても、状態と判断が先に見えるようにする。見出しには、列ごとの絞り込みのボタンが付く
    const cols = `100px minmax(140px, 1.3fr) repeat(${S.nsrc}, 118px) minmax(104px, 170px) 62px${extra} minmax(76px, 1fr)`;
    const minw = 100 + 140 + S.nsrc * 118 + (S.showDtc ? 160 : 0) + (S.showSp ? 82 : 0) + (S.showDf ? 96 : 0) + 104 + 62 + 76;
    document.documentElement.style.setProperty('--cols', cols);
    document.documentElement.style.setProperty('--minw', minw + 'px');
    const fb = (col, name) => `<button class="colf" data-colf="${col}" title="${esc(name)} の値で絞り込む" aria-label="${esc(name)} の値で絞り込む"></button>`;
    let h = `<div class="hrow"><div><span>Station</span>${fb('st', 'Station')}</div><div><span>ファイル名</span>${fb('fn', 'ファイル名')}</div>`;
    d.sources.forEach((s, b) => {
      const dirs = s.type === 'folder' && s.dirs && s.dirs.length ? '\nSeason フォルダ: ' + s.dirs.join('、') : '';
      // 場所が複数ある保存場所（NAS が 2 台など）では、この Season があった場所を先に示す
      const where = s.type === 'folder' && s.found && s.found.length ? s.found.join('\n') : (s.paths || [s.path]).join('\n');
      h += `<div class="src"><span title="${esc(where + dirs)}">${esc(s.name)}</span>${fb('src' + b, s.name)}</div>`;
    });
    h += `<div><span>状態</span>${fb('state', '状態')}</div><div><span>判断</span>${fb('dec', '判断')}</div>`;
    if (S.showDtc) h += `<div><span title="CSV の DateTimeCorrected 列の値。1 本の動画に行が複数あって値が違うときは、/ で並べます。青い字は、新しく入る日時です（斜めの字は、これから同期で CSV に入る値。そのうち太い字は、すでにある CSV の値を書き換える値。まっすぐの字は、同期で入れた値）">DateTimeCorrected</span>${fb('dtc', 'DateTimeCorrected')}</div>`;
    if (S.showSp) h += `<div><span title="CSV の Species 列。NA、Add、そのほかの種名（Others）のどれか">Species</span>${fb('sp', 'Species')}</div>`;
    if (S.showDf) h += `<div><span title="CSV の DeleteFlag 列">DeleteFlag</span>${fb('df', 'DeleteFlag')}</div>`;
    h += `<div><span>メモ</span>${fb('memo', 'メモ')}</div></div>`;
    $('thead').innerHTML = h;
    syncColButtons();
  }

  // ------------------------------------------------------------ 列ごとの絞り込み（Excel のフィルターと同じ使い方）
  const EMPTY = '（空欄）', NOROW = '（CSV に行なし）', ABSENT = 'なし';
  function colName(col) {
    if (col.slice(0, 3) === 'src') return S.data.sources[Number(col.slice(3))].name;
    return { st: 'Station', fn: 'ファイル名', state: '状態', dec: '判断', dtc: 'DateTimeCorrected', sp: 'Species', df: 'DeleteFlag', memo: 'メモ' }[col];
  }
  // その行の、列の値（絞り込みに使う名前）。値が複数ある列は配列で返す
  function colKeys(col, r) {
    switch (col) {
      case 'st': return S.data.stations[r.st];
      case 'fn': return r.stem;
      case 'dec': return DEC[r.dec];
      case 'memo': return r.memo || EMPTY;
      case 'state': {
        const out = [];
        for (const s of STATE_DEFS) if (r.flags & s[0]) out.push(s[1]);
        return out.length ? out : '一致';
      }
      case 'sp': {
        if (!r.sp) return NOROW;
        const out = [];
        if (r.sp & 1) out.push('NA');
        if (r.sp & 2) out.push('Add');
        if (r.sp & 4) out.push('Others');
        return out;
      }
      case 'df': {
        if (!r.df) return NOROW;
        const out = [];
        if (r.df & 2) out.push('TRUE');
        if (r.df & 1) out.push('FALSE');
        if (r.df & 4) out.push('NA');
        return out;
      }
      case 'dtc': {
        // 日時は日ごとにまとめる（Excel が日付をまとめて出すのと同じ）。日時でない値（NA など）はそのまま
        if (!r.dtc) return (r.mask & ~S.folderMask) ? EMPTY : NOROW;
        const day = (v) => { const m = /^\d{4}[-/]\d{1,2}[-/]\d{1,2}/.exec(v); return m ? m[0] : v; };
        return r.dtc.indexOf(' / ') < 0 ? day(r.dtc) : Array.from(new Set(r.dtc.split(' / ').map(day)));
      }
      default: {
        const c = r.cells[Number(col.slice(3))];
        return c ? (c[0] ? c[0].toUpperCase() : '拡張子なし') : ABSENT;
      }
    }
  }
  function colPass(r, col, vals) {
    const k = colKeys(col, r);
    if (typeof k === 'string') return vals.has(k);
    for (const x of k) if (vals.has(x)) return true;
    return false;
  }
  // 絞り込みに当てはまるか。skipCol の列の絞り込みは見ない（その列の値の一覧を作るとき）。Station の選択は別に見る
  function passes(r, skipCol) {
    const f = S.filt;
    if (f.mismatch && !(r.flags & NEEDS)) return false;
    if (f.undecided && r.dec) return false;
    if (f.mask !== null && r.mask !== f.mask) return false;
    if (f.pair && !pairDiff(r, f.pair[0], f.pair[1])) return false;
    if (f.states && !(r.flags & f.states) && !((f.states & OKBIT) && !(r.flags & NEEDS))) return false;
    if (f.qL && r.stemL.indexOf(f.qL) < 0) return false;
    for (const col in f.cols) if (col !== skipCol && !colPass(r, col, f.cols[col])) return false;
    return true;
  }
  function syncColButtons() {
    const cols = S.filt.cols;
    for (const b of document.querySelectorAll('#thead .colf')) {
      const on = !!cols[b.dataset.colf];
      b.classList.toggle('on', on);
      b.title = `${colName(b.dataset.colf)} の値で絞り込む` + (on ? `（${nf(cols[b.dataset.colf].size)} 個の値を選択中）` : '');
    }
    const names = Object.keys(cols).map(colName);
    const el = $('colClear');
    el.hidden = !names.length;
    el.textContent = names.length ? `列の絞り込みを解除（${names.join('、')}）` : '';
  }

  const CM = { col: '', values: [], checked: new Set(), shown: [] };
  const CM_MAX = 500;      // 値の一覧に出す数。これより多い列（ファイル名など）は、検索で絞る
  function closeColMenu() {
    const m = $('colMenu');
    if (m && !m.hidden) { m.hidden = true; CM.col = ''; }
  }
  function colValues(col) {
    const count = new Map();
    const f = S.filt;
    for (const r of S.rows) {
      if (!passes(r, col) || (f.station !== null && r.st !== f.station)) continue;
      const k = colKeys(col, r);
      if (typeof k === 'string') count.set(k, (count.get(k) || 0) + 1);
      else for (const x of k) count.set(x, (count.get(x) || 0) + 1);
    }
    let order = null;
    if (col === 'st') order = new Map(S.data.stations.map((n, i) => [n, i]));
    else if (col === 'state') order = new Map(STATE_DEFS.map((s, i) => [s[1], i]).concat([['一致', 99]]));
    else if (col === 'dec') order = new Map(['未判断', '残す', '削除する', '例外として残す'].map((n, i) => [n, i]));
    const special = new Set([EMPTY, NOROW, ABSENT, 'NA']);
    const cmp = new Intl.Collator('ja', { numeric: true }).compare;
    return Array.from(count.entries()).sort((a, b) => order ? order.get(a[0]) - order.get(b[0])
      : (special.has(b[0]) - special.has(a[0])) || cmp(a[0], b[0]));
  }
  function renderColList() {
    const q = $('cmSearch').value.trim().toLowerCase();
    CM.shown = q ? CM.values.filter((v) => v[0].toLowerCase().indexOf(q) >= 0) : CM.values;
    const n = CM.shown.length;
    const nOn = CM.shown.reduce((a, v) => a + CM.checked.has(v[0]), 0);
    const all = $('cmAll');
    all.checked = n > 0 && nOn === n;
    all.indeterminate = nOn > 0 && nOn < n;
    all.disabled = !n;
    $('cmAllText').textContent = q ? `（検索に合う ${nf(n)} 個をすべて選択）` : '（すべて選択）';
    $('cmList').innerHTML = CM.shown.slice(0, CM_MAX).map((v, i) =>
      `<label><input type="checkbox" data-i="${i}"${CM.checked.has(v[0]) ? ' checked' : ''}><span title="${esc(v[0])}">${esc(v[0])}</span><i>${nf(v[1])}</i></label>`).join('') ||
      '<p class="hint">当てはまる値がありません</p>';
    $('cmMore').hidden = n <= CM_MAX;
    $('cmMore').textContent = n > CM_MAX ? `ほかに ${nf(n - CM_MAX)} 個あります。検索で絞ってください（「すべて選択」は、ここに出ていない値にも働きます）。` : '';
    $('cmOk').disabled = !nOn;
  }
  function openColMenu(btn) {
    const col = btn.dataset.colf;
    if (!S.data) return;
    if (CM.col === col) { closeColMenu(); return; }
    CM.col = col;
    CM.values = colValues(col);
    const cur = S.filt.cols[col];
    CM.checked = new Set(CM.values.filter((v) => !cur || cur.has(v[0])).map((v) => v[0]));
    $('cmTitle').textContent = `${colName(col)} で絞り込む`;
    $('cmHint').textContent = col === 'dtc' ? '日時は、日ごとにまとめて出しています。' : col === 'fn' ? '値が多いので、検索で絞ってから選べます。' : '';
    $('cmHint').hidden = !$('cmHint').textContent;
    $('cmSearch').value = '';
    $('cmClear').hidden = !cur;
    const m = $('colMenu');
    m.hidden = false;
    renderColList();
    // 見出しのすぐ下に出す。右にはみ出すときは左へ寄せる
    const rc = btn.parentElement.getBoundingClientRect();
    const w = m.offsetWidth, hgt = m.offsetHeight;
    m.style.left = Math.max(4, Math.min(rc.left, window.innerWidth - w - 8)) + 'px';
    m.style.top = Math.max(4, Math.min(rc.bottom + 2, window.innerHeight - hgt - 8)) + 'px';
    $('cmSearch').focus();
  }
  function applyColMenu() {
    const col = CM.col;
    if (!col) return;
    const picked = CM.shown.filter((v) => CM.checked.has(v[0])).map((v) => v[0]);
    if (!picked.length) return;
    // 出ている値をすべて選んだまま（検索もしていない）なら、絞り込みなしと同じ
    if (picked.length === CM.values.length) delete S.filt.cols[col];
    else S.filt.cols[col] = new Set(picked);
    closeColMenu();
    applyFilters();
    $('tbody').focus({ preventScroll: true });
  }
  function clearColFilter(col) {
    if (col) delete S.filt.cols[col]; else S.filt.cols = {};
    closeColMenu();
    applyFilters();
  }
  $('thead').addEventListener('click', (e) => { const b = e.target.closest('.colf'); if (b) { e.stopPropagation(); openColMenu(b); } });
  $('colMenu').addEventListener('input', (e) => { if (e.target.id === 'cmSearch') renderColList(); });
  $('colMenu').addEventListener('change', (e) => {
    const t = e.target;
    if (t.id === 'cmAll') {
      // 検索しているときは、検索に合う値だけを選ぶ（Excel と同じ）
      if ($('cmSearch').value.trim() && t.checked) CM.checked = new Set();
      for (const v of CM.shown) { if (t.checked) CM.checked.add(v[0]); else CM.checked.delete(v[0]); }
    } else if (t.dataset.i !== undefined) {
      const k = CM.shown[Number(t.dataset.i)][0];
      if (t.checked) CM.checked.add(k); else CM.checked.delete(k);
    } else return;
    renderColList();
  });
  $('colMenu').addEventListener('click', (e) => {
    const id = e.target.id;
    if (id === 'cmOk') applyColMenu();
    else if (id === 'cmCancel') closeColMenu();
    else if (id === 'cmClear') clearColFilter(CM.col);
  });
  $('colMenu').addEventListener('keydown', (e) => {
    e.stopPropagation();           // 一覧のキー操作（K、D など）に渡さない
    if (e.key === 'Escape') { closeColMenu(); $('tbody').focus({ preventScroll: true }); }
    else if (e.key === 'Enter' && e.target.id === 'cmSearch') {
      // 検索してそのまま Enter: 検索に合う値だけで絞り込む
      if ($('cmSearch').value.trim()) CM.checked = new Set(CM.shown.map((v) => v[0]));
      if (CM.shown.length) applyColMenu();
    }
  });
  document.addEventListener('mousedown', (e) => {
    if (!$('colMenu').hidden && !e.target.closest('#colMenu') && !e.target.closest('.colf')) closeColMenu();
  });
  window.addEventListener('resize', closeColMenu);
  $('colClear').addEventListener('click', () => clearColFilter(''));

  function pairDiff(r, i, j) {
    const a = r.cells[i], b = r.cells[j];
    if (!a !== !b) return true;
    if (!a || !b) return false;
    const ta = S.data.sources[i].type, tb = S.data.sources[j].type;
    if (ta === 'folder' && tb === 'folder') {
      return a[0].toLowerCase() === b[0].toLowerCase() && a[1] !== b[1];
    }
    return false;
  }

  function patternLabel(mask) {
    if (mask === S.full) return 'すべてにあり';
    const lack = [];
    for (let b = 0; b < S.nsrc; b++) if (!(mask >> b & 1)) lack.push(S.data.sources[b].name);
    return lack.join(' と ') + ' になし';
  }

  function buildFilterUI() {
    const d = S.data;
    // 組
    const pairs = [];
    for (let i = 0; i < S.nsrc; i++) for (let j = i + 1; j < S.nsrc; j++) pairs.push([i, j, 0]);
    const stateCount = new Map(STATE_DEFS.map((s) => [s[0], 0]));
    let okCount = 0, needs = 0;
    const pat = new Map();
    for (const r of S.rows) {
      for (const p of pairs) if (pairDiff(r, p[0], p[1])) p[2]++;
      for (const s of STATE_DEFS) if (r.flags & s[0]) stateCount.set(s[0], stateCount.get(s[0]) + 1);
      if (r.flags & NEEDS) needs++; else okCount++;
      pat.set(r.mask, (pat.get(r.mask) || 0) + 1);
    }
    $('cMismatch').textContent = nf(needs);
    $('pairs').innerHTML = pairs.map((p) =>
      `<button class="chip${p[2] ? '' : ' zero'}" data-pair="${p[0]},${p[1]}">${esc(d.sources[p[0]].name)} と ${esc(d.sources[p[1]].name)}<i>${nf(p[2])}</i></button>`).join('');
    $('states').innerHTML = STATE_DEFS.map((s) =>
      `<button class="chip${stateCount.get(s[0]) ? '' : ' zero'}" data-state="${s[0]}"${s[4] ? ` title="${esc(s[4])}"` : ''}>${s[1]}<i>${nf(stateCount.get(s[0]))}</i></button>`).join('') +
      `<button class="chip${okCount ? '' : ' zero'}" data-state="${OKBIT}">一致<i>${nf(okCount)}</i></button>`;
    const pats = Array.from(pat.entries()).sort((a, b) => b[1] - a[1]).slice(0, 16);
    $('patterns').innerHTML = pats.map(([mask, n]) => {
      let dots = '';
      for (let b = 0; b < S.nsrc; b++) dots += `<span class="dot${mask >> b & 1 ? '' : ' off'}"></span>`;
      return `<button class="pat" data-mask="${mask}" title="${esc(d.sources.map((s, b) => s.name + ': ' + (mask >> b & 1 ? 'あり' : 'なし')).join('、'))}">` +
        `<span class="dots">${dots}</span><span class="lab">${esc(patternLabel(mask))}</span><b>${nf(n)}</b></button>`;
    }).join('');
    syncFilterUI();
  }

  function syncFilterUI() {
    const f = S.filt;
    $('fMismatch').checked = f.mismatch;
    $('fUndecided').checked = f.undecided;
    $('fContext').checked = S.showCtx;
    for (const el of $('pairs').children) el.classList.toggle('on', !!f.pair && el.dataset.pair === f.pair.join(','));
    for (const el of $('states').children) el.classList.toggle('on', !!(f.states & Number(el.dataset.state)));
    for (const el of $('patterns').children) el.classList.toggle('on', f.mask !== null && Number(el.dataset.mask) === f.mask);
  }

  function curRow() {
    return S.cur >= 0 && S.cur < S.view.length ? S.rows[S.view[S.cur]] : null;
  }

  function applyFilters() {
    if (!S.data) return;
    const f = S.filt;
    f.qL = f.q.trim().toLowerCase();
    const keep = curRow();
    let view = [];
    const stCount = new Int32Array(S.data.stations.length);
    const rows = S.rows;
    for (let i = 0; i < rows.length; i++) {
      const r = rows[i];
      if (!passes(r, null)) continue;
      stCount[r.st]++;
      if (f.station !== null && r.st !== f.station) continue;
      view.push(i);
    }
    S.nreal = view.length;
    S.ctx = new Map();
    if (S.showCtx && view.length && view.length < rows.length) view = withContext(view);
    S.view = view;
    S.stCount = stCount;
    let cur = -1;
    if (keep) for (let v = 0; v < view.length; v++) if (rows[view[v]] === keep) { cur = v; break; }
    $('spacer').style.height = (view.length * ROW_H) + 'px';
    renderStations();
    syncFilterUI();
    syncColButtons();
    if (cur >= 0) {
      S.cur = cur; S.anchor = cur;
      S.sel.clear(); S.sel.add(keep.id);
      ensureVisible(cur);
      renderRows(); updateToolbar();
      syncLock();
    } else if (view.length) {
      $('tbody').scrollTop = 0;
      select(firstReal(), { quiet: true });
    } else {
      S.cur = -1; S.sel.clear(); S.detail = null;
      stopPlayer();
      $('detail').innerHTML = ''; $('srcBtns').innerHTML = '';
      $('detail').classList.remove('stale');
      stageMsg('一覧の動画を選ぶと、ここで再生します');
      renderRows(); updateToolbar();
    }
    const total = rows.length;
    if (!view.length) {
      showEmpty(total ? (f.mismatch && !rows.some((r) => r.flags & NEEDS)
        ? 'この Season に不一致はありません。すべての保存場所が同じ動画を持っています。'
        : 'この絞り込みに当てはまる動画はありません。') : 'この Season には動画がありません。');
    } else showEmpty('');
    updateStatus();
  }

  // 前後の動画を足した並びを返す。表示する動画の連続したまとまりごとに、同じ Station で
  // その一つ前と一つ後にある動画（保存場所のどこかに動画があるもの）を足す。なければ足さない。
  function withContext(view) {
    const rows = S.rows, n = rows.length;
    const inView = new Uint8Array(n), mark = new Uint8Array(n);
    for (const i of view) inView[i] = 1;
    const near = (i, step) => {
      const st = rows[i].st;
      for (let j = i + step; j >= 0 && j < n && rows[j].st === st; j += step) {
        if (inView[j]) return -1;                       // 隣は表示中の動画: 足すものはない
        if (rows[j].mask & S.folderMask) return j;      // 動画がある
      }                                                 // 動画のない行（CSV のみ）は飛ばして、その先を見る
      return -1;
    };
    for (const i of view) {
      const a = near(i, -1), b = near(i, 1);
      if (a >= 0) mark[a] |= 1;
      if (b >= 0) mark[b] |= 2;
    }
    const out = [];
    for (let i = 0; i < n; i++) {
      if (inView[i]) out.push(i);
      else if (mark[i]) { out.push(i); S.ctx.set(rows[i].id, mark[i]); }
    }
    return out;
  }
  function isCtx(r) { return !!r && S.ctx.has(r.id); }
  function firstReal() {
    for (let v = 0; v < S.view.length; v++) if (!S.ctx.has(S.rows[S.view[v]].id)) return v;
    return 0;
  }

  function renderStations() {
    const d = S.data;
    const f = S.filt;
    let total = 0;
    for (let i = 0; i < S.stCount.length; i++) total += S.stCount[i];
    let h = `<button class="st${f.station === null ? ' on' : ''}" data-st="-1"><span class="nm">すべての Station</span><b>${nf(total)}</b></button>`;
    for (let i = 0; i < d.stations.length; i++) {
      if (!S.stCount[i] && f.station !== i) continue;
      const lack = S.stLack[i];
      h += `<button class="st${f.station === i ? ' on' : ''}" data-st="${i}"><span class="nm">${esc(d.stations[i])}</span>` +
        (lack.length ? `<span class="lack" title="この Station の動画が 1 本もない保存場所">${esc(lack.join('、'))} なし</span>` : '') +
        dtcBadge(i) + backBadge(i) + `<b>${nf(S.stCount[i])}</b></button>`;
    }
    $('stationList').innerHTML = h;
  }

  // Station の一覧に出す、日時の補正の印（これから CSV に行を足す動画がある Station だけ）
  const DTC_SHORT = { same: '同', prev: '前', na: 'NA' };
  function stationDtcMode(i) {
    const c = S.data.csv;
    const m = c.dtc_modes[S.data.stations[i].toLowerCase()];
    return m ? [m, true] : [c.dtc_default, false];
  }
  function dtcBadge(i) {
    if (!S.showDtc || !S.stNew[i]) return '';
    const [m, chosen] = stationDtcMode(i);
    return `<span class="dtcb${chosen ? ' on' : ''}" title="CSV に足す ${nf(S.stNew[i])} 本の DateTimeCorrected: ${DTC_LABEL[m]}` +
      (chosen ? '' : '（この Station には、まだ選んでいません）') + `">日時 ${chosen ? DTC_SHORT[m] : '未'}</span>`;
  }

  // Station の一覧に出す、日時が戻っている動画の本数
  function backBadge(i) {
    const n = S.stBack[i];
    return n ? `<span class="backb" title="ファイル名の順で一つ前の動画より、DateTimeCorrected の日時が前になっている動画が ${nf(n)} 本あります（一覧で薄い赤に出ます）">戻 ${nf(n)}</span>` : '';
  }

  // ------------------------------------------------------------ 日時の戻り
  // 同じ Station の動画をファイル名の順に並べたとき、一つ前の動画より日時（DateTimeCorrected）が前になっている動画に
  // 印を付ける（ファイルは進んでいるのに日時が戻っている。カメラの時計が途中で初期値に戻ったときなど）。
  // 比べる相手は、日時として読める値がある動画のうち、いちばん近い前の動画。NA、空欄、未読の動画は飛ばす。
  // これから入る値（青い字）も、CSV にある値も同じように比べる
  const RE_DT = /(\d{4})[-:/.](\d{1,2})[-:/.](\d{1,2})[ T/]+(\d{1,2}):(\d{2})(?::(\d{2}))?/;
  function dtMs(text) {
    const m = RE_DT.exec(text);
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)) : NaN;
  }
  function markBackward() {
    const d = S.data;
    S.stBack = new Int32Array(d ? d.stations.length : 0);
    if (!d || !S.showDtc) return;
    let st = -1, prev = NaN, prevRow = null;
    for (const r of S.rows) {                  // S.rows は、Station、ファイル名の順
      if (r.st !== st) { st = r.st; prev = NaN; prevRow = null; }
      r.back = null;
      if (!r.dtc || r.nw === 3) continue;
      let lo, hi;
      if (r.dtc.indexOf(' / ') < 0) lo = hi = dtMs(r.dtc);
      else {
        // 1 本の動画に行が複数あって値が違うとき: いちばん早い値で前の動画と比べ、次の動画とは、いちばん遅い値で比べる
        const v = r.dtc.split(' / ').map(dtMs).filter((x) => !isNaN(x));
        lo = v.length ? Math.min(...v) : NaN;
        hi = v.length ? Math.max(...v) : NaN;
      }
      if (isNaN(lo)) continue;
      if (lo < prev) { r.back = prevRow; S.stBack[st]++; }
      prev = hi; prevRow = r;
    }
  }

  // ------------------------------------------------------------ 一覧の描画
  function cellHtml(r, b) {
    const c = r.cells[b];
    if (!c) return '<div class="cell miss"><span class="dot off"></span>なし</div>';
    const ext = c[0] ? c[0].toUpperCase() : '';
    if (S.data.sources[b].type === 'csv') {
      const cls = (r.flags & (F.CSVEXT | F.EXTDIFF)) ? ' diff' : '';
      return `<div class="cell"><span class="dot"></span><span class="ext${cls}">${esc(ext || '拡張子なし')}</span>` +
        (c[1] > 1 ? `<span class="sz">${c[1]} 行</span>` : '') + '</div>';
    }
    // 「正とするファイル」に選んだ保存場所には、点の代わりに「正」の印を出す
    const dot = r.pk === b ? '<span class="pk" title="正とするファイルに選んであります">正</span>' : '<span class="dot"></span>';
    return `<div class="cell">${dot}<span class="ext${r.flags & F.EXTDIFF ? ' diff' : ''}">${esc(ext)}</span>` +
      (c[2] > 1 ? `<span class="mult">×${c[2]}</span>` : '') +
      `<span class="sz${r.flags & (F.SIZE | F.ZERO) ? ' warn' : ''}">${fmtSize(c[1])}</span></div>`;
  }
  // 一覧の DateTimeCorrected。新しく入る日時は、字の色を変えて出す
  const DTC_NEW_TITLE = {
    1: 'これから同期で CSV に入る値です（まだ CSV にはありません）。入れ方は、右側の「日時の補正」で Station ごとに選べます',
    2: 'TrapMatch が同期で CSV に入れた値です',
    3: '動画の日時をまだ読んでいないので、入る値は未定です。自動で読み取り、読めると青い字で出ます（保存場所につながっていないと読めません）',
    4: '日時の修正で入れた値です。同期のときに、CSV の DateTimeCorrected をこの値に書き換えます（CSV は、まだ変わっていません）',
  };
  function dtcCell(r) {
    if (r.nw === 3) return `<div class="dtc wait" title="${DTC_NEW_TITLE[3]}">（未読）</div>`;
    const cls = (r.nw === 1 ? ' plan' : r.nw === 2 ? ' newv' : r.nw === 4 ? ' plan fix' : (r.dtc === 'NA' ? ' na' : '')) + (r.back ? ' back' : '');
    const back = r.back ? `\n一つ前の動画（${esc(r.back.stem)}: ${esc(r.back.dtc)}）より前の日時です。ファイルは進んでいるのに、日時が戻っています` : '';
    return `<div class="dtc${cls}" title="${esc(r.dtc)}${r.nw ? '\n' + DTC_NEW_TITLE[r.nw] : ''}${back}">${esc(r.dtc)}</div>`;
  }
  function rowHtml(v) {
    const r = S.rows[S.view[v]];
    const cx = S.ctx.get(r.id);
    const cls = 'row' + (cx ? ' ctx' : '') + (v === S.cur ? ' cur' : (S.sel.has(r.id) ? ' sel' : ''));
    let h = `<div class="${cls}" data-v="${v}"><div class="stn">${esc(S.data.stations[r.st])}</div>` +
      `<div class="fn" title="クリックで再生">${esc(r.stem)}</div>`;
    for (let b = 0; b < S.nsrc; b++) h += cellHtml(r, b);
    h += (cx ? `<div title="前後の確認用に表示しています（判断は変えられません）。この動画の状態: ${stateTitle(r.flags)}">${ctxTags(cx)}</div>`
      : `<div title="${stateTitle(r.flags)}">${tagsHtml(r.flags, true)}</div>`) + `<div class="dec ${r.dec}">${DEC_SHORT[r.dec]}</div>`;
    if (S.showDtc) h += dtcCell(r);
    if (S.showSp) h += `<div>${speciesHtml(r.sp)}</div>`;
    if (S.showDf) h += `<div>${delflagHtml(r.df)}</div>`;
    h += `<div class="memo" title="${esc(r.memo)}">${esc(r.memo)}</div></div>`;
    return h;
  }
  function renderRows() {
    const tb = $('tbody');
    if (!S.data) { $('rows').innerHTML = ''; return; }
    const top = tb.scrollTop, h = tb.clientHeight || 600;
    const first = Math.max(0, Math.floor(top / ROW_H) - 8);
    const last = Math.min(S.view.length, Math.ceil((top + h) / ROW_H) + 8);
    let html = '';
    for (let v = first; v < last; v++) html += rowHtml(v);
    const el = $('rows');
    el.style.transform = `translateY(${first * ROW_H}px)`;
    el.innerHTML = html;
    $('thead').style.paddingRight = (tb.offsetWidth - tb.clientWidth) + 'px';
  }
  function ensureVisible(v) {
    const tb = $('tbody');
    const y = v * ROW_H, h = tb.clientHeight || 600;
    if (y < tb.scrollTop) tb.scrollTop = y;
    else if (y + ROW_H > tb.scrollTop + h) tb.scrollTop = y + ROW_H - h;
  }
  let scrollRaf = 0;
  $('tbody').addEventListener('scroll', () => {
    $('thead').scrollLeft = $('tbody').scrollLeft;
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; renderRows(); });
  });
  window.addEventListener('resize', renderRows);
  // 見出しのほうが横に動いたとき（見出しのボタンにキーボードで移ったときなど）は、一覧も同じだけ動かす
  $('thead').addEventListener('scroll', () => {
    const tb = $('tbody'), x = $('thead').scrollLeft;
    if (tb.scrollLeft !== x) tb.scrollLeft = x;
  });

  function updateToolbar() {
    const n = S.nreal;
    const total = S.rows.length;
    $('viewCount').textContent = S.data ? `${nf(n)} 本を表示` + (n !== total ? `（全 ${nf(total)} 本）` : '') +
      (S.ctx.size ? `　＋前後の動画 ${nf(S.ctx.size)} 本` : '') : '';
    $('bulkLabel').textContent = S.sel.size > 1 ? `選択した ${nf(S.sel.size)} 本にまとめて:` : '表示中の動画にまとめて:';
    for (const b of document.querySelectorAll('#toolbar [data-bulk]')) b.disabled = !n;
    $('bulkPick').disabled = !n;
  }
  function updateStatus() {
    const rows = S.rows;
    if (!S.data) { $('status').innerHTML = `<span>設定と作業状態の保存先 ${esc(S.dataDir)}</span>`; $('cUndecided').textContent = ''; return; }
    let needs = 0, und = 0, k = 0, d = 0, e = 0;
    for (const r of rows) {
      if (r.flags & NEEDS) { needs++; if (!r.dec) und++; }
      if (r.dec === 'k') k++; else if (r.dec === 'd') d++; else if (r.dec === 'e') e++;
    }
    $('cUndecided').textContent = nf(und);
    $('status').innerHTML =
      `<span>全 <b>${nf(rows.length)}</b> 本</span><span>判断が必要 <b>${nf(needs)}</b> 本</span>` +
      `<span>未判断 <b>${nf(und)}</b> 本</span><span>残す <b>${nf(k)}</b></span><span>削除する <b>${nf(d)}</b></span>` +
      `<span>例外 <b>${nf(e)}</b></span><span id="dtcProg" class="prog"${S.dtcProg ? '' : ' hidden'}>${dtcProgHtml()}</span>` +
      '<span class="right">動画と CSV を変えるのは「書き出しと実行」の同期だけです</span>';
  }

  // ------------------------------------------------------------ 選択
  function select(v, o) {
    o = o || {};
    if (v < 0 || v >= S.view.length) return;
    const r = S.rows[S.view[v]];
    if (o.shift && S.anchor >= 0) {
      S.sel.clear();
      const a = Math.min(S.anchor, v), b = Math.max(S.anchor, v);
      for (let i = a; i <= b; i++) S.sel.add(S.rows[S.view[i]].id);
    } else if (o.ctrl) {
      if (S.sel.has(r.id) && S.sel.size > 1) {
        S.sel.delete(r.id);
        // 外した行にカーソルを残さない（残すと、キーでの判断が外した行に付いてしまう）
        let keep = -1;
        for (let i = 0; i < S.view.length; i++) if (S.sel.has(S.rows[S.view[i]].id)) { keep = i; if (i >= v) break; }
        v = keep >= 0 ? keep : v;
      } else S.sel.add(r.id);
      S.anchor = v;
    } else {
      S.sel.clear(); S.sel.add(r.id); S.anchor = v;
    }
    const row = S.rows[S.view[v]];
    const changed = S.cur !== v || !S.detail || S.detail.id !== row.id;
    S.cur = v;
    if (!o.ctrl) ensureVisible(v);
    renderRows();
    updateToolbar();
    if (changed) markStale();
    if (changed || o.play) scheduleDetail(o.play);
  }
  // 行を移った直後は、右側にまだ前の動画が出ている。読み込みが終わるまで、再生を止めて判断を受け付けない。
  function markStale() {
    stopPlayer();
    stageMsg('読み込み中');
    $('detail').classList.add('stale');
    $('srcBtns').innerHTML = '';
  }
  function detailReady() {
    const r = curRow();
    return !!(r && S.detail && S.detail.id === r.id && !$('detail').classList.contains('stale'));
  }
  function moveCur(delta, shift) {
    if (!S.view.length) return;
    const v = Math.max(0, Math.min(S.view.length - 1, (S.cur < 0 ? 0 : S.cur) + delta));
    select(v, { shift });
  }
  $('rows').addEventListener('click', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    const v = Number(row.dataset.v);
    select(v, { shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey, play: e.target.classList.contains('fn') && !e.shiftKey && !e.ctrlKey });
    $('tbody').focus({ preventScroll: true });
  });

  // ------------------------------------------------------------ 判断
  const CTX_LOCKED = 'この動画は前後の確認用に表示しています。判断は変えられません';
  async function applyDecision(targets, code) {
    const prev = targets.map((r) => [r.id, DEC_API[r.dec]]);
    for (const r of targets) r.dec = code;
    renderRows(); updateStatus(); syncDecideButtons();
    S.deciding = true;
    try {
      await api('/api/decide', { season: S.season, ids: targets.map((r) => r.id), decision: DEC_API[code] });
      S.undo = { kind: 'dec', pairs: prev };
      $('btnUndo').disabled = false;
    } catch (e) {
      toast('判断を保存できませんでした: ' + e.message, true);
      loadSeason(S.season);
    } finally {
      S.deciding = false;
    }
  }
  async function decide(code) {
    if (!S.data || S.deciding || blockedByScan()) return;
    if (S.sel.size > 1) {
      const targets = S.rows.filter((r) => S.sel.has(r.id) && !S.ctx.has(r.id));    // 前後の動画には判断を付けない
      if (!targets.length) { toast(CTX_LOCKED); return; }
      if (!oneStation(targets)) {
        const ok = await confirmBox(`選択した ${nf(targets.length)} 本（${nf(stationCount(targets))} Station）を「${DEC[code]}」にします。`, DEC[code] + 'にする', code === 'd');
        if (!ok) return;
      }
      await applyDecision(targets, code);
      toast(`${nf(targets.length)} 本を「${DEC[code]}」にしました（「元に戻す」で戻せます）`);
      return;
    }
    const r = curRow();
    if (!r) return;
    if (isCtx(r)) { toast(CTX_LOCKED); return; }
    if (!detailReady()) return;        // まだ前の動画が表示されている: 見ていない動画には判断を付けない
    await applyDecision([r], code);
    if (code && S.cfg.settings.auto_next) gotoNextUndecided();
  }
  function gotoNextUndecided() {
    for (let v = S.cur + 1; v < S.view.length; v++) {
      const r = S.rows[S.view[v]];
      if (!r.dec && (r.flags & NEEDS) && !S.ctx.has(r.id)) { select(v); return; }
    }
    toast('この先に未判断の動画はありません');
  }
  async function bulkDecide(code) {
    if (!S.data || !S.view.length || S.deciding || blockedByScan()) return;
    const bySel = S.sel.size > 1;
    const targets = (bySel ? S.rows.filter((r) => S.sel.has(r.id)) : S.view.map((i) => S.rows[i]))
      .filter((r) => !S.ctx.has(r.id));                 // 前後の動画には判断を付けない
    if (!targets.length) { toast(CTX_LOCKED); return; }
    // 1 つの Station の動画にまとめて付けるときは、確認を出さない（Station ごとに続けて判断するときの手間を省く。
    // 「元に戻す」で戻せる）。いくつもの Station にまたがるときだけ、確かめる
    if (!oneStation(targets)) {
      const what = bySel ? `選択した ${nf(targets.length)} 本` : `表示中の ${nf(targets.length)} 本すべて`;
      const ok = await confirmBox(`${what}（${nf(stationCount(targets))} Station）を「${DEC[code]}」にします。判断を記録するだけで、ファイルは変わりません。`,
        DEC[code] + 'にする', code === 'd');
      if (!ok) return;
    }
    await applyDecision(targets, code);
    toast(`${nf(targets.length)} 本を「${DEC[code]}」にしました（「元に戻す」で戻せます）`);
  }
  function stationCount(rows) { return new Set(rows.map((r) => r.st)).size; }
  function oneStation(rows) { return rows.every((r) => r.st === rows[0].st); }
  async function undo() {
    if (!S.undo || blockedByScan()) return;
    const { kind, pairs } = S.undo;
    S.undo = null;
    $('btnUndo').disabled = true;
    if (kind === 'memo') {
      // まとめて入れたメモを、入れる前の内容に戻す
      try {
        await flushSaves();
        await api('/api/memo', { season: S.season, pairs });
        for (const [id, m] of pairs) { const r = S.byId.get(id); if (r) r.memo = m; }
        const cur = S.detail && pairs.find((x) => x[0] === S.detail.id);
        if (cur) { S.detail.memo = cur[1]; const el = $('memo'); if (el) el.value = cur[1]; }
        renderRows();
        toast(`${nf(pairs.length)} 本のメモを元に戻しました`);
      } catch (e) { toast('元に戻せませんでした: ' + e.message, true); }
      return;
    }
    if (kind === 'pick') {
      // まとめて選んだ「正とするファイル」を、選ぶ前の状態に戻す
      try {
        applyPickValues((await api('/api/pick', { season: S.season, pairs })).values);
        toast(`${nf(pairs.length)} 本の「正とするファイル」を元に戻しました`);
      } catch (e) { toast('元に戻せませんでした: ' + e.message, true); }
      return;
    }
    if (kind === 'dtfix') {
      // 日時の修正を、入れる前の状態に戻す
      try {
        applyDtcValues(await api('/api/dtfix', { season: S.season, pairs }));
        refreshDetailOnly();
        toast(`${nf(pairs.length)} 本の日時の修正を元に戻しました`);
      } catch (e) { toast('元に戻せませんでした: ' + e.message, true); }
      return;
    }
    try {
      await api('/api/decide', { season: S.season, pairs });
      for (const [id, d] of pairs) { const r = S.byId.get(id); if (r) r.dec = DEC_CODE[d] || ''; }
      renderRows(); updateStatus(); syncDecideButtons();
      toast(`${nf(pairs.length)} 本の判断を元に戻しました`);
    } catch (e) { toast('元に戻せませんでした: ' + e.message, true); }
  }
  // 詳細欄のメモを、同じ Station の動画すべてに入れる
  async function memoToStation() {
    const d = S.detail;
    const r0 = d && S.byId.get(d.id);
    if (!r0 || blockedByScan()) return;
    if (S.ctx.has(d.id)) { toast(CTX_LOCKED); return; }
    await flushSaves();
    const memo = $('memo').value;
    const station = S.data.stations[r0.st];
    const same = S.rows.filter((r) => r.st === r0.st);
    const nSame = same.filter((r) => r.memo === memo).length;
    const nOther = same.filter((r) => r.memo && r.memo !== memo).length;
    const nEmpty = same.length - nSame - nOther;
    if (!nOther && !nEmpty) { toast(`${station} の動画は、すでにすべて同じメモです`); return; }
    const shown = memo.length > 120 ? memo.slice(0, 120) + '…' : memo;
    let h = `<h2>メモをまとめて入れる</h2><p>${esc(station)} の動画 ${nf(same.length)} 本（この Season の、この Station のすべての動画）に、次のメモを入れます。</p>` +
      (memo ? `<div class="result">${esc(shown)}</div>` : '<div class="warnbox">メモが空です。この Station の動画のメモを消します。</div>');
    if (memo) {
      h += `<p>メモが空の ${nf(nEmpty)} 本に入れます。` + (nSame ? `すでに同じメモの ${nf(nSame)} 本は変わりません。` : '') + '</p>';
      if (nOther) {
        h += `<label class="setrow"><input type="checkbox" id="memoOver">別のメモが入っている ${nf(nOther)} 本も、このメモに書き換える</label>` +
          `<p class="hint">チェックしなければ、その ${nf(nOther)} 本のメモはそのままにします。</p>`;
      }
    } else {
      h += `<p>メモが入っている ${nf(nOther)} 本のメモを消します。</p>`;
    }
    h += '<p class="hint">実行のあと、一覧の上の「元に戻す」で戻せます。</p>' +
      `<div class="mfoot"><button data-close>やめる</button><button class="primary" id="memoGo"${memo && !nEmpty && nOther ? ' disabled' : ''}>${memo ? '入れる' : 'メモを消す'}</button></div>`;
    const box = openModal(h, true);
    const over = box.querySelector('#memoOver'), go = box.querySelector('#memoGo');
    if (over) over.addEventListener('change', () => { go.disabled = !nEmpty && !over.checked; });
    box.querySelector('[data-close]').addEventListener('click', closeModal);
    go.addEventListener('click', async () => {
      go.disabled = true;
      try {
        const res = await api('/api/memo', { season: S.season, id: d.id, memo, overwrite: !memo || !!(over && over.checked) });
        for (const [id] of res.changed) { const r = S.byId.get(id); if (r) r.memo = memo; }
        closeModal();
        renderRows();
        if (res.changed.length) { S.undo = { kind: 'memo', pairs: res.changed }; $('btnUndo').disabled = false; }
        toast(`${nf(res.changed.length)} 本にメモを入れました` + (res.kept ? `（別のメモがある ${nf(res.kept)} 本はそのまま）` : ''));
      } catch (e) { toast('メモを入れられませんでした: ' + e.message, true); go.disabled = false; }
    });
  }
  // 「正とするファイル」をまとめて選ぶ。決め方は、保存場所（HDD、NAS など）、サイズ、更新日時
  const PICK_LABEL = { largest: 'サイズが大きいほう', smallest: 'サイズが小さいほう', oldest: '更新日時が古いほう', newest: '更新日時が新しいほう' };
  function pickLabel(rule) {
    if (rule.slice(0, 4) !== 'src:') return PICK_LABEL[rule] || '';
    const s = S.data.sources.find((x) => x.id === rule.slice(4));
    return (s ? s.name : '') + ' のファイル';
  }
  function buildPickMenu() {
    let h = '<option value="">正を選ぶ</option>';
    for (const s of S.data.sources) if (s.type === 'folder') h += `<option value="src:${esc(s.id)}">${esc(s.name)} のファイル</option>`;
    for (const k of Object.keys(PICK_LABEL)) h += `<option value="${k}">${PICK_LABEL[k]}</option>`;
    $('bulkPick').innerHTML = h + '<option value="clear">選択を外す</option>';
  }
  // 選んだ結果（動画の番号 -> 保存場所の列の番号）を、一覧と詳細に反映する
  function applyPickValues(values) {
    for (const [id, b] of Object.entries(values || {})) { const r = S.byId.get(Number(id)); if (r) r.pk = b; }
    renderRows();
    if (S.detail && values && values[S.detail.id] !== undefined) refreshDetailOnly();
  }
  async function bulkPick(rule) {
    if (!rule || !S.data || blockedByScan()) return;
    const bySel = S.sel.size > 1;
    const what = bySel ? '選択した動画' : '表示中の動画';
    // 対象は、正とするファイルを選ぶ必要がある動画（サイズ違い、場所内の重複）だけ。前後の動画は除く
    const targets = (bySel ? S.rows.filter((r) => S.sel.has(r.id)) : S.view.map((i) => S.rows[i]))
      .filter((r) => !S.ctx.has(r.id) && (r.flags & (F.SIZE | F.DUP)));
    if (!targets.length) { toast(`${what}に、サイズ違いか場所内の重複の動画がありません（正とするファイルを選ぶのは、その動画だけです）`); return; }
    const clear = rule === 'clear', label = pickLabel(rule);
    // 判断のボタンと同じく、1 つの Station の中なら確認を出さない（「元に戻す」で戻せる）
    if (!oneStation(targets)) {
      const head = `${what}のうち、サイズ違いと場所内の重複の ${nf(targets.length)} 本（${nf(stationCount(targets))} Station）`;
      const ok = await confirmBox(clear ? `${head}について、正とするファイルの選択を外します。`
        : `${head}について、「${label}」を正とします。選択を記録するだけで、ファイルは変わりません（同期のときに、正としなかったファイルを退避先へ移します）。`,
      clear ? '選択を外す' : '正とする');
      if (!ok) return;
    }
    try {
      await flushSaves();
      const res = await api('/api/pick', { season: S.season, ids: targets.map((r) => r.id), rule });
      applyPickValues(res.values);
      if (res.undo.length) { S.undo = { kind: 'pick', pairs: res.undo }; $('btnUndo').disabled = false; }
      const sk = res.skipped, left = sk.none + sk.several, same = targets.length - res.n - left;
      let msg = clear ? `${nf(res.n)} 本の選択を外しました` : `${nf(res.n)} 本で「${label}」を正としました`;
      if (same > 0 && !clear) msg += `（すでに同じ選択の ${nf(same)} 本はそのまま）`;
      if (left) {
        msg += `。決められなかった ${nf(left)} 本はそのままです（` + [sk.none ? `そのファイルがない ${nf(sk.none)} 本` : '',
          sk.several ? `当てはまるファイルが複数あって中身が違う ${nf(sk.several)} 本` : ''].filter(Boolean).join('、') + '）';
      }
      toast(msg + (res.undo.length ? '。「元に戻す」で戻せます' : ''), false, left ? 6000 : 0);
    } catch (e) { toast('正とするファイルを選べませんでした: ' + e.message, true); }
  }
  $('bulkPick').addEventListener('change', (e) => {
    const rule = e.target.value;
    e.target.value = '';                      // 選ぶたびに実行する欄なので、表示は見出しに戻す
    $('tbody').focus({ preventScroll: true });
    bulkPick(rule);
  });
  for (const b of document.querySelectorAll('#toolbar [data-bulk]')) b.addEventListener('click', () => bulkDecide(b.dataset.bulk));
  $('btnUndo').addEventListener('click', undo);

  // ------------------------------------------------------------ 詳細
  let detailTimer = 0;
  function scheduleDetail(forcePlay) {
    clearTimeout(detailTimer);
    detailTimer = setTimeout(() => loadDetail(forcePlay), 70);
  }
  async function loadDetail(forcePlay) {
    const r = curRow();
    if (!r) return;
    flushSaves();
    const req = ++S.detailReq;
    let d;
    try { d = await api(`/api/item?season=${enc(S.season)}&id=${r.id}`); } catch (e) {
      if (req === S.detailReq) toast(e.message, true);
      return;
    }
    if (req !== S.detailReq || !S.data) return;
    S.detail = d;
    renderDetail(d);
    syncDtcRow(d);
    let first = null;
    for (const s of d.sources) if (s.type === 'folder' && s.files.length) { first = { src: s.id, n: 0 }; break; }
    renderSrcButtons(d);
    if (first) playFile(first.src, first.n, S.cfg.settings.autoplay || !!forcePlay);
    else { stopPlayer(); stageMsg('この動画はどのフォルダにもありません（CSV にだけ行があります）'); }
  }

  function renderSrcButtons(d) {
    let h = '';
    for (const s of d.sources) {
      if (s.type !== 'folder') continue;
      for (const f of s.files) {
        h += `<button data-src="${esc(s.id)}" data-n="${f.n}" title="${esc(f.path)}">${esc(s.name)}${s.files.length > 1 ? ' ' + esc(f.ext.toUpperCase()) : ''}</button>`;
      }
    }
    $('srcBtns').innerHTML = h;
  }
  function markSrcButtons() {
    for (const b of $('srcBtns').children) b.classList.toggle('on', b.dataset.src === P.src && Number(b.dataset.n) === P.n);
  }
  $('srcBtns').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b) playFile(b.dataset.src, Number(b.dataset.n), true);
  });

  // CSV に足す行の DateTime に何が入るかの説明
  function fillHint(d) {
    const f = d.fill;
    const minute = f.minute_only ? 'この CSV の DateTime は分単位なので、秒は 00 にそろえます。' : '';
    if (f.origin === 'embedded') {
      return `<p class="hint">空欄の DateTime には、埋め込まれた撮影日時から <b>${esc(f.text)}</b> が入ります。${minute}</p>`;
    }
    if (f.origin === 'mtime') {
      const why = f.dt_source === 'mtime' ? '' : '（埋め込まれた撮影日時がないため）';
      return `<p class="hint">空欄の DateTime には、ファイルの更新日時から <b>${esc(f.text)}</b> が入ります${why}。${minute}</p>`;
    }
    if (f.origin === 'unreadable') {
      return '<p class="hint">動画を読めなかったため、空欄の DateTime は NA になります。保存場所の接続を確かめてください。</p>';
    }
    let h = '<p class="hint">空欄の DateTime には <b>NA</b> が入ります（埋め込まれた撮影日時がないため）。</p>';
    if (f.dt_source === 'embedded' && d.mtime) {
      h += '<p class="hint"><button class="link" data-dtsrc="embedded_mtime">埋め込みがないときは、ファイルの更新日時を使う設定にする</button></p>';
    }
    return h;
  }
  // 日時の補正を、Station ごとに選ぶ欄（これから CSV に行を足す動画がある Station で出す）
  function dtcStationHtml(x) {
    const refs = x.n_ref
      ? 'この Station の CSV の行の補正（入れてある日時の修正を含む）: ' + x.refs.map((r) => `${esc(r[0])} が ${nf(r[1])} 本`).join('、') +
        (x.refs_more ? `、ほか ${nf(x.refs_more)} 通り` : '') + '。'
      : 'この Station には、補正の分かる CSV の行がありません（「一つ前の動画の補正」を選ぶと NA になります）。';
    return `<div class="dsec" id="dtcStation"><h4>日時の補正（${esc(x.station)}）</h4>` +
      `<p class="hint">この Station で CSV に足す ${nf(x.n_new)} 本の DateTimeCorrected の入れ方を選びます。入る値は、一覧に青い字で出ます（動画の日時は、${S.cfg && S.cfg.settings.dt_source === 'mtime' ? 'ファイルの更新日時です' : '自動で読み取ります'}）。</p>` +
      '<div class="dtcsel">' + ['same', 'prev', 'na'].map((m) =>
        `<label><input type="radio" name="stDtc" value="${m}"${x.mode === m ? ' checked' : ''}>${DTC_LABEL[m]}</label>`).join('') + '</div>' +
      `<p class="hint" id="stDtcNote">${x.chosen ? 'この Station に選んだ入れ方です。<button class="link" id="stDtcClear">選択を外す</button>'
        : `この Station には、まだ選んでいません。既定の「${DTC_LABEL[x.default]}」を使います。`}</p>` +
      `<p class="hint">${refs}</p>` +
      '<label class="setrow hint">選んでいない Station の入れ方<select id="dtcDefault">' +
      ['same', 'prev', 'na'].map((m) => `<option value="${m}"${x.default === m ? ' selected' : ''}>${DTC_LABEL[m]}</option>`).join('') +
      '</select></label><p class="hint" id="stDtcProg" hidden></p></div>';
  }
  // 入れ方を変えたあとに届いた値（これから入る日時）を、一覧に反映する
  function applyDtcValues(r) {
    const vals = Object.entries(r.values || {});
    if (!vals.length && !r.info && !r.default) return;
    for (const [id, v] of vals) {
      const row = S.byId.get(Number(id));
      if (row) { row.dtc = v[0]; row.nw = v[1]; }
    }
    const before = S.stBack.join(',');
    markBackward();
    if (r.info && S.data && S.data.csv) {
      const key = r.info.station.toLowerCase();
      if (r.info.chosen) S.data.csv.dtc_modes[key] = r.info.mode; else delete S.data.csv.dtc_modes[key];
    }
    if (r.default && S.data && S.data.csv) S.data.csv.dtc_default = r.default;
    renderRows();
    // Station の一覧は、印が変わったときだけ描き直す（読み取りの途中で、押そうとしているボタンを作り直さないため）
    if (r.info || r.default || S.stBack.join(',') !== before) renderStations();
  }
  // 動画の日時の自動読み取り。CSV に行がない動画の DateTimeCorrected に入る日時は、動画の日時を読まないと決まらない
  // （入れ方が「あとで入力する」の Station を除く）。Season を開いたら、まだ読んでいない動画を裏で少しずつ読み、
  // 読めた分から一覧に青い字で出す。いま見ている Station の動画を先に読む
  function dtcProgHtml() {
    return esc(S.dtcProg) + (S.dtcRetry ? ' <button class="link" id="dtcRetry">もう一度読む</button>' : '');
  }
  // retry: 読めなかった動画があるときに、「もう一度読む」を出す
  function setDtcProg(text, retry) {
    S.dtcProg = text || '';
    S.dtcRetry = !!(text && retry);
    const el = document.getElementById('dtcProg');
    if (el) { el.innerHTML = dtcProgHtml(); el.hidden = !S.dtcProg; }
  }
  $('status').addEventListener('click', (e) => { if (e.target.id === 'dtcRetry') autoReadDtc(); });
  async function autoReadDtc() {
    const season = S.season, token = ++S.dtcReadReq;
    const alive = () => !!S.data && S.season === season && token === S.dtcReadReq;
    if (!S.data || !S.showDtc || !S.rows.some((r) => r.nw === 3)) { setDtcProg(''); return; }
    let fresh = true, r = null;
    for (let n = 0; n < 200000; n++) {
      if (S.scanning) { setDtcProg(''); return; }      // 走査が終わると一覧を読み直すので、そのときに続きを読む
      const cur = curRow();
      const first = S.filt.station !== null ? S.data.stations[S.filt.station] : (cur ? S.data.stations[cur.st] : '');
      try { r = await api('/api/dtc', { season, all: true, read: true, fresh, first }); } catch (e) {
        if (alive()) setDtcProg('');                   // 走査や同期の途中など。終わると一覧を読み直して、続きを読む
        return;
      }
      if (!S.data || S.season !== season) return;
      applyDtcValues(r);                               // 読めた値は、あとから始まった読み取りがあっても一覧に出す
      if (token !== S.dtcReadReq) return;              // 新しい読み取りが始まっている（続きは、そちらが読む）
      fresh = false;
      if (!(r.pending > 0)) break;
      setDtcProg(`動画の日時を読み取り中（残り ${nf(r.pending)} 本）`);
    }
    // 最後に、一覧をサーバーの値にそろえる（読み取りの途中で入れ方を変えたときなどに、古い値を残さないため）
    try {
      const all = await api('/api/dtc', { season, all: true });
      if (!alive()) return;
      applyDtcValues(all);
    } catch (e) { /* そろえられなくても、次に開いたときにそろう */ }
    if (!alive()) return;
    if (r && r.unreadable) setDtcProg(`日時を読めなかった動画 ${nf(r.unreadable)} 本（保存場所の接続を確かめてください）`, true);
    else setDtcProg('');
  }
  let dtcBusy = false;
  // いま見ている動画の Station の入れ方を決める（mode が '' なら選択を外す）。動画の日時をまだ読んでいない分は、続けて読む
  async function setStationDtc(mode) {
    const d = S.detail;
    if (!d || dtcBusy || blockedByScan()) { refreshDetailOnly(); return; }
    const season = S.season;
    dtcBusy = true;
    try {
      await flushSaves();
      let r = await api('/api/dtc', { season, id: d.id, mode });
      applyDtcValues(r);
      for (let n = 0; r.pending > 0 && n < 2000 && S.season === season && S.data; n++) {
        const el = document.getElementById('stDtcProg');
        if (el) { el.hidden = false; el.textContent = `${r.station} の動画の日時を読み取り中（残り ${nf(r.pending)} 本）`; }
        r = await api('/api/dtc', { season, id: d.id });
        applyDtcValues(r);
      }
      if (r.unreadable) toast(`${nf(r.unreadable)} 本は、動画を読めませんでした（保存場所の接続を確かめてください）`, true);
    } catch (e) {
      toast('日時の補正を保存できませんでした: ' + e.message, true);
    } finally {
      dtcBusy = false;
      refreshDetailOnly();
      autoReadDtc();        // ほかの Station の未読の動画を読み続ける。未読がなくなっていれば、下の帯の知らせを消す
    }
  }
  // 選んでいない Station に使う、既定の入れ方を変える
  async function setDtcDefault(value) {
    if (dtcBusy || !(await setDtcMode(value))) { refreshDetailOnly(); return; }
    try { applyDtcValues(await api('/api/dtc', { season: S.season, all: true })); } catch (e) { toast(e.message, true); }
    refreshDetailOnly();
    autoReadDtc();          // 動画の日時が要る入れ方に変えたときは、まだ読んでいない動画を読む
  }
  // CSV に足す行の DateTimeCorrected に入る値の説明（入れ方は、上の「日時の補正」で Station ごとに選ぶ）
  function dtcFillHint(f) {
    const where = '入れ方は、上の「日時の補正」で Station ごとに選べます。';
    if (f.origin === 'fix') return `<p class="hint">空欄の DateTimeCorrected には <b>${esc(f.text)}</b> が入ります（上の「日時の修正」で入れた補正 ${esc(f.offset)} を、DateTime に足した値）。</p>`;
    if (f.origin === 'same') return `<p class="hint">空欄の DateTimeCorrected には、DateTime と同じ <b>${esc(f.text)}</b> が入ります（動画の日時のまま）。${where}</p>`;
    if (f.origin === 'prev' || f.origin === 'next') {
      return `<p class="hint">空欄の DateTimeCorrected には <b>${esc(f.text)}</b> が入ります。一つ${f.origin === 'prev' ? '前' : '後'}の動画（${esc(f.ref.stem)}）の補正（${esc(f.ref.offset)}）を適用します` +
        (f.origin === 'next' ? '（この Station で、前に補正の分かる動画がないため）' : '') + `。${where}</p>`;
    }
    if (f.origin === 'none') return `<p class="hint">空欄の DateTimeCorrected には <b>NA</b> が入ります（同じ Station に、補正の分かる動画がないため）。${where}</p>`;
    if (f.origin === 'nodt') return `<p class="hint">空欄の DateTimeCorrected には <b>NA</b> が入ります（DateTime が日時でないため）。${where}</p>`;
    return `<p class="hint">空欄の DateTimeCorrected には <b>NA</b> が入ります（あとで入力する設定）。${where}</p>`;
  }
  // DateTime の取得元を切り替えて保存する
  async function setDtSource(value) {
    const cfg = JSON.parse(JSON.stringify(S.cfg));
    cfg.settings.dt_source = value;
    try {
      const r = await api('/api/config', cfg);
      S.cfg = r.config;
    } catch (e) { toast('設定を保存できませんでした: ' + e.message, true); return false; }
    refreshDetailOnly();
    // 一覧に出している「これから入る値」も、新しい取得元の値に変える。動画を開く取得元にしたときは、読み取りを始める
    if (S.data && S.showDtc) {
      try { applyDtcValues(await api('/api/dtc', { season: S.season, all: true })); } catch (e) { /* 次に開いたときにそろう */ }
      autoReadDtc();
    }
    return true;
  }
  // 再生を止めずに、右側の詳細だけを読み直す
  async function refreshDetailOnly() {
    const r = curRow();
    if (!r || !S.detail || S.detail.id !== r.id) return;
    const req = S.detailReq;
    let d;
    try { d = await api(`/api/item?season=${enc(S.season)}&id=${r.id}`); } catch (e) { return; }
    if (req !== S.detailReq) return;
    const memoEl = $('memo');
    const act = document.activeElement;
    if (act && ((memoEl && act === memoEl) || act.id === 'fixTime')) return;   // 入力中は書き換えない
    S.detail = d;
    renderDetail(d);
    syncDtcRow(d);
  }
  // 詳細を読んだときに、その動画の日時も読まれる。一覧の行に出す「これから入る値」を、それにそろえる
  function syncDtcRow(d) {
    const r = S.byId.get(d.id);
    if (r && d.dtc_row && (r.dtc !== d.dtc_row[0] || r.nw !== d.dtc_row[1])) applyDtcValues({ values: { [d.id]: d.dtc_row } });
  }

  function syncDecideButtons() {
    const r = curRow();
    for (const b of document.querySelectorAll('#detail .decide button')) {
      b.classList.toggle('on', !!r && b.dataset.dec === r.dec);
    }
  }
  // 前後の確認用に出している動画では、判断、メモ、入力欄を変えられないようにする
  function syncLock() {
    const r = curRow();
    const cx = r && S.detail && S.detail.id === r.id ? S.ctx.get(r.id) : 0;
    const note = document.getElementById('ctxNote');
    if (note) {
      note.hidden = !cx;
      if (cx) {
        note.innerHTML = `${ctxTags(cx)}表示中の動画の${cx === 3 ? '前後' : cx === 1 ? '一つ前' : '一つ後'}にある動画です。確認用に表示しているので、判断とメモは変えられません（絞り込みを外すと変えられます）。`;
      }
    }
    for (const el of document.querySelectorAll('#detail .decide button, #detail #memo, #detail #memoStation, #detail input[name="pick"], #addrow input, #dtcStation input, #dtcStation select, #dtcStation button')) {
      el.disabled = !!cx;
    }
    syncFixUI();
  }

  function renderDetail(d) {
    const data = S.data;
    const hasCsvSource = data.sources.some((s) => s.type === 'csv');
    const needPick = !!(d.flags & (F.SIZE | F.DUP));
    let h = `<div class="dname"><small>${esc(d.station)}</small>${esc(d.stem)}</div><div class="dtags">${tagsHtml(d.flags)}</div>`;
    h += '<p class="ctxnote" id="ctxNote" hidden></p>';
    h += '<div class="decide">' +
      '<button data-dec="k" class="k">残す<kbd>K</kbd></button><button data-dec="d" class="d">削除する<kbd>D</kbd></button>' +
      '<button data-dec="e" class="e">例外<kbd>E</kbd></button><button data-dec="" class="u">未判断<kbd>U</kbd></button></div>';
    h += `<textarea id="memo" placeholder="メモ（判断の理由など）">${esc(d.memo)}</textarea>`;
    h += `<div class="memoact"><button class="link" id="memoStation" title="この Season の、同じ Station の動画すべてに、上のメモを入れます">${esc(d.station)} の動画すべてに、このメモを入れる</button></div>`;
    h += '<div class="dsec"><h4>保存場所ごとの状況</h4>';
    let csvInfo = null;
    for (const s of d.sources) {
      if (s.type === 'folder') {
        if (!s.files.length) {
          h += `<div class="dfile none"><div class="l1"><span class="sn">${esc(s.name)}</span><span>なし</span></div></div>`;
          continue;
        }
        // Season フォルダの名前は、Season 名と違うか、この動画のファイルが複数あるときに見せる
        const showDir = s.files.length > 1 || s.files.some((f) => f.folder && f.folder !== data.season);
        for (const f of s.files) {
          const pv = f.pick || (s.id + ':' + f.name);
          h += `<div class="dfile"><div class="l1"><span class="sn">${esc(s.name)}</span><span class="fnm">${esc(f.name)}</span></div>` +
            `<div class="l2"><span>${fmtSize(f.size)}（${nf(f.size)} バイト）</span><span>更新 ${fmtTime(f.mtime)}</span></div>` +
            (showDir && f.folder ? `<div class="l2"><span>フォルダ ${esc(f.folder)}${f.station_dir && f.station_dir !== d.station ? ' / ' + esc(f.station_dir) : ''}</span></div>` : '') +
            `<div class="l2"><button data-play="${esc(s.id)}" data-n="${f.n}">再生</button>` +
            `<button data-open="file" data-src="${esc(s.id)}" data-n="${f.n}">既定のプレーヤーで開く</button>` +
            `<button data-open="folder" data-src="${esc(s.id)}" data-n="${f.n}">フォルダを開く</button>` +
            (needPick ? `<label><input type="radio" name="pick" value="${esc(pv)}"${d.pick === pv ? ' checked' : ''}>これを正とする</label>` : '') +
            '</div></div>';
        }
      } else {
        csvInfo = s.csv;
        if (!s.csv) {
          h += `<div class="dfile none"><div class="l1"><span class="sn">${esc(s.name)}</span><span>行なし</span></div></div>`;
        } else {
          h += `<div class="dfile"><div class="l1"><span class="sn">${esc(s.name)}</span><span class="fnm">${esc(s.csv.file)}</span></div>` +
            `<div class="l2"><span>${nf(s.csv.n)} 行</span><span>DateTime ${esc(s.csv.dt || '（空欄）')}</span></div>`;
          const row = s.csv.rows && s.csv.rows[0];
          if (row && d.header.length) {
            h += '<details><summary class="muted">行の内容</summary><dl class="kv">' +
              d.header.map((name, i) => `<dt>${esc(name)}</dt><dd>${esc(row[i] == null ? '' : row[i])}</dd>`).join('') + '</dl></details>';
          }
          h += '</div>';
        }
      }
    }
    h += '</div>';
    // CSV にしかない動画: 「残す」としたときに付く印の説明
    const hasFile = d.sources.some((x) => x.type === 'folder' && x.files.length);
    const mk = data.csv && data.csv.mark;
    if (csvInfo && !hasFile) {
      h += '<div class="dsec"><h4>CSV にしかない動画</h4><p class="hint">';
      if (d.flags & F.DELETED) {
        h += 'DeleteFlag が TRUE の行で、どの保存場所にも動画がありません。削除した動画の記録として扱い、不一致には数えません。';
      } else {
        h += data.csv.has_delflag
          ? '「削除する」と判断すると、同期でこの行の DeleteFlag を <b>TRUE</b> にします（削除した動画の記録になり、不一致から外れます）。'
          : 'この CSV には DeleteFlag 列がないので、「削除する」と判断しても行は変わりません。';
        if (mk && mk.text) {
          h += mk.col ? `「残す」と判断すると、同期でこの行の ${esc(mk.col)} 列に「<b>${esc(mk.text)}</b>」と書きます。`
            : `印を書く列（${esc(mk.cols.join('、') || '指定なし')}）が CSV にないため、「残す」と判断しても「${esc(mk.text)}」の印は付きません。`;
        }
        h += 'どの判断でも、行は消しません。';
      }
      h += '</p></div>';
    }
    if (d.dtfix) h += dtfixHtml(d);
    if (d.embedded && d.embedded.text) {
      h += '<div class="dsec"><h4>動画の日時</h4><dl class="kv"><dt>埋め込まれた撮影日時</dt><dd>' +
        (d.embedded.unreadable ? '動画を読めませんでした（保存場所の接続を確かめてください）'
          : d.embedded.text === 'NA' ? 'なし（この動画には記録されていません）'
            : `${esc(d.embedded.text)} <span class="muted">${esc(d.embedded.src)}</span>`) + '</dd>';
      if (d.mtime) {
        h += `<dt>ファイルの更新日時</dt><dd>${esc(d.mtime.text)} <span class="muted">${esc(d.mtime.src)}</span>` +
          (d.mtime.differs ? '<div class="muted">保存場所によって更新日時が違います（最も古いものを表示）</div>' : '') + '</dd>';
      }
      h += '</dl></div>';
    }
    if (d.dtc_station && d.dtc_station.n_new) h += dtcStationHtml(d.dtc_station);
    if (hasCsvSource && !csvInfo && d.ref && data.csv) {
      const fixed = new Set(data.csv.fixed_cols);
      h += '<div class="dsec"><h4>CSV に足す行</h4>' +
        `<p class="hint">「残す」と判断すると、Season、Station、File（${esc(d.ref.name)}）を埋めた行が、「書き出しと実行」の同期で CSV に入ります。</p>`;
      if (data.csv.has_dt && d.fill) h += fillHint(d);
      if (d.fill_dtc) h += dtcFillHint(d.fill_dtc);
      const defs = d.defaults || data.csv.defaults || {};
      if (Object.keys(defs).length) {
        h += '<p class="hint">ほかの列は、空欄のままにすると薄い字の既定値が入ります（既定値は「保存場所と設定」で変えられます）。</p>';
      }
      h += '<div class="addrow" id="addrow">';
      // 保存場所の列（HDD、NAS など）は、同期の最後に実際の所在を書くので、ここでは入力させない
      const placeNames = new Set(S.cfg.sources.filter((x) => x.type === 'folder' && x.col).map((x) => x.col.trim().toLowerCase()));
      data.csv.header.forEach((name, i) => {
        if (fixed.has(i) || placeNames.has(name.trim().toLowerCase())) return;
        const low = name.trim().toLowerCase();
        const isDt = low === 'datetime';
        const val = d.csv_fields[name] || '';
        const ref = d.fill_dtc && d.fill_dtc.ref;
        // 空欄のままにしたときに入る値を、薄い字で出す
        const ph = isDt ? ((d.fill && d.fill.text) || 'NA')
          : low === 'datetimecorrected' && d.fill_dtc ? d.fill_dtc.text
            : ref && low === 'datetimeisok' && ref.isok ? ref.isok
              : ref && low === 'datetimechange' && ref.change ? ref.change : (defs[i] || '');
        h += `<label>${esc(name)}</label><input type="text" data-col="${esc(name)}" value="${esc(val)}"` +
          (ph ? ` placeholder="${esc(ph)}"` : '') + '>';
      });
      h += '</div></div>';
    }
    $('detail').innerHTML = h;
    $('detail').classList.remove('stale');
    syncDecideButtons();
    syncLock();
  }

  // ------------------------------------------------------------ 日時の修正
  // 動画を 1 本選んで正しい日時を入れ、同じ補正（正しい日時 − カメラの日時）を、同じ Station の前後の動画にも入れる。
  // 入れた値は一覧に青い字で出て、CSV は同期のときに書き換える
  const RE_USER_DT = /^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$/;
  // 利用者が入れた日時（2026/12/12 13:56。秒は任意）を、比べるための数にする。読めなければ NaN
  function userDtMs(text) {
    const m = RE_USER_DT.exec(String(text || '').replace(/\u3000/g, ' '));
    if (!m) return NaN;
    const y = +m[1], mo = +m[2], d = +m[3], h = +m[4], mi = +m[5], sec = +(m[6] || 0);
    if (mo < 1 || mo > 12 || d < 1 || h > 23 || mi > 59 || sec > 59) return NaN;
    const t = Date.UTC(y, mo - 1, d, h, mi, sec);
    return new Date(t).getUTCDate() === d ? t : NaN;        // 2 月 30 日のような日付は受け付けない
  }
  function fmtUserDt(ms) {
    if (isNaN(ms)) return '';
    const d = new Date(ms), p = (n) => String(n).padStart(2, '0');
    return `${d.getUTCFullYear()}/${p(d.getUTCMonth() + 1)}/${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}` +
      (d.getUTCSeconds() ? ':' + p(d.getUTCSeconds()) : '');
  }
  // 補正（秒）を「+2473 日 12:17:00」の形にする
  function offsetText(sec) {
    sec = Math.round(sec);
    if (!sec) return 'なし';
    const n = Math.abs(sec), d = Math.floor(n / 86400), r = n % 86400, p = (x) => String(x).padStart(2, '0');
    return (sec > 0 ? '+' : '-') + (d ? `${d} 日 ` : '') + `${Math.floor(r / 3600)}:${p(Math.floor(r % 3600 / 60))}:${p(r % 60)}`;
  }
  function dtfixHtml(d) {
    const x = d.dtfix;
    let h = `<div class="dsec" id="dtfix"><h4>日時の修正（${esc(d.station)}）</h4>`;
    if (!x.has_base) {
      return h + '<p class="hint">この動画は、カメラの日時（DateTime）が分からないので、正しい日時を入れられません。</p></div>';
    }
    const cur = x.cur || '（値なし）';
    // 修正を入れてある動画では、いまの CSV の値と、同期で書く値を分けて出す
    const pending = x.fix !== null && x.has_csv && x.csv !== x.cur;
    h += `<dl class="kv"><dt>カメラの日時</dt><dd>${esc(x.base)} <span class="muted">${x.has_csv ? 'DateTime' : 'DateTime に入る値'}</span></dd>` +
      (pending ? `<dt>いまの CSV の値</dt><dd>${esc(x.csv || '（空欄）')}</dd>` : '') +
      `<dt>${pending ? '同期で書く値' : 'DateTimeCorrected'}</dt><dd>` + (x.fix !== null
        ? `<span class="fixv">${esc(cur)}</span> <span class="muted">補正 ${esc(x.fix_text)}${pending ? '' : '（同期で CSV に入ります）'}</span>`
        : esc(cur) + (x.now ? ` <span class="muted">補正 ${esc(offsetText(x.now))}</span>` : '')) + '</dd></dl>';
    // 入力欄には、いまの値を入れておく（分だけ直す、といった使い方がしやすい）
    const pre = fmtUserDt(dtMs(x.cur)) || fmtUserDt(dtMs(x.base));
    h += `<div class="fixin"><label for="fixTime">正しい日時</label><input type="text" id="fixTime" value="${esc(pre)}" placeholder="2026/12/12 13:56" spellcheck="false" autocomplete="off"><span id="fixOff"></span></div>` +
      '<div class="fixbtns"><button data-fix="one" title="この動画だけに、入れた日時を入れます"></button>' +
      '<button data-fix="after" title="この動画と、同じ Station でこの動画より後ろの動画に、同じ補正を入れます"></button>' +
      '<button data-fix="before" title="この動画と、同じ Station でこの動画より前の動画に、同じ補正を入れます"></button>' +
      '<button data-fix="all" title="同じ Station の動画すべてに、同じ補正を入れます"></button></div>';
    if (x.breaks) {
      h += `<label class="setrow hint"><input type="checkbox" id="fixStop"${S.fixStop ? ' checked' : ''}>カメラの時計が戻ったところを越えない</label>` +
        `<p class="hint">この Station では、カメラの日時が途中で ${nf(x.breaks)} 回戻っています。戻る前とあとでは補正が違うので、ふつうは越えません。この動画の区間は ${esc(x.seg[0])} から ${esc(x.seg[1])} です。</p>`;
    }
    h += '<p class="hint">入れた日時とカメラの日時の差（補正）を、範囲の動画に入れます。CSV は同期のときに書き換えます。</p>';
    if (x.n_fix) {
      h += '<p class="hint">' + (x.fix !== null ? '<button class="link" id="fixClearOne">この動画の修正を取り消す</button>　' : '') +
        `<button class="link" id="fixClearAll">${esc(d.station)} の修正をすべて取り消す（${nf(x.n_fix)} 本）</button></p>`;
    }
    return h + '</div>';
  }
  // 入力欄の内容に合わせて、補正の表示と、範囲のボタンを整える
  function syncFixUI() {
    const d = S.detail, box = document.getElementById('dtfix'), inp = document.getElementById('fixTime');
    if (!d || !d.dtfix || !box || !inp) return;
    const x = d.dtfix;
    const stopEl = document.getElementById('fixStop');
    const stop = stopEl ? stopEl.checked : true;
    const n = { one: 1, after: stop ? x.n_after : x.n_after_all, before: stop ? x.n_before : x.n_before_all, all: stop ? x.n_all : x.n_station };
    const label = { one: 'この動画だけ', after: `この動画以降（${nf(n.after)} 本）`, before: `この動画以前（${nf(n.before)} 本）`,
      all: (stop && x.breaks ? 'この区間すべて' : 'Station すべて') + `（${nf(n.all)} 本）` };
    const t = userDtMs(inp.value), base = dtMs(x.base);
    const ok = !isNaN(t) && !isNaN(base), locked = S.ctx.has(d.id);
    for (const b of box.querySelectorAll('[data-fix]')) {
      const k = b.dataset.fix;
      b.textContent = label[k];
      b.disabled = !ok || locked || (k !== 'one' && n[k] < 2);
    }
    for (const el of box.querySelectorAll('#fixTime, #fixStop, #fixClearOne, #fixClearAll')) el.disabled = locked;
    const off = document.getElementById('fixOff');
    off.textContent = ok ? '補正 ' + offsetText((t - base) / 1000) : (inp.value.trim() ? '「2026/12/12 13:56」の形で入れてください' : '');
    off.className = ok ? 'muted' : 'bad';
  }
  async function applyFix(scope) {
    const d = S.detail, inp = document.getElementById('fixTime');
    if (!d || !inp || blockedByScan()) return;
    if (S.ctx.has(d.id)) { toast(CTX_LOCKED); return; }
    const stopEl = document.getElementById('fixStop');
    try {
      await flushSaves();
      const r = await api('/api/dtfix', { season: S.season, id: d.id, time: inp.value.trim(), scope, stop: stopEl ? stopEl.checked : true });
      applyDtcValues(r);
      S.undo = { kind: 'dtfix', pairs: r.undo };
      $('btnUndo').disabled = false;
      toast((r.n > 1 ? `${r.station} の ${nf(r.n)} 本（${r.first} から ${r.last}）に、補正 ${r.offset_text} を入れました`
        : `${r.first} の日時を修正しました（補正 ${r.offset_text}）`) + '。CSV は同期のときに書き換えます。「元に戻す」で戻せます', false, 5000);
      refreshDetailOnly();
    } catch (e) { toast('日時を修正できませんでした: ' + e.message, true); }
  }
  async function clearFix(scope) {
    const d = S.detail;
    if (!d || blockedByScan()) return;
    if (S.ctx.has(d.id)) { toast(CTX_LOCKED); return; }
    try {
      const r = await api('/api/dtfix', { season: S.season, id: d.id, clear: scope });
      applyDtcValues(r);
      if (r.undo.length) { S.undo = { kind: 'dtfix', pairs: r.undo }; $('btnUndo').disabled = false; }
      toast(`${nf(r.n)} 本の日時の修正を取り消しました（「元に戻す」で戻せます）`);
      refreshDetailOnly();
    } catch (e) { toast('取り消せませんでした: ' + e.message, true); }
  }

  $('detail').addEventListener('click', async (e) => {
    const b = e.target.closest('button');
    if (!b || !S.detail) return;
    if (b.dataset.dec !== undefined) { decide(b.dataset.dec); return; }
    if (b.id === 'memoStation') { memoToStation(); return; }
    if (b.id === 'stDtcClear') { setStationDtc(''); return; }
    if (b.dataset.fix) { applyFix(b.dataset.fix); return; }
    if (b.id === 'fixClearOne') { clearFix('one'); return; }
    if (b.id === 'fixClearAll') { clearFix('all'); return; }
    if (b.dataset.dtsrc) {
      if (await setDtSource(b.dataset.dtsrc)) toast('埋め込みがないときは、ファイルの更新日時を使う設定にしました');
      return;
    }
    if (b.dataset.play !== undefined) { playFile(b.dataset.play, Number(b.dataset.n), true); return; }
    if (b.dataset.open) {
      try {
        await api('/api/open', { season: S.season, id: S.detail.id, src: b.dataset.src, n: Number(b.dataset.n), mode: b.dataset.open });
      } catch (err) { toast(err.message, true); }
    }
  });
  // ボタンを押したあとも、キー操作が一覧に届くようにする
  for (const id of ['detail', 'toolbar', 'pbar', 'mjbar']) {
    $(id).addEventListener('click', (e) => { if (e.target.closest('button')) $('tbody').focus({ preventScroll: true }); });
  }
  function saveField(field, value, id) {
    return api('/api/field', { season: S.season, id, field, value })
      .then((r) => { if (r && r.dtc_row) applyDtcValues({ values: { [id]: r.dtc_row } }); })
      .catch((e) => toast('保存できませんでした: ' + e.message, true));
  }
  // 入力の保存は少し待ってから行う。別の動画へ移る前に、待っている保存は必ず済ませる。
  const pending = new Map();   // 'memo:12' -> { timer, run }
  function saveLater(field, value, id) {
    const key = field + ':' + id;
    const old = pending.get(key);
    if (old) clearTimeout(old.timer);
    const run = () => { pending.delete(key); if (field === 'memo') renderRows(); return saveField(field, value, id); };
    pending.set(key, { timer: setTimeout(run, 500), run });
  }
  function flushSaves() {
    const jobs = [];
    for (const p of Array.from(pending.values())) { clearTimeout(p.timer); jobs.push(p.run()); }
    return Promise.all(jobs);
  }
  window.addEventListener('beforeunload', flushSaves);
  $('detail').addEventListener('input', (e) => {
    if (!S.detail || S.ctx.has(S.detail.id)) return;
    const id = S.detail.id;
    if (e.target.id === 'fixTime') { syncFixUI(); return; }
    if (e.target.id === 'memo') {
      const v = e.target.value;
      const r = S.byId.get(id);
      if (r) r.memo = v;
      saveLater('memo', v, id);
    } else if (e.target.dataset.col !== undefined) {
      const vals = {};
      for (const inp of document.querySelectorAll('#addrow input')) if (inp.value.trim()) vals[inp.dataset.col] = inp.value.trim();
      S.detail.csv_fields = vals;
      saveLater('csv_fields', vals, id);
    }
  });
  $('detail').addEventListener('focusout', flushSaves);
  $('detail').addEventListener('change', (e) => {
    if (!S.detail) return;
    if (e.target.name === 'stDtc') { setStationDtc(e.target.value); return; }
    if (e.target.id === 'dtcDefault') { setDtcDefault(e.target.value); return; }
    if (e.target.id === 'fixStop') { S.fixStop = e.target.checked; syncFixUI(); return; }
    if (e.target.name === 'pick' && !S.ctx.has(S.detail.id)) {
      S.detail.pick = e.target.value;
      saveField('pick', e.target.value, S.detail.id);
      const row = S.byId.get(S.detail.id), sid = e.target.value.split(':')[0];
      if (row) { row.pk = S.data.sources.findIndex((x) => x.id === sid); renderRows(); }
    }
  });

  // ------------------------------------------------------------ 再生
  const P = { kind: '', src: '', n: -1, req: 0 };
  const MJ = { info: null, base: 0, t0: 0, playing: false, raf: 0, busy: false, want: null, shown: -1 };

  function stageMsg(text) {
    const m = $('stageMsg');
    m.textContent = text || '';
    m.hidden = !text;
  }
  function stopPlayer() {
    P.req++;
    P.kind = '';
    MJ.playing = false;
    cancelAnimationFrame(MJ.raf);
    MJ.info = null; MJ.busy = false; MJ.want = null;
    const vid = $('vid');
    vid.onerror = null;
    try { vid.pause(); } catch (e) { /* 何もしない */ }
    if (vid.getAttribute('src')) { vid.removeAttribute('src'); vid.load(); }
    vid.hidden = true;
    $('cv').hidden = true;
    $('mjbar').hidden = true;
  }

  async function playFile(srcId, n, autoplay) {
    const d = S.detail;
    if (!d) return;
    const src = d.sources.find((s) => s.id === srcId);
    const f = src && src.files && src.files[n];
    if (!f) return;
    stopPlayer();
    const req = P.req;
    P.src = srcId; P.n = n;
    markSrcButtons();
    const qs = `season=${enc(S.season)}&id=${d.id}&src=${enc(srcId)}&n=${n}`;
    if (f.ext.toLowerCase() === 'avi') {
      stageMsg('読み込み中');
      let info;
      try { info = await api('/api/avinfo?' + qs); } catch (e) {
        if (req === P.req) stageMsg('再生できません: ' + e.message);
        return;
      }
      if (req !== P.req) return;
      if (info.mjpeg) { startMJ(info, autoplay); return; }
      if (info.ffmpeg) { startVideo('/transcode?' + qs, autoplay, qs, true); return; }
      stageMsg(`この AVI（${info.codec || '形式不明'}）はアプリ内で再生できません。「既定のプレーヤーで開く」を使うか、設定で ffmpeg の場所を指定してください。`);
      return;
    }
    startVideo('/media?' + qs, autoplay, qs, false);
  }

  function startVideo(url, autoplay, qs, isTranscode) {
    const vid = $('vid');
    const req = P.req;
    P.kind = 'video';
    stageMsg('');
    vid.hidden = false;
    vid.defaultPlaybackRate = S.speed;
    vid.src = url;
    vid.playbackRate = S.speed;
    vid.onerror = () => {
      if (req !== P.req) return;
      if (!isTranscode && S.ffmpeg) { startVideo('/transcode?' + qs, autoplay, qs, true); return; }
      vid.hidden = true;
      stageMsg('このブラウザでは再生できない形式です。「既定のプレーヤーで開く」を使ってください。');
    };
    if (autoplay) {
      const p = vid.play();
      if (p && p.catch) p.catch(() => { /* 自動再生が止められた場合は、再生ボタンで始める */ });
    }
  }
  $('vid').tabIndex = -1;
  $('vid').addEventListener('focus', () => $('tbody').focus({ preventScroll: true }));

  function mjPos() {
    if (!MJ.info) return 0;
    if (!MJ.playing) return MJ.base;
    const p = MJ.base + (performance.now() - MJ.t0) / 1000 * MJ.info.fps * S.speed;
    return Math.min(MJ.info.n - 1, Math.floor(p));
  }
  function mjDraw(i) {
    const info = MJ.info;
    if (!info) return;
    if (MJ.busy) { MJ.want = i; return; }
    MJ.busy = true;
    const img = new Image();
    img.onload = () => {
      if (MJ.info !== info) return;
      MJ.busy = false;
      const cv = $('cv');
      if (cv.dataset.auto === '1') {
        const sc = Math.min(1, 1280 / img.naturalWidth);
        cv.width = Math.round(img.naturalWidth * sc); cv.height = Math.round(img.naturalHeight * sc);
        cv.dataset.auto = '0';
      }
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      MJ.shown = i;
      MJ.errors = 0;
      if (MJ.want !== null && MJ.want !== i) { const w = MJ.want; MJ.want = null; mjDraw(w); } else MJ.want = null;
    };
    img.onerror = () => {
      if (MJ.info !== info) return;
      MJ.busy = false; MJ.want = null;
      MJ.errors = (MJ.errors || 0) + 1;
      if (MJ.errors >= 5) {        // 続けて読めない: 接続が切れた、ファイルが動かされた、など
        const at = mjPos();
        MJ.playing = false; cancelAnimationFrame(MJ.raf); MJ.base = at; mjUI(at);
        stageMsg('動画を読めなくなりました。保存場所の接続を確かめて、もう一度選び直してください。');
        $('cv').hidden = true;
      }
    };
    img.src = `/frame?t=${info.token}&i=${i}`;
  }
  function mjUI(p) {
    const info = MJ.info;
    if (!info) return;
    $('mjSeek').value = String(p);
    $('mjTime').textContent = `${(p / info.fps).toFixed(1)} / ${(info.n / info.fps).toFixed(1)} 秒`;
    $('mjPlay').textContent = MJ.playing ? '停止' : '再生';
  }
  function mjLoop() {
    if (!MJ.playing || !MJ.info) return;
    const p = mjPos();
    if (p !== MJ.shown) mjDraw(p);
    if (p >= MJ.info.n - 1) { MJ.base = MJ.info.n - 1; MJ.playing = false; mjUI(MJ.base); return; }
    mjUI(p);
    MJ.raf = requestAnimationFrame(mjLoop);
  }
  function mjPlay() {
    if (!MJ.info) return;
    if (MJ.base >= MJ.info.n - 1) MJ.base = 0;
    MJ.t0 = performance.now();
    MJ.playing = true;
    mjLoop();
  }
  function mjPause() {
    if (!MJ.info) return;
    MJ.base = mjPos();
    MJ.playing = false;
    cancelAnimationFrame(MJ.raf);
    mjDraw(MJ.base);
    mjUI(MJ.base);
  }
  function mjSeekTo(i) {
    if (!MJ.info) return;
    MJ.base = Math.max(0, Math.min(MJ.info.n - 1, Math.round(i)));
    MJ.t0 = performance.now();
    mjDraw(MJ.base);
    mjUI(MJ.base);
  }
  function startMJ(info, autoplay) {
    P.kind = 'mj';
    MJ.info = info; MJ.base = 0; MJ.shown = -1; MJ.busy = false; MJ.want = null; MJ.playing = false; MJ.errors = 0;
    const cv = $('cv');
    if (info.width && info.height) {
      const sc = Math.min(1, 1280 / info.width);
      cv.width = Math.max(2, Math.round(info.width * sc)); cv.height = Math.max(2, Math.round(info.height * sc));
      cv.dataset.auto = '0';
    } else cv.dataset.auto = '1';
    cv.hidden = false;
    stageMsg('');
    $('mjSeek').max = String(Math.max(0, info.n - 1));
    $('mjbar').hidden = false;
    mjDraw(0);
    if (autoplay) mjPlay(); else mjUI(0);
  }
  $('mjPlay').addEventListener('click', () => { if (MJ.playing) mjPause(); else mjPlay(); });
  $('mjSeek').addEventListener('input', (e) => mjSeekTo(Number(e.target.value)));
  $('cv').addEventListener('click', () => { if (MJ.playing) mjPause(); else mjPlay(); });

  function togglePlay() {
    if (P.kind === 'mj') { if (MJ.playing) mjPause(); else mjPlay(); } else if (P.kind === 'video') {
      const vid = $('vid');
      if (vid.paused) { const p = vid.play(); if (p && p.catch) p.catch(() => {}); } else vid.pause();
    }
  }
  function seekBy(sec) {
    if (P.kind === 'mj' && MJ.info) mjSeekTo(mjPos() + sec * MJ.info.fps);
    else if (P.kind === 'video') { const vid = $('vid'); if (isFinite(vid.duration)) vid.currentTime = Math.max(0, Math.min(vid.duration, vid.currentTime + sec)); }
  }
  function setSpeed(sp) {
    if (P.kind === 'mj' && MJ.playing) { MJ.base = mjPos(); MJ.t0 = performance.now(); }
    S.speed = sp;
    const vid = $('vid');
    vid.defaultPlaybackRate = sp;
    vid.playbackRate = sp;
    for (const b of $('speedBtns').children) b.classList.toggle('on', Number(b.dataset.speed) === sp);
  }
  $('speedBtns').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setSpeed(Number(b.dataset.speed)); });

  // ------------------------------------------------------------ 絞り込みの操作
  $('fMismatch').addEventListener('change', (e) => {
    S.filt.mismatch = e.target.checked;
    if (e.target.checked) { S.filt.states = 0; if (S.filt.mask === S.full) S.filt.mask = null; }
    applyFilters();
  });
  $('fUndecided').addEventListener('change', (e) => { S.filt.undecided = e.target.checked; applyFilters(); });
  $('fContext').addEventListener('change', (e) => {
    S.showCtx = e.target.checked;
    try { localStorage.setItem('tm.ctx', S.showCtx ? '1' : '0'); } catch (err) { /* 保存できなくても動作は変えない */ }
    applyFilters();
  });
  $('pairs').addEventListener('click', (e) => {
    const b = e.target.closest('.chip');
    if (!b) return;
    const p = b.dataset.pair.split(',').map(Number);
    S.filt.pair = (S.filt.pair && S.filt.pair[0] === p[0] && S.filt.pair[1] === p[1]) ? null : p;
    applyFilters();
  });
  $('states').addEventListener('click', (e) => {
    const b = e.target.closest('.chip');
    if (!b) return;
    S.filt.states ^= Number(b.dataset.state);
    if (S.filt.states) S.filt.mismatch = false;   // 状態を選んだら「不一致のみ」は外す（一致や拡張子違いも見られるように）
    applyFilters();
  });
  $('patterns').addEventListener('click', (e) => {
    const b = e.target.closest('.pat');
    if (!b) return;
    const m = Number(b.dataset.mask);
    S.filt.mask = S.filt.mask === m ? null : m;
    if (S.filt.mask === S.full) S.filt.mismatch = false;
    applyFilters();
  });
  $('stationList').addEventListener('click', (e) => {
    const b = e.target.closest('.st');
    if (!b) return;
    const i = Number(b.dataset.st);
    S.filt.station = i < 0 || S.filt.station === i ? null : i;
    applyFilters();
  });
  let searchTimer = 0;
  $('fSearch').addEventListener('input', (e) => {
    clearTimeout(searchTimer);
    const v = e.target.value;
    searchTimer = setTimeout(() => { S.filt.q = v; applyFilters(); }, 120);
  });
  $('btnClear').addEventListener('click', () => {
    S.filt = { mismatch: false, undecided: false, pair: null, states: 0, mask: null, station: null, q: '', cols: {} };
    $('fSearch').value = '';
    closeColMenu();
    applyFilters();
  });

  // ------------------------------------------------------------ 走査
  function afterJob(j) {
    if (j.state === 'error') {
      openModal(`<h2>処理を完了できませんでした</h2><div class="errbox">${esc(j.error || '')}</div><div class="mfoot"><button class="primary" data-close>閉じる</button></div>`, true)
        .querySelector('[data-close]').addEventListener('click', closeModal);
      return;
    }
    if (j.kind === 'scan') { refreshSeasons(); loadSeason((j.result && j.result.season) || j.season); }
    if (j.kind === 'csv_add') {
      loadSeason(S.season || j.season);
      if (j.result) toast(`CSV に ${nf(j.result.added)} 行を書き足しました`);
    }
    if (j.kind === 'sync') {
      loadSeason(S.season || j.season);
      if (j.result) toast(`同期が終わりました（コピー ${nf(j.result.copied)} 本、移動 ${nf(j.result.moved)} 本）。「書き出しと実行」に、同期の記録の場所が出ます`);
    }
  }
  // Season を見分ける名前。先頭の英字 1 文字と数字 6 桁だけを使う設定なら、その後ろを落とす（N250102_P01 -> N250102）
  function seasonKey(name, byPrefix) {
    const v = String(name || '').normalize('NFKC').trim();
    const m = byPrefix ? /^[A-Za-z]\d{6}/.exec(v) : null;
    return m ? m[0] : v;
  }
  // 入力された Season 名（全角の英数字は半角にそろえる）。
  // 以前にフォルダ名のまま走査した Season（N250102_P01 など）は、その名前のまま開けるようにする。
  function seasonText() {
    let v = $('season').value.normalize('NFKC').trim();
    const known = (S.projects || []).some((p) => p.toLowerCase() === v.toLowerCase());
    if (!known) v = seasonKey(v, !!(S.cfg && S.cfg.settings.season_prefix));
    if (v !== $('season').value) $('season').value = v;
    return v;
  }
  // 照合に使える保存場所の数（対象にしていて、場所が入っているもの）
  function usableSources() {
    return ((S.cfg && S.cfg.sources) || []).filter((x) => x.enabled && x.path).length;
  }
  async function startScan() {
    // 走査は、いまの設定の Season 名で行う（フォルダ名のまま走査した古い Season も、まとめた名前に移る）
    const season = seasonKey(seasonText(), !!(S.cfg && S.cfg.settings.season_prefix));
    if (!season) { toast('Season を選ぶか入力してください', true); $('season').focus(); return; }
    if (usableSources() < 2) { toast('照合には、場所を入れた保存場所が 2 つ以上必要です', true); openSettings(); return; }
    await flushSaves();      // 入力中のメモなどを先に保存する
    try {
      await api('/api/scan', { season });
    } catch (e) {
      openModal(`<h2>走査を始められません</h2><div class="errbox">${esc(e.message)}</div><div class="mfoot"><button class="primary" data-close>閉じる</button></div>`, true)
        .querySelector('[data-close]').addEventListener('click', closeModal);
      return;
    }
    // 別の Season を走査するときは、いまの一覧を消す（古い一覧に付けた判断が、別の Season に届かないように）
    if (S.data && S.data.season.toLowerCase() !== season.toLowerCase()) {
      clearData();
      showEmpty('走査中です。終わると一覧が出ます。');
    } else if (!S.data) showEmpty('走査中です。終わると一覧が出ます。');
    setScanning(true);
    watchJob(afterJob);
  }
  $('btnScan').addEventListener('click', startScan);
  $('season').addEventListener('change', () => { const v = seasonText(); if (v && v !== S.season) loadSeason(v); });
  $('season').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); $('season').blur(); const v = seasonText(); if (v) loadSeason(v); }
  });

  // ------------------------------------------------------------ 設定
  // CSV に足す行の既定値を、設定の窓で編集する文字列と行き来させる
  function defsToText(defs) {
    return Object.entries(defs || {}).map(([k, v]) => `${k}=${v}`).join('\n');
  }
  function textToDefs(text) {
    const defs = {}, bad = [];
    for (const raw of String(text || '').split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      const at = line.search(/[=＝]/);
      const name = at < 0 ? '' : line.slice(0, at).trim();
      if (!name) { bad.push(line); continue; }
      const val = line.slice(at + 1).trim();
      if (val) defs[name] = val;   // 値が空の行は「既定値なし（空欄）」
    }
    return { defs, bad };
  }
  function openSettings() {
    const draft = JSON.parse(JSON.stringify(S.cfg));
    draft.settings.add_defaults_text = defsToText(draft.settings.add_defaults);
    let browsing = null; // {index, mode}

    function render() {
      const st = draft.settings;
      const folderOpts = draft.sources.filter((s) => s.type === 'folder')
        .map((s) => `<option value="${esc(s.id)}"${st.ext_ref === s.id ? ' selected' : ''}>${esc(s.name)}</option>`).join('');
      let rows = '';
      draft.sources.forEach((s, i) => {
        const lines = s.type === 'folder' ? (s.paths && s.paths.length ? s.paths : (s.path ? [s.path] : [])) : [s.path];
        const pathBox = s.type === 'folder'
          ? `<textarea data-k="path" rows="${Math.max(1, lines.length)}" spellcheck="false" placeholder="PRM_N に当たる親フォルダ（例: E:\\PRM_N）。サーバーが 2 台に分かれているときは、1 行に 1 つずつ">${esc(lines.join('\n'))}</textarea>` +
            '<button data-act="browse" title="選んだフォルダに入れ替える">選ぶ</button><button data-act="browseadd" title="選んだフォルダを、場所としてもう 1 つ足す">足す</button>'
          : `<input type="text" data-k="path" value="${esc(s.path)}" spellcheck="false" placeholder="CSV ファイルの場所（{Season} と書くと Season 名に置き換わります）"><button data-act="browse">選ぶ</button>`;
        rows += `<tr data-i="${i}"><td><input type="checkbox" data-k="enabled"${s.enabled ? ' checked' : ''} title="照合と同期の対象にする"></td>` +
          `<td style="width:110px"><input type="text" data-k="name" value="${esc(s.name)}"></td>` +
          `<td>${s.type === 'csv' ? 'CSV' : 'フォルダ'}</td>` +
          `<td><div class="pathline">${pathBox}</div></td>` +
          `<td style="width:84px">${s.type === 'folder' ? `<input type="text" data-k="col" value="${esc(s.col === undefined ? s.name : s.col)}" spellcheck="false" title="同期のときに、この保存場所のどこに動画があるかを書く CSV の列の名前。空にすると書きません">` : ''}</td>` +
          `<td class="act"><button data-act="up"${i ? '' : ' disabled'}>上へ</button><button data-act="down"${i < draft.sources.length - 1 ? '' : ' disabled'}>下へ</button><button data-act="del">外す</button></td></tr>`;
      });
      const box = openModal(
        '<h2>保存場所と設定</h2>' +
        '<p class="muted">「対象」にチェックを付けた保存場所が、照合と同期の対象になります（はじめはすべて対象です）。フォルダは「親フォルダ / Season / Station / 動画」の階層の、親フォルダを指定してください。NAS のようにサーバーが 2 台に分かれている保存場所は、場所を 1 行に 1 つずつ書くと、1 回の走査で両方を探します。上にあるものほど、再生とコピー元の優先順が高くなります。</p>' +
        `<table class="grid"><tr><th>対象</th><th>名前</th><th>種類</th><th>場所</th><th>CSV の列</th><th></th></tr>${rows || '<tr><td colspan="6" class="muted">まだ登録されていません</td></tr>'}</table>` +
        '<div class="setrow"><button data-act="addfolder">フォルダを追加</button><button data-act="addcsv">CSV を追加</button></div>' +
        '<p class="hint">「CSV の列」は、同期のときに、動画がその保存場所のどこにあるかを書く CSV の列の名前です。HDD のような外付けのドライブではボリューム名（エクスプローラーでドライブ名の前に出る名前）、NAS のようなネットワークドライブではドライブ文字（Y や Z）を書き、動画がなければ NA と書きます。Season が複数の HDD に分かれているときは、HDD をつなぎ替えて同期するたびに、その HDD にある動画の行に名前が加わります（T02H01/T02H04 のように並びます）。列がなければ、CSV の右端に作ります。空にすると書きません。</p>' +
        '<h3>照合</h3>' +
        `<label class="setrow"><input type="checkbox" id="setIgnore"${st.ignore_ext ? ' checked' : ''}>拡張子を無視して照合する（AVI と MP4 を同じ動画とみなす）</label>` +
        `<label class="setrow"><input type="checkbox" id="setPrefix"${st.season_prefix ? ' checked' : ''}>Season 名は、先頭の英字 1 文字と数字 6 桁だけで照合する（N250102_P01 と N250102_P02 を、どちらも N250102 として扱う）</label>` +
        `<label class="setrow">対象とする拡張子<input type="text" id="setExts" value="${esc(st.exts.join(', '))}" style="width:200px"></label>` +
        '<h3>CSV</h3>' +
        `<label class="setrow">拡張子をそろえる基準にする保存場所<select id="setExtRef"><option value="auto">自動（上にある保存場所を優先）</option>${folderOpts}</select></label>` +
        `<label class="setrow">埋め込まれた撮影日時の解釈<select id="setTz"><option value="asis"${st.embedded_tz === 'asis' ? ' selected' : ''}>記録されたままの時刻を使う</option><option value="utc"${st.embedded_tz === 'utc' ? ' selected' : ''}>UTC とみなして PC の時刻帯に直す（MP4 のみ）</option></select></label>` +
        `<label class="setrow">「削除する」動画の移動先（退避先）: HDD のボリューム名<input type="text" id="setBkVol" value="${esc(st.backup_volume || '')}" style="width:150px" spellcheck="false">フォルダ名<input type="text" id="setBkDir" value="${esc(st.backup_folder || '')}" style="width:150px" spellcheck="false"></label>` +
        '<p class="hint">ボリューム名は、エクスプローラーでドライブ名の前に出る名前です。ドライブ文字が変わっても、同じ HDD に入ります。ボリューム名の代わりに、E:\\ のような場所も書けます。</p>' +
        `<label class="setrow">CSV にしかない動画を「残す」とした行に書く印<input type="text" id="setMarkText" value="${esc(st.mark_text || '')}" style="width:140px">書く列<input type="text" id="setMarkCols" value="${esc((st.mark_cols || []).join(', '))}" style="width:200px" spellcheck="false"></label>` +
        '<p class="hint">書く列は、左から順に CSV の見出しと照らし、最初に見つかった列を使います。空欄と NA は印に置き換え、ほかの文字が入っている行では後ろに足します。印を空にすると、付けません。</p>' +
        '<label class="setcol">CSV に足す行の既定値（1 行に 1 列、「列名=値」の形。ここにない列は空欄になります）' +
        `<textarea id="setAddDefs" rows="6" spellcheck="false">${esc(st.add_defaults_text)}</textarea></label>` +
        '<p class="hint">値に {Season} と書くと Season 名に、{Folder} と書くとその動画の Season フォルダの名前（CSV で同じ Station の行が使っている値。行がなければ動画が入っているフォルダの名前）に置き換わります。Season、Station、File、DateTime は自動で入るため、ここでは指定しません。CSV にない列名は無視されます。</p>' +
        '<h3>野帳（設置と回収の記録）</h3>' +
        `<label class="setrow">野帳の場所<input type="text" id="setNotes" value="${esc(st.notes_path || '')}" style="flex:1;min-width:260px" spellcheck="false" placeholder="野帳写し.xlsx か、それが入っているフォルダ"></label>` +
        `<label class="setrow">照らす Type<input type="text" id="setNotesType" value="${esc(st.notes_type || '')}" style="width:60px" spellcheck="false"><span class="muted">空欄なら、Season 名の先頭の英字（N240128 なら N）</span></label>` +
        '<p class="hint">「野帳と照合」で読む Excel のブック（.xlsx）です。Date、Time、Season、Station の列を使います。読むだけで、書き換えません。</p>' +
        '<h3>再生と操作</h3>' +
        `<label class="setrow"><input type="checkbox" id="setAutoplay"${st.autoplay ? ' checked' : ''}>動画を選んだら自動で再生する</label>` +
        `<label class="setrow"><input type="checkbox" id="setAutoNext"${st.auto_next ? ' checked' : ''}>判断を付けたら次の未判断の動画へ進む</label>` +
        `<label class="setrow">ffmpeg の場所（任意）<input type="text" id="setFfmpeg" value="${esc(st.ffmpeg)}" style="flex:1;min-width:220px" spellcheck="false"><span class="muted">${S.ffmpeg ? '見つかっています' : '見つかっていません（MJPEG の AVI と MP4 は ffmpeg なしで再生できます）'}</span></label>` +
        `<p class="hint">設定と作業状態の保存先: ${esc(S.dataDir)}</p>` +
        '<div class="mfoot"><button data-act="cancel">キャンセル</button><button class="primary" data-act="save">保存する</button></div>');
      box.onclick = onClick;
      box.oninput = onInput;
    }

    function collect() {
      const st = draft.settings;
      const g = (id) => document.getElementById(id);
      if (!g('setIgnore')) return;
      st.ignore_ext = g('setIgnore').checked;
      st.season_prefix = g('setPrefix').checked;
      st.exts = g('setExts').value.split(/[\s,;、]+/).filter(Boolean);
      st.ext_ref = g('setExtRef').value;
      st.embedded_tz = g('setTz').value;
      st.add_defaults_text = g('setAddDefs').value;
      st.mark_text = g('setMarkText').value.trim();
      st.mark_cols = g('setMarkCols').value.split(/[,;、]+/).map((x) => x.trim()).filter(Boolean);
      st.backup_volume = g('setBkVol').value.trim();
      st.backup_folder = g('setBkDir').value.trim();
      st.notes_path = g('setNotes').value.trim();
      st.notes_type = g('setNotesType').value.trim();
      st.autoplay = g('setAutoplay').checked;
      st.auto_next = g('setAutoNext').checked;
      st.ffmpeg = g('setFfmpeg').value;
    }
    function onInput(e) {
      const tr = e.target.closest('tr[data-i]');
      const k = e.target.dataset.k;
      if (!tr || !k) return;
      const s = draft.sources[Number(tr.dataset.i)];
      if (k === 'path' && s.type === 'folder') {
        // フォルダの場所は、1 行に 1 つ（NAS が 2 台に分かれているときは 2 行）
        s.paths = e.target.value.split('\n').map((x) => x.trim()).filter(Boolean);
        s.path = s.paths[0] || '';
        return;
      }
      s[k] = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    }
    async function onClick(e) {
      const b = e.target.closest('button');
      if (!b) return;
      const act = b.dataset.act;
      if (!act) return;
      if (browsing) { onBrowseClick(b); return; }
      const tr = b.closest('tr[data-i]');
      const i = tr ? Number(tr.dataset.i) : -1;
      collect();
      if (act === 'addfolder' || act === 'addcsv') {
        const isCsv = act === 'addcsv';
        const n = draft.sources.filter((s) => s.type === (isCsv ? 'csv' : 'folder')).length;
        const name = isCsv ? 'CSV' : (['HDD', 'NAS', 'NAS2', 'HDD2'][n] || 'フォルダ' + (n + 1));
        const src = { id: 's' + Math.random().toString(16).slice(2, 10), name, type: isCsv ? 'csv' : 'folder', path: '', enabled: true, readonly: false };
        if (!isCsv) src.col = name;      // 保存場所を書く CSV の列は、はじめは名前と同じ
        draft.sources.push(src);
        render();
      } else if (act === 'del') { draft.sources.splice(i, 1); render(); }
      else if (act === 'up' && i > 0) { draft.sources.splice(i - 1, 0, draft.sources.splice(i, 1)[0]); render(); }
      else if (act === 'down' && i < draft.sources.length - 1) { draft.sources.splice(i + 1, 0, draft.sources.splice(i, 1)[0]); render(); }
      else if (act === 'browse' || act === 'browseadd') {
        browsing = { index: i, mode: draft.sources[i].type === 'csv' ? 'csv' : 'folder', add: act === 'browseadd' };
        showBrowse(draft.sources[i].path || '');
      }
      else if (act === 'cancel') closeModal();
      else if (act === 'save') {
        const parsed = textToDefs(draft.settings.add_defaults_text);
        if (parsed.bad.length) {
          toast('既定値の行を「列名=値」の形にしてください: ' + parsed.bad[0], true);
          return;
        }
        draft.settings.add_defaults = parsed.defs;
        delete draft.settings.add_defaults_text;
        try {
          const r = await api('/api/config', draft);
          S.cfg = r.config; S.ffmpeg = r.ffmpeg;
          closeModal();
          toast('設定を保存しました');
          refreshSeasons();
          if (S.data) loadSeason(S.season);
          else showEmpty('Season を選んで「走査」を押してください。');
        } catch (err) { toast('保存できませんでした: ' + err.message, true); }
      }
    }

    async function showBrowse(path) {
      let r;
      try { r = await api(`/api/browse?mode=${browsing.mode}&path=${enc(path)}`); } catch (e) {
        try { r = await api(`/api/browse?mode=${browsing.mode}&path=`); } catch (e2) { toast(e2.message, true); browsing = null; render(); return; }
      }
      const isCsv = browsing.mode === 'csv';
      let list = '';
      if (r.parent !== null) list += `<button data-act="go" data-path="${esc(r.parent)}">上のフォルダへ</button>`;
      for (const d of r.dirs) list += `<button data-act="go" data-path="${esc(d.path)}">${esc(d.name)}</button>`;
      for (const f of r.files) list += `<button class="file" data-act="pick" data-path="${esc(f.path)}">${esc(f.name)}</button>`;
      const box = openModal(
        `<h2>${isCsv ? 'CSV ファイルを選ぶ' : 'フォルダを選ぶ'}</h2>` +
        `<div class="pathline"><input type="text" id="brPath" value="${esc(r.path)}" spellcheck="false" placeholder="場所を貼り付けて Enter でも移動できます"><button data-act="jump">移動</button></div>` +
        `<div class="blist">${list || '<div class="muted" style="padding:10px">ここには何もありません</div>'}</div>` +
        '<div class="mfoot"><button data-act="back">戻る</button>' +
        (isCsv ? '' : `<button class="primary" data-act="pick" data-path="${esc(r.path)}"${r.path ? '' : ' disabled'}>このフォルダを選ぶ</button>`) + '</div>');
      box.onclick = onClick;
      box.oninput = null;
      const inp = document.getElementById('brPath');
      inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); showBrowse(inp.value.trim()); } });
    }
    function onBrowseClick(b) {
      const act = b.dataset.act;
      if (act === 'go') showBrowse(b.dataset.path);
      else if (act === 'jump') showBrowse(document.getElementById('brPath').value.trim());
      else if (act === 'pick') {
        const src = draft.sources[browsing.index];
        if (src.type === 'folder') {
          // 「選ぶ」は入れ替え、「足す」は場所をもう 1 つ足す
          const cur = browsing.add ? (src.paths || (src.path ? [src.path] : [])) : [];
          src.paths = cur.filter((x) => x !== b.dataset.path).concat([b.dataset.path]);
          src.path = src.paths[0];
        } else src.path = b.dataset.path;
        browsing = null; render();
      }
      else if (act === 'back') { browsing = null; render(); }
    }

    render();
  }
  $('btnSettings').addEventListener('click', openSettings);

  // ------------------------------------------------------------ 集計
  function openSummary() {
    const d = S.data;
    if (!d) { toast('先に Season を走査してください'); return; }
    const info = d.info || {};
    const c = { ok: 0, okExt: 0, needs: 0, und: 0, k: 0, dd: 0, e: 0 };
    const sc = new Map(STATE_DEFS.map((s) => [s[0], 0]));
    for (const r of S.rows) {
      if (r.flags & NEEDS) { c.needs++; if (!r.dec) c.und++; } else { c.ok++; if (r.flags & F.EXTDIFF) c.okExt++; }
      if (r.dec === 'k') c.k++; else if (r.dec === 'd') c.dd++; else if (r.dec === 'e') c.e++;
      for (const s of STATE_DEFS) if (r.flags & s[0]) sc.set(s[0], sc.get(s[0]) + 1);
    }
    let h = `<h2>集計 ${esc(d.season)}</h2><p class="muted">走査 ${esc(d.scanned_at)}</p>`;
    h += '<h3>保存場所</h3><table class="grid"><tr><th>名前</th><th>場所</th><th class="n">動画（CSV は行）</th><th class="n">Station</th><th class="n">対象外のファイル</th></tr>';
    for (const s of d.sources) {
      const miss = (info.missing_season || []).includes(s.id);
      h += `<tr><td>${esc(s.name)}</td><td style="word-break:break-all">${esc(s.path)}${miss ? ' <span class="tag miss">Season フォルダなし</span>' : ''}</td>` +
        `<td class="n">${nf((info.files || {})[s.id])}</td><td class="n">${s.type === 'folder' ? nf((info.stations || {})[s.id]) : ''}</td>` +
        `<td class="n">${s.type === 'folder' ? nf((info.nontarget || {})[s.id]) : nf(d.csv ? d.csv.nontarget : 0)}</td></tr>`;
    }
    h += '</table>';
    h += '<h3>照合の結果</h3><table class="grid">' +
      `<tr><td>動画（照合キー）の総数</td><td class="n">${nf(S.rows.length)}</td></tr>` +
      `<tr><td>一致（判断不要）</td><td class="n">${nf(c.ok)}</td></tr>` +
      `<tr><td>　うち拡張子だけが違うもの</td><td class="n">${nf(c.okExt)}</td></tr>` +
      `<tr><td>判断が必要</td><td class="n">${nf(c.needs)}</td></tr>`;
    for (const s of STATE_DEFS) h += `<tr><td>　${s[1]}</td><td class="n">${nf(sc.get(s[0]))}</td></tr>`;
    h += '</table><p class="hint">1 本の動画が複数の状態に当てはまることがあります（欠けとサイズ違いなど）。</p>';
    h += '<h3>判断の状況</h3><table class="grid">' +
      `<tr><td>未判断（判断が必要なもののうち）</td><td class="n">${nf(c.und)}</td></tr>` +
      `<tr><td>残す</td><td class="n">${nf(c.k)}</td></tr><tr><td>削除する</td><td class="n">${nf(c.dd)}</td></tr>` +
      `<tr><td>例外として残す</td><td class="n">${nf(c.e)}</td></tr></table>`;
    if (d.csv) {
      h += '<h3>CSV</h3><table class="grid">' +
        `<tr><td>CSV 全体の行数</td><td class="n">${nf(d.csv.records)}</td></tr>` +
        `<tr><td>この Season の行数（照合の対象）</td><td class="n">${nf(d.csv.rows)}</td></tr>` +
        `<tr><td>Station か File が空欄の行（対象外）</td><td class="n">${nf(d.csv.blank)}</td></tr>` +
        `<tr><td>動画でない拡張子の行（対象外）</td><td class="n">${nf(d.csv.nontarget)}</td></tr>` +
        `<tr><td>DateTime 列</td><td class="n">${d.csv.has_dt ? 'あり' : 'なし'}</td></tr></table>`;
    }
    const ex = info.exceptions || [];
    if (ex.length) {
      const kind = { season: 'Season の直下にある動画', subdir: 'Station の中のフォルダにある動画', error: '読めなかったフォルダ' };
      h += `<h3>想定の階層にない動画（${nf(ex.length)} か所。照合の対象外）</h3><table class="grid"><tr><th>保存場所</th><th>種類</th><th>場所</th><th class="n">本数</th></tr>`;
      for (const x of ex.slice(0, 60)) {
        const s = d.sources.find((y) => y.id === x.src);
        h += `<tr><td>${esc(s ? s.name : '')}</td><td>${kind[x.kind] || ''}</td><td style="word-break:break-all">${esc(x.path)}${x.note ? ' ' + esc(x.note) : ''}</td><td class="n">${nf(x.count)}</td></tr>`;
      }
      h += '</table>';
    }
    if (d.gone) h += `<p class="hint">以前の走査にあって今回見つからなかった動画の判断が ${nf(d.gone)} 件、記録として残っています。</p>`;
    h += '<div class="mfoot"><button class="primary" data-close>閉じる</button></div>';
    openModal(h).querySelector('[data-close]').addEventListener('click', closeModal);
  }
  $('btnSummary').addEventListener('click', openSummary);

  // ------------------------------------------------------------ 野帳と照合
  // 野帳（どの Season に、どの Station へ、いつ行ったかの記録）の設置と回収の日時に、動画の日時を照らす。
  // 食い違う Station には、補正を提案する。選んだ提案は「日時の修正」として入り、CSV は同期のときに書き換える
  const NOTE_HOW = {
    asis: 'カメラの時計は合っています。DateTimeCorrected を DateTime と同じに戻します',
    epoch: 'カメラの時計が初期値から始まっています。その 0 時を、設置の日時に合わせます',
    first: '最初の動画を、設置の日時に合わせます（おおよそ。設置から最初の撮影までの時間だけ、早い値になります）',
    last: '時計が戻ったあとの区間です。最後の動画を、回収の日時に合わせます（おおよそ。最後の撮影から回収までの時間だけ、遅い値になります）',
  };
  const NOTE_STATUS = { ok: ['ok', '合っている'], check: ['bad', '確認が必要'], nonote: ['miss', '野帳で照らせない'] };
  // 一覧を、その Station のすべての動画にして、動画を選ぶ
  function gotoStation(name, id) {
    const i = S.data ? S.data.stations.indexOf(name) : -1;
    if (i < 0) return;
    S.filt = { mismatch: false, undecided: false, pair: null, states: 0, mask: null, station: i, q: '', cols: {} };
    $('fSearch').value = '';
    applyFilters();
    const v = S.view.findIndex((k) => S.rows[k].id === id);
    if (S.view.length) select(v >= 0 ? v : firstReal());
  }
  async function openNotes() {
    if (!S.data) { toast('先に Season を走査してください'); return; }
    if (blockedByScan()) return;
    await flushSaves();
    const season = S.season;
    // picked: 提案ごとのチェック。times: 利用者が書き換えた「正しい日時」。all: 合っている Station も出すか
    const ui = { res: null, err: '', open: true, all: false, editPath: false, picked: new Map(), times: new Map(), busy: false };
    const key = (p) => p.first_id + ':' + p.last_id;
    // 正しい日時を書き換えた提案は、その分だけ補正をずらす（読めない日時なら null）
    const shift = (p) => {
      const t = ui.times.get(key(p));
      if (t === undefined) return 0;
      const a = userDtMs(t), b = userDtMs(p.anchor_true);
      return isNaN(a) || isNaN(b) ? null : (a - b) / 1000;
    };
    async function load() {
      try { ui.res = await api('/api/notes?season=' + enc(season)); ui.err = ''; } catch (e) { ui.res = null; ui.err = e.message; }
      ui.picked = new Map(); ui.times = new Map();
      // 確かな提案（時計が合っている、初期値から始まっている）には、はじめからチェックを付ける。おおよその提案は、選んでもらう
      if (ui.res) for (const st of ui.res.stations) for (const p of st.proposals) if (p.n_change) ui.picked.set(key(p), !!p.sure);
    }
    function chosen() {
      const out = [];
      if (!ui.res) return out;
      for (const st of ui.res.stations) {
        for (const p of st.proposals) {
          const d = shift(p);
          if (p.n_change && ui.picked.get(key(p)) && d !== null) out.push({ first_id: p.first_id, last_id: p.last_id, offset: p.offset + d, n: p.n });
        }
      }
      return out;
    }
    function proposalHtml(p) {
      const span = `${esc(p.first_stem)}` + (p.n > 1 ? ` から ${esc(p.last_stem)}` : '') + `（${nf(p.n)} 本）`;
      if (!p.n_change) {
        return `<div class="nprop still">${span}: ` + (p.how === 'asis' ? 'カメラの時計は合っています。変えません。'
          : `野帳から決めた補正（${esc(p.offset_text)}）が、すでに入っています。`) + '</div>';
      }
      const k = key(p), d = shift(p);
      const after = d === null ? '「2026/12/12 13:56」の形で入れてください'
        : `補正 <b>${esc(offsetText(p.offset + d))}</b>　補正後は ${esc(fmtUserDt(userDtMs(p.from) + d * 1000))} から ${esc(fmtUserDt(userDtMs(p.to) + d * 1000))}`;
      const edit = p.how === 'asis' ? ''
        : `<span class="nanchor">${esc(p.anchor_base)} を <input type="text" data-time="${k}" value="${esc(ui.times.has(k) ? ui.times.get(k) : p.anchor_true)}" spellcheck="false" autocomplete="off" title="野帳の日時から決めた、正しい日時です。書き換えると、その日時に合わせます"> に合わせる</span>`;
      return `<div class="nprop${p.sure ? '' : ' rough'}"><label><input type="checkbox" data-pick="${k}"${ui.picked.get(k) ? ' checked' : ''}>${span}</label>` +
        `<div class="nwhat">${NOTE_HOW[p.how]}。${p.n_change < p.n ? `値が変わるのは ${nf(p.n_change)} 本です。` : ''}</div>` +
        `<div class="nwhat">${edit}<span class="nafter${d === null ? ' bad' : ''}" data-after="${k}">${after}</span></div>` +
        (p.warn ? `<div class="nwhat bad">${esc(p.warn)}</div>` : '') + '</div>';
    }
    function stationHtml(st) {
      const tag = NOTE_STATUS[st.status];
      const when = (v, sd) => (v ? esc(v.text) + (sd ? `<small>SD ${esc(sd)}</small>` : '') : '<span class="muted">記録なし</span>');
      // 動画の日時は、いまの DateTimeCorrected（これから入る値を含む）。カメラの日時と違うときは、それも出す
      const video = (v) => (v ? `${esc(v.text)}<small>${esc(v.stem)}${v.base && v.base !== v.text ? '　カメラ ' + esc(v.base) : ''}</small>` : '<span class="muted">値なし</span>');
      let h = `<tbody class="nst"><tr><td><button class="link" data-goto="${esc(st.station)}" data-id="${st.first_id}" title="一覧を、この Station の動画にします">${esc(st.station)}</button></td>` +
        `<td>${when(st.install, st.install && st.install.isd)}</td><td>${video(st.first)}</td>` +
        `<td>${when(st.retrieval, st.retrieval && st.retrieval.rsd)}</td><td>${video(st.last)}</td><td class="n">${nf(st.n)}</td>` +
        `<td><span class="tag ${tag[0]}">${tag[1]}</span>${st.n_fix ? `<span class="tag fixed" title="日時の修正を入れてある動画（同期で CSV に書きます）">修正 ${nf(st.n_fix)} 本</span>` : ''}</td></tr>`;
      if (st.issues.length || st.proposals.length) {
        h += '<tr class="nsub"><td></td><td colspan="6">' + (st.issues.length ? `<div class="nissue${st.status === 'check' ? '' : ' note'}">${st.issues.map(esc).join('。')}。</div>` : '') +
          st.proposals.map(proposalHtml).join('') + '</td></tr>';
      }
      return h + '</tbody>';
    }
    function footHtml() {
      const c = chosen(), n = c.reduce((a, x) => a + x.n, 0);
      return `<button data-close>閉じる</button><button class="primary" id="ntApply"${c.length && !ui.busy ? '' : ' disabled'}>` +
        (c.length ? `選んだ ${nf(c.length)} 件の提案を入れる（${nf(n)} 本）` : '提案を入れる') + '</button>';
    }
    function pathHtml(path) {
      return `<div class="pathline"><input type="text" id="ntPath" value="${esc(path)}" spellcheck="false" placeholder="野帳写し.xlsx か、それが入っているフォルダ"><button id="ntPathSave">保存して照らし直す</button></div>`;
    }
    function render() {
      if (!ui.open) return;
      const r = ui.res;
      let h = `<h2>野帳と照合 ${esc(S.data.season)}</h2>`;
      if (!r) {
        h += `<div class="errbox">${esc(ui.err)}</div><p class="hint">野帳（Excel のブック）の場所は、ここで変えられます。</p>` + pathHtml(S.cfg.settings.notes_path || '') +
          '<div class="mfoot"><button class="primary" data-close>閉じる</button></div>';
      } else {
        const c = r.count, shown = r.stations.filter((st) => ui.all || st.status !== 'ok' || st.issues.length);
        h += `<p class="muted">野帳: ${esc(r.path)}（${esc(r.sheet)}、訪問 ${nf(r.info.visits)} 行、更新 ${esc(r.mtime)}）　<button class="link" id="ntPathEdit">場所を変える</button></p>` +
          (ui.editPath ? pathHtml(S.cfg.settings.notes_path || r.path) : '') +
          `<p>野帳の Season ${esc(r.season)}${r.type ? `（Type ${esc(r.type)}）` : ''}の訪問を回収、同じ Station のその前の最後の訪問を設置として、動画の日時（DateTimeCorrected）と照らしました。` +
          `野帳の時刻との差が ${nf(r.tolerance)} 分より小さければ、合っているとします。いまの値が野帳と食い違わない Station には、提案しません。</p>` +
          `<div class="ntsum"><span class="tag ok">合っている ${nf(c.ok)}</span><span class="tag bad">確認が必要 ${nf(c.check)}</span>` +
          `<span class="tag miss">野帳で照らせない ${nf(c.nonote)}</span><span class="muted">（Station の数）</span>` +
          `<label><input type="checkbox" id="ntAll"${ui.all ? ' checked' : ''}>合っている Station も出す</label></div>`;
        if (r.n_absent) {
          h += `<p class="hint">野帳にはこの Season の訪問があるのに、動画も CSV の行もない Station が ${nf(r.n_absent)} 個あります: ${esc(r.absent.join('、'))}${r.n_absent > r.absent.length ? ' ほか' : ''}</p>`;
        }
        h += shown.length ? '<table class="grid ntable"><thead><tr><th>Station</th><th>設置（野帳）</th><th>最初の動画</th><th>回収（野帳）</th><th>最後の動画</th><th class="n">本数</th><th>結果</th></tr></thead>' +
          shown.map(stationHtml).join('') + '</table>'
          : '<div class="result">食い違う Station はありません。</div>';
        h += '<p class="hint">提案を入れると、値が一覧に青い字で出ます。CSV は「書き出しと実行」の同期のときに書き換えます（DateTime は変えません）。入れたあとは、一覧の上の「元に戻す」で戻せます。' +
          'Station の名前を押すと、一覧をその Station の動画にして、1 本ずつ確かめられます。</p>' +
          `<div class="mfoot" id="ntFoot">${footHtml()}</div>`;
      }
      const box = openModal(h, false, () => { ui.open = false; });
      box.classList.add('wide');
      box.onclick = onClick;
      box.onchange = onChange;
      box.oninput = onInput;
    }
    function syncFoot() { const f = document.getElementById('ntFoot'); if (f) f.innerHTML = footHtml(); }
    function onInput(e) {
      const k = e.target.dataset.time;
      if (!k) return;
      ui.times.set(k, e.target.value);
      // 補正後の値の表示だけを書き換える（入力欄を作り直すと、入力が途切れるため）
      let p = null;
      for (const st of ui.res.stations) for (const q of st.proposals) if (key(q) === k) p = q;
      const el = document.querySelector(`[data-after="${k}"]`);
      if (p && el) {
        const d = shift(p);
        el.classList.toggle('bad', d === null);
        el.innerHTML = d === null ? '「2026/12/12 13:56」の形で入れてください'
          : `補正 <b>${esc(offsetText(p.offset + d))}</b>　補正後は ${esc(fmtUserDt(userDtMs(p.from) + d * 1000))} から ${esc(fmtUserDt(userDtMs(p.to) + d * 1000))}`;
      }
      syncFoot();
    }
    function onChange(e) {
      if (e.target.id === 'ntAll') { ui.all = e.target.checked; render(); return; }
      const k = e.target.dataset.pick;
      if (k) { ui.picked.set(k, e.target.checked); syncFoot(); }
    }
    async function savePath() {
      const cfg = JSON.parse(JSON.stringify(S.cfg));
      cfg.settings.notes_path = document.getElementById('ntPath').value.trim();
      try { S.cfg = (await api('/api/config', cfg)).config; } catch (e) { toast('設定を保存できませんでした: ' + e.message, true); return; }
      ui.editPath = false;
      await load();
      render();
    }
    async function onClick(e) {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.close !== undefined) { closeModal(); return; }
      if (b.id === 'ntPathEdit') { ui.editPath = !ui.editPath; render(); return; }
      if (b.id === 'ntPathSave') { savePath(); return; }
      if (b.dataset.goto) { const name = b.dataset.goto, id = Number(b.dataset.id); closeModal(); gotoStation(name, id); return; }
      if (b.id === 'ntApply') {
        const picks = chosen();
        if (!picks.length || ui.busy) return;
        ui.busy = true; b.disabled = true;
        try {
          const r = await api('/api/notes', { season, picks: picks.map((x) => ({ first_id: x.first_id, last_id: x.last_id, offset: x.offset })) });
          if (S.season === season && S.data) {
            applyDtcValues(r);
            if (r.undo.length) { S.undo = { kind: 'dtfix', pairs: r.undo }; $('btnUndo').disabled = false; }
            refreshDetailOnly();
          }
          toast(`${nf(r.stations)} Station の ${nf(r.n)} 本に、日時の修正を入れました。CSV は同期のときに書き換えます`, false, 5000);
          await load();        // 入れたあとの値で、照らし直す
        } catch (err) { toast('提案を入れられませんでした: ' + err.message, true); }
        ui.busy = false;
        render();
      }
    }
    const first = openModal(`<h2>野帳と照合 ${esc(S.data.season)}</h2><p class="hint">野帳を読んで、動画の日時と照らしています。</p>`, false, () => { ui.open = false; });
    first.classList.add('wide');
    await load();
    render();
  }
  $('btnNotes').addEventListener('click', openNotes);

  // ------------------------------------------------------------ 書き出し
  function resultHtml(title, path, extra) {
    return `<div class="result"><b>${esc(title)}</b>${extra || ''}<div class="path">${esc(path)}</div>` +
      `<button class="link" data-openpath="${esc(path)}">保存先のフォルダを開く</button></div>`;
  }
  // 書き出しの窓: 同期（動画のコピーと移動、CSV の更新）
  function syncHtml(c) {
    const sm = c.summary, cv = c.csv;
    const sum = (o) => Object.values(o).reduce((a, v) => [a[0] + v[0], a[1] + v[1]], [0, 0]);
    const list = (o, word) => Object.entries(o).map(([name, v]) => `${esc(name)} ${word} ${nf(v[0])} 本（${fmtSize(v[1])}）`).join('、');
    const nCopy = sum(sm.copy), nMove = sum(sm.move);
    let h = '<p>判断どおりに、動画と CSV をそろえます。「残す」と判断した動画は、ない保存場所へコピーします。' +
      '「削除する」と判断した動画は、退避先へ Season からの階層を保ったまま移し、元のフォルダからは消します。' +
      'CSV には、現存する動画の行を足し、「削除する」と判断した動画の行の DeleteFlag を TRUE にします（行は消しません）。' +
      'どの保存場所にも動画がない行（CSV にしかない行）も、「削除する」と判断したものは DeleteFlag を TRUE にし、ほかの判断のものはそのまま残します。拡張子の違いは、そのままにします。</p>';
    for (const b of c.blocks) h += `<div class="warnbox">${esc(b)}</div>`;
    if (cv) {
      const nAdd = cv.add_keep + cv.add_delete;
      const parts = [`行を足す ${nf(nAdd)} 本（残す ${nf(cv.add_keep)}、削除する ${nf(cv.add_delete)}）`];
      if (cv.has_delflag) parts.push(`DeleteFlag を TRUE にする ${nf(cv.flag)} 本（${nf(cv.flag_rows)} 行）` + (cv.flag_lost ? `（うち ${nf(cv.flag_lost)} 本は、CSV にしかない行）` : ''));
      if (cv.mark_col) parts.push(`${esc(cv.mark_col)} 列に「${esc(cv.mark_text)}」と書く ${nf(cv.mark)} 本`);
      const fx = cv.dtfix && (cv.dtfix.items || cv.dtfix.new) ? cv.dtfix : null;
      if (fx && fx.items) parts.push(`日時の修正で DateTimeCorrected を書き換える ${nf(fx.items)} 本（${nf(fx.rows)} 行）`);
      const nCsv = nAdd + (cv.has_delflag ? cv.flag : 0) + (cv.mark_col ? cv.mark : 0) + (fx ? fx.items : 0);
      const pl = placeCols(c);
      h += `<label class="setrow"><input type="checkbox" id="syCsv"${nCsv || cv.add_undecided || pl.length ? ' checked' : ' disabled'}>CSV を更新する<b id="syCsvN">${parts.join('、')}</b></label>`;
      if (cv.add_undecided) h += `<label class="setrow sub"><input type="checkbox" id="syUndecided">まだ判断していない動画の行も足す<b>${nf(cv.add_undecided)} 本</b></label>`;
      if (cv.dtc && cv.dtc.has) h += dtcHtml(cv.dtc);
      if (fx) {
        h += `<label class="setrow sub"><input type="checkbox" id="syDtfix" checked>日時の修正を DateTimeCorrected に書く<b>${dtfixText(fx)}</b></label>` +
          '<p class="hint sub">「日時の修正」と「野帳と照合」で入れた補正です。すでにある行は、DateTimeCorrected を「その行の DateTime ＋ 補正」に書き換えます（DateTime と、ほかの列は変えません）。' +
          (fx.by.length ? '内訳: ' + fx.by.map((x) => `${esc(x[0])} の ${esc(x[1])} が ${nf(x[2])} 本`).join('、') + (fx.by_more ? `、ほか ${nf(fx.by_more)} 件` : '') + '。' : '') +
          'チェックを外すと、今回は書かずに残します。</p>';
      }
      if (c.places && c.places.cols.length) {
        h += `<label class="setrow sub"><input type="checkbox" id="syPlaces"${pl.length ? ' checked' : ' disabled'}>動画がある保存場所を書く<b id="syPlacesN">${pl.length ? placeText(pl) : '書ける列がありません'}</b></label>`;
        h += `<p class="hint">動画の操作が済んだあとに走査をやり直し、この Season の行（${nf(c.places.rows)} 行）に、実際にある場所を書きます。その保存場所に動画がない行は ${esc(c.places.absent)} です` +
          '（いまつないでいない HDD の名前がすでに入っている行では、その名前は残します）' +
          (pl.some((x) => !x.exists) ? `。${pl.filter((x) => !x.exists).map((x) => esc(x.col)).join('、')} 列はまだないので、CSV の右端に作ります（ほかの Season の行は空欄になります）` : '') + '。</p>';
        for (const x of c.places.cols) if (x.note) h += `<div class="warnbox">${esc(x.col)} 列（${esc(x.name)}）: ${esc(x.note)}</div>`;
      }
      if (cv.flag_lost) h += `<p class="hint">「削除する」と判断した ${nf(cv.flag_lost)} 本は、どの保存場所にも動画がない行（CSV にしかない行）です。動かす動画はなく、DeleteFlag だけを TRUE にします（削除した動画の記録になり、「削除済み」に移ります）。</p>`;
      if (cv.lost) h += `<p class="hint">ほかに、どの保存場所にも動画がない行の動画が ${nf(cv.lost)} 本あります（「削除する」のほかの判断か、未判断）。行はそのまま残し、DeleteFlag は変えません。</p>`;
      if (!cv.has_delflag) h += '<p class="hint">この CSV には DeleteFlag 列がないので、TRUE にはできません。</p>';
      if (!cv.exists) h += '<div class="warnbox">CSV が見つかりません。</div>';
    }
    h += `<label class="setrow"><input type="checkbox" id="syCopy"${nCopy[0] ? ' checked' : ' disabled'}>「残す」動画をコピーする<b id="syCopyN">${nCopy[0] ? list(sm.copy, 'へ') : '0 本'}</b></label>`;
    for (const [name, v] of Object.entries(sm.new_station || {})) {
      h += `<div class="warnbox">${esc(name)} に Station のフォルダがない動画が ${nf(v[0])} 本（${nf(v[1])} Station）あります。フォルダを新しく作ってコピーします。` +
        `Season が複数の HDD に分かれているときは、いまつないでいない HDD にある Station かもしれません。その場合は、上の「コピーする」のチェックを外してください。</div>`;
    }
    h += `<label class="setrow"><input type="checkbox" id="syMove"${nMove[0] && !c.backup_error ? ' checked' : ' disabled'}>「削除する」動画などを退避先へ移す<b id="syMoveN">${nMove[0] ? list(sm.move, 'から') : '0 本'}</b></label>`;
    h += `<p class="hint">退避先: ${c.backup ? esc(c.backup) : `ボリューム名「${esc(c.backup_volume)}」の HDD の ${esc(c.backup_folder)} フォルダ`}` +
      '（「保存場所と設定」で変えられます）。正としなかったファイル（サイズ違い、場所内の重複）も、ここへ移します。</p>';
    if (c.backup_error) h += `<div class="warnbox">${esc(c.backup_error)}</div>`;
    if (c.offline.length) h += `<div class="warnbox">保存場所に接続できません: ${esc(c.offline.join('、'))}</div>`;
    for (const x of c.space) {
      if (!x.ok) h += `<div class="warnbox">空き容量が足りません: ${esc(x.where)}（必要 ${fmtSize(x.need)}、空き ${fmtSize(x.free)}）</div>`;
    }
    const skips = Object.entries(sm.skip);
    if (skips.length) {
      h += '<div class="warnbox">次の動画は、同期では扱いません（一覧は「計画を書き出す」で確かめられます）。<ul>' +
        skips.map(([why, n]) => `<li>${esc(why)}: ${nf(n)} 本</li>`).join('') + '</ul></div>';
    }
    if (sm.undecided) h += `<p class="hint">まだ判断していない不一致が ${nf(sm.undecided)} 本あります。判断した分だけを実行します。</p>`;
    const blocked = c.blocks.length || c.offline.length || c.space.some((x) => !x.ok);
    h += `<div class="setrow"><button class="primary" data-ex="sync"${blocked ? ' disabled' : ''}>同期を実行する</button>` +
      `<button data-ex="plan"${c.blocks.length ? ' disabled' : ''}>計画を書き出す（確認用）</button></div>`;
    return h;
  }
  // 同期の窓: 日時の修正で書く本数
  function dtfixText(fx) {
    return [fx.items ? `すでにある行 ${nf(fx.items)} 本（${nf(fx.rows)} 行、${nf(fx.stations)} Station）` : '',
      fx.new ? `これから行を足す動画 ${nf(fx.new)} 本` : ''].filter(Boolean).join('、');
  }
  // 足す行の DateTimeCorrected の入れ方（3 通り）と、その説明
  const DTC_LABEL = { same: '動画の日時のまま入れる', prev: '一つ前の動画の補正を適用する', na: 'あとで入力する（NA を入れる）' };
  // 同期の窓: 足す行の DateTimeCorrected が、Station ごとの入れ方でどうなるか
  function dtcSummaryText(dt) {
    const p = [];
    if (dt.same) p.push(`動画の日時のまま ${nf(dt.same)} 本`);
    if (dt.prev) {
      p.push(`一つ前の動画の補正 ${nf(dt.prev)} 本（補正あり ${nf(dt.shift)}、補正なし ${nf(dt.zero)}` +
        (dt.none ? `、補正の分かる動画がなく NA ${nf(dt.none)}` : '') + '）');
    }
    if (dt.na) p.push(`あとで入力（NA）${nf(dt.na)} 本`);
    if (dt.fix) p.push(`日時の修正の補正を足す ${nf(dt.fix)} 本`);
    return p.join('、');
  }
  function dtcHtml(dt) {
    let h = '足す行の DateTimeCorrected は、Station ごとに選んだ入れ方で入れます（一覧で動画を選び、右側の「日時の補正」で選びます）。';
    if (dt.n) {
      h += `<br>判断済みの ${nf(dt.n)} 本: <b>${dtcSummaryText(dt)}</b>。`;
      if (dt.unset) h += `<br>入れ方を選んでいない ${nf(dt.unset_stations)} Station の ${nf(dt.unset)} 本には、既定の「${DTC_LABEL[dt.default]}」を使っています。`;
      if (dt.by.length) {
        h += '<br>補正ありの内訳: ' + dt.by.map((x) => `${esc(x[0])} ${esc(x[1])} が ${nf(x[2])} 本`).join('、') +
          (dt.by_more ? `、ほか ${nf(dt.by_more)} 件` : '') + '。';
      }
    }
    return `<p class="hint sub" id="syDtcHint">${h}</p>`;
  }
  // 選んでいない Station に使う既定の入れ方を、設定に保存する
  async function setDtcMode(value) {
    const cfg = JSON.parse(JSON.stringify(S.cfg));
    cfg.settings.dtc_mode = value;
    try {
      const r = await api('/api/config', cfg);
      S.cfg = r.config;
    } catch (e) { toast('設定を保存できませんでした: ' + e.message, true); return false; }
    return true;
  }
  function dtcResultHtml(x, n) {
    if (!x || !n) return '';
    const p = [];
    if (x.same) p.push(`動画の日時のまま ${nf(x.same)} 行`);
    if (x.zero) p.push(`一つ前の動画の補正がなく DateTime と同じ ${nf(x.zero)} 行`);
    if (x.shift) p.push(`一つ前の動画の補正を足した ${nf(x.shift)} 行`);
    if (x.typed) p.push(`行ごとに入力した値 ${nf(x.typed)} 行`);
    const na = x.na + x.none + x.nodt;
    if (na) {
      p.push(`NA ${nf(na)} 行` + (x.none || x.nodt ? '（' + [x.none ? `同じ Station に補正の分かる動画がない ${nf(x.none)} 行` : '',
        x.nodt ? `DateTime が日時でない ${nf(x.nodt)} 行` : ''].filter(Boolean).join('、') + '）' : ''));
    }
    if (x.fix) p.push(`日時の修正の補正を足した ${nf(x.fix)} 行`);
    return `<div>足した行の DateTimeCorrected: ${p.join('、')}</div>`;
  }
  // 同期で書く、保存場所の列（書けるものだけ）
  function placeCols(c) {
    return c.places ? c.places.cols.filter((x) => !x.note) : [];
  }
  function placeText(pl) {
    return pl.map((x) => `${esc(x.col)} 列に「${esc(x.labels.join('」「'))}」`).join('、');
  }
  function syncConfirmHtml(c, o) {
    const sm = c.summary, cv = c.csv;
    const tot = (x) => Object.values(x).reduce((a, v) => a + v[0], 0);
    const lines = [];
    if (o.csv && cv) {
      const nAdd = cv.add_keep + cv.add_delete + (o.undecided_rows ? cv.add_undecided : 0);
      lines.push(`CSV（${esc(cv.path)}）: ${nf(nAdd)} 行を足し、${nf(cv.has_delflag ? cv.flag_rows : 0)} 行の DeleteFlag を TRUE にします` +
        (cv.has_delflag && cv.flag_lost ? `（うち ${nf(cv.flag_lost)} 本は、どの保存場所にも動画がない行）` : '') + '。書き込む前に控えを作ります。');
      if (o.dtfix && cv.dtfix && (cv.dtfix.items || cv.dtfix.new)) {
        lines.push(`日時の修正: ${dtfixText(cv.dtfix)}の DateTimeCorrected を、DateTime に補正を足した値にします` +
          (cv.dtfix.items ? `（${nf(cv.dtfix.rows)} 行を書き換えます。書き換えた行の一覧を残します）。` : '。'));
      }
      if (nAdd && cv.dtc && cv.dtc.has && cv.dtc.n) {
        lines.push(`足す行の DateTimeCorrected（Station ごとの入れ方）: ${dtcSummaryText(cv.dtc)}。`);
      }
      const pl = placeCols(c);
      if (o.places && pl.length) {
        const fresh = pl.filter((x) => !x.exists).map((x) => esc(x.col));
        lines.push(`CSV の ${placeText(pl)}と書きます（動画がない行は ${esc(c.places.absent)}）。` +
          (fresh.length ? `${fresh.join('、')} 列を CSV の右端に作るので、CSV のすべての行に列が増えます。` : ''));
      }
    }
    if (o.copy) lines.push(`動画 ${nf(tot(sm.copy))} 本をコピーします（すでにあるファイルには上書きしません）。`);
    if (o.move) lines.push(`動画 ${nf(tot(sm.move))} 本を、退避先（${esc(c.backup)}）へ移し、元のフォルダから消します。`);
    if (o.move && !o.csv && cv && (cv.flag || cv.add_delete)) {
      lines.push('CSV を更新しないので、「削除する」動画のうち、CSV にまだ削除の記録（DeleteFlag が TRUE の行）がないものは移しません。');
    }
    return '次のことを行います。よろしいですか。<ul>' + lines.map((l) => `<li>${l}</li>`).join('') + '</ul>';
  }
  function syncResultHtml(r) {
    let x = `<div>動画: コピー ${nf(r.copied)} 本、退避先へ移動 ${nf(r.moved)} 本` +
      (r.already ? `、すでにコピー先にあった ${nf(r.already)} 本` : '') + `（予定 ${nf(r.planned)} 本、${fmtSize(r.bytes)}）</div>`;
    const cr = r.csv;
    if (cr) {
      x += `<div>CSV: ${nf(cr.added)} 行を足し（うち DeleteFlag が TRUE のもの ${nf(cr.added_true)} 行）、` +
        `${nf(cr.flagged)} 行の DeleteFlag を TRUE にしました` + (cr.flag_lost ? `（うち ${nf(cr.flag_lost)} 本は、どの保存場所にも動画がない行）` : '') +
        (cr.marked ? `。印を付けた行 ${nf(cr.marked)} 行` : '') + '</div>';
      x += dtcResultHtml(cr.dtc, cr.added);
      if (cr.dtc_fix_items) {
        x += `<div>日時の修正: ${nf(cr.dtc_fix_items)} 本（${nf(cr.dtc_fixed)} 行）の DateTimeCorrected を書き換えました。</div>`;
        if (!cr.refresh_error && cr.dtc_fix_verified !== cr.dtc_fix_items) {
          x += `<div class="warnbox">CSV を読み直したところ、日時の修正どおりになっていない動画がありました（確かめられたのは ${nf(cr.dtc_fix_verified || 0)} / ${nf(cr.dtc_fix_items)} 本）。CSV を確かめてください。</div>`;
        }
      }
      if ((cr.added || cr.flagged || cr.marked) && !cr.refresh_error) {
        const okAll = cr.verified === cr.added && (cr.flag_verified === undefined || cr.flag_verified === cr.flag_items);
        x += okAll ? '<div>CSV を読み直して、足した行と DeleteFlag が読めることを確かめました。</div>'
          : `<div class="warnbox">CSV を読み直したところ、確かめられない行がありました（足した行 ${nf(cr.verified)} / ${nf(cr.added)}）。CSV を確かめてください。</div>`;
      }
    }
    const pr = r.places;
    if (pr && !pr.error) {
      const vals = (col) => Object.entries(pr.values[col] || {}).map(([v, n]) => `${v === pr.absent ? 'なし' : esc(v)} ${nf(n)} 本`).join('、');
      if (pr.rewritten) {
        x += `<div>保存場所の列: ${pr.columns.map((col) => `${esc(col)}（${vals(col)}）`).join('、')}。${nf(pr.records)} 行に書きました` +
          (pr.new_columns.length ? `（${pr.new_columns.map(esc).join('、')} 列を CSV の右端に作りました）` : '') +
          (pr.replaced ? `。すでに入っていた値を書き換えたところが ${nf(pr.replaced)} か所あります` : '') + '</div>';
      } else if (pr.columns.length) {
        x += `<div>保存場所の列: ${pr.columns.map(esc).join('、')} は、すでにいまの所在のとおりなので、書き換えていません。</div>`;
      }
    }
    if (r.remaining) {
      x += r.remaining.ops || r.remaining.skips
        ? `<div>走査をやり直しました。まだ残っている操作: ${nf(r.remaining.ops)} 件、同期では扱わない動画: ${nf(r.remaining.skips)} 件</div>`
        : '<div>走査をやり直して、判断した動画がそろったことを確かめました。</div>';
    }
    let h = `<div class="result"><b>${r.cancelled ? '同期を中止しました（済んだ分はそのまま残っています）' : '同期が終わりました'}</b>${x}</div>`;
    if (r.failed || r.skipped || r.partial) {
      h += `<div class="warnbox">行わなかった操作 ${nf(r.skipped)} 件、失敗 ${nf(r.failed)} 件、退避先へ写したが元を消せなかったもの ${nf(r.partial)} 件。` +
        'くわしくは同期の記録を見てください。<ul>' +
        r.problems.slice(0, 8).map((p) => `<li>${esc(p.station)} / ${esc(p.file)}（${esc(p.where)}）: ${esc(p.note)}</li>`).join('') +
        (r.problems.length > 8 ? '<li>ほか</li>' : '') + '</ul></div>';
    }
    if (cr && cr.changed) h += `<div class="warnbox">${nf(cr.changed)} 本は、走査のときと同じファイルが見つからなかったため、CSV に行を足していません。</div>`;
    if (cr && cr.unreadable) h += `<div class="warnbox">${nf(cr.unreadable)} 本は、動画を読めず撮影日時を確かめられなかったため、CSV に行を足していません。</div>`;
    if (cr && cr.no_delflag) h += `<div class="warnbox">CSV に DeleteFlag 列がないため、${nf(cr.no_delflag)} 本は TRUE にできませんでした。</div>`;
    if (cr && cr.refresh_error) h += `<div class="warnbox">CSV の読み直しに失敗しました（${esc(cr.refresh_error)}）。「走査」をやり直してください。</div>`;
    if (r.rescan_error) h += `<div class="warnbox">走査のやり直しに失敗しました（${esc(r.rescan_error)}）。「走査」をやり直してください。</div>`;
    if (pr && pr.error) h += `<div class="warnbox">保存場所の列を書けませんでした: ${esc(pr.error)}</div>`;
    if (pr && !pr.error) {
      for (const k of pr.skipped) h += `<div class="warnbox">${esc(k.col)} 列（${esc(k.name)}）: ${esc(k.note)}</div>`;
      if (pr.refresh_error) h += `<div class="warnbox">CSV の読み直しに失敗しました（${esc(pr.refresh_error)}）。「走査」をやり直してください。</div>`;
    }
    if (r.report) h += resultHtml('同期の記録（動画ごとの操作と結果）', r.report);
    if (r.backup && r.moved) h += resultHtml('退避先', r.backup);
    if (cr && cr.backup) h += resultHtml('書き込む前の CSV の控え', cr.backup);
    if (pr && pr.backup && !(cr && cr.backup === pr.backup)) h += resultHtml('保存場所の列を書く前の CSV の控え', pr.backup);
    if (pr && pr.record_changes) h += resultHtml('保存場所の列で、すでに入っていた値を書き換えた行の記録', pr.record_changes);
    if (cr && cr.record) h += resultHtml('CSV に足した行の記録', cr.record);
    if (cr && cr.record_changes) h += resultHtml('CSV で書き換えた行の記録', cr.record_changes);
    return h;
  }
  function dtSrcHint(src) {
    return src === 'mtime'
      ? '動画に撮影日時が埋め込まれていないカメラ向けの設定です。動画を 1 本ずつ開かないので、同期が速くなります。'
      : '動画を 1 本ずつ開いて読むので、本数が多いと時間がかかります。撮影日時を埋め込むカメラの動画があるときに選びます。';
  }
  // 書き出しの窓: 追加する行の DateTime の取得元と、その根拠
  function dtSourceHtml(counts) {
    const src = counts.dt_source || 'embedded';
    const p = counts.dt_profile;
    let h = '<label class="setrow">追加する行の DateTime<select id="exDtSrc">' +
      `<option value="mtime"${src === 'mtime' ? ' selected' : ''}>ファイルの更新日時（動画を開かない）</option>` +
      `<option value="embedded_mtime"${src === 'embedded_mtime' ? ' selected' : ''}>動画を開いて、埋め込まれた撮影日時を読む。なければファイルの更新日時</option>` +
      `<option value="embedded"${src === 'embedded' ? ' selected' : ''}>動画を開いて、埋め込まれた撮影日時を読む。なければ NA</option>` +
      '</select></label>';
    h += `<p class="hint" id="exDtSrcHint">${dtSrcHint(src)}</p>`;
    h += '<p class="hint">書式は CSV の既存の行に合わせます。' +
      (p && p.minute_only ? 'この Season の既存の DateTime は分単位（秒が 00）なので、追加する値も秒を 00 に切り捨てます。' : '') + '</p>';
    if (p && p.mtime && p.mtime.n) {
      const m = p.mtime;
      const pct = (100 * m.match / m.n).toFixed(m.match === m.n ? 0 : 1);
      h += `<p class="hint">ファイルの更新日時と既存の DateTime の比較（CSV に行がある ${nf(m.n)} 本）: ` +
        `一致 ${nf(m.match)} 本（${pct}%）、2 分以内の差 ${nf(m.near)} 本、それ以上の差 ${nf(m.differ)} 本。` +
        (m.disagree ? `保存場所のあいだで更新日時が違う動画が ${nf(m.disagree)} 本あります（最も古いものを使います）。` : '') + '</p>';
      if (m.match < 0.95 * m.n) {
        h += '<div class="warnbox">この Season では、ファイルの更新日時が既存の DateTime と合わない動画が少なくありません。' +
          'コピーや変換で更新日時が変わっている可能性があるため、更新日時を使う場合は書き出した値を確かめてください。</div>';
      }
    }
    return h;
  }

  // 書き出しの窓: CSV にしかない動画を「残す」とした行に付ける印
  function markRowHtml(counts) {
    const m = counts.mark_info;
    if (!m || !m.text) return '';      // 印は設定で無効
    if (!m.col) {
      return `<label class="setrow"><input type="checkbox" id="exMark" disabled>CSV にしかない動画を「残す」とした行に「${esc(m.text)}」と書く<b>${nf(counts.mark)} 本</b></label>` +
        `<p class="hint">印を書く列（${esc(m.cols.join('、') || '指定なし')}）が CSV にないため、印は付きません。書く列は「保存場所と設定」で変えられます。</p>`;
    }
    return `<label class="setrow"><input type="checkbox" id="exMark" checked>CSV にしかない動画を「残す」とした行の ${esc(m.col)} 列に「${esc(m.text)}」と書く<b>${nf(counts.mark)} 本、${nf(counts.mark_rows)} 行</b></label>`;
  }
  // 書き出しの窓: 追加する行の、DateTime 以外の列に入る値
  function addDefaultsHtml(counts) {
    const list = counts.add_defaults || [];
    if (!list.length) return '<p class="hint">追加する行のほかの列は空欄になります（既定値は「保存場所と設定」で指定できます）。</p>';
    return '<p class="hint">追加する行のほかの列に入る既定値: ' +
      list.map(([k, v]) => `${esc(k)} <b>${esc(v)}</b>`).join('、') +
      '。ここにない列は空欄です。行ごとに入力した値があれば、そちらを使います。</p>';
  }

  async function openExport() {
    const d = S.data;
    if (!d) { toast('先に Season を走査してください'); return; }
    let counts = null, cerr = '', all = null, syc = null, serr = '';
    if (d.csv) {
      try { counts = await api('/api/export', { season: S.season, kind: 'csv_counts' }); } catch (e) { cerr = e.message; }
    }
    try { syc = await api('/api/export', { season: S.season, kind: 'sync_counts' }); } catch (e) { serr = e.message; }
    try { all = await api('/api/export', { season: S.season, kind: 'all_counts' }); } catch (e) { all = null; }
    let h = `<h2>書き出しと実行 ${esc(d.season)}</h2><p class="muted">保存場所の動画と元の CSV を変更するのは、「同期を実行する」だけです。ほかは書き出しで、ファイルは作業用の保存先に作られます。</p>`;
    h += '<h3>同期を実行する（HDD、NAS、CSV をそろえる）</h3><div id="exSyncBox">' + (syc ? syncHtml(syc) : `<div class="errbox">${esc(serr)}</div>`) + '</div><div id="exSyncOut"></div>';
    h += '<h3>照合結果の一覧</h3><p>全動画の所在、状態、判断、メモを CSV にします。</p><div class="setrow"><button data-ex="result">一覧を書き出す</button></div><div id="exResult"></div>';
    h += '<h3>更新後の CSV</h3>';
    if (!d.csv) h += '<p class="muted">CSV が保存場所に登録されていないため、使えません。</p>';
    else if (!counts) h += `<div class="errbox">${esc(cerr)}</div>`;
    else {
      h += '<p>判断と照合の結果を反映した CSV を、別の名前で書き出します（元の CSV は変えません）。変更しない行は元のまま書き写します。File の拡張子をそろえた CSV は、いまのところここでだけ作れます。</p>' +
        `<label class="setrow"><input type="checkbox" id="exAdd" checked>行を追加する（「残す」と判断した、CSV にない動画）<b>${nf(counts.add)} 本</b></label>` +
        `<label class="setrow"><input type="checkbox" id="exRemove">行を削除する（「削除する」と判断した動画。同期では行を消さず、DeleteFlag を TRUE にします）<b>${nf(counts.remove)} 本、${nf(counts.remove_rows)} 行</b></label>` +
        `<label class="setrow"><input type="checkbox" id="exExt" checked>File の拡張子を実ファイルにそろえる<b>${nf(counts.ext)} 本、${nf(counts.ext_rows)} 行</b></label>` +
        markRowHtml(counts) +
        (counts.has_dt ? dtSourceHtml(counts)
          : '<p class="hint">この CSV には DateTime 列がないため、撮影日時は入りません。</p>') +
        (counts.has_dtc ? '<p class="hint">追加する行の DateTimeCorrected は、Station ごとに選んだ入れ方（一覧の右側の「日時の補正」）になります。</p>' : '') +
        addDefaultsHtml(counts) +
        '<div class="setrow"><button data-ex="csv">更新後の CSV を書き出す</button>' +
        (counts.has_dt ? '<button data-ex="dtcheck">埋め込みの日時を既存の DateTime と突き合わせる</button>' : '') + '</div><div id="exCsv"></div>';
    }

    if (all && all.seasons.length) {
      const t = all.totals;
      h += '<h3>全 Season をまとめて書き出す</h3>' +
        `<p>走査済みの ${nf(all.seasons.length)} Season（全 ${nf(t.videos)} 本）について、不一致の動画と判断を 1 つの CSV にまとめます。` +
        `いま不一致は ${nf(t.mismatch)} 本で、うち未判断は ${nf(t.undecided)} 本です。Season ごとの集計も一緒に作ります。</p>` +
        '<label class="setrow"><input type="checkbox" id="exAllEvery">一致している動画も含める（すべての動画を書き出す）</label>' +
        '<div class="setrow"><button data-ex="all">全 Season をまとめて書き出す</button></div><div id="exAll"></div>';
    }
    h += '<div class="mfoot"><button class="primary" data-close>閉じる</button></div>';
    const box = openModal(h);
    box.onchange = async (e) => {
      if (e.target.id === 'exDtSrc') {
        const hint = document.getElementById('exDtSrcHint');
        if (hint) hint.textContent = dtSrcHint(e.target.value);
        setDtSource(e.target.value);
      }
      if (e.target.closest('#exSyncBox')) {            // 行う内容のチェックを変えたら、確認を出し直してもらう
        const out = document.getElementById('exSyncOut');
        if (out && document.getElementById('exSyncConfirm')) out.innerHTML = '';
      }
    };
    const syncOpts = () => {
      const on = (id) => { const el = document.getElementById(id); return !!(el && el.checked && !el.disabled); };
      return { csv: on('syCsv'), copy: on('syCopy'), move: on('syMove'), undecided_rows: on('syUndecided'), mark: true,
        places: on('syCsv') && on('syPlaces'), dtfix: on('syCsv') && on('syDtfix') };
    };
    box.onclick = async (e) => {
      const t = e.target;
      if (t.dataset.close !== undefined) { closeModal(); return; }
      if (t.dataset.openpath) { api('/api/openpath', { path: t.dataset.openpath }).catch((err) => toast(err.message, true)); return; }
      const ex = t.dataset.ex;
      if (!ex) return;
      try {
        if (ex === 'sync') {
          // まず確認を出す。動画と CSV を変えるのは「実行する」を押したときだけ
          const o = syncOpts();
          if (!o.csv && !o.copy && !o.move) { toast('行う内容を 1 つ以上選んでください'); return; }
          document.getElementById('exSyncOut').innerHTML = '<div class="warnbox" id="exSyncConfirm">' + syncConfirmHtml(syc, o) +
            '<div class="setrow"><button class="primary" data-ex="sync-go">実行する</button><button data-ex="sync-cancel">やめる</button></div></div>';
          return;
        }
        if (ex === 'sync-cancel') { document.getElementById('exSyncOut').innerHTML = ''; return; }
        if (ex === 'sync-stop') {
          t.disabled = true;
          await api('/api/cancel', {});
          return;
        }
        if (ex === 'sync-go') {
          await flushSaves();      // 入力中の「CSV に足す行」の値を先に保存する
          await api('/api/export', { season: S.season, kind: 'sync', confirm: true, options: syncOpts() });
          for (const b of box.querySelectorAll('[data-ex], #exSyncBox input')) b.disabled = true;
          document.getElementById('exSyncOut').innerHTML = '<div class="setrow"><span class="hint" id="exSyncProg">処理中</span>' +
            '<button data-ex="sync-stop" title="いまのファイルの途中で止めます。済んだ分はそのまま残ります">中止する</button></div>';
          watchJob((j) => {
            for (const b of box.querySelectorAll('[data-ex], #exSyncBox input')) b.disabled = false;
            refreshSeasons();
            loadSeason(S.season);      // 一覧を、実行したあとの状態にする
            const out = document.getElementById('exSyncOut');
            if (!out) return;
            const sb = document.getElementById('exSyncBox');
            out.innerHTML = j.state === 'error' ? `<div class="errbox">${esc(j.error || '')}</div>` : syncResultHtml(j.result);
            // 残っている操作を出し直す
            api('/api/export', { season: S.season, kind: 'sync_counts' }).then((c) => { syc = c; if (sb) sb.innerHTML = syncHtml(c); }).catch(() => {});
          }, (text, j) => {
            const el = document.getElementById('exSyncProg');
            if (el) el.textContent = j && j.total > 100000 ? `${j.phase}  ${fmtSize(j.done)} / ${fmtSize(j.total)}` : text;
          });
          return;
        }
        if (ex === 'result') {
          const r = await api('/api/export', { season: S.season, kind: 'result' });
          document.getElementById('exResult').innerHTML = resultHtml(`${nf(r.rows)} 本を書き出しました`, r.path);
        } else if (ex === 'plan') {
          const r = await api('/api/export', { season: S.season, kind: 'plan' });
          document.getElementById('exSyncOut').innerHTML = resultHtml(`同期で行う操作の一覧（${nf(r.rows)} 件）を書き出しました。何も変更していません`, r.path);
        } else if (ex === 'all') {
          const scope = document.getElementById('exAllEvery').checked ? 'all' : 'mismatch';
          await api('/api/export', { season: S.season, kind: 'all', options: { scope } });
          for (const b of box.querySelectorAll('[data-ex]')) b.disabled = true;
          document.getElementById('exAll').innerHTML = '<p class="hint" id="exAllProg">処理中</p>';
          watchJob((j) => {
            for (const b of box.querySelectorAll('[data-ex]')) b.disabled = false;
            const out = document.getElementById('exAll');
            if (!out) return;
            if (j.state === 'error') { out.innerHTML = `<div class="errbox">${esc(j.error || '')}</div>`; return; }
            const r = j.result;
            out.innerHTML = resultHtml(`${nf(r.seasons)} Season、${nf(r.rows)} 本を書き出しました`, r.path,
              `<div>${r.scope === 'all' ? 'すべての動画' : '不一致の動画と、判断またはメモのある動画'}を書き出しました。</div>`) +
              resultHtml('Season ごとの集計', r.summary_path) +
              (r.empty && r.empty.length ? `<p class="hint">動画が 1 本もない Season があります（${esc(r.empty.join('、'))}）。Season 名の入力違いで走査した可能性があります。</p>` : '') +
              (r.skipped.length ? `<div class="warnbox">読めなかった Season: ${esc(r.skipped.map((x) => x.season).join('、'))}</div>` : '');
          }, (text) => { const el = document.getElementById('exAllProg'); if (el) el.textContent = text; });
        } else if (ex === 'csv' || ex === 'dtcheck') {
          const body = { season: S.season, kind: ex };
          if (ex === 'csv') { const mk = document.getElementById('exMark'); body.options = { add: document.getElementById('exAdd').checked, remove: document.getElementById('exRemove').checked, ext: document.getElementById('exExt').checked, mark: !!(mk && mk.checked) }; }
          await api('/api/export', body);
          for (const b of box.querySelectorAll('[data-ex]')) b.disabled = true;
          const prog = document.getElementById('exCsv');
          if (prog) prog.innerHTML = '<p class="hint" id="exProg">処理中</p>';
          watchJob((j) => {
            for (const b of box.querySelectorAll('[data-ex]')) b.disabled = false;
            const out = document.getElementById('exCsv');
            if (!out) return;
            if (j.state === 'error') { out.innerHTML = `<div class="errbox">${esc(j.error || '')}</div>`; return; }
            const r = j.result;
            if (j.kind === 'export_csv') {
              if (r.refreshed) loadSeason(S.season);      // CSV を読み直したので、一覧も新しくする
              out.innerHTML = resultHtml('更新後の CSV を書き出しました', r.path,
                (r.refreshed ? '<div>CSV が走査のあとに変わっていたため、CSV を読み直してから書き出しました。</div>' : '') +
                `<div>追加 ${nf(r.added)} 行、削除 ${nf(r.removed)} 行、拡張子の更新 ${nf(r.ext_updated)} 行</div>` +
                (r.mark_items ? `<div>${esc(r.mark_col)} 列に「${esc(r.mark_text)}」と書いた行 ${nf(r.marked)} 行` +
                  (r.mark_kept ? `（すでに入っていた ${nf(r.mark_kept)} 行はそのまま）` : '') + '</div>' : '') +
                (r.added ? `<div>追加した行の DateTime: 埋め込まれた撮影日時から ${nf(r.added_embedded)} 行、ファイルの更新日時から ${nf(r.added_mtime)} 行、NA ${nf(r.added_na)} 行</div>` : '') +
                dtcResultHtml(r.dtc, r.added)) +
                (r.added_unreadable ? `<div class="warnbox">追加した行のうち ${nf(r.added_unreadable)} 本は、動画を読めなかったため DateTime が NA になっています。保存場所の接続を確かめて、もう一度書き出してください。</div>` : '') +
                (r.removed_path ? resultHtml('削除した行の控え', r.removed_path) : '') +
                `<p class="hint">内容を確かめてから、元の CSV（${esc(r.source)}）と置き換えてください。置き換えたあとは再走査すると反映されます。</p>`;
            } else {
              let x = `<div>CSV に DateTime がある動画 ${nf(r.candidates)} 本のうち ${nf(r.sampled)} 本を調べました。</div><table class="grid" style="margin:6px 0">` +
                `<tr><td>埋め込みの撮影日時がない（追加時は NA）</td><td class="n">${nf(r.no_embedded)} 本</td></tr>` +
                (r.unreadable ? `<tr><td>動画を読めなかった</td><td class="n">${nf(r.unreadable)} 本</td></tr>` : '') +
                `<tr><td>CSV の DateTime と一致</td><td class="n">${nf(r.match)} 本</td></tr>` +
                `<tr><td>1 分未満の差</td><td class="n">${nf(r.within_minute)} 本</td></tr>` +
                `<tr><td>1 分以上の差</td><td class="n">${nf(r.differ)} 本</td></tr>` +
                (r.unparsed ? `<tr><td>CSV の DateTime を読めなかった</td><td class="n">${nf(r.unparsed)} 本</td></tr>` : '') + '</table>';
              if (r.offsets.length) x += '<div class="hint">差（埋め込み − CSV、分）の多いもの: ' + r.offsets.map((o) => `${o[0]} 分が ${nf(o[1])} 本`).join('、') + '</div>';
              if (r.differ && r.offsets.length && Math.abs(r.offsets[0][0]) === 540) x += '<div class="warnbox">9 時間の差が多く見られます。設定の「埋め込まれた撮影日時の解釈」を切り替えると合う可能性があります。</div>';
              out.innerHTML = `<div class="result"><b>突き合わせの結果</b>${x}</div>`;
            }
          }, (text) => { const el = document.getElementById('exProg'); if (el) el.textContent = text; });
        }
      } catch (err) { toast(err.message, true); }
    };
  }
  $('btnExport').addEventListener('click', openExport);

  // ------------------------------------------------------------ キー操作
  document.addEventListener('keydown', (e) => {
    if (!$('modal').hidden) { if (e.key === 'Escape') closeModal(); return; }
    const t = e.target;
    const tag = t && t.tagName;
    const typing = tag === 'TEXTAREA' || tag === 'SELECT' ||
      (tag === 'INPUT' && !['checkbox', 'radio', 'range', 'button'].includes(t.type));
    if (typing) {
      if (e.key === 'Escape') { t.blur(); $('tbody').focus({ preventScroll: true }); }
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (tag === 'BUTTON' && (e.key === ' ' || e.key === 'Enter')) return;
    const page = Math.max(1, Math.floor(($('tbody').clientHeight || 600) / ROW_H) - 1);
    let key = e.key;
    if (key === 'Process' || key === 'Unidentified') {   // 日本語入力が有効なときは、キーの位置から判断する
      if (/^Key[A-Z]$/.test(e.code)) key = e.code.slice(3).toLowerCase();
      else if (/^Digit[0-9]$/.test(e.code)) key = e.code.slice(5);
      else if (e.code === 'Space') key = ' ';
    }
    switch (key) {
      case 'ArrowDown': moveCur(1, e.shiftKey); break;
      case 'ArrowUp': moveCur(-1, e.shiftKey); break;
      case 'PageDown': moveCur(page, e.shiftKey); break;
      case 'PageUp': moveCur(-page, e.shiftKey); break;
      case 'Home': moveCur(-1e9, e.shiftKey); break;
      case 'End': moveCur(1e9, e.shiftKey); break;
      case ' ': togglePlay(); break;
      case 'ArrowRight': seekBy(2); break;
      case 'ArrowLeft': seekBy(-2); break;
      // 判断のキーは、押しっぱなしでは繰り返さない（次々に別の動画へ判断が付くのを防ぐ）
      case 'k': case 'K': if (!e.repeat) decide('k'); break;
      case 'd': case 'D': if (!e.repeat) decide('d'); break;
      case 'e': case 'E': if (!e.repeat) decide('e'); break;
      case 'u': case 'U': if (!e.repeat) decide(''); break;
      case '1': setSpeed(1); break;
      case '2': setSpeed(2); break;
      case '4': setSpeed(4); break;
      default: return;
    }
    e.preventDefault();
  });

  // チェックや選択、つまみを操作したあとは、キー操作が一覧に届くように戻す
  document.addEventListener('change', (e) => {
    const t = e.target;
    if (!$('modal').hidden || !t || t.tagName !== 'INPUT') return;
    if (['checkbox', 'radio', 'range'].includes(t.type)) $('tbody').focus({ preventScroll: true });
  });

  window.TM = { S, MJ, P, markBackward };   // 試験と調査用
  init();
})();
