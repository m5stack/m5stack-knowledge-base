import { button, canReadFile, compact, el, select } from './core.js';

export const HANDBOOK = 'embedded-handbook';
export const handbookRoles = {
  procedure: '流程与规范', test: '测试标准', chip: '芯片与方案',
  reference: '参考资料', manual: '芯片手册', illustration: '附图',
};
const states = { confirmed: '已确认', review: '待确认', unreviewed: '待核对' };
const manual = {
  pending: '待补充', mismatch: '型号不符，暂不提供', review: '待复核',
  reference: '复用已收录版本', new: '已收录',
};
const needsReview = state => ['pending', 'mismatch', 'review'].includes(state);
const label = (options, id) => Object.hasOwn(options, id) ? options[id] : '';

export function validCriteria(data, valid) {
  const counts = data.criteria;
  return counts && ['total', 'important', ...Object.keys(states)].every(k => valid(counts[k]))
    && counts.important <= counts.total
    && (!counts.total || data.facets?.role?.test > 0)
    && counts.confirmed + counts.review + counts.unreviewed === counts.total;
}

export function criteriaTotals(counts) {
  return compact(Object.entries(states).map(([id, name]) => name + ' ' + counts[id]));
}

export function matchesCriteria(citation, criteria) {
  const item = citation?.handbook;
  return citation?.collection === HANDBOOK && citation.role === 'test'
    && Object.hasOwn(states, item?.status)
    && (!criteria.status || criteria.status === item.status)
    && (criteria.important == null || criteria.important === item.important);
}

// Status belongs to the original test category. Choosing either constraint
// switches to test items, never a similarly named procedure or product.
export function criteriaControls(role, filters) {
  const state = select('status', [], '审核状态');
  const priority = select('important', [], '重点标记');
  state.setAttribute('aria-label', '测试分类审核状态');
  priority.setAttribute('aria-label', '测试项重点标记');
  filters.append(state, priority);
  function update(counts) {
    for (const [control, labels] of [[state, states], [priority, { true: '重点项', false: '非重点项' }]]) {
      const selected = control.value;
      control.options.length = 1;
      if (counts) {
        for (const [key, name] of Object.entries(labels)) {
          control.add(new Option(name, key));
        }
      }
      control.value = counts ? selected : '';
      control.disabled = !counts || (!counts.total && !selected);
    }
  }
  update(null);
  for (const control of [state, priority]) {
    control.addEventListener('change', () => {
      if (control.value) role.value = 'test';
    });
  }
  role.addEventListener('change', () => {
    if (role.value !== 'test') state.value = priority.value = '';
  });
  function apply(body) {
    if (role.value !== 'test' && !state.value && !priority.value) return;
    body.filters.role = 'test';
    body.criteria = {};
    if (state.value) body.criteria.status = state.value;
    if (priority.value) body.criteria.important = priority.value === 'true';
  }
  return { update, apply };
}

// Show source status separately from the search score. Published pages and
// evidence awaiting review must never be rendered as a confirmed criterion.
export function handbookNotice(asset, review = false) {
  if (asset.collection !== HANDBOOK) return;
  const data = asset.handbook || {};
  const test = asset.role === 'test';
  const state = label(states, data.status);
  const status = test ? '原站分类' + (state || '状态未知') : data.status === 'published' ? '原站已发布'
    : ['review', 'unreviewed'].includes(data.status) ? '原站' + state : '原站状态未知';
  const check = review || asset.review_required || data.status !== (test ? 'confirmed' : 'published');
  // A single chip may list both a usable document and a differently labelled
  // one. Keep their dispositions tied to their own titles.
  const entries = Array.isArray(data.manuals) ? data.manuals.filter(row => row?.title) : [];
  const summary = !entries.length && label(manual, data.manual_status);
  const details = compact([
    test && data.important === true ? '重点测试项' : '', data.code, summary ? '手册' + summary : '',
    data.truncated ? '原图显示不全，请核对完整步骤' : '',
    check && !data.truncated ? '请先核对原文和适用条件' : '',
  ]);
  const warning = check || data.truncated || (summary && needsReview(data.manual_status));
  const note = el('div', 'handbook-note',
    el('p', warning ? 'review-required' : 'sub', el('strong', '', status), details),
    data.scope && el('p', 'sub', el('strong', '', '适用范围'), data.scope));
  if (entries.length) {
    const list = el('ul');
    list.setAttribute('aria-label', '手册收录状态');
    for (const row of entries) {
      const blocked = needsReview(row.status) || !label(manual, row.status);
      list.append(el('li', blocked ? 'review-required' : 'sub',
        el('strong', '', label(manual, row.status) || '待核对'), row.title));
    }
    note.append(list);
  }
  return note;
}

