/* 历史记录前端回归：探针读数与数字列对齐。 */
'use strict';
const assert = require('assert');

function Node(tag, value) {
  this.tagName = String(tag || '').toUpperCase();
  this.nodeType = value === undefined ? 1 : 3;
  this.nodeValue = value === undefined ? null : String(value);
  this.className = '';
  this.childNodes = [];
  this.checked = false;
  this.style = {};
}
Object.defineProperty(Node.prototype, 'firstChild', {
  get: function () { return this.childNodes.length ? this.childNodes[0] : null; }
});
Node.prototype.appendChild = function (child) {
  this.childNodes.push(child);
  return child;
};
Node.prototype.removeChild = function (child) {
  const index = this.childNodes.indexOf(child);
  if (index >= 0) { this.childNodes.splice(index, 1); }
  return child;
};

const elements = {
  'runs-table': new Node('table'),
  'runs-wide': new Node('input'),
  'runs-detail': new Node('section')
};
global.document = {
  readyState: 'loading',
  getElementById: function (id) { return elements[id] || null; },
  createElement: function (tag) { return new Node(tag); },
  createTextNode: function (text) { return new Node('#text', text); },
  addEventListener: function () {}
};
global.window = {
  localStorage: {getItem: function () { return '0'; }, setItem: function () {}},
  addEventListener: function () {}
};
function FakeXHR() {}
FakeXHR.prototype.open = function (method, url) { this.url = url; };
FakeXHR.prototype.setRequestHeader = function () {};
FakeXHR.prototype.send = function () {
  this.readyState = 4;
  this.status = 200;
  this.responseText = JSON.stringify({ok: true, item: {
    id: 1, run_id: 'run-1', ts_local: '2026-12-17 12:00:00',
    result: 'OK', ok: true, values: {
      tan_zhen: 70.434, pitch: 1.6, lei_xin: 1,
      luo_di_gao: 77.6368, luo_zhong_gao_reported: 76.5213,
      luo_ding_gao: 75.3542
    }
  }});
  if (this.onreadystatechange) { this.onreadystatechange(); }
};
global.XMLHttpRequest = FakeXHR;
require('../../ui/runs.js');

function text(node) {
  if (!node) { return ''; }
  if (node.nodeType === 3) { return node.nodeValue; }
  return (node.childNodes || []).map(text).join('');
}
function findRowByHeader(table, label) {
  const tbody = table.childNodes[0];
  const rows = tbody ? tbody.childNodes : [];
  for (let i = 0; i < rows.length; i++) {
    if (rows[i].childNodes.length && text(rows[i].childNodes[0]) === label) {
      return rows[i];
    }
  }
  return null;
}

const page = window.__runsPage;
assert(page, 'history page test API should be available');
page.state.wide = false;
page.renderRunsTable([{
  id: 1, run_id: 'run-1', ts_local: '2026-12-17 12:00:00',
  result: 'OK', ok: true, values: {
    product_model: '23', tan_zhen: 70.434,
    luo_di_gao: 77.6368, luo_zhong_gao_reported: 76.5213,
    luo_ding_gao: 75.3542
  }
}]);
const table = elements['runs-table'];
const headers = table.childNodes[0].childNodes[0].childNodes;
const labels = headers.map(text);
const probeIndex = labels.indexOf('探针读数 (mm)');
assert(probeIndex >= 0, 'history list should show probe reading with mm unit');
assert.strictEqual(labels[probeIndex - 1], '判定');
assert.strictEqual(labels[probeIndex + 1], '小径');
const row = table.childNodes[1].childNodes[0];
assert.strictEqual(text(row.childNodes[probeIndex]), '70.4340');
assert.ok(String(headers[probeIndex].className).indexOf('num') >= 0,
  'numeric probe heading should align with its value');
const minorIndex = labels.indexOf('小径');
assert.ok(String(headers[minorIndex].className).indexOf('num') >= 0,
  'diameter heading should align with numeric cell');
assert.ok(String(row.childNodes[minorIndex].className).indexOf('num') >= 0,
  'diameter value should keep numeric alignment');

page.openRunsDetail(1);
const detailTable = elements['runs-detail'].childNodes[3].childNodes[0];
const probeRow = findRowByHeader(detailTable, '探针读数 (tanZhen)');
assert(probeRow, 'history detail should label tanZhen as probe reading');
assert.strictEqual(text(probeRow.childNodes[1]), '70.4340 mm');
console.log('PASS: history list and detail show probe reading in mm; numeric columns align');
