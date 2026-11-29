import { useId, useState } from 'react';
import { api } from '../api/endpoints';
import type { ClassifiedSkill } from '../api/types';
import { skillHash } from '../lib/route';
import { useApi } from '../lib/useApi';
import { ErrorState } from './ErrorState';

interface Props {
  assignments: ClassifiedSkill[];
  classified: number;
  revision: string;
}

function AssignmentList({ items, title }: { items: ClassifiedSkill[]; title: string }) {
  if (!items.length) return <p>暂无已分类的 skill</p>;
  const names = new Set<string>();
  const repeated = new Set<string>();
  for (const item of items) {
    if (names.has(item.name)) repeated.add(item.name);
    names.add(item.name);
  }
  return <ul aria-label={title}>{items.map(item => <li key={item.identity_key}>
    <a href={skillHash(item.identity_key)}>{item.name}
      {repeated.has(item.name) && <small>{item.realpath}</small>}</a>
    <span>{item.category.name}</span>
  </li>)}</ul>;
}

export function SkillClassificationResults({ assignments, classified, revision }: Props) {
  const batch = assignments.length > 0;
  const title = batch ? '本次分类明细' : '全库分类明细';
  const [open, setOpen] = useState(batch);
  const id = useId();
  const library = useApi(api.skillClassifications, [revision], true, open && !batch);
  const items = batch ? assignments : library.state.data?.assignments;
  const count = batch ? assignments.length : classified;

  return <div className="skill-classification-results">
    <button type="button" className="classification-disclosure" aria-expanded={open} aria-controls={id}
      onClick={() => setOpen(!open)}>
      <strong>{title}</strong><span>{count} 项</span>
    </button>
    <div id={id} hidden={!open}>
      {open && items && <AssignmentList items={items} title={title} />}
      {open && !items && library.state.status === 'loading' && <p role="status">正在读取分类明细…</p>}
      {open && !items && library.state.status === 'error' && <ErrorState message={library.state.error} onRetry={library.reload} />}
    </div>
  </div>;
}
