import { api, button, canReadFile, canReadText, compact, dialog, el, idPart, input,
  notify, run, status } from './core.js';
import { designNotice, distributionNotice, pageCitation, productPdf, versionNote } from './media.js';
import { canPreviewPdf, pageImage, pageViewer, previewFile } from './pdf-preview.js';
import { getBytes, pinnedFile, requestDownload } from './transfer.js';

const segmentSize = 8000;
const integer = n => Number.isSafeInteger(n) && n >= 0;

// Keep derived context outside the quoted source and the numbered lines.
// A page response may contain other sections before and after this block.
export function pdfContext({ citation: c, pdf_block: block, snippet, text }, title = '') {
  if (!block || !c || !pageCitation(c) || (c.page_end ?? c.page) !== c.page
      || !['paragraph', 'table', 'code', 'figure'].includes(block.kind)) return;
  const end = c.line_end ?? c.line_start;
  if (![c.line_start, end, block.line_start, block.line_end].every(n => integer(n) && n > 0)) return;
  const first = Math.max(c.line_start, block.line_start);
  const last = Math.min(end, block.line_end);
  if (first > last) return;
  const heading = typeof block.heading === 'string' ? block.heading.trim() : '';
  const header = block.kind === 'table' && typeof block.header === 'string' ? block.header.trim() : '';
  const clean = value => typeof value === 'string' ? value.trim().replace(/\s+/gu, ' ') : '';
  const source = clean(snippet ?? text);
  const showHeading = heading && !clean(title).includes(clean(heading))
    && !(typeof snippet === 'string' && clean(snippet.split('\n', 1)[0]) === clean(heading));
  const showHeader = header && !source.includes(clean(header)) && clean(heading) !== clean(header);
  if (!showHeading && !showHeader) return;
  const node = el('div', 'pdf-context');
  const range = first > c.line_start || last < end ? `第 ${first}${last === first ? '' : '–' + last} 行` : '';
  if (showHeading || range) {
    const label = el('p', 'sub pdf-heading');
    label.textContent = compact([range, showHeading ? heading : '']);
    node.append(label);
  }
  if (showHeader) {
    const label = el('p', 'sub pdf-header');
    label.textContent = '表头　' + header;
    node.append(label);
  }
  return { first, node };
}

function consistent(pin, part, number, pages, offset, previous) {
  const c = part?.citation;
  if (!c || !pageCitation(c) || typeof part.text !== 'string'
      || !['doc_id', 'revision', 'asset_id', 'collection', 'sha256'].every(k => pin[k] && c[k] === pin[k])
      || (pin.source_rev && c.source_rev !== pin.source_rev) || c.pages !== pages
      || (pin.parser_version && c.parser_version !== pin.parser_version)
      || c.page !== number || (c.page_end ?? number) !== number
      || !integer(c.line_start) || !c.line_start || !integer(c.line_end) || c.line_end < c.line_start
      || !integer(part.total) || !integer(part.offset) || !integer(part.page_end_offset)
      || (offset != null && part.offset !== offset) || part.page_end_offset > part.total
      || (previous && (previous.total !== part.total || (previous.citation.page === number
        && previous.page_end_offset !== part.page_end_offset)))) return false;
  // Offsets count Unicode code points across the entire document, including
  // pages before this one. Never infer the next page by adding the limit.
  const length = Array.from(part.text).length;
  const end = part.offset + length;
  return length <= segmentSize && end <= part.page_end_offset && (end === part.page_end_offset
    ? part.next_offset === null : length > 0 && part.next_offset === end);
}

function downloadPdf(pin, pages, message, signal) {
  const btn = button('下载 PDF', () => run(btn, message, '正在核对原件…', async () => {
    const file = await pinnedFile(pin, signal);
    if (!productPdf(file) || file.media.pages !== pages) throw new Error('原件信息已变化，请重新查询。');
    const data = await getBytes(file, signal);
    if (signal.aborted) return;
    requestDownload(file, data);
    notify(message, `已发起下载 «${file.filename}»。请在 PDF 阅读器中核对原页。`, 'success');
  }), 'text', 'download');
  return btn;
}

