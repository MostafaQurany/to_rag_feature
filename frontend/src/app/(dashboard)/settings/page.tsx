'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  createWebhook,
  deleteWebhook,
  getSystemStatus,
  listDeliveries,
  listWebhooks,
  type SystemStatus,
  type Webhook,
  type WebhookDelivery,
} from '@/lib/api';
import { useSession } from '@/lib/session';

export default function SettingsPage() {
  const { isAdmin, hydrated } = useSession();
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [hooks, setHooks] = useState<Webhook[]>([]);
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([]);
  const [url, setUrl] = useState('');
  const [events, setEvents] = useState<string[]>([]);
  const [newSecret, setNewSecret] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const fetchAll = useCallback(
    () => Promise.all([getSystemStatus(), listWebhooks(), listDeliveries()]),
    [],
  );

  const load = useCallback(async () => {
    try {
      const [s, h, d] = await fetchAll();
      setStatus(s);
      setHooks(h);
      setDeliveries(d);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to load settings.');
    }
  }, [fetchAll]);

  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    (async () => {
      try {
        const [s, h, d] = await fetchAll();
        if (cancelled) return;
        setStatus(s);
        setHooks(h);
        setDeliveries(d);
      } catch (e) {
        if (!cancelled) setError(e instanceof ApiError ? e.message : 'Failed to load settings.');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isAdmin, fetchAll]);

  if (!hydrated) return null;

  if (!isAdmin) {
    return (
      <div className="max-w-3xl mx-auto py-8 px-4">
        <p className="p-4 bg-amber-50 border border-amber-200 text-amber-900 rounded-xl text-sm">
          Settings are available to administrators only.
        </p>
      </div>
    );
  }

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const created = await createWebhook(url, events);
      setNewSecret(created.secret ?? null);
      setUrl('');
      setEvents([]);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Failed to create webhook.');
    }
  };

  const row = (label: string, value: React.ReactNode) => (
    <div className="flex justify-between py-1.5 text-sm">
      <span className="text-gray-500">{label}</span>
      <span className="font-medium text-gray-800">{value}</span>
    </div>
  );

  return (
    <div className="max-w-4xl mx-auto py-8 px-4 space-y-6">
      <h1 className="text-2xl font-bold text-gray-900">Settings</h1>

      {error && (
        <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </div>
      )}

      {status && (
        <section className="p-5 bg-white border border-gray-100 rounded-2xl divide-y">
          {row('Environment', status.app_env)}
          {row('File storage', status.storage_backend)}
          {row('Background tasks', status.task_executor)}
          {row('Embedding model', `${status.embedding_provider} / ${status.embedding_model} (${status.embedding_dimension}d)`)}
          {row('Language model', `${status.llm_provider} / ${status.llm_model}`)}
          {row(
            'Language model reachable',
            status.llm_reachable === null ? 'n/a' : status.llm_reachable ? 'yes' : 'no',
          )}
        </section>
      )}

      <section className="p-5 bg-white border border-gray-100 rounded-2xl space-y-4">
        <h2 className="text-sm font-bold text-gray-800">Outbound webhooks</h2>
        <p className="text-xs text-gray-500">
          Events are signed with HMAC-SHA256 (header <code>X-Signature-SHA256</code>) and retried up to 3 times.
          Each event has a stable id so receivers can ignore duplicates.
        </p>

        {newSecret && (
          <div className="p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs text-emerald-900 break-all">
            Signing secret (shown once): <code>{newSecret}</code>
          </div>
        )}

        <form onSubmit={add} className="flex flex-wrap items-end gap-3">
          <label className="text-xs font-semibold text-gray-600 flex-1 min-w-64">
            Endpoint URL
            <input
              required
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com/hooks/onboarding"
              className="block mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
            />
          </label>
          {status?.supported_webhook_events.map((ev) => (
            <label key={ev} className="text-xs text-gray-600 flex items-center gap-1.5 pb-2">
              <input
                type="checkbox"
                checked={events.includes(ev)}
                onChange={(e) => setEvents((cur) => (e.target.checked ? [...cur, ev] : cur.filter((x) => x !== ev)))}
              />
              {ev}
            </label>
          ))}
          <button
            disabled={events.length === 0}
            className="px-4 py-1.5 bg-blue-600 text-white rounded-lg text-xs font-semibold disabled:opacity-40"
          >
            Add webhook
          </button>
        </form>

        <ul className="divide-y text-sm">
          {hooks.map((h) => (
            <li key={h.id} className="py-2 flex justify-between items-center">
              <span>
                <span className="font-medium text-gray-800">{h.url}</span>
                <span className="block text-[11px] text-gray-400">{h.events.join(', ')}</span>
              </span>
              <button
                onClick={async () => {
                  await deleteWebhook(h.id);
                  await load();
                }}
                className="text-xs text-red-700 hover:underline"
              >
                remove
              </button>
            </li>
          ))}
          {hooks.length === 0 && <li className="py-2 text-xs text-gray-400">No webhooks configured.</li>}
        </ul>
      </section>

      <section className="p-5 bg-white border border-gray-100 rounded-2xl">
        <h2 className="text-sm font-bold text-gray-800 mb-2">Recent deliveries</h2>
        <ul className="divide-y text-xs">
          {deliveries.map((d) => (
            <li key={d.event_id + d.subscription_id} className="py-1.5 flex justify-between">
              <span>{d.event_name}</span>
              <span className={d.status === 'DELIVERED' ? 'text-emerald-700' : 'text-red-700'}>
                {d.status} ({d.attempts} attempts){d.last_error ? ` — ${d.last_error}` : ''}
              </span>
            </li>
          ))}
          {deliveries.length === 0 && <li className="py-1.5 text-gray-400">Nothing delivered yet.</li>}
        </ul>
      </section>
    </div>
  );
}
