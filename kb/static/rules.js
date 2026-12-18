import { api, button, canReadFile, compact, dialog, el, field, has, heading, info, input,
  notify, person, run, select, status, unique } from './core.js';
import { openAsset } from './original.js';

const levels = { must: '必须', must_not: '禁止', should: '建议' };
const names = { repos: '仓库', branches: '分支', actions: '操作', paths: '变更路径' };
const lines = value => unique(value.split('\n').map(s => s.trim()).filter(Boolean));
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
export const canQueryRules = () => has('search') && person.search_collections.includes('rules');

function multiline(name, placeholder, rows = 3) {
  return Object.assign(el('textarea'), { name, placeholder, rows, spellcheck: false });
}
function required(control) {
  control.required = true;
  return control;
}

function ruleView(rule, navigate) {
  const c = rule.citation;
  const actions = el('div', 'actions');
  if (c.links?.original && canReadFile('rules')) {
    actions.append(button('查看原件', () => openAsset(c.asset_id, navigate), 'text', 'file'));
  }
  const checks = [
    rule.stale && '已到复审日期',
    rule.conflicts_with.length > 0 && '冲突规则　' + rule.conflicts_with.join('、'),
  ].filter(Boolean);
  return el('article', 'evidence rule',
    el('p', 'sub', compact([rule.rule_id, '修订 ' + rule.revision, '优先级 ' + rule.priority])),
    el('h3', '', el('span', 'rule-level', levels[rule.severity]), '　', rule.statement),
    checks.length > 0 && el('p', 'notice warn', compact(checks)),
    el('p', '', '命中路径　', rule.matched_paths.join('、')),
    el('footer', 'source', el('details', 'citation',
      el('summary', '', compact(['负责人 ' + rule.owner, '复审日 ' + rule.review_at, '查看引用'])),
      info([['文档标识', c.doc_id], ['原件标识', c.asset_id], ['路径', c.path], ['SHA-256', c.sha256]])), actions));
}

function queryPanel(navigate) {
  const message = status();
  const results = el('div');
  const repo = required(input('repo', '组织/仓库'));
  const branch = required(input('branch', '目标分支'));
  const action = required(input('action', '例如 commit'));
  const date = required(input('as_of', '', 'date'));
  date.value = today();
  const paths = required(multiline('paths', '填写实际变更的相对路径，每行一项'));
  const submit = button('查询规则', null, 'primary', 'search');
  const fields = el('fieldset', 'form-fields', el('div', 'form-grid',
    field('仓库', repo), field('分支', branch), field('操作', action), field('查询日期', date)),
    field('变更路径', paths));
  const form = el('form', 'entry pad', fields, el('div', 'actions', submit), message);
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(submit, message, '正在匹配适用规则…', async () => {
      results.replaceChildren();
      const query = new URLSearchParams({ repo: repo.value.trim(), branch: branch.value.trim(),
        action: action.value.trim(), as_of: date.value });
      const targets = lines(paths.value);
      if (!targets.length) throw new Error('请填写至少一条变更路径。');
      for (const target of targets) query.append('paths', target);
      fields.disabled = true;
      try {
        const data = await api('/rules?' + query);
        if (data.outcome === 'not_found') {
          notify(message, '此范围未命中规则。请核对仓库、操作、分支、日期与路径。');
        } else {
          const conflict = data.outcome === 'conflict';
          notify(message, conflict ? '有冲突条款，请联系负责人确认。' : `共 ${data.total} 条适用规则。`, conflict ? 'warn' : '');
          results.replaceChildren(...data.results.map(rule => ruleView(rule, navigate)));
        }
      } finally {
        fields.disabled = false;
      }
    });
  });
  function clear() {
    results.replaceChildren();
    notify(message);
  }
  form.addEventListener('input', clear);
  return { root: el('div', '', form, results), clear };
}

