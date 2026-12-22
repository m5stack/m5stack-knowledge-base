import { $, afterDialogClose, api, button, collectionName, dateTime, dialog, el, has, heading, icon, info, person,
  run, scopes, status } from './core.js';
import { explorer } from './explorer.js';
import { documentCenter, guideSources } from './center.js';
import { HANDBOOK } from './handbook.js';
import { openAsset } from './original.js';
import { readerForm } from './evidence.js';
import { workspace } from './write.js';
import { roleName, writable } from './access.js';
import { management } from './admin.js';
import { agentGuide } from './agents.js';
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
const guestLogin = $('#guest-login');
const returnGuest = $('#return-guest');
const pages = new Map();
let currentPage;

function showSecret(visible) {
  accessKey.type = visible ? 'text' : 'password';
  reveal.textContent = visible ? '隐藏' : '显示';
  reveal.setAttribute('aria-pressed', String(visible));
}

function resetSecret() {
  accessKey.value = '';
  showSecret(false);
}

function titleForLogin() {
  $('#auth-title').textContent = shortcut()?.[0] === 'admin' ? '登录管理界面'
    : location.hash === '#agents' ? '登录后接入 MCP' : '登录知识库';
}

function showLogin(canBrowse = false) {
  $('#boot').hidden = true;
  $('#auth').hidden = false;
  returnGuest.hidden = !canBrowse;
  document.title = '登录 · M5Stack 企业知识库';
  resetSecret();
  submit.disabled = false;
  titleForLogin();
}

function invalidate() {
  // Do not let another login inherit in-memory data from the previous session.
  document.body.replaceChildren();
  location.reload();
}
channel?.addEventListener('message', invalidate);
window.addEventListener('kb-expired', invalidate, { once: true });
window.addEventListener('pageshow', event => { if (event.persisted) invalidate(); });

// Switching away from the LAN reader also drops its in-memory pages. Ask /me
// again before offering a return path. Never infer permission from the URL.
function changeView(hash) {
  history.replaceState({ page: currentPage }, '', '/' + hash);
  invalidate();
}
guestLogin.addEventListener('click', () => afterDialogClose(() => changeView('#login')));
returnGuest.addEventListener('click', () => {
  const from = history.state?.page;
  if (submit.getAttribute('aria-busy') !== 'true') changeView(['agents', 'center'].includes(from) ? '#' + from : '');
});

function signOut(message, change = false) {
  const logout = button(change ? '切换身份' : '退出登录', () => run(logout, message, '正在退出…', async () => {
    try {
      await api('/session', { method: 'DELETE' });
    } catch (error) {
      if (error.status !== 401) throw error;
    }
    channel?.postMessage('logout');
    history.replaceState(null, '', change ? '/#keys' : '/');
    invalidate();
  }), change ? 'primary' : 'outline');
  return logout;
}

function accountInfo() {
  const { content, panel } = dialog(person.guest ? '内网只读权限' : '当前账户');
  const message = status();
  const access = button(has('admin.write') || has('admin.read') ? '访问密钥' : '管理权限说明', () => {
    panel.close();
    navigate('admin', { keys: true });
    pages.get('admin').button.focus({ preventScroll: true });
  });
  const details = info([
    ['名称', person.name], ['身份', roleName()], ['权限', person.scopes.map(id => scopes[id]).join('、') || '未分配'],
    ['密钥到期', person.guest ? '' : person.expires_at ? dateTime(person.expires_at) + '（上海时间）' : '未设置'],
    ['原件', has('files.read') && person.files_collections.map(collectionName).join('、') || ''],
    ['检索', has('search') && person.search_collections.map(collectionName).join('、') || ''],
    ['正文', has('text.read') && person.text_collections.map(collectionName).join('、') || ''],
    ['可写集合', has('write') && person.write_collections.map(collectionName).join('、') || ''],
    ['可写文档', has('write') && person.write_docs.map(d => collectionName(d.collection) + ' / ' + d.doc_key).join('、') || ''],
    ['可写目录', has('write') && person.write_prefixes.map(d => collectionName(d.collection) + ' / ' + d.prefix).join('、') || ''],
  ]);
  if (person.guest) {
    content.append(details, el('p', 'sub', '当前网络允许免登录浏览已开放的资料。协作、管理和个人授权需要使用相应的密钥登录。'),
      el('div', 'actions', button('使用个人密钥登录', () => changeView('#login'), 'primary'),
        button('登录管理界面', () => changeView('#keys'))));
    return;
  }
  content.append(details, el('p', 'sub', '需要切换身份时，请先保存工作，退出后使用另一枚密钥登录。'),
  el('div', 'actions', access, signOut(message)), message);
}

function managementHelp() {
  const message = status();
  const root = el('section', 'access-help', heading('管理与访问密钥', '当前身份没有系统管理权限。'),
    el('div', 'panel pad',
      el('h2', '', '如何创建密钥？'),
      el('p', '', '请联系管理员，在「管理」中选择「创建密钥」，按需授予集合权限。每位同事和每个 Agent 都应使用独立密钥。'),
      el('p', '', '已有管理员密钥？请先保存草稿。切换身份会退出此浏览器的当前会话。'),
      el('div', 'actions', signOut(message, true), button('查看我的权限', accountInfo)),
      message));
  return { root };
}
account.addEventListener('click', accountInfo);
reveal.addEventListener('click', () => showSecret(accessKey.type === 'password'));
document.addEventListener('visibilitychange', () => {
  if (document.hidden) showSecret(false);
});

function navigate(id, options, restoring = false) {
  if (person.guest && id === 'admin') return changeView('#keys');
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
  // Restore only views already opened in this session. Never replay a request.
  if (state?.page !== currentPage && pages.get(state?.page)?.view) navigate(state.page, null, true);
});

