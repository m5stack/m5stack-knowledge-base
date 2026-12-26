import { api, button, bytes, canReadFile, canReadText, collectionName, compact, el, empty, has, heading, icon, kindName,
  notify, person, select, setBusy, status, unique } from './core.js';
import { writable } from './access.js';
import { labels, makeQuery } from './query.js';
import { canDownload, downloadButton, iconFor, openAsset, parseStates, roleName, stateLabel } from './original.js';
import { attachmentLabel, attachmentNote, canPreviewImage, contextLabel, contextNote, designNotice, distributionNotice, guideNotice, mediaSummary, previewImage, sourceReview, uiFlowLabel } from './media.js';
import { evidence, readText, relatedPassage } from './evidence.js';
import { canPreviewPdf } from './pdf-preview.js';
import { readPdf } from './pdf.js';
import { retrievalReport } from './scores.js';
import { batchActions } from './batch.js';
import { centerLabel, centerQuery, guideSources, isCopy, isPage } from './center.js';
import { HANDBOOK, matchesCriteria } from './handbook.js';

const titles = { files: '文件库', search: '搜索知识库', facts: '规格查询' };
const attributes = new Map(Object.entries({
  gross_weight: '毛重', product_weight: '产品重量', package_size: '包装尺寸', dimensions: '产品尺寸',
  runtime: '续航时间', battery_capacity: '电池容量', pmic: '电源管理芯片', camera: '摄像头',
  microphone: '麦克风', microphone_count: '麦克风数量', audio_codec: '音频编解码器', imu: 'IMU',
  soc: '主控', mcu: 'MCU', flash: 'Flash', psram: 'PSRAM', sram: 'SRAM', ram: 'RAM',
  display: '显示屏', wifi: 'Wi-Fi', bluetooth: '蓝牙', keyboard: '键盘', key_count: '按键数量',
  speaker: '扬声器', rtc: '实时时钟', magnetometer: '磁力计', sensitivity: '灵敏度', voltage: '输入电压',
  temperature: '工作温度', current: '工作电流', standby_current: '待机电流',
  measurement_period: '测量周期', sampling_rate: '采样速率', supply: '供电要求', dc_input: '直流输入电压',
  light_range: '照度范围', target_temperature: '目标温度', sensor_temperature: '传感器工作温度',
  snr: '信噪比', gain: '增益', brightness_steps: '亮度等级', load_point: '负载特性',
  headset_standard: '耳机标准', bus_address: '总线地址', axis_output: '摇杆输出', push_output: '按键输出',
  stick_angle: '摇杆角度', gas_accuracy: '适用量程内的测量精度', measurement_current: '电流量程',
  battery_energy: '电池能量（瓦时）',
  accessory_size: '配件规格', radio_distance: '通信距离', startup_time: '启动时间',
  mode_current: '对应模式的电流', sleep_current: '休眠电流', read_current: '连续读取电流',
  distance_error: '对应方式的测距误差', accuracy: '测量精度', command_count: '命令词数量',
  output_voltage: '输出电压', bus_type: '总线类型', package_contents: '包装内容',
}));
const instructions = {
  files: '按产品和版本查找原件，或从集合目录逐级浏览。',
  search: '直接提问，或按集合、型号和版本筛选资料。',
  facts: '核对产品参数与适用条件。输入多个型号可以对比同一项规格。',
};
const narrow = window.matchMedia('(max-width: 860px)');

function suggestions(form) {
  const examples = [];
  const collections = person.search_collections;
  if (collections.includes('internal-docs')) examples.push(['book', '内部文档', '如何申请 API Key？', 'internal-docs']);
  if (collections.includes(HANDBOOK)) examples.push(['book', '嵌软规范', '按键测试规范', HANDBOOK]);
  if (collections.includes('products-docs')) {
    examples.push(['chip', '产品规格', 'CoreS3 的 Flash 有多大？', 'products-docs']);
    examples.push(['book', '使用方法', 'CoreS3 如何连接电脑？']);
  }
  if (collections.includes('docs-center')) examples.push(['code', '产品教程', '如何用 M5Burner 烧录固件？', 'docs-center']);
  if (canReadFile('schematics')) examples.push(['file', '查找文件', '找一下 CoreS3 的原理图', 'schematics']);
  else if (canReadFile('products-docs')) examples.push(['file', '查找文件', '下载 CoreS3 产品文档', 'products-docs']);
  if (canReadFile('product-images')) examples.push(['picture', '产品附图', '找一下 CoreS3 的引脚图', 'product-images']);
  if (collections.includes('uiflow2-docs')) examples.push(['code', 'UIFlow2', 'UIFlow2 的 M5Label.set_text 怎么用？', 'uiflow2-docs']);
  if (!examples.length) return empty('搜索授权资料', '输入问题或选择筛选条件后查询。');
  const list = el('div', 'suggestions', el('h2', '', '试试这样问'));
  for (const [glyph, label, question, collection] of examples) {
    const ask = button(question, () => form.example(question, collection), 'quiet');
    ask.prepend(icon(glyph), el('span', 'sub', label));
    ask.append(icon('right'));
    list.append(ask);
  }
  return list;
}

