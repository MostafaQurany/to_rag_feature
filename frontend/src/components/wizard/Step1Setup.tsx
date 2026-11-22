'use client';

import React from 'react';

interface Step1SetupProps {
  title: string;
  setTitle: (title: string) => void;
  importMode: 'DELTA' | 'FULL_SNAPSHOT';
  setImportMode: (mode: 'DELTA' | 'FULL_SNAPSHOT') => void;
  locked: boolean;
}

const MODES = [
  {
    id: 'DELTA' as const,
    name: 'Incremental update (default)',
    text: 'The file contains additions and changes only. Records missing from the file are never touched.',
  },
  {
    id: 'FULL_SNAPSHOT' as const,
    name: 'Full snapshot',
    text: 'The file is the complete current dataset. Existing records missing from it can be retired, but only after you explicitly confirm at approval.',
  },
];

export default function Step1Setup({ title, setTitle, importMode, setImportMode, locked }: Step1SetupProps) {
  return (
    <div className="space-y-6 max-w-2xl">
      <label className="block text-xs font-semibold text-gray-600">
        Import title
        <input
          value={title}
          disabled={locked}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="e.g. Loan portfolio, March 2026"
          className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg text-sm disabled:bg-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </label>

      <fieldset className="space-y-3" disabled={locked}>
        <legend className="text-xs font-semibold text-gray-600 mb-1">Import strategy</legend>
        {MODES.map((m) => (
          <label
            key={m.id}
            className={`flex gap-3 p-4 border rounded-xl cursor-pointer ${
              importMode === m.id ? 'border-blue-500 bg-blue-50/50' : 'border-gray-200 bg-white'
            } ${locked ? 'opacity-70 cursor-not-allowed' : ''}`}
          >
            <input
              type="radio"
              name="mode"
              checked={importMode === m.id}
              onChange={() => setImportMode(m.id)}
              className="mt-1"
            />
            <span>
              <span className="block text-sm font-semibold text-gray-800">{m.name}</span>
              <span className="block text-xs text-gray-500 mt-0.5">{m.text}</span>
            </span>
          </label>
        ))}
      </fieldset>
    </div>
  );
}
