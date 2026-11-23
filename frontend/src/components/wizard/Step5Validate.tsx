'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  bulkExclude,
  bulkRestore,
  correctRecord,
  excludeRecord,
  getDuplicates,
  resolveDuplicates,
  type DuplicateReport,
  listStagingPage,
  restoreRecord,
  type StagingRecord,
  type StagingStatus,
  type StagingSummary,
} from '@/lib/api';

const PAGE_SIZE = 50;

const STATUS_STYLE: Record<string, string> = {
  VALID: 'bg-emerald-50 text-emerald-700',
  WARNING: 'bg-amber-50 text-amber-800',
  CRITICAL_ERROR: 'bg-red-50 text-red-700',
  EXCLUDED: 'bg-gray-100 text-gray-500',
};

type Filter = 'CRITICAL_ERROR' | 'WARNING' | 'EXCLUDED' | 'ALL';

function cellText(v: unknown): string {
  return v === null || v === undefined ? '' : String(v);
}

function problem(err: unknown): string {
  return err instanceof ApiError ? err.message : 'Something went wrong. Try again.';
}

/** The value a rule rejected (normalized payload is null for it); empty when none. */
function rejectedValue(rec: StagingRecord, field: string): unknown {
  return rec.validation_errors?.find((e) => e.field_name === field)?.rejected_value;
}

/**
 * Review one page of staged rows at a time. Counts and columns come from the server summary and rows
 * are fetched 50 at a time, so the page costs the same for 100 rows or 1,000,000.
 */
