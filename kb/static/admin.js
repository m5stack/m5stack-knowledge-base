import { afterDialogClose, api, button, bytes, collectionName, dateTime, dialog, el, field, has, heading, idPart,
  info, input, notify, person, run, scopes, select, setBusy, status } from './core.js';
import { issue, issueKey, showToken } from './key-form.js';
import { parseStates } from './original.js';
import { retrievalOverview } from './retrieval.js';
import { insights } from './insights.js';

const sections = {
  status: '运行概况', keys: '访问密钥', retrieval: '检索与模型', collections: '集合', jobs: '任务',
  snapshots: '来源快照', audit: '审计记录', logs: '失败记录', usage: '用量',
};
const channels = { upload: '授权上传', sync: '只读同步', rules: '规则发布' };
const state = s => Object.hasOwn(parseStates, s) ? parseStates[s] : s;

function operation(title, description, actionLabel, perform, onSuccess, highImpact = true) {
  const { panel, content } = dialog(title);
  const message = status();
  const confirm = button(actionLabel, () => run(confirm, message, '正在提交…', async () => {
    const response = await perform(confirm);
    if (!panel.open && response.token) {
      onSuccess({ discarded: true });
      return;
    }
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
    });
  });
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

function keyState(item) {
  if (item.revoked_at) return '已撤销';
  if (item.expires_at && Date.parse(item.expires_at) <= Date.now()) return '已过期';
  return item.id === person.id ? '当前身份' : '有效';
}

