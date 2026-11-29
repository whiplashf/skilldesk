import { useEffect, useRef, useState } from 'react';
import { ApiError, describeError } from '../api/client';
import { api } from '../api/endpoints';
import type { PromptText, SavedPrompt } from '../api/types';
import { usePromptSuggestion } from '../lib/usePromptSuggestion';
import { PromptDuplicates } from './PromptDuplicates';
import { AISetup, promptClassificationHint, promptTitleHint } from './TranslationSettings';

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
  const [categoryNote, setCategoryNote] = useState('');
  const [previousCategory, setPreviousCategory] = useState<string>();
  const [setup, setSetup] = useState<'title' | 'category'>();
  const fields = { title: draft.title, body: draft.body };
  const titleAI = usePromptSuggestion(async signal => (await api.suggestPromptTitle(fields, signal)).title,
    setCandidate, () => setSetup(current => current ?? 'title'));
  const categoryAI = usePromptSuggestion(async signal => (await api.suggestPromptCategory(fields, signal)).category,
    name => {
      if (name === draft.category) setCategoryNote('AI 也建议使用当前分类');
      else {
        setPreviousCategory(draft.category); writeField('category', name);
        setCategoryNote('建议使用「' + name + '」，保存后生效');
      }
    }, () => setSetup(current => current ?? 'category'));
  const dialog = useRef<HTMLDialogElement>(null);
  const body = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal(); body.current?.focus();
    return () => node?.close();
  }, []);
  function cancelTitle() {
    titleAI.cancel(); setCandidate(undefined); setPreviousTitle(undefined);
  }
  function cancelCategory() {
    categoryAI.cancel(); setCategoryNote(''); setPreviousCategory(undefined);
  }
  function writeField(field: keyof PromptText, value: string) {
    const next = { ...draft, [field]: value };
    setDraft(next);
    keepDraft(key, next);
  }
  function change(field: keyof PromptText, value: string) {
    if (field !== 'category') cancelTitle();
    cancelCategory();
    writeField(field, value);
  }
  function suggest(field: 'title' | 'category') {
    if (busy || !draft.body.trim()) return;
    if (field === 'title') { cancelTitle(); void titleAI.run(); }
    else { cancelCategory(); void categoryAI.run(); }
  }
  function close(discard = false) {
    if (discard || !dirty) keepDraft(key);
    onClose();
  }
  async function save(asCopy = false) {
    if (busy || !draft.body.trim()) return;
    cancelTitle(); cancelCategory();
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
      <div className="prompt-fields">
        <div className="prompt-field">
          <div className="prompt-field-label"><label htmlFor="prompt-title">标题</label>
            {draft.body.trim() && <button type="button" className="button" disabled={busy} title={promptTitleHint}
              onClick={titleAI.pending ? cancelTitle : () => suggest('title')}>{titleAI.pending ? '取消拟标题' : 'AI 拟标题'}</button>}</div>
          <input id="prompt-title" disabled={busy} maxLength={120} placeholder="留空时使用正文首行"
            value={draft.title} onChange={e => change('title', e.target.value)} />
          {titleAI.pending && <span role="status" className="prompt-suggestion">AI 正在拟标题…</span>}
          {candidate && <div className="prompt-suggestion">
            {candidate === draft.title.trim() ? <span role="status">AI 建议保留当前标题</span> : <>
              <span role="status">建议标题「{candidate}」</span>
              <button type="button" className="link-button" onClick={() => {
                change('title', candidate); setPreviousTitle(draft.title);
              }}>采用标题</button></>}
          </div>}
          {previousTitle !== undefined && <div className="prompt-suggestion"><span role="status">已采用 AI 标题</span>
            <button type="button" className="link-button" onClick={() => change('title', previousTitle)}>撤销标题</button></div>}
          {titleAI.error && <div className="prompt-suggestion"><span role="alert">{titleAI.error.message}</span>
            {titleAI.error.status === 502 && <button type="button" className="link-button" onClick={() => setSetup('title')}>检查 AI 设置</button>}</div>}
        </div>
        <div className="prompt-field">
          <div className="prompt-field-label"><label htmlFor="prompt-category">分类</label>
            {draft.body.trim() && <button type="button" className="button" disabled={busy}
              title={promptClassificationHint} onClick={categoryAI.pending ? cancelCategory : () => suggest('category')}>
              {categoryAI.pending ? '取消建议' : 'AI 建议分类'}</button>}</div>
          <input id="prompt-category" disabled={busy} maxLength={80} list={categories.length ? 'prompt-categories' : undefined}
            placeholder="选择或输入分类" value={draft.category} onChange={e => change('category', e.target.value)} />
        </div>
        {categories.length > 0 && <datalist id="prompt-categories">{categories.map(name => <option key={name} value={name} />)}</datalist>}
      </div>
      {(categoryAI.pending || categoryNote || categoryAI.error) && <div className="prompt-suggestion">
        <span role={categoryAI.error ? 'alert' : 'status'}>{categoryAI.pending ? 'AI 正在建议分类…' : categoryAI.error?.message ?? categoryNote}</span>
        {previousCategory !== undefined && <button type="button" className="link-button"
          onClick={() => change('category', previousCategory)}>撤销建议</button>}
        {categoryAI.error?.status === 502 && <button type="button" className="link-button" onClick={() => setSetup('category')}>检查 AI 设置</button>}
      </div>}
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
    {setup && <AISetup kind={setup === 'title' ? 'prompt-title' : 'prompts'} onClose={() => setSetup(undefined)}
      onReady={() => { setSetup(undefined); suggest(setup); }} />}
  </>;
}
