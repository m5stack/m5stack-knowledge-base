import { button, compact, dialog, el, icon, info, input } from './core.js';

// Share the choice across Content and Specs for this document's lifetime. A
// mode change clears both views, including pending requests and retry actions.
const modes = {
  auto: ['自动', '先查本地，按需将问题和获准的公开资料发给外部模型。敏感问题请选择「仅本地」。'],
  local: ['仅本地', '仅在知识库服务内检索，不向外部模型发送查询或资料。'],
  semantic: ['语义', '优先尝试按含义匹配，可能将问题和获准的公开资料发给外部模型。条件不符时使用本地检索。'],
};
let selected = 'auto';
const changes = new EventTarget();
export const retrievalMode = () => selected;

function explain() {
  const { content } = dialog('检索说明');
  content.append(
    el('h3', '', '如何选择检索方式？'),
    el('p', '', el('strong', '', '自动（默认）'), '　先在本地匹配型号、规格和关键词，按需补充语义检索。'),
    el('p', '', el('strong', '', '仅本地'), '　适合敏感问题。只查知识库，不向外部模型发送问题或资料。'),
    el('p', '', el('strong', '', '语义'), '　不确定原文用词时，优先尝试按含义匹配。条件不符或模型不可用时回退到本地检索。'),
    el('p', 'sub', '搜索与规格共用选择。重置筛选会保留选择，重新加载网页后恢复自动模式。'),
    el('h3', '', '哪些内容会发给模型？'),
    el('p', '', '仅当问题可公开且允许发给外部模型时，才选择自动或语义。向量索引只嵌入标题。检索时，嵌入模型可接收问题，JEV 可接收问题和获准的公开原文来判断相关性。实际检索方式见结果上方。'),
    el('h3', '', '找不到 UIFlow2 方法怎么办？'),
    el('p', '', '先核对类名大小写和操作，保留型号、版本与引脚等条件。查参数范围时，用“类名.方法名 的 参数名 取值范围是多少？”提问。'),
    el('p', '', '写明 UIFlow2、一个完整类名和具体操作。本地证据不足时，语义模式可请 JEV 从公开的英文声明中筛选候选方法。部分读取或扫描问题在自动模式下也可能触发这一步。请核对原文中的参数和返回值。'),
    el('h3', '', '标题如何生成？'),
    el('p', '', '文档标题依次取元数据标题、首个一级标题、产品名、主题、SKU 或文件名。章节沿用原文标题，属性取规格表字段名。相同标题去重，缺少标题时不从正文生成。'),
    el('h3', '', '怎样看分数？'),
    el('p', '', '标题覆盖和正文覆盖分别计算命中的查询词占比。规格的属性名计入标题，数值、单位和条件计入正文。展开「检索依据」可核对标题出处和本次使用的排序分数。'),
    el('p', 'sub', '匹配分数衡量与问题的相关程度。确认规格前，请核对原文、版本和适用条件。'));
}

export function retrievalControl(page, reset) {
  const group = el('div', 'mode-options');
  const hint = el('p', 'sub');
  hint.id = page + '-mode-hint';
  group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', '检索方式');
  group.setAttribute('aria-describedby', hint.id);
  const options = Object.entries(modes).map(([value, [label]]) => {
    const control = input('retrieval', '', 'radio');
    control.value = value;
    control.addEventListener('change', () => {
      if (!control.checked || value === selected) return;
      selected = value;
      changes.dispatchEvent(new Event('change'));
    });
    group.append(el('label', '', control, el('span', '', label)));
    return control;
  });
  function update() {
    for (const option of options) option.checked = option.defaultChecked = option.value === selected;
    hint.textContent = modes[selected][1];
  }
  changes.addEventListener('change', () => {
    update();
    reset();
  });
  update();
  return el('div', 'routing', group, hint, button('检索说明', explain, 'text'));
}

