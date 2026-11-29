import type { SavedPrompt } from '../api/types';

// Sørensen–Dice on adjacent character pairs works for Chinese and English without a tokenizer.
const MIN_SIMILARITY = 0.82;

function bodySignature(body: string) {
  const text = body.trim().replace(/\r\n?/g, '\n');
  const folded = text.normalize('NFKC').toLowerCase().replace(/[\s\p{P}]+/gu, '');
  const pairs = new Map<string, number>();
  let previous = '';
  let size = 0;
  for (const character of folded) {
    if (previous) {
      const pair = previous + character;
      pairs.set(pair, (pairs.get(pair) ?? 0) + 1);
      size++;
    }
    previous = character;
  }
  return { text, folded, pairs, size };
}

export function indexPromptBodies(items: SavedPrompt[], excludeId: string) {
  return items.filter(item => item.id !== excludeId).map(item => ({ item, body: bodySignature(item.body) }));
}

function editSimilarity(leftText: string, rightText: string) {
  const left = [...leftText], right = [...rightText];
  const row = Array.from({ length: right.length + 1 }, (_, i) => i);
  for (let i = 0; i < left.length; i++) {
    let diagonal = row[0]!;
    row[0] = i + 1;
    for (let j = 0; j < right.length; j++) {
      const above = row[j + 1]!;
      row[j + 1] = left[i] === right[j] ? diagonal : 1 + Math.min(diagonal, above, row[j]!);
      diagonal = above;
    }
  }
  return 1 - row[right.length]! / Math.max(left.length, right.length);
}

function similarity(a: ReturnType<typeof bodySignature>, b: ReturnType<typeof bodySignature>) {
  if (a.folded && a.folded === b.folded) return 1;
  const total = a.size + b.size;
  const shorter = Math.min(a.size, b.size);
  // A single substitution destroys two pairs in a short instruction. Count edits directly there.
  const longer = Math.max(a.size, b.size);
  if (shorter >= 5 && longer < 32 && (shorter + 1) / (longer + 1) >= MIN_SIMILARITY) {
    const score = editSimilarity(a.folded, b.folded);
    if (score >= MIN_SIMILARITY) return score;
  }
  if (shorter < 7 || 2 * shorter < MIN_SIMILARITY * total) return 0;
  const [small, large] = a.pairs.size <= b.pairs.size ? [a.pairs, b.pairs] : [b.pairs, a.pairs];
  let shared = 0;
  for (const [pair, count] of small) shared += Math.min(count, large.get(pair) ?? 0);
  return 2 * shared / total;
}

export function duplicatePrompts(text: string, index: ReturnType<typeof indexPromptBodies>) {
  const draft = bodySignature(text);
  if (!draft.text) return [];
  const matches = [];
  for (const { item, body } of index) {
    const exact = body.text === draft.text;
    const score = exact ? 1 : similarity(draft, body);
    if (score >= MIN_SIMILARITY) matches.push({ item, exact, score });
  }
  return matches.sort((a, b) => Number(b.exact) - Number(a.exact) || b.score - a.score);
}
