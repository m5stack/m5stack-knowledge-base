import { api, button, bytes, dateTime, el, info, input, notify, setBusy, status } from './core.js';

const number = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
const duration = value => Number.isFinite(value) ? number(value) + ' ms' : '—';
const size = value => value >= 1024 ** 3 ? (value / 1024 ** 3).toFixed(2) + ' GiB' : bytes(value);
function rate(count, total) {
  const percent = 100 * count / total;
  const label = percent > 0 && percent < 0.1 ? '<0.1' : number(Math.round(percent * 10) / 10);
  return label + '%（' + number(count) + ' / ' + number(total) + '）';
}
const counts = [
  ['资料请求', 'requests'], ['内网来源', 'visitors'], ['活跃密钥', 'keys'],
  ['检索', 'searches'], ['正文阅读', 'reads'], ['原件请求', 'originals'],
];
const rankings = [
  ['热门文档', 'documents'], ['热门产品', 'products'], ['热门原件', 'originals'],
  ['活跃密钥排行', 'keys'], ['检索缺口', 'gaps'],
];

function dailyTrend() {
  const columns = ['日期', '请求', '来源', '密钥', '检索', '原件'];
  const title = el('tr', '', ...columns.map(label => el('th', '', label)));
  const body = el('tbody');
  const root = el('div', 'daily-trend', el('table', '', el('thead', '', title), body));
  root.setAttribute('role', 'region');
  root.setAttribute('aria-label', '每日访问明细，可滚动');
  root.tabIndex = 0;
  const rows = new Map();

  function update(days) {
    const peak = Math.max(1, ...days.map(day => day.requests));
    const dates = new Set(days.map(day => day.day));
    for (const [date, row] of rows) {
      if (!dates.has(date)) {
        row.remove();
        rows.delete(date);
      }
    }
    // Keep matching rows and the scroll container intact on refresh.
    for (const [index, day] of [...days].reverse().entries()) {
      let row = rows.get(day.day);
      if (!row) {
        const bar = el('progress');
        bar.setAttribute('aria-hidden', 'true');
        const date = el('time', '', day.day.slice(5).replace('-', '/'));
        date.dateTime = day.day;
        row = el('tr', '', el('th', '', date), el('td', '', el('div', '', bar, el('strong'))),
          el('td'), el('td'), el('td'), el('td'));
        rows.set(day.day, row);
      }
      if (body.rows[index] !== row) body.insertBefore(row, body.rows[index] || null);
      const bar = row.querySelector('progress');
      bar.max = peak;
      bar.value = day.requests;
      row.querySelector('strong').textContent = number(day.requests);
      [day.visitors, day.keys, day.searches, day.originals].forEach((value, i) => {
        row.cells[i + 2].textContent = number(value);
      });
    }
  }
  return { root, update };
}

function performanceReport({ summary, latency, retrieval, meter }) {
  const timing = latency?.samples > 0;
  const hits = retrieval?.samples > 0;
  const routes = retrieval?.routed > 0;
  return [
    el('h3', '', '服务与检索'),
    info([
      ['请求失败率', rate(summary.errors, summary.requests)],
      ['平均耗时', timing ? duration(latency.mean_ms) : '暂无样本'],
      ...(timing ? [['P95 / P99', duration(latency.p95_ms) + ' / ' + duration(latency.p99_ms)]] : []),
      ['检索零命中率', hits ? rate(retrieval.empty, retrieval.samples) : '暂无样本'],
      ['检索路径', routes ? number(retrieval.routed) + ' 次有记录' : '暂无样本'],
      ...(routes ? [['纯本地', number(retrieval.local)], ['向量检索', number(retrieval.embedding)],
        ['JEV 判断', number(retrieval.judge)]] : []),
      ...(meter ? [['模型完成调用', number(meter.calls)],
        ['输入 / 输出 Token', number(meter.input_tokens) + ' / ' + number(meter.output_tokens)]] : []),
    ]),
    timing && el('p', 'sub', '服务端计时 ' + number(latency.samples) + ' 次，不含审计写入和下载传输。'),
    routes && el('p', 'sub', '向量检索和 JEV 可同时使用。模型用量只计有回执的在线调用，缓存命中不计费。'),
  ].filter(Boolean);
}

function storageReport(storage) {
  const growth = storage.growth_bytes;
  return el('section', '', el('h3', '', '存储与同步'), info([
    ['数据库', size(storage.database_bytes)],
    ['区间变化', growth == null ? '需至少两天读数' :
      (growth > 0 ? '+' : growth < 0 ? '−' : '') + size(Math.abs(growth))],
    ['磁盘可用', size(storage.disk_free)], ['磁盘总量', size(storage.disk_total)],
    ['最近同步', dateTime(storage.last_sync) || '暂无记录'],
  ]));
}

