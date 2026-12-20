import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const backendBaseUrl = process.env.BACKEND_API_BASE_URL ?? "http://127.0.0.1:8000";

export async function GET() {
  try {
    const response = await fetch(new URL("/health", backendBaseUrl), { cache: "no-store" });
    const payload = await response.json();
    return NextResponse.json(payload, { status: response.status });
  } catch {
    return NextResponse.json(
      { status: "error", service: "api-integration-builder" },
      { status: 502 },
    );
  }
}
