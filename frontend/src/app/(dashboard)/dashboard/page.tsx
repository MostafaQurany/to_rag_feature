'use client';

import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import { ApiError, listJobs, type ImportJob } from '@/lib/api';
import { useSession } from '@/lib/session';

export default function DashboardPage() {
  const [jobs, setJobs] = useState<ImportJob[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { session } = useSession();

  useEffect(() => {
    listJobs()
      .then(setJobs)
      .catch((e) => setError(e instanceof ApiError ? e.message : 'Failed to load.'));
  }, []);

  const count = (status: string) => jobs?.filter((j) => j.status === status).length ?? 0;
  const tile = (label: string, value: number | string) => (
    <div className="p-5 bg-white rounded-2xl border border-gray-100">
      <div className="text-3xl font-bold text-gray-900">{value}</div>
      <div className="text-xs text-gray-500 mt-1">{label}</div>
    </div>
  );

  return (
    <div className="max-w-5xl mx-auto py-8 px-4 space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-gray-900">Dashboard</h1>
        {session && <p className="text-xs text-gray-500 mt-1">{session.tenant_name} · role {session.role}</p>}
      </div>

      {error && (
        <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
          {error}
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {tile('Imports', jobs?.length ?? '…')}
        {tile('Awaiting review', jobs ? count('STAGING') : '…')}
        {tile('Committed', jobs ? count('COMMITTED') : '…')}
        {tile('Failed', jobs ? count('FAILED') : '…')}
      </div>

      <div className="flex gap-3">
        <Link href="/import/wizard/new" className="px-4 py-2 bg-blue-600 text-white rounded-lg text-sm font-semibold">
          New import
        </Link>
        <Link href="/knowledge" className="px-4 py-2 border rounded-lg text-sm font-semibold text-gray-700">
          Search knowledge
        </Link>
      </div>

      {jobs && jobs.length > 0 && (
        <div className="bg-white border border-gray-100 rounded-2xl divide-y">
          {jobs.slice(0, 5).map((j) => (
            <Link key={j.id} href={`/import/wizard/${j.id}`} className="flex justify-between p-4 text-sm hover:bg-gray-50">
              <span className="font-medium text-gray-800">{j.title}</span>
              <span className="text-xs text-gray-500">{j.status}</span>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