function ranking(label, entries) {
  const list = el('ol');
  for (const { name, count } of entries) {
    list.append(el('li', '', el('span', '', name), el('strong', '', number(count))));
  }
  return el('section', '', el('h3', '', label), entries.length ? list : el('p', 'sub', '暂无记录。'));
}

export function insights() {
  const options = el('div', 'mode-options');
  options.setAttribute('role', 'radiogroup');
  options.setAttribute('aria-label', '统计时段');
  let days = 7;
  for (const [value, text] of [[1, '今天'], [7, '近 7 天'], [30, '近 30 天']]) {
    const radio = input('days', '', 'radio');
    radio.value = String(value);
    radio.checked = days === value;
    radio.addEventListener('change', () => {
      if (!radio.checked || days === value) return;
      days = value;
      load();
    });
    options.append(el('label', '', radio, el('span', '', text)));
  }

  const message = status();
  const retry = button('重试', () => load(), 'outline');
  retry.hidden = true;
  const coverage = el('p', 'sub');
  const totals = el('dl', 'insight-totals');
  const trend = dailyTrend();
  const quality = el('section');
  const activity = el('div', 'insight-activity',
    el('section', '', el('h3', '', '每日访问'), trend.root), quality);
  const groups = el('div', 'insight-groups');
  const empty = el('p', 'sub', '所选时段暂无资料请求。');
  const note = el('p', 'sub');
  const help = el('details', 'insight-help sub', el('summary', '', '统计口径'),
    el('p', '', '内网来源按日去重后累加。服务重启或切换网络可能重复计数，共用网络出口可能少计。'),
    el('p', '', '原件请求含直接打开原件的预览。PDF 分页预览计入阅读。'),
    el('p', '', '排行按成功请求数取前五，资料名称仅来自公开同步集合。检索缺口按零命中或证据不足的主题归类。'));
  const content = el('div', 'insight-content', coverage, totals, note, empty, activity, groups, help);
  const root = el('section', 'insights pad',
    el('div', 'insight-heading', el('h2', '', '运营数据'), options),
    el('div', 'actions', message, retry), content);
  let pending, displayed, loading;
  function show(data) {
    const { summary, storage, leaders, daily, coverage: scope } = data;
    const hasTraffic = summary.requests > 0;
    const lists = hasTraffic ? rankings.map(([label, key]) => ranking(label, leaders[key])) : [];
    const storageInfo = storageReport(storage);
    const history = '累计按测试身份与验收特征剔除 ' + number(scope.excluded) + ' 条请求，'
      + number(scope.uncertain) + ' 条来源待确认的记录暂不计入。';
    coverage.textContent = history + (scope.since ? ' 新增指标自 ' + dateTime(scope.since) + ' 起采集。' : '');
    totals.replaceChildren(...counts.map(([label, key]) =>
      el('div', '', el('dt', 'sub', label), el('dd', '', number(summary[key])))));
    const dates = daily.map(day => day.day);
    const range = dates.length > 1 ? dates[0] + ' 至 ' + dates.at(-1) : dates[0];
    note.textContent = range + ' · 仅统计资料操作。内网来源为每日去重数之和，不代表人数。';
    empty.hidden = hasTraffic;
    activity.hidden = !hasTraffic;
    trend.update(hasTraffic ? daily : []);
    quality.replaceChildren(...(hasTraffic ? performanceReport(data) : []));
    groups.replaceChildren(...lists, storageInfo);
    displayed = days;
  }

  async function load() {
    if (loading === days) return;
    loading = days;
    pending?.abort();
    pending = new AbortController();
    const { signal } = pending;
    content.hidden = displayed !== days;
    content.setAttribute('aria-busy', 'true');
    setBusy(retry, true);
    notify(message, '正在读取运营数据…');
    try {
      const data = await api('/admin/insights?days=' + days, { signal });
      if (signal.aborted) return;
      if (data.days !== days || data.daily?.length !== days) throw new Error();
      show(data);
      content.hidden = false;
      if (document.activeElement === retry) options.querySelector(':checked').focus({ preventScroll: true });
      retry.hidden = true;
      notify(message);
    } catch (error) {
      if (signal.aborted) return;
      const reason = error.status === 404 ? '当前服务版本未提供运营数据。' : '运营数据读取失败。';
      notify(message, reason + (content.hidden ? '' : '仍显示上次读取的结果。'), 'error');
      retry.hidden = false;
    } finally {
      if (!signal.aborted) {
        loading = null;
        content.setAttribute('aria-busy', 'false');
        setBusy(retry, false);
      }
    }
  }
  return { root, load, cancel: () => pending?.abort() };
}
