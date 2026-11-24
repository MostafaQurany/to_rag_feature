'use client';

import RichAnswer, { isolateLtr } from '@/components/RichAnswer';
import ScopePicker from '@/components/ScopePicker';
import React, { useEffect, useState } from 'react';
import {
  ApiError,
  deleteKnowledgeFile,
  getToken,
  listKnowledgeFiles,
  publishFile,
  queryKnowledge,
  unpublishFile,
  uploadDocument,
  indexFile,
  getSuggestions,
  type Citation,
  type KnowledgeFile,
  type KnowledgeScope,
} from '@/lib/api';
import { useSession } from '@/lib/session';

interface SearchResult {
  query: string;
  answer: string;
  citations: Citation[];
  is_grounded: boolean;
  method?: 'structured_sql' | 'retrieval';
  note?: string | null;
  scope?: string | null;
  asked_at: string;
}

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
  const { isAdmin } = useSession();
  const [files, setFiles] = useState<KnowledgeFile[]>([]);
  const [docBusy, setDocBusy] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [scope, setScope] = useState<{ scope: KnowledgeScope; labels: Record<string, string> }>({
    scope: { file_ids: [], batch_ids: [] },
    labels: {},
  });

  const refreshSuggestions = async () => {
    try {
      setSuggestions(await getSuggestions('ar'));
    } catch {
      setSuggestions([]); // suggestions are a convenience: never block the page on them
    }
  };

  const refreshFiles = async () => {
    try {
      setFiles(await listKnowledgeFiles());
    } catch (err) {
      setDocError(describeError(err));
    }
    void refreshSuggestions(); // files changed (upload, publish, revoke, delete): the questions follow
  };

  useEffect(() => {
    let cancelled = false;
    getSuggestions('ar')
      .then((q) => {
        if (!cancelled) setSuggestions(q);
      })
      .catch(() => undefined);
    listKnowledgeFiles()
      .then((f) => {
        if (!cancelled) setFiles(f);
      })
      .catch((err) => {
        if (!cancelled) setDocError(describeError(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const docAction = async (fn: () => Promise<unknown>) => {
    setDocBusy(true);
    setDocError(null);
    try {
      await fn();
      await refreshFiles();
    } catch (err) {
      setDocError(describeError(err));
    } finally {
      setDocBusy(false);
    }
  };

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
      const data = await queryKnowledge(q, 5, scope.scope);
      setResults((prev) => [
        {
          query: q,
          answer: data.answer,
          citations: data.citations ?? [],
          is_grounded: data.is_grounded,
          method: data.method,
          note: data.note,
          scope: data.scope,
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

      <section className="bg-white p-4 rounded-2xl border border-gray-200 shadow-sm space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-bold text-gray-800">Documents (PDF / DOCX)</h2>
          <label
            className={`px-3 py-1.5 border rounded-lg text-xs font-semibold ${
              docBusy ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer hover:bg-gray-50'
            }`}
          >
            {docBusy ? 'Working…' : 'Upload document'}
            <input
              type="file"
              accept=".pdf,.docx"
              className="hidden"
              disabled={docBusy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = '';
                if (file) void docAction(() => uploadDocument(file));
              }}
            />
          </label>
        </div>
        <p className="text-[11px] text-gray-500">
          Uploaded documents are parsed (OCR for scans) and indexed, but stay invisible to search until they are
          published.
        </p>
        {docError && (
          <div role="alert" className="p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
            {docError}
          </div>
        )}
        {files.length === 0 ? (
          <p className="text-xs text-gray-400">No documents uploaded yet.</p>
        ) : (
          <ul className="divide-y text-xs">
            {files.map((f) => {
              const live = f.chunks > 0 && f.published_chunks === f.chunks;
              return (
                <li key={f.id} className="py-2 flex items-center justify-between gap-3">
                  <span>
                    <span className="font-medium text-gray-800">{f.file_name}</span>
                    <span className="ml-2 text-gray-400">{f.chunks} chunks</span>
                    <span
                      className={`ml-2 px-1.5 py-0.5 rounded font-semibold ${
                        live ? 'bg-emerald-50 text-emerald-700' : 'bg-gray-100 text-gray-600'
                      }`}
                    >
                      {live ? 'published' : 'not published'}
                    </span>
                  </span>
                  <span className="flex gap-3">
                    {f.chunks === 0 ? (
                      <button
                        disabled={docBusy}
                        onClick={() => docAction(() => indexFile(f.id))}
                        className="text-amber-700 hover:underline disabled:opacity-40"
                      >
                        index failed - retry
                      </button>
                    ) : (
                      <button
                        disabled={docBusy}
                        onClick={() => docAction(() => (live ? unpublishFile(f.id) : publishFile(f.id)))}
                        className="text-blue-700 hover:underline disabled:opacity-40"
                      >
                        {live ? 'revoke' : 'publish'}
                      </button>
                    )}
                    {isAdmin && (
                      confirmDelete === f.id ? (
                        <span className="flex gap-2">
                          <button
                            disabled={docBusy}
                            onClick={() => {
                              setConfirmDelete(null);
                              void docAction(() => deleteKnowledgeFile(f.id));
                            }}
                            className="text-red-700 font-semibold hover:underline disabled:opacity-40"
                          >
                            confirm delete
                          </button>
                          <button onClick={() => setConfirmDelete(null)} className="text-gray-600 hover:underline">
                            cancel
                          </button>
                        </span>
                      ) : (
                        <button
                          disabled={docBusy}
                          onClick={() => setConfirmDelete(f.id)}
                          title="Deletes the file and its search index"
                          className="text-red-700 hover:underline disabled:opacity-40"
                        >
                          delete
                        </button>
                      )
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <div className="bg-white p-4 rounded-2xl border border-gray-200 shadow-sm space-y-3">
        <ScopePicker value={scope} onChange={setScope} />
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
          <span className="font-semibold text-gray-400">أسئلة مقترحة من ملفاتك:</span>
          {suggestions.length === 0 && (
            <span className="text-gray-400">ارفع مستندات وانشرها، أو اعتمد ملف بيانات، لتظهر أسئلة مبنية عليها.</span>
          )}
          {suggestions.map((s) => (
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
              <RichAnswer text={res.answer} />
            </div>

            {res.scope && (
              <div className="text-[11px] px-3 py-1.5 rounded-lg border bg-blue-50 border-blue-200 text-blue-900">
                {isolateLtr(res.scope)}
              </div>
            )}

            {res.note && (
              <div
                className={`text-[11px] px-3 py-2 rounded-lg border ${
                  res.method === 'structured_sql'
                    ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                    : 'bg-amber-50 border-amber-200 text-amber-900'
                }`}
              >
                {res.method === 'structured_sql' && <b className="mr-1">SQL</b>}
                {isolateLtr(res.note)}
              </div>
            )}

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
                      {c.sheet !== undefined && c.row !== undefined && (
                        <span className="bg-blue-600 text-white text-[9px] px-1.5 rounded-full">
                          {c.sheet} · row {c.row}
                        </span>
                      )}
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
