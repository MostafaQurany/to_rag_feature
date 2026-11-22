'use client';

import React from 'react';
import type { JobAnalysis } from '@/lib/api';

export default function Step3Analyze({
  analysis,
  sheetName,
  onSheetChange,
}: {
  analysis: JobAnalysis;
  sheetName: string;
  onSheetChange: (name: string) => void;
}) {
  const sheet = analysis.sheets.find((s) => s.sheet_name === sheetName) ?? analysis.sheets[0];
  if (!sheet) return <p className="text-sm text-gray-500">The file contains no sheets.</p>;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <span className="font-semibold text-gray-800">{analysis.file_name}</span>
        <label className="text-xs text-gray-600">
          Sheet{' '}
          <select
            value={sheet.sheet_name}
            onChange={(e) => onSheetChange(e.target.value)}
            className="ml-1 px-2 py-1 border border-gray-300 rounded-lg text-xs"
          >
            {analysis.sheets.map((s) => (
              <option key={s.sheet_name} value={s.sheet_name}>
                {s.sheet_name} ({s.total_rows} rows)
              </option>
            ))}
          </select>
        </label>
        <span className="text-xs text-gray-500">
          {sheet.headers.length} columns, {sheet.total_rows} data rows
        </span>
      </div>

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

      {sheet.total_rows === 0 ? (
        <p className="p-4 bg-amber-50 border border-amber-200 text-amber-900 rounded-lg text-xs">
          This sheet has no data rows. Choose another sheet.
        </p>
      ) : (
        <div className="overflow-x-auto bg-white border border-gray-200 rounded-xl">
          <table className="min-w-full text-xs">
            <thead className="bg-gray-50 text-gray-600">
              <tr>
                {sheet.headers.map((h) => (
                  <th key={h} className="px-3 py-2 text-left font-semibold whitespace-nowrap">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y">
              {sheet.preview_rows.map((row, i) => (
                <tr key={i}>
                  {sheet.headers.map((h) => (
                    <td key={h} className="px-3 py-2 whitespace-nowrap text-gray-700">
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
