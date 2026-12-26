import { api, button, canReadFile, canReadText, collectionName, compact, dialog, el, field,
  heading, icon, idPart, info, input, notify, setBusy, status } from './core.js';
import { scoreDetails } from './scores.js';
import { canDownload } from './transfer.js';
import { designNotice, distributionNotice, guideNotice, pageCitation, productPdf, sourceReview } from './media.js';
import { pdfContext, readPdf } from './pdf.js';
import { catalogNotice, centerLabel, copyNotice, isCatalog, isCopy, languageNotice, onlinePage } from './center.js';
import { HANDBOOK, handbookAttachments, handbookNotice } from './handbook.js';

function position(citation) {
  const c = citation;
  const lines = c.line_start ? `第 ${c.line_start}${c.line_end && c.line_end !== c.line_start ? '–' + c.line_end : ''} 行` : '';
  const page = c.page ? `第 ${c.page}${c.page_end && c.page_end !== c.page ? '–' + c.page_end : ''} 页` : '';
  return compact([page, lines, c.column && `列 ${c.column}`, c.header_line && `表头第 ${c.header_line} 行`,
    c.refdes && '位号 ' + c.refdes]);
}

// Highlight only plain cells which still agree with the cited row. For rich
// Markdown, use the original excerpt instead of interpreting its contents.
function protocolValues({ type, citation: c, table_header: header, table_cell: target, snippet }) {
  if (c?.collection !== 'product-protocols' || type !== 'passage' || !target?.selector
      || !(c.header_line > 0 && c.header_line < c.line_start && c.line_start === c.line_end)
      || [header, snippet].some(v => typeof v !== 'string' || v.includes('\\|') || v.includes('\n'))) return;
  const cells = line => line.trim().replace(/^\||\|$/g, '').split('|').map(v => v.trim());
  const fields = cells(header), values = cells(snippet), pick = target.selector;
  const matches = (item, column) => Number.isSafeInteger(column) && column > 0
    && item.header && item.header === fields[column - 1] && item.value && item.value === values[column - 1];
  if (fields.length !== values.length || fields.length < 2
      || !matches(target, c.column) || !matches(pick, pick.column)) return;
  const list = el('dl', 'condition-values protocol-values');
  if (pick.column !== c.column) list.append(el('dt', '', pick.header), el('dd', '', pick.value));
  list.append(el('dt', '', target.header), el('dd', 'fact-value', target.value));
  return list;
}

function referenceTable(result) {
  const { citation: c, snippet, table_header: header, table_skus: skus } = result;
  if (c?.collection !== 'product-languages' || result.table_notice || !Number.isSafeInteger(c.header_line)
    || !Number.isSafeInteger(c.line_start) || c.header_line < 1
    || !(c.header_line + 2 <= c.line_start && c.line_start === c.line_end)
    || ('table_skus' in result) !== ('sku_line' in c)
    || ('sku_line' in c && !(skus && c.sku_line === c.header_line + 2 && c.sku_line < c.line_start))) return;
  const rows = skus ? [header, skus, snippet] : [header, snippet];
  if (rows.some(s => typeof s !== 'string' || !/^\|.*\|$/.test(s) || s.includes('\\|'))) return;
  const matrix = rows.map(s => s.slice(1, -1).split('|').map(v => v.trim()));
  const size = matrix[0].length;
  if (size < 2 || size > 12 || matrix.some(r => r.length !== size || !r[0]) || matrix[0].some(v => !v)
    || (skus && matrix[1][0].toUpperCase() !== 'SKU')) return;
  const labels = matrix[1][0].toUpperCase() === 'SKU' ? matrix[1] : matrix[0];
  const keys = labels.slice(1).map(v => v.normalize('NFKC').toUpperCase());
  if (keys.some(v => !v) || new Set(keys).size !== size - 1) return;
  // Put each labelled SKU on its own row, preserving printed order and
  // all cells. A model name alone need not identify a hardware revision.
  const view = skus ? matrix[0].map((_, i) => matrix.map(row => row[i])) : matrix;
  const lines = [c.header_line, c.sku_line, c.line_start].filter(Boolean).join('、');
  const table = el('table', 'edition-table reference-table');
  const caption = el('caption', '', '原表第 ' + lines + ' 行' + (skus ? ' · 按 SKU 分行' : ''));
  const head = el('thead'), body = el('tbody');
  view.forEach((row, i) => {
    const tr = el('tr');
    row.forEach((value, j) => {
      const cell = el(i && j ? 'td' : 'th', '', value);
      if (!i || !j) cell.scope = i ? 'row' : 'col';
      tr.append(cell);
    });
    (i ? body : head).append(tr);
  });
  table.append(caption, head, body);
  if (skus) table.classList.add('by-sku');
  const wrap = el('div', 'table-wrap edition-wrap', table);
  wrap.tabIndex = 0;
  return el('div', 'edition-view', wrap);
}

