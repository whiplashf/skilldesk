import type { ClassifiedSkill } from '../api/types';
import { skillHash } from '../lib/route';

export function SkillClassificationResults({ items }: { items: ClassifiedSkill[] }) {
  const names = new Set<string>();
  const repeated = new Set<string>();
  for (const item of items) {
    if (names.has(item.name)) repeated.add(item.name);
    names.add(item.name);
  }
  return <ul className="skill-classification-results" aria-label="本次分类变更">{items.map(item => <li key={item.identity_key}>
    <a href={skillHash(item.identity_key)}>{item.name}
      {repeated.has(item.name) && <small>{item.realpath}</small>}</a>
    <span>{item.category.name}</span>
  </li>)}</ul>;
}
