/* 螺纹检测 · 设置与通讯测试页（/config）
 *
 * 只依赖现有后端接口，不新增路由：
 *   GET  /api/state              settings / schema / targets / effective_params /
 *                                param_channel / comm 摘要 / comm_protocol / http_csv_last
 *   POST /api/settings           保存一段（network / algo）
 *   POST /api/param              手工下发参数帧
 *   POST /api/comm/send          发一帧
 *   POST /api/comm/clear         清空收发日志
 *   GET  /api/comm/log?limit=N   收发日志
 *   POST /api/dzdc/query         C10 查询参数
 *   POST /api/dzdc/upload        C11 上传结果
 *   POST /api/http/csv-test      真发一次 HTTP 取数（不测量、不写缓存）
 *
 * 目标运行环境：Python 3.6 内嵌浏览器，原生 ES5（用 Promise-free 的回调写法）。
 */
(function () {
  'use strict';

  /* ============================================================ 基础工具 */

  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.textContent = String(text); }
    return n;
  }

  function clear(node) {
    if (!node) { return; }
    while (node.firstChild) { node.removeChild(node.firstChild); }
  }

  /* 状态提示区：kind = info|ok|bad|warn。role=status + aria-live 已在 HTML 里，
     这里只保证「颜色」与「文字」同时出现（不能只靠颜色传达失败）。 */
  var KIND_PREFIX = { ok: '成功：', bad: '失败：', warn: '注意：', info: '' };

  function setMsg(id, kind, text) {
    var node = $(id);
    if (!node) { return; }
    node.className = 'msg ' + (kind || 'info');
    node.textContent = (KIND_PREFIX[kind] || '') + (text || '');
  }

  function fmtNum(v, digits) {
    if (v === null || v === undefined || v === '') { return '—'; }
    var n = Number(v);
    if (!isFinite(n)) { return String(v); }
    return n.toFixed(digits === undefined ? 4 : digits);
  }

  /* XHR 封装：统一成 cb(errObj, data)。errObj = {status, err}
   * 服务端返回 HTTP 200 但体内 ok:false 时，仍然把 data 交回去，
   * 由调用方按 ok 判断——不能只看 HTTP 状态码。 */
  function api(method, path, body, cb) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = 30000;
    var payload = null;
    if (body !== null && body !== undefined) {
      payload = JSON.stringify(body);
      xhr.setRequestHeader('Content-Type', 'application/json; charset=utf-8');
    }
    function done() {
      var data = null;
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch (e) {
        data = null;
      }
      if (xhr.status === 200) {
        if (data && data.err && data.ok === undefined) {
          cb({ status: 200, err: data.err }, data);
        } else {
          cb(null, data);
        }
        return;
      }
      var why = (data && data.err) ? data.err
                                  : ('HTTP ' + xhr.status + '（响应无法解析）');
      cb({ status: xhr.status, err: why }, data);
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState === 4) { done(); }
    };
    xhr.ontimeout = function () {
      cb({ status: 0, err: '请求超时（30 秒），服务端没有响应' }, null);
    };
    xhr.onerror = function () {
      cb({ status: 0, err: '连不上本地服务（服务是否还在运行？）' }, null);
    };
    xhr.send(payload);
  }

  /* ============================================================ 全局状态 */

  var SET_BUTTONS = ['btn-save-network', 'btn-save-algo',
                     'btn-default-network', 'btn-default-algo',
                     'btn-param-send', 'btn-param-sample',
                     'btn-dzdc-save-prod', 'btn-dzdc-query', 'btn-dzdc-upload',
                     'btn-comm-send', 'btn-comm-sample', 'btn-comm-refresh',
                     'btn-comm-clear', 'btn-http-test'];

  var state = {
    schema: [],
    settings: { network: {}, algo: {} },
    targets: {},
    grpOpen: {},        /* 'section:group' → true/false；win_ 组默认不展开 */
    fields: {},         /* section → {key: input} */
    dirty: {},
    defaulted: {},      /* section → true：本段表单被「恢复默认」填过，保存时要记进审计原因 */
    tab: 'settings',
    busy: false,
    commLimit: 50,
    dzdcProdDirty: false
  };

  var SECTIONS = ['network', 'algo'];

  function setBusy(on) {
    state.busy = !!on;
    for (var i = 0; i < SET_BUTTONS.length; i++) {
      var b = $(SET_BUTTONS[i]);
      if (b) { b.disabled = !!on; }
    }
  }

  /* ============================================================ 标签页 */

  var TABS = ['settings', 'channel', 'comm'];

  function tabFromHash() {
    var h = String((window.location && window.location.hash) || '').replace(/^#/, '');
    for (var i = 0; i < TABS.length; i++) {
      if (TABS[i] === h) { return h; }
    }
    return 'settings';
  }

  /* 切换标签：只动 hidden 与 aria-selected，不重建 DOM，
     所以切走再切回来，未保存的输入仍在（也有脏标记兜底）。 */
  function setTab(name, writeHash) {
    var t = 'settings';
    for (var i = 0; i < TABS.length; i++) {
      if (TABS[i] === name) { t = name; }
    }
    state.tab = t;
    for (var j = 0; j < TABS.length; j++) {
      var key = TABS[j];
      var panel = $('panel-' + key);
      var btn = $('tab-btn-' + key);
      var on = (key === t);
      if (panel) { panel.hidden = !on; }
      if (btn) {
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
        btn.className = on ? 'tab on' : 'tab';
      }
    }
    if (writeHash && window.location && window.location.hash !== '#' + t) {
      try {
        window.location.hash = t;
      } catch (e) { /* 老浏览器/桩环境下不致命 */ }
    }
  }

  function bindTabs() {
    for (var i = 0; i < TABS.length; i++) {
      (function (name) {
        var btn = $('tab-btn-' + name);
        if (!btn) { return; }
        btn.onclick = function () { setTab(name, true); };
      }(TABS[i]));
    }
    if (window.addEventListener) {
      window.addEventListener('hashchange', function () {
        setTab(tabFromHash(), false);
      }, false);
    }
  }

  /* ============================================================ 1 参数设置 */

  function rowsOf(section) {
    var out = [];
    for (var i = 0; i < state.schema.length; i++) {
      if (state.schema[i].section === section) { out.push(state.schema[i]); }
    }
    return out;
  }

  /* hidden:true 的已废弃字段（peer.sensor_ip / peer.sensor_port）不渲染：
     不进 state.fields → 既不会被当成「清空」提交，也不会被恢复默认写脏。 */
  function renderableRows(section) {
    var all = rowsOf(section);
    var out = [];
    for (var i = 0; i < all.length; i++) {
      if (all[i].hidden === true) { continue; }
      out.push(all[i]);
    }
    return out;
  }

  function valueOf(section, key, dflt) {
    var sec = state.settings[section];
    if (sec && sec[key] !== undefined) { return sec[key]; }
    return dflt;
  }

  function isWindowKey(key) {
    return String(key || '').indexOf('win_') === 0;
  }

  function renderSchema() {
    renderSection('network');
    renderSection('algo');
  }

  function renderSection(section) {
    var box = $('fields-' + section);
    if (!box) { return; }
    clear(box);
    state.fields[section] = {};
    var rows = renderableRows(section);
    if (!rows.length) {
      box.appendChild(el('div', 'empty', '没有可编辑的参数（服务端未下发 schema）。'));
      return;
    }
    var order = [];
    var groups = {};
    for (var i = 0; i < rows.length; i++) {
      var gid = rows[i].group || section;
      if (!groups[gid]) {
        groups[gid] = { label: rows[i].group_label || '', rows: [] };
        order.push(gid);
      }
      groups[gid].rows.push(rows[i]);
    }
    for (var gi = 0; gi < order.length; gi++) {
      var g = order[gi];
      box.appendChild(renderGroup(section, g, groups[g].label, groups[g].rows));
    }
  }

  /* 一个分组 = <details class="grp"><summary>组名（n 项）</summary>…</details>
   * 24 个 win_* 公差窗口组默认折叠：现场最常改的是通讯/几何参数，
   * 窗口一次没下发就整片判 NG，不该在页面顶部占满屏。
   * 展开状态存 state.grpOpen，切标签页/保存后重建 DOM 都不会跳回默认。 */
  function renderGroup(section, gid, label, rows) {
    var d = document.createElement('details');
    d.className = 'grp';
    d.setAttribute('data-section', section);
    d.setAttribute('data-group', gid);
    var key = section + ':' + gid;
    var winGroup = String(gid).indexOf('win_') === 0;
    /* 默认值：非窗口组展开，窗口组折叠；用户手动开/关过就按记录来 */
    if (state.grpOpen[key] === undefined) {
      d.open = !winGroup;
    } else {
      d.open = !!state.grpOpen[key];
    }
    if (winGroup) { d.setAttribute('data-window-group', '1'); }
    d.addEventListener('toggle', function () {
      state.grpOpen[key] = !!d.open;
    });

    var s = el('summary', null, (label || gid) + '（' + rows.length + ' 项）');
    d.appendChild(s);

    var grid = el('div', 'grp-grid');
    for (var i = 0; i < rows.length; i++) {
      grid.appendChild(renderField(section, rows[i]));
    }
    d.appendChild(grid);
    return d;
  }

  /* 每个字段：label[for] 指向输入框（不拿 placeholder 当标签），
     help 里把「留空 = 未下发 = 判 NG」写清楚。 */
  function renderField(section, row) {
    var wrap = el('div', 'field');
    if (row.key === 'http.url' || row.key === 'http.password') {
      wrap.className = 'field span2';
    }
    var inputId = 'fld-' + section + '-' + String(row.key).replace(/[^A-Za-z0-9_]/g, '-');
    var lab = el('label', null, row.label || row.key);
    lab.setAttribute('for', inputId);
    if (row.unit) { lab.appendChild(el('span', 'unit', ' ' + row.unit)); }
    wrap.appendChild(lab);

    var input;
    var cur = valueOf(section, row.key, row.default);
    if (row.type === 'bool') {
      input = document.createElement('select');
      var o1 = el('option', null, '开（1）'); o1.value = '1';
      var o0 = el('option', null, '关（0）'); o0.value = '0';
      input.appendChild(o1);
      input.appendChild(o0);
      input.value = (cur === true || cur === 1 || cur === '1' ||
                     cur === 'true' || cur === '是') ? '1' : '0';
    } else {
      input = document.createElement('input');
      input.type = (row.secret ? 'password' : (row.type === 'str' ? 'text' : 'number'));
      if (row.type === 'float') { input.step = 'any'; }
      if (row.type === 'int') { input.step = '1'; }
      if (row.min !== null && row.min !== undefined) { input.min = row.min; }
      if (row.max !== null && row.max !== undefined) { input.max = row.max; }
      if (cur === null || cur === undefined) { cur = ''; }
      input.value = String(cur);
      if (row.secret) {
        input.placeholder = (String(cur) === '***')
          ? '已设置（留 *** 表示不修改）' : '未设置';
        input.autocomplete = 'new-password';
      }
    }
    input.id = inputId;
    input.addEventListener('input', function () { markDirty(section); });
    input.addEventListener('change', function () { markDirty(section); });
    wrap.appendChild(input);

    var helps = [];
    /* 去掉 help 末尾自带的句号/分号再拼：schema 里有的 help 结尾带「。」，
       直接 join('；') 会渲染成「…界面保存值。；范围 0.2 ~ 20 mm」多一个分号。 */
    if (row.help) { helps.push(String(row.help).replace(/[。；;，,]+$/, '')); }
    if (isWindowKey(row.key)) {
      /* schema 里已经带「上限留空表示尚未下发，该项判 NG」，这里再兜一句
         更直白的：一眼看出留空不是「不限」而是「判 NG」。 */
      if (String(row.key).indexOf('_comp') < 0) {
        helps.push('留空 = 未下发 = 该项直接判 NG（不是 0，也不是不限）');
      } else {
        helps.push('留空按 0 处理（补偿不参与判定）');
      }
    }
    if (row.min !== null && row.min !== undefined &&
        row.max !== null && row.max !== undefined) {
      helps.push('范围 ' + row.min + ' ~ ' + row.max + (row.unit ? ' ' + row.unit : ''));
    }
    if (row.secret) { helps.push('密码不回显：显示 *** 表示已配置。'); }
    if (helps.length) {
      wrap.appendChild(el('span', 'help', helps.join('；')));
    }
    state.fields[section][row.key] = input;
    return wrap;
  }

  function markDirty(section) {
    state.dirty[section] = true;
    var d = $('sec-' + section);
    if (d) { d.setAttribute('data-dirty', '1'); }
  }

  function clearDirty(section) {
    state.dirty[section] = false;
    var d = $('sec-' + section);
    if (d) { d.removeAttribute('data-dirty'); }
  }

  /* 收集一段的待保存值。hidden 行与 win_* 之外一律按类型转换。 */  function collect(section, skipWindows) {
    var out = {};
    var rows = rowsOf(section);
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (row.hidden === true) { continue; }
      if (skipWindows && isWindowKey(row.key)) { continue; }
      var input = state.fields[section] && state.fields[section][row.key];
      if (!input) { continue; }
      var raw = input.value;
      if (row.secret && (raw === '***' || raw === '')) { continue; }
      if (row.type === 'bool') {
        out[row.key] = (raw === '1');
      } else if (row.type === 'int' || row.type === 'float') {
        if (String(raw).replace(/\s/g, '') === '') { continue; }
        out[row.key] = Number(raw);
      } else {
        out[row.key] = raw;
      }
    }
    return out;
  }

  /* 恢复默认：win_* 一律跳过。
   * 这些键的 default 是 null（= 未下发），填进去再保存等于把现场配好的
   * 公差窗口整片清空 —— 下一次测量会全部判 NG。所以窗口保持原样不动，
   * 只把其它字段填成默认值，并明确告诉人「窗口没动」。 */
  function fillDefaults(section) {
    var rows = renderableRows(section);
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (isWindowKey(row.key)) { continue; }
      var input = state.fields[section] && state.fields[section][row.key];
      if (!input) { continue; }
      if (row.secret) {
        input.value = (valueOf(section, row.key, '') === '***') ? '***' : '';
        continue;
      }
      if (row.type === 'bool') {
        input.value = (row.default === true || row.default === 1 ||
                       row.default === '1') ? '1' : '0';
      } else {
        input.value = (row.default === null || row.default === undefined)
          ? '' : String(row.default);
      }
    }
    markDirty(section);
    state.defaulted[section] = true;
    var base = '已把「' + (section === 'network' ? '通讯' : '算法') +
      '」表单填成默认值，点保存才会生效。';
    var winTotal = countWindowRows();
    if (winTotal) {
      /* 不管当前是哪一段都提示一遍：窗口是全页共享的，人在通讯页点恢复默认
         也可能以为「全部恢复」，这里必须说清楚窗口没被碰。 */
      base += '公差窗口（' + winTotal + ' 项）保持未配置（清空即判 NG），' +
              '如需默认值请手工填写。';
      setMsg('set-msg', 'warn', base);
    } else {
      setMsg('set-msg', 'info', base);
    }
  }

  function countWindowRows() {
    var n = 0;
    for (var i = 0; i < state.schema.length; i++) {
      if (isWindowKey(state.schema[i].key)) { n++; }
    }
    return n;
  }

  /* 保存：本段 + 另一段未保存的改动一起提交，避免随后的重建表单把它们吞掉。 */
  function saveSection(section, isDefault) {
    /* 调用方没显式说「是不是恢复默认」时，按本段表单是否被恢复默认填过来判断，
       这样审计里一定能看出这次保存来自「恢复默认」而不是普通手改。 */
    var isDefaulted = (isDefault === undefined || isDefault === null)
      ? !!state.defaulted[section] : !!isDefault;
    var ops = [];
    var reasonNode = $('set-reason');
    var opNode = $('set-operator');
    var reason = (reasonNode && reasonNode.value) || '';
    var operator = (opNode && opNode.value) || '';

    ops.push({
      section: section,
      values: collect(section),
      reason: isDefaulted ? ('恢复默认：' + (reason || '界面一键恢复'))
                          : (reason || '界面修改参数')
    });
    for (var i = 0; i < SECTIONS.length; i++) {
      var other = SECTIONS[i];
      if (other === section || !state.dirty[other]) { continue; }
      var ov = collect(other);
      if (!ov || !keysOf(ov).length) { continue; }
      ops.push({ section: other, values: ov, reason: reason || '界面修改参数' });
    }
    ops = ops.filter(function (o) { return o.values && keysOf(o.values).length; });
    if (!ops.length) {
      setMsg('set-msg', 'info', '没有需要保存的改动。');
      return;
    }

    setBusy(true);
    setMsg('set-msg', 'info', '正在保存' + (ops.length > 1 ? '（含另一段未保存的改动）' : '') + '…');
    var changedAll = [];
    var errs = [];
    var idx = 0;

    function step() {
      if (idx >= ops.length) {
        finish();
        return;
      }
      var op = ops[idx];
      idx++;
      api('POST', '/api/settings', {
        section: op.section, values: op.values,
        reason: op.reason, operator: operator
      }, function (err, data) {
        if (err) {
          errs.push(op.section + '：' + ((data && data.err) || err.err));
        } else if (data && data.ok === false) {
          errs.push(op.section + '：' + (data.err || '未知错误'));
        } else {
          changedAll = changedAll.concat((data && data.changed) || []);
          if (data && data.settings) { state.settings = data.settings; }
          if (data && data.targets) { state.targets = data.targets; }
          clearDirty(op.section);
          state.defaulted[op.section] = false;
        }
        step();
      });
    }

    function finish() {
      setBusy(false);
      if (errs.length) {
        setMsg('set-msg', 'bad', errs.join('；'));
        return;
      }
      var txt = changedAll.length ? ('已保存 ' + changedAll.length + ' 项改动。')
                                  : '已提交，服务端没有值变化。';
      setMsg('set-msg', 'ok', txt);
      renderSchema();
      refreshState(true);
    }

    step();
  }

  function keysOf(obj) {
    var out = [];
    for (var k in obj) {
      if (Object.prototype.hasOwnProperty.call(obj, k)) { out.push(k); }
    }
    return out;
  }

  /* ============================================================ 2 参数通道 */

  function kvItem(box, key, val, sub, cls) {
    var item = el('div', 'item' + (cls ? ' ' + cls : ''));
    item.appendChild(el('div', 'k', key));
    var v = el('div', 'v', val === undefined || val === null || val === '' ? '—' : String(val));
    if (sub) { v.appendChild(el('small', null, ' ' + sub)); }
    /* 长文本（错误原因、策略轨迹这类几百字的）不能塞进网格格子：
       .kv 是 minmax(150px,1fr) 自动分栏，一格里塞长句会被挤成细长条、
       文字竖着堆，整块高度爆炸。改成占满一行、降字号，正常换行。 */
    var textLen = String(val === undefined || val === null ? '' : val).length +
                  String(sub || '').length;
    if (textLen > 48) { item.className += ' full'; v.className += ' long'; }
    item.appendChild(v);
    box.appendChild(item);
    return item;
  }

  function srcText(d) {
    d = d || {};
    if (d.source_text) { return String(d.source_text); }
    var kind = d.source_kind;
    if (kind === 'dzdc') { return '上位机 C10 下发的参数'; }
    if (kind === 'page') { return '页面手动下发的参数'; }
    if (kind === 'udp') { return 'PLC 经 UDP 下发的参数'; }
    return '界面保存的算法参数';
  }

  var WINDOW_ROWS = [
    ['luoDiGao', '小径', 'mm'],
    ['luoZhongGao', '中径', 'mm'],
    ['luoDingGao', '大径', 'mm'],
    ['luoGaoCha', '牙高差', 'mm'],
    ['luoJianju', '螺距', 'mm'],
    ['luoJiajiao1', '牙型角1', '°'],
    ['luoJiajiao2', '牙型角2', '°'],
    ['luoJiajiao3', '牙型角3', '°']
  ];

  function renderParamChannel(ch) {
    var box = $('param-chan');
    if (!box) { return; }
    clear(box);
    ch = ch || {};
    var ls = ch.listener || {};
    if (ch.listener === undefined) {
      kvItem(box, 'UDP 参数监听', '未知', '服务端未返回 param_channel（后端版本偏旧）', 'warn');
    } else {
      kvItem(box, 'UDP 参数监听', ls.bound ? '已绑定' : '未绑定', ls.bind || '',
             ls.bound ? 'ok' : 'bad');
      if (!ls.bound && ls.last_error) {
        kvItem(box, '绑定失败原因', ls.last_error, '', 'bad');
      }
      kvItem(box, '参数帧 / 触发帧',
             (ls.param_count || 0) + ' / ' + (ls.trigger_count || 0),
             '丢弃 ' + (ls.reject_count || 0) + ' 帧');
    }
    var snap = ch.snapshot || null;
    if (snap && snap.at_text) {
      kvItem(box, '最近一次参数下发', snap.at_text, '', 'ok');
    }
    var trig = ch.trigger;
    if (trig && trig.at_text) {
      kvItem(box, '最近一次触发', trig.at_text,
             trig.ok === false ? (trig.err || '失败') : '已触发一次测量',
             trig.ok === false ? 'bad' : 'ok');
    }
  }

  function renderEffective(d) {
    var box = $('param-eff');
    if (!box) { return; }
    clear(box);
    if (!d) {
      kvItem(box, '生效参数', '未知', '服务端未返回 effective_params（后端版本偏旧）', 'warn');
      return;
    }
    kvItem(box, '参数来源', srcText(d),
           d.source === 'udp' ? 'UDP 最近下发优先' : '', d.missing && d.missing.length ? 'warn' : '');
    if (d.missing_text) {
      kvItem(box, '缺失窗口', d.missing_text, '对应分项将判 NG', 'bad');
    } else {
      kvItem(box, '缺失窗口', '无', '8 组窗口齐全', 'ok');
    }
    var algo = d.algo || {};
    var ks = keysOf(algo);
    if (ks.length) {
      kvItem(box, '算法参数', ks.length + ' 项', ks.slice(0, 6).join('、') +
             (ks.length > 6 ? ' …' : ''));
    }
  }

  /* 算法参数段顶部的「当前计算口径」条。

     C10 / UDP 下发的参数会盖过页面保存值参与计算（后端 merge_algo 口径）。
     现场看到的必须是「正在算的那套数」，不能是「上次保存的那套数」——
     否则界面写 1.6、实际按 C10 的 1.2 判，谁也没法从屏幕上发现。
     syncAlgoInputs() 负责把生效值回填进输入框，这里只说明来源与差异。
     只读展示：不进 state.fields，也不参与 collect / save。 */
  function renderAlgoEffective(eff) {
    var box = $('algo-eff');
    if (!box) { return; }
    clear(box);
    if (!eff) {
      box.appendChild(el('div', 'eff-banner warn',
        '后端未返回生效参数，无法显示当前计算口径（服务端版本偏旧）。'));
      return;
    }
    var kind = eff.source_kind || eff.source;
    var banner = el('div', 'eff-banner' + (kind === 'page' ? '' : ' warn'));
    banner.appendChild(el('span', 'eff-src', '当前计算口径：' + srcText(eff)));

    /* 只报「页面保存值 ≠ 实际计算值」的项。回填之后输入框里已经是生效值，
       所以这里比的是 state.settings 的保存值，不是输入框的显示值。 */
    var algo = eff.algo || {};
    var rows = renderableRows('algo');
    var pageAlgo = state.settings.algo || {};
    var diffs = [];
    for (var i = 0; i < rows.length; i++) {
      var key = rows[i].key;
      if (isWindowKey(key)) { continue; }
      var effV = algo[key];
      if (effV === undefined || effV === null) { continue; }
      var pageV = pageAlgo[key];
      if (pageV !== undefined && pageV !== null &&
          Number(pageV) === Number(effV)) { continue; }
      diffs.push((rows[i].label || key) + ' 保存 ' + fmtNum(pageV, 4) +
                 ' → 实际 ' + fmtNum(effV, 4));
    }

    /* 只有「一份快照都没有」才是「按页面保存值计算」。
       source_kind === 'page' 还包括「在本页手动下发过参数帧」——那时
       source 已经是 'udp'、实际按那份帧算，再写「都没有下发」就自相矛盾。 */
    if (eff.source !== 'udp') {
      banner.appendChild(el('span', 'eff-note',
        'C10 / PLC 都没有下发参数，按页面保存值计算，下面的输入框就是本次用的数。'));
    } else if (diffs.length) {
      banner.appendChild(el('span', 'eff-note',
        '输入框已按下发值刷新（浅蓝底），共 ' + diffs.length + ' 项与页面保存值不同：' +
        diffs.join('；') + '。点「保存算法参数」会把这套数写进页面配置；' +
        '不保存则本次只用、下次仍按旧配置。'));
    } else {
      banner.appendChild(el('span', 'eff-note',
        '下发值与页面保存值一致，输入框里的数就是本次计算用的数。'));
    }
    box.appendChild(banner);
  }

  /* 把「实际参与计算的值」写进算法段的输入框。

     用户口径（m16297 第 4 项）：jianju 走 C10 查询、查到的值要更新到界面；
     查不到才用界面值兜底。后端已经把 C10 值并进计算口径（merge_algo），
     但输入框一直只显示页面保存值——同一屏上「显示 1.6、实际按 1.2 算」，
     现场无从察觉。这里把生效值回填到输入框，让看到的数就是正在算的数。

     两条纪律：
     ① 不写 state.settings（那是「保存值」）。回填只改 DOM，必须点
        「保存算法参数」才会持久化——查一次 C10 不该偷偷改掉现场配置。
     ② 本段有未保存改动时不回填，否则会把人手刚敲的数覆盖掉。 */
  function syncAlgoInputs(eff) {
    if (!eff || !state.fields.algo) { return 0; }
    if (state.dirty.algo) { return 0; }
    var algo = eff.algo || {};
    var rows = renderableRows('algo');
    var n = 0;
    for (var i = 0; i < rows.length; i++) {
      var key = rows[i].key;
      if (isWindowKey(key)) { continue; }
      var effV = algo[key];
      if (effV === undefined || effV === null) { continue; }
      var input = state.fields.algo[key];
      if (!input || input.type === 'checkbox') { continue; }
      if (String(input.value) === String(effV)) {
        input.classList.remove('from-eff');
        input.removeAttribute('title');
        continue;
      }
      input.value = String(effV);
      input.classList.add('from-eff');
      input.title = '该值来自' + srcText(eff) + '，点「保存算法参数」才会写进页面配置';
      n++;
    }
    return n;
  }

  /* 8 组窗口：缺一组就把那一行标红并写明「未下发 → NG」，
     不只靠颜色——文字本身就说明了结论。 */
  function renderWindows(d) {
    var box = $('param-wins');
    if (!box) { return; }
    clear(box);
    d = d || {};
    var wins = d.windows || {};
    var missing = {};
    var ms = d.missing || [];
    for (var i = 0; i < ms.length; i++) { missing[ms[i]] = true; }

    var table = el('table', 'win-table');
    var thead = el('thead');
    var hr = el('tr');
    var heads = [['参数', ''], ['上限', 'num'], ['下限', 'num'], ['补偿', 'num'], ['状态', '']];
    for (var h = 0; h < heads.length; h++) {
      var th = el('th', heads[h][1] || null, heads[h][0]);
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    table.appendChild(thead);

    var tb = el('tbody');
    for (var r = 0; r < WINDOW_ROWS.length; r++) {
      var field = WINDOW_ROWS[r][0];
      var label = WINDOW_ROWS[r][1];
      var unit = WINDOW_ROWS[r][2];
      var up = wins['win_' + field + '_upper'];
      var lo = wins['win_' + field + '_lower'];
      var cp = wins['win_' + field + '_comp'];
      var lack = !!missing[field];
      var tr = el('tr', lack ? 'miss' : '');
      tr.appendChild(el('td', null, label + '（' + unit + '）'));
      tr.appendChild(el('td', 'num', fmtNum(up, 4)));
      tr.appendChild(el('td', 'num', fmtNum(lo, 4)));
      tr.appendChild(el('td', 'num', fmtNum(cp === undefined || cp === null ? 0 : cp, 4)));
      var td = el('td', lack ? 'lack' : null,
                  lack ? '未下发 → NG' : '已下发');
      tr.appendChild(td);
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    box.appendChild(table);
    box.appendChild(el('div', 'hint',
      '窗口优先取 UDP 下发值；UDP 没给该组时才用页面保存值。上限或下限缺一即判 NG。'));
  }

  /* 与 luowen_comm.sample('param') 同源的一段参数帧 */
  var PARAM_SAMPLE = 'K,1;1.6,6,2,0.19,1;' +
    '300.5,-300.5,0.25;300.5,-300.5,0.25;300.5,-300.5,0.25;' +
    '180.0,-180.0,0.05;1.7,-1.7,0.05;' +
    '29.5,-29.5,0.03;29.5,-29.5,0.03;29.5,-29.5,0.03';

  function sendParamFrame() {
    var node = $('param-frame');
    if (!node) { return; }
    var text = (node.value || '').trim();
    if (!text) {
      setMsg('param-msg', 'warn', '请先粘贴一段参数帧（形如：帧头;4.0,3,5,0.02,1;77,71,7.001;…）');
      return;
    }
    setBusy(true);
    setMsg('param-msg', 'info', '正在下发参数帧…');
    api('POST', '/api/param', { payload: text }, function (err, data) {
      setBusy(false);
      if (err) {
        setMsg('param-msg', 'bad', '下发失败：' + ((data && data.err) || err.err));
        return;
      }
      if (data && data.ok === false) {
        setMsg('param-msg', 'bad', '下发失败：' + (data.err || '参数帧解析失败'));
        return;
      }
      var miss = (data && data.missing_text) || '';
      var snap = data && data.snapshot;
      var n = (snap && snap.windows) ? keysOf(snap.windows).length : 0;
      if (miss) {
        setMsg('param-msg', 'warn',
               '已收到参数帧：' + n + ' 组窗口；' + miss + '；对应分项将判 NG');
      } else {
        setMsg('param-msg', 'ok', '已收到参数帧：' + n + ' 组窗口全部完整，页面与计算已同步');
      }
      if (data && data.effective_params) { renderEffective(data.effective_params); }
      refreshState(true);
    });
  }

  /* ============================================================ 3A DZDC */

  var C11_CODES = {
    OK: '上位机已接收测量结果',
    '001': '报文格式错误',
    '002': '报文处理异常'
  };

  function c11CodeText(code) {
    if (!code) { return ''; }
    var s = C11_CODES[String(code).toUpperCase()];
    return s ? (String(code) + ' · ' + s) : String(code);
  }

  function renderDzdcRaw(rawReq, rawResp) {
    var box = $('dzdc-raw-box');
    if (!box) { return; }
    clear(box);
    if (!rawReq && !rawResp) { return; }
    if (rawReq) {
      box.appendChild(el('div', 'raw-h', '原始请求'));
      box.appendChild(el('pre', 'payload', String(rawReq)));
    }
    if (rawResp) {
      box.appendChild(el('div', 'raw-h', '原始回帧'));
      box.appendChild(el('pre', 'payload', String(rawResp)));
    }
  }

  function renderDzdc(p) {
    var box = $('dzdc-sum');
    if (!box) { return; }
    clear(box);
    if (!p) {
      kvItem(box, '上位机链路', '未知', '服务端未返回 comm_protocol（后端版本偏旧）', 'warn');
      renderDzdcRaw('', '');
      return;
    }
    if (p.enabled === false) {
      kvItem(box, '上位机链路', '已关闭', p.last_error || 'DZDC 未启用（dzdc.enabled=0）', 'bad');
      kvItem(box, '协议', 'C10 / C11', 'TCP 短连接，正文以 @#$ 收尾');
    } else {
      kvItem(box, '上位机链路', '已连接配置',
             p.addr || ((p.host || '') + ':' + (p.port || '')), 'ok');
      kvItem(box, '协议', p.protocol || 'C10 / C11 over TCP (DZDC)',
             '短连接 · 超时 ' + (p.timeout_s === null || p.timeout_s === undefined
                                 ? '—' : p.timeout_s + ' 秒'));
      kvItem(box, '产品编号', p.prod_no || '—', 'C10/C11 都带这个号');
      if (p.last_error) { kvItem(box, '最近错误', '有', p.last_error, 'bad'); }
    }

    var inp = $('dzdc-prod');
    if (inp && !state.dzdcProdDirty && !state.busy) {
      inp.value = p.prod_no ? String(p.prod_no) : '';
    }

    var last = $('dzdc-last');
    if (!last) { return; }
    clear(last);
    var lq = p.last_query || null;
    var lu = p.last_upload || null;
    dzdcLastItem(last, 'C10 查询', lq, false);
    dzdcLastItem(last, 'C11 上传', lu, true);
  }

  function dzdcLastItem(box, key, rec, codeLabel) {
    if (!rec) {
      kvItem(box, key, '还没有', '本次启动以来没试过');
      return;
    }
    var ok = rec.ok !== false;
    var val = ok ? (codeLabel ? ('OK（' + (rec.code || '—') + '）') : 'OK') : '失败';
    var sub = (rec.at_text || rec.at || '');
    var why = rec.detail || rec.err || '';
    if (ok && rec.code && codeLabel) {
      why = c11CodeText(rec.code) + (why ? ' · ' + why : '');
    }
    if (why) { sub = sub ? (sub + ' · ' + why) : why; }
    if (!ok && rec.code) { sub = sub + ' · 响应码 ' + c11CodeText(rec.code); }
    kvItem(box, key, val, sub, ok ? 'ok' : 'bad');
  }

  function checkProdNo(v) {
    var s = String(v || '').trim();
    if (!s) { return '产品编号不能为空'; }
    if (s.length > 32) { return '产品编号最长 32 个字符'; }
    if (s.indexOf(';') >= 0) { return '产品编号不能包含分号（;）'; }
    if (s.indexOf('@#$') >= 0) { return '产品编号不能包含 @#$（那是报文结束符）'; }
    return '';
  }

  function dzdcProd() {
    var n = $('dzdc-prod');
    return n ? String(n.value || '').trim() : '';
  }

  function saveDzdcProd() {
    var v = dzdcProd();
    var bad = checkProdNo(v);
    if (bad) {
      setMsg('dzdc-msg', 'warn', bad + '，本次未保存。');
      return;
    }
    setBusy(true);
    setMsg('dzdc-msg', 'info', '正在保存产品编号…');
    api('POST', '/api/settings', {
      section: 'network', values: { 'comm.prod_no': v },
      reason: '设置页保存产品编号', operator: ''
    }, function (err, data) {
      setBusy(false);
      if (err) {
        setMsg('dzdc-msg', 'bad', '保存失败：' + ((data && data.err) || err.err));
        return;
      }
      if (data && data.ok === false) {
        setMsg('dzdc-msg', 'bad', '保存失败：' + (data.err || '未知错误'));
        return;
      }
      state.dzdcProdDirty = false;
      setMsg('dzdc-msg', 'ok', '产品编号已保存：' + v);
      refreshState(true);
    });
  }

  /* C10 查询 / C11 上传：都要把 ok=false 的 err 原文摆出来，
     并把原始请求 / 回帧整段显示（现场靠这个逐字节核对）。
     okTail(d) 可选：查询成功/失败后再拼一句「参数有没有生效」，
     因为 C10 查到的值会直接进计算口径，光显示「查询成功」现场看不出来。 */
  function dzdcCall(path, body, msgId, label, okTail) {
    setBusy(true);
    setMsg(msgId, 'info', '正在' + label + '…');
    api('POST', path, body, function (err, data) {
      setBusy(false);
      var d = data || {};
      if (err && d.raw_response === undefined && d.raw_request === undefined) {
        setMsg(msgId, 'bad', label + '失败：' + ((d && d.err) || err.err));
        renderDzdcRaw('', '');
        return;
      }
      renderDzdcRaw(d.raw_request || '', d.raw_response || '');
      var tail = okTail ? (okTail(d) || '') : '';
      if (d.ok === false) {
        setMsg(msgId, 'bad', label + '失败：' +
               (d.err || '上位机返回失败但未给出原因') + tail);
      } else if (d.applied === false) {
        setMsg(msgId, 'warn', label + '成功' +
               (d.prod_no ? '（产品编号 ' + d.prod_no + '）' : '') + tail);
      } else {
        setMsg(msgId, 'ok', label + '成功' +
               (d.prod_no ? '（产品编号 ' + d.prod_no + '）' : '') + tail);
      }
      refreshState(true);
    });
  }

  /* C10 回帧里带的是算法参数 + 8 组公差窗口，落进快照后就直接参与计算，
     所以必须告诉现场「这次按哪套参数算」。拿不到就让页面保存值接管。 */
  function dzdcAppliedText(d) {
    if (!d || d.enabled === false) { return ''; }
    if (d.applied) {
      var eff = d.effective || {};
      var algo = eff.algo || {};
      var bits = [];
      if (algo.jianju !== undefined && algo.jianju !== null) {
        bits.push('jianju=' + fmtNum(algo.jianju, 4));
      }
      if (algo.cutD !== undefined && algo.cutD !== null) {
        bits.push('cutD=' + algo.cutD);
      }
      if (algo.numL !== undefined && algo.numL !== null) {
        bits.push('numL=' + algo.numL);
      }
      return '；参数已按 C10 生效' +
             (bits.length ? '（' + bits.join('、') + '）' : '');
    }
    if (d.applied_warn) { return '；' + d.applied_warn; }
    return '';
  }

  function dzdcQuery() {
    dzdcCall('/api/dzdc/query', { prod_no: dzdcProd() || undefined },
             'dzdc-msg', 'C10 查询参数', dzdcAppliedText);
  }

  function dzdcUpload() {
    dzdcCall('/api/dzdc/upload', { prod_no: dzdcProd() || undefined },
             'dzdc-msg', 'C11 上传结果');
  }

  /* ============================================================ 3B 裸帧 */

  var COMM_SAMPLE = 'K,1,20261103001;4.0,3,5,0.02,1';

  function commTargets() { return state.targets || {}; }

  function syncCommTarget() {
    var sel = $('comm-target');
    var host = $('comm-host');
    var port = $('comm-port');
    if (!sel) { return; }
    var t = sel.value;
    var key = t;
    if (t === 'sensor' && commTargets().dzdc) { key = 'dzdc'; }
    var ep = commTargets()[key] || [];
    if (t === 'custom') {
      if (host) { host.disabled = false; }
      if (port) { port.disabled = false; }
      return;
    }
    if (host) {
      host.disabled = true;
      host.value = ep.length ? ep[0] : '';
      host.placeholder = ep.length ? ep[0] : '（未配置）';
    }
    if (port) {
      port.disabled = true;
      port.value = ep.length ? ep[1] : '';
      port.placeholder = ep.length ? String(ep[1]) : '（未配置）';
    }
  }

  function onCommTargetChange() {
    syncCommTarget();
    var sel = $('comm-target');
    var tr = $('comm-transport');
    if (sel && tr) {
      /* PLC 走 UDP，上位机 DZDC 走 TCP：默认必须对得上 */
      tr.value = sel.value === 'dzdc' ? 'tcp' : 'udp';
    }
  }

  function commReplyViaText(d, reply) {
    d = d || {};
    var via = d.reply_via || (reply && reply.via) || '';
    if (via === 'socket') { return '对端直接回给发送端口'; }
    if (via === 'listener') { return '从本机监听端口收到'; }
    return '';
  }

  /* 方向文案与 comm-view.js 共用一份，避免同一条记录两种说法 */
  function commDirText(d) {
    return window.LWComm ? window.LWComm.commDirText(d) : (d === 'out' ? '发送' : '接收');
  }

  function renderComm(sum) {
    var box = $('comm-sum');
    if (!box) { return; }
    clear(box);
    sum = sum || {};
    if (sum.enabled === false) {
      kvItem(box, '通讯调试', '不可用', sum.reason || '', 'bad');
      return;
    }
    if (sum.entries === undefined) {
      kvItem(box, '通讯调试', '未知', '服务端未返回 comm 摘要（后端版本偏旧）', 'warn');
      return;
    }
    kvItem(box, '收发日志', (sum.entries || 0) + ' 条', '上限 200 条，最早的自动淘汰');
    kvItem(box, '发送 / 接收', (sum.sent || 0) + ' / ' + (sum.recv || 0),
           '其中回帧 ' + (sum.replies || 0) + ' 条');
    if (sum.last_error) { kvItem(box, '最近错误', '有', sum.last_error, 'bad'); }
    var last = sum.last;
    if (last) {
      kvItem(box, '最近一帧', commDirText(last.direction) + ' ' + (last.bytes || 0) + ' 字节',
             (last.at_text || '') + ' · ' + (last.addr || '') + (last.v1 ? ' · v1 帧' : ''),
             last.ok === false ? 'bad' : 'ok');
    }
  }

  function renderCommLog(data) {
    renderCommRows($('comm-log-box'), (data && data.rows) || [], data && data.err);
  }

  /* 收发日志表格由 /static/comm-view.js（window.LWComm）统一渲染，
     首页「通讯收发记录」卡片与本页共用同一份表头与行内 class。 */
  function renderCommRows(box, rows, err) {
    if (!window.LWComm) { return; }
    window.LWComm.renderCommRows(box, rows, err);
  }

  function loadCommLog() {
    api('GET', '/api/comm/log?limit=' + state.commLimit, null, function (err, data) {
      if (err) {
        renderCommLog({ rows: [], err: (data && data.err) || err.err });
        return;
      }
      renderComm(data && data.summary);
      renderCommLog(data);
    });
  }

  function clearCommLog() {
    setMsg('comm-msg', 'info', '正在清空收发日志…');
    api('POST', '/api/comm/clear', {}, function (err, data) {
      if (err) {
        setMsg('comm-msg', 'bad', '清空失败：' + ((data && data.err) || err.err));
        return;
      }
      if (data && data.ok === false) {
        setMsg('comm-msg', 'bad', '清空失败：' + (data.err || '未知错误'));
        return;
      }
      setMsg('comm-msg', 'ok', '收发日志已清空');
      loadCommLog();
    });
  }

  function renderCommLast(d) {
    var box = $('comm-last');
    if (!box) { return; }
    clear(box);
    d = d || {};
    kvItem(box, '发送', (d.bytes || 0) + ' 字节 → ' + (d.addr || '—'),
           String(d.transport || '').toUpperCase() +
           (d.target ? ' · 目标 ' + d.target : ''));
    kvItem(box, '耗时', (d.elapsed_ms || 0) + ' ms',
           d.reply ? ('回帧 ' + (d.reply.bytes || 0) + ' 字节')
                   : ('已等 ' + (d.waited_ms || 0) + ' ms'));
    var reply = d.reply || null;
    if (reply) {
      var viaText = commReplyViaText(d, reply);
      kvItem(box, '回帧来源', viaText || '已收到回帧（来源未标注）',
             viaText ? '' : '服务端未返回回帧来源（后端版本偏旧）', 'ok');
    } else {
      kvItem(box, '回帧来源', '未收到回帧',
             d.reply_err ? ('等回帧时报错：' + d.reply_err)
                         : (d.reply_hint || ''), 'warn');
    }
  }

  function sendComm() {
    var payloadNode = $('comm-payload');
    var text = ((payloadNode && payloadNode.value) || '').trim();
    if (!text) {
      setMsg('comm-msg', 'warn', '请先填写要发送的正文（勾了 v1 帧封装时只填正文，不带帧头）。');
      return;
    }
    var sel = $('comm-target');
    var target = sel ? sel.value : 'plc';
    var body = {
      payload: text,
      target: target === 'custom' ? 'plc' : target,
      wrap: $('comm-wrap') ? !!$('comm-wrap').checked : true,
      receive: $('comm-receive') ? !!$('comm-receive').checked : true,
      wait_ms: Number(($('comm-wait') || {}).value || 800)
    };
    var trNode = $('comm-transport');
    if (trNode) { body.transport = trNode.value; }
    var viaNode = $('comm-reply-via');
    body.reply_via = (viaNode && viaNode.value) ? viaNode.value : 'auto';
    if (target === 'custom') {
      var h = ($('comm-host') || {}).value || '';
      var p = ($('comm-port') || {}).value || '';
      if (!h) {
        setMsg('comm-msg', 'warn', '自定义地址要先填 IP（端口填 0 表示用默认）。');
        return;
      }
      body.host = h;
      body.port = p === '' ? 0 : Number(p);
    }

    setBusy(true);
    setMsg('comm-msg', 'info', '正在发送并等待回帧（最多 ' +
           (body.receive ? body.wait_ms + ' 毫秒' : '不等回帧') + '）…');
    api('POST', '/api/comm/send', body, function (err, data) {
      setBusy(false);
      var d = data || {};
      if (err && !d.bytes) {
        setMsg('comm-msg', 'bad', '发送失败：' + (d.err || err.err));
        loadCommLog();
        return;
      }
      renderCommLast(d);
      if (d.ok === false) {
        setMsg('comm-msg', 'bad', '发送失败：' + (d.err || '未知错误') +
               (d.addr ? '（目标 ' + d.addr + '）' : ''));
      } else if (d.reply_err && !d.reply) {
        // 报文已发出、只是等回帧时出错（UDP 端口不可达 / 对端强制关闭）。
        // 用 warn 而不是 bad：东西确实发出去了，报「失败」会误导现场。
        setMsg('comm-msg', 'warn', '已发送 ' + (d.bytes || 0) + ' 字节到 ' +
               (d.addr || '') + '（' + String(d.transport || '').toUpperCase() +
               '），等回帧时报错：' + d.reply_err +
               '。报文已经发出，只是本机这个端口没收到回应。');
      } else if (d.reply) {
        setMsg('comm-msg', 'ok', '已发送 ' + (d.bytes || 0) + ' 字节到 ' + (d.addr || '') +
               '（' + String(d.transport || '').toUpperCase() + '），收到回帧 ' +
               (d.reply.bytes || 0) + ' 字节，耗时 ' + (d.elapsed_ms || 0) + ' ms' +
               (commReplyViaText(d, d.reply) ? '（' + commReplyViaText(d, d.reply) + '）' : ''));
      } else {
        setMsg('comm-msg', 'warn', '已发送 ' + (d.bytes || 0) + ' 字节到 ' + (d.addr || '') +
               '（' + String(d.transport || '').toUpperCase() + '），等待 ' +
               (d.waited_ms || 0) + ' ms 内没有回帧。' +
               (d.reply_hint ? d.reply_hint
                             : 'UDP 无连接，收不到回帧只说明对端这次没回，不代表链路断。'));
      }
      loadCommLog();
    });
  }

  /* ============================================================ 3C HTTP CSV */

  /* 三种结果必须在界面上区分开，否则现场分不清「网断了」和「对端没数据」：
   *   1) status 为 null  → 连接阶段就失败（DNS/超时/拒绝连接）
   *   2) status !== 200  → HTTP 层拒绝（401 认证失败 / 404 路径错 / 其他）
   *   3) status === 200 但 rows === 0 → 通了，但正文没有有效数据行
   */
  function httpOutcome(d) {
    d = d || {};
    if (d.ok) { return { cls: 'ok', text: '取数成功' }; }
    if (d.status === null || d.status === undefined) {
      return { cls: 'bad', text: '连不上（网络层失败）' };
    }
    if (Number(d.status) !== 200) {
      return { cls: 'bad', text: 'HTTP ' + d.status + '（服务端拒绝）' };
    }
    return { cls: 'warn', text: 'HTTP 200 但正文没有有效数据行' };
  }

  function renderHttpResult(d, boxId) {
    var box = $(boxId);
    if (!box) { return; }
    clear(box);
    if (!d) {
      kvItem(box, '测试结果', '还没有', '点「测试下载」跑一次');
      return;
    }
    var oc = httpOutcome(d);
    kvItem(box, '测试结果', oc.text, d.err || '', oc.cls);
    kvItem(box, 'URL', d.url || '—', '');
    kvItem(box, 'HTTP 状态码',
           (d.status === null || d.status === undefined) ? '未拿到' : d.status,
           (d.status === null || d.status === undefined) ? '请求在连接阶段就失败了' : '');
    kvItem(box, '字节 / 耗时', (d.bytes || 0) + ' 字节', (d.ms || 0) + ' ms');
    kvItem(box, '解析行数', d.rows === undefined ? '—' : d.rows,
           d.parsed_ok ? '已解析出有效点' : '没解析出有效点',
           d.parsed_ok ? 'ok' : 'warn');
    if (d.timeout_s !== null && d.timeout_s !== undefined) {
      kvItem(box, '本次超时', d.timeout_s + ' 秒', '');
    }
    if (d.password_note) {
      kvItem(box, '密码', '未配置', d.password_note, 'warn');
    } else if (d.password_source) {
      kvItem(box, '密码来源', d.password_source,
             d.legacy_credentials ? '这是旧程序里的默认口令，建议改成正式口令'
                                  : '',
             d.legacy_credentials ? 'warn' : '');
    }
    if (d.at_text || d.at) {
      kvItem(box, '测试时间', d.at_text || d.at, '');
    }
    if (d.payload_kind) {
      var kindOk = d.payload_kind === 'csv';
      kvItem(box, '正文类型', d.payload_kind_text || d.payload_kind,
             kindOk ? '是数据文件，可以测量'
                    : '不是 CSV 数据文件 —— 这个地址打开的是网页，不是下载文件',
             kindOk ? 'ok' : 'bad');
    }
    if (d.first_line) {
      kvItem(box, '正文首行', d.first_line, '最多 200 字符，便于人工核对');
    }
    var strat = d.strategies || [];
    if (strat.length) {
      var lines = [];
      for (var si = 0; si < strat.length; si++) {
        var s = strat[si] || [];
        lines.push('· ' + (s[0] || '') + ' → ' + (s[1] || ''));
      }
      box.appendChild(el('div', 'raw-h', '下载尝试过程'));
      var pre = el('pre', 'raw-box', lines.join('\n'));
      box.appendChild(pre);
    }
    renderHttpPreview(d, boxId === 'http-last' ? 'http-last-preview' : 'http-preview-box');
  }

  function renderHttpPreview(d, boxId) {
    var box = $(boxId);
    if (!box) { return; }
    clear(box);
    var pv = (d && d.preview) || [];
    if (!pv.length) { return; }
    box.appendChild(el('div', 'raw-h', '前 ' + pv.length + ' 个点'));
    var table = el('table', 'preview-table');
    var thead = el('thead');
    var hr = el('tr');
    hr.appendChild(el('th', null, '#'));
    hr.appendChild(el('th', null, 'x'));
    hr.appendChild(el('th', null, 'y'));
    thead.appendChild(hr);
    table.appendChild(thead);
    var tb = el('tbody');
    for (var i = 0; i < pv.length; i++) {
      var p = pv[i] || {};
      var tr = el('tr');
      tr.appendChild(el('td', null, String(i + 1)));
      tr.appendChild(el('td', null, fmtNum(p.x, 3)));
      tr.appendChild(el('td', null, fmtNum(p.y, 3)));
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    box.appendChild(table);
  }

  function httpDefaultsFromSettings() {
    var url = $('http-url');
    var user = $('http-user');
    var pwd = $('http-password');
    var to = $('http-timeout');
    if (url && !url.value) { url.value = String(valueOf('network', 'http.url', '') || ''); }
    if (user && !user.value) { user.value = String(valueOf('network', 'http.user', '') || ''); }
    if (pwd && !pwd.value) {
      var saved = valueOf('network', 'http.password', '');
      /* 掩码原样回传：后端按「沿用已保存密码」处理，不必自己判断有没有设过 */
      pwd.value = (saved === undefined || saved === null) ? '' : String(saved);
    }
    if (to && (!to.value || to.value === '10')) {
      var t = valueOf('network', 'http.timeout_s', null);
      if (t !== null && t !== undefined && t !== '') { to.value = String(t); }
    }
  }

  function testHttpCsv() {
    var url = String(($('http-url') || {}).value || '').trim();
    if (!url) {
      setMsg('http-msg', 'warn', '请先填下载地址 URL（或先在上面的通讯参数里保存 http.url）。');
      return;
    }
    var body = { url: url };
    var u = String(($('http-user') || {}).value || '').trim();
    if (u) { body.user = u; }
    var p = ($('http-password') || {}).value;
    if (p !== undefined && p !== null && String(p) !== '') { body.password = String(p); }
    var to = Number(($('http-timeout') || {}).value || 0);
    if (to > 0) { body.timeout_s = to; }
    var pv = Number(($('http-preview') || {}).value || 0);
    if (pv > 0) { body.preview = pv; }

    setBusy(true);
    setMsg('http-msg', 'info', '正在真发一次 HTTP 取数（不测量、不写缓存）…');
    api('POST', '/api/http/csv-test', body, function (err, data) {
      setBusy(false);
      var d = data || {};
      if (err && d.status === undefined) {
        setMsg('http-msg', 'bad', '测试失败：' + (d.err || err.err));
        renderHttpResult({ ok: false, err: (d.err || err.err), url: url }, 'http-result');
        return;
      }
      renderHttpResult(d, 'http-result');
      var oc = httpOutcome(d);
      if (d.ok) {
        setMsg('http-msg', 'ok', '取数成功：HTTP ' + d.status + '，' + (d.bytes || 0) +
               ' 字节，' + (d.rows || 0) + ' 个点，耗时 ' + (d.ms || 0) + ' ms');
      } else {
        setMsg('http-msg', oc.cls === 'warn' ? 'warn' : 'bad',
               oc.text + (d.err ? '：' + d.err : ''));
      }
      renderHttpResult(d, 'http-last');
    });
  }

  /* ============================================================ 状态刷新 */

  function refreshState(silent) {
    api('GET', '/api/state', null, function (err, data) {
      if (err) {
        if (!silent) { setMsg('set-msg', 'bad', '读取状态失败：' + err.err); }
        return;
      }
      var d = data || {};
      if (d.schema) { state.schema = d.schema; }
      if (d.settings) { state.settings = d.settings; }
      if (d.targets) { state.targets = d.targets; }
      renderHeader(d);
      renderSchema();
      renderParamChannel(d.param_channel);
      renderEffective(d.effective_params);
      renderAlgoEffective(d.effective_params);
      syncAlgoInputs(d.effective_params);
      renderWindows(d.effective_params);
      renderDzdc(d.comm_protocol);
      renderComm(d.comm);
      httpDefaultsFromSettings();
      syncCommTarget();
      renderHttpResult(d.http_csv_last, 'http-last');
    });
  }

  function renderHeader(d) {
    var m = $('hdr-mode');
    if (m) { m.textContent = '模式：' + (d.mode_label || d.mode || '—'); }
    var u = $('hdr-uptime');
    if (u) {
      var s = Number(d.uptime_s || 0);
      u.textContent = s > 0 ? ('已运行 ' + Math.floor(s / 60) + ' 分 ' +
                               Math.round(s % 60) + ' 秒') : '—';
    }
  }

  /* ============================================================ 绑定 & 启动 */

  function bind() {
    bindTabs();

    var r = $('btn-refresh');
    if (r) { r.onclick = function () { refreshState(false); loadCommLog(); }; }

    var sn = $('btn-save-network');
    if (sn) { sn.onclick = function () { saveSection('network'); }; }
    var sa = $('btn-save-algo');
    if (sa) { sa.onclick = function () { saveSection('algo'); }; }
    var dn = $('btn-default-network');
    if (dn) { dn.onclick = function () { fillDefaults('network'); }; }
    var da = $('btn-default-algo');
    if (da) { da.onclick = function () { fillDefaults('algo'); }; }

    var ps = $('btn-param-send');
    if (ps) { ps.onclick = sendParamFrame; }
    var pm = $('btn-param-sample');
    if (pm) {
      pm.onclick = function () {
        var n = $('param-frame');
        if (n) { n.value = PARAM_SAMPLE; }
        setMsg('param-msg', 'info', '已填入示例参数帧，点「下发」才会生效。');
      };
    }

    var sp = $('btn-dzdc-save-prod');
    if (sp) { sp.onclick = saveDzdcProd; }
    var dq = $('btn-dzdc-query');
    if (dq) { dq.onclick = dzdcQuery; }
    var du = $('btn-dzdc-upload');
    if (du) { du.onclick = dzdcUpload; }
    var prod = $('dzdc-prod');
    if (prod) {
      prod.addEventListener('input', function () { state.dzdcProdDirty = true; });
    }

    var ct = $('comm-target');
    if (ct) { ct.onchange = onCommTargetChange; }
    var cs = $('btn-comm-send');
    if (cs) { cs.onclick = sendComm; }
    var cm = $('btn-comm-sample');
    if (cm) {
      cm.onclick = function () {
        var n = $('comm-payload');
        if (n) { n.value = COMM_SAMPLE; }
        setMsg('comm-msg', 'info', '已填入示例正文（v1 帧封装会自动加帧头与校验）。');
      };
    }
    var cf = $('btn-comm-refresh');
    if (cf) { cf.onclick = function () { loadCommLog(); setMsg('comm-msg', 'info', '已刷新收发日志。'); }; }
    var cc = $('btn-comm-clear');
    if (cc) { cc.onclick = clearCommLog; }

    var ht = $('btn-http-test');
    if (ht) { ht.onclick = testHttpCsv; }
  }

  function start() {
    bind();
    setTab(tabFromHash(), false);
    refreshState(false);
    loadCommLog();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }

  /* 供自检脚本核对（_uicheck/_t20v_config.js 会读它） */
  if (typeof window !== 'undefined') {
    window.__cfgPage = {
      state: state,
      setTab: setTab,
      tabFromHash: tabFromHash,
      isWindowKey: isWindowKey,
      httpOutcome: httpOutcome,
      renderHttpResult: renderHttpResult,
      collect: collect,
      fillDefaults: fillDefaults,
      renderSchema: renderSchema,
      refreshState: refreshState,
      renderAlgoEffective: renderAlgoEffective,
      syncAlgoInputs: syncAlgoInputs,
      renderCommRows: renderCommRows,
      WINDOW_ROWS: WINDOW_ROWS
    };
  }
}());