function directoryTree(collections, browse) {
  const items = el('nav', 'tree-items');
  items.setAttribute('aria-label', '集合目录');
  const summary = el('summary', '', icon('library'), '集合目录', icon('down'));
  const tree = el('details', 'tree', summary, items);
  const links = new Map();
  for (const id of collections) {
    const glyph = id === 'product-images' ? 'picture' : id.startsWith('code:') ? 'code'
      : ['schematics', 'firmware', 'design-sources'].includes(id) ? 'chip'
      : ['products-docs', 'datasheets', 'product-protocols', 'component-notes', 'product-pdfs', 'uiflow2-docs',
        ...guideSources].includes(id) ? 'book' : 'file';
    const entry = button(collectionName(id), () => {
      if (narrow.matches) {
        tree.open = false;
        summary.focus();
      }
      browse(id);
    }, 'tree-link', glyph);
    entry.title = id;
    const branch = el('div', 'branch');
    links.set(id, { branch, entry });
    items.append(entry, branch);
  }
  function adapt() {
    if (items.contains(document.activeElement) && narrow.matches) summary.focus();
    tree.open = !narrow.matches;
  }
  adapt();
  narrow.addEventListener('change', adapt);
  tree.addEventListener('keydown', event => {
    if (event.key === 'Escape' && narrow.matches) {
      tree.open = false;
      summary.focus();
    }
  });
  function highlight(target, directories = []) {
    const id = target?.collection;
    for (const [collection, { entry, branch }] of links) {
      entry.removeAttribute('aria-current');
      branch.replaceChildren();
      if (id !== collection) continue;
      entry.setAttribute('aria-current', 'location');
      const parts = target.path.split('/').filter(Boolean);
      const path = parts.map((name, i) => ({ name, path: parts.slice(0, i + 1).join('/') }));
      for (const dir of [...path, ...directories.slice(0, 8)]) {
        const link = button(dir.name, () => {
          if (narrow.matches) {
            tree.open = false;
            summary.focus();
          }
          browse(id, dir.path);
        }, 'tree-link', 'folder');
        link.title = dir.path;
        if (dir.path === target.path) link.setAttribute('aria-current', 'location');
        branch.append(link);
      }
    }
  }
  return { tree, highlight };
}

function breadcrumbs(target, browse) {
  const parts = target.path.split('/').filter(Boolean);
  const nav = el('nav', 'crumbs');
  nav.setAttribute('aria-label', '目录路径');
  for (const [i, name] of [collectionName(target.collection), ...parts].entries()) {
    if (i) nav.append(icon('right'));
    if (i === parts.length) nav.append(el('strong', '', name));
    else nav.append(button(name, () => browse(target.collection, parts.slice(0, i).join('/')), 'text'));
  }
  return nav;
}

// A shared manual keeps its asset ID even when the selected product source changes.
const sourceSelections = new WeakMap();

function protocolLinks(asset) {
  if (asset.match_scope !== 'protocol_section') return '';
  const owner = asset.protocol_origin;
  const direct = asset.source_citation;
  const links = el('div', 'protocol-links');
  for (const cite of [owner?.citation, direct]) {
    if (!cite?.line_start || !canReadText(cite.collection)) continue;
    const protocol = cite.collection === 'product-protocols';
    if (!protocol && cite.collection !== 'products-docs') continue;
    const title = (protocol ? '协议页' : '产品页') + '第 ' + cite.line_start + ' 行';
    const label = protocol ? asset.product : owner?.product || asset.product;
    const show = button(title, () => readText(cite, label), 'text', 'book');
    // syncRows may reuse an identical DOM node. Bind its click to this revision.
    show.dataset.source = JSON.stringify([cite.asset_id, cite.doc_id, cite.revision, cite.sha256, label]);
    links.append(show);
  }
  return links.childElementCount ? links : '';
}

