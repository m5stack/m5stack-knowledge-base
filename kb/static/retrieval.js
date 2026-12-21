import { collectionName, el, info } from './core.js';

const number = value => Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString('zh-CN') : '—';

function indexState(data) {
  const { state, titles, embedding } = data;
  if (state === 'disabled' || data.enabled === false) return ['未启用', '查询仍可使用本地索引。'];
  if (state === 'degraded') return ['已降级', '部分模型服务不可用，请查看用量和失败记录。'];
  if (state === 'warming' || (embedding?.enabled &&
    (titles?.pending > 0 || titles?.embedded < titles?.unique))) {
    return ['索引不完整', '部分标题仍待处理，可使用本地检索。'];
  }
  if (state === 'ready') return ['已就绪', '已启用的检索组件可用。'];
  return ['无法确认', '服务暂未提供检索状态。'];
}

function model(configuration) {
  if (!configuration?.enabled) return '未启用';
  const name = configuration.model || '已启用';
  return configuration.dimensions ? name + ' · ' + number(configuration.dimensions) + ' 维' : name;
}

// The report is intentionally read-only. Render only the fields needed by operators.
export function retrievalOverview(report) {
  const data = report ?? {};
  const titles = data.titles ?? {}, usage = data.usage ?? {}, collections = data.collections ?? [];
  const [state, note] = indexState(data);
  const counts = el('dl', 'metrics');
  for (const [label, value] of [
    ['文档标题', titles.documents], ['章节标题', titles.sections],
    ['属性标题', titles.fields], ['去重后标题', titles.unique],
  ]) counts.append(el('div', '', el('dt', 'sub', label), el('dd', '', number(value))));
  const content = el('div', 'pad retrieval-summary',
    el('div', 'actions', el('h2', '', '检索与模型'), el('strong', 'model-state', state), el('p', 'sub', note)),
    counts);
  if (data.embedding?.enabled && titles.unique > 0 && Number.isSafeInteger(titles.embedded)) {
    const progress = el('progress');
    progress.max = titles.unique;
    progress.value = titles.embedded;
    progress.setAttribute('aria-label', '已嵌入的标题');
    content.append(progress);
  }
  const coverage = el('section', '', el('h3', '', '标题向量'), info([
    ['索引进度', number(titles.embedded) + ' 条已嵌入 · ' + number(titles.pending) + ' 条待处理'],
    ['向量模型', model(data.embedding)], ['判断模型', model(data.judge)],
    ['获准集合', collections.map(collectionName).join('、') || '—'],
  ]), el('p', 'sub', '向量索引只嵌入标题，检索时另行编码查询文本。正文用于本地检索，JEV 仅核对获准的候选证据。'));
  const traffic = el('section', '',
    el('div', 'actions', el('h3', '', '模型用量'), el('span', 'sub', (usage.day || '今日') + ' · UTC')),
    info([
      ['请求数', number(usage.requests)], ['每日上限', number(usage.daily_limit)],
      ['失败请求', number(usage.failed)], ['输入 Token', number(usage.input_tokens)],
      ['输出 Token', number(usage.output_tokens)],
    ]));
  const operations = [];
  for (const [key, label] of [['titles', '标题嵌入'], ['query', '查询向量'],
    ['identify', '型号判断'], ['judge', 'JEV 判断']]) {
    const entry = usage.operations?.[key];
    if (entry) operations.push(label + ' ' + number(entry.requests) + ' 次');
  }
  if (operations.length) traffic.append(el('p', 'sub', operations.join(' · ')));
  content.append(el('div', 'breakdown', coverage, traffic));
  content.append(el('details', 'extra',
    el('summary', '', '标题如何生成？'),
    el('p', '', '文档标题优先使用元数据中的标题，缺失时依次查找首个一级标题、产品名、主题、SKU 和不含扩展名的文件名。'),
    el('p', '', '章节标题来自文档各级标题，属性标题取自规格表中的属性名。数值、条件和正文不加入向量。'),
    el('p', 'sub', '同名标题去重后再嵌入。找不到任何标题时显示「未命名文档」，此占位文字不进入向量索引。')));
  return content;
}
