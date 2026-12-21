import { has, person, unique } from './core.js';

// A short description of the current grants. Access checks always use the individual scopes.
export function roleName() {
  if (person.guest) return '内网只读';
  if (has('admin.write')) return '管理员';
  if (has('admin.read')) return '审计员';
  if (writable().length) return '协作者';
  if (has('files.read') || has('search') || has('text.read')) return '读者';
  return '待授权';
}

export function writable() {
  if (!has('write')) return [];
  const allowed = unique([
    ...person.write_collections,
    ...person.write_docs.map(d => d.collection),
    ...person.write_prefixes.map(d => d.collection),
  ]);
  return allowed.filter(id => !person.collections || person.collections.some(c => c.id === id && c.channel === 'upload'));
}

export function canEdit(asset) {
  const id = asset.collection;
  return !!asset.doc_key && writable().includes(id) && /\.(md|txt)$/i.test(asset.filename)
    && (person.write_collections.includes(id)
      || person.write_docs.some(d => d.collection === id && d.doc_key === asset.doc_key)
      || person.write_prefixes.some(d => d.collection === id && asset.path?.startsWith(d.prefix)));
}
