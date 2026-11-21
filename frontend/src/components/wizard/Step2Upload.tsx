'use client';

import React, { useState } from 'react';

interface UploadedFileMeta {
  id: string;
  name: string;
  size: string;
  mime: string;
  status: 'QUARANTINED' | 'VERIFIED' | 'REJECTED';
  sha256: string;
}

export default function Step2Upload({
  files,
  onUploadSimulate,
}: {
  files: UploadedFileMeta[];
  onUploadSimulate: (file: File) => void;
}) {
  const [dragOver, setDragOver] = useState(false);

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      onUploadSimulate(e.dataTransfer.files[0]);
    }
  };

  return (
    <div className="space-y-6">
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDrop}
        className={`border-2 border-dashed rounded-xl p-8 text-center transition-all ${
          dragOver ? 'border-blue-500 bg-blue-50/50' : 'border-gray-200 bg-gray-50/50'
        }`}
      >
        <div className="w-12 h-12 mx-auto mb-3 rounded-full bg-blue-100 text-blue-600 flex items-center justify-center font-bold">
          ↑
        </div>
        <p className="text-sm font-semibold text-gray-700 mb-1">
          Drag and drop files here, or browse
        </p>
        <p className="text-xs text-gray-400 mb-4">
          Supported formats: PDF (native & scanned OCR), Excel (.xlsx), Word (.docx)
        </p>
        <label className="cursor-pointer inline-block px-4 py-2 bg-white border border-gray-300 rounded-lg text-xs font-semibold text-gray-700 hover:bg-gray-50 shadow-sm">
          Select Document
          <input
            type="file"
            className="hidden"
            accept=".pdf,.xlsx,.docx"
            onChange={(e) => {
              if (e.target.files && e.target.files[0]) {
                onUploadSimulate(e.target.files[0]);
              }
            }}
          />
        </label>
      </div>

      <div>
        <h3 className="text-xs font-bold text-gray-500 uppercase tracking-wider mb-3">
          Quarantined Documents ({files.length})
        </h3>
        <div className="space-y-2">
          {files.map((f) => (
            <div
              key={f.id}
              className="flex items-center justify-between p-3 bg-white rounded-lg border border-gray-100 text-xs shadow-2xs"
            >
              <div className="flex items-center space-x-3">
                <span className="font-bold text-gray-400">📄</span>
                <div>
                  <div className="font-semibold text-gray-800">{f.name}</div>
                  <div className="text-gray-400 font-mono text-[10px]">
                    SHA-256: {f.sha256.slice(0, 16)}... | {f.size}
                  </div>
                </div>
              </div>
              <span
                className={`px-2.5 py-1 rounded-full text-[10px] font-bold ${
                  f.status === 'VERIFIED'
                    ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                    : f.status === 'QUARANTINED'
                    ? 'bg-amber-50 text-amber-700 border border-amber-200'
                    : 'bg-rose-50 text-rose-700 border border-rose-200'
                }`}
              >
                {f.status}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