// This is a small, rectangular source excerpt, never general Markdown or HTML.
// Preserve all columns, even when only one variant was requested.
function comparisonTable(result) {
  const { citation: c, matched_skus: codes, source_lines: lines, snippet, match_scope: scope } = result;
  if (c?.collection !== 'products-docs' || result.type !== 'passage'
      || !(scope === 'sku' || (scope === 'product_page' && result.review_required === true))
      || !Array.isArray(codes) || !codes.length || codes.some(v => typeof v !== 'string' || !v.trim())
      || !Array.isArray(lines) || lines.length < 2 || lines.length > 60
      || lines[0] !== c.line_start || lines.at(-1) !== c.line_end
      || lines.some((n, i) => !Number.isSafeInteger(n) || n <= (lines[i - 1] || 0))
      || typeof snippet !== 'string' || snippet.includes('\\|')) return;
  const rows = snippet.split('\n').filter(line => line !== '…');
  if (rows.length !== lines.length || rows.some(line => !/^\|.*\|$/.test(line))) return;
  const matrix = rows.map(line => line.slice(1, -1).split('|').map(s => s.trim()));
  const header = matrix[0];
  if (header[0].toUpperCase() !== 'SKU' || header.length < 2 || header.length > 12
      || matrix.some(row => row.length !== header.length || !row[0])) return;
  const wanted = codes.map(code => code.toUpperCase());
  const indexes = (cells, code) => cells.flatMap((value, i) =>
    i && value.toUpperCase().split('/').some(s => s.trim() === code) ? [i] : []);
  const columns = wanted.flatMap(code => indexes(header, code));
  const labels = matrix.map(row => row[0]);
  const horizontal = columns.length > 0;
  if (wanted.some(code => indexes(horizontal ? header : labels, code).length !== 1)) return;
  const table = el('table', 'edition-table');
  const caption = el('caption', '', '型号对比表节选 · 第 ' + lines.join('、') + ' 行');
  const head = el('thead'), body = el('tbody');
  const exact = scope === 'sku' && !result.review_required;
  matrix.forEach((row, i) => {
    const tr = el('tr');
    row.forEach((value, j) => {
      const mark = exact && (horizontal ? columns.includes(j) : i && wanted.includes(row[0].toUpperCase()));
      const cell = el(i && j ? 'td' : 'th', mark ? 'selected-sku' : '', value);
      if (!horizontal && i) cell.dataset.field = header[j];
      if (!i || !j) cell.scope = i ? 'row' : 'col';
      tr.append(cell);
    });
    (i ? body : head).append(tr);
  });
  table.append(caption, head, body);
  const wrap = el('div', 'table-wrap edition-wrap', table);
  wrap.tabIndex = 0;
  const view = el('div', 'edition-view', wrap);
  if (!horizontal) {
    table.classList.add('edition-rows');
  } else if (exact && new Set(columns).size <= 2) {
    table.classList.add('edition-focus');
    if (new Set(columns).size < header.length - 1) {
      const toggle = button('显示全部型号', () => {
        const all = table.classList.toggle('all-columns');
        toggle.setAttribute('aria-expanded', String(all));
        toggle.textContent = all ? '只看所问型号' : '显示全部型号';
      }, 'text edition-toggle');
      toggle.setAttribute('aria-expanded', 'false');
      view.append(toggle);
    }
  }
  return view;
}

