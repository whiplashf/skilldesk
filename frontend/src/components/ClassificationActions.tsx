import { useEffect, useRef, useState } from 'react';
import { ApiError, describeError } from '../api/client';
import type { ClassificationKind, ClassificationTask } from '../api/types';
import { useClassificationTask } from '../lib/useClassificationTask';
import { SkillClassificationResults } from './SkillClassificationResults';
import { AISetup, promptClassificationHint } from './TranslationSettings';

function categoryNames(task: ClassificationTask): string {
  return task.recentCategories
    .slice(0, 3)
    .map(category => '「' + category.name + '」')
    .join('、');
}

function pausedText(task: ClassificationTask, prompts: boolean): string {
  const done = prompts ? '已暂停，已完成 ' + task.classified + ' 条分类' : '已暂停，已归类 ' + task.classified + ' 个 skill';
  const left = task.remaining ? '，还有 ' + task.remaining + (prompts ? ' 条' : ' 项') + '待分类' : '';
  const skipped = task.reason === 'concurrent_changes' && task.skipped
    ? '，有 ' + task.skipped + ' 条因其他窗口修改或删除被跳过' : '';
  return done + left + skipped;
}

function completedText(task: ClassificationTask, prompts: boolean): string {
  if (prompts) {
    if (!task.classified) return task.skipped ? '本次没有分类变更，跳过 ' + task.skipped + ' 条刚被修改或删除的提示词' : '所有提示词均已分类';
    const names = categoryNames(task);
    const detail = names ? '，归入' + names : '';
    const skipped = task.skipped ? '，跳过 ' + task.skipped + ' 条刚被修改或删除的提示词' : '';
    return '已完成 ' + task.classified + ' 条分类' + detail + skipped;
  }
  return task.classified ? '已归类 ' + task.classified + ' 个 skill' : '本次没有分类变更';
}

function statusText(task: ClassificationTask, prompts: boolean): string {
  switch (task.status) {
    case 'running':
      return 'AI 正在按用途分类… ' + (prompts
        ? '已完成 ' + task.classified + ' 条分类，还有 ' + task.remaining + ' 条待分类'
        : '已归类 ' + task.classified + ' 个 skill，还有 ' + task.remaining + ' 个待分类');
    case 'pausing': return prompts ? '正在暂停…' : '将在本批完成后暂停';
    case 'paused': return pausedText(task, prompts);
    case 'completed': return completedText(task, prompts);
    case 'failed': return task.error || '分类失败，请重试。';
    case 'interrupted': return task.error || '服务重启，分类已中断，点击继续分类可处理剩余项。';
  }
}

export function ClassificationActions({ kind, pending, onRefresh }: {
  kind: ClassificationKind; pending: number; onRefresh: () => void;
}) {
  const prompts = kind === 'prompts';
  const unit = prompts ? ' 条' : ' 项';
  const { task, loaded, pollError, busy, start, pause, undo } = useClassificationTask(kind, pending > 0);
  const [setup, setSetup] = useState(false);
  const setupTrigger = useRef<HTMLElement | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const [undoNotice, setUndoNotice] = useState<{ updatedAt: number; text: string }>();
  const [undoing, setUndoing] = useState(false);
  const [localError, setLocalError] = useState<string>();
  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;
  const progress = useRef('');
  const taskId = task?.id;

  useEffect(() => {
    setLocalError(undefined);
  }, [taskId]);

  useEffect(() => {
    const key = task ? [task.id, task.updatedAt].join(':') : '';
    if (key !== progress.current) {
      progress.current = key;
      refresh.current();
    }
  }, [task]);

  const active = task?.status === 'running' || task?.status === 'pausing';
  const pausing = task?.status === 'pausing';
  const resumable = task != null && ['paused', 'interrupted', 'failed'].includes(task.status);
  const showTask = task != null && (task.id !== dismissed || active);
  const canStart = !active && (pending > 0 || resumable);
  const receipts = task?.applied.filter(receipt => !receipt.undoConsumed) ?? [];
  const canUndo = prompts && !active && receipts.length > 0;

  async function begin() {
    setupTrigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setDismissed(null);
    setUndoNotice(undefined);
    setLocalError(undefined);
    try {
      await start();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 501) setSetup(true);
      else setLocalError(describeError(failure));
    }
  }

  async function pauseTask() {
    setLocalError(undefined);
    try {
      await pause();
    } catch (failure) {
      setLocalError(describeError(failure));
    }
  }

  async function undoBatch() {
    if (!task || !canUndo || busy) return;
    setDismissed(null);
    setUndoing(true);
    setLocalError(undefined);
    try {
      const result = await undo(task.id, receipts.map(({ id, revision }) => ({ id, revision })));
      const text = '已撤销 ' + result.restored + ' 条分类' + (result.skipped ? '，保留了 ' + result.skipped + ' 条后续改动' : '');
      setUndoNotice({ updatedAt: result.task.updatedAt, text });
    } catch (failure) {
      setLocalError(describeError(failure));
    } finally {
      setUndoing(false);
    }
  }

  if (!loaded) {
    return pending > 0
      ? <div className="category-actions"><span role="status">正在读取分类进度…</span></div>
      : null;
  }
  return <>
    {(active || canStart || canUndo) && <div className="category-actions">
      {active && <button type="button" className="button" disabled={pausing || busy} onClick={() => void pauseTask()}>
        {pausing ? (prompts ? '正在暂停…' : '将在本批完成后暂停') : '暂停分类'}</button>}
      {canStart && <button type="button" className="button" disabled={busy}
        title={prompts ? '整理全库 ' + pending + ' 条未分类提示词，优先沿用已有分类。' + promptClassificationHint : '将名称和简介发给 AI，没有简介时使用正文开头'}
        onClick={() => void begin()}>{resumable ? '继续分类' : 'AI 分类'}{!prompts && pending > 0 && ' · 全库 ' + pending + unit + '待处理'}</button>}
      {canUndo && <button type="button" className="link-button" disabled={busy} onClick={() => void undoBatch()}>
        {undoing ? '正在撤销…' : '撤销分类'}</button>}
    </div>}
    {showTask && <div className="category-feedback">
      <span role={task.status === 'failed' ? 'alert' : 'status'}>{statusText(task, prompts)}</span>
      {undoNotice?.updatedAt === task.updatedAt && <span role="status">{undoNotice.text}</span>}
      {!prompts && task.recentCategories.length > 0 && <small>最近归入{categoryNames(task)}</small>}
      {task.status === 'failed' && <button type="button" className="link-button" onClick={event => {
        setupTrigger.current = event.currentTarget;
        setSetup(true);
      }}>检查 AI 设置</button>}
      {!active && <button type="button" className="link-button" disabled={busy} aria-label="收起分类提示"
        onClick={() => setDismissed(task.id)}>×</button>}
      {task.assignments.length > 0 && <SkillClassificationResults items={task.assignments} />}
    </div>}
    {(localError || pollError) && <span role="alert">{localError || '无法读取分类进度，正在重试…'}</span>}
    {setup && <AISetup kind={kind} onClose={() => { setSetup(false); setupTrigger.current?.focus(); }}
      onReady={() => { setSetup(false); void begin(); }} />}
  </>;
}