const routes = { local: '本地检索', hybrid: '混合检索', fallback: '已回退到本地检索' };
const reasons = {
  docs_center: '检索产品教程的标题、路径和正文',
  product_protocol: '已核对设备、总线和控制协议中的原文',
  component_notes: '在本地查找芯片参考资料，请核对工作模式和原表位置',
  product_page: '已按产品页登记型号、原文标题和规格行查找',
  source_evidence: '已在本地按型号、接口或器件关联可核对的原文',
  pdf_pages: '按原件和物理页码检索 PDF',
  internal_docs: '检索内部文档的标题、路径和正文',
  handbook: '在本地检索嵌软规范与测试标准',
  product_languages: '按产品名、语言与原文关键词检索产品页',
  requested: '已选择仅本地', disabled: '服务未启用模型', scope: '按当前检索方式和范围在本地查找',
  clarification: '需要先核对型号或条件', multiple_products: '涉及多个型号，需分别核对',
  input_policy: '输入不符合模型使用条件', structured: '保留本地结构化匹配结果',
  identifier: '优先匹配标识符', keyword: '使用关键词匹配', titles_only: '仅使用标题向量辅助匹配',
  incomplete_comparison: '缺少完整的对比证据', local_passages: '模型支持不足，保留本地原文供核对',
  insufficient_support: '原文支持不足，无法确认结论', supported_passages: '已筛选候选原文，仍需核对',
  method_candidate: 'JEV 从这个类的英文 API 说明中选出一个候选方法，请核对用途和参数',
  no_candidates: '没有适用的候选原文', warming: '标题向量尚未就绪', timeout: '模型请求超时',
  unconfirmed_product: '未能根据特征确认型号，请补充产品名或 SKU',
  invalid_response: '模型响应无效', provider: '模型服务不可用', cooldown: '模型服务暂时停用',
  busy: '模型服务繁忙', credential: '模型服务配置不可用', budget: '已达模型请求限额',
  cache: '向量索引暂不可用', catalog_changed: '资料目录已变化，请重新查询',
  meter: '模型用量记录暂不可用', input_limit: '输入超过模型限制', invalid_title: '无法校验标题索引',
};
const origins = {
  metadata: '元数据标题', h1: '首个一级标题', product: '产品名', subject: '主题',
  sku: 'SKU', filename: '文件名', fallback: '缺少标题，使用占位文字',
};
const lookup = (labels, key) => typeof key === 'string' && Object.hasOwn(labels, key) ? labels[key] : '';
const text = value => typeof value === 'string' ? value.trim() : '';
const line = value => Number.isSafeInteger(value) && value > 0 ? '第 ' + value + ' 行' : '';
const decimal = (value, min = 0, max = Infinity) => Number.isFinite(value) && value >= min && value <= max
  ? String(value) : '';
const percent = value => Number.isFinite(value) && value >= 0 && value <= 1
  ? Math.round(value * 1000) / 10 + '%' : '';

// Only local labels are shown for status and failure reasons. A failed or
// unused score does not prove that the provider received no request.
export function retrievalReport(meta, requested = 'auto') {
  const route = lookup(routes, meta?.route);
  if (!route) {
    if (meta == null && requested === 'auto') return [];
    return [el('span', '', '服务未提供可识别的检索方式。')];
  }
  const report = el('strong', meta.route === 'fallback' ? 'fallback' : '', route);
  const note = meta.forced_local === 'lookup_prefix' ? '已去掉知识库查询引导语，仅在本地检索'
    : lookup(reasons, meta.reason) || '服务未提供详细说明';
  const details = [];
  if (typeof meta.embedding === 'boolean') details.push(meta.embedding ? '已计算查询向量' : '未采用向量');
  if (typeof meta.judge === 'boolean') details.push(meta.judge ? '已使用 JEV' : '未采用 JEV');
  if (Number.isSafeInteger(meta.identity_candidates) && meta.identity_candidates >= 0) {
    details.push('型号候选 ' + meta.identity_candidates + ' 条');
  }
  const identitySupport = percent(meta.identity_support);
  if (identitySupport) details.push('型号支持度 ' + identitySupport);
  const support = percent(meta.support);
  if (support) details.push('整体证据支持度 ' + support);
  return [report, el('span', '', note), el('span', 'route-signals', ...details.map(s => el('span', '', s)))];
}

export function scoreDetails(item) {
  const s = item.scores || {};
  const source = item.title_source || {};
  const citation = item.citation || {};
  const title = percent(s.title), content = percent(s.content);
  const location = [
    ['文档标题', text(source.document)],
    ['标题来源', compact([lookup(origins, source.source), line(source.document_line)])],
    ['章节', compact([text(source.section), line(source.section_line)])],
    ['属性', text(source.field) || text(item.field_title)],
    ['表头', compact([line(citation.header_line), text(item.table_header)])],
  ].filter(([, value]) => value);
  const scores = [
    ['标题 BM25', decimal(s.bm25_title)], ['正文 BM25', decimal(s.bm25_content)],
    ['命中标题', text(item.matched_title)], ['标题余弦相似度', decimal(s.title_cosine, -1, 1)],
    ['融合排序 RRF', decimal(s.rrf)], ['JEV 相关度', percent(s.jev)],
  ].filter(([, value]) => value);
  if (!title && !content && !scores.length && !source.document && !item.table_header) return;
  const summary = el('summary', '',
    title && el('span', '', '标题覆盖 ', el('strong', '', title)),
    content && el('span', '', '正文覆盖 ', el('strong', '', content)),
    el('span', 'explain-score', '检索依据', icon('right')));
  const help = [];
  if (title || content) help.push('覆盖率按去重后的查询词计算，分别统计标题和正文中的命中比例。');
  if (decimal(s.bm25_title) || decimal(s.bm25_content)) help.push('BM25 衡量关键词匹配程度。');
  if (decimal(s.rrf)) help.push('RRF 综合多种检索结果的排名。');
  if (percent(s.jev)) help.push('JEV 相关度只衡量与问题的关联，不能当作事实准确率。');
  const origin = info(location);
  origin.classList.add('score-origin');
  return el('details', 'score-details', summary,
    el('div', 'score-panel',
      location.length > 0 && origin, scores.length > 0 && info(scores),
      help.length > 0 && el('p', 'sub', help.join(''))));
}
