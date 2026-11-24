'use client';

import React, { useMemo, useState } from 'react';
import type { JobAnalysis, SheetAnalysis } from '@/lib/api';

const KIND_LABEL: Record<SheetAnalysis['kind'], string> = {
  records: 'Records',
  document: 'Notes (search only)',
  ignored: 'Empty',
};

/**
 * Every table the profiler found in the workbook, with why it was read that way (title rows skipped,
 * two-row header combined, totals left out, hidden sheet ...). This import maps one table; the others
 * can be imported now as their own imports of the same file.
 */
export default function Step3Analyze({
  analysis,
  tableId,
  onTableChange,
  onSplit,
  splitJobs,
  disabled,
}: {
  analysis: JobAnalysis;
  tableId: string;
  onTableChange: (id: string) => void;
  onSplit: (tableIds: string[]) => void;
  splitJobs: { id: string; title: string }[];
  disabled: boolean;
}) {
  const tables = analysis.sheets.filter((s) => s.kind !== 'ignored' || s.headers.length);
  const sheet = tables.find((s) => s.table_id === tableId) ?? tables[0];
  const splitIds = useMemo(() => new Set(analysis.split_table_ids ?? []), [analysis]);
  const others = useMemo(
    () =>
      tables.filter((t) => t.table_id !== sheet?.table_id && t.kind === 'records' && !splitIds.has(t.table_id)),
    [tables, sheet, splitIds],
  );
  const [picked, setPicked] = useState<Set<string>>(
    () => new Set(others.filter((t) => t.selected).map((t) => t.table_id)),
  );
  const isSplit = analysis.preset_table_id !== null;
  const toSplit = [...picked].filter((id) => others.some((o) => o.table_id === id));

  if (!sheet) return <p className="text-sm text-gray-500">The file contains no tables.</p>;

  return (
    <div className="space-y-4">
      <div className="text-sm font-semibold text-gray-800">{analysis.file_name}</div>

      <div className="bg-white border border-gray-200 rounded-xl divide-y">
        {tables.map((t) => {
          const active = t.table_id === sheet.table_id;
          return (
            <div key={t.table_id} className={`p-3 text-xs ${active ? 'bg-blue-50/60' : ''}`}>
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-2 font-medium text-gray-800">
                  <input
                    type="radio"
                    name="table"
                    checked={active}
                    disabled={disabled || isSplit || t.kind !== 'records' || splitIds.has(t.table_id)}
                    onChange={() => onTableChange(t.table_id)}
                  />
                  {t.label || t.sheet_name}
                </label>
                <span className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600">{KIND_LABEL[t.kind]}</span>
                {t.hidden && <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-800">hidden sheet</span>}
                <span className="text-gray-500">
                  {t.headers.length} columns, {t.total_rows.toLocaleString()} data rows
                </span>
                {splitIds.has(t.table_id) && (
                  <span className="ms-auto px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800">
                    has its own import
                  </span>
                )}
                {!active && t.kind === 'records' && !isSplit && !splitIds.has(t.table_id) && (
                  <label className="ms-auto flex items-center gap-1 text-gray-600">
                    <input
                      type="checkbox"
                      checked={picked.has(t.table_id)}
                      disabled={disabled}
                      onChange={(e) =>
                        setPicked((p) => {
                          const n = new Set(p);
                          if (e.target.checked) n.add(t.table_id);
                          else n.delete(t.table_id);
                          return n;
                        })
                      }
                    />
                    also import
                  </label>
                )}
              </div>
              {t.reasons.length > 0 && (
                <ul className="mt-1 ms-6 list-disc text-gray-500 space-y-0.5">
                  {t.reasons.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              )}
            </div>
          );
        })}
      </div>

      {!isSplit && others.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <button
            type="button"
            disabled={disabled || toSplit.length === 0}
            onClick={() => onSplit(toSplit)}
            className="px-3 py-1.5 rounded-lg border border-blue-600 text-blue-700 disabled:opacity-40"
          >
            Import {toSplit.length} other table{toSplit.length === 1 ? '' : 's'} as separate imports
          </button>
          <span className="text-gray-500">This import continues with the selected table.</span>
        </div>
      )}
      {splitJobs.length > 0 && (
        <div className="p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs text-emerald-900 space-y-1">
          <div className="font-semibold">Created as their own imports. Open each to map and approve it:</div>
          {splitJobs.map((j) => (
            <a key={j.id} href={`/import/wizard/${j.id}`} target="_blank" rel="noreferrer" className="block underline">
              {j.title}
            </a>
          ))}
        </div>
      )}

      {analysis.has_formulas && (
        <div className="p-3 bg-amber-50 border border-amber-200 rounded-lg text-xs text-amber-900 space-y-1">
          <div className="font-semibold">
            This workbook contains formulas. Values are the results Excel stored in the file; formulas are
            never executed here.
          </div>
          {analysis.formulas.slice(0, 8).map((f) => (
            <div key={f.cell} className="font-mono">
              {f.cell}: {f.expression} → {f.cached_value ?? 'no stored value'}
            </div>
          ))}
        </div>
      )}

      {sheet.skipped.length > 0 && (
        <p className="text-xs text-gray-500">
          Rows left out of this table:{' '}
          {sheet.skipped
            .slice(0, 10)
            .map((s) => `row ${s.row} (${s.reason})`)
            .join(', ')}
          {sheet.skipped.length > 10 ? ` and ${sheet.skipped.length - 10} more` : ''}
        </p>
      )}

      {sheet.total_rows === 0 ? (
        <p className="p-4 bg-amber-50 border border-amber-200 text-amber-900 rounded-lg text-xs">
          This table has no data rows. Choose another table.
        </p>
      ) : (
        <div className="overflow-x-auto bg-white border border-gray-200 rounded-xl">
          <table className="min-w-full text-xs">
            <thead className="bg-gray-50 text-gray-600">
              <tr>
                {sheet.headers.map((h) => (
                  <th key={h} dir="auto" className="px-3 py-2 text-start font-semibold whitespace-nowrap">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y">
              {sheet.preview_rows.map((row, i) => (
                <tr key={i}>
                  {sheet.headers.map((h) => (
                    <td key={h} dir="auto" className="px-3 py-2 whitespace-nowrap text-gray-700">
                      {row[h] === null || row[h] === undefined ? '' : String(row[h])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="px-3 py-2 text-[11px] text-gray-400">Showing the first {sheet.preview_rows.length} rows.</p>
        </div>
      )}
    </div>
  );
}
