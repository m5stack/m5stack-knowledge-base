import { has, person, unique } from './core.js';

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