function catalogMatches(asset, open) {
  const data = asset.handbook || {};
  const rows = data.catalog_matches;
  if (asset.role !== 'chip' || data.status !== 'published' || asset.redacted
    || !canReadFile('datasheets') || !Array.isArray(rows) || rows.length > 5
    || (data.manual_status && data.manual_status !== 'pending')
    || (data.manuals && (!Array.isArray(data.manuals) || data.manuals.some(row => row?.status !== 'pending')))) return;
  const links = el('ul');
  const seen = new Set();
  const groups = new Map();
  for (const pin of rows) {
    if (pin?.collection !== 'datasheets' || pin.role !== 'component' || pin.review_required !== true
      || typeof pin.filename !== 'string'
      || !['filename', 'model'].includes(pin.match) || !/^[^/\\\x00-\x1f]+\.pdf$/i.test(pin.filename || '')
      || (pin.distribution_notice && pin.distribution_notice !== 'intranet_only')
      || !/^[a-f0-9]{40}$/.test(pin.source_rev || '') || !/^[a-f0-9]{64}$/.test(pin.sha256 || '')
      || ![pin.asset_id, pin.doc_id].every(id => /^[\w-]+$/.test(id || '')) || pin.asset_id === asset.asset_id
      || (pin.pages !== undefined && (!Number.isSafeInteger(pin.pages) || pin.pages <= 0))
      || !['revision', 'size_bytes'].every(k => Number.isSafeInteger(pin[k]) && pin[k] > 0)
      || seen.has(pin.sha256) || seen.has(pin.asset_id)) continue;
    seen.add(pin.sha256);
    seen.add(pin.asset_id);
    const name = pin.filename.toLowerCase();
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(pin);
  }
  for (const group of groups.values()) {
    const first = group[0];
    const multiple = group.length > 1;
    const choices = el('div', '');
    if (multiple) choices.append(el('strong', 'catalog-name', first.filename));
    for (const pin of group) {
      const version = compact([pin.pages ? pin.pages + ' 页' : '', 'SHA-256 ' + pin.sha256.slice(0, 12)]);
      const file = button(el('span', '', multiple ? version : pin.filename),
        () => open(pin.asset_id, null, { pin, role: 'component', title: '候选手册' }), 'text', 'file');
      file.dataset.pin = JSON.stringify([pin.doc_id, pin.asset_id, pin.revision, pin.source_rev,
        pin.size_bytes, pin.sha256, pin.filename, pin.pages, pin.distribution_notice]);
      if (multiple) file.setAttribute('aria-label', pin.filename + ' ' + version);
      const note = compact([multiple ? '' : version, pin.distribution_notice ? '仅限公司内部查阅' : '']);
      choices.append(el('div', '', file, note && el('p', 'media-note', note)));
    }
    links.append(el('li', '', el('span', 'topic-kind', first.match === 'filename' ? '同文件名' : '含型号'), choices));
  }
  if (!links.childElementCount) return;
  const heading = '产品库候选手册';
  const box = el('section', 'topic-examples handbook-attachments', el('h4', '', heading),
    el('p', 'review-required', '仅按文件名或型号匹配。请核对芯片后缀、修订版和适用范围。'), links);
  box.setAttribute('aria-label', heading);
  return box;
}

export function handbookAttachments(asset, open) {
  const pins = asset.handbook?.attachments;
  if (asset.collection !== HANDBOOK) return;
  if (!pins || !pins.length) return catalogMatches(asset, open);
  if (!Array.isArray(pins)) return;
  const links = el('ul');
  const seen = new Set();
  const content = new Set();
  for (const pin of pins) {
    const kind = pin?.attachment_role;
    if (!['manual', 'illustration'].includes(kind) || kind !== pin.role
      || !(kind === 'manual' ? ['manual', 'component', 'protocol'] : ['illustration']).includes(pin.target_role)
      || !canReadFile(pin.collection)
      || !pin.role || !pin.doc_id || !pin.source_rev || !pin.title || seen.has(pin.asset_id)
      || pin.distribution_notice === 'source_only' || content.has(pin.sha256)
      || !/^[\w-]+$/.test(pin.asset_id || '') || pin.asset_id === asset.asset_id
      || !/^[0-9a-f]{64}$/.test(pin.sha256)
      || !['revision', 'size_bytes'].every(k => Number.isSafeInteger(pin[k]) && pin[k] > 0)) continue;
    seen.add(pin.asset_id);
    content.add(pin.sha256);
    const title = kind === 'manual' ? '手册' : '附图';
    const inspect = () => open(pin.asset_id, null, { pin, role: pin.target_role, title });
    const file = button(el('span', '', pin.title), inspect, 'text', 'file');
    // Evidence rows are reused on refresh. A new pin needs a new click handler,
    // even when the supplier kept exactly the same visible filename.
    file.dataset.pin = JSON.stringify([pin.collection, pin.asset_id, pin.doc_id, pin.revision,
      pin.role, pin.target_role, pin.sha256, pin.size_bytes, pin.source_rev]);
    const note = compact([pin.alias ? '复用已核对的版本，摘要以所取原件为准' : '',
      pin.distribution_notice === 'intranet_only' ? '仅限公司内部查阅' : '',
      pin.truncated ? '原图显示不全' : '']);
    links.append(el('li', '', el('span', 'topic-kind', title),
      el('div', '', file, note && el('p', 'media-note', note))));
  }
  if (!links.childElementCount) return;
  const box = el('section', 'topic-examples handbook-attachments', el('h4', '', '关联附件'), links);
  box.setAttribute('aria-label', '关联附件');
  return box;
}
