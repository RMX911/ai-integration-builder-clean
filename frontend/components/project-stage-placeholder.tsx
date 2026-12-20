import Link from "next/link";

const stageInfo = {
  overview: {
    title: "Project Overview",
    eyebrow: "PROJECT STATUS",
    description: "This screen will bring the project requirement, discovered operations, generation status, and readiness summary together.",
    status: "Overview is planned for the next implementation stage.",
  },
  code: {
    title: "Code Workspace",
    eyebrow: "GENERATED PACKAGE",
    description: "Generated files, validation panels, and the restricted action panel will appear here after deterministic Python generation is implemented.",
    status: "No code has been generated for this project yet.",
  },
  "try-it-out": {
    title: "Try It Out",
    eyebrow: "OPTIONAL MOCK TESTING",
    description: "This area is reserved for explicitly labeled fixture-based mock tests. It will not make requests to the API provider.",
    status: "Mock testing is not implemented yet.",
  },
} as const;

export default function ProjectStagePlaceholder({ projectId, stage }: {
  projectId: string;
  stage: keyof typeof stageInfo;
}) {
  const info = stageInfo[stage];
  return <section className="stage-placeholder">
    <div className="eyebrow"><span className="eyebrow-line" />{info.eyebrow}</div>
    <h1 className="screen-title">{info.title}</h1>
    <p className="screen-subtitle">{info.description}</p>
    <div className="not-implemented-card">
      <span className="material-symbols">construction</span>
      <div><b>{info.status}</b><p>This is a staged implementation. No simulated result is shown as completed work.</p></div>
    </div>
    <div className="placeholder-actions">
      <Link href={`/projects/${projectId}/configure`} className="primary-button">Review API operations <span className="material-symbols">arrow_forward</span></Link>
      <Link href="/projects" className="secondary-button">Back to Projects</Link>
    </div>
  </section>;
}
