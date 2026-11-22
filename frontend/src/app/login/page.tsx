'use client';

import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { ApiError, login, registerTenant } from '@/lib/api';

export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({
    tenant_slug: '',
    email: '',
    password: '',
    company_name: '',
    admin_name: '',
  });

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mode === 'login') {
        await login(form.tenant_slug, form.email, form.password);
      } else {
        await registerTenant({
          company_name: form.company_name,
          slug: form.tenant_slug,
          admin_name: form.admin_name,
          admin_email: form.email,
          admin_password: form.password,
        });
      }
      router.replace('/dashboard');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Unexpected error.');
    } finally {
      setBusy(false);
    }
  };

  const input =
    'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500';

  return (
    <div className="min-h-screen flex items-center justify-center bg-gray-50 p-6">
      <form
        onSubmit={submit}
        className="w-full max-w-md bg-white p-8 rounded-2xl border border-gray-100 shadow-sm space-y-4"
      >
        <h1 className="text-xl font-bold text-gray-900">
          {mode === 'login' ? 'Sign in to your company' : 'Register a new company'}
        </h1>

        {mode === 'register' && (
          <>
            <label className="block text-xs font-semibold text-gray-600">
              Company name
              <input required className={input} value={form.company_name} onChange={set('company_name')} />
            </label>
            <label className="block text-xs font-semibold text-gray-600">
              Your name
              <input required className={input} value={form.admin_name} onChange={set('admin_name')} />
            </label>
          </>
        )}

        <label className="block text-xs font-semibold text-gray-600">
          Company ID (slug)
          <input
            required
            className={input}
            value={form.tenant_slug}
            onChange={set('tenant_slug')}
            autoComplete="organization"
          />
        </label>
        <label className="block text-xs font-semibold text-gray-600">
          Email
          <input required type="email" className={input} value={form.email} onChange={set('email')} autoComplete="email" />
        </label>
        <label className="block text-xs font-semibold text-gray-600">
          Password
          <input
            required
            type="password"
            className={input}
            value={form.password}
            onChange={set('password')}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          />
        </label>

        {error && (
          <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={busy}
          className="w-full px-4 py-2.5 bg-blue-600 text-white rounded-lg text-sm font-semibold hover:bg-blue-700 disabled:opacity-50"
        >
          {busy ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create company'}
        </button>

        <button
          type="button"
          onClick={() => {
            setMode(mode === 'login' ? 'register' : 'login');
            setError(null);
          }}
          className="w-full text-xs text-blue-700 hover:underline"
        >
          {mode === 'login' ? 'New company? Register' : 'Already registered? Sign in'}
        </button>
      </form>
    </div>
  );
}
