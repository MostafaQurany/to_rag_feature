'use client';

import React from 'react';

export default function Step6Preview({
  total,
  excluded,
  valid,
  warning,
  critical,
  importMode,
}: {
  total: number;
  excluded: number;
  valid: number;
  warning: number;
  critical: number;
  importMode: 'DELTA' | 'FULL_SNAPSHOT';
}) {
  const card = (label: string, value: number, style: string) => (
    <div className={`p-4 rounded-xl border ${style}`}>
      <div className="text-2xl font-bold">{value}</div>
      <div className="text-xs mt-1">{label}</div>
    </div>
  );

  return (
    <div className="space-y-5 max-w-2xl">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {card('To be committed', total, 'bg-white border-gray-200 text-gray-800')}
        {card('Valid', valid, 'bg-emerald-50 border-emerald-200 text-emerald-800')}
        {card('Warnings', warning, 'bg-amber-50 border-amber-200 text-amber-900')}
        {card('Blocking', critical, 'bg-red-50 border-red-200 text-red-800')}
      </div>

      <div className="p-4 bg-white border border-gray-200 rounded-xl text-xs text-gray-600 space-y-1">
        {excluded > 0 && (
          <div className="text-gray-800">
            <b>{excluded}</b> excluded rows are left out and will not be committed.
          </div>
        )}
        <div>
          <b>Strategy:</b> {importMode === 'DELTA' ? 'Incremental update' : 'Full snapshot'}
        </div>
        <div>
          Records are matched to existing ones by their business key when the schema defines one. Unchanged
          records are skipped, changed records create a new version, and new records are inserted. The exact
          counts are reported after you approve.
        </div>
        {importMode === 'FULL_SNAPSHOT' && (
          <div className="text-amber-800">
            Existing records absent from this file are only retired if you confirm it at the approval step.
          </div>
        )}
      </div>
    </div>
  );
}
