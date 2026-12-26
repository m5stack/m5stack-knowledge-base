import { api, button, collectionName, compact, dateTime, dialog, el, field, heading, icon, info, input,
  notify, select, setBusy, status } from './core.js';
import { HANDBOOK, criteriaControls, criteriaTotals, handbookRoles, validCriteria } from './handbook.js';

export const guideSources = ['internal-docs', HANDBOOK, 'docs-center', 'product-languages'];

const roles = { service: '服务', tutorial: '教程', reference: '参考资料', guide: '使用指南', example: '示例' };
const locales = { zh_CN: '简体中文', en: 'English', ja: '日本語', multi: '多语言' };
const families = {
  arduino: 'Arduino', esp_idf: 'ESP-IDF', uiflow: 'UIFlow', uiflow2: 'UIFlow2',
  guide: '开发指南', protocol: '通信协议', homeassistant: 'Home Assistant', stackflow: 'StackFlow',
  download: '软件下载目录', start: '服务入口',
};
const groups = {
  role: ['类型', roles], locale: ['语言', locales], family: ['栏目', families],
};
const display = (labels, value) => Object.hasOwn(labels, value) ? labels[value] : value;
const number = count => count.toLocaleString('zh-CN');

export function centerLabel(asset, browse = false) {
  if (asset.collection === HANDBOOK) {
    return compact([browse ? '' : collectionName(HANDBOOK), asset.family, display(handbookRoles, asset.role)]);
  }
  if (asset.collection === 'product-languages') {
    return compact([display(locales, asset.locale), asset.series, asset.product, asset.sku]);
  }
  if (asset.collection === 'internal-docs') return browse ? compact([asset.family, display(roles, asset.role)])
    : compact(['内部文档', display(locales, asset.locale)]);
  if (asset.collection !== 'docs-center') return '';
  return compact(Object.entries(groups).map(([key, [, labels]]) => display(labels, asset[key])));
}

export const isPage = asset => guideSources.includes(asset.collection);
const languageNotes = {
  mixed_language: '文中混有其他语言。', catalog_sku_only: 'SKU 取自产品目录。',
  sku_shorthand: '原文缩写了 SKU。', grouped_sku: '此页涵盖多个 SKU，请核对具体版本。',
  shared_sku: '多个产品共用此 SKU，请核对产品全名。', localized_name: '本页标题与目录名称有差异。',
  nonstandard_sku_tag: '原文的 SKU 标注格式有差异。', partial_placeholder: '部分内容仍待补充。',
};
export function languageNotice(asset) {
  if (asset.collection !== 'product-languages') return;
  const notes = (asset.language_notices || []).filter(tag => Object.hasOwn(languageNotes, tag));
  return el('p', 'review-required language-note', el('strong', '', '对照阅读'),
    notes.map(tag => languageNotes[tag]).join('') || '请根据型号和版本核对硬件规格。');
}
export const isCopy = asset => (isPage(asset) && asset.redacted === true) ||
  (asset.collection === 'uiflow2-docs' && (asset.redacted === true ||
    (typeof asset.source === 'string' && asset.source.endsWith(' / screened copy'))));
export function copyNotice(asset) {
  if (asset?.collection === HANDBOOK) return el('p', 'copy-note', el('strong', '', '脱敏副本'),
    '敏感信息已替换。引用行号、大小与 SHA-256 均以副本为准。');
  return el('p', 'copy-note', el('strong', '', '脱敏副本'), '疑似密钥已替换，保留原行号。大小与 SHA-256 均以副本为准。');
}

