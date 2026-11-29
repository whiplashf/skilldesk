import { useEffect, useRef, useState } from 'react';
import { ApiError, describeError } from '../api/client';
import { api, type ClassifiedPrompt } from '../api/endpoints';
import { useApi } from '../lib/useApi';
import { ErrorState } from './ErrorState';
import { promptClassificationHint, TranslationForm } from './TranslationSettings';

type Kind = 'skills' | 'prompts';

export function CategorySetup({ kind, onClose, onReady }: { kind: Kind; onClose: () => void; onReady: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const settings = useApi(api.aiSettings, []);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  function finish(action: () => void) {
    if (!dialog.current?.open) return;
    dialog.current.close();
    action();
  }
  return <dialog className="maintenance-dialog" aria-labelledby="category-setup-title" ref={dialog}
    onCancel={event => { event.preventDefault(); finish(onClose); }}>
    <header><h2 id="category-setup-title">{kind === 'prompts' ? '设置提示词 AI 分类' : '设置 AI 功能分类'}</h2>
      <button className="link-button" type="button" onClick={() => finish(onClose)}>关闭</button></header>
    {settings.state.status === 'ready' ? <TranslationForm current={settings.state.data} classify={kind}
      onSaved={saved => { if (saved.enabled) finish(onReady); }} />
      : settings.state.status === 'error' ? <ErrorState message={settings.state.error} onRetry={settings.reload} />
      : <p role="status">正在读取 AI 设置…</p>}
  </dialog>;
}

export function ClassificationActions({ kind, pending, onRefresh }: {
  kind: Kind; pending: number; onRefresh: () => void;
}) {
  const [running, setRunning] = useState(false);
  const [pausing, setPausing] = useState(false);
  const [resumable, setResumable] = useState(false);
  const [undoing, setUndoing] = useState(false);
  const [setup, setSetup] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [errorStatus, setErrorStatus] = useState<number>();
  const [receipts, setReceipts] = useState<ClassifiedPrompt[]>([]);
  const active = useRef(false);
  const working = useRef(false);
  const stop = useRef(false);
  const prompts = kind === 'prompts';
  const unit = prompts ? ' 条' : ' 项';

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; stop.current = true; };
  }, []);

  async function classify() {
    if (working.current) return;
    working.current = true; stop.current = false;
    setRunning(true); setPausing(false); setErrorStatus(undefined); setFeedback('AI 正在按用途分类…');
    const applied = resumable ? [...receipts] : [];
    let done = applied.length;
    if (!resumable && receipts.length) setReceipts([]);
    setResumable(false);
    try {
      while (active.current && !stop.current) {
        const batch = await (prompts ? api.classifyPrompts() : api.classify());
        if (!active.current) return;
        if (batch.applied?.length) {
          applied.push(...batch.applied);
          setReceipts([...applied]);
        }
        done += batch.classified;
        onRefresh();
        const completed = '已完成 ' + done + unit + '分类';
        if (batch.skipped) {
          setFeedback(completed + '，跳过 ' + batch.skipped + ' 条刚被修改或删除的提示词');
          break;
        }
        if (!batch.remaining) {
          const destinations = new Set(applied.map(prompt => prompt.category));
          const names = [...destinations].slice(0, 3).map(name => '「' + name + '」').join('、');
          const detail = names ? '，归入' + names + (destinations.size > 3 ? '等 ' + destinations.size + ' 类' : '') : '';
          setFeedback(done ? completed + detail : prompts ? '所有提示词均已分类' : '所有 skill 均已分类');
          break;
        }
        setResumable(prompts && stop.current);
        setFeedback(stop.current ? '已暂停，' + completed : '已完成 ' + done + unit + '，还有 ' + batch.remaining + unit + '待分类');
      }
    } catch (error) {
      if (!active.current) return;
      setResumable(applied.length > 0);
      if (error instanceof ApiError && error.status === 501) {
        setSetup(true); setFeedback(applied.length ? '已完成 ' + done + unit + '分类，配置 AI 后可继续' : '');
      }
      else { setErrorStatus(error instanceof ApiError ? error.status : 0); setFeedback(describeError(error)); }
      onRefresh();
    } finally {
      working.current = false;
      if (active.current) { setRunning(false); setPausing(false); }
    }
  }

  async function undo() {
    if (working.current || !receipts.length) return;
    working.current = true; setUndoing(true); setErrorStatus(undefined);
    try {
      const { restored, skipped } = await api.undoPromptClassification(receipts.map(({ id, revision }) => ({ id, revision })));
      if (!active.current) return;
      setFeedback('已撤销 ' + restored + ' 条分类' + (skipped ? '，保留了 ' + skipped + ' 条后续改动' : ''));
      setReceipts([]); setResumable(false); onRefresh();
    } catch (error) {
      if (active.current) { setErrorStatus(0); setFeedback(describeError(error)); }
    } finally {
      working.current = false;
      if (active.current) setUndoing(false);
    }
  }
  return <>
    {(pending > 0 || running) && <div className="category-actions">
      {running ? <button className="button" type="button" disabled={pausing} onClick={() => {
        stop.current = true; setPausing(true);
      }}>{pausing ? (prompts ? '正在暂停…' : '将在本批完成后暂停') : '暂停分类'}</button>
        : <button type="button" className="button" disabled={undoing}
          title={prompts ? '整理全库 ' + pending + ' 条未分类提示词，优先沿用已有分类。' + promptClassificationHint : '将名称和简介发给 AI，没有简介时使用正文开头'}
          onClick={() => void classify()}>{prompts ? (resumable ? '继续分类' : 'AI 分类') : 'AI 分类 · 全库 ' + pending + unit + '待处理'}</button>}
    </div>}
    {feedback && <div className="category-feedback"><span role={errorStatus === undefined ? 'status' : 'alert'}>{feedback}</span>
      {errorStatus === 502 && <button type="button" className="link-button" onClick={() => setSetup(true)}>检查 AI 设置</button>}
      {!running && receipts.length > 0 && <button type="button" className="link-button" disabled={undoing}
        onClick={() => void undo()}>{undoing ? '正在撤销…' : '撤销分类'}</button>}
      {!running && <button type="button" className="link-button" disabled={undoing} aria-label="收起分类提示"
        onClick={() => { setFeedback(''); setReceipts([]); setResumable(false); }}>×</button>}
    </div>}
    {setup && <CategorySetup kind={kind} onClose={() => setSetup(false)} onReady={() => { setSetup(false); void classify(); }} />}
  </>;
}
