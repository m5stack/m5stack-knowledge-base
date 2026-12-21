import { api, button, bytes, canReadFile, canReadText, collectionName, compact, copy, dateTime,
  dialog, el, icon, idPart, info, kindName, notify, run, sha256, status } from './core.js';
import { canEdit } from './access.js';
import { readText } from './evidence.js';
import { catalogNotice, centerLabel, copyNotice, isCatalog, isCopy, onlinePage } from './center.js';

export const availability = {
  available: '可下载', reference_only: '尚未归档', unavailable: '暂不可用',
};
const roles = {
  mainboard: '主板', accessory: '配件', base: '底座', example: '示例',
  pcb: 'PCB 工程', mechanical: '结构设计', template: '模板', footprint: '封装', firmware: '固件', guide: '使用指南',
  library: '库文件', license: '许可证', generated_attribution: '署名说明（生成）', component: '元器件', rule: '规则',
  api_reference: 'API 参考', manifest: '发布清单', rebuild: '重建说明',
  service: '服务', tutorial: '教程', reference: '参考资料',
};
export const parseStates = {
  pending: '待解析', queued: '排队中', running: '正在解析', processing: '正在解析',
  indexed: '已索引', ready: '已就绪', skipped: '已跳过', failed: '解析失败', unsupported: '不支持解析',
  complete: '已完成', completed: '已完成', unchanged: '没有变化', published: '已发布', stale: '已过期', superseded: '已被替代',
};
export function iconFor(asset) {
  if (asset.kind === 'source_code') return 'code';
  if (asset.kind === 'datasheet' || asset.collection === 'docs-center') return 'book';
  if (['design_source', 'firmware', 'schematic_pdf'].includes(asset.kind)) return 'chip';
  return 'file';
}
export const roleName = role => Object.hasOwn(roles, role) ? roles[role] : role;
export const canDownload = asset => canReadFile(asset.collection) && asset.availability === 'available'
  && asset.links?.original === `/api/v1/files/${asset.asset_id}/original`;

export function stateLabel(asset) {
  const state = asset.availability;
  if (isCopy(asset) && state === 'available') {
    return Object.assign(el('span', 'state reference', '脱敏副本'), {
      title: '疑似密钥已替换，大小与 SHA-256 均以副本为准。',
    });
  }
  const style = state === 'available' ? 'ok' : state === 'reference_only' ? 'reference' : 'problem';
  return el('span', 'state ' + style, icon(style === 'ok' ? 'check' : style === 'reference' ? 'link' : 'alert'),
    availability[state] || '无法取得');
}
const downloadPath = asset => `/files/${idPart(asset.asset_id)}/original`;
const previewLimit = 1024 * 1024;
const stlMiB = 8; // At most 167,770 complete binary facets before allocation.
const displayLimit = 64 * 1024;
const plainText = /^(?:license|readme|makefile)$|\.(?:md|mdx|txt|csv|rst|json|yaml|yml|c|cc|cpp|cxx|h|hpp|py|js|ts|rs|ino|go|java|sh|xml|dxf|kicad_pcb|kicad_sch|kicad_mod)$/i;
const textOriginal = asset => canDownload(asset) && plainText.test(asset.filename)
  && Number.isSafeInteger(asset.size_bytes) && asset.size_bytes >= 0;

export async function getBytes(asset, signal) {
  const data = await api(downloadPath(asset), { signal, binary: true });
  const name = isCopy(asset) ? '副本' : '原件';
  if (asset.size_bytes != null && data.byteLength !== asset.size_bytes) throw new Error(name + '长度不符，已停止取件。');
  if (asset.sha256 && globalThis.crypto?.subtle) {
    if (await sha256(data) !== asset.sha256.toLowerCase()) throw new Error(name + '摘要不符，已停止取件。');
  }
  return data;
}