function fileRow(asset, ambiguous, showDetail, message, checkbox) {
  const inspect = () => showDetail(asset.asset_id, sourceSelections.get(row));
  const name = button(el('span', '', asset.filename), inspect, 'filename', iconFor(asset));
  const path = asset.path_in_repo || asset.path;
  const location = compact([collectionName(asset.collection), path !== asset.filename && path || '']);
  const center = isPage(asset);
  const owner = asset.protocol_origin || asset;
  const subject = center ? asset.title : compact([asset.subject || owner.product, owner.sku]);
  const target = centerLabel(asset) || uiFlowLabel(asset) || attachmentLabel(asset) || asset.media?.reviewed_caption || (asset.protocol_origin && '协议页引用的附件')
    || contextLabel(asset.media) || compact([kindName(asset.kind), roleName(asset.role)]);
  const warning = sourceReview(asset) || guideNotice(asset) || distributionNotice(asset) || designNotice(asset)
    || attachmentNote(asset) || (asset.protocol_origin && '请核对协议中的模块、型号和固件版本。') || contextNote(asset.media);
  const hardware = asset.hardware_version ? '硬件 ' + asset.hardware_version : '';
  const version = asset.version ? '资料 ' + asset.version : '';
  const revision = asset.commit || (center && asset.source_rev);
  const source = revision ? (asset.collection === HANDBOOK ? '快照 ' : '提交 ') + revision.slice(0, 9) : '';
  const media = mediaSummary(asset);
  const actions = el('div', 'actions');
  if (!ambiguous && canDownload(asset)) {
    const download = downloadButton(asset, message);
    const pdf = canPreviewPdf(asset);
    if (pdf || canPreviewImage(asset)) {
      actions.classList.add('quick-preview');
      const preview = pdf ? button('原页', () => readPdf(asset, { visual: true }), 'text')
        : button('预览', () => previewImage(asset), 'text');
      preview.setAttribute('aria-label', pdf ? '查看原页' : '预览图片');
      preview.setAttribute('aria-description', compact([asset.filename, `修订 ${asset.revision}`]));
      download.setAttribute('aria-label', '下载');
      download.title = '下载';
      download.replaceChildren(icon('download'));
      actions.append(preview);
    }
    actions.append(download);
  }
  const detail = button(ambiguous ? '选定' : '详情', inspect, ambiguous ? 'outline' : 'quiet');
  detail.setAttribute('aria-description', compact([asset.filename, hardware, version, `修订 ${asset.revision}`]));
  actions.append(detail);
  const row = el('article', 'file-row',
    el('div', 'identity', checkbox, name, el('div', 'sub', location),
      warning && el('p', 'media-note', warning), protocolLinks(asset)),
    el('div', 'target', el('strong', '', subject || '—'), el('div', 'sub', target)),
    el('div', 'edition', media || compact([hardware, version]) || source || '—',
      el('div', 'sub', compact([`修订 ${asset.revision}`, media && hardware || '', media && version || '',
        asset.media?.legacy ? '历史版本' : '', version && source || '']))),
    el('div', 'availability', stateLabel(asset), el('div', 'sub', bytes(asset.size_bytes)),
      ['pending', 'processing', 'failed'].includes(asset.parse_status)
        && el('div', 'sub', '内容' + parseStates[asset.parse_status])), actions);
  row.dataset.assetId = asset.asset_id;
  if (asset.source_unavailable === true) {
    sourceSelections.set(row, { citation: null, entries: [] });
  } else if (asset.source_citation && Array.isArray(asset.source_citations)) {
    sourceSelections.set(row, { citation: asset.source_citation, entries: asset.source_citations });
  }
  return row;
}

const evidenceNotes = {
  chain_addressing: '请按主控的 Chain 引脚接线。外设示例可能使用另一款主控，设备编号需按实际连接确认。',
  uart_pin_mapping: '只核对串口信号和拨码位置。供电、机械配合和整机运行仍需另行验证。',
  schematic_component: '器件规格适用于原理图标出的料号，成品表现需另行验证。',
  integration_setup: '仅展示文档所链接的第三方集成示例，未检查你的实际连接。',
  observed_interruption: '请核对原文中的触发方式、测试版本和观测条件。',
  firmware_registration: '这里列出该版本启动时注册的应用。不同批次的出厂镜像和桌面菜单可能不同。',
  firmware_file_io: '请核对固件版本和写入模式，运行写入操作前请备份文件。',
  firmware_wireless: '无线功能取决于所用固件及配置，请核对原文的模式限制。',
  dimensions_only: '只找到二维尺寸参考，未找到相符的三维文件。',
};

function searchInfo(data, hasGaps) {
  const filters = Object.entries(data.resolved_filters || {}).map(([name, value]) => {
    if (hasGaps && ['product', 'products', 'attribute'].includes(name)) return '';
    if (name === 'kind') value = kindName(value);
    if (name === 'role') value = roleName(value);
    if (name === 'attribute') value = attributes.get(value) || value;
    if (Array.isArray(value)) value = value.join('、');
    if (typeof value === 'object') return '';
    return value ? `${name === 'products' ? labels.product : labels[name] || name} ${value}` : '';
  });
  if (data.retrieval?.reason === 'source_evidence' && Object.hasOwn(evidenceNotes, data.evidence_scope)) {
    filters.push(evidenceNotes[data.evidence_scope]);
  }
  return compact(filters);
}

function canReview(request, data) {
  const resolved = data.resolved_filters || {};
  return request.q.trim() && !request.include_history
    && ['not_found', 'insufficient_evidence'].includes(data.outcome)
    && !data.related && !data.degraded && !data.clarification && !data.candidate_products?.length
    && !data.trace?.some(step => ['conflict', 'ambiguous'].includes(step.outcome))
    && !request.attribute && [resolved, request.filters].every(f => !f.products && !f.series && !f.attribute)
    && [resolved.product, resolved.sku].some(value => typeof value === 'string' && value.trim());
}

function methodRetryHint(request, data) {
  if (!request.q || data.degraded || data.clarification || data.files
      || !['insufficient_evidence', 'not_found'].includes(data.outcome)
      || !person.search_collections.includes('uiflow2-docs')) return false;
  if (request.collections) return request.collections.length === 1 && request.collections[0] === 'uiflow2-docs';
  return /(?:^|[^\w.+-])uiflow\s*2(?:\.0)?(?![\w.+-])/i.test(request.q)
    && ['scope', 'identifier', 'requested', 'disabled', 'insufficient_support'].includes(data.retrieval?.reason);
}

