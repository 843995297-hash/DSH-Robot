/* luowen_ui 前端逻辑
 * 兼容性优先：ES5 语法 + XMLHttpRequest（现场浏览器可能是老版 IE/Chrome），
 * 不使用 ES6 之后的新语法与新接口（异步请求一律走上面的 api()），也不引任何外部库。
 */
(function () {
  'use strict';

  var state = {
    mode: 'online',
    settings: {},
    files: [],
    fs: null,          /* {path,parent,dirs,files,truncated} 目录浏览当前状态 */
    pickedPath: '',    /* 目录浏览里已选中的 CSV 绝对路径 */
    lastRun: null,
    prodNo: '',      /* 当前产品编号（/api/state 里读到的那一个） */
    targets: null,   /* /api/state 的 targets：① 卡的只读地址框 */
    busy: false,
    autoTimer: null,   /* 自动刷新的 setTimeout 句柄（链式，非 setInterval） */
    autoBusy: false,   /* 上一轮轮询还没回来 */
    commTimer: null,   /* 通讯收发的 setTimeout 句柄（独立 3s 链，非 setInterval） */
    commBusy: false,   /* 上一轮收发记录请求还没回来 */
    commSeq: null,     /* 上一次渲染见过的最大 seq；null = 还没成功渲染过 */
    lastRunInfo: null, /* 首页历史窄条显示的内容 {run_id, ok, at} */
    autoRunBusy: false, /* 自动跟随后台测量：上一轮取数还没回 */
    autoRunSkip: '',   /* 查不到（已过期/被删）的 run_id：记住它，别每 10s 重试同一条 */
    noScroll: false,   /* 后台自动跟随重绘期间不抢滚动位置 */
    foot: null         /* 页脚两段文案 {path, stats} */
  };

  /* ------------------------------------------------------------ 小工具 */

  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.appendChild(document.createTextNode(String(text))); }
    return n;
  }

  function clear(node) {
    while (node && node.firstChild) { node.removeChild(node.firstChild); }
  }

  function setMsg(id, kind, text) {
    var n = $(id);
    if (!n) { return; }
    n.className = 'msg' + (kind ? ' ' + kind : '');
    n.textContent = text || '';
  }

  function fmtNum(v, digits) {
    if (v === null || v === undefined || v === '') { return '—'; }
    var n = Number(v);
    if (isNaN(n)) { return String(v); }
    return n.toFixed(digits === undefined ? 4 : digits);
  }

  /* 取路径最后一段。Windows 用反斜杠，服务端回的是 \\ 分隔的绝对路径，
     这里两种分隔符都要认，否则会把整条路径显示出来挤掉别的摘要。 */
  function basenameOf(p) {
    var s = String(p === null || p === undefined ? '' : p);
    if (!s) { return ''; }
    var i = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
    return i >= 0 ? s.slice(i + 1) : s;
  }

  function fmtSize(n) {
    var v = Number(n);
    if (!v && v !== 0) { return '—'; }
    if (v < 1024) { return v + ' B'; }
    if (v < 1024 * 1024) { return (v / 1024).toFixed(1) + ' KB'; }
    return (v / 1048576).toFixed(2) + ' MB';
  }

  function fmtAge(sec) {
    var s = Number(sec);
    if (isNaN(s)) { return ''; }
    if (s < 90) { return Math.round(s) + ' 秒前'; }
    if (s < 5400) { return Math.round(s / 60) + ' 分钟前'; }
    if (s < 172800) { return (s / 3600).toFixed(1) + ' 小时前'; }
    return (s / 86400).toFixed(1) + ' 天前';
  }

  /* ------------------------------------------------------------ HTTP */

  function api(method, path, body, cb) {
    var xhr = new XMLHttpRequest();
    var payload = body === undefined || body === null ? null : JSON.stringify(body);
    xhr.open(method, path, true);
    xhr.timeout = 120000;
    if (payload) {
      xhr.setRequestHeader('Content-Type', 'application/json; charset=utf-8');
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) { return; }
      var data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = null; }
      if (xhr.status === 200 && data) {
        cb(null, data);
      } else if (data && data.err) {
        cb({ status: xhr.status, err: data.err }, data);
      } else {
        cb({ status: xhr.status, err: 'HTTP ' + xhr.status + '（响应无法解析）' }, null);
      }
    };
    xhr.ontimeout = function () { cb({ status: 0, err: '请求超时（服务端处理时间过长）' }, null); };
    xhr.onerror = function () { cb({ status: 0, err: '无法连接服务（进程可能已退出）' }, null); };
    try { xhr.send(payload); } catch (e) { cb({ status: 0, err: '请求发送失败：' + e }, null); }
  }

  function setBusy(on, hint) {
    state.busy = !!on;
    var ids = ['btn-probe', 'btn-measure', 'btn-refresh', 'btn-hist'];
    for (var i = 0; i < ids.length; i++) {
      var n = $(ids[i]);
      if (!n) { continue; }
      n.disabled = !!on;
      /* aria-busy 让读屏软件也知道「正在跑」，不能只靠按钮变灰 */
      if (on) { n.setAttribute('aria-busy', 'true'); }
      else { n.removeAttribute('aria-busy'); }
    }
    if (hint) { setMsg('run-msg', 'info', hint); }
  }

  /* ------------------------------------------------------------ 模式 */

  function renderMode() {
    var local = state.mode === 'local';
    $('mo-local').className = 'mode-opt' + (local ? ' on' : '');
    $('mo-online').className = 'mode-opt' + (local ? '' : ' on');
    var inputs = document.getElementsByName('mode');
    for (var i = 0; i < inputs.length; i++) {
      inputs[i].checked = (inputs[i].value === state.mode);
    }
    $('local-pane').className = local ? '' : 'hidden';
    $('online-pane').className = local ? 'hidden' : '';
    $('hdr-mode').textContent = '模式：' + (local ? '本地复测文件' : '联网通讯下载');
  }

  function switchMode(mode) {
    if (mode === state.mode) { renderMode(); return; }
    setMsg('mode-msg', 'info', '正在切换取数模式…');
    api('POST', '/api/mode', { mode: mode, reason: '界面切换取数模式' }, function (err, data) {
      if (err) {
        setMsg('mode-msg', 'bad', '切换失败：' + err.err);
        renderMode();
        return;
      }
      state.mode = data.mode || mode;
      renderMode();
      if (state.mode === 'local' && (!state.fs || !state.fs.loaded)) {
        loadFs($('fs-dir').value || null, 'list');
      }
      if (data.err) {
        setMsg('mode-msg', 'warn', '模式已切换，但：' + data.err);
      } else {
        setMsg('mode-msg', 'ok', '已切换为「' + (data.mode_label || mode) + '」。' +
               (data.detail || ''));
      }
      /* 页头的模式是本地立刻改的，而 ① 卡片那行摘要（#src-desc）来自
         服务端的 describe，不刷新就会留着上一次的模式，出现「页头写本地、
         摘要写联网」的自相矛盾。切换成功后补一次静默刷新。 */
      refreshState(true);
    });
  }

  /* ------------------------------------------------------------ 本地文件（目录浏览 + 文件选择） */

  function pathParent(p) {
    var s = String(p || '').replace(/[\\\/]+$/, '');
    if (!s) { return ''; }
    var i = Math.max(s.lastIndexOf('\\'), s.lastIndexOf('/'));
    if (i < 0) { return ''; }
    var head = s.substring(0, i);
    if (/^[A-Za-z]:$/.test(head)) { return head + '\\'; }
    return head;
  }

  /* 服务端会逐个解析 CSV 取点数，大目录很慢：显式传 limit 把单次解析量压住。
     150 与服务端钳位（1..2000）口径一致；被截断时界面会提示。 */
  var FS_LIMIT = 150;

  function fsUrl(path, mode) {
    var q = ['limit=' + FS_LIMIT];
    if (path) { q.push('path=' + encodeURIComponent(path)); }
    if (mode) { q.push('mode=' + encodeURIComponent(mode)); }
    return '/api/fs' + (q.length ? '?' + q.join('&') : '');
  }

  /* 目录/文件列表一律用 DOM 拼装，不拼 innerHTML（路径来自外部文件系统） */
  function renderFs() {
    var fs = state.fs || {};
    var dirBox = $('dir-list');
    var fileBox = $('file-list');
    clear(dirBox);
    clear(fileBox);

    var dirs = fs.dirs || [];
    if (!dirs.length) {
      dirBox.appendChild(el('div', 'empty', '（没有子文件夹）'));
    } else {
      for (var i = 0; i < dirs.length; i++) {
        var d = dirs[i];
        var dn = String(d.name || d.path || '?');
        if (!/[\\\/]$/.test(dn)) { dn += ' /'; }
        var node = el('div', 'fs-item dir', dn);
        node.title = d.path || '';
        node.setAttribute('data-path', d.path || '');
        node.onclick = function () { loadFs(this.getAttribute('data-path'), 'list'); };
        dirBox.appendChild(node);
      }
    }
    $('dir-count').textContent = '（' + dirs.length + ' 个）';

    var filter = ($('file-filter').value || '').toLowerCase();
    var all = fs.files || [];
    var total = (fs.total === undefined || fs.total === null) ? all.length : Number(fs.total);
    if (isNaN(total)) { total = all.length; }
    var shown = 0;
    for (var k = 0; k < all.length; k++) {
      var f = all[k];
      var hay = ((f.name || '') + ' ' + (f.mtime_str || '')).toLowerCase();
      if (filter && hay.indexOf(filter) < 0) { continue; }
      var label = (f.name || '?') + '  ·  ' + fmtSize(f.size) + '  ·  ' +
                  (f.mtime_str || '—') +
                  (f.points ? '  ·  ' + f.points + ' 点' : '');
      if (f.error) { label += '  ·  ' + f.error; }
      var fn = el('div', 'fs-item file' + (f.path && f.path === state.pickedPath ? ' sel' : ''), label);
      fn.title = f.path || '';
      fn.setAttribute('data-path', f.path || '');
      fn.onclick = function () { pickFsFile(this.getAttribute('data-path'), this); };
      fileBox.appendChild(fn);
      shown++;
    }
    if (!shown) {
      fileBox.appendChild(el('div', 'empty',
        all.length ? '当前过滤条件下没有 CSV 文件。'
                   : '（这个文件夹里没有 CSV 文件；若确实有，可能是系统拒绝访问，请换目录或检查权限）'));
    }
    $('file-count').textContent = '（' + shown + ' / ' + total + ' 个 CSV）';
  }

  function pickFsFile(path, node) {
    if (!path) { return; }
    state.pickedPath = path;
    $('local-path').value = path;
    var items = $('file-list').getElementsByTagName('div');
    for (var i = 0; i < items.length; i++) {
      if (items[i].className.indexOf('fs-item') >= 0) {
        items[i].className = items[i].className.replace(' sel', '');
      }
    }
    if (node) { node.className += ' sel'; }
    var name = path.replace(/^.*[\\\/]/, '');
    $('picked-name').textContent = name + '（' + path + '）';
    setMsg('fs-msg', 'ok', '已选中：' + name);
  }

  /* 失败时只提示，不清空已选文件，也不清空已列出的目录 */
  function loadFs(path, mode) {
    if (mode === 'roots') {
      setMsg('fs-msg', 'info', '正在读取可用磁盘…');
    } else {
      setMsg('fs-msg', 'info', '正在读取文件夹…');
    }
    api('GET', fsUrl(path, mode), null, function (err, data) {
      if (err) {
        setMsg('fs-msg', 'bad', '打开文件夹失败：' + (err.err || '未知错误') +
               '（已选文件保持不变）');
        fallbackFs();
        return;
      }
      if (data && data.ok === false) {
        setMsg('fs-msg', 'bad', '打开文件夹失败：' + (data.err || '未知错误') +
               '（已选文件保持不变）');
        return;
      }
      if (!data) {
        setMsg('fs-msg', 'bad', '打开文件夹失败：服务端没有返回内容（已选文件保持不变）');
        return;
      }
      var prev = state.fs || {};
      if (mode === 'roots') {
        /* 列盘符：只换目录列表，当前文件夹与已选文件保持不动，点某个盘才真正进去 */
        state.fs = {
          path: prev.path || '',
          parent: prev.parent || null,
          dirs: data.dirs || [],
          files: prev.files || [],
          total: prev.total,
          truncated: !!prev.truncated,
          loaded: !!prev.loaded,
          showingRoots: true
        };
        $('fs-dir').value = state.fs.path;
        renderFs();
        setMsg('fs-msg', 'info', '已列出可用磁盘（' + state.fs.dirs.length +
               ' 个）：点一个进入，当前已选文件不变。' + (data.err ? ' ' + data.err : ''));
        return;
      }
      state.fs = {
        path: data.path || '',
        parent: data.parent || '',
        dirs: data.dirs || [],
        files: data.files || [],
        total: data.total,
        truncated: !!data.truncated,
        loaded: true
      };
      $('fs-dir').value = state.fs.path;
      renderFs();
      var tail = state.fs.truncated
        ? '（该目录 CSV 超过 ' + FS_LIMIT + ' 个，只列出最新 ' + state.fs.files.length +
          ' 个，界面上只认这 ' + state.fs.files.length + ' 个）'
        : '';
      var empty = (!state.fs.dirs.length && !state.fs.files.length)
        ? '（该文件夹为空，或系统拒绝访问；若确定里面有文件，请检查文件夹权限）'
        : '';
      setMsg('fs-msg', 'ok', '已列出 ' + state.fs.path + '：' +
             state.fs.dirs.length + ' 个子文件夹 / ' + state.fs.files.length + ' 个 CSV' +
             tail + empty);
    });
  }

  /* /api/fs 不可用时退回 /api/state 里的默认 CSV 目录清单，界面不至于空白 */
  function fallbackFs() {
    if (state.fs && state.fs.loaded) { return; }   /* 已经在浏览中：保持当前目录不动 */
    if (!state.files || !state.files.length) { return; }
    var dir = pathParent(state.files[0].path || '');
    if (!dir) { return; }
    state.fs = {
      path: dir,
      parent: pathParent(dir),
      dirs: [],
      files: state.files,
      truncated: false,
      loaded: true
    };
    $('fs-dir').value = dir;
    renderFs();
    setMsg('fs-msg', 'warn', '目录浏览接口不可用，退回到默认 CSV 目录 ' + dir +
           '（仍可点文件选中，或展开高级项手工粘贴完整路径）');
  }

  function kvItem(box, key, val, sub, cls) {
    var item = el('div', 'item' + (cls ? ' ' + cls : ''));
    item.appendChild(el('div', 'k', key));
    var v = el('div', 'v', val);
    if (sub) { v.appendChild(el('small', null, ' ' + sub)); }
    item.appendChild(v);
    box.appendChild(item);
    return item;
  }

  /* 参数来源的中文说明。后端 luowen_ui._src_text() 是权威口径，直接用它给的
     source_text；老后端没有该字段时按 source_kind 推断，再没有才回落老 source。 */
  function srcText(d) {
    d = d || {};
    if (d.source_text) { return String(d.source_text); }
    var kind = d.source_kind;
    if (kind === 'dzdc') { return '上位机 C10 下发的参数'; }
    if (kind === 'page') { return '页面下发 / 页面保存值'; }
    if (kind === 'udp') { return 'PLC 经 UDP 下发的参数'; }
    return d.source === 'udp' ? 'UDP 最近下发（优先）' : '页面保存值';
  }

  /* ------------------------------------------------------------ 生效目标 */

  function renderTargets(t) {
    if (!t) { return; }
    state.targets = t;
    var s = t.dzdc || t.sensor || [];
    var p = t.plc || [];
    var b = t.bind || [];
    $('peer-sensor').value = s.length ? (s[0] + ':' + s[1]) : '—';
    $('peer-plc').value = p.length ? (p[0] + ':' + p[1]) : '—';
    $('peer-bind').value = b.length ? (b[0] + ':' + b[1]) : '—';
    $('peer-http').value = t.http_url || '—';
  }

  /* ------------------------------------------------------------ 参数概览 */

  /* 只读摘要：参数来源 + 5 个算法参数 + 公差窗口下发情况。
     修改入口全部在 /config，本页不提供任何编辑控件。 */
  var ALGO_ROWS = [
    ['jianju', '牙距 jianju'],
    ['cutD', '切深 cutD'],
    ['numL', '牙数 numL'],
    ['ratio', 'ratio'],
    ['LeiXin', '螺纹类型 LeiXin']
  ];

  /* 当前产品编号：测量时看不到编号，等于不知道这批活按哪个产品参数在判。
     /api/status 的权威字段是 dzdc.prod_no（t1 定的），其余两处只做兼容
     回落（老 /api/state 的 snapshot、comm_protocol），都没有就明说
     「未设置」并置黄，不显示空白让人以为是 0。 */
  function prodNoOf(data) {
    data = data || {};
    var cands = [
      (data.dzdc || {}).prod_no,
      (data.comm_protocol || {}).prod_no,
      ((data.effective_params || {}).snapshot || {}).prod_no
    ];
    for (var i = 0; i < cands.length; i++) {
      var v = cands[i];
      if (v !== undefined && v !== null && String(v).replace(/^\s+|\s+$/g, '')) {
        return String(v).replace(/^\s+|\s+$/g, '');
      }
    }
    return '';
  }

  function renderProdNo(data) {
    var n = $('run-prod');
    if (!n) { return; }
    var no = prodNoOf(data);
    state.prodNo = no;
    n.className = 'prod-badge' + (no ? '' : ' warn');
    n.textContent = no ? ('产品编号 ' + no) : '产品编号 未设置';
    n.title = no ? '当前产品编号，点击到设置页修改' : '还没有产品编号，点击到设置页填写';
  }

  function renderParamSummary(eff) {
    var box = $('param-sum');
    if (!box) { return; }
    clear(box);
    if (!eff || typeof eff !== 'object') {
      box.appendChild(el('div', 'empty', '后端版本偏旧：未提供生效参数摘要，请查看设置页。'));
      return;
    }
    kvItem(box, '参数来源', srcText(eff));
    var algo = eff.algo || {};
    for (var i = 0; i < ALGO_ROWS.length; i++) {
      var key = ALGO_ROWS[i][0];
      var val = (algo[key] === undefined || algo[key] === null) ? '未设置' : fmtNum(algo[key], 4);
      kvItem(box, ALGO_ROWS[i][1], val);
    }
    /* /api/status 的 missing 是「缺几组」的数字（轮询体要小），/api/state 的
       是数组。两种都认，别在自动刷新时把「8 组已下发」错写成「缺 0 组」。 */
    var missing = eff.missing;
    var missN = (missing && missing.length !== undefined) ? missing.length
              : (typeof missing === 'number' ? missing : 0);
    if (missN > 0) {
      kvItem(box, '公差窗口', '缺 ' + missN + ' 组（这些分项会判 NG）',
             eff.missing_text || (missing && missing.join ? missing.join('、') : null), 'bad');
    } else {
      kvItem(box, '公差窗口', '8 组已下发', null, 'ok');
    }
  }

  /* ------------------------------------------------------------ 连通性 */

  function probe() {
    var timeout = Number($('probe-timeout').value || 3);
    setBusy(true);
    setMsg('probe-msg', 'info', '正在逐个目标探测（最多 ' + timeout + ' 秒）…');
    api('POST', '/api/probe', { timeout: timeout }, function (err, data) {
      setBusy(false);
      if (err) {
        setMsg('probe-msg', 'bad', '探测请求失败：' + err.err);
        return;
      }
      renderProbe(data);
    });
  }

  /* 探活目标的中文名：sensor 是上位机软件的字段名（兼容旧配置沿用） */
  var TARGET_NAMES = {
    udp_bind: 'UDP 本机监听',
    sensor: '上位机 DZDC（TCP）',
    dzdc: '上位机 DZDC（TCP）',
    plc: 'PLC（UDP）',
    http: 'HTTP 取数'
  };

  function renderProbe(data) {
    var box = $('probe-box');
    clear(box);
    var targets = data.targets || [];
    if (!targets.length) {
      box.appendChild(el('div', 'empty', '没有探测结果。'));
      return;
    }
    var reach = 0;
    var table = el('table');
    var thead = el('thead');
    var hr = el('tr');
    ['目标', '地址', '结果', '耗时', '说明'].forEach(function (h) {
      hr.appendChild(el('th', null, h));
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tb = el('tbody');
    for (var i = 0; i < targets.length; i++) {
      var t = targets[i];
      var tr = el('tr');
      tr.appendChild(el('td', null, TARGET_NAMES[t.name] || t.name || '?'));
      tr.appendChild(el('td', 'mono', t.addr || '—'));
      var tdOk = el('td');
      var dot = el('span', 'dot ' + (t.ok ? 'ok' : 'bad'));
      tdOk.appendChild(dot);
      tdOk.appendChild(document.createTextNode(t.ok ? '可达' : '不可达'));
      tr.appendChild(tdOk);
      tr.appendChild(el('td', 'num', (t.ms === null || t.ms === undefined) ? '—' : t.ms + ' ms'));
      tr.appendChild(el('td', null, t.detail || ''));
      tb.appendChild(tr);
      if (t.ok) { reach++; }
    }
    table.appendChild(tb);
    box.appendChild(table);

    if (data.ok) {
      setMsg('probe-msg', 'ok', '全部 ' + targets.length + ' 个目标可达：' + (data.detail || ''));
    } else if (reach > 0) {
      setMsg('probe-msg', 'warn',
             '部分可达（' + reach + '/' + targets.length +
             '）。逐项见下表，标红项需要检查现场网络或配置。' +
             (data.detail ? '\n' + data.detail : ''));
    } else {
      setMsg('probe-msg', 'bad',
             '当前 ' + targets.length + ' 个目标都不可达（现场断网时属正常）。' +
             (data.detail ? '\n' + data.detail : ''));
    }
  }

  /* ------------------------------------------------------------ 历史 */

  function loadHistory() {
    api('GET', '/api/history?limit=50', null, function (err, data) {
      if (err) { setMsg('hist-msg', 'bad', '读取参数变更历史失败：' + err.err); return; }
      setMsg('hist-msg', 'ok', '已刷新（' + (data.items || []).length + ' 条）');
      renderHistory(data.items || []);
    });
  }

  function renderHistory(items) {
    var box = $('hist-box');
    clear(box);
    if (!items.length) {
      box.appendChild(el('div', 'empty', '暂无变更记录。'));
      return;
    }
    var table = el('table');
    var thead = el('thead');
    var hr = el('tr');
    ['时间', '操作人', '参数', '旧值', '新值', '原因'].forEach(function (h) {
      hr.appendChild(el('th', null, h));
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tb = el('tbody');
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var tr = el('tr');
      tr.appendChild(el('td', 'mono', it.ts || ''));
      tr.appendChild(el('td', null, it.operator || '—'));
      tr.appendChild(el('td', 'mono', (it.section || '') + '.' + (it.key || '')));
      tr.appendChild(el('td', 'mono', it.old === null || it.old === undefined ? '—' : String(it.old)));
      tr.appendChild(el('td', 'mono', it.new === null || it.new === undefined ? '—' : String(it.new)));
      tr.appendChild(el('td', null, it.reason || ''));
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    box.appendChild(table);
  }

  /* ------------------------------------------------------------ 测算 */

  function measure() {
    var lp = $('local-path').value || state.pickedPath || '';
    var body = {
      mode: state.mode,
      local_path: state.mode === 'local' ? (lp || null) : null,
      payload: $('run-payload').value || ''
    };
    setBusy(true);
    setMsg('run-msg', 'info', '正在取数与测算，请稍候（首次加载算法模块较慢）…');
    api('POST', '/api/measure', body, function (err, data) {
      setBusy(false);
      if (err && !(data && data.run_id)) {
        setMsg('run-msg', 'bad', '测算失败：' + (err.err || '未知错误'));
        renderRun(data);
        return;
      }
      renderRun(data);
    });
  }

  /* 耗时口径：elapsed_ms 只是算法本身，取数那十几秒原来藏在外面看不见。
     total_ms 是「点了按钮到出结果」的整段，两个都给，现场对不上账时能分清是
     网络慢还是算法慢。 */
  function costText(data) {
    if (!data) { return ''; }
    var ms = data.elapsed_ms;
    var tot = data.total_ms;
    if (tot === undefined || tot === null) {
      return '耗时 ' + fmtNum(ms, 1) + ' ms';
    }
    return '耗时 ' + fmtNum(tot, 1) + ' ms（其中算法 ' + fmtNum(ms, 1) + ' ms）';
  }

  /* 超差分项名：ok_detail 里 ok=false 的那些（字段见 luowen_measure 的
     key/name/ok/value/upper/lower/comp/reason）。缺失就返回空数组，由调用方回落。 */
  function ngNames(values) {
    var detail = (values || {}).ok_detail;
    var names = [];
    if (!detail || !detail.length) { return names; }
    for (var i = 0; i < detail.length; i++) {
      var d = detail[i] || {};
      if (!d.ok) { names.push(d.name || d.key || '未知分项'); }
    }
    return names;
  }

  /* 三态，别再二态：以前只判 data.ok，把「参数齐、只是超差」的正常 NG 渲染成
     红字「失败：原因未知」，现场会跑去查网络和 CSV，方向正好相反。
     ok=true → 绿；ok=false 且有 err → 红（取数失败/算法抛错）；否则黄。 */
  function renderRun(data) {
    if (!data) { return; }
    state.lastRun = data;
    var ok = !!data.ok;
    var lines = [];
    var msgKind = ok ? 'ok' : 'bad';
    if (ok) {
      lines.push('测算完成，判定 OK，' + costText(data));
    } else if (data.err) {
      lines.push('测量失败：' + data.err);
    } else {
      msgKind = 'warn';
      var ng = ngNames(data.values);
      if (ng.length) {
        lines.push('判定 NG：' + ng.length + ' 项超差（' + ng.join('、') + '），详见下方分项明细');
      } else {
        lines.push('判定 NG：详见下方分项明细');
      }
    }
    if (data.detail) { lines.push('取数：' + data.detail); }
    var warn = data.warnings || [];
    for (var w = 0; w < warn.length; w++) { lines.push('提示：' + warn[w]); }
    setMsg('run-msg', msgKind, lines.join('\n'));

    var box = $('result-box');
    box.className = '';
    renderValues(data.values || {}, data);
    $('result-payload').textContent = data.payload || '(空)';

    var meta = [];
    if (data.run_id) { meta.push('编号 ' + data.run_id); }
    if (data.source_info && data.source_info.source) { meta.push('来源 ' + data.source_info.source); }
    if (data.source_info && data.source_info.path) { meta.push(data.source_info.path); }
    if (data.values && data.values.data_n_points) { meta.push('点数 ' + data.values.data_n_points); }
    /* 归档产物：现场最常问「这一件的 CSV / 图 / Excel 行写哪了」 */
    var arch = data.archive || null;
    if (arch) {
      if (arch.plot) { meta.push('结果图 ' + basenameOf(arch.plot)); }
      if (arch.csv) { meta.push('CSV ' + basenameOf(arch.csv)); }
      if (arch.excel_row) { meta.push('Excel 第 ' + arch.excel_row + ' 行'); }
    }
    $('result-meta').textContent = meta.join(' · ');

    /* 出结果后把结果区带进视野（没 run_id 的失败不动滚动位置） */
    if (data.run_id) { scrollResultIntoView(); }
    renderImages(data.run_id, data.images || []);
    $('run-hint').textContent = data.run_id ? ('最近一次：' + data.run_id) : '—';
    /* 本次测量立刻刷新窄条，不必等下一轮 /api/state（它要用户点「刷新状态」才来） */
    renderLastRun({ run_id: data.run_id, ok: data.ok });
  }

  /* 结果区是否已经在视野里（含一点余量）。已经在看就不滚，避免抢用户滚动。 */
  function resultInView(box, margin) {
    if (!box || !box.getBoundingClientRect) { return true; }
    var r = box.getBoundingClientRect();
    var vh = window.innerHeight || document.documentElement.clientHeight || 0;
    return r.top >= -margin && r.top < vh - margin;
  }

  function scrollResultIntoView() {
    /* 后台自动跟随（PLC 触发）不抢滚动：用户可能正在看目录或正在别的卡片上操作 */
    if (state.noScroll) { return; }
    var box = $('result-box');
    if (!box || !box.scrollIntoView) { return; }
    if (resultInView(box, 24)) { return; }
    try {
      box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    } catch (e) {
      box.scrollIntoView();      /* 老浏览器不认参数对象 */
    }
  }

  var VALUE_ROWS = [
    ['luo_di_gao', '小径', 'mm'],
    ['luo_zhong_gao_reported', '中径(上报)', 'mm'],
    ['luo_ding_gao', '大径', 'mm'],
    ['luo_gao_cha', '牙高差', 'mm'],
    ['luo_jianju', '螺距', 'mm'],
    ['jiajiao1', 'J1 牙型角', '°'],
    ['jiajiao2', 'J2 牙型角', '°'],
    ['jiajiao3', 'J3 牙型角', '°']
  ];

  /* 8 个分项的单位。后端 ok_detail 只给 key/name，单位按 key 后缀判断，
     不再自己算值——值只认后端给的那个数（与 C11 上报同源）。 */
  function okUnit(key) {
    var k = String(key || '');
    return k.indexOf('luoJiajiao') === 0 ? '°' : 'mm';
  }

  /* 一行分项明细：名称 + OK/NG、上报值、公差区间（未下发时写「未下发」）、理由。
     OK 行挂 .ok、NG 行挂 .bad，颜色只由 CSS 决定，文字里同样写清楚 OK/NG，
     不能只靠颜色区分（色弱/打印都要能看出来）。 */
  function okDetailItem(d) {
    d = d || {};
    var ok = !!d.ok;
    var unit = okUnit(d.key);
    var item = el('div', 'item ' + (ok ? 'ok' : 'bad'));
    item.appendChild(el('div', 'k',
      (d.name || d.key || '—') + ' ' + (ok ? 'OK' : 'NG')));

    var val = el('div', 'v', fmtNum(d.value, unit === '°' ? 3 : 4));
    val.appendChild(el('small', null, ' ' + unit));
    item.appendChild(val);

    var hasWin = d.upper !== null && d.upper !== undefined &&
                 d.lower !== null && d.lower !== undefined;
    item.appendChild(el('div', 'sub', hasWin
      ? ('区间 ' + fmtNum(d.lower, 4) + ' ~ ' + fmtNum(d.upper, 4) + ' ' + unit)
      : '区间 未下发'));
    item.appendChild(el('div', 'reason', d.reason || ''));
    return item;
  }

  function renderValues(v, data) {
    var box = $('result-kv');
    clear(box);
    var detail = v.ok_detail;
    var ngCount = 0;
    if (detail && detail.length) {
      for (var i = 0; i < detail.length; i++) {
        if (!(detail[i] || {}).ok) { ngCount++; }
        box.appendChild(okDetailItem(detail[i]));
      }
    } else {
      /* 老后端 / 后端算不出来（ok_detail_error）时回落：8 行数值 + ok_each 数字串。
         宁可少个理由，也不能白屏。 */
      for (var j = 0; j < VALUE_ROWS.length; j++) {
        var key = VALUE_ROWS[j][0];
        var item = el('div', 'item');
        item.appendChild(el('div', 'k', VALUE_ROWS[j][1]));
        var val = el('div', 'v', fmtNum(v[key], (VALUE_ROWS[j][2] === '°') ? 3 : 4));
        val.appendChild(el('small', null, ' ' + VALUE_ROWS[j][2]));
        item.appendChild(val);
        box.appendChild(item);
      }
      var each = v.ok_each || [];
      var item2 = el('div', 'item');
      item2.appendChild(el('div', 'k', '分项判定（8 位）'));
      item2.appendChild(el('div', 'v', each.length ? each.join(' ') : '—'));
      box.appendChild(item2);
      ngCount = 0;
      for (var k = 0; k < each.length; k++) { if (!Number(each[k])) { ngCount++; } }
      if (v.ok_detail_error) {
        var itErr = el('div', 'item');
        itErr.appendChild(el('div', 'k', '分项理由'));
        itErr.appendChild(el('div', 'v', '后端未能生成理由：' + v.ok_detail_error));
        box.appendChild(itErr);
      }
    }

    var item3 = el('div', 'item total ' + (v.ok_all === 1 ? 'ok' : 'bad'));
    item3.appendChild(el('div', 'k', '总判定'));
    var tv = el('div', 'v total', (v.ok_all === 1 ? 'OK' : 'NG'));
    item3.appendChild(tv);
    if (v.ok_all !== 1) {
      item3.appendChild(el('div', 'sub', 'NG 共 ' + ngCount + ' 项'));
    }
    box.appendChild(item3);

    if (v.tan_zhen !== undefined) {
      var item4 = el('div', 'item');
      item4.appendChild(el('div', 'k', 'tanZhen 补偿'));
      item4.appendChild(el('div', 'v', fmtNum(v.tan_zhen, 4) + ' '));
      box.appendChild(item4);
    }
    if (v.zhong_jing_d2 !== undefined && v.zhong_jing_d2 !== null) {
      var item5 = el('div', 'item');
      item5.appendChild(el('div', 'k', '中径 d2（ISO 68-1）'));
      item5.appendChild(el('div', 'v', fmtNum(v.zhong_jing_d2, 4)));
      box.appendChild(item5);
    }
    if (data && (data.elapsed_ms !== undefined || data.total_ms !== undefined)) {
      var item6 = el('div', 'item');
      item6.appendChild(el('div', 'k', '本次耗时'));
      item6.appendChild(el('div', 'v', costText(data)));
      box.appendChild(item6);
    }
  }

  function renderImages(runId, images) {
    var grid = $('plot-grid');
    clear(grid);
    if (!images.length) {
      grid.appendChild(el('div', 'empty', '本次没有图像。'));
      return;
    }
    for (var i = 0; i < images.length; i++) {
      var img = images[i];
      var card = el('div', 'plot');
      var head = el('div', 'ph');
      head.appendChild(el('span', 'dot ' + (img.ok ? 'ok' : 'bad')));
      head.appendChild(document.createTextNode(img.title || img.key || '图'));
      if (img.ok) {
        head.appendChild(el('span', 'sz', (img.w || '?') + '×' + (img.h || '?')));
        if (img.bytes) { head.appendChild(el('span', 'sz', fmtSize(img.bytes))); }
      } else {
        head.appendChild(el('span', 'tag bad', '未生成'));
      }
      card.appendChild(head);
      if (img.ok && runId) {
        var pv = el('div', 'pv');
        var node = document.createElement('img');
        node.alt = img.title || img.key || '图';
        /* 图取不到时说明原因，别在页面上留一个破图图标：
           服务端只在内存里保留最近几次的图像，过期的 run 就会 404。 */
        node.onerror = (function (host, title) {
          return function () {
            clear(host);
            host.appendChild(el('div', 'fail',
              (title || '图') + ' 加载失败（服务端可能已不再保留这一张）'));
          };
        }(pv, img.title || img.key || '图'));
        node.src = '/api/plot?run=' + encodeURIComponent(runId) +
                   '&key=' + encodeURIComponent(img.key);
        /* 点击放大：鼠标/触屏点，或键盘 Tab 聚焦后按 Enter / 空格。
           legacy 是 myPlot 原样导出那张整图，服务端保留 lw 后也能按高 dpi
           用同一套画法重画，所以同样给放大入口。 */
        node.tabIndex = 0;
        node.setAttribute('role', 'button');
        node.title = '点击放大查看细节';
        node.onclick = makeZoomOpener(runId, img);
        node.onkeydown = makeZoomKeyOpener(runId, img);
        pv.appendChild(node);
        card.appendChild(pv);
      } else {
        card.appendChild(el('div', 'fail', img.error || '该图未生成（原因未知）'));
      }
      grid.appendChild(card);
    }
  }

  /* ------------------------------------------------------------ 放大查看 */

  /* 放大时按这个 dpi 让服务端重渲染 —— 是真高清，不是把 480px 拉伸糊掉 */
  var ZOOM_DPI = 400;      /* 取后端 _DPI_MAX，放大 3-4× 时接近 1:1 像素，不至于糊 */
  var ZOOM_MIN = 1;        /* 1× = 整图适配，先看全貌 */
  var ZOOM_MAX = 8;        /* 8× 足够把一个牙侧拉到能数清像素 */
  var ZOOM_STEP = 1.25;    /* 滚轮一格的放大倍数 */
  var zoomState = null;    /* {overlay, body, img, caption, lastFocus, prevOverflow,
                              scale, tx, ty, base, view, drag, docMove, docUp} */

  function makeZoomOpener(runId, img) {
    return function () { openZoom(runId, img); };
  }

  function makeZoomKeyOpener(runId, img) {
    return function (ev) {
      ev = ev || window.event;
      var k = ev.key || ev.keyCode;
      if (k === 'Enter' || k === ' ' || k === 13 || k === 32) {
        if (ev.preventDefault) { ev.preventDefault(); }
        openZoom(runId, img);
        return false;
      }
    };
  }

  function openZoom(runId, img) {
    if (zoomState) { return; }                 /* 已打开就不重复叠加 */
    var wasBodyOverflow = document.body.style.overflow;
    var lastFocus = document.activeElement;

    var overlay = el('div', 'zoom-mask');      /* 运行时创建，index.html 不动 */
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', (img.title || img.key || '图') + ' 放大查看');

    var bar = el('div', 'zoom-bar');
    bar.appendChild(el('span', 'zoom-title', img.title || img.key || '图'));
    var cap = el('span', 'zoom-cap', '正在加载高清图…');
    bar.appendChild(cap);
    /* 操作提示：藏在条上一点点灰字，不占地方 */
    bar.appendChild(el('span', 'zoom-hint', '滚轮缩放 · 拖动平移 · 双击复位'));

    var close = el('button', 'zoom-close', '×');
    close.type = 'button';
    close.title = '关闭（Esc）';
    close.setAttribute('aria-label', '关闭');
    bar.appendChild(close);

    var body = el('div', 'zoom-body');
    var big = document.createElement('img');
    big.alt = img.title || img.key || '图';
    big.draggable = false;                     /* 否则浏览器抢走拖动去做拖拽保存 */
    body.appendChild(big);

    overlay.appendChild(bar);
    overlay.appendChild(body);
    document.body.appendChild(overlay);

    zoomState = {
      overlay: overlay, body: body, img: big, caption: cap, lastFocus: lastFocus,
      prevOverflow: wasBodyOverflow,
      scale: ZOOM_MIN, tx: 0, ty: 0, base: null, view: null, drag: null,
      docMove: null, docUp: null
    };
    document.body.style.overflow = 'hidden';   /* 锁页面滚动 */

    /* 三种关闭：右上角 ×、点遮罩空白、Esc */
    close.onclick = closeZoom;
    overlay.onclick = function (ev) {
      ev = ev || window.event;
      var t = ev.target || ev.srcElement;
      if (t === overlay) { closeZoom(); }
    };
    document.onkeydown = function (ev) {
      ev = ev || window.event;
      var k = ev.key || ev.keyCode;
      if (k === 'Escape' || k === 'Esc' || 27 === k) {
        if (ev.preventDefault) { ev.preventDefault(); }
        closeZoom();
        return false;
      }
    };

    /* 滚轮缩放：挂 .zoom-body 上（图片在里面，事件冒泡上来）；
       遮罩整块盖住页面，页面滚动已被 body.overflow=hidden 锁住，
       这里再 preventDefault 一次，防某些浏览器把滚轮当翻页/缩放整页。
       两种滚轮事件都接：标准 wheel + 老式 mousewheel。 */
    body.onwheel = onZoomWheel;
    if ('onmousewheel' in body) { body.onmousewheel = onZoomWheel; }
    big.onmousedown = onZoomDown;
    big.ondblclick = onZoomDblClick;
    /* 拖动时指针可能甩到图片外，所以在 document 上兜住 mousemove/mouseup */
    var docMove = function (ev) { onZoomMove(ev); };
    var docUp = function (ev) { onZoomUp(ev); };
    document.addEventListener('mousemove', docMove, false);
    document.addEventListener('mouseup', docUp, false);
    zoomState.docMove = docMove;
    zoomState.docUp = docUp;
    zoomState.body = body;

    var base = '/api/plot?run=' + encodeURIComponent(runId) +
               '&key=' + encodeURIComponent(img.key);
    big.onload = function () {
      var w = big.naturalWidth || 0;
      var h = big.naturalHeight || 0;
      /* 服务端可能拿不到 lw 重画（那一次的图形数据已被新的测算挤掉），这时
         回来的还是标准那张 640×480。只有这一种情况会与列表页尺寸相同，照实
         说明，别让现场以为「点了没反应」。 */
      var same = !!(w && h && img.w === w && img.h === h);
      if (same) {
        cap.textContent = w + '×' + h + '（高清不可用，显示标准清晰度）';
      } else if (w && h) {
        cap.textContent = w + '×' + h + ' · 高清（dpi ' + ZOOM_DPI + '）';
      } else {
        cap.textContent = '高清（dpi ' + ZOOM_DPI + '）';
      }
      /* 换图（含降级回退换 src）后重新量基准尺寸并复位，避免旧 transform 错位 */
      measureZoomBase(zoomState, true);
    };
    big.onerror = function () {
      if (big.getAttribute('data-fallback')) {
        cap.textContent = '高清图加载失败，标准清晰度也不可用';
        return;
      }
      /* 降级：高清失败绝不能留白，回退到列表页那张标准图 */
      big.setAttribute('data-fallback', '1');
      var note = '高清图加载失败，已回退标准清晰度';
      if (img.w && img.h) { note += '（' + img.w + '×' + img.h + '）'; }
      cap.textContent = note;
      big.src = base;
    };
    big.src = base + '&dpi=' + ZOOM_DPI;

    try { close.focus(); } catch (e) {}        /* 焦点进遮罩，键盘可关 */
  }

  /* 把当前 scale/tx/ty 写到图片的 transform 上，并维护 grab/grabbing 光标。
     transform-origin 为图片中心（见 style.css），所以 tx/ty 是相对「适配态中心」的屏幕像素位移。 */
  function applyZoomTransform(st) {
    if (!st || !st.img) { return; }
    var s = st.scale;
    if (s <= ZOOM_MIN + 1e-6) {
      /* 回到 1×：清掉平移，只留纯缩放，避免退出时残留半像素偏移 */
      st.scale = ZOOM_MIN;
      st.tx = 0;
      st.ty = 0;
      st.img.style.transform = '';
    } else {
      st.img.style.transform =
        'translate(' + st.tx + 'px,' + st.ty + 'px) scale(' + s + ')';
    }
    st.img.className = st.scale > ZOOM_MIN + 1e-6 ? 'is-zoomed' : '';
    if (st.drag) { st.img.className += ' is-dragging'; }
  }

  /* 量出「1× 适配态」的图片外框与可视带，作为缩放/平移的基准。
     图片换了 src（含高清失败回退标准图）尺寸会变，所以 onload 里都会重测。 */
  function measureZoomBase(st, reset) {
    if (!st || !st.img) { return; }
    var img = st.img;
    var prev = img.style.transform;
    img.style.transform = '';                  /* 先按适配态量，量完还原 */
    var r = img.getBoundingClientRect();
    st.base = {x: r.left + r.width / 2, y: r.top + r.height / 2,
               w: r.width, h: r.height};
    var o = st.overlay.getBoundingClientRect();
    var bar = st.overlay.firstChild;           /* .zoom-bar */
    var barH = bar && bar.getBoundingClientRect ? bar.getBoundingClientRect().height + 8 : 0;
    /* 可视带 = 遮罩去掉 16px padding 和顶部条 */
    st.view = {w: Math.max(1, o.width - 32), h: Math.max(1, o.height - 32 - barH)};
    img.style.transform = prev;
    if (reset) {
      st.scale = ZOOM_MIN;
      st.tx = 0;
      st.ty = 0;
    }
    applyZoomTransform(st);
  }

  /* 边界策略：图片比可视带小就居中不动；比可视带大就限制平移范围，
     使图片边缘始终盖满可视带（不出现空白缝隙），且不做回弹动画。
     换句话说：能看到图外背景说明这一维还没放大到超出，此时禁止往那一维拖。 */
  function clampZoomPan(st) {
    if (!st.base || !st.view) { return; }
    var s = st.scale;
    var maxX = (st.base.w * s - st.view.w) / 2;
    var maxY = (st.base.h * s - st.view.h) / 2;
    maxX = maxX > 0 ? maxX : 0;
    maxY = maxY > 0 ? maxY : 0;
    if (st.tx > maxX) { st.tx = maxX; }
    if (st.tx < -maxX) { st.tx = -maxX; }
    if (st.ty > maxY) { st.ty = maxY; }
    if (st.ty < -maxY) { st.ty = -maxY; }
  }

  /* 以光标为锚点缩放：光标下那个像素点缩放前后不动，才能顺着细节往下追。 */
  function zoomAt(st, factor, clientX, clientY) {
    if (!st.base) { return; }
    var old = st.scale;
    var next = old * factor;
    if (next < ZOOM_MIN) { next = ZOOM_MIN; }
    if (next > ZOOM_MAX) { next = ZOOM_MAX; }
    if (Math.abs(next - old) < 1e-6) { return; }
    var dx = clientX - st.base.x;
    var dy = clientY - st.base.y;
    var k = next / old;
    /* 屏幕点 = 中心 + t + s*p ，令光标下的 p 不变 ⇒ t' = d - k*(d - t) */
    st.tx = dx - k * (dx - st.tx);
    st.ty = dy - k * (dy - st.ty);
    st.scale = next;
    if (st.scale <= ZOOM_MIN + 1e-6) { st.tx = 0; st.ty = 0; }
    clampZoomPan(st);
    applyZoomTransform(st);
  }

  /* 普通滚轮和 Ctrl+滚轮都当缩放；必须 preventDefault，否则整页跟着滚。 */
  function onZoomWheel(ev) {
    ev = ev || window.event;
    if (!zoomState) { return; }
    if (ev.preventDefault) { ev.preventDefault(); }
    if (ev.stopPropagation) { ev.stopPropagation(); }
    ev.returnValue = false;
    var d = 0;
    if (typeof ev.deltaY === 'number' && ev.deltaY !== 0) {
      d = ev.deltaY;                            /* 标准 wheel：下滚为正 */
    } else if (typeof ev.wheelDelta === 'number') {
      d = -ev.wheelDelta;                       /* 老式 mousewheel：上滚为正，取反对齐 */
    } else if (typeof ev.detail === 'number') {
      d = ev.detail;                            /* DOMMouseScroll */
    }
    if (!d) { return; }
    var factor = d < 0 ? ZOOM_STEP : (1 / ZOOM_STEP);
    var x = typeof ev.clientX === 'number' ? ev.clientX : 0;
    var y = typeof ev.clientY === 'number' ? ev.clientY : 0;
    zoomAt(zoomState, factor, x, y);
  }

  function onZoomDown(ev) {
    ev = ev || window.event;
    var st = zoomState;
    if (!st) { return; }
    if (ev.button !== undefined && ev.button !== 0) { return; }   /* 只认左键 */
    if (st.scale <= ZOOM_MIN + 1e-6) { return; }                  /* 1× 没得拖 */
    st.drag = {x: ev.clientX, y: ev.clientY, tx: st.tx, ty: st.ty};
    applyZoomTransform(st);
    if (ev.preventDefault) { ev.preventDefault(); }               /* 别选中图片 */
    return false;
  }

  function onZoomMove(ev) {
    ev = ev || window.event;
    var st = zoomState;
    if (!st || !st.drag) { return; }
    st.tx = st.drag.tx + (ev.clientX - st.drag.x);
    st.ty = st.drag.ty + (ev.clientY - st.drag.y);
    clampZoomPan(st);
    applyZoomTransform(st);
    if (ev.preventDefault) { ev.preventDefault(); }
  }

  function onZoomUp(ev) {
    ev = ev || window.event;
    var st = zoomState;
    if (!st || !st.drag) { return; }
    st.drag = null;
    applyZoomTransform(st);
  }

  /* 双击复位到 1× 适配态（整图），继续滚轮就能重新放大 */
  function onZoomDblClick(ev) {
    ev = ev || window.event;
    var st = zoomState;
    if (!st) { return; }
    if (ev.preventDefault) { ev.preventDefault(); }
    st.scale = ZOOM_MIN;
    st.tx = 0;
    st.ty = 0;
    st.drag = null;
    applyZoomTransform(st);
  }

  function closeZoom() {
    if (!zoomState) { return; }
    var st = zoomState;
    zoomState = null;
    document.onkeydown = null;
    /* 解绑所有为这次放大挂上的监听，不留全局残留 */
    if (st.docMove) { document.removeEventListener('mousemove', st.docMove, false); }
    if (st.docUp) { document.removeEventListener('mouseup', st.docUp, false); }
    if (st.overlay) {
      st.overlay.onwheel = null;
      st.overlay.onmousewheel = null;
      st.overlay.onclick = null;
    }
    if (st.body) {
      st.body.onwheel = null;
      st.body.onmousewheel = null;
    }
    if (st.img) {
      st.img.onmousedown = null;
      st.img.onmousemove = null;
      st.img.onmouseup = null;
      st.img.ondblclick = null;
      st.img.onload = null;
      st.img.onerror = null;
      st.img.style.transform = '';             /* 清掉 transform，别让状态留到下次 */
    }
    document.body.style.overflow = st.prevOverflow || '';
    if (st.overlay && st.overlay.parentNode) {
      st.overlay.parentNode.removeChild(st.overlay);
    }
    /* 焦点归还刚才那张图，键盘用户不会掉到页面开头 */
    if (st.lastFocus && st.lastFocus.focus) {
      try { st.lastFocus.focus(); } catch (e) {}
    }
  }

  /* ------------------------------------------------------------ 状态 */

  function applySettings(settings) {
    if (!settings) { return; }
    state.settings = settings;
    if (settings.mode) {
      state.mode = settings.mode;
      renderMode();
    }
  }

  /* 页脚一段话里有两拨写者：整页刷新写「设置文件/审计」，轮询写「测算调用」。
     各自只覆盖自己那半，别把对方的字冲掉。 */
  function setFoot(part, text) {
    state.foot = state.foot || {};
    state.foot[part] = text;
    var n = $('foot');
    if (!n) { return; }
    var a = state.foot.path;
    var b = state.foot.stats;
    n.textContent = [a, b].filter(function (x) { return !!x; }).join(' · ');
  }

  function refreshState(silent) {
    api('GET', '/api/state', null, function (err, data) {
      if (err) {
        if (!silent) { setMsg('mode-msg', 'bad', '读取状态失败：' + err.err); }
        setFoot('path', '与服务端失联：' + err.err);
        return;
      }
      applySettings(data.settings || {});
      state.files = data.files || [];
      state.mode = data.mode || state.mode;
      renderMode();
      /* 首次进入才自动取一次目录；之后由用户浏览/刷新按钮驱动，避免刷新状态把当前目录跳回去 */
      if (!state.fs || !state.fs.loaded) {
        loadFs(state.fs ? state.fs.path : null, 'list');
      } else {
        renderFs();
      }
      renderTargets(data.targets);
      renderProdNo(data);
      renderParamSummary(data.effective_params);
      renderHistory(data.history || []);
      $('src-desc').textContent = data.describe || '';
      renderTicker(data);
      setFoot('path', '设置文件 ' + (data.settings_path || '—') +
        ' · 审计 ' + (data.history_path || '—'));
      if (data.last_run_summary && !state.lastRun) {
        $('run-hint').textContent = '最近一次（历史）：' + data.last_run_summary.run_id;
      }
      if (data.last_run_summary) { renderLastRun(data.last_run_summary); }
      /* 首次进页 / 手动点「刷新状态」时，若 ③ 还空着就把上一次结果补上。
         userDriven=true：这是「把当前状态摆正」，不是周期性跟随，
         所以即使 #auto-refresh 关着也要补一次，否则刷新页面 ③ 永远是空的。 */
      followLastRun(data.last_run_summary, true);
    });
  }

  /* ------------------------------------------------------------ 自动刷新 */

  /* 轮询走 t1 的轻量接口 GET /api/status（约 680 字节），不碰 /api/state
     （26KB 且含目录/历史/图，整页重刷会把用户正在看的目录和结果跳走）。
     只更新页头 badge、参数概览、产品编号、底部统计这几处轻量区。 */
  var AUTO_MS = 10000;
  var AUTO_KEY = 'luowen.autoRefresh';

  function autoWanted() {
    var n = $('auto-refresh');
    return !!(n && n.checked);
  }

  function saveAutoPref() {
    try {
      window.localStorage.setItem(AUTO_KEY, autoWanted() ? '1' : '0');
    } catch (e) { /* 隐私模式禁写 localStorage：只是不记忆，不影响刷新 */ }
  }

  function loadAutoPref() {
    var v = null;
    try { v = window.localStorage.getItem(AUTO_KEY); } catch (e) { v = null; }
    var n = $('auto-refresh');
    if (n) { n.checked = (v === null || v === undefined) ? true : (v === '1'); }
  }

  /* uptime 只认 uptime_s；started_at 是进程启动时刻，不拿来算时长。 */
  function renderTicker(data) {
    data = data || {};
    if ($('hdr-plots')) {
      $('hdr-plots').textContent = '图像：' + (data.plots_available ? '可用' : '不可用');
    }
    var n = $('hdr-uptime');
    if (n) {
      var txt = '运行 ' + fmtUptime(data.uptime_s);
      if (data.started_at) { txt += ' · 启动于 ' + data.started_at; }
      n.textContent = txt;
      n.title = '进程已运行时长（uptime_s）；启动于 ' + (data.started_at || '—') +
                ' · Python ' + (data.python || '?');
    }
    var stats = data.engine_stats || {};
    var line = '测算调用 ' + (stats.calls || 0) + ' 次（OK ' + (stats.ok || 0) +
               ' / NG ' + (stats.fail || 0) + '）';
    var ch = data.param_channel;
    if (ch && typeof ch === 'object') {
      line += ' · 参数通道 ' + (ch.bound ? ('已绑定 ' + (ch.bind || '')) : '未绑定');
      if (ch.bound) { line += '（收帧 ' + (ch.param_count || 0) + '）'; }
    }
    setFoot('stats', line);
  }

  function fmtUptime(s) {
    var v = Number(s || 0);
    if (!isFinite(v) || v < 0) { v = 0; }
    if (v < 90) { return Math.round(v) + ' 秒'; }
    if (v < 5400) { return Math.round(v / 60) + ' 分钟'; }
    if (v < 172800) { return (v / 3600).toFixed(1) + ' 小时'; }
    return (v / 86400).toFixed(1) + ' 天';
  }

  /* 一轮轮询：失败静默跳过（不刷红字），busy / 后台标签页也跳过。 */
  function pollOnce() {
    if (state.autoBusy) { return; }
    if (state.busy) { return; }
    if (typeof document !== 'undefined' && document.hidden) { return; }
    state.autoBusy = true;
    api('GET', '/api/status', null, function (err, data) {
      state.autoBusy = false;
      if (err || !data) { return; }        /* 偶发失败不打扰现场 */
      if (data.ok === false) { return; }
      if (data.mode) { state.mode = data.mode; renderMode(); }
      renderProdNo(data);                  /* dzdc.prod_no 是权威字段 */
      renderParamSummary(data.effective_params);
      renderTicker(data);
      /* ③ 区跟着后台测量走：摘要里的 run_id 变了才去取完整结果 */
      followLastRun(data.last_run_summary);
    });
  }

  function scheduleAuto() {
    if (state.autoTimer) { clearTimeout(state.autoTimer); }
    state.autoTimer = null;
    if (!autoWanted()) { return; }
    state.autoTimer = setTimeout(function () {
      state.autoTimer = null;
      pollOnce();                          /* setTimeout 链，上一次没回就不再叠请求 */
      scheduleAuto();
    }, AUTO_MS);
  }

  /* ------------------------------------------------------------ 实时通讯收发 */

  /* 首页 ④ 卡：最近 20 条收发原始帧，独立 3s 链式刷新。
     渲染表体由 comm-view.js 的 window.LWComm.renderCommRows 提供（与设置页同一份），
     这里只管取数与「新行短暂高亮」。守卫沿用 pollOnce 的口径：
     上一次没回跳过、正在测量跳过、后台标签页跳过、失败静默（只在首屏说明一次原因）。 */
  var COMM_MS = 3000;
  var COMM_LIMIT = 20;
  var COMM_HL_MS = 2000;
  var COMM_HL_CLASS = 'comm-new';

  /* 去掉高亮类，保留行上原有的 bad 等 class */
  function commUnhighlight(node) {
    var parts = String((node && node.className) || '').split(/\s+/);
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      if (parts[i] && parts[i] !== COMM_HL_CLASS) { out.push(parts[i]); }
    }
    if (node) { node.className = out.join(' '); }
  }

  function commMaxSeq(rows) {
    var max = 0;
    for (var i = 0; i < rows.length; i++) {
      var s = Number(rows[i] && rows[i].seq);
      if (!isNaN(s) && s > max) { max = s; }
    }
    return max;
  }

  /* 只给「比上次见过的新」的行上高亮，2 秒后撤掉 */
  function commHighlight(box, rows) {
    if (state.commSeq === null) { return; }        /* 首屏不算新行 */
    var tbl = box.getElementsByTagName('table')[0];
    if (!tbl || !tbl.tBodies || !tbl.tBodies.length) { return; }
    var trs = tbl.tBodies[0].rows || [];
    for (var i = 0; i < rows.length && i < trs.length; i++) {
      var seq = Number(rows[i] && rows[i].seq);
      if (isNaN(seq) || seq <= state.commSeq) { continue; }
      var tr = trs[i];
      tr.className = tr.className ? (tr.className + ' ' + COMM_HL_CLASS) : COMM_HL_CLASS;
      (function (node) {
        setTimeout(function () { commUnhighlight(node); }, COMM_HL_MS);
      }(tr));
    }
  }

  function renderCommRowsInto(box, rows, err) {
    if (!box) { return; }
    var lw = window.LWComm;
    if (!lw || !lw.renderCommRows) {
      clear(box);
      box.appendChild(el('div', 'empty', '通讯渲染脚本（comm-view.js）没加载，无法显示收发记录。'));
      return;
    }
    lw.renderCommRows(box, rows, err);
  }

  function loadCommLog() {
    var box = $('comm-box');
    if (!box) { return; }                       /* 页面里没有这张卡：安静退出 */
    if (state.commBusy) { return; }             /* 上一次请求还没回，别叠加 */
    if (state.busy) { return; }                 /* 正在测量：先让节拍走完 */
    if (typeof document !== 'undefined' && document.hidden) { return; }
    state.commBusy = true;
    api('GET', '/api/comm/log?limit=' + COMM_LIMIT, null, function (err, data) {
      state.commBusy = false;
      if (document.hidden) { return; }
      var first = (state.commSeq === null);
      var rows = (data && data.rows) || [];
      if (err || !data || data.ok === false) {
        /* 失败静默：保留上一份渲染；只有首屏才说明一次，避免每 3 秒刷一次红字 */
        if (first) { renderCommRowsInto(box, [], err ? (err.err || '未知错误') : ((data && data.err) || '未知错误')); }
        return;
      }
      renderCommRowsInto(box, rows, null);
      commHighlight(box, rows);
      state.commSeq = commMaxSeq(rows);
    });
  }

  function scheduleComm() {
    if (state.commTimer) { clearTimeout(state.commTimer); }
    state.commTimer = null;
    if (!autoWanted()) { return; }
    state.commTimer = setTimeout(function () {
      state.commTimer = null;
      loadCommLog();                            /* setTimeout 链，不叠请求 */
      scheduleComm();
    }, COMM_MS);
  }

  /* ------------------------------------------------------------ 首页历史窄条 */

  /* 完整历史在独立页 /runs；这里只显示 /api/state 的 last_run_summary。
     形参可以是完整摘要，也可以是本次测量结果（缺 at 时沿用上一次已知时间）。 */
  function renderLastRun(s) {
    var n = $('last-run-text');
    if (!n) { return; }
    var info = state.lastRunInfo || {};
    if (s) {
      if (s.run_id !== undefined) { info.run_id = s.run_id; }
      if (s.ok !== undefined) { info.ok = s.ok; }
      if (s.at) { info.at = s.at; }
      state.lastRunInfo = info;
    }
    if (!info.run_id) {
      n.className = 'runs-bar-text';
      n.textContent = '—（还没有测量记录）';
      return;
    }
    var verdict = info.ok === true ? '合格' : (info.ok === false ? '不合格' : '—');
    n.className = 'runs-bar-text' +
      (info.ok === true ? ' ok' : (info.ok === false ? ' bad' : ''));
    n.textContent = '编号 ' + info.run_id + ' · ' + verdict + (info.at ? ' · ' + info.at : '');
  }

  /* ------------------------------------------------- ③ 区跟随后台测量 */

  /* PLC 触发或后台发起的测量不走本页按钮，③ 区原来只有点了「开始测算」才更新，
     刷新页面还会被清空。这里消费 /api/status 的 last_run_summary（9 项摘要，守 2KB），
     发现 run_id 变了就把这一次的完整结果取回来，交给现成的 renderRun 渲染——
     数值、判定、payload、图像全走同一条渲染路径，不另写一套。

     为什么要两步：摘要里没有 values/payload；而 /api/runs/<id> 的 <id> 是数据库
     数字行 id，不是 run_id 字符串（传 run_id 会 400）。所以先按 run_id 查一次列表
     拿行 id。q= 是子串匹配（见 luowen_store._history_where），必须再比一次
     run_id 精确相等，否则 2026-1 会把 2026-10 也带进来。 */
  var FOLLOW_LIMIT = 20;

  /* 历史详情不带图像元数据（宽/高/字节），但服务端固定渲这几张、key 与标题稳定；
     图本身按 run_id 现取，取不到由 renderImages 的 onerror 兜一句中文。 */
  var IMAGE_TITLES = [
    ['raw', '原始轮廓与峰谷'],
    ['segment', '分析段与牙侧交点'],
    ['flank', '牙侧拟合线与倾角'],
    ['result', '测量结果'],
    ['legacy', '原始数据整图']
  ];

  function renderedRunId() {
    return (state.lastRun && state.lastRun.run_id) ? String(state.lastRun.run_id) : '';
  }

  /* 历史库单条 -> renderRun 吃的结构。err 恒为 null：历史里存的是判定，
     把正常 NG 写成「测量失败」会把现场引去查网络。 */
  function histItemToRun(item, summary) {
    item = item || {};
    var values = (item.values && typeof item.values === 'object') ? item.values : {};
    var images = [];
    for (var i = 0; i < IMAGE_TITLES.length; i++) {
      images.push({ key: IMAGE_TITLES[i][0], title: IMAGE_TITLES[i][1],
                    ok: true, w: 0, h: 0, bytes: 0, url: '' });
    }
    return {
      ok: !!item.ok,
      err: null,
      run_id: item.run_id || (summary && summary.run_id) || '',
      payload: item.payload || '',
      values: values,
      elapsed_ms: item.elapsed_ms,
      detail: '',
      warnings: [],
      images: images
    };
  }

  function markAutoFollowed() {
    var n = $('run-msg');
    if (!n) { return; }
    var note = '（后台自动跟随：不是本页点出来的结果，参数表单没有改动）';
    var cur = n.textContent || '';
    if (cur.indexOf(note) >= 0) { return; }      /* 连续跟随时别叠成一片 */
    n.textContent = cur + '\n' + note;
  }

  /* userDriven=true：来自 /api/state（进页首屏或用户点「刷新状态」），
     属于「把当前状态摆正」而不是周期性刷新，所以不受 #auto-refresh 约束；
     周期性的 /api/status 轮询走 userDriven=false，关掉开关就不再跟随。 */
  function followLastRun(summary, userDriven) {
    if (!summary || !summary.run_id) { return; }
    if (!userDriven && !autoWanted()) { return; }  /* 开关统一管：关了就不跟 */
    if (state.autoRunBusy) { return; }             /* 上一轮取数还没回 */
    if (state.busy) { return; }                    /* 正在手动测算：以手动结果为准 */
    if (typeof document !== 'undefined' && document.hidden) { return; }
    var runId = String(summary.run_id);
    if (runId === renderedRunId()) { return; }     /* 已经在显示这一次 */
    /* 上次查不到（已过期/被删）：别每轮重试；但用户手动点「刷新状态」时
       允许再试一次——那会儿历史库可能已经恢复了。 */
    if (!userDriven && runId === state.autoRunSkip) { return; }
    if (userDriven) { state.autoRunSkip = ''; }
    state.autoRunBusy = true;
    /* 记下取数开始那一刻 ③ 区显示的是哪一次：回来后只有「这期间没被别人换掉」
       才允许重绘。这样既不会用旧摘要盖掉刚点出来的手动结果，
       也不会因为 ③ 里本来挂着另一次旧结果就永远补不上新的。 */
    var startCur = renderedRunId();
    api('GET', '/api/runs?limit=' + FOLLOW_LIMIT + '&q=' + encodeURIComponent(runId), null,
      function (err, data) {
        if (err || !data || data.ok === false) {
          state.autoRunBusy = false;
          state.autoRunSkip = runId;               /* 静默：不刷红字 */
          return;
        }
        var items = data.items || [];
        var hit = null;
        for (var i = 0; i < items.length; i++) {
          if (items[i] && String(items[i].run_id) === runId) { hit = items[i]; break; }
        }
        if (!hit || hit.id === null || hit.id === undefined) {
          state.autoRunBusy = false;
          state.autoRunSkip = runId;               /* 历史里没有这一次（库不可用 / 已清理） */
          return;
        }
        api('GET', '/api/runs/' + encodeURIComponent(String(hit.id)), null,
          function (err2, d2) {
            state.autoRunBusy = false;
            if (err2 || !d2 || d2.ok === false || !d2.item) {
              state.autoRunSkip = runId;
              return;
            }
            /* 取详情这段时间里：用户点了「开始测算」、或 ③ 被别的结果占住
               （手动结果 / 更晚的一次），都不许用这份数据盖回去。
               state.busy → 手动优先；cur 变了 → 期间有人重绘过，让位。 */
            var cur = renderedRunId();
            if (state.busy || cur !== startCur) { return; }
            state.noScroll = true;                 /* 后台跟随不抢滚动位置 */
            try {
              renderRun(histItemToRun(d2.item, summary));
            } finally {
              state.noScroll = false;
            }
            markAutoFollowed();
          });
      });
  }

  function bindAutoRefresh() {
    var n = $('auto-refresh');
    if (!n) { return; }
    loadAutoPref();
    n.onchange = function () {
      saveAutoPref();
      if (autoWanted()) {
        pollOnce();
        loadCommLog();
      } else {
        if (state.autoTimer) {
          clearTimeout(state.autoTimer);
          state.autoTimer = null;
        }
        if (state.commTimer) {
          clearTimeout(state.commTimer);
          state.commTimer = null;
        }
      }
      scheduleAuto();
      scheduleComm();
    };
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) { return; }
      pollOnce();                          /* 回前台立刻补一次 */
      loadCommLog();
      scheduleAuto();
      scheduleComm();
    }, false);
    scheduleAuto();
    loadCommLog();                         /* 首屏直接取一次，不等 3 秒 */
    scheduleComm();
  }

  /* ------------------------------------------------------------ 事件绑定 */

  function bind() {
    var inputs = document.getElementsByName('mode');
    for (var i = 0; i < inputs.length; i++) {
      inputs[i].onclick = function () { switchMode(this.value); };
    }
    $('btn-refresh').onclick = function () { refreshState(false); };
    $('file-filter').oninput = function () { renderFs(); };
    $('btn-fs-go').onclick = function () { loadFs($('fs-dir').value, 'list'); };
    $('btn-fs-refresh').onclick = function () {
      loadFs((state.fs && state.fs.path) || $('fs-dir').value, 'list');
    };
    $('btn-fs-up').onclick = function () {
      var cur = (state.fs && state.fs.path) || $('fs-dir').value;
      var up = (state.fs && state.fs.parent) || pathParent(cur);
      if (!up) {
        setMsg('fs-msg', 'warn', '已经是顶层了，没有更上一级。');
        return;
      }
      loadFs(up, 'list');
    };
    $('btn-fs-roots').onclick = function () { loadFs(null, 'roots'); };
    $('fs-dir').onkeydown = function (e) {
      var k = e.keyCode || e.which;
      if (k === 13) { loadFs($('fs-dir').value, 'list'); }
    };
    $('btn-probe').onclick = probe;
    $('btn-measure').onclick = measure;
    $('btn-hist').onclick = loadHistory;
  }

  function boot() {
    bind();
    /* 自动刷新（页头开关统一管两条链）与通讯卡：任一节点缺失都不该拦住首屏状态 */
    try { bindAutoRefresh(); } catch (e) {}
    refreshState(false);
  }

  /* 供自检脚本核对（_uicheck/_t21v_home.js 会读它） */
  if (typeof window !== 'undefined') {
    window.__homePage = {
      state: state,
      refreshState: refreshState,
      renderValues: renderValues,
      renderRun: renderRun,
      renderParamSummary: renderParamSummary,
      pollOnce: pollOnce,
      followLastRun: followLastRun,
      renderedRunId: renderedRunId
    };
  }

  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    setTimeout(boot, 0);
  } else {
    document.addEventListener('DOMContentLoaded', boot, false);
  }
})();
