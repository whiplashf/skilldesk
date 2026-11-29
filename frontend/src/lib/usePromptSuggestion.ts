import { useEffect, useRef, useState } from 'react';
import { ApiError, describeError } from '../api/client';

export function usePromptSuggestion(load: (signal: AbortSignal) => Promise<string>,
  onResult: (value: string) => void, onSetup: () => void) {
  const controller = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<{ status: number; message: string }>();
  useEffect(() => () => controller.current?.abort(), []);

  function cancel() {
    controller.current?.abort();
    controller.current = null;
    setPending(false); setError(undefined);
  }
  async function run() {
    if (controller.current) return;
    const request = new AbortController();
    controller.current = request;
    setPending(true); setError(undefined);
    try {
      const value = await load(request.signal);
      if (!request.signal.aborted) onResult(value);
    } catch (err) {
      if (request.signal.aborted) return;
      if (err instanceof ApiError && err.status === 501) onSetup();
      else setError({ status: err instanceof ApiError ? err.status : 0, message: describeError(err) });
    } finally {
      if (!request.signal.aborted) { controller.current = null; setPending(false); }
    }
  }
  return { pending, error, run, cancel };
}
