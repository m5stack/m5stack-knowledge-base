import { api, button, collectionName, copy, dialog, el, field, has, input, notify, run, select,
  status, unique } from './core.js';

const permissions = [
  ['files_collections', 'files.read', '取原件'],
  ['search_collections', 'search', '检索'],
  ['text_collections', 'text.read', '读正文'],
  ['write_collections', 'write', '写入'],
];

const presets = {
  reader: ['检索与正文', ['search', 'text.read'], '可检索和阅读正文，不能下载原件。'],
  readonly: ['完整只读', ['files.read', 'search', 'text.read'], '可检索、阅读正文和下载原件。'],
  search: ['仅检索', ['search'], '只能检索和查看结果片段。'],
  files: ['仅原件', ['files.read'], '只能浏览文件和下载原件。'],
  custom: ['自定义', [], '逐个集合设置权限，也可限定写入范围或授予管理权限。'],
};

export async function issueKey(path, body, submit) {
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const headers = { 'Idempotency-Key': key };
  let result;
  try {
    result = await api(path, { method: 'POST', body, headers });
    if (result.token) return result;
  } catch (error) {
    if (error.status && error.code !== 'write_outcome_unknown') throw error;
    // 只读回执，绝不重放签发。查询也失败时保留操作标识供人工核对。
    result = await api('/admin/key-operation', { headers }).catch(() => null);
  }
  submit.disabled = true;
  throw new Error(result?.id ? `密钥已签发，请核对授权 ${result.id} 并轮换或撤销，切勿重复提交。`
    : `签发可能已生效，请先核对授权，切勿重复提交。操作标识 ${key}`);
}

export function showToken(result) {
  const { content, panel, signal } = dialog('保存新密钥');
  const message = status();
  const token = input('token', '', 'password');
  token.readOnly = true;
  token.value = result.token;
  function display(visible) {
    token.type = visible ? 'text' : 'password';
    reveal.textContent = visible ? '隐藏' : '显示';
    reveal.setAttribute('aria-pressed', String(visible));
  }
  const reveal = button('显示', () => display(token.type === 'password'));
  display(false);
  panel.addEventListener('close', () => { token.value = ''; }, { once: true });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) display(false);
  }, { signal });
  const copy = button('复制密钥', () => run(copy, message, '正在复制…', async () => {
    try {
      await navigator.clipboard.writeText(token.value);
      notify(message, '已复制，请保存到凭据管理器。', 'success');
    } catch {
      notify(message, '浏览器未允许直接复制。请点击「显示」，选中密钥并手动复制。');
    }
  }), 'primary');
  content.append(el('p', '', '“' + result.name + '”的密钥只展示一次。请妥善保存，勿粘贴到对话或项目文件中。'),
    field('访问密钥', token), el('div', 'actions', copy, reveal), message);
}

function manualGrants(container) {
  const controls = permissions.map(([key, , label]) => {
    const control = input(key, '输入集合标识');
    container.append(field(label, control));
    return [key, control];
  });
  return policy => {
    for (const [key, control] of controls) {
      policy[key] = unique(control.value.split(/[\s,，]+/).filter(Boolean));
    }
  };
}

