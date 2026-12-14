# Intelligent Data Onboarding & Knowledge Platform (Data Engine)

منصة ذكية مستقلة متعددة المستأجرين (Multi-Tenant) لاستيعاب وفهم الملفات غير المنظمة (PDF, Excel, Word)، استخراج بياناتها المهيكلة بمطابقة ذكية للحقول (AI Schema Mapping)، فحص الجودة ومراجعتها بشرياً (Human-in-the-Loop)، وفهرستها للبحث الدلالي (Hybrid RAG عبر pgvector).

---

## 1. هنعمل إيه (What We Will Do)
تحويل ملفات الشركات المتراكمة وغير المتجانسة إلى:
1. **بيانات منظمة بدقة عالية (Structured Data)**: حفظها في PostgreSQL (جداول، أرقام، عملاء، عقود، معاملات) مع إمكانية التصدير والربط بـ API مع أنظمة خارجية (Loan System, ERP, CRM).
2. **معرفة قابلة للبحث الدلالي (Searchable Knowledge)**: حفظ سياسات وعقود النصوص في `pgvector` للبحث الذكي واسترجاع الإجابات الموثقة بمصادرها الأصلية.
3. **محرك مستقل ومرن (Domain-Agnostic Engine)**: لا يقتصر على القروض فقط، بل يدعم إنشاء Schemas ديناميكية لأي مجال (تمويل، عقارات، تجارة، موارد بشرية).

---

## 2. الشرح (System Architecture & Pipeline)

### دورة حياة المستندات والبيانات
```
[Company Files: PDF / XLSX / DOCX]
              │
              ▼
    [1. Secure File Upload & MinIO Storage]
              │
              ▼
    [2. Async Task Queue (Workers)]
              │
              ▼
    [3. Document Parsing Engine (Docling + OCR)]
              │
              ├───────────────────────────────┐
              ▼                               ▼
    [Unstructured Texts / Policies]    [Structured Tables / Rows]
              │                               │
              ▼                               ▼
    [Semantic Chunking (512 tokens)]   [AI Type Detection & Schema Mapping]
              │                               │
              ▼                               ▼
    [Embedding Generation]             [Validation Engine (Rules + AI Anomaly)]
              │                               │
              ▼                               ▼
    [pgvector Indexing]                [Human Review & Approval Studio]
              │                               │
              ▼                               ▼
    [AI Knowledge Search (RAG)]        [Verified PostgreSQL Relational Storage]
              │                               │
              └───────────────┬───────────────┘
                              ▼
        [External APIs & Webhooks: Loan System / ERP / CRM]
```

### واجهات النظام الخمس (5 Core Studios)
1. **Dashboard**: متابعة المهام وحالات المعالجة ونسب الأخطاء.
2. **Data Import Studio**: سحب وإفلات الملفات وبدء المهام غير المتزامنة.
3. **Schema & Mapping Studio**: تعريف الحقول ومراجعة اقتراحات الذكاء الاصطناعي لربط الأعمدة.
4. **Data Explorer**: فحص السجلات المعتمدة، البحث، الفرز، وتصدير Excel/CSV/JSON.
5. **AI Knowledge Search**: نافذة محادثة ذكية واسترجاع هجين (Hybrid Search) مع إظهار أرقام الصفحات والمستند الأصلي.

---

## 3. القواعد (Rules)
* **عزل الشركات (Tenant Isolation)**: فصل تام لملفات وبيانات واستعلامات كل شركة في التخزين وقاعدة البيانات.
* **الحظر المطلق للهلوسة (Zero Hallucination)**: عند فقدان حقل أو غياب معلومة، يسجل `null` أو `missing` ويحال للمراجعة البشرية. يُمنع تخمين أرقام الفوائد أو المبالغ المالية.
* **البوابة البشرية (Human Approval Gate)**: لا تدخل أي بيانات مالية أو حساسة إلى جداول التشغيل النهائية بدون موافقة صريحة من المستخدم.
* **أمان المدخلات (OWASP & Prompt Injection Guard)**: فحص امتدادات ونوع الملفات (Magic Bytes)، والتعامل مع نصوص المستندات كبيانات غير موثوقة (Untrusted Data).