function preview(asset) {
  if (!textOriginal(asset) || asset.size_bytes > previewLimit) return;
  const { content, signal } = dialog(isCopy(asset) ? '预览副本' : '预览原件', 'reader');
  const message = status();
  const body = el('pre', 'reading preview');
  if (isCopy(asset)) content.append(copyNotice());
  content.append(el('p', 'sub', compact([asset.filename, `修订 ${asset.revision}`, bytes(asset.size_bytes)])), message, body);
  async function load() {
    notify(message, isCopy(asset) ? '正在核对副本…' : '正在核对原件…');
    try {
      // File permission is checked by the server on every explicit preview.
      // Do not invoke the derived text API or render HTML, Markdown or embeds.
      const data = await getBytes(asset, signal);
      if (signal.aborted) return;
      const truncated = data.byteLength > displayLimit;
      const decoder = new TextDecoder('utf-8', { fatal: true });
      body.textContent = decoder.decode(new Uint8Array(data).subarray(0, displayLimit), { stream: truncated });
      if (truncated) notify(message, '仅显示前 64 KiB 的完整字符。可返回详情下载文件。', 'warn');
      else notify(message, data.byteLength ? '' : '这是空文本文件。');
    } catch (error) {
      if (!signal.aborted) notify(message, error.message, 'error', button('重试', load));
    }
  }
  load();
}

function structureNotice(asset) {
  if (!canDownload(asset)) return '当前无法取得原件，不能预览结构。';
  if (asset.size_bytes > stlMiB * 1024 * 1024) return `超过 ${stlMiB} MiB 的结构文件请下载后查看。`;
  if (!Number.isSafeInteger(asset.size_bytes) || asset.size_bytes < 134) {
    return '文件过短或大小未知，无法预览二进制 STL。可下载原件后查看。';
  }
  if (typeof asset.sha256 !== 'string' || !/^[a-f0-9]{64}$/i.test(asset.sha256) || !globalThis.crypto?.subtle) {
    return '无法校验 SHA-256，结构预览不可用。';
  }
  return '';
}

async function previewStructure(asset) {
  if (structureNotice(asset)) return;
  const { content, panel, signal } = dialog('预览结构', 'structure');
  const message = status();
  const summary = el('p', 'sub', compact([`修订 ${asset.revision}`, bytes(asset.size_bytes)]));
  content.append(el('div', 'structure-header', el('h3', '', asset.filename), summary), message);
  notify(message, '正在核对原件长度和 SHA-256…');
  try {
    const data = await getBytes(asset, signal);
    if (signal.aborted || !panel.open) return;
    const { showStructure } = await import('./stl.js');
    if (signal.aborted || !panel.open) return;
    const count = showStructure(content, data, signal, reason => {
      notify(message, reason, 'warn', button('返回详情', () => panel.close()));
    });
    summary.textContent = `修订 ${asset.revision} · ${count.toLocaleString('zh-CN')} 个三角面`;
    notify(message);
  } catch (error) {
    if (signal.aborted) return;
    const reason = error instanceof TypeError ? '无法加载结构预览。可返回详情下载原件。' : error.message;
    notify(message, reason, 'error', button('返回详情', () => panel.close()));
  }
}

export function requestDownload(asset, data) {
  const link = el('a');
  // Uploaded content is always an attachment, never HTML in the application origin.
  const url = URL.createObjectURL(new Blob([data], { type: 'application/octet-stream' }));
  try {
    link.href = url;
    link.download = asset.filename || asset.asset_id;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 3000);
  }
}

export function downloadButton(asset, message, css = 'text', signal) {
  const label = isCopy(asset) ? '下载副本' : isCatalog(asset) ? '下载目录' : '下载';
  const btn = button(label, () => run(btn, message, '正在取得文件…', async () => {
    const data = await getBytes(asset, signal);
    if (signal?.aborted) return;
    requestDownload(asset, data);
    const verified = asset.sha256 && globalThis.crypto?.subtle ? '，SHA-256 一致' : '';
    notify(message, `已发起下载 «${asset.filename || asset.asset_id}»（${bytes(data.byteLength)}）${verified}。`, 'success');
  }), css, 'download');
  return btn;
}

