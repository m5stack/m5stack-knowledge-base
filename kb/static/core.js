// All API values enter the DOM as text nodes. Only local, fixed routes can issue requests.
export const person = {};
export const has = scope => person.scopes?.includes(scope);
export const collections = {
  'products-docs': '产品文档', 'docs-center': '产品教程', 'internal-docs': '内部文档',
  'product-languages': '英日产品页', 'embedded-handbook': '嵌软规范',
  'product-images': '产品附图', 'product-pdfs': '产品 PDF', 'product-protocols': '通信协议',
  'component-notes': '芯片与寄存器参考',
  schematics: '原理图', 'schematic-desc': '原理图说明',
  'design-sources': '设计文件', datasheets: '数据手册', firmware: '固件',
  'uiflow2-docs': 'UIFlow2 文档', progress: '项目进度', 'daily-reports': '日报', rules: '规则', licenses: '许可证',
};
export const uploadKinds = {
  schematic_pdf: '原理图 PDF', design_source: '设计源文件', source_code: '源码',
  datasheet: '数据手册', firmware: '固件', document: '文档',
};
export const kinds = { ...uploadKinds, image: '图片' };
export const collectionName = id => Object.hasOwn(collections, id) ? collections[id] : id;
export const kindName = kind => Object.hasOwn(kinds, kind) ? kinds[kind] : kind;
export const canReadText = id => has('text.read') && person.text_collections.includes(id);
export const canReadFile = id => has('files.read') && person.files_collections.includes(id);
export const scopes = {
  'files.read': '浏览与取得原件', search: '知识与规格查询', 'text.read': '阅读正文',
  write: '写入文档', 'admin.read': '查看管理信息', 'admin.write': '系统管理',
};
export const idPart = value => {
  if (!value || value === '.' || value === '..') throw new Error('缺少有效标识。');
  return encodeURIComponent(value);
};
export const compact = values => values.filter(v => v != null && v !== '').join(' · ');
export const unique = items => [...new Set(items)];
export const $ = selector => document.querySelector(selector);
export function el(tag, css = '', ...children) {
  const node = document.createElement(tag);
  if (css) node.className = css;
  node.append(...children.filter(v => v !== undefined && v !== null && v !== false));
  return node;
}
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', `/static/icons.svg#${name}`);
  svg.append(use);
  return svg;
}
export function button(label, handler, css = 'outline', symbol = '') {
  const btn = el('button', css, symbol && icon(symbol), label);
  btn.type = handler ? 'button' : 'submit';
  if (handler) btn.addEventListener('click', handler);
  return btn;
}
export function input(name, placeholder = '', type = 'text') {
  return Object.assign(el('input'), { name, type, placeholder, autocomplete: 'off', spellcheck: false });
}
export function select(name, entries, blankLabel) {
  // Assemble native selects in an inert template like a static form. WebKit otherwise
  // reports its own control's shadow styles against our no-inline-style CSP.
  const node = document.createElement('template').content.ownerDocument.createElement('select');
  node.name = name;
  if (blankLabel) node.add(new Option(blankLabel, ''));
  for (const [value, label] of entries) node.add(new Option(label, value));
  return node;
}
export function field(label, control, css = '') {
  if (control.type === 'checkbox') return el('label', 'check ' + css, control, label);
  return el('label', 'field ' + css, el('span', '', label), control);
}
export function status() {
  const node = el('div', 'notice');
  node.setAttribute('role', 'status');
  return node;
}
export function notify(node, text = '', type = '', ...actions) {
  node.className = 'notice ' + type;
  node.replaceChildren();
  if (text) node.append(el('span', '', text), ...actions);
}
export function info(rows) {
  const list = el('dl', 'info');
  for (const [label, value] of rows) {
    if (value == null || value === '' || (Array.isArray(value) && !value.length)) continue;
    list.append(el('dt', '', label), el('dd', '', value));
  }
  return list;
}
export const heading = (title, subtitle, ...actions) => el('div', 'heading',
  el('div', '', el('h1', '', title), subtitle && el('p', 'sub', subtitle)),
  actions.length > 0 && el('div', 'actions', ...actions));