function publicationPanel(published) {
  const message = status();
  const key = required(input('rule_id', '稳定的规则标识'));
  const revision = input('expected_revision', '新建留空，更新必填', 'number');
  revision.min = 1;
  const owner = required(input('owner'));
  const level = select('severity', Object.entries(levels));
  const priority = required(input('priority', '', 'number'));
  priority.value = '0';
  const start = required(input('effective_from', '', 'date'));
  start.value = today();
  const end = input('effective_to', '', 'date');
  const review = required(input('review_at', '', 'date'));
  const state = select('status', [['active', '生效'], ['retired', '退役']]);
  const statement = required(multiline('statement', '填写要求或禁止的行为，最多 256 个字符'));
  statement.maxLength = 256;
  const title = input('title', '可选');
  const constraint = input('constraint_id', '用于核对相同约束的正反条款');
  const conflicts = multiline('conflicts_with', '每行一个规则标识');
  const scope = {};
  for (const name of Object.keys(names)) scope[name] = required(multiline(name, '每行一项', 2));
  const submit = button('核对并发布', null, 'primary');
  const fields = el('fieldset', 'form-fields',
    el('div', 'form-grid', field('规则标识', key), field('基准修订号', revision),
      field('负责人', owner), field('状态', state)),
    field('规则内容', statement),
    el('div', 'form-grid', field('约束程度', level), field('优先级', priority), field('生效日', start),
      field('截止日（不含当日）', end), field('复审日', review)),
    el('h3', '', '适用范围'),
    el('p', 'sub', '每行填写一项。* 匹配单段名称，** 可跨目录，? 匹配一个字符。'),
    el('div', 'form-grid', ...Object.entries(scope).map(([name, control]) => field(names[name], control))),
    el('details', 'extra', el('summary', '', '标题和冲突关系'),
      el('div', 'form-grid', field('标题', title), field('约束标识', constraint), field('冲突规则', conflicts))));
  const form = el('form', 'pad entry', fields, message, el('div', 'actions', submit));
  form.addEventListener('submit', event => {
    event.preventDefault();
    const target = Object.fromEntries(Object.entries(scope).map(([name, control]) => [name, lines(control.value)]));
    const body = {
      rule_id: key.value.trim(), expected_revision: Number(revision.value),
      owner: owner.value.trim(), statement: statement.value.trim(), severity: level.value,
      priority: Number(priority.value), effective_from: start.value, effective_to: end.value || null,
      review_at: review.value, status: state.value, scope: target, conflicts_with: lines(conflicts.value),
    };
    if (title.value.trim()) body.title = title.value.trim();
    if (constraint.value.trim()) body.constraint_id = constraint.value.trim();
    if (Object.values(target).some(values => !values.length)) return notify(message, '请完整填写适用范围。', 'error');
    if (end.value && end.value <= start.value) return notify(message, '截止日须晚于生效日。', 'error');
    if (body.status === 'retired' && !body.expected_revision) return notify(message, '退役已有规则需填写基准修订号。', 'error');

    const { panel, content } = dialog('核对规则发布范围');
    const response = status();
    const confirm = button('确认发布', () => run(confirm, response, '正在发布…', async () => {
      fields.disabled = submit.disabled = true;
      try {
        const receipt = await api('/admin/rules', { method: 'POST', body });
        revision.value = receipt.revision;
        published();
        panel.close();
        const verb = receipt.status === 'unchanged' ? '内容未变' : '已发布';
        notify(message, `${verb}　${receipt.rule_id} · 修订 ${receipt.revision}`, 'success');
      } catch (error) {
        if (!panel.open) notify(message, error.message, 'error');
        throw error;
      } finally {
        fields.disabled = submit.disabled = false;
      }
    }), 'primary');
    content.append(info([
      ['规则', body.rule_id], ['状态', body.status === 'retired' ? '退役' : '生效'],
      ['基准修订', body.expected_revision || '新增'], ['要求', compact([levels[body.severity], body.statement])],
      ['负责人', body.owner], ['生效日', body.effective_from], ['截止日', body.effective_to || '无上限'],
      ['复审日', body.review_at], ['优先级', body.priority],
      ...Object.entries(target).map(([name, values]) => [names[name], values.join('、')]),
      ['约束标识', body.constraint_id], ['冲突规则', body.conflicts_with.join('、')],
    ]), response, el('div', 'actions', button('返回编辑', () => panel.close()), confirm));
  });
  key.addEventListener('input', () => { revision.value = ''; });
  form.addEventListener('input', () => notify(message));
  return form;
}

export function ruleWorkspace(navigate) {
  const query = canQueryRules() ? queryPanel(navigate) : null;
  const publish = has('admin.write') ? publicationPanel(() => query?.clear()) : null;
  const subtitle = query ? '按仓库、分支、操作和变更路径核对指定日期的适用规则。' : '按基准修订号发布或退役规则。';
  const root = el('section', '', heading('规则', subtitle));
  const body = el('section', 'panel');
  if (query && publish) {
    const lookup = button('适用规则', () => switchTab(false), 'section-button');
    const issue = button('发布规则', () => switchTab(true), 'section-button');
    function switchTab(write) {
      query.root.hidden = write;
      publish.hidden = !write;
      const [active, inactive] = write ? [issue, lookup] : [lookup, issue];
      active.setAttribute('aria-current', 'page');
      inactive.removeAttribute('aria-current');
    }
    switchTab(false);
    body.append(el('div', 'subnav', lookup, issue));
  }
  if (query) body.append(query.root);
  if (publish) body.append(publish);
  root.append(body);
  return { root };
}
