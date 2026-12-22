import { button, bytes, compact, dialog, el, notify, status } from './core.js';
import { canDownload, downloadButton, getBytes, pinnedFile } from './transfer.js';
import { HANDBOOK, handbookNotice } from './handbook.js';

const formats = {
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp',
  gif: 'image/gif', bmp: 'image/bmp',
};
const pdfCollections = ['datasheets', 'schematics', 'product-pdfs'];
export const mediaRoles = {
  gallery: '产品图', dimension: '尺寸图', diagram: '示意图', pinout: '引脚图', schematic: '原理图',
  illustration: '插图', datasheet: '数据手册', manual: '使用手册', protocol: '通信协议',
  module: '模块', other: '其他资料',
};
const positive = n => Number.isSafeInteger(n) && n > 0;
const handbookFile = (file, role) => file.collection === HANDBOOK && file.source === HANDBOOK && file.role === role;
export const productImage = file => file.kind === 'image' && file.media?.method === 'image'
  && ((file.collection === 'product-images' && file.source === 'product-media') || handbookFile(file, 'illustration'));
export const productPdf = file => file.ext === 'pdf' && positive(file.media?.pages)
  && ((pdfCollections.includes(file.collection) && file.source === 'product-media') || handbookFile(file, 'manual'));
export const pageCitation = c => (pdfCollections.includes(c.collection) || (c.collection === HANDBOOK && c.role === 'manual'))
  && positive(c.pages)
  && positive(c.page) && c.page <= c.pages && ['ocr', 'text'].includes(c.extraction);
export function designNotice(item) {
  if (typeof item?.dimension_note === 'string') {
    return item.dimension_note;
  }
  if (item?.shared_dimension_bytes === true) {
    return '其他产品也引用了这张尺寸图。请核对图中部件和规格表，不能据此推断整机或套件的尺寸。';
  }
  return item?.collection === 'design-sources' && item.shared_design_bytes === true
    ? '这份结构文件与另一条设计记录的内容相同。请按本条的产品页、型号和版本核实，不能据此认定零件通用。' : '';
}
export function sourceReview(item) {
  if (item.guide_review) {
    const issue = item.guide_review === 'wrong_product' ? '教程正文与产品不符'
      : item.guide_review === 'wrong_title' ? '标题与正文不符'
        : item.guide_review === 'wrong_example' ? '示例与教程不符'
          : item.guide_review === 'claim_conflict' ? '教程说明与产品资料有冲突' : '教程修订待复核';
    return issue + '，当前只保留目录记录。请核对其他语言的原文和产品型号。';
  }
  if (item.distribution_notice === 'source_only') return '原件的使用范围待确认，目前仅展示来源。';
  if (item.source_review === 'model_conflict') return '手册中的型号与产品页标注不符。请核对原页和实际型号，勿将这条链接用作规格依据。';
  return ['mislabeled_report', 'marked_nonpublic'].includes(item.source_review)
    ? '原件待复核，仅供追溯文档出处，请勿用作规格依据。' : '';
}
export function guideNotice(item) {
  if (item?.collection === 'uiflow2-docs' && item.method_notices?.length) {
    const reasons = {
      conflict: '说明与方法声明不符，请核对英文原文和对应版本的实现。',
      omitted_range: '中文摘录未列出完整取值范围，请核对英文参数说明。',
      omitted_qualifier: '中文说明省略了限定条件，请核对英文方法和参数。',
      uncertain_rendering: '原文的数值范围排版存疑，请先核对对应版本的实现。'
    };
    return item.method_notices.map(n =>
      `${n.method}（第 ${n.line_start}–${n.line_end} 行）${reasons[n.reason] || '需核对原文。'}`
    ).join(' ');
  }
  switch (item?.guide_notice) {
    case 'wrong_link': return '文内链接与产品或页面路径不符，请按型号核对产品页，勿直接照链接操作。';
    case 'check_revision': return '标题或链接可能混用了其他版次，请按正文核对实际版本。';
    case 'check_identifier': return '文档中的型号标识不完整，请对照产品页确认完整 SKU。';
    case 'check_title': return '标题和链接指向其他产品，不能据此判断示例适用型号。请查同主题的其他语言版本。';
    case 'check_claim': return '个别说明与产品页有出入，文内链接也需核对。请按正确型号的规格表确认功能。';
    case 'check_uart_pins': return 'Chain 示例与硬件资料对 GPIO47、GPIO48 的收发方向标注不一致。请核对实际端口、板卡原理图及 TX、RX 方向，再接线或运行示例。';
    case 'check_printer_commands': return '打印位置与二维码纠错指令混用了同一功能名。行距上限与单字节参数的说明也有出入。请对照原厂指令手册，勿按示例直接下发。';
    default: return '';
  }
}
export const distributionNotice = item => item.distribution_notice === 'intranet_only'
  ? '仅限公司内部查阅，请勿外传或提交给外部模型。' : '';

