import { api, button, canReadFile, canReadText, compact, dialog, el, idPart, input,
  notify, run, setBusy, status } from './core.js';
import { distributionNotice, pageCitation, productPdf, versionNote } from './media.js';
import { getBytes, pinnedFile, requestDownload } from './transfer.js';

const segmentSize = 8000;
const integer = n => Number.isSafeInteger(n) && n >= 0;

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

export function readPdf(pin) {
  if (!canReadText(pin.collection)) return;
  const cited = pageCitation(pin);
  if (!cited && (!productPdf(pin) || !['text', 'mixed', 'ocr'].includes(pin.media.method))) return;
  const pages = cited ? pin.pages : pin.media.pages;
  const origin = cited ? pin.page : 1;
  const { panel, content, signal } = dialog('阅读正文', 'reader pdf-reader');
  const message = status();
  const summary = el('div', 'media-caption', el('h3', '', pin.filename || pin.path),
    el('p', 'sub', compact([pin.product, pin.sku, `修订 ${pin.revision}`, `PDF 共 ${pages} 页`])),
    versionNote(pin.media));
  const header = el('div', 'media-toolbar', summary);
  if (canReadFile(pin.collection) && pin.links?.original === `/api/v1/files/${pin.asset_id}/original`) {
    header.append(downloadPdf(pin, pages, message, signal));
  }
  const address = input('page', '', 'number');
  address.min = 1;
  address.max = pages;
  address.value = origin;
  address.required = true;
  address.inputMode = 'numeric';
  address.setAttribute('aria-label', 'PDF 页码');
  let number = origin;
  let pending = false;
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
  const details = el('div', 'pdf-position', position, source, locate);
  const controls = el('div', 'pdf-controls', details, navigation);
  const prior = button('上一段', () => load(number, earlier.at(-1), earlier.slice(0, -1)), 'text');
  const more = button('下一段', () => load(number, current.next_offset, [...earlier, current.offset]), 'text');
  const lines = el('span', 'sub');
  const segment = el('div', 'actions pdf-segment', lines, prior, more);
  const body = el('div', 'reading');
  const note = el('p', 'sub pdf-caution');
  note.hidden = segment.hidden = true;
  content.append(header, controls, message, note, segment, body);

  async function pagePart(n, offset) {
    const params = new URLSearchParams({ page: n, limit: segmentSize, asset_id: pin.asset_id });
    if (offset != null) params.set('offset', offset);
    const path = `/docs/${idPart(pin.doc_id)}/revisions/${idPart(pin.revision)}/text`;
    const part = await api(path + '?' + params, { signal });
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
    for (const [index, line] of rows.entries()) {
      const lineNumber = c.line_start + index;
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
    if (pending || signal.aborted || !integer(n) || n < 1 || n > pages) return;
    pending = true;
    number = n;
    address.value = n;
    address.readOnly = true;
    position.textContent = `第 ${n} 页`;
    body.replaceChildren();
    panel.scrollTop = 0;
    segment.hidden = note.hidden = true;
    source.textContent = '';
    prev.disabled = n === 1;
    next.disabled = n === pages;
    const buttons = [prev, go, next, prior, more, locate];
    for (const btn of buttons) setBusy(btn, true);
    notify(message, '正在读取指定修订…');
    try {
      const back = [...history];
      let part = await pagePart(n, offset);
      // A citation may start far down a long page. Follow returned offsets,
      // with a cap on automatic requests and explicit controls after that.
      while (locateLine && pin.line_start > part.citation.line_end && part.next_offset != null && back.length < 4) {
        back.push(part.offset);
        const continuation = await pagePart(n, part.next_offset);
        if (continuation.page_end_offset !== part.page_end_offset || continuation.total !== part.total) {
          throw new Error('本页正文范围已变化，请重新查询。');
        }
        part = continuation;
      }
      if (signal.aborted || !panel.open) return;
      if (locateLine && (pin.line_start < part.citation.line_start ||
          (pin.line_start > part.citation.line_end && part.next_offset == null))) {
        throw new Error('无法在该页核对引用行，请重新查询。');
      }
      current = part;
      earlier = back;
      render(part, locateLine);
    } catch (error) {
      if (signal.aborted || !panel.open) return;
      body.replaceChildren();
      segment.hidden = note.hidden = true;
      notify(message, error.message, 'error', button('重试', () => load(n, offset, history, locateLine)));
    } finally {
      pending = false;
      address.readOnly = false;
      for (const btn of buttons) setBusy(btn, false);
    }
  }
  load(origin, null, [], cited);
}
