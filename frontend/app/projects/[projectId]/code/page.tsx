import CodeWorkspace from "@/components/code-workspace";

export default async function CodePage({
  params,
  searchParams,
}: {
  params: Promise<{ projectId: string }>;
  searchParams: Promise<{ version?: string; file?: string; line?: string }>;
}) {
  const { projectId } = await params;
  const { version, file, line } = await searchParams;
  const parsedLine = line ? Number(line) : NaN;
  return (
    <CodeWorkspace
      projectId={projectId}
      initialVersionId={version ?? null}
      initialFile={file ?? null}
      initialLine={Number.isFinite(parsedLine) && parsedLine > 0 ? parsedLine : null}
    />
  );
}
