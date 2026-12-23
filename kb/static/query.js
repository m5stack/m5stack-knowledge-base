import { button, collectionName, el, field, has, icon, input, kinds, person, select } from './core.js';
import { retrievalControl, retrievalMode } from './scores.js';
import { HANDBOOK } from './handbook.js';

export const labels = {
  sku: 'SKU', product: '产品型号', kind: '资料类型', version: '资料版本', hardware_version: '硬件版本',
  ext: '扩展名', filename: '完整文件名', path: '相对路径', subject: '对象', role: '用途', locale: '语言',
  repo: '仓库', commit: '提交号', author: '作者 ID', doc_date: '内容日期', series: '产品系列', attribute: '属性名称',
};

export function makeQuery(mode, collections, search, reset) {
  const files = mode === 'files';
  const facts = mode === 'facts';
  const unified = mode === 'search';
  const range = select('collection', collections.map(id => {
    const name = collectionName(id);
    return [id, unified && !person.search_collections.includes(id) ? name + '（仅文件）' : name];
  }), '全部集合');
  range.setAttribute('aria-label', '查询集合');
  const q = input('q', files ? '型号、文件名或一句话'
    : facts ? '产品型号和规格问题' : '输入问题或关键词', 'search');
  q.maxLength = 2048;
  q.setAttribute('aria-label', files ? '查找文件' : facts ? '查询规格' : '搜索内容');
  const submit = button(files ? '查找' : '查询', null, 'primary');
  const form = el('form', 'query', el('div', 'search-box',
    el('div', 'query-line', !unified && range, icon('search'), q), submit));
  if (facts) form.append(retrievalControl(mode, reset));
  const controls = {};
  const compact = window.matchMedia('(max-width: 700px)');
  const drawer = el('div', 'filter-drawer');
  const advanced = el('div', 'form-grid');
  const filters = unified ? advanced : el('div', 'filters');
  const more = button('更多筛选', () => toggle(drawer.hidden), 'text', 'filter');
  drawer.id = mode + '-filters';
  more.setAttribute('aria-controls', drawer.id);
  function toggle(open) {
    drawer.hidden = !open;
    more.setAttribute('aria-expanded', String(open));
    if (!unified) filters.classList.toggle('folded', !open);
  }
  function countExtra() {
    const area = compact.matches ? form : drawer;
    const count = [...area.querySelectorAll('input:not([type=search],[name=retrieval]),select:not([name=collection])')].filter(control =>
      control.type === 'checkbox' ? control.checked : control.value.trim()).length;
    const title = compact.matches ? '筛选条件' : '更多筛选';
    more.replaceChildren(icon('filter'), count ? `${title}（${count}）` : title);
  }
  function add(container, name, control = input(name)) {
    controls[name] = control;
    control.setAttribute('aria-label', labels[name]);
    container.append(field(labels[name], control));
  }
  add(filters, 'product', input('product', '不限'));
  if (files) add(filters, 'kind', select('kind', Object.entries(kinds), '全部'));
  else add(filters, facts ? 'attribute' : 'sku', input(facts ? 'attribute' : 'sku', '不限'));
  add(filters, 'hardware_version', input('hardware_version', '不限'));
  add(filters, 'version', input('version', '不限'));

  if (files || facts) add(advanced, 'sku');
  if (!files) add(advanced, 'kind', select('kind', Object.entries(kinds), '全部'));
  for (const key of ['series', 'subject', 'role', 'locale', 'filename', 'ext', 'path', 'repo', 'commit', 'author']) {
    add(advanced, key);
  }
  add(advanced, 'doc_date', input('doc_date', '', 'date'));
  const limit = select('limit', [5, 10, 50, 100].map(n => [String(n), n + ' 项']), '20 项（默认）');
  advanced.append(field('每次显示', limit));
  const sources = has('search') ? person.search_collections.filter(id => id !== 'daily-reports') : [];
  const evidence = files && sources.length && select('evidence_collections',
    sources.map(id => [id, collectionName(id)]), '授权范围内');
  if (evidence) advanced.append(field('查手册时的证据来源', evidence));
  const history = input('include_history', '', 'checkbox');
  const list = input('selection', '', 'checkbox');
  const flags = el('div', 'actions', field('包含历史资料版本', history), files && field('列出所有匹配文件', list));
  drawer.append(advanced, flags);
  form.addEventListener('input', countExtra);
  compact.addEventListener('change', countExtra);
  drawer.addEventListener('invalid', () => toggle(true), true);
  const filesOnly = () => unified && range.value && has('files.read')
    && person.files_collections.includes(range.value) && !person.search_collections.includes(range.value);
  const fixedLocal = () => unified && (range.value === HANDBOOK || !!filesOnly());
  const fileHint = unified && el('p', 'sub', '此集合仅可查找文件，使用本地检索。');
  if (fileHint) fileHint.hidden = true;
  const requestMode = () => fixedLocal() ? 'local' : retrievalMode();
  const routing = unified && retrievalControl(mode, reset);
  const guide = unified && collections.includes(HANDBOOK) && el('div', 'routing',
    el('p', 'sub', '嵌软规范仅在本地检索。'),
    person.search_collections.includes(HANDBOOK)
      && Object.assign(el('a', 'guide-link', '按分类和审核状态筛选'), { href: '#handbook' }));
  if (guide) guide.hidden = true;
  function updateRange() {
    const daily = range.value === 'daily-reports';
    controls.author.required = controls.doc_date.required = daily;
    if (daily) toggle(true);
    if (fileHint) fileHint.hidden = !filesOnly();
    if (guide) guide.hidden = range.value !== HANDBOOK || !!filesOnly();
    if (routing && routing.hidden !== fixedLocal()) {
      routing.hidden = fixedLocal();
      reset();
    }
  }
  range.addEventListener('change', updateRange);
  function resetFields(collection = '') {
    form.reset();
    range.value = collection;
    toggle(false);
    updateRange();
    countExtra();
  }
  const clear = button('重置', () => {
    resetFields();
    reset();
  }, 'quiet');
  if (unified) {
    form.append(el('div', 'search-tools',
      el('div', 'actions', range, more, clear), routing, guide, fileHint));
  } else {
    filters.append(el('div', 'actions', more, clear));
    form.append(filters);
  }
  form.append(drawer);
  toggle(false);
  countExtra();

  function request() {
    const filters = {};
    for (const [key, control] of Object.entries(controls)) {
      if (control.value.trim() && key !== 'attribute') filters[key] = control.value.trim();
    }
    const body = { q: q.value.trim(), filters, limit: Number(limit.value) || 20, include_history: history.checked };
    if (filesOnly()) body.mode = 'files';
    if (range.value) body.collections = [range.value];
    if (evidence && evidence.value) body.evidence_collections = [evidence.value];
    // Omit the default so the catalog can also infer an explicit list request from q.
    if (files && list.checked) body.selection = 'list';
    if (facts && controls.attribute.value.trim()) body.attribute = controls.attribute.value.trim();
    if (!files && requestMode() !== 'auto') body.retrieval = requestMode();
    return body;
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    search(request());
  });
  return {
    form, q, submit, request, requestMode,
    example(question, collection) {
      resetFields(collection);
      q.value = question;
      form.requestSubmit();
    },
    leaveDaily() {
      if (range.value !== 'daily-reports') return;
      range.value = controls.author.value = controls.doc_date.value = '';
      updateRange();
      countExtra();
    },
    daily() {
      range.value = 'daily-reports';
      updateRange();
      controls.author.focus();
    },
  };
}
