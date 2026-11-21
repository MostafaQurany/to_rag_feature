import './globals.css';
import React from 'react';

export const metadata = {
  title: 'Data Intelligence & Onboarding Platform',
  description: 'Enterprise Document Intelligence & Data Onboarding Platform',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="antialiased bg-gray-50 text-gray-900">{children}</body>
    </html>
  );
}