---

## 4. السكلز (Skills)
معرفة ومبرمجة داخل `.agents/skills/`:
* `doc-parsing-docling`: استخراج النصوص المعقدة والجداول من PDF, DOCX, XLSX بواسطة Docling.
* `schema-field-mapping`: تحليل أسماء الأعمدة واقتراح الربط بالحقول النموذجية وحساب نسبة الثقة.
* `data-quality-validation`: تطبيق الفحوصات القطعية (RegEx, Date logic, Numeric checks) وكشف الشك والتكرار.
* `hybrid-retrieval-pgvector`: تنفيذ البحث الهجين (Full-text + pgvector Cosine) مع ذكر مصدر كل فقرة.

---

## 5. الـ Agents
معرفة داخل مجلد `agents/`:
* `orchestrator.md`: إدارة وتوجيه مهام المعالجة ومتابعة العمال غير المتزامنين.
* `parser_agent.md`: تنفيذ قراءة الملفات واستخراج الجداول عبر Docling.
* `mapping_agent.md`: استنتاج نوع المستند واقتراح الـ Field Mapping.
* `validator_agent.md`: تدقيق جودة السجلات واكتشاف الأخطاء وتجهيز تقرير المراجعة.
* `knowledge_agent.md`: تقطيع السياسات وفهرستها في pgvector والرد الموثق على الاستفسارات.

## Running locally (verified flow)

```powershell
docker compose -f docker/docker-compose.yml up -d
python -m src.storage.init_db          # owner connection: schema, app_user role, RLS policies
uvicorn src.main:app --port 8000       # runs as the non-superuser app_user
cd frontend; npm install; npm run dev  # http://localhost:3000/login
python scripts/demo_e2e_flow.py        # drives the real API end to end
pytest tests                           # unit + integration (needs the database above)
```

Set `JWT_SECRET_KEY`, `DATABASE_URL` (app_user) and `MIGRATION_DATABASE_URL` (owner) in `.env`;
outside `APP_ENV=development|test` the API refuses to start with default service passwords, a superuser
database URL, the mock embedding provider, or wildcard CORS. `ALLOW_REGISTRATION=false` and
`ENABLE_DOCS=false` are the production defaults. `AI_DAILY_QUESTION_LIMIT` caps model-using questions
per tenant per UTC day; set it to `0` for unlimited. `LOGIN_RATE_LIMIT` and `KNOWLEDGE_RATE_LIMIT`
use Redis with an in-process fallback. The API does not trust `X-Forwarded-For` unless
`TRUST_PROXY_HEADERS=true`.
When enabled, the API uses the right-most `X-Forwarded-For` entry because the single trusted proxy appends it.

Background work and storage (both verified end to end):

```powershell
docker compose -f docker/docker-compose.yml up -d     # loopback: postgres 5434, redis 6380, s3 9002
$env:TASK_EXECUTOR="celery"; $env:STORAGE_BACKEND="minio"; $env:MINIO_ENDPOINT="127.0.0.1:9002"
celery -A src.workers.celery_app worker --pool=solo --loglevel=info -Q onboarding
uvicorn src.main:app --port 8000
```

The `minio` storage backend speaks the plain S3 API through the `minio` client library, so any
S3-compatible server works (MinIO's community Docker images are no longer published, so compose
ships SeaweedFS). Defaults are `TASK_EXECUTOR=fastapi_background` and `STORAGE_BACKEND=local`.

Measured on this machine (RTX 2060 6 GB, Ollama, Docling weights downloaded):

| Check | Result | Command |
| --- | --- | --- |
| 100,000 rows x 50 columns, full pipeline to staging | 576 s, peak RSS 165 MB (target < 300 MB), 100,000/100,000 rows staged | `scripts/bench_excel_100k.py` |
| Decimal sum of 100,000 amounts | exact match, 0 drift | same |
| PDF -> Docling -> Qwen3 embedding -> pgvector -> Qwen3.5 answer | 3/3 questions cite exactly the correct page | `scripts/verify_real_pdf_rag.py` |
| Retrieval, 40 synthetic clauses / 20 pages | Recall@5 100 %, Recall@1 82 % | `scripts/bench_retrieval.py` |

