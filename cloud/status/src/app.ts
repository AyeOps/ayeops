import { ACCESS_KEYS, type AccessKeys } from "./access";
import { handleAdmin } from "./admin";
import type { Database } from "./db";
import { NO_EDGE, viewKey, type Edge } from "./edge";
import { json, problem } from "./http";
import { pickLocale } from "./i18n";
import { PAGE_HEADERS, renderPage } from "./page";
import { handlePush } from "./push";
import { currentStatus } from "./snapshot";
import { tenantByHost, type Tenant } from "./tenant";
import { publicJson, statusView } from "./view";

function answer(request: Request, response: Response): Response {
  return request.method === "HEAD" ? new Response(null, response) : response;
}

async function publicView(request: Request, url: URL, db: Database, tenant: Tenant, now: number): Promise<Response> {
  const view = statusView(tenant, await currentStatus(db, tenant, now), now);
  if (url.pathname === "/api/status") {
    return json(200, publicJson(view), {
      "cache-control": "public, max-age=30",
      "access-control-allow-origin": "*",
    });
  }
  const locale = pickLocale(url.searchParams.get("lang"), request.headers.get("accept-language"), tenant.locale);
  return new Response(renderPage(view, { locale }), { headers: { ...PAGE_HEADERS, "content-language": locale } });
}

export async function handle(
  request: Request,
  db: Database,
  now: number,
  keys: AccessKeys = ACCESS_KEYS,
  edge: Edge = NO_EDGE,
): Promise<Response> {
  const url = new URL(request.url);
  const key = viewKey(request, url);
  const cached = key === null ? undefined : await edge.cache.match(key);
  if (cached !== undefined) {
    return answer(request, cached);
  }
  const tenant = await tenantByHost(db, url.hostname);
  if (url.pathname === "/api/push") {
    if (request.method !== "POST") {
      return new Response(null, { status: 405, headers: { allow: "POST" } });
    }
    return handlePush(request, db, now, tenant);
  }
  if (tenant === null) {
    return new Response("unknown status page\n", {
      status: 404,
      headers: { "content-type": "text/plain; charset=utf-8" },
    });
  }
  if (url.pathname.startsWith("/api/admin/")) {
    return handleAdmin(request, db, tenant, url.pathname, now, keys);
  }
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response(null, { status: 405, headers: { allow: "GET, HEAD" } });
  }
  if (key !== null) {
    const fresh = await publicView(request, url, db, tenant, now);
    edge.later(edge.cache.put(key, fresh.clone()));
    return answer(request, fresh);
  }
  return problem(404, "not found");
}
