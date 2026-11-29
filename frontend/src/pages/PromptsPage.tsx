import { useEffect, useRef, useState } from 'react';
import { api } from '../api/endpoints';
import { ApiError, describeError } from '../api/client';
import type { SavedPrompt } from '../api/types';
import { ActionNotice, type Notice } from '../components/ActionNotice';
import { ClassificationActions } from '../components/ClassificationActions';
import { EmptyState } from '../components/EmptyState';
import { ErrorState } from '../components/ErrorState';
import { PageHeader } from '../components/PageHeader';
import { hasNewPromptDraft, PromptEditor } from '../components/PromptEditor';
import { PromptRow } from '../components/PromptRow';
import { HASH, navigate } from '../lib/route';
import { registerSearchFocus } from '../lib/searchFocus';
import { useApi } from '../lib/useApi';

function groupName(name: string) {
  return name.trim() === '未分类' ? '' : name.trim();
}

export function PromptsPage({ favoritesOnly }: { favoritesOnly: boolean }) {
  const { state, reload, updateData } = useApi(api.prompts, [], true);
  const search = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>();
  const [editor, setEditor] = useState<SavedPrompt | 'new'>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice & { favoriteId?: string }>();
  const [pendingStars, setPendingStars] = useState<Record<string, boolean>>({});
  useEffect(() => registerSearchFocus(() => { search.current?.focus(); search.current?.select(); }), []);
  useEffect(() => {
    window.addEventListener('focus', reload);
    return () => window.removeEventListener('focus', reload);
  }, [reload]);

  const items = state.data?.items ?? [];
  const counts = new Map<string, number>();
  for (const item of items) {
    const name = groupName(item.category);
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  const categories = [...counts.keys()].filter(Boolean).sort((a, b) => a.localeCompare(b, 'zh-CN'));
  const pending = counts.get('') ?? 0;
  const favoriteCount = items.filter(item => item.favorite).length;
  const activeCategory = !favoritesOnly && category !== null && (counts.has(category) || (category === '' && items.length > 0)) ? category : null;
  const term = query.trim().toLowerCase();
  const matches = (item: SavedPrompt) => !term || [item.title, item.category, item.body].some(s => s.toLowerCase().includes(term));
  const results = items.filter(item => (!favoritesOnly || item.favorite)
    && (activeCategory === null || groupName(item.category) === activeCategory) && matches(item));
  const openId = expanded === undefined && results.length === 1 ? results[0]?.id : expanded;
  function openEditor(target: SavedPrompt | 'new') {
    setEditor(target);
    reload();
  }
  function selectCategory(value: string | null) {
    if (favoritesOnly) navigate(HASH.prompts);
    setCategory(value === activeCategory ? null : value); setExpanded(undefined);
  }
  function toggleFavorites() {
    setExpanded(undefined);
    navigate(favoritesOnly ? HASH.prompts : HASH.favoritePrompts);
  }
  function show(item: SavedPrompt) {
    if (favoritesOnly && !item.favorite) selectCategory(null);
    if (activeCategory !== null) setCategory(groupName(item.category));
    if (!matches(item)) setQuery('');
    setExpanded(item.id);
  }
  function saved(item: SavedPrompt) {
    setEditor(undefined); show(item); reload();
    setNotice({ text: '已将「' + item.title + '」保存到仓库' });
  }
  async function setFavorite(item: SavedPrompt, favorite: boolean) {
    if (pendingStars[item.id] !== undefined) return;
    setPendingStars(pending => ({ ...pending, [item.id]: favorite }));
    try {
      const saved = await api.setPromptFavorite(item.id, favorite);
      updateData(book => ({ ...book, items: book.items.map(p => p.id === item.id ? { ...p, favorite: saved.favorite } : p) }));
      if (favorite) setNotice(current => current?.favoriteId === item.id ? undefined : current);
      else setNotice({ favoriteId: item.id, text: '已取消收藏「' + item.title + '」',
        action: { label: '撤销', run: () => void setFavorite(item, true) } });
    } catch (err) {
      setNotice({ favoriteId: item.id, text: describeError(err), error: true,
        action: err instanceof ApiError && err.status === 404 ? undefined : { label: '重试', run: () => void setFavorite(item, favorite) } });
    } finally {
      setPendingStars(pending => { const next = { ...pending }; delete next[item.id]; return next; });
      reload();
    }
  }
  async function restore(item: SavedPrompt, revision: number) {
    setBusy(true);
    try {
      const { body, title, category } = item;
      show(await api.savePrompt(item.id, { body, title, category }, revision));
      setNotice({ text: '已恢复「' + item.title + '」' });
    } catch (err) {
      setNotice({ text: describeError(err), error: true, action: { label: '重试恢复', run: () => void restore(item, revision) } });
    } finally { setBusy(false); reload(); }
  }
  async function remove(item: SavedPrompt) {
    setBusy(true);
    try {
      const { revision } = await api.deletePrompt(item);
      setNotice({ text: '已删除「' + item.title + '」', action: { label: '撤销', run: () => void restore(item, revision) } });
    } catch (err) { setNotice({ text: describeError(err), error: true }); }
    finally { setBusy(false); reload(); }
  }
  return <div className={'prompt-workspace' + (items.length ? '' : ' without-categories')}>
    {items.length > 0 && <aside className="prompt-sidebar" aria-label="提示词分类">
      <h2>分类</h2>
      <div className="prompt-inbox" role="group" aria-label="整理未分类提示词">
        {(pending > 0 || activeCategory === '') && <div className="scope-links prompt-inbox-scope">
          <button type="button" aria-pressed={activeCategory === ''} onClick={() => selectCategory('')}
            title="查看未分类的提示词"><span>未分类</span><small>{pending}</small></button>
        </div>}
        <ClassificationActions kind="prompts" pending={pending} onRefresh={reload} />
      </div>
      <div className="prompt-scopes">
        <div className="scope-links prompt-views" role="group" aria-label="提示词范围">
          <button type="button" aria-pressed={!favoritesOnly && activeCategory === null} onClick={() => selectCategory(null)}>
            <span>全部</span><small>{items.length}</small></button>
          <button type="button" aria-pressed={favoritesOnly} onClick={toggleFavorites}>
            <span><span aria-hidden="true">☆ </span>已收藏</span><small>{favoriteCount}</small></button>
        </div>
        {categories.length > 0 && <div className="scope-links prompt-category-links" role="group" aria-label="按分类查看">
          {categories.map(name => <button type="button" key={name} aria-pressed={activeCategory === name} onClick={() => selectCategory(name)}>
            <span>{name}</span><small>{counts.get(name)}</small></button>)}
        </div>}
      </div>
    </aside>}
    <section className="prompt-content" aria-label="提示词列表"><div className="prompt-sheet">
      <PageHeader title={favoritesOnly ? '已收藏的提示词' : activeCategory === null ? '提示词库' : activeCategory || '未分类'}
        sub={state.data?.catalogUrl && <a href={state.data.catalogUrl} target="_blank" rel="noreferrer">GitHub 提示词目录 ↗</a>}
        aside={<button type="button" className="button prompt-primary" onClick={() => openEditor('new')}>
          {hasNewPromptDraft() ? '继续草稿' : '新建提示词'}</button>} />
      {(items.length > 0 || query) && <div className="prompt-search">
        <label className="search-field"><i className="search-icon" aria-hidden="true" />
          <input ref={search} type="search" aria-label="搜索提示词" placeholder="搜索标题、分类或正文" value={query}
            onChange={e => { setQuery(e.target.value); setExpanded(undefined); }}
            onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); setQuery(''); } }} /><kbd aria-hidden="true">/</kbd></label>
      </div>}
      {notice && <ActionNotice note={notice} busy={busy || (notice.favoriteId !== undefined && pendingStars[notice.favoriteId] !== undefined)}
        close={() => setNotice(undefined)} />}
      {items.length > 0 && <div className="prompt-list-heading">
        <h2 id="recent-prompts-heading">最近添加</h2><span className="pane-count" aria-live="polite">{results.length} 条</span>
      </div>}
      {state.status === 'loading' ? <p role="status">正在读取提示词…</p>
        : state.status === 'error' ? <ErrorState message={state.error} onRetry={reload} />
        : results.length ? <ul className="prompt-list" aria-labelledby="recent-prompts-heading">{results.map(item =>
          <PromptRow key={item.id} item={item} expanded={openId === item.id} showCategory={activeCategory === null}
            pendingFavorite={pendingStars[item.id]} onFavorite={() => void setFavorite(item, !item.favorite)}
            busy={busy} onToggle={() => setExpanded(openId === item.id ? null : item.id)}
            onEdit={() => openEditor(item)} onDelete={() => void remove(item)} />)}</ul>
        : favoritesOnly && !favoriteCount ? <EmptyState title="还没有收藏提示词" hint="点提示词旁的 ☆，下次就能在这里找到它。"
          actionLabel="查看全部提示词" onAction={() => selectCategory(null)} />
        : activeCategory === '' && !pending ? <EmptyState title="所有提示词都已分类"
          actionLabel={term ? '在全部分类中搜索' : '查看全部提示词'} onAction={() => selectCategory(null)} />
        : items.length ? <EmptyState title={favoritesOnly ? '收藏中没有匹配的提示词' : '没有匹配的提示词'} actionLabel="清除搜索" onAction={() => setQuery('')} />
        : <EmptyState title="还没有提示词" hint="点「新建提示词」，粘贴一段想留着下次用的正文。" />}
    </div></section>
    {editor && <PromptEditor item={editor === 'new' ? null : editor} category={activeCategory ?? ''}
      categories={categories} items={items} onClose={() => setEditor(undefined)} onSaved={saved} />}
  </div>;
}
