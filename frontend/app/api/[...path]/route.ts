// Same-origin API proxy (replaces the former next.config rewrite). See lib/server/apiProxy.ts.
import { proxyToApi } from "@/lib/server/apiProxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Ctx = { params: Promise<{ path: string[] }> };

async function handle(req: Request, ctx: Ctx): Promise<Response> {
  return proxyToApi(req, (await ctx.params).path);
}

export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE, handle as HEAD };
