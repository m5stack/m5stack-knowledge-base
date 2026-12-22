import { $, api, apiResponse, button, copy, el, has, heading, info, notify, person, run, sha256, status } from './core.js';
import { requestDownload } from './original.js';

const labels = {
  find_files: '查找原件', list_files: '浏览目录', get_original_file: '确认原件版本',
  search: '统一搜索', facts: '只查规格', read: '阅读正文', applicable_rules: '查询规则',
  docs_center: '查看产品教程的目录、语言和版本',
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
    notify(message, 'SHA-256 校验通过，已发起下载。', 'success', el('code', '', checksum));
  }), 'outline', 'download');
  return el('div', 'skill-package', el('div', 'actions', download,
    el('p', 'sub', '请核对下方 SHA-256，解压后进入包含 AGENT-SETUP.md 的目录。')), message);
}

// Accept the extracted archive and a checkout. Do not merge into an existing
// Skill directory or follow a dangling symlink at the destination.
const installSkill = `(
  src=m5stack-knowledge-base
  target="$HOME/.agents/skills/$src"
  [ -f "$src/SKILL.md" ] || src="skills/$src"
  [ -f "$src/SKILL.md" ] &&
    [ ! -e "$target" ] && [ ! -L "$target" ] &&
    mkdir -p "$HOME/.agents/skills" &&
    cp -R "$src" "$target"
)`;

