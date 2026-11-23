'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import type { ApprovalResult } from '@/lib/api';

function RollbackPanel({
  canRollback,
  onRollback,
  message,
}: {
  canRollback: boolean;
  onRollback: () => void;
  message: string | null;
}) {
  const [confirming, setConfirming] = useState(false);
  return (
    <div className="p-4 bg-white border border-gray-200 rounded-xl text-xs text-gray-600 space-y-2">
      {message && <div className="text-emerald-800">{message}</div>}
      {canRollback && (
        <>
          <div>
            Roll back removes the records this import created and restores any earlier versions it replaced.
            Administrators only.
          </div>
          {confirming ? (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-red-800">Roll back this import? Records it created will be removed.</span>
              <button
                onClick={() => {
                  setConfirming(false);
                  onRollback();
                }}
                className="px-3 py-1.5 bg-red-600 text-white rounded-lg font-semibold"
              >
                Yes, roll back
              </button>
              <button
                onClick={() => setConfirming(false)}
                className="px-3 py-1.5 border border-gray-300 text-gray-700 rounded-lg font-semibold"
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              onClick={() => setConfirming(true)}
              className="px-3 py-1.5 border border-red-300 text-red-700 rounded-lg font-semibold hover:bg-red-50"
            >
              Roll back this import
            </button>
          )}
        </>
      )}
    </div>
  );
}

export default function Step8Complete({
  result,
  jobStatus,
  canRollback,
  onRollback,
  rollbackMessage,
}: {
  result: ApprovalResult | null;
  jobStatus: string;
  canRollback: boolean;
  onRollback: () => void;
  rollbackMessage: string | null;
}) {
  if (jobStatus === 'ROLLED_BACK') {
    return (
      <div className="max-w-2xl p-4 bg-amber-50 border border-amber-200 text-amber-900 rounded-xl text-sm">
        {rollbackMessage ?? 'This import was rolled back.'}
      </div>
    );
  }
  if (!result) {
    return (
      <div className="max-w-2xl space-y-4">
        <div className="p-4 bg-white border border-gray-200 rounded-xl text-sm text-gray-700">
          {jobStatus === 'COMMITTED'
            ? 'This import has been committed.'
            : 'This import has not been committed yet.'}
        </div>
        {jobStatus === 'COMMITTED' && (
          <RollbackPanel canRollback={canRollback} onRollback={onRollback} message={rollbackMessage} />
        )}
      </div>
    );
  }

  const stat = (label: string, value: number) => (
    <div className="p-4 bg-white border border-gray-200 rounded-xl">
      <div className="text-2xl font-bold text-gray-900">{value}</div>
      <div className="text-xs text-gray-500 mt-1">{label}</div>
    </div>
  );

  return (
    <div className="space-y-5 max-w-2xl">
      <div className="p-4 bg-emerald-50 border border-emerald-200 text-emerald-800 rounded-xl text-sm">
        {result.message}
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {stat('Created', result.created)}
        {stat('Updated (new version)', result.updated)}
        {stat('Unchanged (skipped)', result.unchanged)}
        {stat('Retired', result.retired)}
      </div>
      <p className="text-xs text-gray-500">
        {result.indexing_scheduled
          ? 'Indexing for search has been started in the background. It becomes searchable shortly.'
          : 'No new content needed indexing.'}
      </p>
 <RollbackPanel canRollback={canRollback} onRollback={onRollback} message={rollbackMessage} />
      <div className="flex gap-3">
        <Link href="/knowledge" className="px-4 py-2 bg-blue-600 text-white rounded-lg text-xs font-semibold">
          Search the knowledge base
        </Link>
        <Link href="/import" className="px-4 py-2 border rounded-lg text-xs font-semibold text-gray-700">
          Back to imports
        </Link>
      </div>
    </div>
  );
}
