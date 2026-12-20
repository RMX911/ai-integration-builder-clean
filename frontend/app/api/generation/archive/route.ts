const backendBaseUrl = process.env.BACKEND_API_BASE_URL ?? "http://127.0.0.1:8000";

export async function POST(request: Request) {
  try {
    const response = await fetch(`${backendBaseUrl}/api/generation/archive`, {
      method: "POST", headers: { "content-type": "application/json" },
      body: await request.text(), cache: "no-store",
    });
    return new Response(response.body, {
      status: response.status,
      headers: {
        "content-type": response.headers.get("content-type") ?? "application/json",
        ...(response.headers.get("content-disposition") ? { "content-disposition": response.headers.get("content-disposition")! } : {}),
      },
    });
  } catch {
    return Response.json({ detail: "The API service could not package the generated files. Check that the backend is running and retry." }, { status: 502 });
  }
}
