import { apiResponse, button, canReadFile, el, idPart, sha256 } from './core.js';
import { productPdf, sourceReview } from './media.js';
import { canDownload, exactBytes, pinnedFile } from './transfer.js';

const positive = n => Number.isSafeInteger(n) && n > 0;
const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const id = value => typeof value === 'string' && /^[A-Za-z0-9_-]+$/.test(value);
const eligible = pin => Boolean(globalThis.crypto?.subtle) && typeof globalThis.createImageBitmap === 'function'
  && canReadFile(pin.collection)
  && !pin.source_review && !sourceReview(pin) && id(pin.asset_id) && id(pin.doc_id)
  && (!pin.distribution_notice || pin.distribution_notice === 'intranet_only')
  && positive(pin.revision) && digest(pin.sha256)
  && pin.links?.original === `/api/v1/files/${pin.asset_id}/original`;

export function canPreviewPdf(file) {
  const preview = file.pdf_preview;
  const ocr = file.media?.ocr_pages ?? [];
  return preview?.format === 'webp' && productPdf(file) && canDownload(file) && eligible(file)
    && file.mime === 'application/pdf' && file.current_revision === file.revision
    && ['text', 'mixed', 'ocr'].includes(file.media.method)
    && preview.pages === file.media.pages && preview.pages <= 8192
    && Array.isArray(ocr) && Boolean(ocr.length) === (file.media.method !== 'text')
    && ocr.every((n, i) => positive(n) && n <= preview.pages && (!i || n > ocr[i - 1]))
    && positive(preview.max_edge) && preview.max_edge <= 3072;
}

// Only detail responses advertise page previews. A citation can locate a
// physical page, never authorize an image or supply a preview URL.
export async function previewFile(pin, signal) {
  if (!eligible(pin)) return;
  const file = await pinnedFile(pin, signal);
  if (!canPreviewPdf(file) || file.media.pages !== (pin.pages ?? pin.media?.pages)) return;
  return file;
}

function bounded(headers, name, max) {
  const value = headers.get(name);
  const n = Number(value);
  return positive(n) && n <= max && String(n) === value ? n : 0;
}

// Offline renders have exactly one lossless RGB frame. Verify its dimensions
// before the browser allocates a raster. No animation, metadata or alpha.
function lossless(data, width, height) {
  if (data.byteLength < 26) return false;
  const view = new DataView(data);
  const length = view.getUint32(16, true);
  return view.getUint32(0) === 0x52494646 && view.getUint32(4, true) + 8 === data.byteLength // RIFF
    && view.getUint32(8) === 0x57454250 && view.getUint32(12) === 0x5650384c // WEBP VP8L
    && length >= 5 && length + (length & 1) + 20 === data.byteLength
    && (!(length & 1) || view.getUint8(data.byteLength - 1) === 0)
    && view.getUint8(20) === 0x2f
    && view.getUint32(21, true) === (width - 1) + ((height - 1) << 14);
}

export async function pageImage(pin, n, signal) {
  const file = await previewFile(pin, signal);
  if (!file || !positive(n) || n > file.media.pages
      || file.pdf_preview.max_edge !== pin.pdf_preview.max_edge
      || file.media.method !== pin.media.method || file.distribution_notice !== pin.distribution_notice
      || Boolean(file.media.ocr_pages?.includes(n)) !== Boolean(pin.media.ocr_pages?.includes(n))
      || file.filename !== pin.filename || file.size_bytes !== pin.size_bytes) throw new Error();
  const params = new URLSearchParams({ revision: file.revision, sha256: file.sha256 });
  const path = `/files/${idPart(file.asset_id)}/pdf-pages/${n}?${params}`;
  const response = await apiResponse(path, { signal });
  const headers = response.headers;
  const size = bounded(headers, 'Content-Length', 8 * 1024 ** 2);
  const width = bounded(headers, 'X-Page-Width', file.pdf_preview.max_edge);
  const height = bounded(headers, 'X-Page-Height', file.pdf_preview.max_edge);
  const hash = headers.get('X-Page-SHA256');
  if (!size || !width || !height || !digest(hash) || headers.get('Content-Type') !== 'image/webp'
      || headers.get('X-Original-SHA256') !== file.sha256
      || headers.get('X-Revision') !== String(file.revision)
      || headers.get('X-PDF-Page') !== String(n)
      || headers.get('X-PDF-Pages') !== String(file.media.pages)) {
    await response.body?.cancel();
    throw new Error();
  }
  const data = await exactBytes(response, size);
  if (!lossless(data, width, height) || await sha256(data) !== hash) throw new Error();
  signal.throwIfAborted();
  // A truncated VP8L header can satisfy HTMLImageElement.decode() and
  // naturalWidth in Chromium. Require actual pixels before exposing any URL.
  const blob = new Blob([data], { type: 'image/webp' });
  const bitmap = await createImageBitmap(blob);
  try {
    if (bitmap.width !== width || bitmap.height !== height) throw new Error();
  } finally { bitmap.close(); }
  signal.throwIfAborted();
  const image = el('img');
  image.alt = `${file.filename} 第 ${n} 页预览`;
  image.draggable = false;
  const url = URL.createObjectURL(blob);
  // One controller per page, also aborted on decode failure and dialog close.
  signal.addEventListener('abort', () => {
    image.removeAttribute('src');
    URL.revokeObjectURL(url);
  }, { once: true });
  image.src = url;
  await image.decode();
  if (image.naturalWidth !== width || image.naturalHeight !== height) throw new Error();
  return image;
}