function quickGrants(container, collections, count) {
  const query = input('collection_filter', '输入集合名称或标识', 'search');
  query.setAttribute('aria-label', '筛选集合');
  query.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) event.preventDefault();
  });
  const list = el('div', 'collection-options');
  const entries = [...collections.keys()].map(id => {
    const box = input('collections', '', 'checkbox');
    box.value = id;
    const name = collectionName(id);
    const label = field(name, box);
    label.title = id;
    list.append(label);
    return { box, label, keywords: (name + ' ' + id).toLowerCase() };
  });
  const empty = el('p', 'sub', '没有匹配的集合，请换个关键词。');
  const match = button('全选匹配项', () => {
    for (const { box, label } of entries) if (!label.hidden) box.checked = true;
    update();
  }, 'text');
  const clear = button('清空选择', () => {
    for (const { box } of entries) box.checked = false;
    update();
  }, 'text');
  const selected = () => entries.filter(item => item.box.checked).map(item => item.box.value);
  function update() {
    const term = query.value.trim().toLowerCase();
    for (const item of entries) item.label.hidden = !item.keywords.includes(term);
    const visible = entries.filter(item => !item.label.hidden);
    const total = selected().length;
    const hidden = total - visible.filter(item => item.box.checked).length;
    count.textContent = '已选 ' + total + ' 个集合' + (hidden ? '（筛选外 ' + hidden + ' 个）' : '');
    empty.hidden = visible.length > 0;
    match.textContent = term ? '全选匹配项' : '全选 ' + entries.length + ' 项';
    match.disabled = visible.every(item => item.box.checked);
    clear.disabled = !total;
  }
  query.addEventListener('input', update);
  list.addEventListener('change', update);
  container.append(el('div', 'collection-filter', query, match, clear), list, empty);
  update();
  return selected;
}

function collectionGrants(container, collections, selected, defaults) {
  const items = [...collections].map(([id, mode]) => {
    const name = collectionName(id);
    const label = name === id ? name : name + ' · ' + id;
    return [id, mode === 'upload' ? label + '（可写）' : label];
  });
  const rows = new Set();
  const list = el('div', 'grant-list');
  const add = button('添加集合权限', () => { addRow().focus(); sync(); }, 'text', 'plus');
  function sync() {
    const taken = new Set([...rows].map(row => row.menu.value).filter(Boolean));
    for (const { menu } of rows) {
      for (const option of menu.options) {
        option.disabled = option.value !== menu.value && taken.has(option.value);
      }
    }
    add.disabled = taken.size === items.length || taken.size !== rows.size;
  }

  function addRow(id = '') {
    const menu = select('collection', items, '选择集合');
    menu.value = id;
    menu.setAttribute('aria-label', '授权集合');
    const fields = permissions.map(([key]) => input(key, '', 'checkbox'));
    const switches = el('div', 'grant-scopes', ...permissions.map(([, , label], i) => field(label, fields[i])));
    const record = { menu, fields };
    const remove = button('移除', () => {
      item.remove();
      rows.delete(record);
      if (!rows.size) addRow();
      sync();
      (add.disabled ? [...rows].at(-1).menu : add).focus();
    }, 'text');
    const item = el('div', 'grant-row', menu, switches, remove);
    function selectScope() {
      for (const [index, control] of fields.entries()) {
        const write = permissions[index][1] === 'write';
        control.disabled = !menu.value || (write && collections.get(menu.value) !== 'upload');
        control.checked = !!menu.value && defaults.includes(permissions[index][1]);
      }
    }
    menu.addEventListener('change', () => { selectScope(); sync(); });
    rows.add(record);
    list.append(item);
    selectScope();
    return menu;
  }
  if (selected.length) selected.forEach(id => addRow(id));
  else addRow();
  sync();
  container.append(list, add);
  return policy => {
    for (const { menu, fields } of rows) {
      if (!menu.value) continue;
      if (!fields.some(c => c.checked)) throw new Error('请为已选集合勾选至少一项权限，或移除该集合。');
      fields.forEach((control, i) => {
        if (control.checked && !control.disabled) policy[permissions[i][0]].push(menu.value);
      });
    }
  };
}