// Keep the reader's open disclosures and focus on an unchanged row. A new
// source, changed score or different grant must render a fresh closed row.
function keepEvidence(previous, next) {
  if (!previous || !next.matches('.evidence,.identity-evidence') || previous.className !== next.className) return next;
  const opened = [];
  for (const selector of ['.citation', '.score-details']) {
    if (!previous.querySelector(selector)?.open) continue;
    const panel = next.querySelector(selector);
    if (panel) {
      panel.open = true;
      opened.push(panel);
    }
  }
  if (previous.isEqualNode(next)) return previous;
  for (const panel of opened) panel.open = false;
  return next;
}

// Keep focus, disclosure state and source bindings for unchanged results.
function syncRows(body, children, rows) {
  const old = [...body.children];
  const previous = new Map(old.filter(node => node.dataset.assetId).map(node => [node.dataset.assetId, node]));
  children.forEach((node, index) => {
    node = keepEvidence(old[index], node);
    const existing = previous.get(node.dataset.assetId);
    if (existing?.isEqualNode(node)) {
      sourceSelections.set(existing, sourceSelections.get(node));
      node = existing;
      rows.set('file:' + node.dataset.assetId, node);
    }
    if (body.children[index] !== node) body.insertBefore(node, body.children[index] || null);
  });
  while (body.childElementCount > children.length) body.lastElementChild.remove();
}

function fileColumns(copy) {
  const label = copy ? '文件' : '原件';
  return el('div', 'file-row columns', ...['名称与位置', '对象与用途', '版本', label, '操作'].map(s => el('span', '', s)));
}

function fileEvidence(data, showDetail) {
  if (data.evidence?.length) return el('div', 'cross-evidence', el('h3', '', '查找依据'),
    ...data.evidence.map(result => evidence(result, showDetail)));
}

function clarifyFiles(data, notice, list) {
  const prompt = data.clarification || '有多份匹配。请核对对象和版次，选定其中一份。';
  if (!data.results.length || (data.match_scope === 'protocol_section' && data.resolved_filters?.role === 'manual')
      || (data.match_scope === 'product_page'
      && data.results.every(item => item.collection === 'products-docs'))) {
    return notify(notice, prompt, 'warn');
  }
  notify(notice, prompt, 'warn', button('列出全部', list, 'text'));
}

// Automatic search may include an independently paged file list. Its cursor
// belongs to the original request, even after expanding the text results.
function attachedFiles(showDetail, message, load, search) {
  const rows = new Map();
  const title = el('h2', '', '文件');
  title.tabIndex = -1;
  const count = el('span', 'sub');
  const note = status();
  const body = el('div', 'file-matches');
  let initial, next, basis, copy;
  const more = button('加载更多文件', () => load(initial, { fileCursor: next }));
  const pager = el('div', 'pager', more);
  const section = el('section', 'attached-files', el('div', 'attached-title', title, count), note, body, pager);
  section.setAttribute('aria-label', '匹配文件');
  const jump = button('查看文件', () => {
    title.focus({ preventScroll: true });
    section.scrollIntoView({ block: 'start' });
  }, 'text', 'file');
  function clear() {
    section.hidden = jump.hidden = true;
    body.replaceChildren();
    rows.clear();
    notify(note);
    initial = next = basis = null;
    copy = false;
  }
  function render(target, data, standalone, append) {
    if (!data) return clear();
    if (!Array.isArray(data.results) || data.results.some(asset => !canReadFile(asset.collection))) {
      clear();
      throw new Error('无法核对文件集合，请重新查询。');
    }
    if (!append) {
      initial = target;
      rows.clear();
      basis = fileEvidence(data, showDetail);
      copy = false;
      jump.hidden = standalone;
    }
    const ambiguous = data.outcome === 'ambiguous';
    for (const asset of data.results) {
      rows.set('file:' + asset.asset_id, fileRow(asset, ambiguous, showDetail, message));
      copy ||= isCopy(asset);
    }
    notify(note);
    if (ambiguous) clarifyFiles(data, note, () => search({ ...initial.request, selection: 'list' }));
    else if (data.degraded || data.outcome === 'degraded') notify(note, '文件检索暂不完整，请稍后重试。', 'warn');
    else if (!rows.size) notify(note, '没有符合条件的文件。请核对型号、资料版本与查询范围。');
    const total = data.total == null || data.total === rows.size ? '' : ' / ' + data.total;
    count.textContent = rows.size + total + ' 项';
    section.hidden = false;
    next = data.next_cursor;
    const moveFocus = append && !next && document.activeElement === more;
    pager.hidden = !next;
    const children = basis ? [basis] : [];
    if (rows.size) children.push(fileColumns(copy));
    children.push(...rows.values());
    syncRows(body, children, rows);
    if (moveFocus) title.focus({ preventScroll: true });
  }
  clear();
  return { clear, render, section, jump, more };
}

function refineQuery(form, data) {
  const edit = button('补充问题', () => {
    form.q.focus();
    form.q.setSelectionRange(form.q.value.length, form.q.value.length);
    form.q.scrollIntoView({ block: 'center' });
  }, 'text', 'edit');
  // Never infer candidates from the full catalog or issue a file lookup.
  const candidates = data.candidate_products ?? (data.results || []).map(item => item.product);
  const names = [...new Set(candidates.filter(name => typeof name === 'string' && name))];
  if (names.length < 2) return edit;
  const product = form.form.elements.namedItem('product');
  if (!product && !form.chooseProduct) return edit;
  const choices = select('candidate', names.map(name => [name, name]), '选择型号');
  choices.setAttribute('aria-label', '候选型号');
  const apply = button('按型号查询', () => {
    if (form.chooseProduct) form.chooseProduct(choices.value);
    else {
      product.value = choices.value;
      product.dispatchEvent(new Event('input', { bubbles: true }));
    }
    form.form.requestSubmit();
  });
  apply.disabled = true;
  choices.addEventListener('change', () => { apply.disabled = !choices.value; });
  return el('div', 'actions clarify', choices, apply, edit);
}