export default function Step5Validate({
  jobId,
  summary,
  onChanged,
}: {
  jobId: string;
  summary: StagingSummary;
  onChanged: () => Promise<void>;
}) {
  const [filter, setFilter] = useState<Filter>(summary.critical > 0 ? 'CRITICAL_ERROR' : 'ALL');
  const [cursors, setCursors] = useState<(number | null)[]>([null]); // after_row per visited page
  const [pageIndex, setPageIndex] = useState(0);
  const [items, setItems] = useState<StagingRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [nextAfter, setNextAfter] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [editing, setEditing] = useState<{ id: string; field: string } | null>(null);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [reasonFor, setReasonFor] = useState<{ id: string; excluding: boolean } | null>(null);
  const [reason, setReason] = useState('');
  const [bulk, setBulk] = useState<'exclude' | 'restore' | null>(null);
  const [bulkReason, setBulkReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [dups, setDups] = useState<DuplicateReport | null>(null);
  const [dupMode, setDupMode] = useState<null | { keep: 'first' | 'last'; scope: 'identical' | 'all' }>(null);
  const [dupReason, setDupReason] = useState('');

  const loadDups = useCallback(async () => {
    try {
      setDups(await getDuplicates(jobId));
    } catch {
      setDups(null); // the report is a convenience: never block the review on it
    }
  }, [jobId]);

  useEffect(() => {
    void loadDups();
  }, [loadDups, summary.critical, summary.excluded]);

  const afterRow = cursors[pageIndex];

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const page = await listStagingPage(jobId, {
        status: filter === 'ALL' ? undefined : (filter as StagingStatus),
        limit: PAGE_SIZE,
        afterRow,
      });
      setItems(page.items);
      setTotal(page.total);
      setNextAfter(page.next_after);
      setError(null);
    } catch (err) {
      setError(problem(err));
    } finally {
      setLoading(false);
    }
  }, [jobId, filter, afterRow]);

  useEffect(() => {
    void load();
  }, [load]);

  const changeFilter = (f: Filter) => {
    setFilter(f);
    setCursors([null]);
    setPageIndex(0);
    setEditing(null);
    setReasonFor(null);
  };

  const afterChange = async () => {
    await Promise.all([load(), onChanged()]);
  };

  const startEdit = (rec: StagingRecord, field: string) => {
    setEditing({ id: rec.id, field });
    setDraft(cellText(rec.normalized_payload[field] ?? rejectedValue(rec, field)));
    setError(null);
  };

  const save = async () => {
    if (!editing || saving) return; // Enter then blur must not save twice
    setSaving(true);
    try {
      await correctRecord(jobId, editing.id, editing.field, draft, 'Manual review correction');
      setEditing(null);
      await afterChange();
    } catch (err) {
      setError(problem(err));
    } finally {
      setSaving(false);
    }
  };

  const submitReason = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reasonFor || reason.trim().length < 3) return;
    try {
      if (reasonFor.excluding) await excludeRecord(jobId, reasonFor.id, reason.trim());
      else await restoreRecord(jobId, reasonFor.id, reason.trim());
      setReasonFor(null);
      await afterChange();
    } catch (err) {
      setError(problem(err));
    }
  };

  const submitDup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dupMode || dupReason.trim().length < 3) return;
    setBusy(true);
    try {
      await resolveDuplicates(jobId, dupMode.keep, dupMode.scope, dupReason.trim());
      setDupMode(null);
      setDupReason('');
      setCursors([null]);
      setPageIndex(0);
      await afterChange();
    } catch (err) {
      setError(problem(err));
    } finally {
      setBusy(false);
    }
  };

  const submitBulk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!bulk || bulkReason.trim().length < 3) return;
    setBusy(true);
    try {
      if (bulk === 'exclude') await bulkExclude(jobId, 'CRITICAL_ERROR', bulkReason.trim());
      else await bulkRestore(jobId, bulkReason.trim());
      setBulk(null);
      setBulkReason('');
      setCursors([null]);
      setPageIndex(0);
      await afterChange();
    } catch (err) {
      setError(problem(err));
    } finally {
      setBusy(false);
    }
  };

  const fields = summary.columns;
  const passPct = summary.total ? Math.round((1000 * (summary.total - summary.critical)) / summary.total) / 10 : 100;
  const tabs: { key: Filter; label: string; count: number }[] = [
    { key: 'CRITICAL_ERROR', label: 'Blocking', count: summary.critical },
    { key: 'WARNING', label: 'Warnings', count: summary.warning },
    { key: 'EXCLUDED', label: 'Excluded', count: summary.excluded },
    { key: 'ALL', label: 'All rows', count: summary.total },
  ];
  const first = total === 0 ? 0 : pageIndex * PAGE_SIZE + 1;
  const last = pageIndex * PAGE_SIZE + items.length;

  if (summary.total === 0) return <p className="text-sm text-gray-500">No staged records.</p>;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="px-2 py-1 rounded bg-gray-100 text-gray-700">{summary.total.toLocaleString()} rows</span>
        <span className="px-2 py-1 rounded bg-red-50 text-red-700">{summary.critical.toLocaleString()} blocking</span>
        <span className="px-2 py-1 rounded bg-amber-50 text-amber-800">{summary.warning.toLocaleString()} warnings</span>
        {summary.excluded > 0 && (
          <span className="px-2 py-1 rounded bg-gray-100 text-gray-600">{summary.excluded.toLocaleString()} excluded</span>
        )}
        <span className="px-2 py-1 rounded bg-emerald-50 text-emerald-700">{passPct}% rows pass on import</span>
      </div>

      {dups && dups.groups > 0 && (
        <div className="p-3 bg-amber-50 border border-amber-200 rounded-lg text-xs space-y-2">
          <div className="font-semibold text-amber-900">
            {dups.groups.toLocaleString()} duplicated keys ({dups.extra_rows.toLocaleString()} extra rows):{' '}
            {dups.identical_groups.toLocaleString()} groups are exact copies,{' '}
            {dups.conflicting_groups.toLocaleString()} have different values.
          </div>
          <div className="text-gray-700">Suggestion: {dups.suggestion}</div>
          <div className="flex flex-wrap gap-2">
            {dups.identical_groups > 0 && (
              <button
                onClick={() => setDupMode({ keep: 'first', scope: 'identical' })}
                className="px-3 py-1.5 rounded-lg bg-amber-600 text-white font-semibold"
              >
                Drop {dups.identical_extra_rows.toLocaleString()} exact copies (keep the first)
              </button>
            )}
            {dups.conflicting_groups > 0 && (
              <>
                <button
                  onClick={() => setDupMode({ keep: 'first', scope: 'all' })}
                  className="px-3 py-1.5 rounded-lg border border-amber-400 text-amber-900"
                >
                  Keep the first of every duplicate
                </button>
                <button
                  onClick={() => setDupMode({ keep: 'last', scope: 'all' })}
                  className="px-3 py-1.5 rounded-lg border border-amber-400 text-amber-900"
                >
                  Keep the latest of every duplicate
                </button>
              </>
            )}
          </div>
          {dupMode && (
            <form onSubmit={submitDup} className="flex flex-wrap items-center gap-2">
              <label className="text-gray-700">
                Why? (recorded for every excluded row)
                <input
                  autoFocus
                  value={dupReason}
                  onChange={(e) => setDupReason(e.target.value)}
                  placeholder="at least 3 characters"
                  className="ml-2 w-72 px-2 py-1 border border-amber-400 rounded"
                />
              </label>
              <button
                type="submit"
                disabled={busy || dupReason.trim().length < 3}
                className="px-3 py-1 rounded bg-blue-600 text-white font-semibold disabled:opacity-40"
              >
                {busy ? 'Working…' : 'Apply'}
              </button>
              <button type="button" onClick={() => setDupMode(null)} className="px-3 py-1 rounded border border-gray-300 text-gray-700">
                Cancel
              </button>
            </form>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 text-xs">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => changeFilter(t.key)}
            className={`px-3 py-1.5 rounded-lg border ${
              filter === t.key
                ? 'border-blue-600 bg-blue-50 text-blue-700 font-semibold'
                : 'border-gray-200 text-gray-600 hover:bg-gray-50'
            }`}
          >
            {t.label} ({t.count.toLocaleString()})
          </button>
        ))}
        <span className="ml-auto flex gap-2">
          {summary.critical > 0 && (
            <button
              onClick={() => setBulk(bulk === 'exclude' ? null : 'exclude')}
              className="px-3 py-1.5 rounded-lg border border-red-300 text-red-700 font-semibold hover:bg-red-50"
            >
              Exclude all {summary.critical.toLocaleString()} blocking rows
            </button>
          )}
          {summary.excluded > 0 && (
            <button
              onClick={() => setBulk(bulk === 'restore' ? null : 'restore')}
              className="px-3 py-1.5 rounded-lg border border-gray-300 text-gray-700 hover:bg-gray-50"
            >
              Restore all excluded
            </button>
          )}
        </span>
      </div>

      {bulk && (
        <form onSubmit={submitBulk} className="p-3 bg-blue-50 border border-blue-200 rounded-lg flex flex-wrap items-center gap-2 text-xs">
          <label className="text-gray-700">
            {bulk === 'exclude'
              ? `Why are all ${summary.critical.toLocaleString()} blocking rows left out? (recorded for every row in the audit trail)`
              : 'Why are all excluded rows being restored?'}
            <input
              autoFocus
              value={bulkReason}
              onChange={(e) => setBulkReason(e.target.value)}
              placeholder="at least 3 characters"
              className="ml-2 w-72 px-2 py-1 border border-blue-400 rounded"
            />
          </label>
          <button
            type="submit"
            disabled={busy || bulkReason.trim().length < 3}
            className="px-3 py-1 rounded bg-blue-600 text-white font-semibold disabled:opacity-40"
          >
            {busy ? 'Working…' : bulk === 'exclude' ? 'Exclude them' : 'Restore them'}
          </button>
          <button type="button" onClick={() => setBulk(null)} className="px-3 py-1 rounded border border-gray-300 text-gray-700">
            Cancel
          </button>
        </form>
      )}

      {error && (
        <p role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </p>
      )}

      {loading && items.length === 0 ? (
        <p className="text-xs text-gray-500">Loading rows…</p>
      ) : items.length === 0 ? (
        <p className="p-4 bg-emerald-50 border border-emerald-200 text-emerald-800 rounded-lg text-xs">
          {filter === 'CRITICAL_ERROR' ? 'No blocking rows. You can continue.' : 'No rows in this view.'}
        </p>
      ) : (
        <div className={`overflow-x-auto bg-white border border-gray-200 rounded-xl ${loading ? 'opacity-60' : ''}`}>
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
              {items.map((rec) => {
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
                            setReasonFor(
                              reasonFor?.id === rec.id
                                ? null
                                : { id: rec.id, excluding: rec.validation_status !== 'EXCLUDED' },
                            );
                          }}
                          className="ml-2 text-[11px] text-blue-700 hover:underline"
                        >
                          {rec.validation_status === 'EXCLUDED' ? 'restore' : 'exclude'}
                        </button>
                      </td>
                      {fields.map((f) => {
                        const isEditing = editing?.id === rec.id && editing.field === f;
                        return (
                          <td key={f} className={`px-3 py-2 whitespace-nowrap ${bad.has(f) ? 'bg-red-50/60' : ''}`}>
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
                                {cellText(rec.normalized_payload?.[f]) ||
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
                          <form className="flex flex-wrap items-center gap-2" onSubmit={submitReason}>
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

      <div className="flex items-center justify-between text-xs text-gray-600">
        <span>
          {total === 0 ? '0 rows' : `Rows ${first.toLocaleString()}-${last.toLocaleString()} of ${total.toLocaleString()}`}
        </span>
        <span className="flex gap-2">
          <button
            disabled={pageIndex === 0 || loading}
            onClick={() => setPageIndex((p) => Math.max(0, p - 1))}
            className="px-3 py-1.5 rounded-lg border border-gray-300 disabled:opacity-40"
          >
            Previous
          </button>
          <button
            disabled={nextAfter === null || loading}
            onClick={() => {
              setCursors((c) => [...c.slice(0, pageIndex + 1), nextAfter]);
              setPageIndex((p) => p + 1);
            }}
            className="px-3 py-1.5 rounded-lg border border-gray-300 disabled:opacity-40"
          >
            Next
          </button>
        </span>
      </div>
      <p className="text-[11px] text-gray-400">
        Click a cell to correct it. Corrections are re-validated by the server and logged with the original value.
      </p>
    </div>
  );
}
