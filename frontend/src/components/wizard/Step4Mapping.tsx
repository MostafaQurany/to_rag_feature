'use client';

import React from 'react';
import type { SchemaField, SchemaInfo } from '@/lib/api';

export default function Step4Mapping({
  schemas,
  schemaId,
  onSchemaChange,
  headers,
  mapping,
  confidence,
  onChange,
  unmappedRequired,
  targetFields,
}: {
  schemas: SchemaInfo[];
  schemaId: string;
  onSchemaChange: (id: string) => void;
  headers: string[];
  mapping: Record<string, string>;
  confidence: Record<string, number>;
  onChange: (source: string, target: string) => void;
  unmappedRequired: string[];
  targetFields: SchemaField[];
}) {
  return (
    <div className="space-y-4">
      <label className="text-xs font-semibold text-gray-600">
        Target schema{' '}
        <select
          value={schemaId}
          onChange={(e) => onSchemaChange(e.target.value)}
          className="ml-1 px-2 py-1 border border-gray-300 rounded-lg text-xs"
        >
          {schemas.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name} v{s.version}
            </option>
          ))}
        </select>
      </label>

      {unmappedRequired.length > 0 && (
        <p role="alert" className="p-3 bg-amber-50 border border-amber-200 text-amber-900 rounded-lg text-xs">
          Required fields not mapped yet: <b>{unmappedRequired.join(', ')}</b>
        </p>
      )}

      <div className="bg-white border border-gray-200 rounded-xl overflow-hidden">
        <table className="min-w-full text-xs">
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th className="px-3 py-2 text-left font-semibold">Source column</th>
              <th className="px-3 py-2 text-left font-semibold">Maps to</th>
              <th className="px-3 py-2 text-left font-semibold">Suggestion confidence</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {headers.map((h) => {
              const target = mapping[h] ?? '';
              const conf = confidence[h];
              return (
                <tr key={h}>
                  <td className="px-3 py-2 font-medium text-gray-800">{h}</td>
                  <td className="px-3 py-2">
                    <select
                      value={target}
                      onChange={(e) => onChange(h, e.target.value)}
                      className="px-2 py-1 border border-gray-300 rounded-lg"
                    >
                      <option value="">(ignore column)</option>
                      {targetFields.map((f) => {
                        const takenBy = Object.entries(mapping).find(([src, t]) => t === f.field_name && src !== h);
                        return (
                          <option key={f.field_name} value={f.field_name} disabled={Boolean(takenBy)}>
                            {f.field_name}
                            {f.is_required ? ' *' : ''}
                            {takenBy ? ` (used by ${takenBy[0]})` : ''}
                          </option>
                        );
                      })}
                    </select>
                  </td>
                  <td className="px-3 py-2 text-gray-500">
                    {conf !== undefined ? `${Math.round(conf * 100)}%` : target ? 'manual' : 'no suggestion'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-gray-400">* required field. Unmapped columns are kept as raw source values only.</p>
    </div>
  );
}