export function explorer(mode, navigate, source) {
  const files = mode === 'files';
  const unified = mode === 'search';
  const withFiles = unified && has('files.read') && person.files_collections.length > 0;
  let allowed = files ? person.files_collections : person.search_collections;
  if (withFiles) allowed = unique([...allowed, ...person.files_collections]);
  if (mode === 'facts') allowed = allowed.filter(id => !guideSources.includes(id) && id !== 'rules');
  const upload = files && writable().length > 0
    && button('上传原件', () => navigate('write', { tab: 'upload' }), 'outline', 'upload');
  const center = mode === 'center';
  const directorySource = source === 'internal-docs' || source === HANDBOOK;
  const title = !center && heading(titles[mode], instructions[mode], upload);
  const root = el('section', 'explorer ' + (source || mode), title);
  if (!allowed.length) {
    root.append(el('div', 'panel', empty('暂无获准集合', '请联系管理员核对当前账户的授权。')));
    return { root };
  }
  const defaultCollection = allowed.includes('products-docs') ? 'products-docs'
    : allowed.find(c => c !== 'daily-reports') || allowed[0];
  const message = status();
  const outcome = status();
  const breadcrumb = el('div', 'location');
  const resultCount = el('span', 'sub');
  const refresh = button('', () => load(current || lastDirectory), 'quiet icon-only', 'refresh');
  refresh.setAttribute('aria-label', '刷新结果');
  refresh.title = '刷新结果';
  const directory = files && directoryTree(allowed, browse);
  const form = center ? centerQuery(source, search, start) : makeQuery(mode, allowed, search, start);
  const showDetail = (id, selection, expected) => openAsset(id, navigate, selection, expected);
  const attachment = withFiles ? attachedFiles(showDetail, message, load, search) : null;
  const toolbar = el('div', 'toolbar', breadcrumb, resultCount, attachment?.jump, refresh);
  const body = el('div', 'matches');
  const batch = files ? batchActions(body) : null;
  const more = button('加载更多', () => load(current, { cursor: next }));
  const pager = el('div', 'pager', more);
  const review = unified && el('section', 'related-review');
  const report = !files && el('div', 'route-report');
  if (report) report.setAttribute('role', 'status');
  const results = el('section', 'results', toolbar, message, outcome, report, review, body, pager, attachment?.section, batch?.bar);
  const busyButtons = [refresh, form.submit, more, attachment?.more].filter(Boolean);
  const pane = el('div', files ? 'split' : '', files && directory.tree, results);
  if (center) root.append(form.form, pane);
  else root.append(el('div', 'panel', form.form, pane));
  let current, lastDirectory, next, loading, inFlight;
  const rows = new Map();
  let clearReview;
  if (review) {
    review.id = 'related-passages';
    review.hidden = true;
    review.setAttribute('aria-label', '同型号相关原文');
    for (const event of ['input', 'change', 'reset']) form.form.addEventListener(event, () => clearReview?.());
  }

  // The optional lookup owns neither the normal request nor its pagination.
  function offerReview(request, original) {
    const label = '查看同型号相关原文';
    const toggle = button(label, () => review.hidden ? open() : close());
    toggle.setAttribute('aria-controls', review.id);
    toggle.setAttribute('aria-expanded', 'false');
    outcome.append(toggle);
    let pending;
    function close() {
      pending?.abort();
      review.hidden = true;
      review.replaceChildren();
      body.hidden = resultCount.hidden = report.hidden = false;
      pager.hidden = !next;
      toggle.textContent = label;
      toggle.setAttribute('aria-expanded', 'false');
    }
    clearReview = () => {
      close();
      toggle.remove();
      clearReview = null;
    };
    async function open() {
      pending = new AbortController();
      const signal = pending.signal;
      const focus = document.activeElement;
      const notice = status();
      review.replaceChildren(notice);
      review.hidden = false;
      body.hidden = resultCount.hidden = report.hidden = pager.hidden = true;
      toggle.setAttribute('aria-expanded', 'true');
      toggle.textContent = '取消查看';
      notify(notice, '正在查找同型号相关原文…');
      try {
        // Related passages are a separate local-only lookup. The server checks
        // the related flag before any model call, regardless of the first route.
        const lookup = { ...request, related: true };
        delete lookup.retrieval;
        const data = await api('/search', { method: 'POST', body: lookup, signal });
        if (signal.aborted || !review.isConnected) return;
        if (review.closest('[hidden]')) return close();
        if (data.degraded || data.outcome === 'degraded') {
          return notify(notice, '暂时无法完整检索相关原文，请稍后重试。', 'warn');
        }
        const scope = data.resolved_filters || {};
        // A catalog change between clicks can resolve the same words to
        // another product. Require the original binding and one page.
        if (data.related !== true || !['found', 'not_found'].includes(data.outcome)
          || !Array.isArray(data.results) || (data.outcome === 'found') !== Boolean(data.results.length)
          || !Number.isInteger(data.total) || data.total < data.results.length || data.results.length > request.limit
          || scope.products || scope.series || scope.attribute
          || ['product', 'sku'].some(key => original[key] && original[key] !== scope[key])
          || new Set(data.results.map(row => row?.citation?.asset_id)).size > 1) {
          throw new Error('无法核对本次相关原文，请返回原查询后重试。');
        }
        if (!data.results.length) return notify(notice, '未找到可供核对的同型号相关原文。');
        const articles = data.results.map(item => relatedPassage(item, showDetail));
        const total = data.total > articles.length ? ` / ${data.total}` : '';
        notify(notice, `同型号相关原文 ${articles.length}${total} 条，仅供核对，不代表已确认数值。`, 'warn');
        review.append(...articles);
      } catch (error) {
        if (!signal.aborted) notify(notice, error.message, 'error');
      } finally {
        if (!signal.aborted && review.isConnected) {
          toggle.textContent = '返回原查询';
          const first = review.querySelector('article') || notice;
          if (focus === document.activeElement && first.getBoundingClientRect().bottom > window.innerHeight) {
            toggle.scrollIntoView({ block: 'start' });
          }
        }
      }
    }
  }

  function cancelPending() {
    clearReview?.();
    inFlight?.abort();
    batch?.reset();
    attachment?.clear();
    loading = null;
    current = null;
    results.setAttribute('aria-busy', 'false');
    for (const btn of busyButtons) setBusy(btn, false);
  }

  function start(browseGuides = true) {
    if (files) return browse(defaultCollection);
    cancelPending();
    report.replaceChildren();
    rows.clear();
    notify(message);
    notify(outcome);
    pager.hidden = toolbar.hidden = true;
    if (unified) {
      body.replaceChildren(suggestions(form));
      return;
    }
    if (directorySource) {
      body.replaceChildren();
      if (browseGuides) load({ request: form.request() });
      return;
    }
    if (center) {
      const languages = source === 'product-languages';
      const examples = languages ? ['K128 英文产品页 Flash', 'CoreS3 日文产品页 電源', 'U153 英文和日文产品页']
        : ['EzData2 快速上手', 'M5Burner 串口助手', 'CoreS3 Arduino 摄像头'];
      body.replaceChildren(empty(languages ? '查找英文和日文原文' : '试试这些查询',
        languages ? '按型号找到页面，再用原文关键词定位段落。核对规格时请同时查看中文产品页。' : '',
        ...examples.map(example => button(example, () => {
          form.q.value = example;
          form.form.requestSubmit();
        }))));
      return;
    }
    const examples = ['CoreS3 有多沉', 'CoreS3 和 Core2 的屏幕有什么不同'];
    const queries = allowed.includes('products-docs') ? examples.map(example =>
      button(example, () => { form.q.value = example; form.form.requestSubmit(); }, 'outline')) : [];
    body.replaceChildren(empty('查询产品规格',
      queries.length ? '试试以下问题，或在上方输入要查的内容。' : '输入问题或选择筛选条件后查询。', ...queries));
  }

  function browse(collection, path = '') {
    if (collection !== 'daily-reports') form.leaveDaily();
    const { author, doc_date } = form.request().filters;
    if (collection === 'daily-reports' && (!author || !doc_date)) {
      form.daily();
      directory.highlight({ collection, path: '' });
      cancelPending();
      pager.hidden = toolbar.hidden = true;
      notify(message);
      notify(outcome);
      body.replaceChildren(empty('按人和日期查阅日报', '请填写作者 ID 与内容日期。'));
      return;
    }
    const daily = collection === 'daily-reports' ? { author, doc_date } : {};
    lastDirectory = { collection, path, ...daily };
    load(lastDirectory);
  }

  function search(request) {
    if (!request.q && !Object.keys(request.filters).length && !request.attribute) {
      if (files && request.collections) return browse(request.collections[0]);
      notify(message, '请输入关键词或填写至少一个筛选条件。', 'error');
      form.q.focus();
      return;
    }
    if (files && !request.q && request.collections?.[0] === 'daily-reports'
      && Object.keys(request.filters).length === 2) return browse('daily-reports');
    load({ request }, { submitted: true });
  }

  function showHeader(target, data, count, filesOnly) {
    const clarify = !files && !filesOnly && data.outcome === 'ambiguous';
    const browsing = center && !target.request.q;
    if (report) report.replaceChildren(...(browsing ? [] : retrievalReport(data.retrieval, target.request.retrieval)));
    toolbar.hidden = false;
    if (target.collection) {
      breadcrumb.replaceChildren(breadcrumbs(target, browse));
      directory.highlight(target, data.directories);
    } else {
      const title = !browsing ? '查询结果' : target.request.criteria ? '测试标准'
        : target.request.filters.source ? '全部文档' : '分类浏览';
      breadcrumb.replaceChildren(el('strong', '', clarify ? '请补充查询条件' : title));
      if (files) {
        directory.highlight();
        breadcrumb.append(button('返回目录', () => browse(lastDirectory?.collection || defaultCollection, lastDirectory?.path), 'text'));
      }
    }
    const total = data.total == null || count === data.total ? '' : ` / ${data.total}`;
    resultCount.textContent = filesOnly || (clarify && !count) ? '' : `${count}${total} ${clarify ? '条候选证据' : '项'}`;
    const note = [];
    if (filesOnly) {
      notify(outcome);
    } else if (files && data.outcome === 'ambiguous') {
      clarifyFiles(data, outcome, () => search({ ...target.request, selection: 'list' }));
    } else {
      if (clarify) note.push(data.clarification || '请说明要查询的型号或使用条件。');
      const facts = data.trace?.find(hop => hop.step === 'facts')?.outcome;
      const protocolNotice = data.retrieval?.reason === 'product_protocol' && data.protocol_review
        && typeof data.clarification === 'string' && data.clarification;
      if (data.outcome === 'conflict' || facts === 'conflict') {
        note.push(protocolNotice ? '资料有冲突。' + protocolNotice : '资料有冲突，请核对各条证据。');
      }
      const coverage = data.coverage || data.structured_coverage;
      const missingAttributes = coverage?.missing_attributes || {};
      const gaps = Object.entries(missingAttributes);
      const missing = (data.missing_products || coverage?.missing_products || [])
        .filter(name => !Object.hasOwn(missingAttributes, name));
      const hasGaps = gaps.length > 0 || missing.length > 0;
      if (data.structured_coverage && hasGaps) note.push('相关原文尚未补全结构化规格。');
      const insufficient = data.outcome === 'insufficient_evidence' || facts === 'insufficient_evidence';
      if (insufficient && !hasGaps) {
        note.push((protocolNotice || (data.retrieval?.reason === 'product_page' && data.clarification))
          ? '证据不足。' + data.clarification : '证据不足，当前资料无法确认结论。');
      }
      if (unified && !count && !hasGaps && methodRetryHint(target.request, data)) {
        note.push('查 UIFlow2 方法时，核对类名大小写，写明具体操作或“类名.方法名”。保留型号和版本等条件。更多查法见「检索说明」。');
      }
      if (gaps.length) {
        const details = gaps.slice(0, 8).map(([product, keys]) =>
          product + ' 缺少' + keys.map(k => attributes.get(k) || k).join('、') + '的证据');
        if (gaps.length > 8) details.push('另有 ' + (gaps.length - 8) + ' 款型号未列出');
        note.push(details.join('。') + '。');
      }
      if (missing.length) note.push('缺少资料的型号　' + missing.join('、') + '。');
      const state = data.index_status || {};
      const pending = (state.pending || 0) + (state.processing || 0);
      if (pending) note.push(`检索范围内有 ${pending} 份内容待解析。`);
      if (state.failed) note.push(`检索范围内有 ${state.failed} 份内容解析失败。`);
      if (data.degraded === 'index_unavailable') note.push('内容索引暂不可用，请稍后重试。');
      else if (data.degraded) note.push('已使用基础检索，部分辅助查询不可用。');
      if (center && data.total > 100) {
        note.push(target.request.criteria ? '最多显示前 100 项。可按分类、状态或关键词筛选。'
          : '最多显示前 100 项。可按类型或栏目缩小范围。');
        if (!target.request.criteria && canReadFile(source)) note.push('浏览全部文档请前往「文件」中的「' + collectionName(source) + '」。');
      } else if (!files && count === 100 && data.total > count) note.push('已显示前 100 项，可缩小范围继续查询。');
      const explanation = clarify || center ? '' : searchInfo(data, hasGaps);
      const actions = clarify ? [refineQuery(form, data)] : [];
      notify(outcome, compact([note.join(' '), explanation]), note.length ? 'warn' : '', ...actions);
    }
  }

  async function load(target, { cursor, fileCursor, submitted = false } = {}) {
    if (!target) return;
    // Refresh, retries and pagination retain their original body. Never replay
    // a previous mode after the user has opted into local-only matching.
    if (!files && !center && (target.request.retrieval || 'auto') !== form.requestMode()) return;
    const signature = JSON.stringify([target, cursor, fileCursor]);
    if (loading === signature) return;
    clearReview?.();
    loading = signature;
    inFlight?.abort();
    inFlight = new AbortController();
    const signal = inFlight.signal;
    const changed = JSON.stringify(current) !== JSON.stringify(target);
    current = target;
    for (const btn of busyButtons) setBusy(btn, true);
    results.setAttribute('aria-busy', 'true');
    if (changed) batch?.reset();
    if (batch) batch.review.disabled = true;
    if (changed) {
      body.replaceChildren();
      attachment?.clear();
      if (report) report.replaceChildren();
      notify(outcome);
      pager.hidden = toolbar.hidden = true;
      rows.clear();
    }
    notify(message, '正在读取…');
    // Starting a new search may have removed the previous clarification button.
    const focus = document.activeElement;
    const question = form.q.value;
    try {
      const options = { signal };
      let path = '/search';
      if (target.collection) {
        const params = new URLSearchParams({ ...target, limit: 20 });
        if (cursor) params.set('cursor', cursor);
        path = '/files?' + params;
      } else {
        options.method = 'POST';
        options.body = { ...target.request };
        if (files || mode === 'facts') options.body.mode = mode;
        if (files || fileCursor) options.body.cursor = fileCursor || cursor;
        else if (cursor) options.body.limit = cursor;
      }
      const reply = await api(path, options);
      if (signal.aborted) return;
      if (fileCursor) {
        if (!reply.files) throw new Error('未收到下一页文件，请重新查询。');
        attachment.render(target, reply.files, false, true);
        notify(message);
        return;
      }
      const data = files && !target.collection ? reply.files : reply;
      if (!data) throw new Error('未收到文件查询结果，请重新查询。');
      if (center && (!Array.isArray(data.results) || data.results.some(item => item?.citation?.collection !== source))) {
        throw new Error('无法核对文档来源，请重新查询。');
      }
      if (source === HANDBOOK && target.request.criteria
          && data.results.some(item => !matchesCriteria(item.citation, target.request.criteria))) {
        throw Object.assign(new Error('测试项与筛选条件不一致，请重新查询。'), { status: 409 });
      }
      if (!cursor || !files) {
        rows.clear();
        batch?.reset();
      }
      const ambiguous = data.outcome === 'ambiguous';
      for (const dir of data.directories || []) {
        const entry = button(dir.name, () => browse(target.collection, dir.path), 'folder-entry', 'folder');
        entry.append(icon('right'));
        rows.set('dir:' + dir.path, entry);
      }
      for (const item of data.results || []) {
        if (files) {
          const checkbox = (target.collection || data.outcome === 'found') && batch.offer(item);
          rows.set('file:' + item.asset_id, fileRow(item, ambiguous, showDetail, message, checkbox));
        } else rows.set(rows.size, evidence(item, showDetail, { browse: center && !target.request.q }));
      }
      const filesOnly = attachment && data.files && !rows.size && data.outcome === data.files.outcome;
      if (!cursor) attachment?.render(target, data.files, filesOnly, false);
      showHeader(target, data, rows.size, filesOnly);
      if (review && !data.files && canReview(options.body, data) && JSON.stringify(form.request()) === JSON.stringify(target.request)) {
        offerReview(options.body, data.resolved_filters);
      }
      notify(message);
      next = !files && rows.size && rows.size < data.total && rows.size < 100
        ? Math.min(100, rows.size + target.request.limit) : data.next_cursor;
      pager.hidden = !next;
      const children = [];
      // A model suggestion is an independent citation, outside the answer count.
      const identification = data.identification;
      const lead = !files && Array.isArray(identification) && identification.length === 1 && identification[0];
      if (lead?.type === 'passage' && lead.review_required === true && lead.citation?.doc_id
          && lead.citation.asset_id && typeof lead.snippet === 'string' && lead.snippet.trim()) {
        const section = el('section', 'identity-evidence',
          el('div', 'actions', el('h2', '', '型号识别依据'), el('p', 'sub', '请先核对建议的型号。此条不计入查询结果。')),
          evidence(lead, showDetail));
        section.setAttribute('aria-label', '型号识别依据');
        children.push(section);
      }
      if (files && data.evidence?.length) children.push(fileEvidence(data, showDetail));
      if (!rows.size && !filesOnly && (files || !['ambiguous', 'insufficient_evidence'].includes(data.outcome))) {
        children.push(target.collection ? empty('此目录为空', '可以切换其他集合，或使用上方的查找。')
          : empty('没有符合条件的结果', center ? '试试更短的关键词，或重置筛选条件。' : '请核对型号、资料版本与查询范围。'));
      } else if (files && data.results.length) {
        children.push(fileColumns(data.results.some(isCopy)));
      }
      children.push(...rows.values());
      syncRows(body, children, rows);
      batch?.sync();
      if (submitted && !root.closest('[hidden]') && document.activeElement === focus && form.q.value === question) {
        const choices = outcome.querySelector('select');
        const title = breadcrumb.firstElementChild;
        title.tabIndex = -1;
        (choices || title).focus({ preventScroll: true });
        const first = choices ? outcome : results.querySelector('article') || body;
        if (toolbar.getBoundingClientRect().top < 0 || first.getBoundingClientRect().bottom > window.innerHeight) {
          toolbar.scrollIntoView({ block: 'start' });
        }
      }
      if (cursor && pager.hidden && document.activeElement === more) refresh.focus({ preventScroll: true });
    } catch (error) {
      if (signal.aborted) return;
      if (error.status === 403 || error.status === 409) {
        batch?.reset();
        body.replaceChildren();
        attachment?.clear();
        if (report) report.replaceChildren();
        rows.clear();
        notify(outcome);
        pager.hidden = toolbar.hidden = true;
      }
      const retry = [403, 409].includes(error.status) ? {} : { cursor, fileCursor };
      const detail = !files && error.status >= 500 ? '查询服务暂不可用，请稍后重试。' : error.message;
      notify(message, detail, 'error', button(error.status === 409 ? '重新查询' : '重试',
        () => load(target, { ...retry, submitted })));
    } finally {
      if (!signal.aborted) {
        results.setAttribute('aria-busy', 'false');
        if (batch) batch.review.disabled = false;
        loading = null;
        for (const btn of busyButtons) setBusy(btn, false);
      }
    }
  }

  start();
  return { root, catalog: form.catalog };
}