export function pageViewer(panel, signal, navigate) {
  const frame = el('div', 'pdf-sheet');
  frame.tabIndex = 0;
  frame.setAttribute('role', 'region');
  frame.setAttribute('aria-label', 'PDF 页图，方向键滚动，+ 和 - 缩放，0 适应窗口，Page Up 和 Page Down 翻页');
  let image;
  let zoom = 0;
  const steps = [5, 10, 15, 20, 25, 33, 50, 67, 75, 100, 125, 150, 200, 300, 400];
  const percent = el('output');
  const minus = button('−', () => step(-1));
  const plus = button('+', () => step(1));
  minus.setAttribute('aria-label', '缩小');
  plus.setAttribute('aria-label', '放大');
  minus.title = '缩小 (−)';
  plus.title = '放大 (+)';
  const fit = button('适应窗口', () => resize(0));
  fit.title = '适应窗口 (0)';
  const large = button('看大图', () => {
    const wide = panel.classList.toggle('pdf-wide');
    large.textContent = wide ? '收起大图' : '看大图';
    resize(wide ? 100 : 0);
  });
  const tools = el('div', 'pdf-zoom', minus, percent, plus, fit, large);
  tools.setAttribute('role', 'group');
  tools.setAttribute('aria-label', '页图显示');
  tools.hidden = frame.hidden = true;

  function step(direction) {
    const value = Number(percent.value.slice(0, -1));
    const next = direction > 0 ? steps.find(n => n > value) : steps.findLast(n => n < value);
    if (next) resize(next);
  }

  // Keep the point under the pointer (or the viewport centre for keyboard
  // users) in view. Only intrinsic width changes. CSP forbids inline styles.
  function resize(value, point) {
    if (!image) return;
    const view = frame.getBoundingClientRect();
    const before = image.getBoundingClientRect();
    const x = ((point?.clientX ?? view.left + view.width / 2) - before.left) / before.width;
    const y = ((point?.clientY ?? view.top + view.height / 2) - before.top) / before.height;
    zoom = value;
    const scale = zoom ? zoom / 100 : Math.min(1, (frame.clientWidth - 16) / image.naturalWidth,
      (frame.clientHeight - 16) / image.naturalHeight);
    image.width = Math.max(1, Math.floor(image.naturalWidth * scale));
    frame.classList.toggle('pdf-fit', !zoom);
    fit.setAttribute('aria-pressed', String(!zoom));
    const shown = Math.max(1, Math.round(scale * 100));
    percent.value = shown + '%';
    minus.disabled = shown <= steps[0];
    plus.disabled = shown >= steps.at(-1);
    frame.scrollLeft = zoom ? x * image.width - frame.clientWidth / 2 : 0;
    frame.scrollTop = zoom ? y * image.height - frame.clientHeight / 2 : 0;
  }
  if (globalThis.ResizeObserver) {
    const observer = new ResizeObserver(() => { if (!zoom) resize(0); });
    observer.observe(frame);
    signal.addEventListener('abort', () => observer.disconnect(), { once: true });
  }
  frame.addEventListener('click', event => {
    if (event.target === image) resize(zoom ? 0 : 100, event);
  });
  panel.addEventListener('keydown', event => {
    if (!panel.classList.contains('pdf-visual') || event.ctrlKey || event.metaKey || event.altKey
        || event.isComposing || event.target.tagName === 'INPUT') return;
    switch (event.key) {
      case 'PageDown': navigate(1); break;
      case 'PageUp': navigate(-1); break;
      case '+': case '=': step(1); break;
      case '-': step(-1); break;
      case '0': resize(0); break;
      default: return;
    }
    event.preventDefault();
  });

  return {
    tools, frame,
    clear(visual) {
      image = null;
      frame.replaceChildren();
      // A focused region must not disappear between Page Up / Down presses.
      tools.hidden = true;
      frame.hidden = !visual;
      frame.setAttribute('aria-busy', String(visual));
      if (!visual) {
        zoom = 0;
        panel.classList.remove('pdf-wide');
        large.textContent = '看大图';
      }
    },
    show(page) {
      image = page;
      frame.replaceChildren(page);
      tools.hidden = frame.hidden = false;
      frame.setAttribute('aria-busy', 'false');
      resize(zoom);
    },
  };
}
