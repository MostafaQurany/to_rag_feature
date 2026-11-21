'use client';

import React from 'react';

export default function Step7Approve({
  approverEmail,
  comment,
  setComment,
  hasAgreed,
  setHasAgreed,
}: {
  approverEmail: string;
  comment: string;
  setComment: (val: string) => void;
  hasAgreed: boolean;
  setHasAgreed: (val: boolean) => void;
}) {
  return (
    <div className="space-y-6">
      <div className="p-4 bg-amber-50 border border-amber-200 rounded-xl text-amber-900 text-xs">
        <span className="font-bold">Human Sign-off Mandatory:</span> Extracted data remains locked in staging and is never published or committed into the production entity database or RAG vector index without explicit authorized approval.
      </div>

      <div className="bg-white p-5 rounded-xl border border-gray-100 shadow-xs space-y-4">
        <div>
          <label className="block text-xs font-bold text-gray-500 uppercase tracking-wider mb-1">
            Authorizing User
          </label>
          <div className="text-sm font-semibold text-gray-800">{approverEmail}</div>
        </div>

        <div>
          <label className="block text-xs font-bold text-gray-500 uppercase tracking-wider mb-1">
            Audit Trail & Approval Notes
          </label>
          <textarea
            rows={3}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder="Add compliance notes or sign-off remarks..."
            className="w-full p-3 border rounded-lg text-xs text-gray-800 focus:ring-1 focus:ring-blue-500 focus:outline-none"
          ></textarea>
        </div>

        <div className="flex items-center space-x-2 pt-2">
          <input
            type="checkbox"
            id="agreement"
            checked={hasAgreed}
            onChange={(e) => setHasAgreed(e.target.checked)}
            className="w-4 h-4 rounded text-blue-600 focus:ring-blue-500 cursor-pointer"
          />
          <label htmlFor="agreement" className="text-xs text-gray-700 font-medium cursor-pointer">
            I certify that all mapped records, decimal calculations, and cell overrides have been inspected and meet compliance requirements.
          </label>
        </div>
      </div>
    </div>
  );
}
