'use client';

import React, { useState } from 'react';
import { ApiError, getToken, queryKnowledge, type Citation } from '@/lib/api';

interface SearchResult {
  query: string;
  answer: string;
  citations: Citation[];
  is_grounded: boolean;
  asked_at: string;
}

const SUGGESTIONS = [
  'ما هي شروط السداد المبكر للتمويل؟',
  'ما هي المستندات المطلوبة لمنح القرض للشركات؟',
  'ما هي نسبة الفائدة المعتمدة والحد الأقصى للتمويل؟',
];

function describeError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401) return 'غير مصرح: سجّل الدخول أولاً (401).';
    if (err.status === 0) return 'تعذر الاتصال بالخادم. تأكد من تشغيل الـ API.';
    return `فشل الطلب (${err.status}): ${err.message}`;
  }
  return 'حدث خطأ غير متوقع أثناء البحث.';
}

export default function KnowledgePage() {
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<SearchResult[]>([]);

  const handleSearch = async (searchQuery: string) => {
    const q = searchQuery.trim();
    if (!q) return;

    if (!getToken()) {
      setError('غير مصرح: لا توجد جلسة دخول. سجّل الدخول أولاً.');
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const data = await queryKnowledge(q, 5);
      setResults((prev) => [
        {
          query: q,
          answer: data.answer,
          citations: data.citations ?? [],
          is_grounded: data.is_grounded,
          asked_at: new Date().toLocaleTimeString(),
        },
        ...prev,
      ]);
    } catch (err) {
      // Never fabricate an answer: surface the failure.
      setError(describeError(err));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto py-8 px-4 space-y-6">
      <div className="bg-white p-6 rounded-2xl border border-gray-100 shadow-xs">
        <h1 className="text-2xl font-bold text-gray-900">
          قاعدة المعرفة والبحث الدلالي (AI Knowledge RAG)
        </h1>
        <p className="text-xs text-gray-500 mt-1">
          البحث في المستندات المعتمدة مع استخراج الإجابات الموثقة بأرقام الصفحات والمصدر.
        </p>
      </div>

      <div className="bg-white p-4 rounded-2xl border border-gray-200 shadow-sm space-y-3">
        <div className="flex gap-2">
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleSearch(query)}
            placeholder="اسأل عن أي معلومة في المستندات المعتمدة..."
            className="flex-1 px-4 py-3 border rounded-xl text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 text-gray-800"
          />
          <button
            onClick={() => handleSearch(query)}
            disabled={loading}
            className="px-6 py-3 bg-blue-600 text-white rounded-xl text-sm font-semibold hover:bg-blue-700 disabled:opacity-50 transition shadow-xs"
          >
            {loading ? 'جاري البحث...' : 'بحث في المستندات'}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1 text-xs text-gray-500">
          <span className="font-semibold text-gray-400">أسئلة مقترحة:</span>
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              onClick={() => {
                setQuery(s);
                handleSearch(s);
              }}
              className="px-2.5 py-1 bg-gray-100 hover:bg-gray-200 rounded-lg text-gray-700 transition"
            >
              {s}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="p-4 bg-red-50 border border-red-200 text-red-800 rounded-xl text-sm"
        >
          {error}
        </div>
      )}

      <div className="space-y-4">
        <h3 className="text-xs font-bold text-gray-400 uppercase tracking-wider">
          نتائج البحث ({results.length})
        </h3>

        {results.length === 0 && !error && (
          <div className="p-6 text-center text-sm text-gray-400 bg-white rounded-2xl border border-dashed border-gray-200">
            لا توجد نتائج بعد. اطرح سؤالاً للبدء.
          </div>
        )}

        {results.map((res, i) => (
          <div
            key={i}
            className="bg-white p-6 rounded-2xl border border-gray-100 shadow-xs space-y-4"
          >
            <div className="flex justify-between items-start">
              <div className="font-bold text-gray-900 text-base">❓ {res.query}</div>
              <span className="text-[11px] text-gray-400">{res.asked_at}</span>
            </div>

            <div
              className={
                res.is_grounded
                  ? 'p-4 bg-gray-50/70 rounded-xl border border-gray-100 text-sm leading-relaxed text-gray-800'
                  : 'p-4 bg-amber-50 rounded-xl border border-amber-200 text-sm leading-relaxed text-amber-900'
              }
            >
              {!res.is_grounded && (
                <div className="font-semibold mb-1">
                  غير موثق: لا توجد معلومات كافية في المستندات المعتمدة.
                </div>
              )}
              {res.answer}
            </div>

            {res.is_grounded && res.citations.length > 0 && (
              <div className="flex items-center gap-2 pt-2 border-t border-gray-50 text-xs">
                <span className="font-semibold text-gray-500">📌 المصادر:</span>
                <div className="flex flex-wrap gap-2">
                  {res.citations.map((c, idx) => (
                    <span
                      key={idx}
                      className="inline-flex items-center gap-1.5 px-3 py-1 bg-blue-50 text-blue-700 border border-blue-200 rounded-full font-mono text-[11px]"
                    >
                      <span>📄 {c.file_name}</span>
                      {c.page_no !== undefined && (
                        <span className="bg-blue-600 text-white text-[9px] px-1.5 rounded-full">
                          صفحة {c.page_no}
                        </span>
                      )}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
