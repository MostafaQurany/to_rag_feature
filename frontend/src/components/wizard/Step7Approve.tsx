'use client';

import React from 'react';

export default function Step7Approve({
  hasAgreed,
  setHasAgreed,
  recordCount,
  excludedCount,
  warningCount,
  importMode,
  needsDeletionConfirm,
  confirmDeletions,
  setConfirmDeletions,
}: {
  hasAgreed: boolean;
  setHasAgreed: (v: boolean) => void;
  recordCount: number;
  excludedCount: number;
  warningCount: number;
  importMode: 'DELTA' | 'FULL_SNAPSHOT';
  needsDeletionConfirm: boolean;
  confirmDeletions: boolean;
  setConfirmDeletions: (v: boolean) => void;
}) {
  return (
    <div className="space-y-4 max-w-2xl">
      <div className="p-4 bg-white border border-gray-200 rounded-xl text-sm text-gray-700">
        You are about to commit <b>{recordCount}</b> records to production{excludedCount > 0 && <> ({excludedCount} excluded rows are left out)</>}
        {warningCount > 0 && (
          <>
            , including <b>{warningCount}</b> with warnings you have reviewed
          </>
        )}
        . Approved content also becomes searchable in the knowledge base. This action cannot be repeated for this
        job.
      </div>

      {needsDeletionConfirm && importMode === 'FULL_SNAPSHOT' && (
        <label className="flex gap-3 p-4 bg-amber-50 border border-amber-300 rounded-xl text-xs text-amber-900 cursor-pointer">
          <input
            type="checkbox"
            checked={confirmDeletions}
            onChange={(e) => setConfirmDeletions(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            Existing records that are not present in this full snapshot will be <b>retired</b> (kept in history, no
            longer current). I confirm this.
          </span>
        </label>
      )}

      <label className="flex gap-3 text-xs text-gray-700 cursor-pointer">
        <input
          type="checkbox"
          checked={hasAgreed}
          onChange={(e) => setHasAgreed(e.target.checked)}
          className="mt-0.5"
        />
        <span>I have reviewed the validation results and authorize committing this data.</span>
      </label>
    </div>
  );
}
