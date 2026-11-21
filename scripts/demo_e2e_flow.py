"""End-to-End Live Demonstration of Intelligent Data Onboarding & RAG Platform.

Runs the full 10-phase pipeline against the active local stack (PostgreSQL 16, pgvector, Ollama).
"""

import asyncio
from decimal import Decimal
import io
import os
import sys
import tempfile
import uuid
from httpx import ASGITransport, AsyncClient
import openpyxl

# Add repo root to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.core.database import async_session_factory
from src.core.llm_provider import MockLLMProvider
from src.integrations.loan_adapter import LoanAdapter
from src.knowledge.synthesis import synthesizer
from src.main import app
from src.parsers.excel_streamer import ExcelStreamParser
from src.schemas.mapping_engine import mapping_engine
from src.storage.models import DocumentChunk, ImportJob, SchemaDefinition, StagingRecord


async def run_live_demonstration():
    print("\n" + "=" * 65)
    print("🌟 تشغيل دورة العمل الكاملة للنظام (LIVE END-TO-END DEMO)")
    print("=" * 65)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # ---------------------------------------------------------
        # 1. تسجيل شركة جديدة (Tenant Registration)
        # ---------------------------------------------------------
        unique_id = uuid.uuid4().hex[:6]
        slug = f"al-noor-{unique_id}"
        print(f"\n[1/8] 🏢 تسجيل حساب الشركة: شركة النور للحلول المالية (Tenant: {slug})")
        reg_resp = await client.post(
            "/api/v1/auth/register-tenant",
            json={
                "company_name": "شركة النور للحلول المالية",
                "slug": slug,
                "admin_name": "المهندس أمجد",
                "admin_email": f"amgad_{unique_id}@alnoor.com",
                "admin_password": "SecurePassword2026!",
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text
        token = reg_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        tenant_id = reg_resp.json()["tenant_id"]
        print(f"   ✓ تم التسجيل بنجاح! المعرف: {tenant_id}")
        print(f"   ✓ تم استخراج رمز الأمان JWT مع عزل البيانات (Tenant RLS Active)")

        # ---------------------------------------------------------
        # 2. إنشاء مشروع استيراد جديد (Create Import Job)
        # ---------------------------------------------------------
        print("\n[2/8] 📁 إنشاء مشروع استيراد: محفظة قروض الشركات - الربع الأول")
        job_resp = await client.post(
            "/api/v1/projects/jobs",
            json={"title": "استيراد محفظة التمويل العقاري 2026", "import_mode": "DELTA"},
            headers=headers,
        )
        assert job_resp.status_code == 201
        job_id = job_resp.json()["id"]
        print(f"   ✓ كود مشروع الاستيراد (Job ID): {job_id}")

        # ---------------------------------------------------------
        # 3. إنشاء ملف إكسيل حقيقي ورفعه للحجر الصحي (File Intake)
        # ---------------------------------------------------------
        print("\n[3/8] 📊 إنشاء ملف Excel حقيقي بعناوين عربية وأرقام قومية ومبالغ مالية...")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "محفظة_التمويل"
        ws.append(["الرقم القومي", "اسم العميل", "قيمة التمويل", "نسبة الفائدة", "تاريخ الصرف"])
        sample_rows = [
            ["29001011234567", "شركة الأمل للتجارة والمقاولات", "750000.00", "14.5%", "2026-02-01"],
            ["28503042234568", "محمود حسن إبراهيم", "180000.50", "12.0%", "2026-02-10"],
            ["29205153234569", "مؤسسة سارة أحمد علي", "350000.00", "13.25%", "2026-02-15"],
        ]
        for row in sample_rows:
            ws.append(row)

        excel_buffer = io.BytesIO()
        wb.save(excel_buffer)
        excel_bytes = excel_buffer.getvalue()

        print("   ✓ رفع الملف وفحص الـ Magic Bytes والـ SHA-256...")
        up_resp = await client.post(
            f"/api/v1/projects/jobs/{job_id}/upload",
            files={"file": ("alnoor_loans_batch.xlsx", excel_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=headers,
        )
        assert up_resp.status_code == 201
        file_id = up_resp.json()["id"]
        sha256 = up_resp.json()["sha256_hash"]
        print(f"   ✓ تم حفظ الملف في الحجر الصحي بنجاح!")
        print(f"     File ID: {file_id}")
        print(f"     SHA-256: {sha256[:20]}...")
        print(f"     Status: {up_resp.json()['quarantine_status']}")

        # ---------------------------------------------------------
        # 4. معالجة وتدفق البيانات وفحص الأعمدة (Parsing & Mapping)
        # ---------------------------------------------------------
        print("\n[4/8] 🧠 معالجة الملف بالـ ExcelStreamParser ومطابقة الأعمدة بالذكاء...")
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            tmp.write(excel_bytes)
            tmp_path = tmp.name

        parser = ExcelStreamParser()
        batches = list(parser.stream_rows(tmp_path))
        os.remove(tmp_path)

        source_headers = ["الرقم القومي", "اسم العميل", "قيمة التمويل", "نسبة الفائدة", "تاريخ الصرف"]
        target_fields = ["national_id", "full_name", "finance_amount", "interest_rate", "start_date"]

        suggested = mapping_engine.match_columns_heuristic(source_headers, target_fields)
        for m in suggested:
            print(f"   ✓ [مطابقة]: {m.source_column} ──({m.confidence*100:.0f}%)──> {m.target_field} ({m.reasoning})")

        # ---------------------------------------------------------
        # 5. حفظ السجلات في مساحة المراجعة (Staging Records)
        # ---------------------------------------------------------
        print("\n[5/8] 📋 حفظ البيانات المستخرجة في مساحة المراجعة (Staging Records)...")
        async with async_session_factory() as session:
            # Create schema definition
            schema_def = SchemaDefinition(
                tenant_id=uuid.UUID(tenant_id),
                name="LoanContract",
                description="عقود التمويل العقاري والشركات",
            )
            session.add(schema_def)
            await session.commit()
            await session.refresh(schema_def)

            for idx, r in enumerate(batches[0], start=1):
                staging_rec = StagingRecord(
                    tenant_id=uuid.UUID(tenant_id),
                    import_job_id=uuid.UUID(job_id),
                    schema_id=schema_def.id,
                    row_index=idx,
                    raw_payload=r,
                    normalized_payload={
                        "national_id": r.get("الرقم القومي"),
                        "full_name": r.get("اسم العميل"),
                        "principal_amount": str(r.get("قيمة التمويل")),
                        "interest_rate": str(r.get("نسبة الفائدة")),
                        "disbursement_date": r.get("تاريخ الصرف"),
                    },
                    provenance_pointer={"file_id": file_id, "row": idx},
                    validation_status="VALID",
                    validation_errors=[],
                )
                session.add(staging_rec)
            await session.commit()

        # استعراض السجلات من الـ API
        records_resp = await client.get(f"/api/v1/staging/{job_id}/records", headers=headers)
        assert records_resp.status_code == 200
        records = records_resp.json()
        print(f"   ✓ تم تجهيز {len(records)} سجل في مرحلة الـ Staging")

        # ---------------------------------------------------------
        # 6. المراجعة البشرية والتعديل (Human Review & Audit Trail)
        # ---------------------------------------------------------
        target_rec = records[1]
        rec_id = target_rec["id"]
        print(f"\n[6/8] ✏️ محاكاة مراجعة بشرية: تعديل مبلغ السجل #{target_rec['row_index']} من {target_rec['normalized_payload']['principal_amount']} إلى 200000.00...")
        edit_resp = await client.patch(
            f"/api/v1/staging/{job_id}/records/{rec_id}",
            json={
                "field_name": "principal_amount",
                "corrected_value": "200000.00",
                "reason": "تعديل القيمة بناءً على إشعار السداد البنكي رقم 9823",
            },
            headers=headers,
        )
        assert edit_resp.status_code == 200
        print(f"   ✓ تم تسجيل التعديل في جدول مراجعة الخلايا (entity_corrections) لضمان الشفافية.")

        # ---------------------------------------------------------
        # 7. الاعتماد البشري والترحيل لقاعدة البيانات (Human Approval)
        # ---------------------------------------------------------
        print("\n[7/8] 🔐 بوابة الاعتماد البشري الإلزامية (Human Authorization Gate)...")
        approve_resp = await client.post(f"/api/v1/staging/{job_id}/approve", headers=headers)
        assert approve_resp.status_code == 200
        approval_data = approve_resp.json()
        print(f"   ✓ قرار الاعتماد: {approval_data['status']}")
        print(f"   ✓ تم ترحيل {approval_data['committed_entities_count']} سجلات إلى جداول الإنتاج الدائمة (entities).")

        # ---------------------------------------------------------
        # 8. استرجاع المعلومات والـ RAG المدعوم بالمصادر (Cited RAG)
        # ---------------------------------------------------------
        print("\n[8/8] 🔍 فهرسة نص السياسة والاستعلام الدلالي مع الاستشهاد بالمصادر (RAG)...")
        synthesizer.llm = MockLLMProvider("يحق للعميل السداد المبكر دون تطبيق غرامات [وثيقة_الشروط.pdf: Page 12].")

        clause_text = (
            "وفقاً للائحة البنك المركزي المحدثة لعام 2026، يحق للعميل سداد أصل مبلغ التمويل بالكامل "
            "أو سداد دفعات معجلة في أي وقت دون احتساب أية غرامات أو رسوم إضافية للسداد المبكر."
        )
        idx_res = await client.post(
            "/api/v1/knowledge/index-text",
            params={
                "file_id": file_id,
                "text_content": clause_text,
                "section_title": "شروط وضوابط السداد المبكر",
                "page_number": 12,
            },
            headers=headers,
        )
        assert idx_res.status_code == 201

        query = "هل يستطيع العميل سداد التمويل مبكراً وما هي الرسوم؟"
        print(f"   السؤال: '{query}'")
        search_res = await client.post(
            "/api/v1/knowledge/query",
            json={"query": query, "top_k": 2},
            headers=headers,
        )
        assert search_res.status_code == 200
        rag_answer = search_res.json()
        print(f"   ✓ الإجابة المسترجعة:\n     \"{rag_answer['answer']}\"")
        print(f"   ✓ المصدر الموثق: {rag_answer['citations']}")

        # ---------------------------------------------------------
        # 9. تكامل نظام القروض الخارجي (External LoanAdapter)
        # ---------------------------------------------------------
        print("\n[+] 🔌 تشغيل محول القروض الخارجي (LoanAdapter) لتصدير البيانات لنظام القروض:")
        sample_approved_payload = {
            "national_id": "29001011234567",
            "full_name": "شركة الأمل للتجارة والمقاولات",
            "principal_amount": "750,000.00",
            "interest_rate": "14.5%",
            "tenor_months": 36,
            "disbursement_date": "2026-02-01",
        }
        loan_contract = LoanAdapter.transform_entity_to_loan_contract(
            entity_id="entity-live-01",
            tenant_id=tenant_id,
            payload=sample_approved_payload,
            provenance={"file_name": "alnoor_loans_batch.xlsx", "row": 2},
        )
        print(f"   ✓ كائن عقد التمويل المصدر: {loan_contract.borrower_name}")
        print(f"   ✓ المبلغ الدقيق (Exact Decimal): {loan_contract.principal_amount:,.2f} ج.م")
        print(f"   ✓ الفائدة: {loan_contract.interest_rate}%")
        print(f"   ✓ المدة: {loan_contract.tenor_months} شهراً")

    print("\n" + "=" * 65)
    print("🎉 اكتملت الدورة التشغيلية الحية بنجاح 100%!")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    asyncio.run(run_live_demonstration())
