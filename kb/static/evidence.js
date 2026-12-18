import { api, button, canReadFile, canReadText, collectionName, compact, dialog, el, field,
  heading, icon, idPart, info, input, notify, setBusy, status } from './core.js';

function position(citation) {
  const c = citation;
  const lines = c.line_start ? `第 ${c.line_start}${c.line_end && c.line_end !== c.line_start ? '–' + c.line_end : ''} 行` : '';
  return compact([c.page && `第 ${c.page} 页`, lines, c.column && `列 ${c.column}`, c.header_line && `表头第 ${c.header_line} 行`]);
}

export function evidence(result, openAsset) {
  const c = result.citation || {};
  const title = result.type === 'fact'
    ? compact([result.product, result.attribute || result.key])
    : compact([result.product, result.heading || result.title || result.section || c.filename || collectionName(c.collection)]);
  const body = el('article', 'evidence', el('h3', '', title || '原文证据'));
  if (result.value != null) body.append(el('p', 'fact-value', result.value));
  if (result.condition) body.append(el('p', 'sub', '适用条件　' + result.condition));
  if (result.snippet && result.type !== 'fact') body.append(el('blockquote', '', result.snippet));
  if (c.doc_id) {
    const actions = el('div', 'actions');
    if (canReadText(c.collection)) actions.append(button('读正文', () => readText(c), 'text', 'book'));
    if (c.links?.original && canReadFile(c.collection)) {
      actions.append(button('查看原件', () => openAsset(c.asset_id), 'text', 'file'));
    }
    const summary = compact([collectionName(c.collection), c.path || c.filename || c.doc_id,
      c.revision && `修订 ${c.revision}`, position(c)]);
    const details = el('details', 'citation', el('summary', '', summary), info([
      ['文档标识', c.doc_id], ['原件标识', c.asset_id], ['SHA-256', c.sha256],
      ['规格原文', result.type === 'fact' ? result.snippet : null],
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

export function readText(citation) {
  const { panel, content, signal } = dialog('阅读正文', 'reader');
  const message = status();
  const text = el('div', 'reading');
  const range = el('span', 'sub');
  const prev = button('上一页', () => load(history.at(-1), 'prev'));
  const next = button('下一页', () => load(current.next_offset));
  const jump = button('定位引用行', () => load(0, 'locate'), 'text');
  const controls = el('div', 'actions page-controls', range, prev, next, jump);
  const history = [];
  let current;
  let pending = false;
  controls.hidden = true;
  jump.hidden = !citation.line_start;
  content.append(el('p', 'sub', compact([citation.filename || citation.doc_id, `修订 ${citation.revision}`, position(citation)])),
    controls, message, text);

  async function load(offset, direction) {
    if (pending || offset == null) return;
    pending = true;
    for (const btn of [next, prev, jump]) setBusy(btn, true);
    notify(message, '正在读取指定修订…');
    const ref = citation.line_start;
    const visited = [];
    try {
      // A long document stays paged. Stop bounded jumps instead of fetching the entire source.
      const path = `/docs/${idPart(citation.doc_id)}/revisions/${idPart(citation.revision)}/text`;
      let page;
      for (;;) {
        page = await api(path + `?offset=${offset}&limit=4000`, { signal });
        if (direction !== 'locate' || page.citation?.line_end >= ref || page.next_offset == null || visited.length >= 10) break;
        visited.push(offset);
        offset = page.next_offset;
      }
      if (direction === 'prev') history.pop();
      else if (direction === 'locate') history.splice(0, history.length, ...visited);
      else if (current) history.push(current.offset);
      current = page;
      prev.disabled = history.length === 0;
      next.disabled = page.next_offset == null;
      controls.hidden = false;
      range.textContent = compact([position(page.citation || {}), `共 ${page.total} 字符`]);
      text.replaceChildren();
      const start = page.citation?.line_start;
      for (const [index, line] of page.text.split('\n').entries()) {
        const number = start != null ? start + index : null;
        const hit = ref && number >= ref && number <= (citation.line_end || ref);
        text.append(el('div', hit ? 'line marked' : 'line', el('span', 'line-number', number), el('span', '', line)));
      }
      const target = text.querySelector('.marked');
      const seek = direction === 'locate' && !target && page.next_offset != null;
      notify(message, seek ? '引用行在更后面的页面，可继续定位。' : '', '',
        button('继续定位', () => load(page.next_offset, 'locate'), 'text'));
      if (target) target.scrollIntoView({ block: 'center' });
      else panel.scrollTop = 0;
    } catch (error) {
      if (signal.aborted) return;
      notify(message, error.message, 'error', button('重试', () => load(offset, direction)));
    } finally {
      pending = false;
      for (const btn of [next, prev, jump]) setBusy(btn, false);
    }
  }
  load(0, citation.line_start ? 'locate' : 'start');
}
