const backendBaseUrl = process.env.BACKEND_API_BASE_URL ?? "http://127.0.0.1:8000";

export async function POST(request: Request) {
  try {
    const filename = request.headers.get("x-file-name");
    if (!filename) {
      return Response.json({ detail: "Choose an OpenAPI JSON or YAML file to upload." }, { status: 400 });
    }
    const body = await request.arrayBuffer();
    const response = await fetch(`${backendBaseUrl}/api/specs/upload`, {
      method: "POST",
      headers: {
        "x-file-name": filename,
        "content-type": request.headers.get("content-type") ?? "application/octet-stream",
      },
      body,
      cache: "no-store",
    });
    return new Response(response.body, {
      status: response.status,
      headers: { "content-type": response.headers.get("content-type") ?? "application/json" },
    });
  } catch {
    return Response.json(
      { detail: "The API service could not process the upload. Check that the backend is running and try again." },
      { status: 502 },
    );
  }
}
