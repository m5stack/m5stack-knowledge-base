import { api, button, bytes, collectionName, copy, dateTime, dialog, el, field, has, heading, idPart,
  info, input, notify, person, run, scopes, select, setBusy, status, unique } from './core.js';
import { parseStates } from './original.js';

const sections = {
  status: '运行概况', collections: '集合', snapshots: '来源快照', jobs: '任务',
  keys: '访问密钥', audit: '审计记录', logs: '失败记录', usage: '用量',
};
const channels = { upload: '授权上传', sync: '只读同步', rules: '规则发布' };
const state = s => Object.hasOwn(parseStates, s) ? parseStates[s] : s;
const list = value => unique(value.split(/[\s,，]+/).filter(Boolean));

function showToken(result) {
  const { content } = dialog('保存新密钥');
  const message = status();
  const token = input('token', '', 'password');
  token.readOnly = true;
  token.value = result.token;
  const reveal = button('显示', () => {
    token.type = token.type === 'password' ? 'text' : 'password';
    reveal.textContent = token.type === 'password' ? '显示' : '隐藏';
  });
  content.append(el('p', '', '密钥只展示一次。请将它保存在受控的凭据管理器中。'),
    field('访问密钥', token), el('div', 'actions', reveal, button('复制密钥', () => copy(token.value, message), 'primary')), message);
}

function operation(title, description, actionLabel, perform, onSuccess, highImpact = true) {
  const { panel, content } = dialog(title);
  const message = status();
  const confirm = button(actionLabel, () => run(confirm, message, '正在提交…', async () => {
    const response = await perform();
    panel.close();
    onSuccess(response);
    if (response.token) showToken(response);
  }), highImpact ? 'danger' : 'primary');
  content.append(el('p', '', description), message, el('div', 'actions', button('取消', () => panel.close()), confirm));
}

function adminForm(title, description, fields, submitLabel, perform, onSuccess) {
  const { panel, content } = dialog(title);
  const message = status();
  const submit = button(submitLabel, null, 'primary');
  const form = el('form', 'entry', el('p', 'sub', description), ...fields, message, submit);
  content.append(form);
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(submit, message, '正在提交…', async () => {
      const response = await perform();
      panel.close();
      onSuccess(response);
      if (response.token) showToken(response);
    });
  });
}

function issue(done) {
  const name = input('name');
  name.required = true;
  const expiry = input('expires_at', '', 'datetime-local');
  const controls = {};
  const editor = el('div', 'form-grid');
  for (const [key, label] of Object.entries({
    files_collections: '浏览与取得原件', search_collections: '检索片段与规格',
    text_collections: '阅读正文', write_collections: '写入整个集合',
  })) {
    controls[key] = input(key, '输入集合标识');
    editor.append(field(label, controls[key]));
  }
  const docKeys = el('textarea');
  docKeys.rows = 2;
  docKeys.placeholder = '集合标识/文档键';
  const prefixes = el('textarea');
  prefixes.rows = 2;
  prefixes.placeholder = '集合标识/相对目录/';
  const read = input('admin.read', '', 'checkbox');
  const write = input('admin.write', '', 'checkbox');
  const grants = (rows, property) => rows.trim().split('\n').map(v => v.trim()).filter(Boolean).map(line => {
    const slash = line.indexOf('/');
    if (slash < 1 || slash === line.length - 1) throw new Error('请按每行一项，用斜杠分隔集合和目标。');
    return { collection: line.slice(0, slash), [property]: line.slice(slash + 1) };
  });
  adminForm('创建访问密钥', '每项权限分别填写集合标识，多个集合用逗号隔开。留空即不授权。', [
    el('div', 'form-grid', field('身份名称', name), field('失效时间（浏览器本地时间）', expiry)), editor,
    field('仅写指定文档，每行一项', docKeys), field('仅写指定目录，每行一项', prefixes),
    el('details', 'extra', el('summary', '', '授予全局管理权限'),
      el('div', 'actions', field('查看全局审计与授权', read), field('更改授权、重建和撤回', write))),
  ], '创建密钥', async () => {
    const policy = { name: name.value.trim(), scopes: [] };
    if (expiry.value) policy.expires_at = new Date(expiry.value).toISOString();
    for (const [key, control] of Object.entries(controls)) policy[key] = list(control.value);
    policy.write_docs = grants(docKeys.value, 'doc_key');
    policy.write_prefixes = grants(prefixes.value, 'prefix');
    if (policy.files_collections.length) policy.scopes.push('files.read');
    if (policy.search_collections.length) policy.scopes.push('search');
    if (policy.text_collections.length) policy.scopes.push('text.read');
    if (policy.write_collections.length || policy.write_docs.length || policy.write_prefixes.length) policy.scopes.push('write');
    if (read.checked) policy.scopes.push('admin.read');
    if (write.checked) policy.scopes.push('admin.write');
    if (!policy.scopes.length) throw new Error('请至少授予一项权限。');
    return api('/admin/keys', { method: 'POST', body: policy });
  }, done);
}

