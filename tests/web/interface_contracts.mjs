// 用最小 DOM 和可控的网络完成顺序运行真实网页模块。
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

class Element extends EventTarget {
  children = [];
  attributes = new Map();
  value = '';
  hidden = false;
  classList = { toggle() {} };
  constructor(tag) {
    super();
    this.tag = tag;
    if (tag === 'template') this.content = { ownerDocument: document };
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(key, value) { this.attributes.set(key, value); }
  getAttribute(key) { return this.attributes.get(key); }
  removeAttribute(key) { this.attributes.delete(key); }
  rows = [];
  get textContent() { return this.children.map(v => v?.textContent ?? v).join(''); }
  set textContent(value) { this.replaceChildren(value); }
  add(option) {
    if (!this.children.length) this.value = option.value;
    this.append(option);
  }
  querySelectorAll() { return []; }
  getClientRects() { return [1]; }
  nodes() {
    return [this, ...this.children.flatMap(v => v instanceof Element ? v.nodes() : [])];
  }
  named(name) { return this.nodes().find(e => e.name === name); }
  change(value) { this.value = value; this.dispatchEvent(new Event('change')); }
}

globalThis.window = new EventTarget();
window.matchMedia = () => new EventTarget();
globalThis.document = { createElement: t => new Element(t), createElementNS: (_, t) => new Element(t) };
globalThis.Option = class { constructor(text, value) { Object.assign(this, { text, value }); } };
if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { person, api } = await import('../../kb/static/core.js');
const { onlinePage } = await import('../../kb/static/center.js');
{
  const commit = 'a'.repeat(40);
  const source_url = 'https://github.com/m5stack/M5GFX/blob/' + commit + '/src/header.hpp#L7-L9';
  const cite = { collection: 'code:M5GFX', repo: 'M5GFX', commit, source_rev: commit, source_url,
    path: 'src/header.hpp', line_start: 7, line_end: 9 };
  assert.equal(onlinePage(cite).href, source_url);
  assert.equal(onlinePage(cite).referrerPolicy, 'no-referrer');
  assert.equal(onlinePage(cite).rel, 'noopener noreferrer');
  for (const overrides of [{ source_rev: 'b'.repeat(40) }, { line_end: 10 }, { collection: 'code:Other' },
    { source_url: source_url.replace('github.com', 'github.com.invalid') }, { path: '../header.hpp' },
    { source_url: source_url + '?q=1' }, { source_url: source_url.replace('m5stack', 'another-owner') }]) {
    assert.equal(onlinePage({ ...cite, ...overrides }), undefined);
  }
  assert.equal(onlinePage({ collection: 'public-references', source_url: 'https://chat.m5stack.com/' }).target, '_blank');
  assert.equal(onlinePage({ collection: 'public-references', source_url: 'https://chat.m5stack.com/out' }), undefined);
}
const { makeQuery } = await import('../../kb/static/query.js');
const { receipts, workspace } = await import('../../kb/static/write.js');
const { issueKey } = await import('../../kb/static/key-form.js');
const { management } = await import('../../kb/static/admin.js');
const { evidence } = await import('../../kb/static/evidence.js');
const { pdfContext } = await import('../../kb/static/pdf.js');
Object.assign(person, {
  scopes: ['files.read', 'search', 'write', 'admin.read'], files_collections: ['shapes'],
  search_collections: ['docs'], write_docs: [], write_prefixes: [], write_collections: ['progress'],
});
const tick = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, status = 200) => new Response(JSON.stringify(data), { status });

async function uncertainWrite() {
  const calls = [];
  globalThis.fetch = async (url, request) => {
    calls.push([url, request.method, request.headers['Idempotency-Key']]);
    return request.method === 'POST' ? reply({ code: 'write_outcome_unknown' }, 503)
      : reply({ status: 'committed', id: 'issued' });
  };
  await assert.rejects(api('/collections/progress/files', { method: 'POST' }),
    e => e.message.includes('核对') && !e.message.includes('重试'));
  const button = {};
  await assert.rejects(issueKey('/admin/keys', {}, button), /核对授权 issued/);
  assert.equal(button.disabled, true);
  assert.deepEqual(calls.map(c => c[1]), ['POST', 'POST', 'GET']);
  assert.equal(calls[2][0], '/api/v1/admin/key-operation');
  assert.match(calls[1][2], /^[0-9a-f]{32}$/);
  assert.equal(calls[1][2], calls[2][2]);
}

function fileForms() {
  const query = makeQuery('search', ['docs', 'shapes'], () => {}, () => {});
  const range = query.form.named('collection');
  const hint = query.form.nodes().find(e => e.tag === 'p' && e.textContent.includes('仅可查找文件'));
  const routing = query.form.nodes().find(e => e.className === 'routing');
  range.change('shapes');
  query.form.named('sku').value = 'TEST-B';
  assert.equal(query.request().mode, 'files');
  assert.equal(query.request().retrieval, 'local');
  assert.equal(query.request().filters.sku, 'TEST-B');
  assert.ok(!hint.hidden && routing.hidden);
  range.change('docs');
  assert.ok(hint.hidden && !routing.hidden);
  assert.equal(query.request().mode, undefined);
  assert.ok(query.form.named('kind').children.some(o => o.value === 'image'));
  const upload = workspace().root.named('kind');
  assert.equal(upload.value, 'document');
  assert.ok(!upload.children.some(o => o.value === 'image'));
}

