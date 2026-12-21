import { $, api, apiResponse, button, copy, el, has, heading, info, notify, person, run, sha256, status } from './core.js';
import { requestDownload } from './original.js';

const labels = {
  find_files: '查找原件', list_files: '浏览目录', get_original_file: '确认原件版本',
  search: '检索内容', facts: '查询规格', read: '阅读正文', applicable_rules: '查询规则',
  write_document: '写入文档', get_write_job: '查询写入任务',
};

function externalLink(label, href) {
  return Object.assign(el('a', 'guide-link', label), { href, target: '_blank', rel: 'noopener noreferrer' });
}

// Probe the actual endpoint with the browser session. No key is read from the browser or placed in a URL.
async function discover(signal) {
  const request = async (method, params, id) => {
    const result = await api('/mcp', {
      method: 'POST', body: { jsonrpc: '2.0', method, params, id }, signal,
      headers: { Accept: 'application/json, text/event-stream' },
    });
    if (id != null && (result?.id !== id || result.jsonrpc !== '2.0' || !result.result)) {
      throw new Error('MCP 未返回有效结果，请核对接入地址后重试。');
    }
    return result?.result;
  };
  const init = await request('initialize', {
    protocolVersion: '2025-11-25', capabilities: {},
    clientInfo: { name: 'm5stack-knowledge-base-web', version: '1.0' },
  }, 1);
  if (!init.capabilities?.tools || !init.protocolVersion) throw new Error('此服务没有提供 MCP 工具。');
  await request('notifications/initialized', {});
  const { tools } = await request('tools/list', {}, 2);
  if (!Array.isArray(tools) || !tools.every(t => typeof t?.name === 'string')) {
    throw new Error('工具清单格式异常，请重试。');
  }
  return { protocol: init.protocolVersion, tools };
}

function checkTools() {
  const message = status();
  const list = el('ul', 'tool-list');
  const check = button('检查当前工具', () => run(check, message, '正在连接 MCP…', async () => {
    list.replaceChildren();
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), 12000);
    try {
      const { protocol, tools } = await discover(timeout.signal);
      if (!tools.length) {
        notify(message, '连接成功。此密钥没有可用的资料工具，请核对集合授权。');
        return;
      }
      for (const { name } of tools) {
        list.append(el('li', '', el('code', '', name), Object.hasOwn(labels, name) && labels[name]));
      }
      notify(message, '连接成功 · MCP ' + protocol + ' · 当前身份可用 ' + tools.length + ' 个工具', 'success');
    } catch (error) {
      if (timeout.signal.aborted) throw new Error('连接超时，请重试。');
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }), 'outline', 'refresh');
  return el('div', 'probe', el('div', 'actions', check, el('p', 'sub', '只检查当前网页身份，不会调用工具。')),
    message, list);
}

function command(label, text) {
  const message = status();
  return el('div', 'skill-command', el('pre', '', el('code', '', text)),
    el('div', 'actions', button(label, () => copy(text, message), 'text'), message));
}

function skillPackage() {
  const permitted = (has('search') && person.search_collections.length) ||
    (has('files.read') && person.files_collections.length);
  if (!permitted) {
    return el('p', 'sub', '本站下载包需要检索或原件权限。当前身份可从仓库获取 Skill。');
  }
  const message = status();
  const download = button('下载 Skill 包', () => run(download, message, '正在校验下载包…', async () => {
    if (!globalThis.crypto?.subtle) throw new Error('无法校验下载包，请使用 HTTPS 或从仓库安装。');
    let response;
    try {
      response = await apiResponse('/integrations/skill.zip');
    } catch (error) {
      if (error.status === 404) throw new Error('当前服务版本未提供下载包，请从仓库安装。');
      throw error;
    }
    const checksum = response.headers.get('X-Content-SHA256');
    const size = Number(response.headers.get('Content-Length'));
    if (!/^[a-f0-9]{64}$/.test(checksum) || !Number.isSafeInteger(size) || size < 1 || size > 1024 * 1024) {
      throw new Error('下载包大小或校验信息异常，已停止下载。');
    }
    const data = await response.arrayBuffer();
    if (data.byteLength !== size || await sha256(data) !== checksum) {
      throw new Error('下载包校验失败，请重试或从仓库安装。');
    }
    requestDownload({ filename: 'm5stack-knowledge-base.zip' }, data);
    notify(message, 'SHA-256 校验通过，已发起下载。', 'success');
  }), 'outline', 'download');
  return el('div', 'skill-package', el('div', 'actions', download,
    el('p', 'sub', '解压后，将 m5stack-knowledge-base 文件夹复制到 ~/.agents/skills/。内附接入指南。')), message);
}

