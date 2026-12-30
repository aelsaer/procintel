import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

// The commit the image was built from (infra/server/deploy.sh), so the
// maintenance service can tell when the web runs other code than the API.
const COMMIT = /^[0-9a-f]{7,40}$/;

export function GET() {
  const commit = (process.env.PROCINTEL_COMMIT ?? "").trim().toLowerCase();
  return NextResponse.json(
    { status: "ok", commit: COMMIT.test(commit) ? commit : "unknown" },
    { headers: { "Cache-Control": "no-store" } },
  );
}
