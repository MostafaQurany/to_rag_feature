'use client';

import React from 'react';

interface AnalysisPreview {
  fileId: string;
  fileName: string;
  docType: 'SPREADSHEET' | 'CONTRACT' | 'POLICY_DOC' | 'UNSTRUCTURED';
  confidence: number;
  extractedPages: number;
  tablesDetected: number;
  ocrApplied: boolean;
}

export default function Step3Analyze({
  analyses,
}: {
  analyses: AnalysisPreview[];
}) {
  return (
    <div className="space-y-6">
      <div className="bg-blue-50/60 border border-blue-200 rounded-xl p-4 flex items-center justify-between text-xs text-blue-900">
        <div>
          <span className="font-bold">Docling 2.x Neural Parser Active:</span> Deep layout analysis, multi-column reading order, and table bounding boxes extracted.
        </div>
        <span className="px-2 py-0.5 bg-blue-600 text-white font-bold rounded text-[10px]">
          AST Ready
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {analyses.map((a) => (
          <div
            key={a.fileId}
            className="p-4 bg-white rounded-xl border border-gray-100 shadow-xs space-y-3"
          >
            <div className="flex justify-between items-start">
              <div>
                <h4 className="font-semibold text-gray-900 text-sm">{a.fileName}</h4>
                <span className="text-[10px] text-gray-400">UUID: {a.fileId.slice(0, 8)}...</span>
              </div>
              <span className="px-2 py-1 rounded bg-indigo-50 text-indigo-700 text-xs font-bold border border-indigo-200">
                {a.docType} ({(a.confidence * 100).toFixed(0)}%)
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 pt-2 border-t border-gray-50 text-center text-xs">
              <div className="bg-gray-50 p-2 rounded">
                <div className="text-gray-400 text-[10px]">Pages</div>
                <div className="font-bold text-gray-800">{a.extractedPages}</div>
              </div>
              <div className="bg-gray-50 p-2 rounded">
                <div className="text-gray-400 text-[10px]">Tables</div>
                <div className="font-bold text-gray-800">{a.tablesDetected}</div>
              </div>
              <div className="bg-gray-50 p-2 rounded">
                <div className="text-gray-400 text-[10px]">OCR</div>
                <div className="font-bold text-emerald-600">
                  {a.ocrApplied ? 'Tesseract' : 'Native Text'}
                </div>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