// A related passage is a reading lead. Only render the source text, without
// the value fields or the field-specific label used by ordinary spec excerpts.
export function relatedPassage(item, openAsset) {
  if (item?.type !== 'passage' || item.review_required !== true || typeof item.snippet !== 'string'
      || !item.snippet.trim() || !item.citation?.doc_id || !item.citation.asset_id
      || item.citation.collection !== 'products-docs' || !Number.isInteger(item.citation.revision)
      || item.citation.revision < 1 || !Number.isInteger(item.citation.line_start) || item.citation.line_start < 1
      || !Number.isInteger(item.citation.line_end) || item.citation.line_end < item.citation.line_start) {
    throw new Error('无法核对相关原文的内容或引用，请返回原查询后重试。');
  }
  const { type, product, heading, title, section, snippet, citation } = item;
  return evidence({ type, product, heading, title, section, snippet, citation }, openAsset);
}

function topicExamples(result, openAsset) {
  const card = result.topic_examples;
  if (result.citation?.collection !== 'uiflow2-docs' || result.type !== 'passage'
    || card?.scope !== 'topic_only' || !Array.isArray(card.items) || card.items.length > 4
    || !/^[0-9a-f]{40}(?:[0-9a-f]{24})?$/.test(card.source?.commit)
    || !/^[0-9a-f]{64}$/.test(card.source?.sha256)) return;
  const links = el('ul');
  for (const pin of card.items) {
    if (pin?.collection !== 'uiflow2-docs' || pin.role !== 'example' || !canDownload(pin)
      || !pin.doc_id || !pin.asset_id || !pin.source_rev || !/^[0-9a-f]{64}$/.test(pin.sha256)
      || !['revision', 'size_bytes', 'rst_line'].every(k => Number.isSafeInteger(pin[k]) && pin[k] > 0)
      || !/^[\w.+-]+\.(py|m5f2)$/.test(pin.filename)) continue;
    const kind = pin.filename.endsWith('.py') ? 'Python' : '积木';
    const inspect = () => openAsset(pin.asset_id, null, { pin, role: 'example', title: '示例原件' });
    const file = button(el('span', '', pin.filename), inspect, 'text', 'file');
    links.append(el('li', '', el('span', 'topic-kind', kind), file));
  }
  if (!links.childElementCount) return;
  const box = el('section', 'topic-examples', el('h4', '', '同主题示例'),
    el('p', 'sub', '示例来自同一篇文档。请核对开发板和代码中实际调用的方法。'), links);
  box.setAttribute('aria-label', '同主题示例');
  return box;
}

function methodTitle(result) {
  if (result.citation?.collection !== 'uiflow2-docs' || result.type !== 'passage') return;
  const document = result.title_source?.document;
  const method = result.heading?.trim();
  if (!document || !method || !/^[a-zA-Z_]\w*\.[a-zA-Z_]\w*(?:\(.*\))?$/.test(method)) return;
  return { document, method };
}

