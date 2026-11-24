'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ApiError,
  analyzeJob,
  splitTables,
  dryRunJob,
  approveJob,
  createJob,
  getJob,
  listSchemas,
  getStagingSummary,
  processJob,
  rollbackJob,
  suggestMapping,
  deleteKnowledgeFile,
  applyRules,
  extendSchema,
  removeJobFile,
  suggestPolicyRules,
  suggestRules,
  type PolicyRule,
  type RuleSuggestion,
  schemaFromFile,
  suggestSchema,
  type NewColumn,
  uploadDocument,
  uploadFile,
  type ApprovalResult,
  type JobFile,
  type KnowledgeFile,
  type ImportJob,
  type JobAnalysis,
  type SchemaInfo,
  type StagingSummary,
} from '@/lib/api';
import { useSession } from '@/lib/session';
import Step1Setup from './Step1Setup';
import Step2Upload from './Step2Upload';
import Step3Analyze from './Step3Analyze';
import Step4Mapping, { NEW_FIELD } from './Step4Mapping';
import Step5Validate from './Step5Validate';
import Step6Preview from './Step6Preview';
import Step7Approve from './Step7Approve';
import Step8Complete from './Step8Complete';

/** A sheet's columns with the sample values the server uses to infer a type for new fields. */
function columnsOf(
  sheet: { headers: string[]; preview_rows: Record<string, unknown>[]; column_samples?: Record<string, string[]> },
  refs: Record<string, { schema: string; field: string }> = {},
): NewColumn[] {
  return sheet.headers.map((h) => ({
    source_column: h,
    ...(refs[h] ? { references_schema: refs[h].schema, references_field: refs[h].field } : {}),
    // values sampled over the whole table (server side); the preview's first rows only as a fallback
    sample_values: (sheet.column_samples?.[h]?.length
      ? sheet.column_samples[h]
      : sheet.preview_rows
          .map((r) => r[h])
          .filter((v) => v !== null && v !== undefined && v !== '')
          .map(String)
    ).slice(0, 300),
  }));
}

const WIZARD_STEPS = [
  { id: 1, title: 'Setup', description: 'Name the import and choose its strategy' },
  { id: 2, title: 'Upload', description: 'Upload and verify the spreadsheet (or a PDF/DOCX document)' },
  { id: 3, title: 'Analyze', description: 'Sheets, headers and a data preview' },
  { id: 4, title: 'Map Fields', description: 'Choose the schema and map columns' },
  { id: 5, title: 'Validate', description: 'Review rule results and correct cells' },
  { id: 6, title: 'Preview', description: 'Summary before the approval gate' },
  { id: 7, title: 'Approve', description: 'Human authorization' },
  { id: 8, title: 'Complete', description: 'Result of the commit' },
];

const POLL_MS = 1000;
const POLL_MAX = 600;

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401) return 'Your session expired. Please sign in again.';
    return err.message;
  }
  return 'Unexpected error.';
}

