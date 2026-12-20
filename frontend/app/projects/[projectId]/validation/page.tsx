import ValidationReport from "@/components/validation-report";

export default async function ProjectValidationPage({
  params,
  searchParams,
}: {
  params: Promise<{ projectId: string }>;
  searchParams: Promise<{ version?: string }>;
}) {
  const { projectId } = await params;
  const { version } = await searchParams;
  return <ValidationReport projectId={projectId} initialVersionId={version ?? null} />;
}
