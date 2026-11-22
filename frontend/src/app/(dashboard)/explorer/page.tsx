'use client';

import React, { useEffect, useState } from 'react';
import {
  ApiError,
  downloadEntitiesCsv,
  listEntities,
  listSchemas,
  type EntityItem,
  type SchemaInfo,
} from '@/lib/api';

const PAGE_SIZE = 25;

export default function ExplorerPage() {
  const [schemas, setSchemas] = useState<SchemaInfo[]>([]);
  const [schemaId, setSchemaId] = useState('');
  const [query, setQuery] = useState('');
  const [applied, setApplied] = useState('');
  const [currentOnly, setCurrentOnly] = useState(true);
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<{ key: string; items: EntityItem[]; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const key = JSON.stringify([schemaId, applied, currentOnly, offset]);
  const loading = result?.key !== key;
  const items = result?.items ?? [];
  const total = result?.total ?? 0;

  useEffect(() => {
    listSchemas()
      .then(setSchemas)
      .catch((e) => setError(e instanceof ApiError ? e.message : 'Failed to load schemas.'));
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const page = await listEntities({
          schema_id: schemaId || undefined,
          q: applied || undefined,
          current_only: currentOnly,
          limit: PAGE_SIZE,
          offset,
        });
        if (cancelled) return;
        setResult({ key, items: page.items, total: page.total });
        setError(null);
      } catch (e) {
        if (!cancelled) {
          setError(e instanceof ApiError ? e.message : 'Failed to load records.');
          setResult({ key, items: [], total: 0 });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [key, schemaId, applied, currentOnly, offset]);

  const columns = Array.from(new Set(items.flatMap((i) => Object.keys(i.attributes))));

  const exportCsv = async () => {
    try {
      await downloadEntitiesCsv(schemaId, applied || undefined);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Export failed.');
    }
  };

  return (
    <div className="max-w-6xl mx-auto py-8 px-4 space-y-5">
      <h1 className="text-2xl font-bold text-gray-900">Data Explorer</h1>

      <form
        className="flex flex-wrap items-end gap-3 bg-white p-4 rounded-2xl border border-gray-100"
        onSubmit={(e) => {
          e.preventDefault();
          setOffset(0);
          setApplied(query.trim());
        }}
      >
        <label className="text-xs font-semibold text-gray-600">
          Schema
          <select
            value={schemaId}
            onChange={(e) => {
              setSchemaId(e.target.value);
              setOffset(0);
            }}
            className="block mt-1 px-2 py-1.5 border border-gray-300 rounded-lg text-xs"
          >
            <option value="">All schemas</option>
            {schemas.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} v{s.version}
              </option>
            ))}
          </select>
        </label>
        <label className="text-xs font-semibold text-gray-600 flex-1 min-w-48">
          Search values
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="block mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
            placeholder="e.g. a contract number or a name"
          />
        </label>
        <label className="text-xs text-gray-600 flex items-center gap-1.5 pb-2">
          <input
            type="checkbox"
            checked={currentOnly}
            onChange={(e) => {
              setCurrentOnly(e.target.checked);
              setOffset(0);
            }}
          />
          Current versions only
        </label>
        <button className="px-4 py-1.5 bg-blue-600 text-white rounded-lg text-xs font-semibold">Search</button>
        <button
          type="button"
          disabled={!schemaId}
          onClick={exportCsv}
          title={schemaId ? 'Download CSV' : 'Choose a schema to export'}
          className="px-4 py-1.5 border rounded-lg text-xs font-semibold text-gray-700 disabled:opacity-40"
        >
          Export CSV
        </button>
      </form>

      {error && (
        <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </div>
      )}

      <div className="bg-white border border-gray-100 rounded-2xl overflow-x-auto">
        <table className="min-w-full text-xs">
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th className="px-3 py-2 text-left font-semibold">Key</th>
              <th className="px-3 py-2 text-left font-semibold">Ver.</th>
              {columns.map((c) => (
                <th key={c} className="px-3 py-2 text-left font-semibold whitespace-nowrap">
                  {c}
                </th>
              ))}
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y">
            {items.map((it) => (
              <React.Fragment key={it.id}>
                <tr className={it.is_current ? '' : 'text-gray-400'}>
                  <td className="px-3 py-2 font-mono">{it.external_key ? it.external_key.slice(0, 8) : '—'}</td>
                  <td className="px-3 py-2">{it.version}</td>
                  {columns.map((c) => (
                    <td key={c} className="px-3 py-2 whitespace-nowrap">
                      {it.attributes[c] === null || it.attributes[c] === undefined ? '' : String(it.attributes[c])}
                    </td>
                  ))}
                  <td className="px-3 py-2 text-right">
                    <button
                      onClick={() => setOpen(open === it.id ? null : it.id)}
                      className="text-blue-700 hover:underline"
                    >
                      source
                    </button>
                  </td>
                </tr>
                {open === it.id && (
                  <tr className="bg-gray-50">
                    <td colSpan={columns.length + 3} className="px-3 py-2 font-mono text-[11px] text-gray-600">
                      {JSON.stringify(it.provenance)}
                    </td>
                  </tr>
                )}
              </React.Fragment>
            ))}
          </tbody>
        </table>
        {!loading && items.length === 0 && (
          <p className="p-6 text-center text-sm text-gray-400">No records found.</p>
        )}
      </div>

      <div className="flex items-center justify-between text-xs text-gray-500">
        <span>
          {total === 0 ? 0 : offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
        </span>
        <div className="flex gap-2">
          <button
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            className="px-3 py-1.5 border rounded-lg disabled:opacity-40"
          >
            Previous
          </button>
          <button
            disabled={offset + PAGE_SIZE >= total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
            className="px-3 py-1.5 border rounded-lg disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>
    </div>
  );
}
