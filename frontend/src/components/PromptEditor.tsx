import { useEffect, useRef, useState } from 'react';
import { ApiError, describeError } from '../api/client';
import { api } from '../api/endpoints';
import type { PromptText, SavedPrompt } from '../api/types';
import { usePromptSuggestion } from '../lib/usePromptSuggestion';
import { PromptDuplicates } from './PromptDuplicates';
import { AISetup, promptOrganizationHint } from './TranslationSettings';

type Draft = PromptText & { id: string; revision: number };
const prefix = 'skilldesk.prompt-draft.';
const sessionDrafts = new Map<string, Draft>();

function readDraft(key: string): Draft | undefined {
  if (sessionDrafts.has(key)) return sessionDrafts.get(key);
  try {
    const value = JSON.parse(sessionStorage.getItem(prefix + key) ?? 'null');
    if (value && /^[0-9a-f]{32}$/.test(value.id) && Number.isSafeInteger(value.revision) && value.revision >= 0
      && ['body', 'title', 'category'].every(field => typeof value[field] === 'string')) return value;
  } catch { /* Storage may be unavailable in private browsing. */ }
}

function keepDraft(key: string, value?: Draft) {
  if (value) sessionDrafts.set(key, value);
  else sessionDrafts.delete(key);
  try {
    if (value) sessionStorage.setItem(prefix + key, JSON.stringify(value));
    else sessionStorage.removeItem(prefix + key);
  } catch { /* The in-memory draft stays available in this tab. */ }
}

function makeId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}

export function hasNewPromptDraft() { return Boolean(readDraft('new')); }

interface Props {
  item: SavedPrompt | null;
  category: string;
  categories: string[];
  items: SavedPrompt[];
  onClose: () => void;
  onSaved: (item: SavedPrompt) => void;
}

