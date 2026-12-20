import TryItOutWorkspace from "@/components/try-it-out-workspace";

export default async function TryItOutPage({ params }: { params: Promise<{ projectId: string }> }) {
  const { projectId } = await params;
  return <TryItOutWorkspace projectId={projectId} />;
}
