'use client';

import React, { useState } from 'react';
import Step1Setup from './Step1Setup';
import Step2Upload from './Step2Upload';
import Step3Analyze from './Step3Analyze';
import Step4Mapping from './Step4Mapping';
import Step5Validate from './Step5Validate';
import Step6Preview from './Step6Preview';
import Step7Approve from './Step7Approve';
import Step8Complete from './Step8Complete';

const WIZARD_STEPS = [
  { id: 1, title: 'Setup', description: 'Select company and import strategy' },
  { id: 2, title: 'Upload', description: 'Upload and quarantine files' },
  { id: 3, title: 'Analyze', description: 'Docling layout, OCR & AST parsing' },
  { id: 4, title: 'Map Fields', description: 'AI Schema & column mapping' },
  { id: 5, title: 'Validate', description: 'Deterministic rules & cell audit' },
  { id: 6, title: 'Preview', description: 'Diffs & change comparison' },
  { id: 7, title: 'Approve', description: 'Human authorization gate' },
  { id: 8, title: 'Complete', description: 'Commit to SQL & vector index' },
];

export default function WizardContainer({ jobId }: { jobId: string }) {
  const [currentStep, setCurrentStep] = useState(1);

  // Wizard state across steps
  const [title, setTitle] = useState('Loan Portfolio Onboarding');
  const [importMode, setImportMode] = useState('DELTA');

  const [files, setFiles] = useState([
    {
      id: 'file-01',
      name: 'customers_batch_2026.xlsx',
      size: '2.4 MB',
      mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      status: 'VERIFIED' as const,
      sha256: '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08',
    },
    {
      id: 'file-02',
      name: 'loan_contracts_terms.pdf',
      size: '1.1 MB',
      mime: 'application/pdf',
      status: 'VERIFIED' as const,
      sha256: '5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8',
    },
  ]);

  const [analyses] = useState([
    {
      fileId: 'file-01',
      fileName: 'customers_batch_2026.xlsx',
      docType: 'SPREADSHEET' as const,
      confidence: 0.98,
      extractedPages: 1,
      tablesDetected: 1,
      ocrApplied: false,
    },
    {
      fileId: 'file-02',
      fileName: 'loan_contracts_terms.pdf',
      docType: 'CONTRACT' as const,
      confidence: 0.94,
      extractedPages: 12,
      tablesDetected: 4,
      ocrApplied: false,
    },
  ]);

  const [mappings, setMappings] = useState([
    { rawHeader: 'الرقم القومي', mappedField: 'national_id', confidence: 0.99, matchType: 'SYNONYM' as const },
    { rawHeader: 'اسم العميل', mappedField: 'full_name', confidence: 0.95, matchType: 'SYNONYM' as const },
    { rawHeader: 'قيمة التمويل', mappedField: 'principal_amount', confidence: 0.92, matchType: 'SYNONYM' as const },
    { rawHeader: 'تاريخ الصرف', mappedField: 'disbursement_date', confidence: 0.96, matchType: 'SYNONYM' as const },
    { rawHeader: 'الحالة', mappedField: 'status', confidence: 0.88, matchType: 'EXACT' as const },
  ]);

  const [stagingRows, setStagingRows] = useState([
    {
      rowId: 'row-1',
      sourceRow: 2,
      data: { full_name: 'شركة النور للمقاولات', principal_amount: '500000.00' },
      isValid: true,
      errors: [],
    },
    {
      rowId: 'row-2',
      sourceRow: 3,
      data: { full_name: 'أحمد محمود علي', principal_amount: '125000.50' },
      isValid: true,
      errors: [],
    },
    {
      rowId: 'row-3',
      sourceRow: 4,
      data: { full_name: 'مؤسسة السلام', principal_amount: '75000.00' },
      isValid: true,
      errors: [],
    },
  ]);

  const [approvalComment, setApprovalComment] = useState('Audited and verified against bank statements.');
  const [hasAgreed, setHasAgreed] = useState(false);

  const handleUpdateMapping = (header: string, field: string) => {
    setMappings((prev) =>
      prev.map((m) => (m.rawHeader === header ? { ...m, mappedField: field } : m))
    );
  };

  const handleCellEdit = (rowId: string, field: string, val: any) => {
    setStagingRows((prev) =>
      prev.map((r) =>
        r.rowId === rowId ? { ...r, data: { ...r.data, [field]: val } } : r
      )
    );
  };

  const handleSimulateUpload = (file: File) => {
    const newFile = {
      id: `file-${Date.now()}`,
      name: file.name,
      size: `${(file.size / 1024).toFixed(1)} KB`,
      mime: file.type || 'application/octet-stream',
      status: 'VERIFIED' as const,
      sha256: 'a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0',
    };
    setFiles((prev) => [...prev, newFile]);
  };

  return (
    <div className="max-w-6xl mx-auto p-6 bg-white rounded-xl shadow-sm border border-gray-100">
      <div className="mb-8 border-b pb-4 flex justify-between items-center">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">8-Step Data Import Wizard</h1>
          <p className="text-xs text-gray-500 mt-1">Active Job ID: <span className="font-mono text-gray-700">{jobId}</span></p>
        </div>
        <span className="px-3 py-1 bg-emerald-50 text-emerald-700 border border-emerald-200 rounded-full text-xs font-semibold">
          Tenant Isolated
        </span>
      </div>

      {/* Stepper Header */}
      <div className="grid grid-cols-4 md:grid-cols-8 gap-2 mb-8">
        {WIZARD_STEPS.map((step) => {
          const isActive = step.id === currentStep;
          const isPassed = step.id < currentStep;
          return (
            <div
              key={step.id}
              onClick={() => setCurrentStep(step.id)}
              className={`cursor-pointer p-2 rounded-lg text-center border transition-all ${
                isActive
                  ? 'border-blue-600 bg-blue-50 text-blue-700 font-semibold shadow-xs'
                  : isPassed
                  ? 'border-emerald-500 bg-emerald-50 text-emerald-700'
                  : 'border-gray-200 text-gray-400 hover:border-gray-300'
              }`}
            >
              <div className="text-[10px] uppercase tracking-wider font-bold">Step {step.id}</div>
              <div className="text-xs truncate">{step.title}</div>
            </div>
          );
        })}
      </div>

      {/* Active Step Canvas */}
      <div className="p-6 bg-gray-50/50 rounded-xl border border-gray-200 min-h-[380px] flex flex-col justify-between">
        <div>
          <div className="mb-6">
            <h2 className="text-lg font-bold text-gray-800">
              Step {currentStep}: {WIZARD_STEPS[currentStep - 1].title}
            </h2>
            <p className="text-xs text-gray-500">
              {WIZARD_STEPS[currentStep - 1].description}
            </p>
          </div>

          {currentStep === 1 && (
            <Step1Setup
              title={title}
              setTitle={setTitle}
              importMode={importMode}
              setImportMode={setImportMode}
            />
          )}

          {currentStep === 2 && (
            <Step2Upload
              files={files}
              onUploadSimulate={handleSimulateUpload}
            />
          )}

          {currentStep === 3 && (
            <Step3Analyze analyses={analyses} />
          )}

          {currentStep === 4 && (
            <Step4Mapping
              mappings={mappings}
              onUpdateMapping={handleUpdateMapping}
            />
          )}

          {currentStep === 5 && (
            <Step5Validate
              qualityScore={0.96}
              stagingRows={stagingRows}
              onCellEdit={handleCellEdit}
            />
          )}

          {currentStep === 6 && (
            <Step6Preview
              diff={{ newCount: 3, unchangedCount: 15, updatedCount: 2 }}
            />
          )}

          {currentStep === 7 && (
            <Step7Approve
              approverEmail="admin@company.com"
              comment={approvalComment}
              setComment={setApprovalComment}
              hasAgreed={hasAgreed}
              setHasAgreed={setHasAgreed}
            />
          )}

          {currentStep === 8 && (
            <Step8Complete
              committedCount={stagingRows.length}
              indexedChunks={18}
              durationSec={4.2}
            />
          )}
        </div>

        {/* Step Navigation Controls */}
        <div className="flex justify-between items-center mt-8 pt-4 border-t border-gray-200">
          <button
            disabled={currentStep === 1}
            onClick={() => setCurrentStep((prev) => Math.max(1, prev - 1))}
            className="px-4 py-2 border rounded-lg text-xs font-semibold text-gray-600 disabled:opacity-40 hover:bg-white transition-colors"
          >
            Previous
          </button>
          <button
            disabled={currentStep === 8 || (currentStep === 7 && !hasAgreed)}
            onClick={() => setCurrentStep((prev) => Math.min(8, prev + 1))}
            className="px-5 py-2 bg-blue-600 text-white rounded-lg text-xs font-semibold disabled:opacity-40 hover:bg-blue-700 shadow-xs transition-colors"
          >
            {currentStep === 7 ? 'Authorize & Commit Production Data' : 'Continue to Next Step'}
          </button>
        </div>
      </div>
    </div>
  );
}