function keyDetails(item, done) {
  const { content, panel } = dialog('授权详情');
  content.append(info([
    ['身份', item.name], ['状态', keyState(item)], ['标识', item.id], ['权限', item.scopes.map(s => scopes[s]).join('、')],
    ['原件', item.files_collections.join('、')], ['检索', item.search_collections.join('、')],
    ['正文', item.text_collections.join('、')], ['写入', item.write_collections.join('、')],
    ['可写文档', item.write_docs.map(d => d.collection + '/' + d.doc_key).join('、')],
    ['可写目录', item.write_prefixes.map(d => d.collection + '/' + d.prefix).join('、')],
    ['签发时间', dateTime(item.created_at)], ['失效时间', dateTime(item.expires_at)],
    ['撤销时间', dateTime(item.revoked_at)],
  ]));
  if (item.id === person.id) {
    content.append(el('p', 'sub', '如需更换当前密钥，请使用另一位有系统管理权限的身份操作。'));
  }
  if (!has('admin.write') || keyState(item) !== '有效') return;
  function change(rotate) {
    const verb = rotate ? '轮换' : '撤销';
    operation(verb + '密钥', `“${item.name}”的现有密钥和登录会话将立即失效。`
      + (rotate ? '新密钥继承现有权限与到期时间。' : ''), verb,
      submit => rotate ? issueKey(`/admin/keys/${idPart(item.id)}/rotate`, {}, submit)
        : api(`/admin/keys/${idPart(item.id)}/revoke`, { method: 'POST', body: {} }),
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
  return el('div', 'pad library-status', el('h2', '', '知识库状态'), cover,
    el('div', 'status-details',
      el('section', '', el('h3', '', '目录与任务'),
        info([['目录代次', data.catalog_generation], ['索引代次', data.index_generation], ['累计任务', data.jobs]])),
      el('section', '', el('h3', '', '当前正文解析状态'),
        statuses.length ? info(statuses) : el('p', 'sub', '暂无解析记录。'))));
}

function listing(section, records, done, previous) {
  if (!records.length) return el('p', 'pad sub', '暂无记录。');
  const columns = {
    collections: ['id', 'channel', 'show_path'],
    snapshots: ['source', 'collection', 'source_rev', 'connector', 'coverage', 'count', 'complete', 'created_at'],
    jobs: ['job_id', 'collection', 'doc_id', 'revision', 'status', 'parse_status', 'error', 'updated_at'],
    keys: ['name', 'state', 'scopes', 'created_at', 'expires_at', 'revoked_at'],
    audit: ['timestamp', 'actor', 'action', 'result', 'collection', 'doc_id', 'revision', 'asset_id', 'job_id', 'size_bytes', 'query_hash'],
    logs: ['timestamp', 'action', 'result'], usage: ['action', 'requests', 'bytes'],
  }[section];
  const labels = {
    id: '标识', state: '状态', channel: '写入通道', show_path: '引用显示路径', source: '来源', source_rev: '来源版本',
    connector: '接入方式', coverage: '范围', count: '条目', complete: '扫描完整', name: '身份',
    job_id: '任务标识', collection: '集合', doc_id: '文档标识', revision: '修订', status: '状态', parse_status: '正文',
    error: '异常', updated_at: '更新时间', scopes: '权限', created_at: '创建时间', expires_at: '失效时间',
    revoked_at: '撤销时间', timestamp: '时间', actor: '操作身份', action: '操作', result: '状态码', asset_id: '原件标识',
    size_bytes: '大小', query_hash: '查询摘要', requests: '请求数', bytes: '登记大小',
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
  const reuse = section === 'keys' && previous?.classList.contains('key-table');
  const tbody = reuse ? previous.querySelector('tbody') : el('tbody');
  const existing = new Map(Array.from(tbody.rows, row => [row.record.id, row]));
  const writable = has('admin.write');
  const actions = section === 'keys' || writable && ['collections', 'jobs'].includes(section);
  if (actions) title.prepend(el('th', '', '操作'));
  for (const [index, item] of records.entries()) {
    if (section === 'keys') {
      let row = existing.get(item.id);
      if (!row) {
        row = el('tr', '', el('td', '', button('查看', () => keyDetails(row.record, done), 'text')),
          ...columns.map(() => el('td')));
      }
      existing.delete(item.id);
      row.record = item;
      columns.forEach((key, i) => {
        const value = key === 'state' ? keyState(item) : format(key, item[key]);
        if (row.cells[i + 1].textContent !== value) row.cells[i + 1].textContent = value;
      });
      if (tbody.rows[index] !== row) tbody.insertBefore(row, tbody.rows[index] || null);
      continue;
    }
    const row = el('tr', '', ...columns.map(key => el('td', '', format(key, item[key]))));
    if (actions) {
      const cell = el('td');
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
  for (const row of existing.values()) row.remove();
  if (reuse) return previous;
  const wrap = el('div', 'table-wrap', el('table', '', el('thead', '', title), tbody));
  if (section === 'keys') wrap.classList.add('key-table');
  wrap.tabIndex = 0;
  wrap.setAttribute('role', 'region');
  wrap.setAttribute('aria-label', sections[section] + '，可横向滚动');
  return wrap;
}

export function management() {
  const readable = has('admin.read');
  const writable = has('admin.write');
  const section = select('section', Object.entries(sections));
  section.setAttribute('aria-label', '管理栏目');
  const timezone = el('span', 'sub', '时间按上海时区显示');
  const refresh = button('刷新', () => {
    if (body.getAttribute('aria-busy') !== 'true') load(section.value === 'audit' ? 0 : offset, '', true);
  }, 'outline', 'refresh');
  const toolbar = el('div', 'subnav', readable && section, readable && refresh);
  const message = status();
  const activity = el('div');
  const body = el('div', 'admin-records');
  const next = button('下一页', () => requestPage(offset + 30));
  const prev = button('上一页', () => requestPage(offset - 30));
  const number = el('span', 'sub');
  const pager = el('div', 'pager', prev, number, next);
  pager.hidden = true;
  const keys = button('访问密钥', () => {
    section.value = section.value === 'keys' ? 'status' : 'keys';
    changeSection();
  });
  const create = button('创建密钥', () => afterDialogClose(() => issue(done)), 'primary', 'plus');
  const explanation = !readable ? '当前身份可创建密钥和集合，没有查看已有密钥或审计记录的权限。'
    : !writable ? '当前身份仅可查看管理信息。创建、轮换或撤销密钥需要系统管理权限。'
    : '可为同事和 Agent 创建独立密钥。管理权限与资料访问权限分别配置。';
  const root = el('section', 'management', heading('系统管理', explanation, readable && keys, writable && create),
    el('div', 'panel', toolbar, message, activity, body, pager));
  let offset = 0;
  const before = new Map();
  let inFlight, report;
  if (writable) {
    toolbar.append(button('新建集合', () => addCollection(done)), button('重建索引', () => reindex(done)));
  }
  if (readable) {
    toolbar.append(timezone);
  } else {
    body.append(el('p', 'pad', '请使用已知的集合标识授权。如需查看密钥列表，请切换到有管理查看权限的身份。'));
  }
  function done(result) {
    const summary = result.discarded ? '密钥已经签发，窗口已关闭。请轮换或撤销该密钥。'
      : result.queued != null ? `已提交 ${result.queued} 项任务。` : '操作已完成。';
    if (!readable) notify(message, summary, result.discarded ? 'warn' : 'success');
    else if (result.token || result.discarded) openKeys(summary);
    else load(offset, summary);
  }
  function openKeys(summary) {
    section.value = 'keys';
    changeSection(summary);
  }
  function changeSection(success) {
    keys.textContent = section.value === 'keys' ? '运行概况' : '访问密钥';
    timezone.hidden = section.value === 'retrieval';
    offset = 0;
    before.clear();
    report?.cancel();
    report = null;
    activity.replaceChildren();
    body.replaceChildren();
    pager.hidden = true;
    load(0, success);
  }
  function requestPage(start) {
    if (body.getAttribute('aria-busy') !== 'true') load(start);
  }
  async function load(start, success, fresh = false) {
    inFlight?.abort();
    inFlight = new AbortController();
    const signal = inFlight.signal;
    const key = section.value;
    const summary = key === 'status' || key === 'retrieval';
    const suffix = summary ? '' : key !== 'audit' ? `?limit=31&offset=${start}`
      : '?limit=31' + (!fresh && before.has(start) ? '&before_id=' + before.get(start) : '');
    notify(message, '正在读取…');
    body.setAttribute('aria-busy', 'true');
    for (const btn of [prev, next, refresh]) setBusy(btn, true);
    if (key === 'status') {
      if (!report) {
        report = insights();
        activity.append(report.root);
      }
      report.load();
    }
    try {
      const data = await api('/admin/' + key + suffix, { signal });
      if (signal.aborted) return;
      if (fresh) before.clear();
      if (key === 'audit' && data.results.length) {
        // 固定第一页上界，返回上一页时跳过读列表本身产生的审计记录。
        if (!start) before.set(0, data.results[0].id + 1);
        if (data.results.length > 30) before.set(start + 30, data.results[29].id);
      }
      offset = start;
      const result = key === 'retrieval' ? retrievalOverview(data)
        : key === 'status' ? overview(data) : listing(key, data.results.slice(0, 30), done, body.firstElementChild);
      if (key === 'usage' && data.filtered === true) {
        body.replaceChildren(el('p', 'pad sub', '累计用量已剔除测试流量，来源待确认的历史记录暂不计入。'
          + '登记大小仅统计成功请求的原件和 Skill 包，不代表实际传输量。审计记录和失败记录保持原样。'), result);
      } else if (body.firstElementChild !== result) body.replaceChildren(result);
      pager.hidden = summary || (!start && data.results.length <= 30);
      number.textContent = `第 ${start / 30 + 1} 页`;
      prev.disabled = !start;
      next.disabled = summary || data.results.length <= 30;
      notify(message, success, 'success');
    } catch (error) {
      if (signal.aborted) return;
      if (key === 'retrieval' && error.status === 404) {
        body.replaceChildren();
        notify(message, '当前服务版本未提供检索与模型报告。');
      } else {
        notify(message, error.message, 'error', button('重试', () => load(start, '', fresh)));
      }
    } finally {
      if (!signal.aborted) {
        body.setAttribute('aria-busy', 'false');
        for (const btn of [prev, next, refresh]) setBusy(btn, false);
      }
    }
  }
  section.addEventListener('change', () => changeSection());
  return { root, show(options) {
    if (!readable) return;
    if (options?.keys) openKeys();
    else if (options?.retrieval) {
      section.value = 'retrieval';
      changeSection();
    } else if (!inFlight) load(0);
  } };
}