async function newestReceipt() {
  const pending = [];
  globalThis.fetch = (path, { signal }) => new Promise(resolve => pending.push({ path, signal, resolve }));
  const timers = [];
  globalThis.setTimeout = callback => timers.push(callback);
  const jobs = receipts();
  jobs.show({ job_id: 'A' });
  jobs.show({ job_id: 'B' });
  assert.equal(pending[1].path, '/api/v1/jobs/B');
  assert.ok(pending[0].signal.aborted);
  pending[1].resolve(reply({ job_id: 'B', doc_id: 'latest', status: 'queued' }));
  await tick();
  pending[0].resolve(reply({ job_id: 'A', doc_id: 'stale', status: 'pending' }));
  await tick();
  assert.match(jobs.root.textContent, /latest/);
  assert.doesNotMatch(jobs.root.textContent, /stale|正在读取/);
  assert.equal(timers.length, 1);
  timers[0]();
  assert.equal(pending[2].path, '/api/v1/jobs/B');
  pending[2].resolve(reply({ job_id: 'B', status: 'ready' }));
  await tick();
  assert.doesNotMatch(jobs.root.textContent, /正在读取/);
}

async function auditPages() {
  const paths = [];
  globalThis.fetch = async path => {
    paths.push(path);
    const upper = Number(new URLSearchParams(path.split('?')[1]).get('before_id')) || 101;
    return reply({ results: Array.from({length:31}, (_, i) => ({ id: upper - i - 1 })) });
  };
  const { root } = management();
  root.named('section').change('audit');
  await tick();
  for (const label of ['下一页', '上一页', '刷新']) {
    root.nodes().find(e => e.tag === 'button' && e.textContent === label).dispatchEvent(new Event('click'));
    await tick();
  }
  assert.deepEqual(paths.map(p => p.split('?')[1]),
    ['limit=31', 'limit=31&before_id=71', 'limit=31&before_id=101', 'limit=31']);
}

function pdfSections() {
  const citation = { collection: 'datasheets', page: 9, pages: 12, extraction: 'text', line_start: 341, line_end: 342 };
  const row = { type: 'passage', title: 'Controller', citation, snippet: '1 VDD Positive supply' };
  const block = {
    line_start: 340, line_end: 348, kind: 'table', heading: '2 Pins › <b>Power</b>', header: 'Pin  Symbol Description',
  };
  const card = evidence({ ...row, pdf_block: block });
  const variant = evidence({ ...row, match_scope: 'pdf_variant', review_required: true,
    matched_text: 'AX20-<b>G</b>' });
  assert.ok(variant.textContent.includes('近似匹配 · 原文为「AX20-<b>G</b>」'));
  assert.ok(!variant.nodes().some(node => node.tag === 'b'));
  const visual = evidence({ ...row, citation: { ...citation, extraction: 'ocr' },
    match_scope: 'pdf_visual', review_required: true, visual_match: 'Pin <b>SCLK</b>' });
  assert.ok(visual.textContent.includes('原页图中可见　Pin <b>SCLK</b>'));
  assert.equal(visual.nodes().find(node => node.tag === 'blockquote').textContent, row.snippet);
  assert.ok(!visual.nodes().some(node => node.tag === 'b'));
  const find = tag => card.nodes().find(node => node.tag === tag);
  assert.equal(find('blockquote').textContent, row.snippet);
  assert.equal(find('h3').textContent, row.title);
  assert.ok(!find('b'));
  assert.ok(card.textContent.includes(block.heading) && card.textContent.includes('表头　' + block.header));
  for (const pdf_block of [null, {}, { ...block, line_end: 339 }, { ...block, line_start: 343 },
    { ...block, kind: 'invalid' }, { ...block, heading: '', header: '' }, { ...block, line_end: '344' }]) {
    assert.equal(evidence({ ...row, pdf_block }).textContent, evidence(row).textContent);
  }
  const ordinary = { ...row, citation: { ...citation, collection: 'products-docs' } };
  assert.equal(evidence({ ...ordinary, pdf_block: block }).textContent, evidence(ordinary).textContent);
  assert.equal(pdfContext({ ...row, pdf_block: block, snippet: 'Pin\nSymbol   Description\n1 VDD' },
    'Controller · ' + block.heading), undefined);
  const page = pdfContext({ citation, text: 'Power\nPin Symbol Description', pdf_block: { ...block, heading: 'Power' } });
  assert.equal(page.node.textContent, 'Power');
  const context = pdfContext({ citation, text: 'Text\nAT+CSQ', pdf_block: { ...block, line_start: 342, kind: 'code' } });
  assert.equal(context.first, 342);
  assert.equal(context.node.textContent, '第 342 行 · ' + block.heading);
}

pdfSections();
await uncertainWrite();
fileForms();
await auditPages();
await newestReceipt();
