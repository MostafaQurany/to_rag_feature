'use client';

import React from 'react';

interface MappingItem {
  rawHeader: string;
  mappedField: string;
  confidence: number;
  matchType: 'EXACT' | 'SYNONYM' | 'AMBIGUOUS' | 'UNMAPPED';
}

export default function Step4Mapping({
  mappings,
  onUpdateMapping,
}: {
  mappings: MappingItem[];
  onUpdateMapping: (header: string, field: string) => void;
}) {
  return (
    <div className="space-y-4">
      <div className="flex justify-between items-center mb-2">
        <h3 className="text-xs font-bold text-gray-500 uppercase tracking-wider">
          Column & Header AI Alignment Matrix
        </h3>
        <span className="text-xs text-gray-400">
          Canonical Synonyms: Arabic + English
        </span>
      </div>

      <div className="overflow-x-auto bg-white rounded-xl border border-gray-100 shadow-xs">
        <table className="w-full text-xs text-left">
          <thead className="bg-gray-50 text-gray-500 border-b border-gray-100 font-semibold uppercase text-[10px]">
            <tr>
              <th className="p-3">Source Header</th>
              <th className="p-3">Schema Target Field</th>
              <th className="p-3">AI Confidence</th>
              <th className="p-3">Match Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {mappings.map((m) => (
              <tr key={m.rawHeader} className="hover:bg-gray-50/50">
                <td className="p-3 font-semibold text-gray-800">{m.rawHeader}</td>
                <td className="p-3">
                  <input
                    type="text"
                    value={m.mappedField}
                    onChange={(e) => onUpdateMapping(m.rawHeader, e.target.value)}
                    className="w-full px-2 py-1 border rounded bg-white text-gray-800 font-mono text-xs focus:ring-1 focus:ring-blue-500 focus:outline-none"
                  />
                </td>
                <td className="p-3">
                  <div className="flex items-center space-x-2">
                    <div className="w-16 bg-gray-100 rounded-full h-1.5 overflow-hidden">
                      <div
                        className={`h-full rounded-full ${
                          m.confidence >= 0.85
                            ? 'bg-emerald-500'
                            : m.confidence >= 0.5
                            ? 'bg-amber-500'
                            : 'bg-rose-500'
                        }`}
                        style={{ width: `${m.confidence * 100}%` }}
                      ></div>
                    </div>
                    <span className="font-mono text-[10px] text-gray-500">
                      {(m.confidence * 100).toFixed(0)}%
                    </span>
                  </div>
                </td>
                <td className="p-3">
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                      m.matchType === 'EXACT'
                        ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                        : m.matchType === 'SYNONYM'
                        ? 'bg-blue-50 text-blue-700 border border-blue-200'
                        : m.matchType === 'AMBIGUOUS'
                        ? 'bg-amber-50 text-amber-700 border border-amber-200'
                        : 'bg-rose-50 text-rose-700 border border-rose-200'
                    }`}
                  >
                    {m.matchType}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