The retrieval corpus is synthetic and the PDF is a generated text PDF, so these numbers compare
configurations; they do not prove accuracy on your real documents.

Document extraction on the synthetic test pack (`scripts/measure_doc_extraction.py <pack_dir>`,
CPU, EasyOCR): **16 of 21 reference facts** appear in the chunks.

| File | Found | Missed |
|---|---|---|
| A07 Word policy | 4/4 | - |
| A10 fees table (digital PDF) | 3/3 | - |
| A09 scanned PDF (OCR) | 5/7 | date printed `15-04-2026` (not `2026-04-15`); no `EGP` token |
| A08 digital Arabic/English PDF | 4/7 | `CN-A-2026-014` and the Arabic name come out scrambled: the PDF's own text layer stores bidirectional runs out of order (`CN A- -2026-014`), so the contract ID is not recoverable without guessing |

Missed A08 facts are not repaired because that would mean inventing a value. Answers to the five
pack questions were correct in the UI (document fee 75.00, scanned loan 240,000.00, no interest rate
invented). Still not measured: recall on real policy corpora and OCR accuracy on a large labelled set.

PDF and DOCX can be uploaded from the wizard's upload step; they are parsed and indexed there and
published from the Knowledge page. Only `.xlsx` goes through mapping, validation and approval.
`/readyz` reports Ollama reachability under `optional` but never fails because of it.

## Validation rules: proposed from your documents, enforced by code

In the import wizard's mapping step the system proposes rules for the mapped fields, and an admin accepts or unticks each one:

- **From field names and types** (fixed lists in `src/schemas/rules.py`): not negative, money with 2 decimals, a reference to another schema's key.
- **From your published documents**: the model reads policy excerpts and proposes a minimum, a maximum or a closed list of allowed values. A proposal is shown only if its quote appears word for word in the cited excerpt, the value is inside that quote, the field type fits, and the quote itself says whether it is a floor or a ceiling (so "maximum tenor 60" can never become a minimum). The source document and quote are stored with the rule.
- **Enforcement is plain code** (`src/validation/deterministic.py`), never the model.

New columns (`max_value`, `allowed_values`, `rule_sources`) are added by `python -m src.storage.init_db`; run it once after pulling.

## Large imports

Nothing in the import path holds a whole file in memory. The review screen shows 50 rows per page from
the server (live counts from one grouped query, keyset paging, set-based "exclude all blocking rows"
with one audit row per record). The pipeline stores rows in batches of 2,000 with a commit and a progress
counter per batch, finds duplicate keys with SQL over stored hashes, and parses the next batch while the
previous one is written. Approval validates up front, then commits window by window (20,000 rows per
transaction) in the background for large jobs; an interrupted commit resumes where it stopped. Entities
carry the job that created, superseded or retired them, so a rollback is one statement, not a list of ids.

Measured on a developer laptop (Docker Postgres, one Celery worker, `scripts/bench_import_scale.py`):

| 100,000-row workbook (30% invalid rows) | Result |
|---|---|
| Import to staging | 40 s (2,500 rows/s), API memory about 160 MB |
| Summary / any page of 50 rows | 0.15-0.2 s |
| Exclude 30,000 blocking rows | 3.5 s |
| Approve and commit 70,000 rows | 9 s |
| Rollback of 70,000 entities | 2.3 s |
| Identifier lookup (`CUST-001`) over 70,000 records | 0.44 s |

At scale (same laptop, same 30% invalid rows; `--format csv` for the CSV run, `--worker-pid` for memory):

