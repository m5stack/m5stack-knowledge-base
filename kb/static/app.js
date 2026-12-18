import { $, api, button, collectionName, dialog, el, has, info, notify, person, run, scopes, status } from './core.js';
import { explorer } from './explorer.js';
import { openAsset } from './original.js';
import { readerForm } from './evidence.js';
import { workspace } from './write.js';
import { writable } from './access.js';
import { management } from './admin.js';
import { canQueryRules, ruleWorkspace } from './rules.js';

const channel = 'BroadcastChannel' in window ? new BroadcastChannel('kb-session') : null;
const login = $('#login');
const accessKey = $('#access-key');
const reveal = $('#reveal');
const submit = login.querySelector('button[type=submit]');
const loginStatus = $('#login-status');
const work = $('#work');
const navigation = $('#sections');
const account = $('#account');
const pages = new Map();
let currentPage;

function resetSecret() {
  accessKey.value = '';
  accessKey.type = 'password';
  reveal.textContent = '显示';
  reveal.setAttribute('aria-pressed', 'false');
}

function showLogin(error = '') {
  $('#boot').hidden = true;
  $('#auth').hidden = false;
  document.title = '登录 · M5Stack 企业知识库';
  resetSecret();
  submit.disabled = false;
  notify(loginStatus, error, 'error');
}

function invalidate() {
  // Do not let another login inherit in-memory data from the previous session.
  document.body.replaceChildren();
  location.reload();
}
channel?.addEventListener('message', invalidate);
window.addEventListener('kb-expired', invalidate, { once: true });
window.addEventListener('pageshow', event => { if (event.persisted) invalidate(); });

function accountInfo() {
  const { content } = dialog('当前账户');
  const message = status();
  const logout = button('退出登录', () => run(logout, message, '正在退出…', async () => {
    try {
      await api('/session', { method: 'DELETE' });
    } catch (error) {
      if (error.status !== 401) throw error;
    }
    channel?.postMessage('logout');
    history.replaceState(null, '', '/');
    invalidate();
  }));
  content.append(info([
    ['名称', person.name], ['权限', person.scopes.map(id => scopes[id]).join('、') || '未分配'],
    ['原件', has('files.read') && person.files_collections.map(collectionName).join('、') || ''],
    ['检索', has('search') && person.search_collections.map(collectionName).join('、') || ''],
    ['正文', has('text.read') && person.text_collections.map(collectionName).join('、') || ''],
    ['可写集合', has('write') && person.write_collections.map(collectionName).join('、') || ''],
    ['可写文档', has('write') && person.write_docs.map(d => collectionName(d.collection) + ' / ' + d.doc_key).join('、') || ''],
    ['可写目录', has('write') && person.write_prefixes.map(d => collectionName(d.collection) + ' / ' + d.prefix).join('、') || ''],
  ]), el('div', 'actions', logout), message);
}
account.addEventListener('click', accountInfo);
reveal.addEventListener('click', () => {
  const visible = accessKey.type === 'password';
  accessKey.type = visible ? 'text' : 'password';
  reveal.textContent = visible ? '隐藏' : '显示';
  reveal.setAttribute('aria-pressed', String(visible));
});

function navigate(id, options, restoring = false) {
  const page = pages.get(id);
  if (!page) return;
  if (!currentPage) history.scrollRestoration = 'manual';
  else if (currentPage !== id) pages.get(currentPage).scroll = window.scrollY;
  if (!restoring && id !== currentPage) {
    // Replace the initial entry, or a detail dialog that just opened its editor.
    if (!currentPage || history.state?.panel) history.replaceState({ page: id }, '');
    else history.pushState({ page: id }, '');
  }
  currentPage = id;
  if (!page.view) {
    page.view = page.create();
    work.append(page.view.root);
  }
  for (const [name, item] of pages) {
    if (item.view) item.view.root.hidden = name !== id;
    if (name === id) item.button.setAttribute('aria-current', 'page');
    else item.button.removeAttribute('aria-current');
  }
  page.view.show?.(options);
  document.title = page.label + ' · M5Stack 企业知识库';
  if (restoring) page.button.focus({ preventScroll: true });
  window.scrollTo(0, restoring ? page.scroll || 0 : 0);
}

window.addEventListener('popstate', ({ state }) => {
  for (const panel of [...document.querySelectorAll('dialog[open]')].reverse()) {
    if (panel.getAttribute('aria-labelledby') === state?.panel) break;
    panel.close();
  }
  // Restore only views already opened in this session. Never replay a request.
  if (state?.page !== currentPage && pages.get(state?.page)?.view) navigate(state.page, null, true);
});

function addPage(id, label, create) {
  const tab = button(label, () => navigate(id), 'section-button');
  pages.set(id, { label, button: tab, create });
  navigation.append(tab);
}

function openShared() {
  const match = location.hash.match(/^#file\/([A-Za-z0-9_-]+)$/);
  if (!match || !person.scopes) return;
  history.replaceState({ page: currentPage }, '', location.pathname);
  if (has('files.read')) openAsset(match[1], navigate);
  else dialog('查看原件').content.append('此账户没有原件权限。请用获准访问该集合的账户登录。');
}
window.addEventListener('hashchange', openShared);

function start(me) {
  Object.assign(person, me);
  $('#boot').hidden = true;
  $('#auth').hidden = true;
  work.hidden = false;
  navigation.hidden = false;
  account.hidden = false;
  $('#username').textContent = me.name;

  if (has('files.read')) addPage('files', '文件', () => explorer('files', navigate));
  if (has('search') && person.search_collections.some(id => id !== 'rules')) {
    addPage('search', '内容', () => explorer('search', navigate));
    addPage('facts', '规格', () => explorer('facts', navigate));
  }
  if (has('text.read') && !pages.has('search')) addPage('reader', '正文', readerForm);
  if (writable().length) addPage('write', '协作', () => workspace(navigate));
  if (has('admin.read') || has('admin.write')) addPage('admin', '管理', management);
  if (canQueryRules() || has('admin.write')) addPage('rules', '规则', () => ruleWorkspace(navigate));
  if (pages.size) navigate(pages.keys().next().value);
  else work.append(el('p', 'panel pad', '当前账户暂无可用权限。请联系管理员核对集合和授权。'));
  openShared();
}

login.addEventListener('submit', event => {
  event.preventDefault();
  run(submit, loginStatus, '正在验证…', async () => {
    const token = accessKey.value.trim();
    if (!token) throw new Error('请输入个人访问密钥。');
    resetSecret();
    await api('/session', { method: 'POST', body: { token } });
    channel?.postMessage('login');
    try {
      start(await api('/me'));
      pages.get(currentPage)?.button.focus();
    } catch (error) {
      if (error.status === 401) throw new Error('无法建立登录会话。请检查浏览器是否允许本站 Cookie。');
      throw error;
    }
  });
});

async function boot() {
  const splash = $('#boot');
  splash.textContent = '正在检查登录状态…';
  try {
    start(await api('/me'));
  } catch (error) {
    if (error.status === 401) showLogin();
    else splash.replaceChildren(error.message, button('重试', boot));
  }
}
boot();
