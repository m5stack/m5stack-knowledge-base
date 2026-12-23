import { api, button, collectionName, dialog, el, field, has, input, notify, run, select,
  status, unique } from './core.js';

const permissions = [
  ['files_collections', 'files.read', '取原件'],
  ['search_collections', 'search', '检索'],
  ['text_collections', 'text.read', '读正文'],
  ['write_collections', 'write', '写入'],
];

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

function collectionGrants(container, collections) {
  const items = [...collections].map(([id, mode]) => {
    const name = collectionName(id);
    const label = name === id ? name : name + ' · ' + id;
    return [id, mode === 'upload' ? label + '（可写）' : label];
  });
  const rows = new Set();
  const list = el('div', 'grant-list');
  const add = button('添加集合权限', () => addRow().focus(), 'text', 'plus');
  function sync() {
    const taken = new Set([...rows].map(row => row.menu.value).filter(Boolean));
    for (const { menu } of rows) {
      for (const option of menu.options) {
        option.disabled = option.value !== menu.value && taken.has(option.value);
      }
    }
    add.disabled = taken.size === items.length || taken.size !== rows.size;
  }

  function addRow() {
    const menu = select('collection', items, '选择集合');
    menu.setAttribute('aria-label', '授权集合');
    const fields = permissions.map(([key]) => input(key, '', 'checkbox'));
    const switches = el('div', 'grant-scopes', ...permissions.map(([, , label], i) => field(label, fields[i])));
    const record = { menu, fields };
    const remove = button('移除', () => {
      item.remove();
      rows.delete(record);
      if (!rows.size) addRow().focus();
      else {
        sync();
        (add.disabled ? [...rows].at(-1).menu : add).focus();
      }
    }, 'text');
    const item = el('div', 'grant-row', menu, switches, remove);
    function selectScope() {
      for (const [index, control] of fields.entries()) {
        const write = permissions[index][1] === 'write';
        control.disabled = !menu.value || (write && collections.get(menu.value) !== 'upload');
        control.checked = !!menu.value && !write;
      }
      sync();
    }
    menu.addEventListener('change', selectScope);
    rows.add(record);
    list.append(item);
    selectScope();
    return menu;
  }
  addRow();
  container.append(el('p', 'sub', '选择集合后默认授予三项只读权限，可逐项取消。「写入」允许修改所选集合中的文档。'),
    list, add);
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

function grantPicker(signal) {
  const root = el('fieldset', 'grant-picker', el('legend', '', '集合权限'));
  const message = status();
  const controls = el('div');
  root.append(message, controls);
  const channels = new Map();
  let apply;
  async function load() {
    notify(message, '正在读取集合…');
    try {
      channels.clear();
      for (let offset = 0; ; offset += 500) {
        const { results } = await api('/admin/collections?limit=500&offset=' + offset, { signal });
        for (const { id, channel } of results) channels.set(id, channel);
        if (results.length < 500) break;
      }
      apply = collectionGrants(controls, channels);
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

export function issue(done) {
  const { panel, content, signal } = dialog('创建访问密钥', 'create-key');
  const name = input('name', '例如产品文档助手');
  name.required = true;
  name.maxLength = 256;
  const expiry = input('expires_at', '', 'datetime-local');
  const picker = grantPicker(signal);
  const docs = Object.assign(el('textarea'), { rows: 2, placeholder: '集合标识/文档键', name: 'write_docs' });
  const paths = Object.assign(el('textarea'), { rows: 2, placeholder: '集合标识/相对目录/', name: 'write_prefixes' });
  const read = input('admin.read', '', 'checkbox');
  const write = input('admin.write', '', 'checkbox');
  const message = status();
  const summary = status();
  const create = button('创建密钥', null, 'primary', 'plus');
  const form = el('form', 'entry',
    el('div', 'form-grid', field('身份名称', name), field('失效时间（浏览器本地时间）', expiry)),
    picker.root,
    el('details', 'extra', el('summary', '', '限定写入范围'),
      el('p', 'sub', '仅授予指定目标的写入权限。读取权限需在上方单独勾选。'),
      el('div', 'form-grid', field('文档，每行一项', docs), field('目录，每行一项', paths))),
    el('details', 'extra', el('summary', '', '授予全局管理权限'),
      el('p', 'sub', '管理权限独立于资料权限。系统管理员可签发其他密钥，请勿向普通读者或 Agent 授予该权限。'),
      el('div', 'actions', field('查看全局审计与授权', read), field('创建密钥、重建和撤回', write))),
    summary, el('div', 'issue-actions', message, create));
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
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(create, message, '正在创建…', async () => {
      const policy = {
        name: name.value.trim(), scopes: [],
        write_docs: targets(docs.value, 'doc_key'), write_prefixes: targets(paths.value, 'prefix'),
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
      if (read.checked) policy.scopes.push('admin.read');
      if (write.checked) policy.scopes.push('admin.write');
      if (!policy.scopes.length) throw new Error('请授权至少一个集合或选择管理权限。');
      const result = await issueKey('/admin/keys', policy, create);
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
