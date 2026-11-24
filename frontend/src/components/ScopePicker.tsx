'use client';

import React, { useEffect, useState } from 'react';
import { searchScopeOptions, type KnowledgeScope, type ScopeOption } from '@/lib/api';

/**
 * Choose which files or workbook batches a question runs over. The list is searched and paged on the
 * server, so it stays usable with thousands of files. Nothing chosen = all data.
 */
export default function ScopePicker({
  value,
  onChange,
}: {
  value: { scope: KnowledgeScope; labels: Record<string, string> };
  onChange: (next: { scope: KnowledgeScope; labels: Record<string, string> }) => void;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const [options, setOptions] = useState<ScopeOption[]>([]);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      searchScopeOptions(q, offset)
        .then((found) => {
          if (cancelled) return;
          setOptions((prev) => (offset === 0 ? found : [...prev, ...found]));
          setMore(found.filter((o) => o.kind === 'file').length === 20);
        })
        .catch(() => undefined);
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [open, q, offset]);

  const chosen = [...value.scope.file_ids, ...value.scope.batch_ids];
  const toggle = (o: ScopeOption) => {
    const key = o.kind === 'file' ? 'file_ids' : 'batch_ids';
    const list = value.scope[key];
    const has = list.includes(o.id);
    const labels = { ...value.labels };
    if (has) delete labels[o.id];
    else labels[o.id] = o.label;
    onChange({
      scope: { ...value.scope, [key]: has ? list.filter((x) => x !== o.id) : [...list, o.id] },
      labels,
    });
  };

  return (
    <div className="text-xs space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-gray-500">نطاق السؤال:</span>
        {chosen.length === 0 ? (
          <span className="px-2 py-0.5 rounded bg-gray-100 text-gray-700">كل البيانات</span>
        ) : (
          chosen.map((id) => (
            <span key={id} dir="auto" className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-blue-50 text-blue-800">
              {value.labels[id] ?? id}
              <button
                type="button"
                aria-label="remove"
                className="text-blue-500 hover:text-blue-800"
                onClick={() =>
                  onChange({
                    scope: {
                      file_ids: value.scope.file_ids.filter((x) => x !== id),
                      batch_ids: value.scope.batch_ids.filter((x) => x !== id),
                    },
                    labels: Object.fromEntries(Object.entries(value.labels).filter(([k]) => k !== id)),
                  })
                }
              >
                ×
              </button>
            </span>
          ))
        )}
        <button type="button" onClick={() => setOpen((o) => !o)} className="text-blue-700 hover:underline">
          {open ? 'إغلاق' : 'اختيار ملفات'}
        </button>
        {chosen.length > 0 && (
          <button
            type="button"
            onClick={() => onChange({ scope: { file_ids: [], batch_ids: [] }, labels: {} })}
            className="text-gray-500 hover:underline"
          >
            كل البيانات
          </button>
        )}
      </div>
      {open && (
        <div className="border border-gray-200 rounded-lg p-2 space-y-2 bg-gray-50/50">
          <input
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setOffset(0);
            }}
            placeholder="ابحث باسم الملف..."
            className="w-full px-3 py-1.5 border rounded-lg"
          />
          <ul className="max-h-56 overflow-auto divide-y">
            {options.map((o) => {
              const on = (o.kind === 'file' ? value.scope.file_ids : value.scope.batch_ids).includes(o.id);
              return (
                <li key={`${o.kind}:${o.id}`}>
                  <label className="flex items-center gap-2 py-1.5 cursor-pointer">
                    <input type="checkbox" checked={on} onChange={() => toggle(o)} />
                    <span dir="auto" className="font-medium text-gray-800">{o.label}</span>
                    <span className="text-gray-400">{o.detail}</span>
                  </label>
                </li>
              );
            })}
            {options.length === 0 && <li className="py-2 text-gray-400">لا توجد ملفات مطابقة.</li>}
          </ul>
          {more && (
            <button type="button" onClick={() => setOffset((x) => x + 20)} className="text-blue-700 hover:underline">
              المزيد
            </button>
          )}
        </div>
      )}
    </div>
  );
}
