'use client';

import React from 'react';

export default function Step8Complete({
  committedCount,
  indexedChunks,
  durationSec,
}: {
  committedCount: number;
  indexedChunks: number;
  durationSec: number;
}) {
  return (
    <div className="text-center py-6 space-y-6">
      <div className="w-16 h-16 mx-auto rounded-full bg-emerald-100 text-emerald-600 flex items-center justify-center text-2xl font-bold">
        ✓
      </div>

      <div>
        <h3 className="text-xl font-bold text-gray-900">Import & Ingestion Successful</h3>
        <p className="text-xs text-gray-500 mt-1">
          Data has been safely committed to production tables and vector index.
        </p>
      </div>

      <div className="grid grid-cols-3 gap-4 max-w-lg mx-auto text-left">
        <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
          <div className="text-[10px] text-gray-400 font-bold uppercase">Committed Entities</div>
          <div className="text-xl font-bold text-gray-800">{committedCount}</div>
        </div>

        <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
          <div className="text-[10px] text-gray-400 font-bold uppercase">Vector Chunks</div>
          <div className="text-xl font-bold text-gray-800">{indexedChunks}</div>
        </div>

        <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
          <div className="text-[10px] text-gray-400 font-bold uppercase">Elapsed Time</div>
          <div className="text-xl font-bold text-gray-800">{durationSec}s</div>
        </div>
      </div>

      <div className="flex justify-center space-x-3 pt-4">
        <button
          onClick={() => alert('Exporting PostgreSQL Records as CSV...')}
          className="px-4 py-2 border rounded-lg text-xs font-semibold text-gray-700 hover:bg-gray-50 shadow-2xs"
        >
          Download Verified CSV
        </button>
        <button
          onClick={() => (window.location.href = '/knowledge')}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg text-xs font-semibold hover:bg-blue-700 shadow-2xs"
        >
          Explore Knowledge Base (RAG)
        </button>
      </div>
    </div>
  );
}
