import { api, apiResponse, button, bytes, canReadFile, el, idPart, notify, run, sha256 } from './core.js';
import { isCatalog, isCopy } from './center.js';

export const canDownload = asset => canReadFile(asset.collection) && asset.availability === 'available'
  && !asset.source_review && asset.distribution_notice !== 'source_only'
  && asset.links?.original === `/api/v1/files/${asset.asset_id}/original`;

const downloadPath = asset => `/files/${idPart(asset.asset_id)}/original`;
// A citation can identify a file, never authorize a download by itself.
export async function pinnedFile(pin, signal) {
  const item = await api('/files/' + idPart(pin.asset_id), { signal });
  if (!canDownload(item) || !['collection', 'asset_id', 'doc_id', 'revision', 'sha256']
    .every(k => pin[k] && pin[k] === item[k]) || (pin.source_rev && pin.source_rev !== item.source_rev)) {
    throw new Error('原件或权限已变化，请重新查询。');
  }
  return item;
}

// For in-page binary previews reject the body before decoding if it exceeds
// the verified catalogue size, even without a Content-Length header.
async function exactBytes(asset, signal) {
  const response = await apiResponse(downloadPath(asset), { signal });
  const declared = response.headers.get('content-length');
  const reader = response.body?.getReader();
  const error = new Error('原件长度不符，已停止取件。');
  if (!reader || response.status !== 200 || (declared !== null && Number(declared) !== asset.size_bytes)) {
    await reader?.cancel();
    throw error;
  }
  const bytes = new Uint8Array(asset.size_bytes);
  let offset = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (offset + value.byteLength > bytes.length) {
        await reader.cancel();
        throw error;
      }
      bytes.set(value, offset);
      offset += value.byteLength;
    }
    if (offset !== bytes.length) throw error;
    return bytes.buffer;
  } finally { reader.releaseLock(); }
}

export async function getBytes(asset, signal, preview = false) {
  const data = preview ? await exactBytes(asset, signal) : await api(downloadPath(asset), { signal, binary: true });
  const name = isCopy(asset) ? '副本' : '原件';
  if (preview && (!asset.sha256 || !globalThis.crypto?.subtle)) throw new Error('无法校验原件摘要。');
  if (asset.size_bytes != null && data.byteLength !== asset.size_bytes) throw new Error(name + '长度不符，已停止取件。');
  if (asset.sha256 && globalThis.crypto?.subtle) {
    if (await sha256(data) !== asset.sha256.toLowerCase()) throw new Error(name + '摘要不符，已停止取件。');
  }
  return data;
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
