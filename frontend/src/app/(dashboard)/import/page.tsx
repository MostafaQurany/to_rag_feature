'use client';

import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import { ApiError, listJobs, type ImportJob } from '@/lib/api';

export default function ImportHistoryPage() {
  const [jobs, setJobs] = useState<ImportJob[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listJobs()
      .then(setJobs)
      .catch((e) => setError(e instanceof ApiError ? e.message : 'Failed to load imports.'));
  }, []);

  return (
    <div className="max-w-5xl mx-auto py-8 px-4 space-y-6">
      <div className="flex justify-between items-center">
        <h1 className="text-2xl font-bold text-gray-900">Imports</h1>
        <Link
          href="/import/wizard/new"
          className="px-4 py-2 bg-blue-600 text-white rounded-lg text-sm font-semibold hover:bg-blue-700"
        >
          New import
        </Link>
      </div>

      {error && (
        <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </div>
      )}

      {jobs === null && !error && <p className="text-sm text-gray-400">Loading…</p>}
      {jobs?.length === 0 && (
        <p className="p-6 text-center text-sm text-gray-400 bg-white rounded-2xl border border-dashed border-gray-200">
          No imports yet.
        </p>
      )}

      {jobs && jobs.length > 0 && (
        <div className="bg-white border border-gray-100 rounded-2xl divide-y">
          {jobs.map((j) => (
            <Link
              key={j.id}
              href={`/import/wizard/${j.id}`}
              className="flex justify-between items-center p-4 hover:bg-gray-50"
            >
              <div>
                <div className="text-sm font-semibold text-gray-800">{j.title}</div>
                <div className="text-[11px] text-gray-400 font-mono">{j.id}</div>
                {j.error_message && <div className="text-xs text-red-700 mt-1">{j.error_message}</div>}
              </div>
              <div className="text-right text-xs">
                <div className="px-2 py-0.5 rounded-full bg-gray-100 text-gray-700 font-semibold inline-block">
                  {j.status}
                </div>
                <div className="text-gray-400 mt-1">{j.import_mode}</div>
              </div>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
