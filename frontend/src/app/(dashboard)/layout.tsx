'use client';

import React, { useEffect } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { logout } from '@/lib/api';
import { useSession } from '@/lib/session';

const NAV = [
  { href: '/dashboard', label: 'Dashboard' },
  { href: '/import', label: 'Imports' },
  { href: '/schemas', label: 'Schemas' },
  { href: '/explorer', label: 'Explorer' },
  { href: '/knowledge', label: 'Knowledge' },
  { href: '/settings', label: 'Settings' },
];

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { hydrated, token, session } = useSession();
  const tenant = session?.tenant_name ?? '';

  useEffect(() => {
    if (hydrated && !token) router.replace('/login');
  }, [hydrated, token, router]);

  if (!hydrated || !token) {
    return <div className="p-10 text-center text-sm text-gray-400">Checking session…</div>;
  }

  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-100">
        <div className="max-w-6xl mx-auto px-4 h-14 flex items-center justify-between">
          <nav className="flex items-center gap-1">
            {NAV.map((n) => (
              <Link
                key={n.href}
                href={n.href}
                className={`px-3 py-1.5 rounded-lg text-sm font-medium ${
                  pathname.startsWith(n.href)
                    ? 'bg-blue-50 text-blue-700'
                    : 'text-gray-600 hover:bg-gray-100'
                }`}
              >
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="flex items-center gap-3 text-xs text-gray-500">
            <span>{tenant}</span>
            <button
              onClick={() => {
                logout();
                router.replace('/login');
              }}
              className="px-3 py-1.5 border rounded-lg font-semibold text-gray-700 hover:bg-gray-50"
            >
              Sign out
            </button>
          </div>
        </div>
      </header>
      <main>{children}</main>
    </div>
  );
}
