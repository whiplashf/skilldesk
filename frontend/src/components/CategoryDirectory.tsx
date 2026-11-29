import type { CategoryGroup } from '../api/types';
import { ClassificationActions } from './ClassificationActions';

interface Props {
  groups: CategoryGroup[];
  selected: string;
  pending: number;
  classified: number;
  revision: string;
  onSelect: (key: string) => void;
  onRefresh: () => void;
}

export function CategoryDirectory({ groups, selected, pending, classified, revision, onSelect, onRefresh }: Props) {
  const all = groups.reduce((sum, group) => sum + group.count, 0);
  const options = [{ key: '', name: '全部功能', count: all }, ...groups];
  if (selected && !groups.some(group => group.key === selected)) options.push({ key: selected, name: '当前分类', count: 0 });
  return <section className="category-panel" aria-label="功能分类">
    <div className="category-heading"><h3>功能分类</h3>
      <select aria-label="按功能筛选" value={selected} onChange={e => onSelect(e.target.value)}>
        {options.map(group => <option key={group.key} value={group.key}>{group.name}（{group.count}）</option>)}
      </select>
    </div>
    <ClassificationActions kind="skills" pending={pending} classified={classified} revision={revision} onRefresh={onRefresh} />
    <div className="category-options" role="group" aria-label="按功能筛选">
      {options.map(group => <button type="button" key={group.key} aria-pressed={selected === group.key}
        onClick={() => onSelect(selected === group.key ? '' : group.key)}>
        <span>{group.name}</span><small>{group.count}</small></button>)}
    </div>
  </section>;
}