const catalogs = new Map([
  ['json/download.json', 'en/download'],
  ['json/start_page_cn.json', 'zh_CN/start'],
  ['json/start_page_en.json', 'en/start'],
  ['json/start_page_ja.json', 'ja/start'],
]);
const sourcePath = asset => typeof asset.path === 'string' ? asset.path.replace(/^static\//, '') : '';
export const isCatalog = asset => asset.collection === 'docs-center' && catalogs.has(sourcePath(asset));
export function catalogNotice(asset) {
  if (!isCatalog(asset)) return;
  return el('p', 'sub', sourcePath(asset) === 'json/download.json'
    ? '本条收录软件链接目录。下载目录仅取得 JSON 文件，软件请到产品文档站下载。'
    : '本条收录产品文档站的服务入口。目录中的链接指向其他页面，取件只包含 JSON 目录。');
}

// Only the server's source metadata can supply a live link. Never interpret the
// snippet as HTML or a URL, or use a live page in place of a cited revision.
function originalLink(asset) {
  const { collection, commit, repo, source_url: url, path, line_start: start, line_end: end } = asset;
  if (typeof url !== 'string' || /[\s\\\x00-\x1f\x7f]/.test(url)) return;
  let label;
  if (collection === 'public-references') {
    if (url === 'https://chat.m5stack.com/') label = '查看服务说明';
    else if (/^https:\/\/tech\.alpsalpine\.com\/c\/products\/detail\/[A-Z0-9_-]{2,80}\/$/.test(url)) {
      label = '查看厂商规格';
    }
  } else if (collection === 'code:' + repo && commit === asset.source_rev && /^[a-f0-9]{40}$/.test(commit)
      && typeof path === 'string' && path.split('/').every(p => /^[\w.-]+$/.test(p) && p !== '.' && p !== '..')) {
    if (repo === 'nuxt-m5-docs' && /^static\/compatible\/product_[a-z_]+\.json$/.test(path)
        && url === 'https://docs.m5stack.com/' + path.slice(7)) label = '查看官方数据';
    const integration = repo === 'ha-mcp-for-xiaozhi';
    const owner = integration ? 'c1pher-cn' : 'm5stack';
    if ((integration || /^(M5Cardputer|M5Cardputer-UserDemo|M5GFX|M5Module-4-20mA-Internal-FW|StackChan|uiflow-micropython)$/.test(repo))
        && Number.isSafeInteger(start) && start > 0 && Number.isSafeInteger(end) && end >= start
        && url === 'https://github.com/' + owner + '/' + repo + '/blob/' + commit + '/' + path
          + '#L' + start + (end > start ? '-L' + end : '')) {
      label = integration ? '查看第三方插件原文' : '查看此提交原文';
    }
  }
  if (label) return Object.assign(el('a', 'guide-link', label), {
    href: url, target: '_blank', rel: 'noopener noreferrer', referrerPolicy: 'no-referrer',
    title: '在新标签页打开 ' + new URL(url).hostname + '，在线页面可能已更新',
  });
}

export function onlinePage(asset) {
  if (asset?.collection === 'public-references' || String(asset?.collection).startsWith('code:')) {
    return originalLink(asset);
  }
  if (!isPage(asset) || isCopy(asset) || typeof asset.source_url !== 'string') return;
  if (asset.collection === 'internal-docs' || asset.collection === HANDBOOK) {
    const raw = asset.source_url;
    // Require an explicit authority. URL() alone repairs malformed slashes,
    // strips control characters and accepts credentials in HTTP(S) links.
    if (!/^https?:\/\/[^/?#@]+(?:[/?#]|$)/i.test(raw) || /[\s\\\x00-\x1f\x7f]|%0[ad]/i.test(raw)) return;
    if (asset.collection === HANDBOOK
        && !/^https?:\/\/[a-z0-9.\-:\[\]]+\/(?:[\w-]+\/)*(?:#[\w-]+)?$/i.test(raw)) return;
    try {
      const url = new URL(raw);
      if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) return;
      return Object.assign(el('a', 'guide-link', '查看内部来源'), {
        href: url.href, target: '_blank', rel: 'noopener noreferrer', referrerPolicy: 'no-referrer',
        title: '在新标签页打开 ' + url.host + '，内容可能已更新',
      });
    } catch {
      return;
    }
  }
  const path = sourcePath(asset);
  const route = catalogs.get(path) || (path.endsWith('.md') ? path.slice(0, -3) : '');
  if (!/^(zh_CN|en|ja)\//.test(route) || route.split('/').some(part => !part || part === '.' || part === '..')) return;
  try {
    const url = new URL(asset.source_url);
    if (url.origin !== 'https://docs.m5stack.com' || url.username || url.password || url.search || url.hash
        || decodeURIComponent(url.pathname) !== '/' + route) return;
    return Object.assign(el('a', 'guide-link', '查看在线版'), {
      href: url.href, target: '_blank', rel: 'noopener noreferrer', title: '在新标签页打开产品文档站，内容可能已更新',
    });
  } catch {
    return;
  }
}

function showVersion(data) {
  const { content } = dialog(collectionName(data.collection) + '版本');
  const handbook = data.collection === HANDBOOK;
  const unit = handbook ? ' 份' : ' 篇';
  content.append(info([
    [handbook ? '收录资料' : '收录文档', number(data.total) + unit],
    ['已索引', number(data.indexed) + unit],
    ['测试标准', handbook ? number(data.criteria.total) + ' 条，其中重点项 ' + number(data.criteria.important) + ' 条' : ''],
    ['原站分类审核', handbook ? criteriaTotals(data.criteria) : ''],
    ['待复核', data.held_for_review ? number(data.held_for_review) + ' 篇' : ''],
    [data.collection === 'product-languages' ? '含来源提示' : '含链接提醒',
      data.with_notices ? number(data.with_notices) + ' 篇' : ''],
    ['其中脱敏副本', Number.isSafeInteger(data.redacted) ? number(data.redacted) + ' 篇' : ''],
    ['发布时间（上海）', dateTime(data.published_at)],
    [handbook ? '来源快照' : '来源提交', data.source_rev && el('code', '', data.source_rev)],
    ['收录清单 SHA-256', data.coverage_sha256 && el('code', '', data.coverage_sha256)],
  ]), el('p', 'sub', '需要复现某一步时，请核对引用的修订与行号。在线版可能已更新。'));
}

// Keep each source's form, citations and callbacks independent. Visiting one
// collection does not fetch the other collection, even for a dual grant.
export function documentCenter(sources, create) {
  const internal = sources.includes('internal-docs');
  const title = sources.length > 1 ? heading('文档中心', '选择资料来源，按栏目浏览或检索原文。')
    : sources[0] === HANDBOOK ? heading('嵌软规范', '查找开发要求、测试标准与芯片手册。')
    : sources[0] === 'product-languages' ? heading('英日产品页', '选择语言和系列，核对产品文档中的原文。')
    : internal ? heading('文档中心', '按栏目浏览，或在本地搜索教程和服务说明。')
    : heading('产品教程与服务', '在本地检索服务说明、开发步骤与示例代码，或选择分类后直接查询。');
  const switcher = el('nav', 'subnav');
  switcher.setAttribute('aria-label', '文档来源');
  const panel = el('div', 'panel', sources.length > 1 && switcher);
  const root = el('section', 'center', title, panel);
  const views = new Map();
  let current;
  for (const source of sources) {
    const tab = button(collectionName(source), () => show({ source }), 'section-button');
    switcher.append(tab);
    views.set(source, { tab });
  }

  function show(options) {
    const source = options?.defaultSource ? sources[0] : options?.source || current || sources[0];
    const selected = views.get(source);
    if (!selected || source === current) return;
    if (!selected.view) {
      selected.view = create(source);
      title.append(selected.view.catalog);
      panel.append(selected.view.root);
    }
    current = source;
    for (const [name, { tab, view }] of views) {
      if (view) view.root.hidden = view.catalog.hidden = name !== source;
      if (name === source) tab.setAttribute('aria-current', 'location');
      else tab.removeAttribute('aria-current');
    }
  }
  return { root, show };
}

// Load only counts available to this reader. Catalog changes take effect on the
// next visit without a hard-coded allowlist of directories or document names.
export function centerQuery(source, search, reset) {
  const internal = source === 'internal-docs';
  const languages = source === 'product-languages';
  const handbook = source === HANDBOOK;
  const unified = internal || languages || handbook;
  const categories = handbook ? { family: ['分类', {}], role: ['类型', handbookRoles] }
    : languages ? { locale: groups.locale, series: ['系列', {}] }
    : internal ? { family: ['栏目', {}], role: groups.role } : groups;
  const q = input('q', handbook ? '按键测试规范' : languages ? '产品名、SKU 或原文关键词'
    : internal ? '标题、工具名或问题' : '服务名、型号或问题', 'search');
  q.setAttribute('aria-label', '搜索' + collectionName(source));
  q.maxLength = 2048;
  const submit = button('查询', null, 'primary');
  const controls = {};
  const filters = el('div', 'center-filters');
  let current, denied = false;
  const summary = status();
  const version = button('查看版本', () => showVersion(current), 'text');
  const reload = button('', load, 'quiet icon-only', 'refresh');
  reload.title = '刷新目录';
  reload.setAttribute('aria-label', reload.title);
  version.hidden = reload.hidden = true;
  const catalog = el('div', 'actions center-catalog', summary, version, reload);
  if (handbook) catalog.classList.add('handbook-catalog');
  const form = el('form', 'query center-query',
    el('div', 'search-box', el('div', 'query-line', icon('search'), q), submit), filters);
  // A shared SKU can refer to several products. Keep the selected owner
  // visible and scoped to the question that returned the candidates.
  let selected;
  const scope = el('div', 'actions product-scope');
  function clearProduct() {
    selected = undefined;
    scope.hidden = true;
    scope.replaceChildren();
  }
  function chooseProduct(name) {
    selected = { name, question: q.value.trim() };
    const clear = button('清除型号', () => {
      clearProduct();
      form.requestSubmit();
    }, 'text');
    scope.replaceChildren(el('span', '', '已选型号　' + name), clear);
    scope.hidden = false;
  }
  if (languages) {
    clearProduct();
    form.append(scope);
    q.addEventListener('input', clearProduct);
    form.addEventListener('reset', clearProduct);
  }
  for (const [key, [label]] of Object.entries(categories)) {
    const control = controls[key] = select(key, [], '全部' + label);
    control.disabled = true;
    if (unified) control.setAttribute('aria-label', label);
    filters.append(unified ? control : field(label, control));
  }
  const criteria = handbook ? criteriaControls(controls.role, filters) : null;
  const clear = button('重置', () => {
    form.reset();
    reset();
  }, 'quiet');
  if (handbook) form.querySelector('.search-box').append(clear);
  else filters.append(clear);

  async function load() {
    if (reload.getAttribute('aria-busy') === 'true') return;
    setBusy(reload, true);
    notify(summary, '正在读取文档目录…');
    try {
      const data = unified
        ? (await api('/search', { method: 'POST', body: { mode: 'catalog', collections: [source] } })).catalog
        : await api('/center');
      const valid = n => Number.isSafeInteger(n) && n >= 0;
      const facets = data?.facets;
      if (data?.collection !== source || !valid(data.total) || !valid(data.indexed)
          || (handbook && !validCriteria(data, valid))
          || data.indexed > data.total || ('held_for_review' in data
            && (!valid(data.held_for_review) || data.indexed + data.held_for_review > data.total))
          || ('with_notices' in data && (!valid(data.with_notices)
            || data.with_notices + (data.held_for_review || 0) > data.total))
          || !Object.keys(categories).every(key =>
            facets?.[key] && !Array.isArray(facets[key]) && typeof facets[key] === 'object'
            && Object.values(facets[key]).every(valid))) throw new Error('文档目录格式异常。');
      for (const [key, control] of Object.entries(controls)) {
        // A removed category must not silently broaden the next query.
        const selected = control.value;
        const labels = categories[key][1];
        const choices = Object.entries(facets[key]).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
        if (selected && !Object.hasOwn(facets[key], selected)) choices.push([selected, 0]);
        control.options.length = 1;
        for (const [id, count] of choices) {
          const suffix = handbook && count ? '' : ' · ' + number(count);
          control.add(new Option(display(labels, id) + suffix, id));
        }
        control.value = selected;
        control.disabled = !choices.length;
      }
      criteria?.update(data.criteria);
      const changed = current && ['source_rev', 'coverage_sha256', 'indexed', 'total',
        'held_for_review', 'with_notices'].some(key => current[key] !== data[key]);
      if (denied || changed) {
        clearProduct();
        reset();
      }
      denied = false;
      current = data;
      const count = number(data.total) + ' 篇';
      const indexed = data.indexed === data.total ? '' : '已索引 ' + number(data.indexed) + ' 篇';
      version.hidden = reload.hidden = false;
      const held = data.held_for_review ? '待复核 ' + number(data.held_for_review) + ' 篇' : '';
      notify(summary, handbook
        ? compact([number(data.total) + ' 份资料', number(data.criteria.total) + ' 条测试标准'])
        : compact([collectionName(source), count, indexed, held]));
    } catch (error) {
      if (error.status === 403) {
        denied = true;
        clearProduct();
        reset(false);
        current = null;
        version.hidden = reload.hidden = true;
        criteria?.update(null);
        for (const field of Object.values(controls)) {
          field.options.length = 1;
          field.disabled = true;
        }
      }
      const retry = button('重试', () => {
        q.focus({ preventScroll: true });
        load();
      });
      notify(summary, error.message, 'error', ...(current ? [] : [retry]));
    } finally {
      setBusy(reload, false);
    }
  }
  load();

  function request() {
    const filters = {};
    if (selected && q.value.trim() !== selected.question) clearProduct();
    if (selected) filters.product = selected.name;
    for (const [key, control] of Object.entries(controls)) {
      if (control.value) filters[key] = control.value;
    }
    // The search contract requires a question or filter. Scope an empty
    // query to this source to get one authorized introduction per page.
    const body = { q: q.value.trim(), filters, collections: [source], retrieval: 'local', limit: 20 };
    criteria?.apply(body);
    if (unified && !body.q && !Object.keys(filters).length) filters.source = source;
    if (unified) body.mode = 'search';
    return body;
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    search(request());
  });
  return { form, q, submit, request, catalog, chooseProduct: languages ? chooseProduct : null };
}