function addPage(id, label, create) {
  const tab = button(label, () => afterDialogClose(() => navigate(id)), 'section-button');
  pages.set(id, { label, button: tab, create });
  navigation.append(tab);
  return tab;
}

function shortcut(hash = location.hash) {
  if (hash === '#admin' || hash === '#keys' || hash === '#retrieval') {
    return ['admin', { keys: hash === '#keys', retrieval: hash === '#retrieval' }];
  }
  if (hash === '#agents') return ['agents'];
  if (pages.has('center')) {
    if (hash === '#center') return ['center', { defaultSource: true }];
    if (hash === '#tutorials' && person.search_collections.includes('docs-center')) {
      return ['center', { source: 'docs-center' }];
    }
    if (hash === '#languages' && person.search_collections.includes('product-languages')) {
      return ['center', { source: 'product-languages' }];
    }
    if (hash === '#handbook' && person.search_collections.includes(HANDBOOK)) {
      return ['center', { source: HANDBOOK }];
    }
  }
  for (const id of ['search', 'files', 'facts']) {
    if (hash === '#' + id && pages.has(id)) return [id];
  }
}

const needsLogin = hash => hash === '#login' || shortcut(hash)?.[0] === 'admin';

function openShared(hash = location.hash) {
  if (!person.scopes) return;
  if (person.guest && needsLogin(hash)) return changeView(hash);
  const entry = shortcut(hash);
  if (entry) {
    history.replaceState({ page: entry[0] }, '', location.pathname);
    navigate(entry[0], entry[1], true);
    return;
  }
  const match = hash.match(/^#file\/([A-Za-z0-9_-]+)$/);
  if (!match) return;
  history.replaceState({ page: currentPage }, '', location.pathname);
  if (has('files.read')) openAsset(match[1], navigate);
  else dialog('查看原件').content.append('此账户没有原件权限。请用获准访问该集合的账户登录。');
}
window.addEventListener('hashchange', ({ newURL }) => {
  if (!returnGuest.hidden && !needsLogin(location.hash)) return invalidate();
  if (!person.scopes) return titleForLogin();
  // Escape can finish removing a dialog history entry between the fragment
  // navigation and hashchange. Keep the requested link unless a newer one won.
  const hash = new URL(newURL).hash;
  if (hash && (!location.hash || location.hash === hash)) openShared(hash);
});

function start(me) {
  if (me.guest && needsLogin(location.hash)) return showLogin(true);
  Object.assign(person, me);
  if (location.hash === '#login') history.replaceState(null, '', location.pathname);
  $('#boot').hidden = true;
  $('#auth').hidden = true;
  work.hidden = false;
  navigation.hidden = false;
  account.hidden = false;
  if (me.guest) {
    guestLogin.hidden = false;
    account.classList.add('guest');
    account.setAttribute('aria-label', '内网只读权限');
  }
  $('#username').textContent = me.name;
  $('#role-name').textContent = roleName();

  const searchable = has('search') && person.search_collections.some(id => id !== 'rules');
  if (searchable) addPage('search', '搜索', () => explorer('search', navigate));
  if (has('files.read')) addPage('files', '文件', () => explorer('files', navigate));
  if (searchable) {
    const guides = guideSources.filter(id => person.search_collections.includes(id));
    if (guides.length) {
      const central = guides[0] === 'internal-docs' || guides.length > 1;
      const label = central ? '文档中心' : collectionName(guides[0]);
      const center = addPage('center', label, () =>
        documentCenter(guides, source => explorer('center', navigate, source)));
      center.classList.add('center-tab');
      center.replaceChildren(el('span', 'full-text', label), el('span', 'short-text', label === '产品教程' ? '教程' : '文档'));
      center.setAttribute('aria-label', label);
    }
    if (person.search_collections.some(id => id !== 'rules' && !guides.includes(id))) {
      addPage('facts', '规格', () => explorer('facts', navigate));
    }
  }
  if (has('text.read') && !pages.has('search')) addPage('reader', '正文', readerForm);
  if (writable().length) addPage('write', '协作', () => workspace(navigate));
  const admin = has('admin.read') || has('admin.write');
  if (admin) addPage('admin', '管理', management);
  if (canQueryRules() || has('admin.write')) addPage('rules', '规则', () => ruleWorkspace(navigate));
  if (!admin) {
    const help = addPage('admin', '管理', managementHelp);
    help.classList.add('locked');
    help.prepend(icon('lock'));
    help.title = me.guest ? '登录管理界面' : '管理权限说明';
    help.setAttribute('aria-label', help.title);
  }
  const agents = addPage('agents', 'MCP 与 Skill 接入', () => agentGuide(navigate));
  agents.replaceChildren(el('span', 'full-text', 'MCP / Skill'), el('span', 'short-text', '接入'));
  agents.setAttribute('aria-label', 'MCP 与 Skill 接入');

  const entry = shortcut();
  if (entry) {
    history.replaceState(null, '', location.pathname);
    navigate(...entry);
  } else {
    navigate(pages.keys().next().value);
    openShared();
  }
}

login.addEventListener('submit', event => {
  event.preventDefault();
  run(submit, loginStatus, '正在验证…', async () => {
    const token = accessKey.value.trim();
    if (!token) throw new Error('请输入个人访问密钥。');
    resetSecret();
    await api('/session', { method: 'POST', body: { token } });
    try {
      const me = await api('/me');
      if (me.guest) throw new Error('登录会话未生效。请检查浏览器是否允许本站 Cookie。');
      channel?.postMessage('login');
      returnGuest.hidden = true;
      start(me);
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
