'use client';

import React from 'react';

interface DiffSummary {
  newCount: number;
  unchangedCount: number;
  updatedCount: number;
}

export default function Step6Preview({
  diff,
}: {
  diff: DiffSummary;
}) {
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-3 gap-4 text-center">
        <div className="p-5 bg-emerald-50 border border-emerald-200 rounded-xl">
          <div className="text-3xl font-extrabold text-emerald-700">{diff.newCount}</div>
          <div className="text-xs font-semibold text-emerald-800 uppercase tracking-wider mt-1">
            New Records (To Insert)
          </div>
        </div>

        <div className="p-5 bg-blue-50 border border-blue-200 rounded-xl">
          <div className="text-3xl font-extrabold text-blue-700">{diff.updatedCount}</div>
          <div className="text-xs font-semibold text-blue-800 uppercase tracking-wider mt-1">
            Modified Records (To Update)
          </div>
        </div>

        <div className="p-5 bg-gray-50 border border-gray-200 rounded-xl">
          <div className="text-3xl font-extrabold text-gray-600">{diff.unchangedCount}</div>
          <div className="text-xs font-semibold text-gray-700 uppercase tracking-wider mt-1">
            Unchanged (Skipped)
          </div>
        </div>
      </div>

      <div className="p-4 bg-white rounded-xl border border-gray-100 shadow-xs text-xs text-gray-600 space-y-2">
        <h4 className="font-bold text-gray-900">Incremental Deduplication Guarantee</h4>
        <p>
          Entity uniqueness is matched against existing tenant records via composite keys (e.g. National ID / Tax Number). Modified fields preserve historical cell audit logs in PostgreSQL.
        </p>
      </div>
    </div>
  );
}
