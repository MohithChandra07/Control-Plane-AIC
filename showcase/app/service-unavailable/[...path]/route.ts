export const dynamic = "force-dynamic";
function unavailable() {
  return Response.json({ detail: "Backend service is not configured." }, { status: 503 });
}
export { unavailable as GET, unavailable as POST, unavailable as PUT };