function addCollection(done) {
  const id = input('id', '集合标识');
  id.required = true;
  const channel = select('channel', [['upload', '授权上传'], ['sync', '只读同步']]);
  const show = input('show_path', '', 'checkbox');
  adminForm('新建集合', '选择唯一的写入通道。新集合需要单独授权。', [
    field('集合标识', id), field('写入通道', channel), field('允许在知识引用中显示相对路径', show),
  ], '新建集合', () => api('/admin/collections', {
    method: 'POST', body: { id: id.value.trim(), channel: channel.value, show_path: show.checked },
  }), done);
}

function reindex(done) {
  const collection = input('collection');
  const doc = input('doc_id');
  const all = input('all', '', 'checkbox');
  adminForm('重建索引', '填写一个目标，或明确选择重建全部。原件保持不变。', [
    field('集合标识', collection), field('文档标识', doc), field('全部文档', all),
  ], '开始重建', () => {
    const body = {};
    if (collection.value.trim()) body.collection = collection.value.trim();
    if (doc.value.trim()) body.doc_id = doc.value.trim();
    if (Object.keys(body).length + Number(all.checked) !== 1) throw new Error('请选择一个重建范围。');
    return api('/admin/reindex', { method: 'POST', body });
  }, done);
}

function keyDetails(item, done) {
  const { content, panel } = dialog('授权详情');
  content.append(info([
    ['身份', item.name], ['标识', item.id], ['权限', item.scopes.map(s => scopes[s]).join('、')],
    ['原件', item.files_collections.join('、')], ['检索', item.search_collections.join('、')],
    ['正文', item.text_collections.join('、')], ['写入', item.write_collections.join('、')],
    ['可写文档', item.write_docs.map(d => d.collection + '/' + d.doc_key).join('、')],
    ['可写目录', item.write_prefixes.map(d => d.collection + '/' + d.prefix).join('、')],
    ['签发时间', dateTime(item.created_at)], ['失效时间', dateTime(item.expires_at)],
    ['撤销时间', dateTime(item.revoked_at)],
  ]));
  if (!has('admin.write') || item.revoked_at || item.id === person.id) return;
  function change(rotate) {
    const verb = rotate ? '轮换' : '撤销';
    operation(verb + '密钥', `“${item.name}”的现有密钥和登录会话将立即失效。`
      + (rotate ? '新密钥继承现有权限与到期时间。' : ''), verb,
      () => api(`/admin/keys/${idPart(item.id)}/${rotate ? 'rotate' : 'revoke'}`, { method: 'POST', body: {} }),
      response => { panel.close(); done(response); });
  }
  content.append(el('div', 'actions', button('轮换密钥', () => change(true)),
    button('撤销密钥', () => change(false), 'danger')));
}

function overview(data) {
  const cover = el('dl', 'metrics');
  for (const [name, count] of Object.entries({
    集合: data.collections, 当前文档: data.documents, 历史与当前修订: data.assets, 未解决的原件异常: data.incidents,
  })) cover.append(el('div', '', el('dt', 'sub', name), el('dd', '', count)));
  const statuses = Object.entries(data.parse_status || {}).map(([s, n]) => [state(s), n]);
  return el('div', 'pad', cover, info([['目录代次', data.catalog_generation], ['索引代次', data.index_generation], ['累计任务', data.jobs]]),
    el('h3', '', '当前正文解析状态'), statuses.length ? info(statuses) : el('p', 'sub', '暂无解析记录。'));
}

