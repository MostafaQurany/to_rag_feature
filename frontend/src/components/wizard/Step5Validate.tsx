'use client';

import React, { useState } from 'react';
import type { JobQuality, StagingRecord } from '@/lib/api';

const STATUS_STYLE: Record<string, string> = {
  VALID: 'bg-emerald-50 text-emerald-700',
  WARNING: 'bg-amber-50 text-amber-800',
  CRITICAL_ERROR: 'bg-red-50 text-red-700',
  EXCLUDED: 'bg-gray-100 text-gray-500',
};

function cellText(v: unknown): string {
  return v === null || v === undefined ? '' : String(v);
}

/** The value a rule rejected (normalized payload is null for it); empty when none. */
function rejectedValue(rec: StagingRecord, field: string): unknown {
  return rec.validation_errors?.find((e) => e.field_name === field)?.rejected_value;
}

export default function Step5Validate({
  records,
  onCellEdit,
  onExclude,
  quality,
}: {
  records: StagingRecord[];
  onCellEdit: (recordId: string, field: string, value: string) => Promise<string | null>;
  onExclude: (recordId: string, excluded: boolean, reason: string) => Promise<string | null>;
  quality: JobQuality | null;
}) {
  const [editing, setEditing] = useState<{ id: string; field: string } | null>(null);
  const [draft, setDraft] = useState('');
  const [cellError, setCellError] = useState<string | null>(null);
  const [filter, setFilter] = useState<'ALL' | 'PROBLEMS'>('PROBLEMS');
  const [reasonFor, setReasonFor] = useState<{ id: string; excluding: boolean } | null>(null);
  const [reason, setReason] = useState('');

  if (records.length === 0) return <p className="text-sm text-gray-500">No staged records.</p>;

  const fields = Object.keys(records[0].normalized_payload);
  const shown = filter === 'ALL' ? records : records.filter((r) => r.validation_status !== 'VALID' && r.validation_status !== 'EXCLUDED');
  const excludedCount = records.filter((r) => r.validation_status === 'EXCLUDED').length;
  const critical = records.filter((r) => r.validation_status === 'CRITICAL_ERROR').length;
  const warning = records.filter((r) => r.validation_status === 'WARNING').length;

  const startEdit = (rec: StagingRecord, field: string) => {
    setEditing({ id: rec.id, field });
    setDraft(cellText(rec.normalized_payload[field] ?? rejectedValue(rec, field)));
    setCellError(null);
  };

  const save = async () => {
    if (!editing) return;
    const err = await onCellEdit(editing.id, editing.field, draft);
    if (err) {
      setCellError(err);
    } else {
      setCellError(null);
      setEditing(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="px-2 py-1 rounded bg-gray-100 text-gray-700">{records.length} rows</span>
        <span className="px-2 py-1 rounded bg-red-50 text-red-700">{critical} blocking</span>
        <span className="px-2 py-1 rounded bg-amber-50 text-amber-800">{warning} warnings</span>
        {excludedCount > 0 && (
          <span className="px-2 py-1 rounded bg-gray-100 text-gray-600">{excludedCount} excluded</span>
        )}
        {quality && (
          <span className="px-2 py-1 rounded bg-emerald-50 text-emerald-700">
            {quality.score_percent}% rows pass on import
          </span>
        )}
        <label className="ml-auto text-gray-600">
          Show{' '}
          <select
            value={filter}
            onChange={(e) => setFilter(e.target.value as 'ALL' | 'PROBLEMS')}
            className="px-2 py-1 border border-gray-300 rounded-lg"
          >
            <option value="PROBLEMS">Only rows needing attention</option>
            <option value="ALL">All rows</option>
          </select>
        </label>
      </div>

      {cellError && (
        <p role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {cellError}
        </p>
      )}

      {shown.length === 0 ? (
        <p className="p-4 bg-emerald-50 border border-emerald-200 text-emerald-800 rounded-lg text-xs">
          Every row passed the deterministic rules.
        </p>
      ) : (
        <div className="overflow-x-auto bg-white border border-gray-200 rounded-xl">
          <table className="min-w-full text-xs">
            <thead className="bg-gray-50 text-gray-600">
              <tr>
                <th className="px-3 py-2 text-left font-semibold">Row</th>
                <th className="px-3 py-2 text-left font-semibold">Status</th>
                {fields.map((f) => (
                  <th key={f} className="px-3 py-2 text-left font-semibold whitespace-nowrap">
                    {f}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y">
              {shown.map((rec) => {
                const bad = new Set((rec.validation_errors ?? []).map((e) => e.field_name));
                return (
                  <React.Fragment key={rec.id}>
                    <tr>
                      <td className="px-3 py-2 text-gray-500">{rec.row_index}</td>
                      <td className="px-3 py-2">
                        <span className={`px-2 py-0.5 rounded-full font-semibold ${STATUS_STYLE[rec.validation_status]}`}>
                          {rec.validation_status === 'CRITICAL_ERROR' ? 'BLOCKING' : rec.validation_status}
                        </span>
                        <button
                          onClick={() => {
                            setReason('');
                            setReasonFor(reasonFor?.id === rec.id ? null : { id: rec.id, excluding: rec.validation_status !== 'EXCLUDED' });
                          }}
                          className="ml-2 text-[11px] text-blue-700 hover:underline"
                        >
                          {rec.validation_status === 'EXCLUDED' ? 'restore' : 'exclude'}
                        </button>
                      </td>
                      {fields.map((f) => {
                        const isEditing = editing?.id === rec.id && editing.field === f;
                        return (
                          <td
                            key={f}
                            className={`px-3 py-2 whitespace-nowrap ${bad.has(f) ? 'bg-red-50/60' : ''}`}
                          >
                            {isEditing ? (
                              <input
                                autoFocus
                                value={draft}
                                onChange={(e) => setDraft(e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') void save();
                                  if (e.key === 'Escape') setEditing(null);
                                }}
                                onBlur={() => void save()}
                                className="w-36 px-2 py-1 border border-blue-400 rounded"
                              />
                            ) : (
                              <button
                                onClick={() => startEdit(rec, f)}
                                title="Click to correct"
                                className="text-left hover:underline text-gray-800"
                              >
                                {cellText(rec.normalized_payload[f]) ||
                                  (bad.has(f) ? <i className="text-red-600">{cellText(rejectedValue(rec, f)) || 'empty'}</i> : '')}
                              </button>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                    {reasonFor?.id === rec.id && (
                      <tr className="bg-blue-50/60">
                        <td />
                        <td colSpan={fields.length + 1} className="px-3 py-2">
                          <form
                            className="flex flex-wrap items-center gap-2"
                            onSubmit={async (e) => {
                              e.preventDefault();
                              if (reason.trim().length < 3) return;
                              const err = await onExclude(rec.id, reasonFor.excluding, reason.trim());
                              setCellError(err);
                              if (!err) setReasonFor(null);
                            }}
                          >
                            <label className="text-[11px] text-gray-700">
                              {reasonFor.excluding
                                ? 'Why is this row left out of the import? (recorded in the audit trail)'
                                : 'Why is this row being restored?'}
                              <input
                                autoFocus
                                value={reason}
                                onChange={(e) => setReason(e.target.value)}
                                placeholder="at least 3 characters"
                                className="ml-2 w-72 px-2 py-1 border border-blue-400 rounded text-xs"
                              />
                            </label>
                            <button
                              type="submit"
                              disabled={reason.trim().length < 3}
                              className="px-3 py-1 rounded bg-blue-600 text-white text-xs font-semibold disabled:opacity-40"
                            >
                              {reasonFor.excluding ? 'Exclude row' : 'Restore row'}
                            </button>
                            <button
                              type="button"
                              onClick={() => setReasonFor(null)}
                              className="px-3 py-1 rounded border border-gray-300 text-xs text-gray-700"
                            >
                              Cancel
                            </button>
                          </form>
                        </td>
                      </tr>
                    )}
                    {(rec.validation_errors ?? []).length > 0 && (
                      <tr className="bg-gray-50/60">
                        <td />
                        <td colSpan={fields.length + 1} className="px-3 py-1.5 text-[11px] text-gray-600">
                          {(rec.validation_errors ?? []).map((e, i) => (
                            <div key={i} className={e.severity === 'CRITICAL' ? 'text-red-700' : 'text-amber-800'}>
                              {e.field_name}: {e.message}
                            </div>
                          ))}
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="text-[11px] text-gray-400">
        Click a cell to correct it. Corrections are re-validated by the server and logged with the original value.
      </p>
    </div>
  );
}