function sameSource(a, b) {
  return a && b && ['collection', 'doc_id', 'asset_id', 'revision', 'line_start', 'line_end',
    'sha256', 'source_rev', 'parser_version'].every(key => a[key] === b[key]);
}

function productSources(asset, selection) {
  const entries = Array.isArray(asset.source_citations) ? asset.source_citations : [];
  let sources = entries.filter(entry => {
    const c = entry?.citation;
    return typeof entry?.product === 'string' && entry.product.trim()
      && c?.doc_id && c.asset_id && canReadText(c.collection)
      && Number.isInteger(c.revision) && c.revision > 0 && Number.isInteger(c.line_start) && c.line_start > 0
      && Number.isInteger(c.line_end) && c.line_end >= c.line_start;
  });
  if (selection) {
    const [chosen] = selection.entries;
    // A search result can constrain the choice, but only the newly authorized
    // detail response can supply the citation that the reader will open.
    sources = sources.filter(entry => selection.entries.length === 1 && entry.product === chosen?.product
      && entry.sku === chosen.sku && sameSource(chosen.citation, selection.citation)
      && sameSource(entry.citation, selection.citation));
    if (sources.length !== 1) {
      const warning = status();
      notify(warning, '所选型号的来源已变更或不可用，请重新查询。', 'warn');
      return warning;
    }
  }
  if (!sources.length) return;
  const group = el('section', 'product-sources', el('h3', '', selection ? '本次查询的来源' : '按型号查看来源'));
  group.setAttribute('aria-label', '产品来源');
  for (const { product, sku, citation } of sources) {
    const label = compact([product, sku && 'SKU ' + sku]);
    const range = citation.line_end === citation.line_start ? '' : '–' + citation.line_end;
    const location = compact([collectionName(citation.collection), '修订 ' + citation.revision,
      `第 ${citation.line_start}${range} 行`]);
    const locate = button('定位来源行', () => readText(citation, label), 'text', 'book');
    if (sources.length > 1) locate.setAttribute('aria-label', '定位来源行 · ' + label);
    locate.setAttribute('aria-description', sources.length > 1 ? location : compact([label, location]));
    group.append(el('div', 'product-source', el('div', '', el('strong', '', label),
      el('div', 'sub', location)), locate));
  }
  return group;
}