export function readPdf(pin, { visual = false } = {}) {
  const cited = pageCitation(pin);
  const readable = canReadText(pin.collection) && (cited || (productPdf(pin)
    && pin.parse_status === 'ready' && ['text', 'mixed', 'ocr'].includes(pin.media.method)));
  let preview = !cited && canPreviewPdf(pin) ? pin : null;
  if (visual ? !preview : !readable) return;
  const pages = cited ? pin.pages : pin.media.pages;
  const origin = cited ? pin.page : 1;
  const title = () => visual ? 'PDF 原页预览' : '阅读正文';
  const { panel, content, signal } = dialog(title(), 'reader pdf-reader');
  const message = status();
  const transfer = status();
  const summary = el('div', 'media-caption', el('h3', '', pin.filename || pin.path),
    el('p', 'sub', compact([pin.product, pin.sku, `修订 ${pin.revision}`, `PDF 共 ${pages} 页`])),
    versionNote(pin.media));
  const header = el('div', 'media-toolbar', summary);
  const downloadable = canReadFile(pin.collection) && pin.links?.original === `/api/v1/files/${pin.asset_id}/original`;
  const download = downloadable && downloadPdf(pin, pages, transfer, signal);
  const heading = panel.querySelector('h2');
  const address = input('page', '', 'number');
  address.min = 1;
  address.max = pages;
  address.value = origin;
  address.required = true;
  address.inputMode = 'numeric';
  address.setAttribute('aria-label', 'PDF 页码');
  let number = origin;
  let active;
  signal.addEventListener('abort', () => active?.abort(), { once: true });
  let current;
  let earlier = [];
  const prev = button('上一页', () => load(number - 1));
  const next = button('下一页', () => load(number + 1));
  const locate = button('回到引用页', () => load(origin, null, [], true), 'text');
  locate.hidden = !cited;
  const go = button('跳转', null, 'quiet');
  const form = el('form', 'pdf-jump', address, el('span', 'sub', `/ ${pages}`), go);
  form.addEventListener('submit', event => {
    event.preventDefault();
    load(address.valueAsNumber);
  });
  const navigation = el('div', 'pdf-navigation', prev, form, next);
  const position = el('strong');
  position.setAttribute('aria-live', 'polite');
  const source = el('span', 'pdf-method');
  const toggle = button('', () => {
    if (!preview || !readable) return;
    visual = !visual;
    const resume = !visual && current?.citation.page === number;
    load(number, resume ? current.offset : null, resume ? earlier : [], !resume && cited && number === origin);
  }, 'outline pdf-switch');
  toggle.hidden = !preview || !readable;
  const details = el('div', 'pdf-position', position, source, toggle, locate);
  const controls = el('div', 'pdf-controls', details, navigation);
  const prior = button('上一段', () => load(number, earlier.at(-1), earlier.slice(0, -1)), 'text');
  const more = button('下一段', () => load(number, current.next_offset, [...earlier, current.offset]), 'text');
  const lines = el('span', 'sub');
  const segment = el('div', 'actions pdf-segment', lines, prior, more);
  const body = el('div', 'reading');
  const note = el('p', 'sub pdf-caution');
  const viewer = pageViewer(panel, signal, delta => load(number + delta));
  note.hidden = segment.hidden = true;
  content.append(header, transfer, controls, message, el('div', 'pdf-tools', note, viewer.tools),
    segment, body, viewer.frame);

  async function pagePart(n, offset, request) {
    const params = new URLSearchParams({ page: n, limit: segmentSize, asset_id: pin.asset_id });
    if (offset != null) params.set('offset', offset);
    const path = `/docs/${idPart(pin.doc_id)}/revisions/${idPart(pin.revision)}/text`;
    const part = await api(path + '?' + params, { signal: request });
    if (!consistent(pin, part, n, pages, offset, current)) throw new Error('正文页码或修订与引用不一致，请重新查询。');
    return part;
  }

  function render(part, locateLine) {
    const c = part.citation;
    const ocr = c.extraction === 'ocr';
    source.textContent = ocr ? 'OCR 识别' : 'PDF 文字层';
    note.textContent = ocr ? '文字由图像识别生成，数值和符号请与 PDF 原页核对。' : '';
    if (!part.text.trim()) note.textContent = '此页没有可提取的文字，请对照 PDF 原页。';
    note.textContent = compact([distributionNotice(c), note.textContent]);
    note.hidden = !note.textContent;
    lines.textContent = `第 ${c.line_start}–${c.line_end} 行`;
    prior.disabled = !earlier.length;
    more.disabled = part.next_offset == null;
    segment.hidden = prior.disabled && more.disabled;
    const rows = part.text.split('\n');
    if (rows.at(-1) === '') rows.pop();
    const fragment = document.createDocumentFragment();
    const context = pdfContext(part);
    for (const [index, line] of rows.entries()) {
      const lineNumber = c.line_start + index;
      if (lineNumber === context?.first) fragment.append(context.node);
      const hit = cited && lineNumber >= pin.line_start && lineNumber <= (pin.line_end || pin.line_start);
      fragment.append(el('div', hit ? 'line marked' : 'line',
        el('span', 'line-number', lineNumber), el('span', '', line)));
    }
    body.replaceChildren(fragment);
    notify(message);
    panel.scrollTop = 0;
    const target = body.querySelector('.marked');
    if (locateLine && target) target.scrollIntoView({ block: 'center' });
    if (locateLine && pin.line_start > c.line_end && part.next_offset != null) {
      notify(message, '引用在本页后面的文字中，请继续阅读下一段。');
    }
  }

  async function load(n, offset = null, history = [], locateLine = false) {
    if (signal.aborted || !panel.open || !integer(n) || n < 1 || n > pages) return;
    active?.abort();
    active = new AbortController();
    const request = active.signal;
    number = n;
    address.value = n;
    position.textContent = `第 ${n} 页`;
    heading.textContent = title();
    if (download && visual && download.previousElementSibling !== heading) heading.after(download);
    if (download && !visual && download.parentNode !== header) header.append(download);
    panel.classList.toggle('pdf-visual', visual);
    toggle.textContent = visual ? '查看文字' : '查看原页';
    viewer.clear(visual);
    body.hidden = visual;
    body.replaceChildren();
    panel.scrollTop = 0;
    segment.hidden = note.hidden = true;
    source.textContent = '';
    prev.disabled = n === 1;
    next.disabled = n === pages;
    try {
      if (visual) {
        const ocr = preview.media.ocr_pages?.includes(n) || (current?.citation.page === n
          && current.citation.extraction === 'ocr');
        note.textContent = [distributionNotice(preview), designNotice(preview),
          ocr ? '本页文字经 OCR 识别，请核对数值和符号。' : '',
          '页图仅供核对，不能替代 PDF 原件或用作加工依据。'].join('');
        note.hidden = false;
        notify(message, '正在核对原件修订和页图…');
        const image = await pageImage(preview, n, request);
        if (request.aborted || !panel.open) return;
        source.textContent = `${image.naturalWidth} × ${image.naturalHeight} px`;
        notify(message);
        viewer.show(image);
        return;
      }
      notify(message, '正在读取指定修订…');
      const back = [...history];
      let part = await pagePart(n, offset, request);
      // A citation may start far down a long page. Follow returned offsets,
      // with a cap on automatic requests and explicit controls after that.
      while (locateLine && pin.line_start > part.citation.line_end && part.next_offset != null && back.length < 4) {
        back.push(part.offset);
        const continuation = await pagePart(n, part.next_offset, request);
        if (continuation.page_end_offset !== part.page_end_offset || continuation.total !== part.total) {
          throw new Error('本页正文范围已变化，请重新查询。');
        }
        part = continuation;
      }
      if (request.aborted || !panel.open) return;
      if (locateLine && (pin.line_start < part.citation.line_start ||
          (pin.line_start > part.citation.line_end && part.next_offset == null))) {
        throw new Error('无法在该页核对引用行，请重新查询。');
      }
      current = part;
      earlier = back;
      render(part, locateLine);
    } catch (error) {
      if (request.aborted || !panel.open) return;
      active.abort();
      body.replaceChildren();
      const restore = document.activeElement === viewer.frame;
      viewer.clear(false);
      segment.hidden = true;
      note.hidden = !visual;
      const reason = visual ? '无法核对本页预览，请重试或下载 PDF 查看。' : error.message;
      const retry = button('重试', () => load(n, offset, history, locateLine));
      notify(message, reason, 'error', retry);
      if (restore) retry.focus();
    }
  }
  load(origin, null, [], cited);
  if (cited && downloadable) {
    // Capability lookup must never block reading or prefetch page images.
    previewFile(pin, signal).then(file => {
      if (!file || signal.aborted || !panel.open) return;
      preview = file;
      toggle.hidden = false;
      const version = versionNote(file.media);
      if (version) summary.append(version);
    }).catch(() => {}); // Older services or changed grants: keep the text reader.
  }
}
