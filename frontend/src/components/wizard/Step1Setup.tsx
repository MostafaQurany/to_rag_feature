'use client';

import React from 'react';

interface Step1SetupProps {
  importMode: string;
  setImportMode: (mode: string) => void;
  title: string;
  setTitle: (title: string) => void;
}

export default function Step1Setup({
  importMode,
  setImportMode,
  title,
  setTitle,
}: Step1SetupProps) {
  return (
    <div className="space-y-6">
      <div>
        <label className="block text-sm font-semibold text-gray-700 mb-2">
          Import Project Title
        </label>
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="e.g. Q4 Migration - Al-Noor Portfolio"
          className="w-full px-4 py-2 border rounded-lg focus:ring-2 focus:ring-blue-500 focus:outline-none text-gray-800 text-sm"
        />
      </div>

      <div>
        <label className="block text-sm font-semibold text-gray-700 mb-2">
          Import Strategy Mode
        </label>
        <div className="grid grid-cols-2 gap-4">
          <div
            onClick={() => setImportMode('DELTA')}
            className={`p-4 border rounded-xl cursor-pointer transition-all ${
              importMode === 'DELTA'
                ? 'border-blue-600 bg-blue-50/50 ring-1 ring-blue-600'
                : 'border-gray-200 hover:border-gray-300 bg-white'
            }`}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-semibold text-gray-900 text-sm">Incremental Delta</span>
              {importMode === 'DELTA' && (
                <span className="w-2.5 h-2.5 rounded-full bg-blue-600"></span>
              )}
            </div>
            <p className="text-xs text-gray-500">
              Only inserts new records and updates modified fields based on entity primary key match.
            </p>
          </div>

          <div
            onClick={() => setImportMode('FULL_SNAPSHOT')}
            className={`p-4 border rounded-xl cursor-pointer transition-all ${
              importMode === 'FULL_SNAPSHOT'
                ? 'border-blue-600 bg-blue-50/50 ring-1 ring-blue-600'
                : 'border-gray-200 hover:border-gray-300 bg-white'
            }`}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-semibold text-gray-900 text-sm">Full Snapshot Replace</span>
              {importMode === 'FULL_SNAPSHOT' && (
                <span className="w-2.5 h-2.5 rounded-full bg-blue-600"></span>
              )}
            </div>
            <p className="text-xs text-gray-500">
              Complete historical dataset ingestion with deep integrity verification.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