export function uiFlowLabel(asset) {
  if (asset.collection !== 'uiflow2-docs') return '';
  if (asset.role === 'example' && asset.ext === 'm5f2') return 'Blockly 积木工程';
  if (asset.role === 'example' && asset.ext === 'py') return 'MicroPython 示例';
  if (asset.source?.includes(' / official zh_CN excerpts')) return '中文译文摘录';
  if (asset.source?.includes(' / additional RST declarations')) return '补充 API 声明';
  return '';
}

export function attachmentLabel(asset) {
  if (asset?.match_scope === 'packaging_reference') return '包装外观参考';
  if (asset?.match_scope === 'timing_diagram') return '通信时序图';
  return '';
}

export function attachmentNote(asset) {
  const label = attachmentLabel(asset);
  if (!label) return '';
  const ref = asset.source_reference;
  const page = ref?.locale === 'ja' ? '日文产品页' : ref?.locale === 'en' ? '英文产品页' : '';
  const location = page && positive(ref.line) ? `${page}第 ${ref.line} 行引用。` : '';
  const warning = asset.match_scope === 'packaging_reference'
    ? '仅供核对包装外观，不能据此判断当前标配。' : '请按型号和版本核对时序。';
  return location + warning;
}

export function contextLabel(media) {
  switch (media?.context) {
    case 'comparison': return '产品对比图';
    case 'illustrated_manual': return '图片版使用手册';
    case 'protocol_section': return '通信协议附件';
    default: return '';
  }
}

export function contextNote(media) {
  if (media?.caption_basis === 'product_page') return '图注依据产品页整理。不同版本可能共用配图，完整步骤请核对原文。';
  switch (media?.context) {
    case 'comparison': return '来自产品对比表，图片可能展示其他型号。请核对原表列名。';
    case 'protocol_section': return '来自通信协议章节，请核对模块与指令的适用范围。';
    default: return '';
  }
}

export function versionNote(media) {
  const note = compact([media?.legacy ? '历史版本资料，请核对硬件版本。' : '',
    contextNote(media),
    media?.grouped ? '多个型号共用同一产品页，请核对具体型号。' : '']);
  return note && el('p', 'media-note', note);
}

export function formatName(asset) {
  if (!Object.hasOwn(formats, asset.ext) || asset.mime !== formats[asset.ext]) return '';
  return asset.mime.slice(6).toUpperCase();
}

export function mediaSummary(asset) {
  const media = asset.media;
  if (productImage(asset)) return compact([formatName(asset), `${media.width} × ${media.height} px`]);
  if (!productPdf(asset)) return '';
  const label = {
    ocr: 'OCR 识别', mixed: `含 ${media.ocr_pages?.length || 0} 页 OCR`, text: '文字层',
    restricted: '限制复制', empty: '无文字层', unreadable: '未提取正文',
  };
  if (asset.distribution_notice === 'source_only') return '仅提供出处';
  return compact([`${media.pages} 页`, label[media.method]]);
}

export function mediaNotice(asset) {
  if (productPdf(asset)) {
    if (asset.media.method === 'restricted') return '原件限制复制，未提取正文。可下载 PDF 查看。';
    if (['empty', 'unreadable'].includes(asset.media.method)) return '没有可阅读的正文，请下载 PDF 查看。';
    if (asset.media.validation === 'reviewed_xref_tail') return '原件末尾有异常数据，已复核并保留原始文件。';
  }
  if (!productImage(asset)) return '';
  const m = asset.media;
  if (m.validation === 'streamed_png') return '超大图纸仅提供下载，请在本地查看。';
  if (m.validation === 'gif_frames' || (asset.ext === 'gif' && asset.size_bytes > 8 * 1024 ** 2)) {
    return '大幅动图仅提供下载，请在本地查看。';
  }
  if (!formatName(asset) || !positive(asset.size_bytes) || !positive(m.width) || !positive(m.height)
      || m.validation || m.auto_preview === false) return '此图片不支持在线预览。';
  if (asset.size_bytes > 16 * 1024 ** 2 || m.width * m.height > 64000000 || Math.max(m.width, m.height) > 32768) {
    return '图片较大，请下载后查看。';
  }
  if (!globalThis.crypto?.subtle || !/^[a-f0-9]{64}$/i.test(asset.sha256)) {
    return '无法校验 SHA-256，请在受信任的 HTTPS 页面预览图片。';
  }
  return '';
}

export const canPreviewImage = asset => productImage(asset) && canDownload(asset) && !mediaNotice(asset);

