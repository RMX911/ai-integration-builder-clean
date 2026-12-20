import ProjectBuilder from "@/components/project-builder";

export default async function ConfigureProjectPage({ params }: { params: Promise<{ projectId: string }> }) {
  const { projectId } = await params;
  return <ProjectBuilder initialProjectId={projectId} />;
}
