'use client';

import React, { useEffect, useState } from 'react';
import { ApiError, apiFetch, listSchemas, type SchemaInfo } from '@/lib/api';

interface FieldDraft {
  field_name: string;
  data_type: string;
  is_required: boolean;
  is_key: boolean;
  precision: string;
  scale: string;
  min_value: string;
  references_schema: string;
  references_field: string;
}

const emptyField = (): FieldDraft => ({
  field_name: '',
  data_type: 'STRING',
  is_required: false,
  is_key: false,
  precision: '',
  scale: '',
  min_value: '',
  references_schema: '',
  references_field: '',
});

export default function SchemasPage() {
  const [schemas, setSchemas] = useState<SchemaInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [fields, setFields] = useState<FieldDraft[]>([emptyField()]);
  const [busy, setBusy] = useState(false);

  const load = () =>
    listSchemas()
      .then(setSchemas)
      .catch((e) => setError(e instanceof ApiError ? e.message : 'Failed to load schemas.'));

  useEffect(() => {
    void load();
  }, []);

  const update = (i: number, patch: Partial<FieldDraft>) =>
    setFields((fs) => fs.map((f, idx) => (idx === i ? { ...f, ...patch } : f)));

  // Fields a reference can point at: every field of the newest version of each existing schema
  const referenceTargets = (schemaName: string): string[] => {
    const versions = (schemas ?? []).filter((s) => s.name === schemaName);
    const latest = versions.sort((a, b) => b.version - a.version)[0];
    return latest ? latest.fields.map((x) => x.field_name) : [];
  };
  const schemaNames = Array.from(new Set((schemas ?? []).map((s) => s.name)));

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    for (const f of fields) {
      if (f.min_value && Number.isNaN(Number(f.min_value))) {
        setError(`'${f.field_name}': minimum must be a number.`);
        return;
      }
      if (Boolean(f.references_schema) !== Boolean(f.references_field)) {
        setError(`'${f.field_name}': choose both the referenced schema and its field, or neither.`);
        return;
      }
    }
    setBusy(true);
    try {
      await apiFetch('/schemas', {
        method: 'POST',
        body: JSON.stringify({
          name,
          fields: fields.map((f) => ({
            field_name: f.field_name,
            data_type: f.data_type,
            is_required: f.is_required || f.is_key,
            is_key: f.is_key,
            precision: f.precision ? Number(f.precision) : null,
            scale: f.scale ? Number(f.scale) : null,
            min_value: f.min_value && ['INTEGER', 'NUMERIC'].includes(f.data_type) ? f.min_value : null,
            references_schema: f.references_schema || null,
            references_field: f.references_schema ? f.references_field || null : null,
          })),
        }),
      });
      setName('');
      setFields([emptyField()]);
      await load();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.status === 403
            ? 'Only administrators can define schemas.'
            : err.message
          : 'Failed to create schema.',
      );
    } finally {
      setBusy(false);
    }
  };

  const input = 'px-2 py-1 border border-gray-300 rounded-lg text-xs';

  return (
    <div className="max-w-5xl mx-auto py-8 px-4 space-y-6">
      <h1 className="text-2xl font-bold text-gray-900">Schemas</h1>

      {error && (
        <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </div>
      )}

      <div className="grid md:grid-cols-2 gap-4">
        {schemas?.map((s) => (
          <div key={s.id} className="p-4 bg-white border border-gray-100 rounded-2xl">
            <div className="font-semibold text-gray-800">
              {s.name} <span className="text-xs text-gray-400">v{s.version}</span>
            </div>
            <ul className="mt-2 text-xs text-gray-600 space-y-0.5">
              {s.fields.map((f) => (
                <li key={f.field_name}>
                  {f.field_name} <span className="text-gray-400">{f.data_type}</span>
                  {f.is_key && <b className="ml-1 text-blue-700">key</b>}
                  {f.is_required && !f.is_key && <b className="ml-1 text-gray-500">required</b>}
                  {f.min_value != null && <span className="ml-1 text-amber-700">≥ {Number(f.min_value)}</span>}
                  {f.references_schema && (
                    <span className="ml-1 text-emerald-700">
                      → {f.references_schema}.{f.references_field}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>

      <form onSubmit={create} className="p-5 bg-white border border-gray-100 rounded-2xl space-y-3">
        <h2 className="text-sm font-bold text-gray-800">Define a new schema</h2>
        <input required placeholder="Schema name" value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-64`} />
        {fields.map((f, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <input
              required
              placeholder="field_name"
              value={f.field_name}
              onChange={(e) => update(i, { field_name: e.target.value })}
              className={input}
            />
            <select value={f.data_type} onChange={(e) => update(i, { data_type: e.target.value })} className={input}>
              {['STRING', 'NUMERIC', 'INTEGER', 'DATE', 'BOOLEAN'].map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
            {f.data_type === 'NUMERIC' && (
              <>
                <input placeholder="precision" value={f.precision} onChange={(e) => update(i, { precision: e.target.value })} className={`${input} w-20`} />
                <input placeholder="scale" value={f.scale} onChange={(e) => update(i, { scale: e.target.value })} className={`${input} w-16`} />
              </>
            )}
            {(f.data_type === 'INTEGER' || f.data_type === 'NUMERIC') && (
              <input
                placeholder="min value"
                title="Smallest allowed value (inclusive)"
                inputMode="decimal"
                value={f.min_value}
                onChange={(e) => update(i, { min_value: e.target.value })}
                className={`${input} w-24`}
              />
            )}
            <select
              value={f.references_schema}
              title="Value must already exist in another schema"
              onChange={(e) => update(i, { references_schema: e.target.value, references_field: '' })}
              className={input}
            >
              <option value="">no reference</option>
              {schemaNames.map((n) => (
                <option key={n} value={n}>
                  must exist in {n}
                </option>
              ))}
            </select>
            {f.references_schema && (
              <select
                value={f.references_field}
                onChange={(e) => update(i, { references_field: e.target.value })}
                className={input}
              >
                <option value="">field…</option>
                {referenceTargets(f.references_schema).map((x) => (
                  <option key={x} value={x}>
                    {x}
                  </option>
                ))}
              </select>
            )}
            <label className="text-xs text-gray-600">
              <input type="checkbox" checked={f.is_required} onChange={(e) => update(i, { is_required: e.target.checked })} /> required
            </label>
            <label className="text-xs text-gray-600">
              <input type="checkbox" checked={f.is_key} onChange={(e) => update(i, { is_key: e.target.checked })} /> key
            </label>
            {fields.length > 1 && (
              <button type="button" onClick={() => setFields((fs) => fs.filter((_, idx) => idx !== i))} className="text-xs text-red-700">
                remove
              </button>
            )}
          </div>
        ))}
        <div className="flex gap-3">
          <button type="button" onClick={() => setFields((fs) => [...fs, emptyField()])} className="px-3 py-1.5 border rounded-lg text-xs font-semibold text-gray-700">
            Add field
          </button>
          <button disabled={busy} className="px-4 py-1.5 bg-blue-600 text-white rounded-lg text-xs font-semibold disabled:opacity-50">
            {busy ? 'Saving…' : 'Create schema'}
          </button>
        </div>
      </form>
    </div>
  );
}
