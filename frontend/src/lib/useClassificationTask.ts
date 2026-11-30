import { useEffect, useRef, useState } from 'react';
import { describeError, isAbortError } from '../api/client';
import { api, type ClassificationReceipt } from '../api/endpoints';
import type { ClassificationKind, ClassificationTask } from '../api/types';

/**
 * Poll the server-owned classification task. Unmounting only stops polling:
 * it never pauses the task, because another tab may still be showing it.
 */
export function useClassificationTask(kind: ClassificationKind, hasPending: boolean) {
  const [task, setTask] = useState<ClassificationTask | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [pollError, setPollError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const latest = useRef<ClassificationTask | null>(null);
  const mutations = useRef(0);
  const pollKey = task ? `${task.id}:${task.status}` : '';

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    let controller: AbortController | undefined;
    let fetching = false;

    const clearTimer = () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
    };
    const active = () => latest.current?.status === 'running' || latest.current?.status === 'pausing';
    const schedule = (retry: boolean) => {
      if (cancelled || document.visibilityState === 'hidden') return;
      const again = retry || latest.current !== null || hasPending;
      if (again) timer = window.setTimeout(() => void tick(), active() ? 1000 : 5000);
    };
    const tick = async () => {
      clearTimer();
      if (cancelled || fetching || document.visibilityState === 'hidden') return;
      fetching = true;
      const current = new AbortController();
      const beforeFetch = mutations.current;
      let retry = false;
      controller = current;
      try {
        const response = await api.classificationTask(kind, current.signal);
        if (cancelled || beforeFetch !== mutations.current) return;
        latest.current = response.task;
        setTask(response.task);
        setLoaded(true);
        setPollError(undefined);
      } catch (error) {
        if (cancelled) return;
        retry = true;
        if (isAbortError(error)) return;
        setPollError(describeError(error));
        setLoaded(true);
      } finally {
        if (controller === current) controller = undefined;
        fetching = false;
        schedule(retry);
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        void tick();
      } else {
        clearTimer();
        controller?.abort();
      }
    };
    const onFocus = () => {
      if (document.visibilityState === 'visible') void tick();
    };

    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('focus', onFocus);
    void tick();
    return () => {
      cancelled = true;
      clearTimer();
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('focus', onFocus);
    };
  }, [kind, hasPending, pollKey]);

  async function change<T extends { task: ClassificationTask }>(request: () => Promise<T>) {
    setBusy(true);
    try {
      const response = await request();
      mutations.current += 1;
      latest.current = response.task;
      setTask(response.task);
      setLoaded(true);
      setPollError(undefined);
      return response;
    } finally {
      setBusy(false);
    }
  }

  return {
    task, loaded, pollError, busy,
    start: () => change(() => api.startClassification(kind)),
    pause: () => change(() => api.pauseClassification(kind)),
    undo: (id: string, receipts: ClassificationReceipt[]) => change(() => api.undoPromptClassification(id, receipts)),
  };
}