export function openAsset(id, navigate, selection, expected) {
  const { panel, content, signal } = dialog(expected?.title || '原件详情');
  const message = status();
  const actions = el('div', 'actions');
  content.append(message);
  async function load() {
    notify(message, '正在核对文件与权限…');
    try {
      const asset = await api('/files/' + idPart(id), { signal });
      if (asset.asset_id !== id) throw new Error('返回的原件与选择不一致。');
      if (expected && (asset.role !== expected.role || !canDownload(asset)
        || asset.current_revision !== asset.revision
        || !['collection', 'asset_id', 'revision', 'source_rev', 'size_bytes', 'sha256']
          .every(field => asset[field] === expected.pin[field]))) {
        throw new Error(expected.title + '已变更或不可用，请重新查询原件。');
      }
      notify(message);
      const redacted = isCopy(asset);
      const center = asset.collection === 'docs-center';
      if (redacted) panel.querySelector('h2').textContent = '脱敏副本详情';
      const shared = Boolean(selection) || Array.isArray(asset.source_citations);
      const meta = info([
        ['文档标题', center ? asset.title : ''],
        ['所属集合', collectionName(asset.collection)], ['相对路径', asset.path],
        ['资料类型', centerLabel(asset) || compact([kindName(asset.kind), roleName(asset.role)])],
        ['适用对象', compact([asset.subject, asset.product !== asset.subject && asset.product || '', asset.sku])],
        ['关联产品', asset.related_products?.join('、')],
        ['硬件版本', asset.hardware_version || (center ? '' : '未标明')],
        ['资料版本', asset.version || (center ? '' : '未标明')],
        ['内部修订', asset.revision], ['更新日期', dateTime(asset.created_at)],
        ['来源', center ? '' : asset.source === 'upload' ? '授权上传' : asset.source],
        ['快照', asset.source_rev !== asset.commit && asset.source_rev || ''],
        ['引用页快照', asset.source_citation?.source_rev !== asset.source_rev && asset.source_citation?.source_rev],
        ['出处', shared ? null : asset.evidence_line && compact([collectionName(asset.evidence_collection),
          asset.evidence_path, '第 ' + asset.evidence_line + ' 行'])],
        ['仓库', asset.repo], ['提交', asset.commit], ['仓库内路径', asset.path_in_repo],
        ['内容日期', asset.doc_date || asset.report_date], ['作者', asset.author_id],
        ['语言', center ? '' : asset.locale], ['文件大小', asset.size_bytes != null ? asset.size_bytes.toLocaleString() + ' 字节' : ''],
        ['SHA-256', asset.sha256 && el('code', '', asset.sha256)],
        ['正文', parseStates[asset.parse_status] || asset.parse_status],
        ['文档标识', asset.doc_id], [redacted ? '副本标识' : '原件标识', asset.asset_id],
      ]);
      const textFile = textOriginal(asset);
      const structure = /\.stl$/i.test(asset.filename);
      const structureNote = structure ? structureNotice(asset) : '';
      if (canDownload(asset)) {
        actions.append(downloadButton(asset, message, 'primary', signal));
        if (textFile && asset.size_bytes <= previewLimit) {
          actions.append(button(redacted ? '预览副本' : '预览原件', () => preview(asset), 'outline', 'file'));
        }
        if (structure && !structureNote) {
          actions.append(button('预览结构', () => previewStructure(asset), 'outline', 'chip'));
        }
        actions.append(button('复制站内链接', () => copy(`${location.origin}/#file/${idPart(id)}`, message,
          '已复制固定修订链接。链接不附带授权，接收者按自己的权限访问。'), 'outline', 'link'));
      }
      if (canReadText(asset.collection) && asset.availability === 'available' && asset.parse_status === 'ready') {
        actions.append(button('读正文', () => readText(asset), 'outline', 'book'));
      }
      const page = onlinePage(asset);
      if (page) actions.append(page);
      const source = asset.source_citation;
      if (!expected && canReadFile('licenses')) {
        const related = [
          [asset.license_file, 'license', '许可文件', '查看许可证', asset.source_rev],
          [asset.attribution_file, 'generated_attribution', '署名说明', '查看署名', asset.attribution_file?.sha256],
        ];
        for (const [pin, role, title, label, revision] of related) {
          if (pin?.collection === 'licenses' && pin.asset_id && pin.asset_id !== id
            && revision && pin.source_rev === revision) {
            const show = () => openAsset(pin.asset_id, navigate, null, { pin, role, title });
            actions.append(button(label, show, 'outline', 'file'));
          }
        }
      }
      if (!shared && source?.doc_id && canReadText(source.collection)) {
        actions.append(button('定位来源行', () => readText(source), 'outline', 'book'));
      }
      if (canEdit(asset) && canDownload(asset)) {
        actions.append(button('编辑文档', () => {
          panel.close();
          navigate('write', { asset });
        }, 'outline', 'edit'));
      }
      const note = asset.availability === 'reference_only' ? '仅登记来源线索，尚未归档原件。'
        : asset.availability === 'unavailable' ? '原件暂不可用，请联系资料维护者。'
        : textFile && asset.size_bytes > previewLimit ? '超过 1 MiB 的文本请下载后查看。' : structureNote;
      content.replaceChildren(
        el('div', 'object-heading', icon(iconFor(asset)), el('h3', '', asset.filename), !redacted && stateLabel(asset)),
        catalogNotice(asset) || '', redacted ? copyNotice() : '',
        note && el('p', 'sub', note), actions, message, productSources(asset, selection) || '', meta,
      );
    } catch (error) {
      if (signal.aborted) return;
      notify(message, error.message, 'error', button('重试', load));
    }
  }
  load();
}