export function evidence(result, openAsset, { browse = false } = {}) {
  const c = result.citation || {};
  const declaration = methodTitle(result);
  const path = typeof result.title === 'string' ? result.title.trim() : '';
  const title = path || c.title || (result.type === 'fact'
    ? compact([result.product, result.attribute || result.key])
    : compact([result.product, result.heading || result.section || c.filename || collectionName(c.collection)]));
  const owner = path && result.product && !path.includes(result.product) ? result.product : '';
  const context = declaration?.document || centerLabel(c, browse) || owner;
  const copy = isCopy(c);
  const handbook = c.collection === HANDBOOK;
  const preview = browse && (c.collection === 'internal-docs' || handbook);
  const label = context && el('p', 'sub', context);
  const name = el('h3', '', declaration?.method || title || '原文证据');
  const body = preview ? el('article', 'evidence guide-preview', el('header', '', name, label))
    : el('article', 'evidence', label, name, catalogNotice(c));
  const matched = result.match_scope === 'sku' && !result.review_required && Array.isArray(result.matched_skus)
    ? result.matched_skus.join(' / ') : '';
  if (matched) body.append(el('p', 'sub', '原文对应型号　' + matched));
  if (copy) body.append(copyNotice(c));
  const warning = guideNotice(c) || sourceReview(c) || sourceReview(result) || distributionNotice(c) || distributionNotice(result);
  if (warning) body.append(el('p', 'media-note', warning));
  if (designNotice(c)) {
    body.append(el('p', 'media-note', designNotice(c)));
    const pin = c.dimension_drawing;
    if (pin && canReadFile(pin.collection)) {
      const inspect = () => openAsset(pin.asset_id, null, { pin, role: 'dimension', title: '尺寸图' });
      body.append(button('核对尺寸图 · 原文第 ' + pin.line + ' 行', inspect, 'text', 'file'));
    }
  }
  const pdf = pageCitation(c);
  if (pdf) {
    const span = c.page_end > c.page ? `${c.page}–${c.page_end}` : c.page;
    const title = `第 ${span} 页 / 共 ${c.pages} 页`;
    const link = canReadText(c.collection) ? button(title, () => readText(c), 'text', 'book') : el('strong', '', title);
    if (canReadText(c.collection)) link.setAttribute('aria-label', `读第 ${c.page} 页`);
    body.append(el('div', 'pdf-evidence', link, el('span', '', c.extraction === 'ocr' ? 'OCR 识别' : 'PDF 文字层')));
    if (c.extraction === 'ocr') body.append(el('p', 'sub', '数值、引脚号和单位请与 PDF 原页核对。'));
    if (result.match_scope === 'pdf_visual' && result.review_required === true
        && c.extraction === 'ocr' && typeof result.visual_match === 'string') {
      body.append(el('p', 'media-note', '原页图中可见　' + result.visual_match));
    }
    if (result.match_scope === 'pdf_variant' && result.review_required === true
        && typeof result.matched_text === 'string') {
      body.append(el('p', 'media-note', '近似匹配 · 原文为「' + result.matched_text + '」'));
    }
    const block = pdfContext(result, name.textContent);
    if (block) body.append(block.node);
  }
  const review = result.review_required === true;
  if (handbook) {
    body.append(handbookNotice(c, review));
  } else if (c.collection === 'product-languages') {
    if (result.reference_match === 'catalog' || result.reference_match === 'candidate') {
      const basis = result.reference_match === 'candidate'
        ? '共用 SKU 的候选产品 · 显示来源首段，请选择具体型号。'
        : '按产品目录定位 · 显示来源首段，词语覆盖率仅反映标题和原文。';
      body.append(el('p', 'sub reference-match', basis));
    }
    body.append(languageNotice(c));
  } else if (review && !c.method_notices?.length) {
    body.append(el('p', 'review-required', el('strong', '', '待核对'),
      result.match_scope === 'pdf_variant' ? '未找到逐字匹配，请核对原文写法、完整型号和适用条件。'
        : result.match_scope === 'pdf_visual' ? '此处按图中文字定位。下方 OCR 节选可能漏字，请查看原页。'
        : c.collection === 'internal-docs' || c.collection === 'docs-center' ? '请打开相关章节核对具体步骤。'
        : c.collection === 'component-notes' ? '请核对原表位置、芯片型号和工作模式。不能据此判定板卡兼容性。'
        : c.collection === 'product-protocols' ? '请对照协议原文，核对型号、固件版本和读写条件。'
        : result.scores?.jev != null ? '候选原文尚未确认，请核对来源和适用条件。' : '相关规格原文，请核对字段和适用条件。'));
  } else if (result.matched_condition) {
    const values = el('dl', 'condition-values',
      el('dt', '', '匹配条件与数值'), el('dd', 'fact-value', result.matched_condition));
    if (result.value != null) values.append(el('dt', '', '完整原文'), el('dd', '', result.value));
    body.append(values);
  } else if (result.value != null) body.append(el('p', 'fact-value', result.value));
  if (!review && result.condition) body.append(el('p', 'sub', '适用条件　' + result.condition));
  if (result.snippet && (review || result.type !== 'fact')) {
    const protocol = c.collection === 'product-protocols' && typeof result.table_header === 'string';
    const table = referenceTable(result) || comparisonTable(result) || (!review && protocolValues(result));
    if (c.collection === 'product-languages' && (result.table_notice || (result.table_header && !table))) {
      body.append(el('p', 'media-note', '请打开正文核对原表的列名与型号，当前节选无法可靠对应各列。'));
    }
    let snippet = result.snippet;
    if (declaration) {
      const [first, ...lines] = snippet.split('\n');
      if (first.replace(/^#{1,6}\s+/, '') === declaration.method && lines.join('').trim()) {
        snippet = lines.join('\n').trimStart();
      }
    }
    const printed = protocol || c.collection === 'product-languages'
      ? [result.table_header, result.table_skus, snippet].filter(Boolean).join('\n') : snippet;
    const original = el('blockquote', '', printed);
    if (table) body.append(table, el('details', 'edition-source', el('summary', '', '查看原文节选'), original));
    else if (c.dimension_drawing?.line === c.line_start && /^(?:<img\b|!?\[)/i.test(result.snippet)) {
      body.append(el('details', 'edition-source', el('summary', '', '查看图纸引用原文'), original));
    }
    else body.append(original);
  }
  const examples = !browse && topicExamples(result, openAsset);
  if (examples) body.append(examples);
  const attachments = handbookAttachments(c, openAsset);
  if (attachments && preview) {
    const summary = el('div', '', ...body.childNodes);
    body.append(el('div', 'handbook-preview', summary, attachments));
  } else if (attachments) body.append(attachments);
  const scores = !browse && scoreDetails(result);
  if (scores) body.append(scores);
  if (c.doc_id) {
    const actions = el('div', 'actions');
    const textPage = !handbook || !['manual', 'illustration'].includes(c.role);
    if (!pdf && textPage && canReadText(c.collection)) actions.append(button('读正文', () => readText(c), 'text', 'book'));
    const zh = c.zh_reference;
    if (c.collection === 'product-languages' && zh?.collection === 'products-docs'
      && zh.locale === 'zh_CN' && zh.asset_id && zh.doc_id && /^[a-f0-9]{64}$/.test(zh.sha256)
      && Number.isSafeInteger(zh.revision) && zh.revision > 0 && zh.line_start === 1 && zh.line_end === 1
      && canReadText('products-docs')) {
      const compare = () => readText(zh, compact([c.product, c.sku, '中文产品页']));
      actions.append(button('核对中文页', compare, 'text', 'book'));
    }
    if (c.collection === 'uiflow2-docs' && canReadText(c.collection)) {
      for (const item of c.method_notices || []) {
        const pin = item.english;
        if (!pin?.asset_id || !pin.doc_id || !/^[a-f0-9]{64}$/.test(pin.sha256)
          || !(pin.line_start > 0 && pin.line_start === item.line_start && pin.line_end === pin.line_start)) continue;
        const compare = () => readText({ ...pin, collection: c.collection, line_end: item.line_end },
          item.method + ' · 英文声明');
        actions.append(button('核对英文声明', compare, 'text', 'book'));
      }
    }
    if (c.links?.original && canReadFile(c.collection)) {
      const inspect = copy ? '查看副本' : isCatalog(c) ? '查看目录文件' : '查看原件';
      actions.append(button(inspect, () => openAsset(c.asset_id), 'text', 'file'));
    }
    const online = onlinePage(c);
    if (online) actions.append(online);
    const summary = compact([collectionName(c.collection), c.path || c.filename,
      c.hardware_version && '硬件 ' + c.hardware_version, c.version && '资料 ' + c.version,
      c.revision && `修订 ${c.revision}`, position(c)]);
    const details = el('details', 'citation', el('summary', '', preview ? '引用' : summary), info([
      ['出处', preview ? summary : ''],
      ['完整标题', declaration ? title : ''],
      ['原站测试项', handbook && c.handbook?.test_id || ''],
      ['原站修订', handbook && c.handbook?.revision || ''],
      ['文档标识', c.doc_id], [copy ? '副本标识' : '原件标识', c.asset_id], ['SHA-256', c.sha256],
      ['规格原文', result.type === 'fact' ? result.snippet : null],
      [matched || result.page_skus ? '产品页登记 SKU' : 'SKU', c.sku],
      ['快照', c.source_rev !== c.commit && c.source_rev || ''],
      ['仓库', c.repo], ['提交', c.commit], ['解析器', c.parser_version],
    ]));
    body.append(el('footer', 'source', details, actions));
  }
  return body;
}

export function readerForm() {
  const id = input('doc_id', '文档标识');
  const revision = input('revision', '修订号', 'number');
  id.required = revision.required = true;
  revision.min = 1;
  const form = el('form', 'actions pad panel', field('文档标识', id), field('修订号', revision),
    button('读正文', null, 'primary', 'book'));
  form.addEventListener('submit', event => {
    event.preventDefault();
    readText({ doc_id: id.value.trim(), revision: Number(revision.value) });
  });
  return { root: el('section', '', heading('阅读正文', '按引用中的文档标识和修订号阅读指定版本。'), form) };
}

export function readText(citation, productLabel = '') {
  if (pageCitation(citation) || productPdf(citation)) return readPdf(citation);
  const { panel, content, signal } = dialog('阅读正文', 'reader');
  const message = status();
  const text = el('div', 'reading');
  const notice = el('p', 'media-note');
  notice.hidden = true;
  const range = el('span', 'sub');
  const prev = button('上一页', () => load(Math.max(0, current.offset - 8000), 'prev'));
  const next = button('下一页', () => load(current.next_offset));
  const jump = button('定位引用行', () => load(0, 'locate'), 'text');
  const controls = el('div', 'actions page-controls', range, prev, next, jump);
  let current;
  let pending = false;
  controls.hidden = true;
  jump.hidden = !citation.line_start;
  content.append(el('p', 'sub', compact([productLabel || citation.path || citation.filename || citation.doc_id,
    `修订 ${citation.revision}`, position(citation)])),
    controls, message, notice, text);
  if (isCopy(citation)) controls.before(copyNotice(citation));
  if (citation.collection === HANDBOOK) controls.before(handbookNotice(citation));
  if (citation.collection === 'product-languages') controls.before(languageNotice(citation));

  async function load(offset, direction) {
    if (pending || offset == null) return;
    pending = true;
    for (const btn of [next, prev, jump]) setBusy(btn, true);
    notify(message, '正在读取指定修订…');
    const ref = citation.line_start;
    const initial = offset;
    try {
      const path = `/docs/${idPart(citation.doc_id)}/revisions/${idPart(citation.revision)}/text`;
      const params = new URLSearchParams({ limit: direction === 'prev' ? current.offset - offset : 8000 });
      if (direction === 'locate') {
        params.set('line', ref);
        params.set('before', 4);
      } else {
        params.set('offset', offset);
      }
      if (citation.asset_id) params.set('asset_id', citation.asset_id);
      const page = await api(path + '?' + params.toString(), { signal });
      if (page.citation?.doc_id !== citation.doc_id || page.citation?.revision !== citation.revision
          || (citation.asset_id && page.citation?.asset_id !== citation.asset_id)
          || (citation.collection === HANDBOOK && (page.citation?.collection !== HANDBOOK
            || (citation.source_rev && page.citation?.source_rev !== citation.source_rev)))
          || (['uiflow2-docs', 'product-languages', 'products-docs', HANDBOOK].includes(citation.collection)
            && citation.sha256 && page.citation?.sha256 !== citation.sha256)
          || (direction === 'locate' && !(page.citation.line_start <= ref && page.citation.line_end >= ref))) {
        throw new Error('正文与当前引用不一致，请重新查询。');
      }
      current = page;
      if (isCopy(page.citation) && !content.querySelector('.copy-note')) controls.before(copyNotice(page.citation));
      if (page.citation.collection === HANDBOOK && !content.querySelector('.handbook-note')) {
        controls.before(handbookNotice(page.citation));
      }
      if (page.citation.collection === 'product-languages' && !content.querySelector('.language-note')) {
        controls.before(languageNotice(page.citation));
      }
      prev.disabled = page.offset === 0;
      next.disabled = page.next_offset == null;
      controls.hidden = false;
      range.textContent = compact([position(page.citation || {}), `共 ${page.total} 字符`]);
      notice.textContent = guideNotice(page.citation) || designNotice(page.citation);
      notice.hidden = !notice.textContent;
      text.replaceChildren();
      const start = page.citation?.line_start;
      const lines = page.text.split('\n');
      if (lines.at(-1) === '') lines.pop();
      const block = pdfContext(page);
      for (const [index, line] of lines.entries()) {
        const number = start != null ? start + index : null;
        if (number === block?.first) text.append(block.node);
        const hit = ref && number >= ref && number <= (citation.line_end || ref);
        text.append(el('div', hit ? 'line marked' : 'line', el('span', 'line-number', number), el('span', '', line)));
      }
      const target = text.querySelector('.marked');
      notify(message, '');
      if (target) target.scrollIntoView({ block: 'center' });
      else panel.scrollTop = 0;
    } catch (error) {
      if (signal.aborted) return;
      notify(message, error.message, 'error', button('重试', () => load(initial, direction)));
    } finally {
      pending = false;
      for (const btn of [next, prev, jump]) setBusy(btn, false);
    }
  }
  load(0, citation.line_start ? 'locate' : 'start');
}