export default function WizardContainer({ jobId }: { jobId: string }) {
  const { isAdmin } = useSession();
  const [step, setStep] = useState(1);
  const [maxStep, setMaxStep] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [indexedDocs, setIndexedDocs] = useState<KnowledgeFile[]>([]);
  const [extraJobs, setExtraJobs] = useState<{ id: string; title: string }[]>([]);
  const [commitNote, setCommitNote] = useState<string | null>(null);
  const [schemaNotice, setSchemaNotice] = useState<string | null>(null);
  const [dryRunWarned, setDryRunWarned] = useState<string | null>(null); // mapping already warned about
  const [refs, setRefs] = useState<Record<string, { schema: string; field: string }>>({});
  const [policyRules, setPolicyRules] = useState<PolicyRule[]>([]);
  const [acceptedPolicy, setAcceptedPolicy] = useState<Set<string>>(new Set());
  const [policyLoading, setPolicyLoading] = useState(false);
  const [ruleSuggestions, setRuleSuggestions] = useState<RuleSuggestion[]>([]);
  const [acceptedRules, setAcceptedRules] = useState<Set<string>>(new Set());

  const [title, setTitle] = useState('');
  const [importMode, setImportMode] = useState<'DELTA' | 'FULL_SNAPSHOT'>('DELTA');
  const [job, setJob] = useState<ImportJob | null>(null);

  const [analysis, setAnalysis] = useState<JobAnalysis | null>(null);
  const [sheetName, setSheetName] = useState<string | null>(null);
  const [schemas, setSchemas] = useState<SchemaInfo[]>([]);
  const [schemaId, setSchemaId] = useState('');
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [confidence, setConfidence] = useState<Record<string, number>>({});
  const [ambiguous, setAmbiguous] = useState<Record<string, string[]>>({});
  const [resolved, setResolved] = useState<Set<string>>(new Set());

  const [summary, setSummary] = useState<StagingSummary | null>(null);
  const [hasAgreed, setHasAgreed] = useState(false);
  const [needsDeletionConfirm, setNeedsDeletionConfirm] = useState(false);
  const [confirmDeletions, setConfirmDeletions] = useState(false);
  const [approval, setApproval] = useState<ApprovalResult | null>(null);
  const [rollbackMessage, setRollbackMessage] = useState<string | null>(null);

  const committed = approval !== null || job?.status === 'COMMITTED' || job?.status === 'ROLLED_BACK';

  const goto = useCallback((n: number) => {
    setStep(n);
    setMaxStep((m) => Math.max(m, n));
    setError(null);
  }, []);

  const refreshJob = useCallback(async (id: string) => {
    const j = await getJob(id);
    setJob(j);
    return j;
  }, []);

  // Resume an existing job
  useEffect(() => {
    if (jobId === 'new') return;
    let cancelled = false;
    (async () => {
      try {
        const j = await getJob(jobId);
        if (cancelled) return;
        setJob(j);
        setTitle(j.title);
        setImportMode(j.import_mode);
        if (j.status === 'STAGING') {
          setSummary(await getStagingSummary(j.id));
          goto(5);
        } else if (j.status === 'COMMITTED' || j.status === 'ROLLED_BACK') {
          goto(8);
        } else if (j.status === 'FAILED') {
          setError(j.error_message ?? 'Processing failed.');
          goto(j.files.length ? 4 : 2);
        } else {
          goto(j.files.length ? 3 : 2);
        }
      } catch (err) {
        if (!cancelled) setError(message(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobId, goto]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const loadSuggestions = useCallback(
    async (schema: string, headers: string[], sampleRows: Record<string, unknown>[] = []): Promise<Record<string, string>> => {
      const res = await suggestMapping(schema, headers, sampleRows);
      const next: Record<string, string> = {};
      const conf: Record<string, number> = {};
      const amb: Record<string, string[]> = {};
      const found: Record<string, { schema: string; field: string }> = {};
      for (const m of res.mappings) {
        if (m.references_schema && m.references_field) {
          found[m.source_column] = { schema: m.references_schema, field: m.references_field };
        }
        if (m.is_ambiguous) amb[m.source_column] = m.ambiguity_options;
        if (m.target_field) {
          next[m.source_column] = m.target_field;
          conf[m.source_column] = m.confidence;
        } else if (!m.is_ambiguous) {
          next[m.source_column] = NEW_FIELD; // no matching field: create one unless the user opts out
        }
      }
      setRefs(found);
      setMapping(next);
      setConfidence(conf);
      setAmbiguous(amb);
      setResolved(new Set());
      // rules the matched fields are missing (admins can apply them)
      const matched = Object.values(next).filter((v) => v !== NEW_FIELD);
      setPolicyRules([]);
      if (isAdmin && matched.length) {
        try {
          const found = await suggestRules(schema, matched);
          setRuleSuggestions(found);
          setAcceptedRules(new Set(found.map((r) => r.field_name)));
        } catch {
          setRuleSuggestions([]);
        }
        // limits stated in the company's own documents: slow (search + model), so it fills in afterwards
        setPolicyLoading(true);
        void suggestPolicyRules(schema, matched)
          .then((found) => {
            setPolicyRules(found);
            setAcceptedPolicy(new Set(found.map((r) => `${r.field_name}:${r.rule}`)));
          })
          .catch(() => setPolicyRules([]))
          .finally(() => setPolicyLoading(false));
      } else {
        setRuleSuggestions([]);
      }
      return next;
    },
    [isAdmin],
  );

  const currentSheet = useMemo(
    () =>
      analysis?.sheets.find((s) => s.table_id === sheetName) ??
      analysis?.sheets.find((s) => s.kind === 'records' && s.selected) ??
      analysis?.sheets[0] ??
      null,
    [analysis, sheetName],
  );
  const currentSchema = schemas.find((s) => s.id === schemaId) ?? null;

  const unmappedRequired = useMemo(() => {
    if (!currentSchema) return [] as string[];
    const mapped = new Set(Object.values(mapping));
    return currentSchema.fields.filter((f) => f.is_required && !mapped.has(f.field_name)).map((f) => f.field_name);
  }, [currentSchema, mapping]);

  // Counts come from the server (a grouped query), never from counting rows in the browser.
  const criticalCount = summary?.critical ?? 0;
  const warningCount = summary?.warning ?? 0;
  const excludedCount = summary?.excluded ?? 0;
  const validCount = summary?.valid ?? 0;
  const committableCount = (summary?.total ?? 0) - excludedCount;
  const refreshSummary = useCallback(async () => {
    if (job) setSummary(await getStagingSummary(job.id));
  }, [job]);

  /* ---------------- step actions ---------------- */

  const next = () =>
    run(async () => {
      if (step === 1) {
        if (!title.trim()) throw new ApiError(0, 'Enter a title for this import.');
        if (!job) {
          const created = await createJob(title.trim(), importMode);
          setJob(created);
          window.history.replaceState(null, '', `/import/wizard/${created.id}`);
        }
        goto(2);
      } else if (step === 2) {
        if (!job) return;
        const j = await refreshJob(job.id);
        if (!j.files.length) throw new ApiError(0, 'Upload an .xlsx or .csv file first.');
        const a = await analyzeJob(job.id);
        setAnalysis(a);
        // an import split from a workbook opens on its own table
        setSheetName((prev) => a.preset_table_id ?? prev ?? null);
        goto(3);
      } else if (step === 3) {
        if (!currentSheet) throw new ApiError(0, 'No sheet found in the file.');
        let list = schemas.length ? schemas : await listSchemas();
        const rows = currentSheet.preview_rows;
        let chosen = schemaId;
        if (!chosen) {
          if (list.length === 0) {
            // no schema yet: build one from the file's own columns
            const created = await schemaFromFile(title.trim() || job?.title || 'Imported data', columnsOf(currentSheet));
            list = [created];
            chosen = created.id;
          } else if (list.length > 1) {
            const ranked = await suggestSchema(currentSheet.headers, rows);
            chosen = ranked[0]?.schema_id ?? list[0].id;
          } else {
            chosen = list[0].id;
          }
        }
        setSchemas(list);
        setSchemaId(chosen);
        const mapped = await loadSuggestions(chosen, currentSheet.headers, rows);
        const picked = list.find((s) => s.id === chosen);
        const missing = (picked?.fields ?? [])
          .filter((f) => f.is_required && !Object.values(mapped).includes(f.field_name))
          .map((f) => f.field_name);
        if (missing.length && isAdmin) {
          // no existing schema can take this file (a required field has no column): build one from it
          await buildFileSchema(
            `No existing schema fits this file (${picked?.name} needs ${missing.join(', ')}).`,
          );
        }
        goto(4);
      } else if (step === 4) {
        if (!job || !schemaId || !currentSheet) return;
        if (unmappedRequired.length) {
          throw new ApiError(0, `Map the required fields first: ${unmappedRequired.join(', ')}`);
        }
        // columns with no matching field: add the fields to the schema, then map to them
        const finalMapping = { ...mapping };
        const newCols = currentSheet.headers.filter((h) => finalMapping[h] === NEW_FIELD);
        if (newCols.length) {
          const wanted = columnsOf(currentSheet, refs).filter((c) => newCols.includes(c.source_column));
          const created = await extendSchema(schemaId, wanted);
          for (const f of created) finalMapping[f.source_column] = f.field_name;
          // how each new field's type was decided when the sampled values were not clean
          const notes = created.filter((f) => f.note).map((f) => `${f.field_name} (${f.data_type.toLowerCase()}): ${f.note}`);
          if (notes.length) setCommitNote(`New fields: ${notes.join('; ')}`);
          setMapping(finalMapping);
          setSchemas(await listSchemas());
        }
        const chosenRules = ruleSuggestions.filter((r) => acceptedRules.has(r.field_name));
        const chosenPolicy = policyRules.filter((r) => acceptedPolicy.has(`${r.field_name}:${r.rule}`));
        if (chosenRules.length || chosenPolicy.length) await applyRules(schemaId, chosenRules, chosenPolicy);
        const request = {
          schema_id: schemaId,
          mapping: finalMapping,
          sheet_name: currentSheet.sheet_name,
          region: currentSheet.region,
        };
        // check the mapping on a sample first: a column that would block most rows is caught before the run
        const planKey = JSON.stringify([schemaId, finalMapping, currentSheet.table_id]);
        if (dryRunWarned !== planKey) {
          const check = await dryRunJob(job.id, request);
          if (check.warnings.length) {
            setDryRunWarned(planKey);
            throw new ApiError(
              0,
              `Checked ${check.rows_checked} sampled rows. ${check.warnings.join(' ')} Fix the mapping, or press Process again to continue anyway.`,
            );
          }
        }
        await processJob(job.id, request);
        let status = 'QUEUED';
        for (let i = 0; i < POLL_MAX; i++) {
          const j = await refreshJob(job.id);
          status = j.status;
          if (status === 'STAGING' || status === 'FAILED') {
            if (status === 'FAILED') throw new ApiError(0, j.error_message ?? 'Processing failed.');
            break;
          }
          await new Promise((r) => setTimeout(r, POLL_MS));
        }
        if (status !== 'STAGING') throw new ApiError(0, 'Processing is taking too long. Reopen this job later.');
        setSummary(await getStagingSummary(job.id));
        goto(5);
      } else if (step === 5) {
        if (criticalCount > 0) throw new ApiError(0, `${criticalCount} rows still have blocking errors.`);
        goto(6);
      } else if (step === 6) {
        goto(7);
      } else if (step === 7) {
        if (!job) return;
        try {
          let res = await approveJob(job.id, confirmDeletions);
          if (res.status === 'COMMITTING') {
            // large import: written in the background; follow it until it finishes
            for (;;) {
              await new Promise((r) => setTimeout(r, 2000));
              const j = await refreshJob(job.id);
              const done = j.commit_progress?.created ?? 0;
              setCommitNote(`Committing… ${(done + (j.commit_progress?.updated ?? 0) + (j.commit_progress?.unchanged ?? 0)).toLocaleString()} of ${(j.commit_included ?? 0).toLocaleString()} rows`);
              if (j.status === 'COMMITTED' && j.commit) {
                res = {
                  ...res,
                  status: 'COMMITTED',
                  created: j.commit.created,
                  updated: j.commit.updated,
                  unchanged: j.commit.unchanged,
                  retired: j.commit.retired,
                  warning_records: j.commit.warning_records,
                  committed_entities_count: j.commit.created + j.commit.updated,
                  message: `Committed ${j.commit.created} new and ${j.commit.updated} updated records (${j.commit.unchanged} unchanged, ${j.commit.retired} retired).`,
                };
                break;
              }
              if (j.status === 'COMMITTING' && j.error_message) throw new ApiError(0, j.error_message);
            }
            setCommitNote(null);
          }
          setApproval(res);
          await refreshJob(job.id);
          goto(8);
        } catch (err) {
          if (err instanceof ApiError && err.status === 409 && err.message.includes('confirm_deletions')) {
            setNeedsDeletionConfirm(true);
          }
          throw err;
        }
      }
    });

  /** Create a schema from the current sheet's columns and switch to it. */
  const buildFileSchema = async (reason: string) => {
    if (!currentSheet) return;
    const base = (job?.files[0]?.file_name ?? title ?? 'Imported data').replace(/\.[^.]+$/, '');
    const created = await schemaFromFile(`${base || 'Imported data'} - ${currentSheet.sheet_name}`, columnsOf(currentSheet));
    setSchemas((prev) => [...prev, created]);
    setSchemaId(created.id);
    await loadSuggestions(created.id, currentSheet.headers, currentSheet.preview_rows);
    setSchemaNotice(`${reason} A new schema "${created.name}" was created from the file's columns.`);
  };

  const onRemoveFile = (file: JobFile) =>
    run(async () => {
      if (!job) return;
      await removeJobFile(job.id, file.id);
      setAnalysis(null);
      await refreshJob(job.id);
    });

  const onRemoveDocument = (doc: KnowledgeFile) =>
    run(async () => {
      await deleteKnowledgeFile(doc.id);
      setIndexedDocs((prev) => prev.filter((d) => d.id !== doc.id));
    });

  /** pdf/docx -> document; xlsx -> spreadsheet. A PDF is also recognised by its signature. */
  const kindOf = async (file: File): Promise<'document' | 'spreadsheet' | null> => {
    const lower = file.name.toLowerCase();
    if (lower.endsWith('.xlsx') || lower.endsWith('.csv') || lower.endsWith('.tsv')) return 'spreadsheet';
    if (lower.endsWith('.pdf') || lower.endsWith('.docx')) return 'document';
    const head = new TextDecoder().decode(await file.slice(0, 5).arrayBuffer());
    return head.startsWith('%PDF') ? 'document' : null;
  };

  const onUpload = (files: File[]) =>
    run(async () => {
      if (!job) throw new ApiError(0, 'Create the import first.');
      const failures: string[] = [];
      let jobHasSheet = job.files.length > 0;
      for (const file of files) {
        try {
          const kind = await kindOf(file);
          if (kind === 'document') {
            // Parsed (OCR for scans), chunked and embedded; published later from the Knowledge page.
            const doc = await uploadDocument(file);
            setIndexedDocs((prev) => [doc, ...prev]);
          } else if (kind === 'spreadsheet') {
            if (!jobHasSheet) {
              await uploadFile(job.id, file);
              jobHasSheet = true;
            } else {
              // One import job maps one spreadsheet: further spreadsheets get their own job.
              const extra = await createJob(file.name, importMode);
              await uploadFile(extra.id, file);
              setExtraJobs((prev) => [...prev, { id: extra.id, title: file.name }]);
            }
          } else {
            failures.push(`${file.name}: unsupported type (use .xlsx, .csv, .tsv, .pdf or .docx)`);
          }
        } catch (err) {
          failures.push(`${file.name}: ${message(err)}`);
        }
      }
      await refreshJob(job.id);
      if (failures.length) throw new ApiError(0, failures.join(' | '));
    });

  // the workbook's other tables: one import each (same file, own table), grouped by a batch id
  const onSplitTables = (tableIds: string[]) =>
    run(async () => {
      if (!job || !tableIds.length) return;
      const res = await splitTables(job.id, tableIds);
      setExtraJobs((prev) => [...prev, ...res.jobs.map((j) => ({ id: j.id, title: j.title }))]);
      setAnalysis(await analyzeJob(job.id));
    });

  const onRollback = () =>
    run(async () => {
      if (!job) return;
      const res = await rollbackJob(job.id);
      setRollbackMessage(res.message);
      setApproval(null);
      await refreshJob(job.id);
    });

  const onSchemaChange = (id: string) =>
    run(async () => {
      setSchemaId(id);
      if (currentSheet) await loadSuggestions(id, currentSheet.headers, currentSheet.preview_rows);
    });

  const canContinue =
    !busy &&
    !committed &&
    (step !== 7 || hasAgreed) &&
    !(step === 2 && !(job && job.files.length)) &&
    !(step === 4 && unmappedRequired.length > 0) &&
    !(step === 4 && Object.keys(ambiguous).some((h) => !resolved.has(h))) &&
    !(step === 5 && criticalCount > 0);

  return (
    <div className="max-w-6xl mx-auto p-6 bg-white rounded-xl shadow-sm border border-gray-100">
      <div className="mb-8 border-b pb-4">
        <h1 className="text-2xl font-bold text-gray-900">Data Import Wizard</h1>
        <p className="text-xs text-gray-500 mt-1">
          Job: <span className="font-mono text-gray-700">{job?.id ?? 'not created yet'}</span>
          {job && <span className="ml-3 px-2 py-0.5 bg-gray-100 rounded text-gray-600">{job.status}</span>}
        </p>
      </div>

      <div className="grid grid-cols-4 md:grid-cols-8 gap-2 mb-8">
        {WIZARD_STEPS.map((s) => {
          const reachable = s.id <= maxStep && !(committed && s.id < 8) && !busy;
          const isActive = s.id === step;
          const isPassed = s.id < step;
          return (
            <button
              key={s.id}
              disabled={!reachable}
              onClick={() => goto(s.id)}
              className={`p-2 rounded-lg text-center border transition-all disabled:cursor-not-allowed ${
                isActive
                  ? 'border-blue-600 bg-blue-50 text-blue-700 font-semibold'
                  : isPassed
                  ? 'border-emerald-500 bg-emerald-50 text-emerald-700'
                  : 'border-gray-200 text-gray-400'
              }`}
            >
              <div className="text-[10px] uppercase tracking-wider font-bold">Step {s.id}</div>
              <div className="text-xs truncate">{s.title}</div>
            </button>
          );
        })}
      </div>

      <div className="p-6 bg-gray-50/50 rounded-xl border border-gray-200 min-h-[380px] flex flex-col justify-between">
        <div>
          <div className="mb-6">
            <h2 className="text-lg font-bold text-gray-800">
              Step {step}: {WIZARD_STEPS[step - 1].title}
            </h2>
            <p className="text-xs text-gray-500">{WIZARD_STEPS[step - 1].description}</p>
          </div>

          {commitNote && (
            <p className="mb-4 p-3 bg-blue-50 border border-blue-200 text-blue-900 rounded-lg text-xs">{commitNote}</p>
          )}
          {error && (
            <div role="alert" className="mb-4 p-3 bg-red-50 border border-red-200 text-red-800 rounded-lg text-xs">
              {error}
            </div>
          )}
          {busy && <div className="mb-4 text-xs text-blue-700">Working…</div>}

          {step === 1 && (
            <Step1Setup
              title={title}
              setTitle={setTitle}
              importMode={importMode}
              setImportMode={setImportMode}
              locked={job !== null}
            />
          )}
          {step === 2 && (
            <Step2Upload files={job?.files ?? []} documents={indexedDocs} extraJobs={extraJobs} onUpload={onUpload} onRemoveFile={onRemoveFile} onRemoveDocument={onRemoveDocument} disabled={busy || !job} />
          )}
          {step === 3 && analysis && (
            <Step3Analyze
              analysis={analysis}
              tableId={currentSheet?.table_id ?? ''}
              onTableChange={setSheetName}
              onSplit={onSplitTables}
              splitJobs={extraJobs}
              disabled={busy}
            />
          )}
          {step === 4 && currentSheet && (
            <Step4Mapping
              schemas={schemas}
              schemaId={schemaId}
              onSchemaChange={onSchemaChange}
              headers={currentSheet.headers}
              mapping={mapping}
              confidence={confidence}
              ambiguous={ambiguous}
              resolved={resolved}
              onChange={(src, target) => {
                setResolved((s) => new Set(s).add(src));
                setMapping((m) => {
                  const copy = { ...m };
                  if (target) copy[src] = target;
                  else delete copy[src];
                  return copy;
                });
              }}
              unmappedRequired={unmappedRequired}
              targetFields={currentSchema?.fields ?? []}
              references={refs}
              notice={schemaNotice}
              onUseFileSchema={() =>
                run(() => buildFileSchema('You chose to build a schema from this file.'))
              }
              canCreateSchema={isAdmin}
              policyRules={policyRules}
              policyLoading={policyLoading}
              acceptedPolicy={acceptedPolicy}
              onTogglePolicy={(key) =>
                setAcceptedPolicy((prev) => {
                  const copy = new Set(prev);
                  if (copy.has(key)) copy.delete(key);
                  else copy.add(key);
                  return copy;
                })
              }
              ruleSuggestions={ruleSuggestions}
              acceptedRules={acceptedRules}
              onToggleRule={(f) =>
                setAcceptedRules((prev) => {
                  const copy = new Set(prev);
                  if (copy.has(f)) copy.delete(f);
                  else copy.add(f);
                  return copy;
                })
              }
            />
          )}
          {step === 5 && job && summary && (
            <Step5Validate jobId={job.id} summary={summary} onChanged={refreshSummary} />
          )}
          {step === 6 && (
            <Step6Preview
              total={committableCount}
              excluded={excludedCount}
              valid={validCount}
              warning={warningCount}
              critical={criticalCount}
              importMode={job?.import_mode ?? importMode}
            />
          )}
          {step === 7 && (
            <Step7Approve
              hasAgreed={hasAgreed}
              setHasAgreed={setHasAgreed}
              recordCount={committableCount}
              excludedCount={excludedCount}
              warningCount={warningCount}
              importMode={job?.import_mode ?? importMode}
              needsDeletionConfirm={needsDeletionConfirm}
              confirmDeletions={confirmDeletions}
              setConfirmDeletions={setConfirmDeletions}
            />
          )}
          {step === 8 && (
            <Step8Complete
              result={approval}
              jobStatus={job?.status ?? ''}
              canRollback={isAdmin}
              onRollback={onRollback}
              rollbackMessage={rollbackMessage}
            />
          )}
        </div>

        <div className="flex justify-between items-center mt-8 pt-4 border-t border-gray-200">
          <button
            disabled={step === 1 || busy || committed}
            onClick={() => goto(Math.max(1, step - 1))}
            className="px-4 py-2 border rounded-lg text-xs font-semibold text-gray-600 disabled:opacity-40 hover:bg-white"
          >
            Previous
          </button>
          {step < 8 && (
            <button
              disabled={!canContinue}
              onClick={next}
              className="px-5 py-2 bg-blue-600 text-white rounded-lg text-xs font-semibold disabled:opacity-40 hover:bg-blue-700"
            >
              {step === 1 && !job && 'Create import'}
              {step === 1 && job && 'Continue'}
              {step === 2 && 'Analyze file'}
              {step === 3 && 'Continue to mapping'}
              {step === 4 && 'Process & validate'}
              {step === 5 && 'Continue'}
              {step === 6 && 'Continue to approval'}
              {step === 7 && 'Authorize & commit'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
