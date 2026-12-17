/* luowen_ui 测量历史独立页（/runs）前端逻辑
 *
 * 从 app.js 的「④ 测量历史」整块搬来，节点 id 与首页原有的一一对应：
 *   #runs-result / #runs-since / #runs-until / #runs-q / #runs-limit /
 *   #btn-runs-refresh / #runs-msg / #runs-hint / #runs-wide /
 *   #runs-table / #btn-runs-prev / #runs-page / #btn-runs-next / #runs-detail
 * 只依赖现有后端接口，不新增路由：
 *   GET /api/runs?page&limit&result&q&since&until   列表 + 计数
 *   GET /api/runs/<数字 id>                          单条详情
 *   GET /api/plot?run=<run_id>&key=<raw|segment|flank|result>  详情里的 4 张图
 *
 * 兼容性优先：ES5 语法 + XMLHttpRequest（现场浏览器可能是老版 IE/Chrome），
 * 不使用 ES6 之后的新语法与新接口，也不引任何外部库。
 */
(function () {
  'use strict';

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

  /* XHR 封装：统一成 cb(errObj, data)。
     服务端返回 HTTP 200 但体内 ok:false 时仍把 data 交回去，由调用方按 ok 判断。 */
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

  /* ------------------------------------------------------------ 常量 */

  var RUNS_LIMIT_DEFAULT = 50;
  var RUNS_LIMITS = [20, 50, 100];
  /* 与首页共用同一个键：在首页勾过「显示全部列」，到这里还是那个偏好 */
  var RUNS_WIDE_KEY = 'luowen.runsWide';

  /* 列表列定义。窄表默认显示时间、产品型号、判定、探针读数和三项直径；其余测量项
     （牙高差/螺距/三个牙型角/来源）点「查看」在详情里是全的，
     需要横向比对时勾「显示全部列」再展开。 */
  var RUNS_COLS = [
    { key: 'ts', label: '时间', cls: 'mono', always: true },
    { key: 'product_model', label: '产品型号', cls: 'mono', always: true },
    { key: 'result', label: '判定', always: true },
    { key: 'tan_zhen', label: '探针读数 (mm)', num: 4, always: true },
    { key: 'luo_di_gao', label: '小径', num: 4, always: true },
    { key: 'luo_zhong_gao_reported', label: '中径', num: 4, always: true },
    { key: 'luo_ding_gao', label: '大径', num: 4, always: true },
    { key: 'luo_gao_cha', label: '牙高差', num: 4 },
    { key: 'luo_jianju', label: '螺距', num: 4 },
    { key: 'jiajiao1', label: 'J1', num: 3 },
    { key: 'jiajiao2', label: 'J2', num: 3 },
    { key: 'jiajiao3', label: 'J3', num: 3 },
    { key: 'source', label: '来源' }
  ];
  var RUNS_IMG_KEYS = [
    ['raw', '原始轮廓与峰谷'],
    ['segment', '分析段与牙侧交点'],
    ['flank', '牙侧拟合线与倾角'],
    ['result', '测量结果']
  ];
  var RUNS_DETAIL_ROWS = [
    ['luo_di_gao', '小径', 'mm', 4],
    ['luo_zhong_gao_reported', '中径(上报)', 'mm', 4],
    ['luo_ding_gao', '大径', 'mm', 4],
    ['luo_gao_cha', '牙高差', 'mm', 4],
    ['luo_jianju', '螺距', 'mm', 4],
    ['jiajiao1', 'J1 牙型角', '°', 3],
    ['jiajiao2', 'J2 牙型角', '°', 3],
    ['jiajiao3', 'J3 牙型角', '°', 3],
    ['pitch', '螺距参数 pitch', 'mm', 4],
    ['tan_zhen', '探针读数 (tanZhen)', 'mm', 4],
    ['lei_xin', 'LeiXin 类型', '', 1]
  ];

  var runsState = {
    page: 1,
    pages: 1,
    total: 0,
    items: [],
    loading: false,
    detailId: null,
    timer: null,         /* 关键字输入的防抖句柄 */
    wide: null           /* null = 还没读，读一次后是 true/false */
  };

  /* ------------------------------------------------------------ 筛选参数 */

  /* 读输入控件的值（节点不存在时给默认值，不抛） */
  function runsInputVal(id, dflt) {
    var n = $(id);
    if (!n || n.value === undefined || n.value === null) { return dflt; }
    var s = String(n.value);
    return s === '' ? dflt : s;
  }

  function runsLimit() {
    var n = Number(runsInputVal('runs-limit', RUNS_LIMIT_DEFAULT));
    for (var i = 0; i < RUNS_LIMITS.length; i++) {
      if (RUNS_LIMITS[i] === n) { return n; }
    }
    return RUNS_LIMIT_DEFAULT;
  }

  /* type=date 在老浏览器里可能给空串或非标准值，只认 YYYY-MM-DD */
  function runsDate(id) {
    var s = runsInputVal(id, '');
    if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) { return ''; }
    return s;
  }

  function runsQueryUrl(page) {
    var q = ['page=' + page, 'limit=' + runsLimit()];
    var result = runsInputVal('runs-result', 'all');
    if (result !== 'ok' && result !== 'ng') { result = 'all'; }
    q.push('result=' + result);
    var since = runsDate('runs-since');
    if (since) { q.push('since=' + encodeURIComponent(since)); }
    var until = runsDate('runs-until');
    if (until) { q.push('until=' + encodeURIComponent(until)); }
    var kw = runsInputVal('runs-q', '');
    if (kw) { q.push('q=' + encodeURIComponent(kw)); }
    return '/api/runs?' + q.join('&');
  }

  function runsOkFlag(it) {
    if (!it) { return false; }
    if (it.ok === true) { return true; }
    if (it.result === null || it.result === undefined) { return false; }
    return String(it.result).toUpperCase() === 'OK';
  }

  /* ------------------------------------------------------------ 列表 */

  function loadRuns(page) {
    if (!$('runs-table')) { return; }          /* 页面里没有历史区：安静退出 */
    if (runsState.loading) { return; }         /* 上一个请求还没回，别叠加 */
    var p = Number(page);
    if (!p || p < 1 || isNaN(p)) { p = 1; }
    runsState.loading = true;
    setMsg('runs-msg', 'info', '正在读取测量历史…');
    api('GET', runsQueryUrl(p), null, function (err, data) {
      runsState.loading = false;
      if (err) {
        setMsg('runs-msg', 'warn', '读取测量历史失败：' + (err.err || '未知错误') +
               '（可点「查询」重试）');
        return;
      }
      renderRuns(data || {}, p);
    });
  }

  function renderRuns(data, wantPage) {
    var items = data.items || [];
    var pages = Number(data.pages);
    if (isNaN(pages) || pages < 1) { pages = 1; }
    var cur = Number(data.page);
    if (isNaN(cur) || cur < 1) { cur = wantPage; }
    if (isNaN(cur) || cur < 1) { cur = 1; }
    if (cur > pages) { cur = pages; }
    var total = Number(data.total);
    if (isNaN(total) || total < 0) { total = items.length; }

    runsState.items = items;
    runsState.page = cur;
    runsState.pages = pages;
    runsState.total = total;

    renderRunsTable(items);
    renderRunsPager(cur, pages, total);
    renderRunsStats(data.stats, data.retention_days);

    if (data.ok === false) {
      setMsg('runs-msg', 'warn', '历史库暂不可用：' + (data.err || '未知原因') +
             '（修好库后点「查询」重试）');
    } else if (!items.length) {
      setMsg('runs-msg', 'info', '当前筛选条件下没有记录。');
    } else {
      setMsg('runs-msg', 'ok', '已加载第 ' + cur + ' 页，本页 ' + items.length + ' 条。');
    }
  }

  /* 「显示全部列」的勾选状态。localStorage 拿不到（隐私模式/DOM 桩）就按默认窄表 */
  function runsWideOn() {
    if (runsState.wide !== null && runsState.wide !== undefined) {
      return !!runsState.wide;
    }
    var on = false;
    try {
      on = window.localStorage.getItem(RUNS_WIDE_KEY) === '1';
    } catch (e) { on = false; }
    runsState.wide = on;
    return on;
  }

  function setRunsWide(on) {
    runsState.wide = !!on;
    try {
      window.localStorage.setItem(RUNS_WIDE_KEY, on ? '1' : '0');
    } catch (e) { /* 存不下不影响本次显示 */ }
    var box = $('runs-wide');
    if (box) { box.checked = !!on; }
  }

  /* 当前要显示的列：窄表只留 always，宽表给全 13 列 */
  function runsVisibleCols() {
    var wide = runsWideOn();
    var cols = [];
    for (var i = 0; i < RUNS_COLS.length; i++) {
      if (wide || RUNS_COLS[i].always) { cols.push(RUNS_COLS[i]); }
    }
    return cols;
  }

  /* 把勾选框对齐到真实状态（刷新/首次绑定都要走一遍） */
  function syncRunsWideBox() {
    var box = $('runs-wide');
    if (box) { box.checked = runsWideOn(); }
  }

  function renderRunsTable(items) {
    var table = $('runs-table');
    if (!table) { return; }
    clear(table);
    var cols = runsVisibleCols();
    /* 窄表 7 个数据列加操作列可在工控屏一屏放下，
       留横向滚动条反而要多拖一下才能看到操作列。 */
    table.className = 'runs-table' + (runsWideOn() ? '' : ' narrow');
    var thead = el('thead');
    var hr = el('tr');
    for (var h = 0; h < cols.length; h++) {
      hr.appendChild(el('th', cols[h].num !== undefined ? 'num' : '',
                        cols[h].label));
    }
    hr.appendChild(el('th', null, '操作'));
    thead.appendChild(hr);
    table.appendChild(thead);

    var tb = el('tbody');
    if (!items.length) {
      var tr0 = el('tr');
      var td0 = el('td', 'empty', '暂无历史记录');
      td0.colSpan = cols.length + 1;
      tr0.appendChild(td0);
      tb.appendChild(tr0);
      table.appendChild(tb);
      syncRunsWideBox();
      return;
    }
    for (var i = 0; i < items.length; i++) {
      tb.appendChild(runsRow(items[i], cols));
    }
    table.appendChild(tb);
    syncRunsWideBox();
  }

  /* 一行历史。只有末尾「查看」按钮挂点击，数值列点了不展开 */
  function runsRow(it, cols) {
    var v = (it && it.values) || {};
    var list = cols || runsVisibleCols();
    var tr = el('tr');
    for (var i = 0; i < list.length; i++) {
      tr.appendChild(runsCell(list[i], it, v));
    }

    var tdBtns = el('td');
    var btn = el('button', 'small', '查看');
    btn.type = 'button';
    btn.title = '展开这一条的详情';
    btn.onclick = makeRunsViewOpener(it ? it.id : null);
    tdBtns.appendChild(btn);
    tr.appendChild(tdBtns);
    return tr;
  }

  /* 单元格分派：判定列带 tag 颜色，其余按 num/mono/原文输出 */
  function runsCell(col, it, v) {
    if (col.key === 'result') { return runsResultCell(it); }
    if (col.key === 'ts') {
      return el('td', 'mono', (it && (it.ts_local || it.ts_utc)) || '—');
    }
    if (col.key === 'product_model') {
      var model = v && v.product_model;
      return el('td', 'mono',
                model === null || model === undefined || model === ''
                  ? '—' : String(model));
    }
    if (col.key === 'source') {
      return el('td', null, (it && it.source) || '—');
    }
    return el('td', 'num', fmtNum(v[col.key], col.num));
  }

  function runsResultCell(it) {
    var okFlag = runsOkFlag(it);
    var label;
    if (it && it.result !== null && it.result !== undefined && it.result !== '') {
      label = String(it.result);
    } else {
      label = okFlag ? 'OK' : 'NG';
    }
    var td = el('td');
    td.appendChild(el('span', okFlag ? 'tag-ok' : 'tag-ng', label));
    return td;
  }

  function makeRunsViewOpener(id) {
    return function () { openRunsDetail(id); };
  }

  function renderRunsPager(cur, pages, total) {
    var lab = $('runs-page');
    if (lab) { lab.textContent = '第 ' + cur + ' / ' + pages + ' 页（共 ' + total + ' 条）'; }
    var prev = $('btn-runs-prev');
    if (prev) { prev.disabled = cur <= 1; }
    var next = $('btn-runs-next');
    if (next) { next.disabled = cur >= pages; }
  }

  /* 合格/不合格计数与保留天数放在标题 hint 上，不跟提示条抢地方 */
  function renderRunsStats(stats, retentionDays) {
    var hint = $('runs-hint');
    if (!hint) { return; }
    var s = stats || {};
    var ok = Number(s.ok);
    var ng = Number(s.ng);
    if (isNaN(ok)) { ok = 0; }
    if (isNaN(ng)) { ng = 0; }
    var parts = ['合格 ' + ok + ' · 不合格 ' + ng];
    var rd = Number(retentionDays);
    if (!isNaN(rd) && rd > 0) { parts.push('保留最近 ' + rd + ' 天'); }
    hint.textContent = parts.join(' · ');
  }

  /* ------------------------------------------------------------ 详情 */

  function openRunsDetail(id) {
    var box = $('runs-detail');
    if (!box) { return; }
    if (id === null || id === undefined || id === '') { return; }
    runsState.detailId = id;
    box.className = 'runs-detail';
    clear(box);
    box.appendChild(el('div', 'empty', '正在读取该条详情…'));
    api('GET', '/api/runs/' + encodeURIComponent(String(id)), null, function (err, data) {
      if (runsState.detailId !== id) { return; }     /* 期间又点了别的行：丢弃旧响应 */
      if (err) {
        renderRunsDetailError(err.err || '未知错误');
        return;
      }
      if (!data || data.ok === false) {
        renderRunsDetailError((data && data.err) || '服务端没有返回该条记录');
        return;
      }
      renderRunsDetail(data.item || {});
    });
  }

  function renderRunsDetailError(text) {
    var box = $('runs-detail');
    if (!box) { return; }
    box.className = 'runs-detail';
    clear(box);
    var head = el('div', 'rd-head');
    head.appendChild(el('div', 'rd-title', '读取详情失败'));
    head.appendChild(runsCloseButton());
    box.appendChild(head);
    box.appendChild(el('div', 'msg warn', '读取详情失败：' + text));
  }

  function runsCloseButton() {
    var close = el('button', 'small', '关闭详情');
    close.type = 'button';
    close.id = 'btn-runs-detail-close';
    close.onclick = closeRunsDetail;
    return close;
  }

  function closeRunsDetail() {
    runsState.detailId = null;
    var box = $('runs-detail');
    if (!box) { return; }
    clear(box);
    box.className = 'hidden';
  }

  function renderRunsDetail(item) {
    var box = $('runs-detail');
    if (!box) { return; }
    box.className = 'runs-detail';
    clear(box);
    if (!item) {
      box.appendChild(el('div', 'empty', '没有取到该条记录。'));
      return;
    }
    var v = item.values || {};
    var okFlag = runsOkFlag(item);

    var head = el('div', 'rd-head');
    var title = el('div', 'rd-title');
    title.appendChild(document.createTextNode(
      '编号 ' + (item.run_id || '—') + ' · ' + ((item.ts_local || item.ts_utc) || '—') + ' '));
    title.appendChild(el('span', okFlag ? 'tag-ok' : 'tag-ng', okFlag ? 'OK' : 'NG'));
    if (item.seq !== null && item.seq !== undefined) {
      title.appendChild(document.createTextNode(' · 序号 ' + item.seq));
    }
    head.appendChild(title);
    head.appendChild(runsCloseButton());
    box.appendChild(head);

    var meta = ['耗时 ' + fmtNum(item.elapsed_ms, 1) + ' ms',
                '取数来源 ' + (item.source || '—')];
    if (item.station) { meta.push('工位 ' + item.station); }
    if (item.part_no) { meta.push('件号 ' + item.part_no); }
    box.appendChild(el('div', 'rd-meta', meta.join(' · ')));

    var pathText = (item.path === null || item.path === undefined || item.path === '')
      ? '—' : String(item.path);
    box.appendChild(el('div', 'rd-path', '文件路径：' + pathText));

    box.appendChild(runsDetailTable(v));
    box.appendChild(runsEachLine(v.ok_each));

    box.appendChild(el('div', 'rd-h', '图像'));
    appendRunsImages(box, item);
  }

  function runsDetailTable(v) {
    var wrap = el('div', 'rd-table-wrap');
    var table = el('table', 'rd-table');
    var tb = el('tbody');
    for (var i = 0; i < RUNS_DETAIL_ROWS.length; i++) {
      var row = RUNS_DETAIL_ROWS[i];
      var tr = el('tr');
      tr.appendChild(el('th', null, row[1]));
      var td = el('td', 'num');
      td.appendChild(el('span', null, fmtNum(v[row[0]], row[3])));
      if (row[2]) { td.appendChild(el('span', 'unit', ' ' + row[2])); }
      tr.appendChild(td);
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    wrap.appendChild(table);
    return wrap;
  }

  function runsEachLine(each) {
    var wrap = el('div', 'rd-each');
    wrap.appendChild(el('div', 'rd-each-k', '分项判定（8 位）'));
    var line = el('div', 'rd-each-v');
    if (!each || !each.length) {
      line.appendChild(el('span', 'rd-muted', '—'));
    } else {
      for (var i = 0; i < each.length; i++) {
        var pass = Number(each[i]) === 1;
        line.appendChild(el('span', pass ? 'tag-ok' : 'tag-ng',
                            '#' + (i + 1) + ' ' + (pass ? 'OK' : 'NG')));
      }
    }
    wrap.appendChild(line);
    return wrap;
  }

  /* 4 张图各自独立：某张 404 只在该卡里显示一行灰字，不影响其它图 */
  function appendRunsImages(box, item) {
    var runId = (item && item.run_id) ? String(item.run_id) : '';
    var grid = el('div', 'rd-imgs');
    for (var i = 0; i < RUNS_IMG_KEYS.length; i++) {
      var key = RUNS_IMG_KEYS[i][0];
      var title = RUNS_IMG_KEYS[i][1];
      var card = el('div', 'rd-img');
      card.appendChild(el('div', 'rd-img-hd', title));
      var body = el('div', 'rd-img-body');
      if (!runId) {
        body.appendChild(el('div', 'rd-img-note', '该条记录没有编号（run_id 为空），不请求图片。'));
      } else {
        var img = document.createElement('img');
        img.alt = title;
        img.onerror = makeRunsImgFail(body);
        img.src = '/api/plot?run=' + encodeURIComponent(runId) +
                  '&key=' + encodeURIComponent(key);
        body.appendChild(img);
      }
      card.appendChild(body);
      grid.appendChild(card);
    }
    box.appendChild(grid);
  }

  function makeRunsImgFail(body) {
    return function () {
      if (!body) { return; }
      clear(body);
      body.appendChild(el('div', 'rd-img-note',
        '该次测算的图片未留存（服务端只保留最近 8 次测算的图形数据）'));
    };
  }

  /* ------------------------------------------------------------ 事件 */

  function bindRuns() {
    var btn = $('btn-runs-refresh');
    if (btn) { btn.onclick = function () { loadRuns(1); }; }
    var limit = $('runs-limit');
    if (limit) { limit.onchange = function () { loadRuns(1); }; }
    var result = $('runs-result');
    if (result) { result.onchange = function () { loadRuns(1); }; }
    /* 筛选条件一律「改了就查」：日期选完立即查，关键字输入防抖 300ms 后查，
       回车仍旧立即查。同区三种控件三种生效方式会让现场以为筛选没生效。 */
    var since = $('runs-since');
    if (since) { since.onchange = function () { loadRuns(1); }; }
    var until = $('runs-until');
    if (until) { until.onchange = function () { loadRuns(1); }; }
    function runsDebounce() {
      if (runsState.timer) { clearTimeout(runsState.timer); }
      runsState.timer = setTimeout(function () {
        runsState.timer = null;
        loadRuns(1);
      }, 300);
    }
    var q = $('runs-q');
    if (q) {
      q.oninput = runsDebounce;
      q.onkeydown = function (ev) {
        ev = ev || window.event || {};
        var k = ev.keyCode || ev.which;
        if (k === 13) {
          if (runsState.timer) { clearTimeout(runsState.timer); runsState.timer = null; }
          loadRuns(1);
        }
      };
    }
    var prev = $('btn-runs-prev');
    if (prev) {
      prev.onclick = function () {
        if (runsState.page > 1) { loadRuns(runsState.page - 1); }
      };
    }
    var next = $('btn-runs-next');
    if (next) {
      next.onclick = function () {
        if (runsState.page < runsState.pages) { loadRuns(runsState.page + 1); }
      };
    }
    /* 宽表开关只影响渲染，不重新请求：勾了立刻把当前页摊成全列，
       不用再点一次「查询」等一轮网络往返。 */
    var wide = $('runs-wide');
    if (wide) {
      wide.onchange = function () {
        setRunsWide(!!wide.checked);
        renderRunsTable(runsState.items);
      };
    }
    syncRunsWideBox();
    loadRuns(1);
  }

  function boot() {
    /* 历史页的初始化失败不该留下一个空白页还不说原因 */
    try {
      bindRuns();
    } catch (e) {
      setMsg('runs-msg', 'bad', '页面初始化失败：' + e);
    }
  }

  /* 供自检脚本核对 */
  if (typeof window !== 'undefined') {
    window.__runsPage = {
      state: runsState,
      loadRuns: loadRuns,
      renderRunsTable: renderRunsTable,
      openRunsDetail: openRunsDetail,
      closeRunsDetail: closeRunsDetail
    };
  }

  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    setTimeout(boot, 0);
  } else {
    document.addEventListener('DOMContentLoaded', boot, false);
  }
})();