function grantPicker(signal, preset, count) {
  const root = el('fieldset', 'grant-picker', el('legend', '', '授权集合'));
  const message = status();
  const controls = el('div');
  root.append(message, controls);
  const channels = new Map();
  let apply;
  let selected;
  let previous = preset.value;
  const quick = el('div', 'quick-grants');
  function switchMode() {
    if (!selected) return;
    if (preset.value === 'custom') {
      controls.replaceChildren();
      apply = collectionGrants(controls, channels, selected(), presets[previous][1]);
    } else {
      controls.replaceChildren(quick);
      previous = preset.value;
      apply = policy => {
        const ids = selected();
        for (const [key, scope] of permissions) {
          if (presets[preset.value][1].includes(scope)) policy[key] = ids;
        }
      };
    }
  }
  preset.addEventListener('change', switchMode);
  async function load() {
    notify(message, '正在读取集合…');
    try {
      channels.clear();
      for (let offset = 0; ; offset += 500) {
        const { results } = await api('/admin/collections?limit=500&offset=' + offset, { signal });
        for (const { id, channel } of results) {
          // PDF extraction is an internal index. The API grants only the source collection.
          if (id !== 'pdf-extractions') channels.set(id, channel);
        }
        if (results.length < 500) break;
      }
      selected = quickGrants(quick, channels, count);
      switchMode();
      notify(message);
    } catch (error) {
      if (!signal.aborted) notify(message, error.message, 'error', button('重新读取集合', load));
    }
  }
  if (has('admin.read')) load();
  else {
    notify(message, '当前身份无法列出集合。请填写已知的集合标识，多项用逗号隔开。');
    controls.className = 'form-grid';
    apply = manualGrants(controls);
  }
  return {
    root,
    fill(policy) {
      if (!apply) throw new Error('请等待读取集合完成，失败时可重试。');
      for (const [key] of permissions) policy[key] = [];
      apply(policy);
      for (const { collection } of [...policy.write_docs, ...policy.write_prefixes]) {
        if (has('admin.read') && channels.get(collection) !== 'upload') {
          throw new Error('指定文档或目录须属于可写集合。');
        }
        if (policy.write_collections.includes(collection)) {
          throw new Error('已授权写入整个集合。要限定为文档或目录，请先取消该集合的「写入」。');
        }
      }
    },
  };
}

function targets(text, property) {
  const values = unique(text.split('\n').map(line => line.trim()).filter(Boolean));
  return values.map(line => {
    const slash = line.indexOf('/');
    if (slash < 1 || slash === line.length - 1) throw new Error('请按每行一项，用斜杠分隔集合和目标。');
    return { collection: line.slice(0, slash), [property]: line.slice(slash + 1) };
  });
}

function previewRequest(policy) {
  const { content } = dialog('API 请求预览', 'key-preview');
  const body = JSON.stringify(policy, null, 2);
  const message = status();
  const json = Object.assign(el('textarea'), { value: body, readOnly: true, rows: 12 });
  content.append(
    el('p', '', '预览不会签发密钥。请在可信的管理端使用带 admin.write 权限的密钥发送请求。'),
    el('code', '', 'POST ' + location.origin + '/api/v1/admin/keys'),
    el('code', '', 'Authorization: Bearer <管理员密钥>\nContent-Type: application/json\nIdempotency-Key: <本次签发的唯一标识>'),
    field('JSON 请求体', json),
    el('p', 'sub', '首次成功返回 201。请立即保存响应中的 token，同一请求标识重试只返回回执。'),
    el('div', 'actions', button('复制 JSON', () => copy(body, message, '已复制请求体。'), 'primary'), message));
}

