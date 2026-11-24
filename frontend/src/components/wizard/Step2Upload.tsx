'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import type { JobFile, KnowledgeFile } from '@/lib/api';

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

export default function Step2Upload({
  files,
  documents,
  extraJobs,
  onUpload,
  onRemoveFile,
  onRemoveDocument,
  disabled,
}: {
  files: JobFile[];
  documents: KnowledgeFile[];
  extraJobs: { id: string; title: string }[];
  onUpload: (files: File[]) => void;
  onRemoveFile: (file: JobFile) => void;
  onRemoveDocument: (doc: KnowledgeFile) => void;
  disabled: boolean;
}) {
  const [dragOver, setDragOver] = useState(false);

  const pick = (list: FileList | null) => {
    if (list && list.length > 0 && !disabled) onUpload(Array.from(list));
  };

  return (
    <div className="space-y-6">
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          pick(e.dataTransfer.files);
        }}
        className={`border-2 border-dashed rounded-xl p-8 text-center transition-all ${
          dragOver ? 'border-blue-500 bg-blue-50/50' : 'border-gray-200 bg-gray-50/50'
        }`}
      >
        <p className="text-sm font-semibold text-gray-700 mb-1">Drag and drop files here, or browse (several at once, any mix)</p>
        <p className="text-xs text-gray-400 mb-4">
          .xlsx, .csv and .tsv go to staging (the first one in this import, each further one in its own import); use
          .csv for tables larger than Excel&apos;s 1,048,576 rows. .pdf and .docx are parsed (OCR for scans) and
          indexed for search. Files are verified (signature, structure, size) before they are stored.
        </p>
        <label
          className={`inline-block px-4 py-2 bg-white border border-gray-300 rounded-lg text-xs font-semibold text-gray-700 shadow-sm ${
            disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer hover:bg-gray-50'
          }`}
        >
          Select files
          <input
            type="file"
            multiple
            className="hidden"
            accept=".xlsx,.csv,.tsv,.pdf,.docx"
            disabled={disabled}
            onChange={(e) => {
              pick(e.target.files);
              e.target.value = '';
            }}
          />
        </label>
      </div>

      {documents.length > 0 && (
        <div className="bg-emerald-50 border border-emerald-200 rounded-xl p-4 text-sm space-y-2">
          {documents.map((d) => (
            <div key={d.id} className="flex justify-between">
              <span className="font-semibold text-gray-800">{d.file_name}</span>
              <span className="flex items-center gap-3 text-xs text-gray-600">
                {d.chunks} chunks indexed (not published)
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => onRemoveDocument(d)}
                  aria-label={`Remove ${d.file_name}`}
                  title="Remove this file"
                  className="px-2 py-0.5 rounded border border-red-200 text-red-700 hover:bg-red-50 disabled:opacity-40"
                >
                  ✕ Remove
                </button>
              </span>
            </div>
          ))}
          <p className="text-xs text-gray-600">
            Documents do not go through mapping or approval here. Publish them from the{' '}
            <Link href="/knowledge" className="underline font-semibold text-blue-700">
              Knowledge page
            </Link>{' '}
            to make them searchable.
          </p>
        </div>
      )}

      {extraJobs.length > 0 && (
        <div className="bg-blue-50 border border-blue-200 rounded-xl p-4 text-sm space-y-1">
          <p className="text-xs text-gray-700">
            Additional spreadsheets were uploaded as separate imports. Open each to map and approve it:
          </p>
          {extraJobs.map((j) => (
            <div key={j.id}>
              <Link href={`/import/wizard/${j.id}`} className="underline font-semibold text-blue-700 text-xs">
                {j.title}
              </Link>
            </div>
          ))}
        </div>
      )}

      {files.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-xl divide-y">
          {files.map((f) => (
            <div key={f.id} className="p-4 flex justify-between items-center text-sm">
              <div>
                <div className="font-semibold text-gray-800">{f.file_name}</div>
                <div className="text-[11px] text-gray-400 font-mono truncate max-w-xl">sha256 {f.sha256_hash}</div>
              </div>
              <div className="flex items-center gap-4">
                <div className="text-right text-xs text-gray-500">
                  <div>{formatSize(f.file_size_bytes)}</div>
                  <div className="font-semibold text-emerald-700">{f.quarantine_status}</div>
                </div>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => onRemoveFile(f)}
                  aria-label={`Remove ${f.file_name}`}
                  title="Remove this file"
                  className="px-2 py-1 rounded border border-red-200 text-xs text-red-700 hover:bg-red-50 disabled:opacity-40"
                >
                  ✕ Remove
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
