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
  onUpload,
  disabled,
}: {
  files: JobFile[];
  documents: KnowledgeFile[];
  onUpload: (file: File) => void;
  disabled: boolean;
}) {
  const [dragOver, setDragOver] = useState(false);

  const pick = (list: FileList | null) => {
    if (list && list[0] && !disabled) onUpload(list[0]);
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
        <p className="text-sm font-semibold text-gray-700 mb-1">Drag and drop a file here, or browse</p>
        <p className="text-xs text-gray-400 mb-4">
          .xlsx is imported into staging. .pdf and .docx are parsed (OCR for scans) and indexed for search. Up to 50 MB;
          files are verified (signature, structure, size) before they are stored.
        </p>
        <label
          className={`inline-block px-4 py-2 bg-white border border-gray-300 rounded-lg text-xs font-semibold text-gray-700 shadow-sm ${
            disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer hover:bg-gray-50'
          }`}
        >
          Select file
          <input
            type="file"
            className="hidden"
            accept=".xlsx,.pdf,.docx"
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
              <span className="text-xs text-gray-600">{d.chunks} chunks indexed (not published)</span>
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

      {files.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-xl divide-y">
          {files.map((f) => (
            <div key={f.id} className="p-4 flex justify-between items-center text-sm">
              <div>
                <div className="font-semibold text-gray-800">{f.file_name}</div>
                <div className="text-[11px] text-gray-400 font-mono truncate max-w-xl">sha256 {f.sha256_hash}</div>
              </div>
              <div className="text-right text-xs text-gray-500">
                <div>{formatSize(f.file_size_bytes)}</div>
                <div className="font-semibold text-emerald-700">{f.quarantine_status}</div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
