'use client';

import React from 'react';

interface StagingRow {
  rowId: string;
  sourceRow: number;
  data: Record<string, any>;
  isValid: boolean;
  errors: string[];
}

export default function Step5Validate({
  qualityScore,
  stagingRows,
  onCellEdit,
}: {
  qualityScore: number;
  stagingRows: StagingRow[];
  onCellEdit: (rowId: string, field: string, val: any) => void;
}) {
  const invalidCount = stagingRows.filter((r) => !r.isValid).length;

  return (
    <div className="space-y-6">
      {/* Metric Cards */}
      <div className="grid grid-cols-3 gap-4">
        <div className="p-4 bg-white rounded-xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-500 font-semibold mb-1">Data Quality Score</div>
          <div className="text-2xl font-bold text-gray-900 flex items-center space-x-2">
            <span>{(qualityScore * 100).toFixed(1)}%</span>
            <span
              className={`text-xs px-2 py-0.5 rounded-full ${
                qualityScore >= 0.9
                  ? 'bg-emerald-50 text-emerald-700'
                  : 'bg-amber-50 text-amber-700'
              }`}
            >
              {qualityScore >= 0.9 ? 'Production Ready' : 'Needs Review'}
            </span>
          </div>
        </div>

        <div className="p-4 bg-white rounded-xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-500 font-semibold mb-1">Total Staging Records</div>
          <div className="text-2xl font-bold text-gray-900">{stagingRows.length}</div>
        </div>

        <div className="p-4 bg-white rounded-xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-500 font-semibold mb-1">Rule Violations</div>
          <div className="text-2xl font-bold text-rose-600">{invalidCount}</div>
        </div>
      </div>

      {/* Editable Grid */}
      <div className="space-y-2">
        <h3 className="text-xs font-bold text-gray-500 uppercase tracking-wider">
          Staging Data Matrix & Cell Correction Audit
        </h3>
        <div className="overflow-x-auto bg-white rounded-xl border border-gray-100 shadow-xs max-h-80 overflow-y-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-gray-50 text-gray-500 border-b border-gray-100 font-semibold uppercase text-[10px] sticky top-0">
              <tr>
                <th className="p-3">Row #</th>
                <th className="p-3">Customer / Identifier</th>
                <th className="p-3">Amount (Exact Decimal)</th>
                <th className="p-3">Status</th>
                <th className="p-3">Validation Diagnostics</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {stagingRows.map((r) => (
                <tr
                  key={r.rowId}
                  className={r.isValid ? 'hover:bg-gray-50/50' : 'bg-rose-50/30'}
                >
                  <td className="p-3 font-mono text-gray-400">#{r.sourceRow}</td>
                  <td className="p-3">
                    <input
                      type="text"
                      value={r.data.full_name || r.data.customer_name || ''}
                      onChange={(e) => onCellEdit(r.rowId, 'full_name', e.target.value)}
                      className="px-2 py-1 border rounded bg-white text-gray-800 text-xs w-full focus:outline-none focus:ring-1 focus:ring-blue-500"
                    />
                  </td>
                  <td className="p-3 font-mono">
                    <input
                      type="text"
                      value={r.data.principal_amount || r.data.balance || ''}
                      onChange={(e) => onCellEdit(r.rowId, 'principal_amount', e.target.value)}
                      className="px-2 py-1 border rounded bg-white text-gray-800 text-xs w-full font-mono focus:outline-none focus:ring-1 focus:ring-blue-500"
                    />
                  </td>
                  <td className="p-3">
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                        r.isValid
                          ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                          : 'bg-rose-50 text-rose-700 border border-rose-200'
                      }`}
                    >
                      {r.isValid ? 'PASSED' : 'INVALID'}
                    </span>
                  </td>
                  <td className="p-3 text-rose-600 font-mono text-[11px]">
                    {r.errors.length > 0 ? r.errors.join(', ') : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