export function issue(done) {
  const { panel, content, signal } = dialog('创建访问密钥', 'create-key');
  const name = input('name', '例如产品文档助手');
  name.required = true;
  name.maxLength = 256;
  const expiry = input('expires_at', '', 'datetime-local');
  const preset = select('preset', Object.entries(presets).map(([id, [label]]) => [id, label]));
  if (!has('admin.read')) preset.value = 'custom';
  const hint = el('p', 'sub');
  const count = el('span', 'sub');
  count.setAttribute('role', 'status');
  const picker = grantPicker(signal, preset, count);
  const docs = Object.assign(el('textarea'), { rows: 2, placeholder: '集合标识/文档键', name: 'write_docs' });
  const paths = Object.assign(el('textarea'), { rows: 2, placeholder: '集合标识/相对目录/', name: 'write_prefixes' });
  const read = input('admin.read', '', 'checkbox');
  const write = input('admin.write', '', 'checkbox');
  const message = status();
  const summary = status();
  const create = button('创建密钥', null, 'primary', 'plus');
  const preview = button('API 预览', () => {
    if (!form.reportValidity()) return;
    try {
      const policy = buildPolicy();
      notify(message);
      previewRequest(policy);
    } catch (error) {
      notify(message, error.message, 'error');
    }
  }, 'text');
  const advanced = el('fieldset', 'advanced-grants',
    el('details', 'extra', el('summary', '', '限定写入范围'),
      el('p', 'sub', '仅授予指定目标的写入权限。读取权限需在上方单独勾选。'),
      el('div', 'form-grid', field('文档，每行一项', docs), field('目录，每行一项', paths))),
    el('details', 'extra', el('summary', '', '授予全局管理权限'),
      el('p', 'sub', '管理权限独立于资料权限。系统管理员可签发其他密钥，请勿向普通读者或 Agent 授予该权限。'),
      el('div', 'actions', field('查看全局审计与授权', read), field('创建密钥、重建和撤回', write))),
    summary);
  const form = el('form', 'entry',
    el('div', 'form-grid', field('身份名称', name),
      has('admin.read') && field('权限模板', preset), field('失效时间（可选，本地时间）', expiry)),
    has('admin.read') && hint, picker.root, advanced,
    el('div', 'issue-actions', count, message, preview, create));
  function switchPreset() {
    advanced.hidden = advanced.disabled = preset.value !== 'custom';
    count.hidden = !advanced.hidden;
    if (advanced.hidden) {
      docs.value = paths.value = '';
      read.checked = write.checked = false;
      for (const section of advanced.querySelectorAll('details')) section.open = false;
    }
    hint.textContent = presets[preset.value][2] + (advanced.hidden ? '' : '切回只读模板会恢复原选择并清除自定义设置。');
    review();
  }
  preset.addEventListener('change', switchPreset);
  switchPreset();
  content.append(form);
  name.focus();
  function review() {
    if (!create.disabled && message.classList.contains('error')) notify(message);
    // Keep any privileged grants visible when the advanced sections are folded.
    const grants = [];
    if (docs.value.trim() || paths.value.trim()) grants.push('写入指定文档或目录');
    if (read.checked) grants.push('查看全局审计与授权');
    if (write.checked) grants.push('系统管理（可签发其他密钥）');
    notify(summary, grants.length ? '额外授权包括' + grants.join('、') + '。' : '', 'warn');
  }
  form.addEventListener('input', review);
  picker.root.addEventListener('click', event => {
    if (event.target.closest('button')) review();
  });
  function buildPolicy() {
    const custom = preset.value === 'custom';
    const policy = {
      name: name.value.trim(), scopes: [],
      write_docs: custom ? targets(docs.value, 'doc_key') : [],
      write_prefixes: custom ? targets(paths.value, 'prefix') : [],
    };
    if (!policy.name) throw new Error('请输入身份名称。');
    if (expiry.value) {
      if (new Date(expiry.value).getTime() <= Date.now()) throw new Error('失效时间必须在当前时间之后。');
      policy.expires_at = new Date(expiry.value).toISOString();
    }
    picker.fill(policy);
    for (const [key, scope] of permissions) if (policy[key].length) policy.scopes.push(scope);
    if ((policy.write_docs.length || policy.write_prefixes.length) && !policy.write_collections.length) {
      policy.scopes.push('write');
    }
    if (custom && read.checked) policy.scopes.push('admin.read');
    if (custom && write.checked) policy.scopes.push('admin.write');
    if (!policy.scopes.length) throw new Error(custom ? '请授权至少一个集合或选择管理权限。' : '请至少选择一个集合。');
    return policy;
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(create, message, '正在创建…', async () => {
      preview.disabled = true;
      let result;
      try {
        result = await issueKey('/admin/keys', buildPolicy(), create);
      } finally {
        preview.disabled = create.disabled;
      }
      if (!panel.open) {
        done({ discarded: true });
        return;
      }
      panel.close();
      done(result);
      showToken(result);
    });
  });
}
