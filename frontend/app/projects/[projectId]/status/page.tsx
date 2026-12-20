import ProcessingStatus from "@/components/processing-status";

export default async function StatusPage({ params }: { params: Promise<{ projectId: string }> }) {
  const { projectId } = await params;
  return <ProcessingStatus projectId={projectId} />;
}