export function empty(title, text = '', ...actions) {
  return el('div', 'empty', icon('search'), el('h3', '', title), text && el('p', 'sub', text),
    actions.length > 0 && el('div', 'actions', ...actions));
}
export function setBusy(btn, active) {
  if (active) btn.setAttribute('aria-disabled', 'true');
  else btn.removeAttribute('aria-disabled');
  btn.setAttribute('aria-busy', String(active));
}
export async function run(btn, message, pending, task) {
  if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return;
  setBusy(btn, true);
  notify(message, pending);
  try {
    await task();
  } catch (err) {
    if (err.name !== 'AbortError') notify(message, err.message, 'error');
  } finally {
    setBusy(btn, false);
  }
}
export const bytes = n => {
  if (n == null) return '—';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KiB';
  return (n / 1048576).toFixed(1) + ' MiB';
};
export function dateTime(timestamp) {
  if (timestamp == null || timestamp === '') return '';
  const d = new Date(typeof timestamp === 'number' ? timestamp * 1000 : timestamp);
  if (Number.isNaN(d.getTime())) return String(timestamp);
  return d.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

const errors = {
  400: '请检查填写的条件或文档信息。', 401: '密钥无效、已过期或已被撤销。', 403: '当前身份没有此操作权限。',
  404: '找不到该记录。', 409: '版本或路径已发生变化，请重新核对。', 410: '此版本已无法取得。',
  413: '超过上传大小限制。', 415: '该文件类型不受支持。', 422: '请检查输入格式。',
  428: '更新前请填写原修订号。', 429: '请求过于频繁，请稍后重试。',
  503: '服务暂时不可用，请稍后重试。',
};
function uncertainWrite() {
  return Object.assign(new Error('写入可能已生效，请先核对记录或任务回执，切勿重复提交。'),
    { code: 'write_outcome_unknown' });
}
export async function apiResponse(path, { method = 'GET', body, headers = {}, signal } = {}) {
  const request = {
    method, signal, cache: 'no-store', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
    // With no-referrer WebKit and Firefox serialize a same-origin POST's Origin as null.
    // Permit only the origin (never the path) on this locked same-origin fetch.
    referrerPolicy: 'strict-origin',
    headers: { 'X-KB-Request': 'web', ...headers },
  };
  if (body instanceof FormData) request.body = body;
  else if (body !== undefined) {
    request.headers['Content-Type'] = 'application/json';
    request.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path === '/mcp' ? '/mcp' : '/api/v1' + path, request);
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    if (method !== 'GET' && /^\/(admin|collections)\//.test(path)) throw uncertainWrite();
    throw new Error('无法连接服务，请检查网络后重试。');
  }
  if (!response.ok) {
    if (response.status === 429) {
      const wait = response.headers.get('Retry-After') || '';
      const label = /^([1-9]|[1-5][0-9]|60)$/.test(wait)
        ? '请求过于频繁，请等待 ' + wait + ' 秒后再试。' : errors[429];
      throw Object.assign(new Error(label), { status: 429 });
    }
    if (response.status === 401 && person.scopes && path !== '/session') {
      window.dispatchEvent(new Event('kb-expired'));
    }
    const data = await response.json().catch(() => ({}));
    if (response.status === 503 && (data?.code === 'write_outcome_unknown'
        || response.headers.get('X-KB-Error') === 'write_outcome_unknown')) throw uncertainWrite();
    const detail = typeof data?.detail === 'string' && response.status !== 401 ? data.detail : '';
    const label = errors[response.status] || `操作失败（${response.status}）`;
    throw Object.assign(new Error(detail ? `${label} ${detail}` : label), { status: response.status });
  }
  return response;
}

export async function api(path, options = {}) {
  const response = await apiResponse(path, options);
  if (options.binary) return response.arrayBuffer();
  if (response.status === 204) return {};
  const text = await response.text();
  if (!text) return {};
  try { return JSON.parse(text); }
  catch { throw new Error('服务返回格式异常，请稍后重试。'); }
}

export async function sha256(data) {
  const hash = await crypto.subtle.digest('SHA-256', data);
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
}

// history.go() completes asynchronously. A tab activated during that gap
// must be opened after the old page's popstate, or it will be undone.
let closingDialog = false;
const waitingForHistory = new WeakSet();
window.addEventListener('popstate', ({ state }) => {
  closingDialog = false;
  // A second dialog can already be visible while the first one's history.go()
  // is in flight. Give that dialog its own entry after this traversal settles.
  for (const panel of [...document.querySelectorAll('dialog[open]')].reverse()) {
    if (waitingForHistory.has(panel)) continue;
    if (panel.getAttribute('aria-labelledby') === state?.panel) break;
    panel.close();
  }
});
export function afterDialogClose(action) {
  if (closingDialog) window.addEventListener('popstate', action, { once: true });
  else action();
}

export function dialog(title, css = '') {
  const panel = el('dialog', css);
  const heading = el('h2', '', title);
  heading.id = 'dialog-' + (++dialog.count);
  panel.setAttribute('aria-labelledby', heading.id);
  const close = button('', () => panel.close(), 'quiet icon-only', 'close');
  close.setAttribute('aria-label', '关闭');
  const content = el('div', 'modal-body');
  panel.append(el('div', 'modal-title', heading, close), content);
  const controller = new AbortController();
  const trigger = document.activeElement;
  panel.addEventListener('close', () => {
    controller.abort();
    // Close is queued. A new field may already have focus when the event arrives.
    const restore = document.activeElement === document.body || panel.contains(document.activeElement);
    panel.remove();
    if (restore && trigger?.isConnected && !trigger.closest('[hidden],dialog:not([open])')) {
      trigger.focus({ preventScroll: true });
    }
  }, { once: true });
  document.body.append(panel);
  panel.showModal();
  // Keep URLs and history free of queries, document IDs and dialog contents.
  const depth = document.querySelectorAll('dialog[open]').length;
  if (closingDialog) waitingForHistory.add(panel);
  afterDialogClose(() => {
    waitingForHistory.delete(panel);
    if (!panel.open) return;
    const state = { page: history.state?.page, panel: heading.id };
    const previous = history.state?.panel;
    if (previous && !document.getElementById(previous)?.closest('dialog[open]')) history.replaceState(state, '');
    else history.pushState(state, '');
  });
  panel.addEventListener('close', () => {
    if (history.state?.panel !== heading.id) return;
    // Two Escapes can close nested dialogs before either close event runs.
    const remaining = document.querySelectorAll('dialog[open]').length;
    closingDialog = true;
    history.go(-Math.max(1, depth - remaining));
  }, { once: true });
  return { panel, content, signal: controller.signal };
}
dialog.count = 0;

export async function copy(value, target, success = '已复制。') {
  try {
    await navigator.clipboard.writeText(value);
    notify(target, success, 'success');
  } catch {
    const manual = value.includes('\n') ? el('textarea') : input('copy');
    manual.value = value;
    manual.readOnly = true;
    manual.setAttribute('aria-label', '待复制的内容');
    notify(target, '浏览器未允许直接复制，请手动复制下方内容。', '', manual);
    manual.select();
  }
}
