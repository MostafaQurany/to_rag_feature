import Link from 'next/link';

export default function HomePage() {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-gray-50 p-6 text-center">
      <div className="max-w-2xl bg-white p-10 rounded-2xl shadow-sm border border-gray-100">
        <span className="px-3 py-1 text-xs font-semibold uppercase tracking-wider text-blue-700 bg-blue-100 rounded-full">
          Enterprise Data Engine
        </span>
        <h1 className="text-3xl font-extrabold text-gray-900 mt-4 mb-2">
          Intelligent Document Intelligence & Onboarding
        </h1>
        <p className="text-gray-600 mb-8">
          Import spreadsheets, map columns, validate with deterministic rules, approve as a human
          reviewer, and search approved content with cited sources.
        </p>
        <div className="flex gap-4 justify-center">
          <Link
            href="/login"
            className="px-6 py-3 bg-blue-600 text-white rounded-lg font-medium hover:bg-blue-700 transition"
          >
            Sign in
          </Link>
          <Link
            href="/import/wizard/new"
            className="px-6 py-3 border border-gray-300 text-gray-700 rounded-lg font-medium hover:bg-gray-50 transition"
          >
            Start an import
          </Link>
        </div>
      </div>
    </div>
  );
}
