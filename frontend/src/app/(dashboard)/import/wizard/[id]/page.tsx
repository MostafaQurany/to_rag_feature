import WizardContainer from '@/components/wizard/WizardContainer';

// Next 16: route params are asynchronous.
export default async function WizardPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <div className="min-h-screen bg-gray-50 py-10 px-4">
      <WizardContainer jobId={id} />
    </div>
  );
}
