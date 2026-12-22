import { button, bytes, collectionName, compact, dialog, el, input, notify, status } from './core.js';
import { canDownload, getBytes, requestDownload } from './original.js';
import { copyNotice, isCatalog, isCopy } from './center.js';
import { HANDBOOK } from './handbook.js';

const maxItems = 20;
const maxBytes = 64 * 1024 * 1024;
const size = assets => assets.reduce((total, asset) => total + asset.size_bytes, 0);
const eligible = asset => canDownload(asset) && globalThis.crypto?.subtle
  && Number.isSafeInteger(asset.size_bytes) && asset.size_bytes >= 0 && asset.size_bytes <= maxBytes
  && /^[a-f0-9]{64}$/i.test(asset.sha256);
const relativeName = asset => asset.path_in_repo || asset.path || asset.filename;

function reviewBatch(assets, onDenied) {
  const { panel, content, signal } = dialog('核对取件清单', 'batch-dialog');
  const summary = status();
  const confirm = button('确认取件', () => collect(entries), 'primary', 'download');
  const stop = button('停止取件', () => active?.abort());
  const back = button('返回选择', () => panel.close(), 'quiet');
  const list = el('ol', 'batch-list');
  const entries = assets.map(asset => {
    const progress = status();
    notify(progress, '等待确认');
    const retry = button('单独下载', () => collect([entry]), 'text');
    retry.hidden = true;
    const entry = { asset, progress, retry, state: 'waiting' };
    const edition = compact([collectionName(asset.collection), isCopy(asset) ? '脱敏副本' : '',
      isCatalog(asset) ? 'JSON 链接目录' : '', asset.hardware_version && '硬件 ' + asset.hardware_version,
      asset.version && '资料 ' + asset.version, '修订 ' + asset.revision,
      asset.commit && '提交 ' + asset.commit.slice(0, 12), bytes(asset.size_bytes)]);
    list.append(el('li', '', el('div', '', el('strong', '', relativeName(asset)),
      el('div', 'sub', edition), progress), retry));
    return entry;
  });
  stop.hidden = true;
  const copies = assets.some(isCopy);
  content.append(el('strong', '', `共 ${assets.length} 份${copies ? '文件' : '原件'}，合计 ${bytes(size(assets))}`),
    copies ? copyNotice(assets.find(asset => isCopy(asset) && asset.collection === HANDBOOK)) : '',
    el('p', 'sub', '确认后将按清单顺序核对权限、字节数和 SHA-256，再逐件发起下载。请在浏览器中核对保存结果。若连续下载被拦截，可按行单独下载。'),
    list, el('div', 'batch-footer', summary, el('div', 'actions', confirm, stop, back)));

  let active;
  let denied = false;
  signal.addEventListener('abort', () => active?.abort(), { once: true });

  async function collect(queue) {
    if (active || denied || !panel.open) return;
    active = new AbortController();
    const closed = () => !panel.open || !panel.isConnected || signal.aborted;
    confirm.hidden = back.hidden = true;
    stop.hidden = false;
    stop.focus({ preventScroll: true });
    for (const entry of entries) entry.retry.disabled = true;
    for (const entry of queue) {
      entry.state = 'waiting';
      notify(entry.progress, '等待取件');
    }
    for (const [index, entry] of queue.entries()) {
      const { asset, progress } = entry;
      if (closed() || active.signal.aborted) break;
      notify(summary, `正在取件　${index + 1} / ${queue.length}`);
      notify(progress, '正在核验…');
      try {
        // Each attempt fetches this immutable asset again. Never retain a Blob for a retry.
        if (!eligible(asset)) throw new Error('无法安全核验文件。');
        const data = await getBytes(asset, active.signal);
        if (closed() || active.signal.aborted) break;
        requestDownload(asset, data);
        entry.state = 'requested';
        notify(progress, 'SHA-256 一致，已发起下载。', 'success');
      } catch (error) {
        if (closed() || active.signal.aborted) break;
        entry.state = 'failed';
        notify(progress, error.message, 'error');
        // An unknown asset can also indicate a revoked collection grant.
        if ([401, 403, 404].includes(error.status)) {
          denied = true;
          onDenied();
          break;
        }
        if (error.status === 429) break;
      }
    }
    if (closed()) return;
    for (const entry of entries) {
      if (entry.state === 'waiting') notify(entry.progress, '已停止，未发起下载。', 'warn');
      entry.retry.hidden = denied;
      entry.retry.disabled = false;
    }
    const requested = entries.filter(entry => entry.state === 'requested').length;
    const count = `已发起 ${requested} / ${entries.length} 份下载。`;
    const reason = denied ? '已停止取件，请刷新后核对权限与文件状态。' : active.signal.aborted ? '已停止取件。' : '';
    notify(summary, reason + count, requested === entries.length ? 'success' : 'warn');
    active = null;
    stop.hidden = true;
    back.hidden = false;
    back.textContent = '返回列表';
    back.focus({ preventScroll: true });
  }
}

export function batchActions(body) {
  // One selection belongs to one directory or query, including its loaded cursor pages.
  const candidates = new Map();
  const chosen = new Set();
  const total = el('strong');
  total.setAttribute('role', 'status');
  const message = status();
  const clear = button('清空选择', () => { chosen.clear(); sync(); }, 'quiet');
  const all = button('全选已加载', () => {
    const items = [...candidates.values()];
    if (items.length > maxItems || size(items) > maxBytes) return limit();
    for (const asset of items) chosen.add(asset.asset_id);
    sync();
  }, 'text');
  const selected = () => [...chosen].map(id => candidates.get(id));
  const review = button('批量取件', () => {
    if (chosen.size) reviewBatch(selected(), reset);
  }, 'primary', 'download');
  const bar = el('div', 'batch-bar', total, all, clear, review, message);
  bar.hidden = true;

  function limit() {
    notify(message, `每批最多 ${maxItems} 份，合计不超过 64 MiB。请分批勾选。`, 'warn');
  }
  function offer(asset) {
    if (!eligible(asset)) return;
    candidates.set(asset.asset_id, asset);
    const check = input('batch_asset', '', 'checkbox');
    check.value = asset.asset_id;
    check.setAttribute('aria-label', compact(['选择 ' + relativeName(asset), collectionName(asset.collection),
      '修订 ' + asset.revision, asset.commit && '提交 ' + asset.commit.slice(0, 12)]));
    return el('label', 'batch-check', check);
  }
  function sync() {
    notify(message);
    bar.hidden = !chosen.size;
    all.disabled = chosen.size === candidates.size;
    total.textContent = chosen.size ? `已选 ${chosen.size} 份 · ${bytes(size(selected()))}` : '';
    body.classList.toggle('has-batch', candidates.size >= 2);
    for (const field of body.querySelectorAll('.batch-check input')) {
      field.checked = chosen.has(field.value);
    }
  }
  function reset() {
    candidates.clear();
    chosen.clear();
    sync();
  }
  body.addEventListener('change', event => {
    const field = event.target;
    if (!field.matches('.batch-check input') || !candidates.has(field.value)) return;
    if (field.checked) {
      if (chosen.size >= maxItems || size(selected()) + candidates.get(field.value).size_bytes > maxBytes) {
        field.checked = false;
        return limit();
      }
      chosen.add(field.value);
    } else chosen.delete(field.value);
    sync();
  });
  return { bar, review, offer, reset, sync };
}
