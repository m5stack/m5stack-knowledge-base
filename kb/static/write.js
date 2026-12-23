import { api, button, canReadFile, collectionName, copy, dialog, el, field, heading, idPart,
  info, input, uploadKinds, notify, person, run, select, setBusy, status } from './core.js';
import { canEdit, writable } from './access.js';
import { getBytes, openAsset, parseStates } from './original.js';

const displayStatus = value => Object.hasOwn(parseStates, value) ? parseStates[value] : value;

export function receipts(navigate) {
  const id = input('job_id', '输入任务标识');
  id.required = true;
  const refresh = button('查询回执', null, 'outline', 'refresh');
  const message = status();
  const details = el('div');
  const recent = el('div', 'actions');
  const form = el('form', 'actions', field('任务标识', id, 'grow'), refresh);
  const output = el('section', 'pad', form, message, details, recent);
  const entries = [];
  let timer;
  let current;
  function render(job) {
    current = job;
    details.replaceChildren(info([
      ['状态', displayStatus(job.status)], ['内部修订', job.revision],
      ['正文', displayStatus(job.parse_status)], ['文档标识', job.doc_id],
      ['原件标识', job.asset_id], ['任务标识', job.job_id], ['错误', job.error],
    ]));
    if (job.asset_id && job.collection && canReadFile(job.collection)) {
      details.append(button('查看原件', () => openAsset(job.asset_id, navigate), 'outline', 'file'));
    }
  }
  let controller;
  let sequence = 0;
  function cancel() {
    clearTimeout(timer);
    controller?.abort();
    sequence++;
    setBusy(refresh, false);
  }
  async function lookup(value, times = 0) {
    cancel();
    const request = sequence;
    controller = new AbortController();
    if (current?.job_id !== value) details.replaceChildren();
    setBusy(refresh, true);
    notify(message, '正在读取回执…');
    try {
      const job = await api('/jobs/' + idPart(value), { signal: controller.signal });
      if (request !== sequence || id.value.trim() !== value) return;
      if (job.job_id !== value) throw new Error('回执标识不一致，请核对任务。');
      render({ ...job, collection: current?.job_id === value ? current.collection || job.collection : job.collection });
      notify(message);
      if (times && ['pending', 'queued', 'running', 'processing'].includes(job.parse_status || job.status)) {
        timer = setTimeout(() => {
          if (request === sequence && id.value.trim() === value && output.getClientRects().length && !document.hidden) lookup(value, times - 1);
        }, 1600);
      }
    } catch (error) {
      if (request === sequence && error.name !== 'AbortError') notify(message, error.message, 'error');
    } finally {
      if (request === sequence) setBusy(refresh, false);
    }
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    lookup(id.value.trim());
  });
  id.addEventListener('input', () => {
    cancel();
    details.replaceChildren();
    notify(message);
  });
  function show(job) {
    cancel();
    id.value = job.job_id || '';
    render(job);
    if (job.job_id) {
      if (!entries.includes(job.job_id)) entries.unshift(job.job_id);
      recent.replaceChildren(el('span', 'sub', '本次会话'), ...entries.slice(0, 6).map(value => {
        const prior = button(value.slice(0, 10) + '…', () => { id.value = value; lookup(value); }, 'text');
        prior.title = value;
        return prior;
      }));
      lookup(job.job_id, 12);
    } else notify(message);
  }
  return { root: output, show };
}

