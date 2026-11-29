import { useMemo } from 'react';
import type { SavedPrompt } from '../api/types';
import { duplicatePrompts, indexPromptBodies } from '../lib/promptSimilarity';

export function PromptDuplicates({ body, items, excludeId }: { body: string; items: SavedPrompt[]; excludeId: string }) {
  const index = useMemo(() => indexPromptBodies(items, excludeId), [items, excludeId]);
  const matches = useMemo(() => duplicatePrompts(body, index), [body, index]);
  if (!matches.length) return null;
  return <aside className="prompt-duplicates" aria-label="正文查重">
    <p role="status">库中有 {matches.length} 条相同或高度相似的提示词{matches.length > 3 && '，以下是最接近的 3 条'}</p>
    {matches.slice(0, 3).map(({ item, exact }) => <details key={item.id}>
      <summary><strong>{item.title}</strong><small>{exact ? '正文相同' : '高度相似'}{item.category && ' · ' + item.category}</small></summary>
      <pre>{item.body}</pre>
    </details>)}
  </aside>;
}
