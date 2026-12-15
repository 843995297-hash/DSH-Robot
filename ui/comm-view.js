/* 螺纹检测 · 通讯收发记录共享渲染（设置页 / 通讯测试页与首页共用）
 *
 * 只做渲染，不发请求：表格结构、表头文案、行内 class 与「设置页」原实现逐字一致。
 * 依赖：调用方传入已取到的 rows 与 err 文案。
 * 目标运行环境：Python 3.6 内嵌浏览器，原生 ES5（无模块系统，挂 window.LWComm）。
 */
(function () {
  'use strict';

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

  function commDirText(d) { return d === 'out' ? '发送' : '接收'; }

  function protoOf(r) {
    if (!r) { return ''; }
    if (r.protocol) { return String(r.protocol); }
    var t = String(r.text || '').trim();
    if (!t) { return ''; }
    var cut = t.indexOf(';');
    var head = (cut >= 0 ? t.slice(0, cut) : t).trim();
    var up = head.toUpperCase();
    if (up.indexOf('##C10') === 0) { return 'C10'; }
    if (up.indexOf('##C11') === 0) { return 'C11'; }
    if (/^K\s*,\s*1$/.test(up)) { return 'K,1'; }
    if (/^K\s*,\s*2$/.test(up)) { return 'K,2'; }
    if (/^E\s*(,|$)/.test(up)) { return 'E'; }
    if (/^F\s*(,|$)/.test(up)) { return 'F'; }
    return '';
  }

  /* 收发日志表格的唯一实现：「通讯测试」页与「联网下载」页共用这一份。
     rows 为空时按 err 区分「读失败」与「还没有记录」，避免两处文案走样。 */
  function renderCommRows(box, rows, err) {
    if (!box) { return; }
    clear(box);
    rows = rows || [];
    if (!rows.length) {
      box.appendChild(el('div', 'empty', err
        ? ('读取收发日志失败：' + err)
        : '还没有收发记录。发一帧就会出现在这里。'));
      return;
    }
    var table = el('table', 'comm-table');
    var thead = el('thead');
    var hr = el('tr');
    var heads = ['时间', '方向', '协议', '地址', '字节', '十六进制', '正文'];
    for (var h = 0; h < heads.length; h++) { hr.appendChild(el('th', null, heads[h])); }
    thead.appendChild(hr);
    table.appendChild(thead);

    var tb = el('tbody');
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i] || {};
      var tr = el('tr', r.ok === false ? 'bad' : '');
      tr.appendChild(el('td', 'mono', r.at_text || ''));
      tr.appendChild(el('td', null, commDirText(r.direction)));
      tr.appendChild(el('td', 'proto', protoOf(r) || '—'));
      var tdAddr = el('td', 'mono', r.addr || '—');
      if (r.via === 'listener') { tdAddr.appendChild(el('small', null, ' 监听口')); }
      tr.appendChild(tdAddr);
      tr.appendChild(el('td', 'num', String(r.bytes === undefined ? '—' : r.bytes)));
      tr.appendChild(el('td', 'mono hex', r.hex || '—'));
      var tdText = el('td', 'mono text', r.text || '—');
      if (r.note) { tdText.appendChild(el('small', null, ' ' + r.note)); }
      tr.appendChild(tdText);
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    box.appendChild(table);
  }

  if (typeof window !== 'undefined') {
    window.LWComm = {
      el: el,
      clear: clear,
      commDirText: commDirText,
      protoOf: protoOf,
      renderCommRows: renderCommRows
    };
  }
}());