function writeForm(edit, onSuccess) {
  const allowed = writable();
  const collection = select('collection', allowed.map(id => [id, collectionName(id)]));
  const key = input('doc_key', edit ? '例如 team-progress' : '留空自动分配');
  const path = input('path', edit ? '新建时可指定 .md 相对路径' : '默认使用原文件名');
  const expected = input('expected_revision', '新建留空，更新必填', 'number');
  expected.min = 1;
  const kind = select('kind', Object.entries(uploadKinds));
  kind.value = 'document';
  const author = input('author_id');
  const date = input('report_date', '', 'date');
  const daily = el('div', 'form-grid', field('作者 ID', author), field('日报日期', date));
  const file = input('file', '', 'file');
  file.required = !edit;
  const text = el('textarea');
  text.placeholder = '使用 Markdown 写入内容';
  text.rows = 12;
  text.required = edit;
  key.required = edit;
  const hint = el('p', 'sub');
  const fields = el('fieldset', 'form-fields',
    el('div', 'form-grid', field('目标集合', collection), field('文档键', key),
      edit ? field('基准修订号', expected) : field('资料类型', kind), field('相对路径', path)),
    hint, !edit && el('p', 'sub', '普通图片请选择「文档」。图片类型仅用于已核验来源和媒体信息的连接器。'),
    daily, edit ? field('文档内容', text) : field('选择文件', file));
  const extra = el('div', 'form-grid');
  const metadata = {};
  for (const [name, label] of Object.entries({
    product: '产品型号', sku: 'SKU', hardware_version: '硬件版本', version: '资料版本',
    subject: '适用对象', role: '用途', locale: '语言', family: '资料族',
  })) {
    metadata[name] = input(name);
    extra.append(field(label, metadata[name]));
  }
  const more = el('details', 'extra', el('summary', '', '补充资料信息'), extra);
  fields.append(more);
  const action = button(edit ? '保存修订' : '上传原件', null, 'primary', edit ? 'edit' : 'upload');
  const message = status();
  const clear = button('清空', () => confirmDiscard(reset), 'quiet');
  const form = el('form', 'pad entry', fields, message, el('div', 'actions', action, clear));
  let dirty = false;
  let originalText = '';
  let bound = false;
  const isDaily = () => collection.value === 'daily-reports';
  const dailyKey = () => {
    if (!isDaily() || bound) return;
    const next = author.value.trim() && date.value ? `report:${author.value.trim()}:${date.value}` : '';
    if (next !== key.value) expected.value = '';
    key.value = next;
  };
  function syncFields() {
    const id = collection.value;
    const docs = person.write_docs.filter(d => d.collection === id).map(d => d.doc_key);
    const prefixes = person.write_prefixes.filter(d => d.collection === id).map(d => d.prefix);
    const full = person.write_collections.includes(id);
    const single = !full && docs.length === 1 && !prefixes.length;
    collection.disabled = expected.readOnly = bound;
    author.required = date.required = isDaily();
    author.readOnly = date.readOnly = isDaily() && (bound || single);
    daily.hidden = !isDaily();
    key.readOnly = bound || isDaily() || single;
    if (!bound && single && !isDaily()) key.value = docs[0];
    if (!bound && isDaily()) {
      const match = single && docs[0].match(/^report:(.+):(\d{4}-\d{2}-\d{2})$/);
      if (match) [, author.value, date.value] = match;
      dailyKey();
    }
    hint.textContent = bound ? '保存时会核对此文档的基准修订号。清空后可切换文档。'
      : full ? (edit ? '适用于 Markdown 和文本文件。更新时请提交读取到的修订号。' : '仅新增文件。指定相对路径时，末尾必须保留原文件名。')
      : [docs.length && '获准文档　' + docs.join('、'), prefixes.length && '获准目录　' + prefixes.join('、')].filter(Boolean).join(' · ');
  }
  function reset() {
    form.reset();
    originalText = '';
    bound = false;
    more.open = false;
    kind.value = 'document';
    dirty = false;
    notify(message);
    syncFields();
  }
  function confirmDiscard(next) {
    if (fields.disabled) return;
    if (!dirty) return next();
    const { panel, content } = dialog('放弃未保存的内容？');
    content.append(el('p', '', '当前表单已修改，继续操作会清除草稿。'),
      el('div', 'actions', button('保留草稿', () => panel.close()),
        button('放弃草稿', () => { panel.close(); next(); }, 'danger')));
  }
  function loadDocument(asset) {
    if (!canEdit(asset)) return;
    confirmDiscard(async () => {
      fields.disabled = true;
      setBusy(action, true);
      notify(message, '正在核对当前修订…');
      try {
        const data = await getBytes(asset);
        const body = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(data);
        reset();
        originalText = body;
        bound = true;
        collection.value = asset.collection;
        key.value = asset.doc_key;
        path.value = asset.path || '';
        expected.value = asset.revision;
        author.value = asset.author_id || '';
        date.value = asset.report_date || '';
        syncFields();
        text.value = body;
        fields.disabled = false;
        text.focus();
      } catch (error) {
        notify(message, error.message, 'error');
      } finally {
        fields.disabled = false;
        setBusy(action, false);
      }
    });
  }
  form.addEventListener('input', () => { dirty = true; });
  collection.addEventListener('change', () => {
    key.value = path.value = expected.value = author.value = date.value = '';
    syncFields();
  });
  author.addEventListener('input', dailyKey);
  date.addEventListener('input', dailyKey);
  key.addEventListener('input', () => { expected.value = ''; });
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(action, message, edit ? '正在保存…' : '正在上传…', async () => {
      const id = collection.value;
      const docKey = key.value.trim();
      const values = {};
      for (const [name, control] of Object.entries(metadata)) {
        if (control.value.trim()) values[name] = control.value.trim();
      }
      if (path.value.trim()) values.path = path.value.trim();
      if (isDaily()) Object.assign(values, { author_id: author.value.trim(), report_date: date.value });
      const base = '/collections/' + idPart(id);
      fields.disabled = true;
      try {
        let result;
        if (edit) {
          if (!docKey || /[\\/]/.test(docKey)) throw new Error('请输入不含路径分隔符的文档键。');
          const body = { metadata: values, markdown: text.value };
          if (originalText && text.value === originalText.replace(/\r\n?/g, '\n')) body.markdown = originalText;
          else if (originalText.includes('\r\n')) body.markdown = text.value.replace(/\n/g, '\r\n');
          const headers = expected.value ? { 'If-Match': `"${expected.value}"` } : {};
          result = await api(base + '/docs/' + idPart(docKey), { method: 'PUT', headers, body });
          bound = true;
          key.value = docKey;
          expected.value = result.revision;
          syncFields();
          originalText = body.markdown;
          dirty = false;
        } else {
          const body = new FormData();
          if (values.path && values.path.split('/').at(-1) !== file.files[0].name) {
            throw new Error('相对路径末尾的文件名必须与所选文件一致。');
          }
          if (docKey) values.doc_key = docKey;
          if (kind.value) values.kind = kind.value;
          body.append('metadata', JSON.stringify(values));
          body.append('file', file.files[0]);
          result = await api(base + '/files', { method: 'POST', body });
          reset();
        }
        notify(message, result.status === 'unchanged' ? '内容未变，保留原修订。' : `已登记修订 ${result.revision}。`, 'success',
          button('查看回执', () => onSuccess({ ...result, collection: id }), 'text'));
        onSuccess({ ...result, collection: id });
      } catch (error) {
        if (edit && error.status === 409) {
          notify(message, '修订冲突，草稿已保留。请重新读取当前文件，核对并合并修改。', 'error',
            button('复制草稿', () => copy(text.value, message), 'text'));
        } else throw error;
      } finally {
        fields.disabled = false;
      }
    });
  });
  syncFields();
  return { root: form, loadDocument };
}

export function workspace(navigate) {
  const jobs = receipts(navigate);
  const tabs = el('div', 'subnav');
  const section = el('div', 'panel', tabs);
  function onSuccess(receipt) {
    jobs.show(receipt);
    selectTab('jobs');
  }
  const pages = { upload: writeForm(false, onSuccess), edit: writeForm(true, onSuccess), jobs };
  for (const [id, label] of Object.entries({ upload: '上传原件', edit: '写入文档', jobs: '任务回执' })) {
    pages[id].button = button(label, () => selectTab(id), 'section-button');
    tabs.append(pages[id].button);
    section.append(pages[id].root);
  }
  function selectTab(id) {
    for (const [key, page] of Object.entries(pages)) {
      page.root.hidden = key !== id;
      if (key === id) page.button.setAttribute('aria-current', 'page');
      else page.button.removeAttribute('aria-current');
    }
  }
  selectTab('upload');
  function show(options) {
    if (options?.asset) {
      selectTab('edit');
      pages.edit.loadDocument(options.asset);
    } else if (options?.tab) selectTab(options.tab);
  }
  return { root: el('section', '', heading('协作', '按授权集合提交资料，按修订号更新文档。'), section), show };
}
