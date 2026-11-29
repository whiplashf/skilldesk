import { useEffect, useId, useRef, useState } from 'react';
import { api } from '../api/endpoints';
import { describeError } from '../api/client';
import type { AISettings } from '../api/types';
import { useApi } from '../lib/useApi';
import { ErrorState } from './ErrorState';

export const promptClassificationHint = '将标题、正文前 600 字和已有分类名称发送给 AI。';
export const promptOrganizationHint = '将当前标题、最多 3000 字正文和已有分类名称发送给 AI。较长的正文取开头和结尾。';

const actions = {
  skills: { heading: '设置 AI 功能分类', hint: '分类将名称和简介发给此服务。缺少简介时取正文开头，最多 600 字。', save: '保存并开始分类' },
  prompts: { heading: '设置提示词 AI 分类', hint: promptClassificationHint, save: '保存并开始分类' },
  'prompt-draft': { heading: '设置提示词 AI 整理', hint: promptOrganizationHint, save: '保存并整理' },
};

export function AISetup({ kind, onClose, onReady }: { kind: keyof typeof actions; onClose: () => void; onReady: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const settings = useApi(api.aiSettings, []);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  function finish(action: () => void) {
    if (!dialog.current?.open) return;
    dialog.current.close(); action();
  }
  return <dialog className="maintenance-dialog" aria-labelledby={heading} ref={dialog}
    onCancel={event => { event.preventDefault(); finish(onClose); }}>
    <header><h2 id={heading}>{actions[kind].heading}</h2>
      <button className="link-button" type="button" onClick={() => finish(onClose)}>关闭</button></header>
    {settings.state.status === 'ready' ? <TranslationForm current={settings.state.data} action={kind}
      onSaved={saved => { if (saved.enabled) finish(onReady); }} />
      : settings.state.status === 'error' ? <ErrorState message={settings.state.error} onRetry={settings.reload} />
      : <p role="status">正在读取 AI 设置…</p>}
  </dialog>;
}

export function TranslationForm({ current, onSaved, resume = false, action }: {
  current: AISettings; onSaved: (settings: AISettings) => void; resume?: boolean; action?: keyof typeof actions;
}) {
  const required = resume || Boolean(action);
  const [baseUrl, setBaseUrl] = useState(current.baseUrl);
  const [model, setModel] = useState(current.model);
  const [key, setKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  return <form className="settings-form" onSubmit={async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      const saved = await api.saveAI({ baseUrl, model, ...(clearKey || key ? { apiKey: clearKey ? '' : key } : {}) });
      setKey(''); setClearKey(false); setMessage('AI 设置已保存'); onSaved(saved);
    } catch (error) { setMessage(describeError(error)); } finally { setBusy(false); }
  }}>
    <p className="block-note">{action ? actions[action].hint : resume
      ? '翻译时将正文中的文字发给此服务，译文缓存在本机。' : '技能分类、提示词整理和技能正文翻译共用此服务。'}</p>
    <label>兼容 OpenAI 的服务地址{current.baseFromEnv && '（环境变量）'}<input type="url" required={required} disabled={current.baseFromEnv} value={baseUrl} placeholder="http://localhost:11434/v1"
      onChange={e => setBaseUrl(e.target.value)} /></label>
    <label>模型{current.modelFromEnv && '（环境变量）'}<input value={model} required={required} disabled={current.modelFromEnv} placeholder="服务中可用的模型名" onChange={e => setModel(e.target.value)} /></label>
    <label>API 密钥{current.keyFromEnv && '（环境变量）'}<input type="password" value={key} autoComplete="new-password" disabled={current.keyFromEnv || clearKey}
      placeholder={current.hasKey ? '已配置' : '本地服务可留空'} onChange={e => setKey(e.target.value)} /></label>
    {current.hasKey && !current.keyFromEnv && <label className="clear-key"><input type="checkbox" checked={clearKey}
      onChange={e => setClearKey(e.target.checked)} />清除已保存的密钥</label>}
    <div className="form-actions">{!(current.baseFromEnv && current.modelFromEnv && current.keyFromEnv) &&
      <button className="button" disabled={busy || (required && (!baseUrl.trim() || !model.trim()))}>
        {busy ? '正在保存…' : resume ? '保存并翻译这篇' : action ? actions[action].save : '保存 AI 设置'}</button>}
      <span role="status">{message}</span></div>
  </form>;
}

export function TranslationSettings() {
  const settings = useApi(api.aiSettings, [], true);
  return <section className="block"><h2 className="block-title">AI 服务</h2>
    {settings.state.status === 'ready' ? <TranslationForm current={settings.state.data} onSaved={settings.reload} /> :
      settings.state.status === 'error' ? <ErrorState message={settings.state.error} onRetry={settings.reload} /> : <p>正在读取配置…</p>}
  </section>;
}