| | 1,000,000 rows (.xlsx, 26 MB) | 3,000,000 rows (.csv, 171 MB) |
|---|---|---|
| Analysis (tables, types, preview) | 5.5 s | 21 s |
| Import to staging | 329 s (3,040 rows/s) | 1,050 s (2,858 rows/s) |
| Worker peak memory (import / commit) | 178 MB / 168 MB | 178 MB / 168 MB |
| Summary / first page / deep page | 0.6 s / 0.15 s / 0.10 s | 1.6 s / 0.44 s / 0.24 s |
| Exclude all blocking rows | 65 s (300,000) | 280 s (900,000) |
| Approve and commit | 172 s (700,000 rows) | 949 s (2,100,000 rows) |
| Rollback | 23 s | 71 s |

Memory stays flat with size. Parsing is no longer the limit (the streaming xlsx reader runs at ~12-14k rows/s,
2.4x openpyxl, and falls back to openpyxl for anything it does not support); validation and inserts are.
Excluding hundreds of thousands of rows one audit row each is the slowest step at 3M and is the next thing
to optimise. Measure on your own hardware before promising a figure.

Lessons from these runs, now built in:
- Bulk loads and rollbacks leave millions of dead rows. `init_db` sets aggressive autovacuum on the big
  tables; after a very large rollback you can also run `VACUUM (ANALYZE) entities, staging_records`.
- Docker's default `/dev/shm` (64 MB) breaks parallel queries and VACUUM on million-row tables:
  `docker/docker-compose.yml` sets `shm_size: 1g` (recreate the container to apply).
- Do not run `init_db` while an import or rollback is running: its `ALTER TABLE` waits for their locks and
  every other query queues behind it.
- An `.xlsx` sheet stops at 1,048,576 rows; larger tables come as `.csv` / `.tsv` (UTF-8 or Windows-1256,
  delimiter detected), through the same review, commit and rollback.

Spreadsheet rows of an import larger than `AUTO_INDEX_MAX_ROWS` (default 5,000) are not embedded for
semantic search (hours of model time). They stay answerable by exact SQL (counts, sums, filters) and by
identifier lookup. Other settings: `MAX_UPLOAD_MB` (1024), `MAX_UNCOMPRESSED_MB` (8192),
`INLINE_COMMIT_MAX_ROWS` (20,000), `TASK_TIME_LIMIT_SECONDS` (6 h). After pulling, run
`python -m src.storage.init_db` once (new columns and indexes), and restart the API **and the Celery
worker**: the import and the large commit run in the worker, which keeps old code until restarted.

## Finance pack (lending, collections, cheques)

`POST /api/v1/schemas/packs/finance` adds FinCustomer, FinContract, FinGuarantor, FinInstallment,
FinPayment and FinCheque, linked by references, with an Arabic/English header dictionary. Values are
checked and normalised by code (`semantic_type`): Egyptian national ID (birth date, governorate), mobile
(+20 / 0020 forms), cheque and contract statuses, payment methods and currencies in their many spellings;
an unknown spelling is flagged, never guessed. Identity is protected: a customer ID that already belongs to
a different national ID is blocked (`IDENTITY_CONFLICT`) until the reviewer gives the row a new ID, excludes
it, or an admin accepts the replacement with a reason; the same person under two IDs is a warning; an ID
written differently (`CUST001` for `CUST-001`) is linked to the one stored ID it can only mean, with a warning.
Money checks run at import (payment before the contract, overpaid contract, cheque amount vs installment,
cheque after the contract end, status going backwards) as warnings for the reviewer.

`GET /api/v1/finance/customers/{id}?as_of=YYYY-MM-DD` returns the customer record (contracts with due,
paid, overdue, outstanding and days past due, cheques, guarantors and what else they guarantee; national
ID and mobile masked for non-admins, every view logged). `GET /api/v1/finance/aging?as_of=` returns
0-30 / 31-60 / 61-90 / 90+ buckets and PAR30. All figures are SQL over approved records.
`scripts/make_finance_pack.py` builds a sample company with its expected answers;
`tests/integration/test_finance_scenarios.py` imports it through the API and checks every number.

## Choosing which data a question uses