export function agentGuide(navigate) {
  const address = new URL('/mcp', location.origin);
  const copyStatus = status();
  const guide = externalLink('完整接入指南', $('#login .guide-link').href);
  const manager = has('admin.write');
  const guest = person.guest;
  const search = has('search') && person.search_collections.length > 0;
  const files = has('files.read') && person.files_collections.length > 0;
  const text = has('text.read') && person.text_collections.length > 0;
  const context = search && text && person.search_collections.some(id => person.text_collections.includes(id));
  const example = search ? '{"q":"CoreS3 如何连接电脑？","retrieval":"local"}'
    : files ? '{"mode":"files","q":"查找 CoreS3 原理图"}'
      : '{"read":{"doc_id":"DOC_ID","asset_id":"ASSET_ID","revision":1,"line":15}}';
  // Only interpolate a validated HTTPS authority into a shell command. The
  // standalone LAN client refuses HTTP, even on a loopback development site.
  const lanOrigin = guest && /^https:\/\/[a-z0-9.:\[\]-]+$/i.test(location.origin) ? location.origin : '';
  const keyLabel = manager || has('admin.read') ? '前往密钥管理' : '了解密钥权限';
  const keys = button(guest ? '登录管理密钥' : keyLabel, () => {
    navigate('admin', { keys: true });
    $('#sections [aria-current]')?.focus({ preventScroll: true });
  }, 'text');
  const skill = externalLink('获取 Skill', 'https://github.com/m5stack/m5stack-knowledge-base/tree/main/skills/m5stack-knowledge-base');
  const root = el('section', 'agent-guide',
    heading('MCP 与 Skill 接入', '先检查当前身份可用的工具。Agent 单独连接，不继承网页登录状态。', guide),
    el('div', 'panel pad',
      el('h2', '', '连接 MCP 服务'),
      el('p', '', '先确认 Agent 会把工具结果发到哪里。若会发给外部模型，请用只授权可对外资料的独立密钥。'
        + '内部文档和仅限内部的 PDF 请在内网网页查阅。仅本地检索也会把结果交给客户端。'),
      el('div', 'endpoint', el('code', '', address.href),
        button('复制地址', () => copy(address.href, copyStatus), 'primary', 'link')),
      copyStatus,
      el('p', '', guest
        ? lanOrigin
          ? '让 Agent 从获准的公司内网直连。选择 Streamable HTTP，填入上方地址，无需填写密钥。自签名证书需先核对并信任。'
          : '内网免登录客户端需要 HTTPS。请先打开经核对的 HTTPS 站点，再复制接入地址。'
        : address.protocol === 'https:'
          ? '选择 Streamable HTTP，在客户端凭据设置中填写单独签发的 Bearer 密钥。自签名证书需先核对并信任。'
          : '请先打开经核对的 HTTPS 站点，再复制接入地址。请勿通过明文网络传送密钥。'),
      el('div', 'actions',
        el('p', 'sub', guest ? '免登录访问仅限只读。内网以外、写入、管理、自定义权限或独立审计需要单独签发的密钥。'
          : manager ? '给每个 Agent 创建独立身份，仅授予所需集合。请勿共用管理员密钥。'
          : '请向管理员申请 Agent 专用密钥。不要把密钥放进地址、项目文件或对话。'), keys),
      checkTools(),
      (search || files || text) && el('section', 'agent-search',
        el('h3', '', search || files ? '先用 search 提问' : '用 search 回读引用'),
        el('p', '', search || files
          ? '把问题放入 q，示例中的产品可换成已授权的资料。'
          : '当前仅有正文读取权限。请将示例值换成已有引用中的标识、修订和行号。'),
        el('pre', '', el('code', '', example)),
        (search || files) && el('p', 'sub', search && '正文和规格看 results 和 outcome。',
          files && '文件看 files.results 和 files.outcome。', '多个候选时先确认型号与版本。'),
        text && el('p', 'sub', '回读时单独传 read 对象。从同一条 citation 取 doc_id、asset_id、revision，'
          + '把 line_start 填到 read.line。PDF 按物理页读时改填 read.page。正文见 read.text。'),
        el('details', '', el('summary', '', '进阶用法'),
          search && person.search_collections.includes('internal-docs') &&
            el('p', '', '只查内部文档时传入 ',
              el('code', '', '{"q":"如何申请 API Key","collections":["internal-docs"],"retrieval":"local"}'),
              '。只看目录信息可用 ', el('code', '', '{"mode":"catalog","collections":["internal-docs"]}'), '。'),
          search && person.search_collections.includes('docs-center') &&
            el('p', '', '只查公开产品教程时，在 search 中限定 docs-center。'),
          search && person.search_collections.includes('embedded-handbook') &&
            el('p', '', '查嵌软规范时，可用 ',
              el('code', '', '{"q":"按键测试规范","collections":["embedded-handbook"],"criteria":{"status":"confirmed"}}'),
              '。筛选状态来自原站分类审核。请同时核对适用范围、原文和修订。'),
          search && person.search_collections.includes('product-languages') &&
            el('p', '', '核对英文和日文产品页时，可用 ', el('code', '', '{"q":"U153 英文和日文产品页"}'),
              '。要限定单一语言，在 product-languages 集合中指定 filters.locale。规格另查中文产品页。'),
          search && person.search_collections.includes('products-docs') &&
            el('p', '', '只查产品规格可传 ', el('code', '', '"mode":"facts"'), '。'),
          context && el('p', '', '加上 ', el('code', '', '"context_chars":2400'),
            ' 可在前三条结果中查看有权读取的 context.text。'),
          files && el('p', '', '只找文件可传 ', el('code', '', '"mode":"files"'),
            '。选定后通过 get_original_file 核对下载信息。'),
          el('p', '', '只开放 search 时，在接入指南的桥接注册命令中将 stdio 换成 ',
            el('code', '', '--search-only stdio'), '。这仍会返回获准阅读的内容。')))),
    el('div', 'panel pad',
      el('div', 'skill-title', el('h2', '', '安装 Codex Skill'), skill),
      skillPackage(),
      el('p', '', '在解压目录或源码仓库根目录执行以下命令。已有同名 Skill 时请先核对版本，命令不会覆盖已有目录。'),
      command('复制安装命令', installSkill),
      el('p', '', lanOrigin
        ? '使用 Python 3.11 或更高版本检查连接。命令已包含本站地址。需要指定证书时，请先设置 KB_CA_FILE。'
        : '请在客户端环境中配置以下变量，再使用 Python 3.11 或更高版本检查连接。'),
      info([
        [el('code', '', 'BASE_URL'), address.protocol === 'https:' ? el('code', '', location.origin) : '经核对的 HTTPS 服务根地址'],
        [el('code', '', 'KB_TOKEN_FILE'), guest ? '' : '仅当前用户可读的密钥文件绝对路径'],
        [el('code', '', 'KB_CA_FILE'), '已核对的 PEM 证书绝对路径。系统信任服务证书时可省略'],
      ]),
      command('复制检查命令', (lanOrigin ? `BASE_URL='${lanOrigin}' ` : '')
        + 'python3 -I "$HOME/.agents/skills/m5stack-knowledge-base/scripts/mcp_client.py" '
        + (guest ? '--lan-readonly check' : 'check')),
      el('p', 'sub', '以上命令仅安装 Skill 和检查本次连接，不会保存配置或注册 MCP。'
        + '要在 Codex 中使用，请按完整接入指南保存配置并注册本地桥接，或直接连接 MCP。'
        + '在新会话中确认工具已加载，再用 $m5stack-knowledge-base 试查。')));
  return { root };
}