export function PromptEditor({ item, category, categories, items, onClose, onSaved }: Props) {
  const key = item?.id ?? 'new';
  const [base] = useState<Draft>(() => item ?? { id: makeId(), revision: 0, body: '', title: '', category });
  const [draft, setDraft] = useState(() => readDraft(key) ?? base);
  const dirty = draft.body !== base.body || draft.title !== base.title || draft.category !== base.category;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [candidate, setCandidate] = useState<string>();
  const [previousTitle, setPreviousTitle] = useState<string>();
  const [previousCategory, setPreviousCategory] = useState<string>();
  const [setup, setSetup] = useState(false);
  const categoryEdited = useRef(false);
  const ai = usePromptSuggestion(
    signal => api.organizePrompt({ title: draft.title, body: draft.body }, signal),
    result => {
      setCandidate(result.title);
      if (!categoryEdited.current) {
        if (result.category === draft.category) setPreviousCategory(previous => previous ?? draft.category);
        else {
          setPreviousCategory(draft.category);
          writeField('category', result.category);
        }
      }
    }, () => setSetup(true));
  const dialog = useRef<HTMLDialogElement>(null);
  const body = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal(); body.current?.focus();
    return () => node?.close();
  }, []);
  function writeField(field: keyof PromptText, value: string) {
    const next = { ...draft, [field]: value };
    setDraft(next);
    keepDraft(key, next);
  }
  function change(field: keyof PromptText, value: string) {
    if (field === 'category') {
      categoryEdited.current = true;
      setPreviousCategory(undefined);
    } else {
      ai.cancel();
      setCandidate(undefined);
      if (field === 'title') setPreviousTitle(undefined);
      if (previousCategory === draft.category) setPreviousCategory(undefined);
    }
    writeField(field, value);
  }
  function organize() {
    if (busy || ai.pending || !draft.body.trim()) return;
    categoryEdited.current = false;
    void ai.run();
  }
  function close(discard = false) {
    ai.cancel();
    if (discard || !dirty) keepDraft(key);
    onClose();
  }
  async function save(asCopy = false) {
    if (busy || !draft.body.trim()) return;
    ai.cancel();
    setBusy(true); setError('');
    try {
      const pending = asCopy ? { ...draft, id: makeId(), revision: 0 } : draft;
      if (asCopy) { setDraft(pending); keepDraft(key, pending); setConflict(false); }
      const { id, revision, title, category, body } = pending;
      const saved = await api.savePrompt(id, { title, category, body }, revision);
      keepDraft(key);
      onSaved(saved);
    } catch (err) {
      setError(describeError(err));
      if (err instanceof ApiError && err.status === 409) setConflict(true);
    } finally { setBusy(false); }
  }
  return <><dialog ref={dialog} className="prompt-dialog" aria-labelledby="prompt-editor-title"
    onCancel={e => { e.preventDefault(); if (!busy) close(); }}>
    <form className="prompt-form" onSubmit={e => { e.preventDefault(); void save(conflict); }}>
      <h2 id="prompt-editor-title">{item ? '编辑提示词' : '新建提示词'}</h2>
      <label>提示词正文<textarea ref={body} required disabled={busy} rows={9} maxLength={200000} value={draft.body}
        placeholder="粘贴或写下要反复使用的提示词…" onChange={e => change('body', e.target.value)} /></label>
      {draft.body.trim() && (!item || draft.body !== base.body) &&
        <PromptDuplicates body={draft.body} items={items} excludeId={draft.id} />}
      {draft.body.trim() && <div className="prompt-organize">
        <button type="button" className="button" disabled={busy} title={promptOrganizationHint}
          onClick={ai.pending ? ai.cancel : organize}>{ai.pending ? '取消整理' : 'AI 整理标题和分类'}</button>
        {ai.pending && <span role="status">正在推荐标题并分类…</span>}
        {ai.error && <><span role="alert">{ai.error.message}</span>
          {ai.error.status === 502 && <button type="button" className="link-button" onClick={() => setSetup(true)}>检查 AI 设置</button>}</>}
      </div>}
      <div className="prompt-fields">
        <div className="prompt-field">
          <label htmlFor="prompt-title">标题</label>
          <input id="prompt-title" disabled={busy} maxLength={120} placeholder="留空时使用正文首行"
            value={draft.title} onChange={e => change('title', e.target.value)} />
          {candidate && (candidate !== draft.title.trim() || previousTitle === undefined) && <div className="prompt-suggestion">
            {candidate === draft.title.trim() ? <span role="status">AI 建议保留当前标题</span> : <>
              <span role="status">建议标题「{candidate}」</span>
              <button type="button" className="link-button" disabled={busy} onClick={() => {
                ai.cancel(); setPreviousTitle(draft.title); writeField('title', candidate);
              }}>采用标题</button></>}
          </div>}
          {previousTitle !== undefined && <div className="prompt-suggestion"><span role="status">已采用 AI 标题</span>
            <button type="button" className="link-button" disabled={busy} onClick={() => {
              ai.cancel(); writeField('title', previousTitle); setPreviousTitle(undefined);
            }}>撤销标题</button></div>}
        </div>
        <div className="prompt-field">
          <label htmlFor="prompt-category">分类</label>
          <input id="prompt-category" disabled={busy} maxLength={80} list={categories.length ? 'prompt-categories' : undefined}
            placeholder="选择或输入分类" value={draft.category} onChange={e => change('category', e.target.value)} />
          {previousCategory !== undefined && <div className="prompt-suggestion">
            {previousCategory === draft.category ? <span role="status">AI 建议保留当前分类</span> : <>
              <span role="status">已自动归入「{draft.category}」</span>
              <button type="button" className="link-button" disabled={busy}
                onClick={() => change('category', previousCategory)}>撤销分类</button></>}
          </div>}
        </div>
        {categories.length > 0 && <datalist id="prompt-categories">{categories.map(name => <option key={name} value={name} />)}</datalist>}
      </div>
      {error && <p className="action-message" role="alert">{error}{conflict && '。可以将当前草稿另存为副本。'}</p>}
      <p className="prompt-save-location">保存到仓库的 <code>prompts/</code>，随项目一起提交和推送。</p>
      <div className="prompt-form-actions">
        {dirty && <button type="button" className="link-button discard-draft" disabled={busy} onClick={() => close(true)}>放弃修改</button>}
        <button type="button" className="button" disabled={busy} onClick={() => close()}>{dirty ? '稍后继续' : '取消'}</button>
        <button className="button prompt-primary" disabled={busy || !draft.body.trim() || (Boolean(item) && !dirty && !conflict)}>
          {busy ? '正在保存…' : conflict ? '另存为副本' : item && item.id !== draft.id ? '保存副本' : '保存提示词'}</button>
      </div>
    </form>
  </dialog>
    {setup && <AISetup kind="prompt-draft" onClose={() => setSetup(false)}
      onReady={() => { setSetup(false); organize(); }} />}
  </>;
}