export function agentGuide(navigate) {
  const address = new URL('/mcp', location.origin);
  const copyStatus = status();
  const guide = externalLink('完整接入指南', $('#login .guide-link').href);
  const manager = has('admin.write');
  const guest = person.guest;
  const keys = button(guest ? '登录管理密钥' : manager ? '前往密钥管理' : '了解密钥权限', () => {
    navigate('admin', { keys: true });
    $('#sections [aria-current]')?.focus({ preventScroll: true });
  }, 'text');
  const skill = externalLink('获取 Skill', 'https://github.com/m5stack/m5stack-knowledge-base/tree/main/skills/m5stack-knowledge-base');
  const root = el('section', 'agent-guide',
    heading('MCP 与 Skill 接入', 'MCP 连接知识库，Skill 指导 Agent 找文件、核对版本和引用原文。', guide),
    el('div', 'panel pad',
      el('h2', '', '连接 MCP 服务'),
      el('div', 'endpoint', el('code', '', address.href),
        button('复制地址', () => copy(address.href, copyStatus), 'primary', 'link')),
      copyStatus,
      el('p', '', guest
        ? '在获准的公司内网选择 Streamable HTTP，使用上方 HTTPS 地址，无需填写密钥。可查找文件、检索、阅读和下载资料。自签名证书需先核对并信任。'
        : '选择 Streamable HTTP，在客户端凭据设置中填写单独签发的 Bearer 密钥。自签名证书需先核对并信任。'),
      el('div', 'actions',
        el('p', 'sub', guest ? '免登录访问仅限只读。内网以外、写入、管理、自定义权限或独立审计需要单独签发的密钥。'
          : manager ? '给每个 Agent 创建独立身份，仅授予所需集合。请勿共用管理员密钥。'
          : '请向管理员申请 Agent 专用密钥。不要把密钥放进地址、项目文件或对话。'), keys),
      checkTools()),
    el('div', 'panel pad',
      el('div', 'skill-title', el('h2', '', '安装 Codex Skill'), skill),
      skillPackage(),
      el('p', '', '从仓库安装时，请在项目根目录执行以下命令。已有同名 Skill 时请先核对版本。'),
      command('复制安装命令', 'mkdir -p "$HOME/.agents/skills"\n'
        + 'test ! -e "$HOME/.agents/skills/m5stack-knowledge-base" && \\\n'
        + '  cp -R skills/m5stack-knowledge-base "$HOME/.agents/skills/"'),
      el('p', '', '在客户端环境中配置以下变量，再运行检查命令。'),
      info([
        [el('code', '', 'BASE_URL'), el('code', '', location.origin)],
        [el('code', '', 'KB_TOKEN_FILE'), guest ? '' : '仅当前用户可读的密钥文件绝对路径'],
        [el('code', '', 'KB_CA_FILE'), '可选，已核对的服务证书 PEM 文件绝对路径'],
      ]),
      command('复制检查命令', 'python3 -I "$HOME/.agents/skills/m5stack-knowledge-base/scripts/mcp_client.py" '
        + (guest ? '--lan-readonly check' : 'check')),
      el('p', 'sub', '重启 Codex 或打开新会话，使用 $m5stack-knowledge-base 试查已授权的产品。安装 Skill 不会改变访问权限。')));
  return { root };
}
