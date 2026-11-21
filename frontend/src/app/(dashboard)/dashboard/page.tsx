'use client';

import React from 'react';
import Link from 'next/link';

export default function DashboardOverview() {
  return (
    <div className="max-w-5xl mx-auto py-8 px-4 space-y-6">
      <div className="bg-white p-6 rounded-2xl border border-gray-100 shadow-xs flex justify-between items-center">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">لوحة التحكم الرئيسية (Data Intelligence Hub)</h1>
          <p className="text-xs text-gray-500 mt-1">نظام استقبال ومعالجة البيانات واسترجاع المعرفة بالذكاء الاصطناعي.</p>
        </div>
        <Link
          href="/import/wizard/job-demo-001"
          className="px-5 py-2.5 bg-blue-600 text-white rounded-xl text-xs font-semibold hover:bg-blue-700 shadow-xs transition"
        >
          + مشروع استيراد جديد
        </Link>
      </div>

      <div className="grid grid-cols-4 gap-4">
        <div className="p-5 bg-white rounded-2xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-400 font-bold uppercase">إجمالي السجلات المعتمدة</div>
          <div className="text-3xl font-extrabold text-gray-900 mt-1">125,480</div>
          <div className="text-[11px] text-emerald-600 mt-1 font-semibold">↑ دقة مالية Decimal 100%</div>
        </div>

        <div className="p-5 bg-white rounded-2xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-400 font-bold uppercase">المستندات المفهرسة (RAG)</div>
          <div className="text-3xl font-extrabold text-gray-900 mt-1">342</div>
          <div className="text-[11px] text-blue-600 mt-1 font-semibold">1,820 فقرة في pgvector</div>
        </div>

        <div className="p-5 bg-white rounded-2xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-400 font-bold uppercase">الشركات المعزولة (Tenants)</div>
          <div className="text-3xl font-extrabold text-gray-900 mt-1">12</div>
          <div className="text-[11px] text-indigo-600 mt-1 font-semibold">حماية RLS مفعلة</div>
        </div>

        <div className="p-5 bg-white rounded-2xl border border-gray-100 shadow-xs">
          <div className="text-xs text-gray-400 font-bold uppercase">متوسط جودة البيانات</div>
          <div className="text-3xl font-extrabold text-emerald-600 mt-1">98.4%</div>
          <div className="text-[11px] text-gray-500 mt-1 font-semibold">قواعد تدقيق حتمية</div>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="p-6 bg-white rounded-2xl border border-gray-100 shadow-xs space-y-4">
          <h3 className="font-bold text-gray-800 text-sm">مشاريع الاستيراد الأخيرة</h3>
          <div className="space-y-2 text-xs">
            <div className="flex justify-between items-center p-3 bg-gray-50 rounded-xl">
              <div>
                <div className="font-semibold text-gray-800">استيراد محفظة التمويل العقاري 2026</div>
                <div className="text-gray-400 text-[10px]">شركة النور للحلول المالية | 3 ملفات</div>
              </div>
              <span className="px-2.5 py-1 bg-emerald-50 text-emerald-700 border border-emerald-200 rounded-full font-bold text-[10px]">
                COMMITTED
              </span>
            </div>
            <div className="flex justify-between items-center p-3 bg-gray-50 rounded-xl">
              <div>
                <div className="font-semibold text-gray-800">تحديث عقود العملاء - الربع الأخير</div>
                <div className="text-gray-400 text-[10px]">شركة الأمل للمقاولات | 12 ملف PDF</div>
              </div>
              <span className="px-2.5 py-1 bg-blue-50 text-blue-700 border border-blue-200 rounded-full font-bold text-[10px]">
                IN_REVIEW
              </span>
            </div>
          </div>
        </div>

        <div className="p-6 bg-white rounded-2xl border border-gray-100 shadow-xs space-y-4">
          <h3 className="font-bold text-gray-800 text-sm">روابط الوصول السريع</h3>
          <div className="grid grid-cols-2 gap-3 text-xs">
            <Link
              href="/import/wizard/job-demo-001"
              className="p-4 border rounded-xl hover:border-blue-500 hover:bg-blue-50/50 transition block text-center"
            >
              <div className="text-lg mb-1">🧙‍♂️</div>
              <div className="font-bold text-gray-800">معالج الاستيراد</div>
              <div className="text-[10px] text-gray-400">8 خطوات من الرفع للاعتماد</div>
            </Link>

            <Link
              href="/knowledge"
              className="p-4 border rounded-xl hover:border-blue-500 hover:bg-blue-50/50 transition block text-center"
            >
              <div className="text-lg mb-1">🔍</div>
              <div className="font-bold text-gray-800">البحث في المعرفة</div>
              <div className="text-[10px] text-gray-400">استعلام RAG موثق بالمصادر</div>
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