The Knowledge page has a scope picker (files and workbook batches, searched and paged on the server). A
question can also name a file ("in loans_march.xlsx, ..."). Exact SQL, identifier lookup, summaries and
retrieval all respect the scope, and the answer states it. A total over several files without a scope adds
a per-file breakdown. Questions may use the original column headers ("المبلغ"), group by a field or a month
("per customer", "monthly"), ask for the top N, or count distinct values.

## Running on a server with the Gemini API (no GPU)

Locally the models run in Ollama. On a server without a GPU, use Google's Gemini API instead; the rest of
the app is unchanged (all model calls go through one provider interface).

1. Copy `docker/.env.server.example` to `docker/.env` and fill it in: `GEMINI_API_KEY` (from Google AI
   Studio), `JWT_SECRET_KEY`, `CORS_ORIGINS` (the public UI address) and new passwords. The file is
   git-ignored; never commit it.
2. From `docker/`: `docker compose --profile app up -d --build`. The API runs `init_db` on start;
   `GET /readyz` shows `"gemini": "ok"` when the key and model work.
3. Build the frontend with `API_PROXY_TARGET` pointing at the API (see the ngrok section) behind your
   web server / TLS.

Models: `LLM_MODEL=gemini-3.5-flash` (answers, mapping, rule suggestions, summaries) and
`EMBEDDING_MODEL=gemini-embedding-2` with `EMBEDDING_DIMENSION=1024` (search vectors fit the existing
column, no migration). Any current Gemini model name works. Rate limits and server errors are retried with
backoff; the key is sent only in a request header.

Switching an existing database from Ollama to Gemini: search reads only chunks embedded by the active
model, so run `python scripts/reindex_all.py` once (keeps text, sources and publish state; `--dry-run`
counts first). A fresh server needs nothing.

Privacy: with Gemini, questions, sample cell values (for column mapping), document excerpts (summaries,
rule suggestions) and the text of indexed documents are sent to Google. Exact numbers, money checks and the
customer record are computed in PostgreSQL and do not send those values. Keep `LLM_PROVIDER=ollama` and
`EMBEDDING_PROVIDER=ollama` if nothing may leave the server.

## Sharing a demo through ngrok (one public URL)

The browser must reach the UI and the API on the same origin, so the production build proxies `/api/v1/*` to the backend:

```powershell
cd frontend
$env:API_PROXY_TARGET = "http://127.0.0.1:8000"   # backend, forwarded by Next rewrites
$env:NEXT_PUBLIC_API_URL = ""                      # client uses relative /api/v1 URLs
$env:NEXT_DIST_DIR = ".next-share"                 # keeps the dev server's .next untouched
npm run build
npx next start -p 3100 -H 127.0.0.1
ngrok http 3100
```

Send the printed `https://...ngrok-free...` link. The first visit shows ngrok's interstitial page (one click). Anyone with the link can reach the login page and register a company, so stop the tunnel when the demo ends.

## Questions over spreadsheet data (exact answers)

`POST /api/v1/knowledge/query` routes analytical questions (counts, sums, averages, highest/lowest,
"above X", "list all ...") to **exact SQL** over the committed records. The LLM only translates the
question into a small JSON spec; the spec is validated against the tenant's schemas (unknown fields,
bad values or wrong operators are rejected) and run as a parameterised query, so the numbers come
from the database. The response has `method: "structured_sql"` and a note; lists say when they are
partial. Everything else (policies, contracts, PDFs) goes through hybrid retrieval and, when the
answer comes from the top rows of a spreadsheet, says so in `note`.

## Docker image for the API and worker

```powershell
$env:JWT_SECRET_KEY = "<long random string>"
docker compose -f docker/docker-compose.yml --profile app up -d --build
```

Ollama stays on the host (`OLLAMA_BASE_URL`, default `http://host.docker.internal:11434`). The image
(about 3.4 GB, CPU torch) was built and the API container booted against the compose network with
`init_db` and `/readyz` all `ok`. The worker container also booted, registered its four tasks and
answered `celery inspect ping`. A full `docker compose --profile app up` and the image build are not
run in CI.
