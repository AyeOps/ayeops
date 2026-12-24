import { askedLocale } from "./i18n";

export interface EdgeCache {
  match(key: string): Promise<Response | undefined>;
  put(key: string, response: Response): Promise<void>;
}

export interface Edge {
  cache: EdgeCache;
  later(task: Promise<unknown>): void;
}

export const NO_EDGE: Edge = {
  cache: { match: async () => undefined, put: async () => undefined },
  later: () => undefined,
};

export function viewKey(request: Request, url: URL): string | null {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return null;
  }
  if (url.pathname === "/api/status") {
    return `https://${url.hostname}/api/status`;
  }
  if (url.pathname !== "/") {
    return null;
  }
  const asked = askedLocale(url.searchParams.get("lang"), request.headers.get("accept-language"));
  return `https://${url.hostname}/?lang=${asked ?? "default"}`;
}
