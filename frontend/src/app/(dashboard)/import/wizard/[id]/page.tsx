import WizardContainer from '@/components/wizard/WizardContainer';

export default function WizardPage({ params }: { params: { id: string } }) {
  return (
    <div className="min-h-screen bg-gray-50 py-10 px-4">
      <WizardContainer jobId={params.id} />
    </div>
  );
}