// The original filename can disagree with the actual image. Accept only
// reviewed raster types, never markup, generic blobs or external image URLs.
function rasterMatches(file, data) {
  const b = new DataView(data);
  const prefix = (start, value) => [...value].every((ch, i) => b.getUint8(start + i) === ch.charCodeAt(0));
  if (data.byteLength < 26) return false;
  switch (file.mime) {
    case 'image/png': return prefix(0, '\x89PNG\r\n\x1a\n') && prefix(12, 'IHDR')
      && b.getUint32(16) === file.media.width && b.getUint32(20) === file.media.height;
    case 'image/jpeg': return prefix(0, '\xff\xd8\xff');
    case 'image/webp': return prefix(0, 'RIFF') && prefix(8, 'WEBPVP8');
    case 'image/gif': return (prefix(0, 'GIF89a') || prefix(0, 'GIF87a'))
      && b.getUint16(6, true) === file.media.width && b.getUint16(8, true) === file.media.height;
    case 'image/bmp': return prefix(0, 'BM') && b.getUint32(2, true) === data.byteLength;
    default: return false;
  }
}

export function previewImage(pin) {
  if (!canPreviewImage(pin)) return;
  const { panel, content, signal } = dialog('预览图片', 'picture-viewer');
  const message = status();
  const role = attachmentLabel(pin) || pin.media.reviewed_caption || contextLabel(pin.media) ||
    (Object.hasOwn(mediaRoles, pin.media.role) ? mediaRoles[pin.media.role] : '附图');
  const name = el('h3', '', pin.product ? compact([pin.product, role]) : pin.filename);
  name.title = pin.filename;
  const caption = el('div', 'media-caption', name,
    el('p', 'sub', compact([pin.sku, mediaSummary(pin), bytes(pin.size_bytes), `修订 ${pin.revision}`])),
    versionNote(pin.media), attachmentNote(pin) && el('p', 'media-note', attachmentNote(pin)),
    designNotice(pin) && el('p', 'media-note', designNotice(pin)), handbookNotice(pin));
  const img = el('img');
  img.alt = compact([name.textContent, pin.media.label || pin.media.filename || pin.filename]);
  img.draggable = false;
  const frame = el('div', 'picture-surface', img);
  frame.tabIndex = 0;
  frame.setAttribute('role', 'region');
  frame.setAttribute('aria-label', '图片区域，原始尺寸下可滚动查看');
  const zoom = button('原始尺寸', () => changeSize(), 'outline');
  const actions = el('div', 'actions', zoom);
  frame.hidden = actions.hidden = true;
  content.append(el('div', 'media-toolbar', caption, actions), message, frame);
  let url;
  function release() {
    img.removeAttribute('src');
    if (url) URL.revokeObjectURL(url);
    url = null;
  }
  signal.addEventListener('abort', release, { once: true });

  function changeSize(event) {
    if (frame.hidden) return;
    const fit = Math.min(img.clientWidth / img.naturalWidth, img.clientHeight / img.naturalHeight);
    const x = img.naturalWidth / 2 + (event ? (event.offsetX - img.clientWidth / 2) / fit : 0);
    const y = img.naturalHeight / 2 + (event ? (event.offsetY - img.clientHeight / 2) / fit : 0);
    const native = frame.classList.toggle('native-size');
    zoom.textContent = native ? '适应窗口' : '原始尺寸';
    frame.scrollLeft = native ? x - frame.clientWidth / 2 : 0;
    frame.scrollTop = native ? y - frame.clientHeight / 2 : 0;
  }
  img.addEventListener('click', changeSize);
  async function load() {
    if (signal.aborted || !panel.open) return;
    notify(message, '正在核对权限、文件长度和 SHA-256…');
    try {
      const file = await pinnedFile(pin, signal);
      if (!canPreviewImage(file) || !['mime', 'filename', 'size_bytes'].every(k => file[k] === pin[k])
          || file.media.width !== pin.media.width || file.media.height !== pin.media.height) {
        throw new Error('图片信息已变化，请重新查询。');
      }
      const data = await getBytes(file, signal, true);
      if (signal.aborted || !panel.open) return;
      if (!rasterMatches(file, data)) throw new Error('图片格式与记录不符，已停止预览。');
      url = URL.createObjectURL(new Blob([data], { type: file.mime }));
      img.src = url;
      await img.decode();
      if (signal.aborted || !panel.open) return;
      if (img.naturalWidth !== file.media.width || img.naturalHeight !== file.media.height) {
        throw new Error('图片尺寸与记录不符，已停止预览。');
      }
      notify(message);
      actions.append(downloadButton(file, message, 'primary', signal));
      actions.hidden = frame.hidden = false;
    } catch (error) {
      release();
      if (signal.aborted || !panel.open) return;
      const reason = error.name === 'EncodingError' ? '图片无法解码，请下载原件查看。' : error.message;
      notify(message, reason, 'error', button('重试', load));
    }
  }
  load();
}
