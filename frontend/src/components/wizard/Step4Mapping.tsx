'use client';

import React from 'react';
import type { PolicyRule, RuleSuggestion, SchemaField, SchemaInfo } from '@/lib/api';

function ruleText(r: PolicyRule): string {
  if (r.rule === 'min_value') return `at least ${r.value}`;
  if (r.rule === 'max_value') return `at most ${r.value}`;
  return `one of: ${(r.value as string[]).join(', ')}`;
}



/** Mapping value meaning: add a schema field for this column when processing starts. */
export const NEW_FIELD = '__new__';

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
  ambiguous,
  resolved,
  references,
  notice,
  onUseFileSchema,
  canCreateSchema,
  policyRules,
  policyLoading,
  acceptedPolicy,
  onTogglePolicy,
  ruleSuggestions,
  acceptedRules,
  onToggleRule,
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
  ambiguous: Record<string, string[]>;
  resolved: Set<string>;
  references: Record<string, { schema: string; field: string }>;
  notice: string | null;
  onUseFileSchema: () => void;
  canCreateSchema: boolean;
  policyRules: PolicyRule[];
  policyLoading: boolean;
  acceptedPolicy: Set<string>;
  onTogglePolicy: (key: string) => void;
  ruleSuggestions: RuleSuggestion[];
  acceptedRules: Set<string>;
  onToggleRule: (field: string) => void;
}) {
  const pending = Object.keys(ambiguous).filter((h) => !resolved.has(h));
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

      {pending.length > 0 && (
        <p role="alert" className="p-3 bg-amber-50 border border-amber-200 text-amber-900 rounded-lg text-xs">
          Needs your decision: <b>{pending.join(', ')}</b> could mean several things. Pick the field each one
          means, or choose “ignore column”. Nothing is guessed.
        </p>
      )}

      {notice && (
        <p className="p-3 bg-blue-50 border border-blue-200 text-blue-900 rounded-lg text-xs">{notice}</p>
      )}

      {unmappedRequired.length > 0 && (
        <div role="alert" className="p-3 bg-amber-50 border border-amber-200 text-amber-900 rounded-lg text-xs space-y-2">
          <div>
            Required fields not mapped yet: <b>{unmappedRequired.join(', ')}</b>. This file has no column for
            {unmappedRequired.length > 1 ? ' them' : ' it'}, so this schema does not fit it.
          </div>
          {canCreateSchema ? (
            <button
              type="button"
              onClick={onUseFileSchema}
              className="px-3 py-1.5 rounded-lg bg-amber-600 text-white font-semibold"
            >
              Create a schema from this file&apos;s columns
            </button>
          ) : (
            <div>Ask an administrator to create a schema for this file, or pick another schema above.</div>
          )}
        </div>
      )}

      {ruleSuggestions.length > 0 && (
        <div className="p-3 bg-blue-50 border border-blue-200 rounded-lg text-xs space-y-2">
          <div className="font-semibold text-blue-900">
            Suggested validation rules (from field names and types). Untick any you do not want.
          </div>
          {ruleSuggestions.map((r) => (
            <label key={r.field_name} className="flex items-start gap-2 text-gray-800">
              <input
                type="checkbox"
                checked={acceptedRules.has(r.field_name)}
                onChange={() => onToggleRule(r.field_name)}
                className="mt-0.5"
              />
              <span>
                <b>{r.field_name}</b>: {r.reasons.join('; ')}
              </span>
            </label>
          ))}
        </div>
      )}

      {(policyLoading || policyRules.length > 0) && (
        <div className="p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs space-y-2">
          <div className="font-semibold text-emerald-900">
            Limits found in your company documents (each quote is checked against the document). Untick any you do
            not want.
          </div>
          {policyLoading && policyRules.length === 0 && (
            <div className="text-gray-600">Reading your published documents for limits…</div>
          )}
          {policyRules.map((r) => {
            const key = `${r.field_name}:${r.rule}`;
            return (
              <label key={key} className="flex items-start gap-2 text-gray-800">
                <input
                  type="checkbox"
                  checked={acceptedPolicy.has(key)}
                  onChange={() => onTogglePolicy(key)}
                  className="mt-0.5"
                />
                <span>
                  <b>{r.field_name}</b>: {ruleText(r)}
                  <span className="block text-gray-500 italic">
                    “{r.quote}” — {r.file_name}
                    {r.page_no ? `, page ${r.page_no}` : ''}
                  </span>
                </span>
              </label>
            );
          })}
        </div>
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
                  <td className="px-3 py-2 font-medium text-gray-800">
                    {h}
                    {ambiguous[h] && !resolved.has(h) && (
                      <span className="ml-2 px-1.5 py-0.5 bg-amber-100 text-amber-800 rounded text-[10px] font-semibold">
                        ambiguous
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2">
                    <select
                      value={target}
                      onChange={(e) => onChange(h, e.target.value)}
                      className="px-2 py-1 border border-gray-300 rounded-lg"
                    >
                      <option value="">(ignore column)</option>
                      <option value={NEW_FIELD}>＋ create a new field automatically</option>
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
                    {ambiguous[h] && !resolved.has(h)
                      ? `could be: ${ambiguous[h].join(', ')}`
                      : target === NEW_FIELD && references[h]
                      ? `new field linked to ${references[h].schema}.${references[h].field} (every value exists there)`
                      : target === NEW_FIELD
                      ? 'no matching field: one will be created (type inferred from the values)'
                      : conf !== undefined
                      ? `${Math.round(conf * 100)}%${references[h] ? ` · references ${references[h].schema}.${references[h].field}` : ''}`
                      : target
                      ? 'manual'
                      : 'no suggestion'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-gray-400">
        * required field. Columns with no matching field get a new one automatically; choose “ignore column” to
        leave a column out (kept as raw source values only).
      </p>
    </div>
  );
}