function listing(section, records, done) {
  if (!records.length) return el('p', 'pad sub', '暂无记录。');
  const columns = {
    collections: ['id', 'channel', 'show_path'],
    snapshots: ['source', 'collection', 'source_rev', 'connector', 'coverage', 'count', 'complete', 'created_at'],
    jobs: ['job_id', 'collection', 'doc_id', 'revision', 'status', 'parse_status', 'error', 'updated_at'],
    keys: ['name', 'id', 'scopes', 'created_at', 'expires_at', 'revoked_at'],
    audit: ['timestamp', 'actor', 'action', 'result', 'collection', 'doc_id', 'revision', 'asset_id', 'job_id', 'size_bytes', 'query_hash'],
    logs: ['timestamp', 'action', 'result'], usage: ['action', 'requests', 'bytes'],
  }[section];
  const labels = {
    id: '标识', channel: '写入通道', show_path: '引用显示路径', source: '来源', source_rev: '来源版本',
    connector: '接入方式', coverage: '范围', count: '条目', complete: '扫描完整', name: '身份',
    job_id: '任务标识', collection: '集合', doc_id: '文档标识', revision: '修订', status: '状态', parse_status: '正文',
    error: '异常', updated_at: '更新时间', scopes: '权限', created_at: '创建时间', expires_at: '失效时间',
    revoked_at: '撤销时间', timestamp: '时间', actor: '操作身份', action: '操作', result: '状态码', asset_id: '原件标识',
    size_bytes: '大小', query_hash: '查询摘要', requests: '请求数', bytes: '传输量',
  };
  function format(key, value) {
    if (value == null) return '—';
    if (key.endsWith('_at') || key === 'timestamp') return dateTime(value);
    if (key === 'scopes') return value.map(s => scopes[s]).join('、');
    if (key === 'show_path' || key === 'complete') return value ? '是' : '否';
    if (key === 'channel') return channels[value] || value;
    if (key === 'status' || key === 'parse_status') return state(value);
    if (key === 'bytes' || key === 'size_bytes') return bytes(value);
    return typeof value === 'object' ? JSON.stringify(value) : String(value);
  }
  const title = el('tr', '', ...columns.map(key => el('th', '', labels[key])));
  const tbody = el('tbody');
  const writable = has('admin.write');
  const actions = section === 'keys' || writable && ['collections', 'jobs'].includes(section);
  if (actions) title.prepend(el('th', '', '操作'));
  for (const item of records) {
    const row = el('tr', '', ...columns.map(key => el('td', '', format(key, item[key]))));
    if (actions) {
      const cell = el('td');
      if (section === 'keys') cell.append(button('查看', () => keyDetails(item, done), 'text'));
      if (section === 'jobs' && item.retryable) {
        cell.append(button('重试', () => operation('重试解析',
          `将重新解析“${collectionName(item.collection)}”中文档 ${item.doc_id} 的修订 ${item.revision}。原件保持不变。`,
          '确认重试', () => api(`/admin/jobs/${idPart(item.job_id)}/retry`, { method: 'POST' }), done, false), 'text'));
      }
      if (section === 'collections') {
        const verb = item.show_path ? '隐藏路径' : '显示路径';
        cell.append(button(verb, () => operation('更新路径策略',
          `在“${collectionName(item.id)}”的知识引用中${verb}。修改对整个集合生效。`, '确认',
          () => api('/admin/collections/' + idPart(item.id), { method: 'PATCH', body: { show_path: !item.show_path } }),
          done, false), 'text'));
      }
      row.prepend(cell);
    }
    tbody.append(row);
  }
  const wrap = el('div', 'table-wrap', el('table', '', el('thead', '', title), tbody));
  wrap.tabIndex = 0;
  wrap.setAttribute('role', 'region');
  wrap.setAttribute('aria-label', sections[section] + '，可横向滚动');
  return wrap;
}

export function management() {
  const readable = has('admin.read');
  const section = select('section', Object.entries(sections));
  section.setAttribute('aria-label', '管理栏目');
  const refresh = button('刷新', () => load(offset), 'outline', 'refresh');
  const toolbar = el('div', 'subnav', readable && section, readable && refresh);
  const message = status();
  const body = el('div');
  const next = button('下一页', () => load(offset + 30));
  const prev = button('上一页', () => load(offset - 30));
  const number = el('span', 'sub');
  const pager = el('div', 'pager', prev, number, next);
  pager.hidden = true;
  const root = el('section', '', heading('系统管理', '时间按上海时区显示。管理权限与资料访问权限分别配置。'),
    el('div', 'panel', toolbar, message, body, pager));
  let offset = 0;
  let inFlight;
  function done(result) {
    const summary = result.queued != null ? `已提交 ${result.queued} 项任务。` : '操作已完成。';
    if (readable) load(offset, summary);
    else notify(message, summary, 'success');
  }
  if (has('admin.write')) {
    toolbar.append(button('新建集合', () => addCollection(done)), button('重建索引', () => reindex(done)),
      button('创建密钥', () => issue(done), 'primary', 'plus'));
  }
  async function load(start, success) {
    inFlight?.abort();
    inFlight = new AbortController();
    const signal = inFlight.signal;
    const key = section.value;
    const status = key === 'status';
    const suffix = status ? '' : `?limit=31&offset=${start}`;
    notify(message, '正在读取…');
    for (const btn of [prev, next, refresh]) setBusy(btn, true);
    try {
      const data = await api('/admin/' + key + suffix, { signal });
      if (signal.aborted) return;
      offset = start;
      body.replaceChildren(status ? overview(data) : listing(key, data.results.slice(0, 30), done));
      pager.hidden = status || (!start && data.results.length <= 30);
      number.textContent = `第 ${start / 30 + 1} 页`;
      prev.disabled = !start;
      next.disabled = status || data.results.length <= 30;
      notify(message, success, 'success');
    } catch (error) {
      if (!signal.aborted) notify(message, error.message, 'error', button('重试', () => load(start)));
    } finally {
      if (!signal.aborted) for (const btn of [prev, next, refresh]) setBusy(btn, false);
    }
  }
  section.addEventListener('change', () => { body.replaceChildren(); pager.hidden = true; load(0); });
  if (readable) load(0);
  return { root };
}
