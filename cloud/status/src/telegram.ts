import { isRecord } from "./http";
import { PROBE_TIMEOUT_MS, USER_AGENT, type Fetcher } from "./probe";

export const TELEGRAM_API = "https://api.telegram.org";
export const MAX_ERROR_LENGTH = 200;

export type ChatCall = "getChat" | "sendMessage";

export interface TelegramAnswer {
  ok: boolean;
  refused: boolean;
  error: string;
  movedTo: string | null;
}

async function details(response: Response): Promise<{ description: string; movedTo: string | null }> {
  try {
    const body: unknown = await response.json();
    const parameters = isRecord(body) && isRecord(body.parameters) ? body.parameters : {};
    const moved = parameters.migrate_to_chat_id;
    return {
      description: isRecord(body) && typeof body.description === "string" ? body.description : "",
      movedTo: Number.isSafeInteger(moved) ? String(moved) : null,
    };
  } catch {
    return { description: "", movedTo: null };
  }
}

export async function callTelegram(
  fetcher: Fetcher,
  token: string,
  method: ChatCall,
  payload: Record<string, unknown>,
): Promise<TelegramAnswer> {
  let response: Response;
  try {
    response = await fetcher(`${TELEGRAM_API}/bot${token}/${method}`, {
      method: "POST",
      headers: { "content-type": "application/json", "user-agent": USER_AGENT },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
  } catch {
    return { ok: false, refused: false, error: "network error", movedTo: null };
  }
  const { status } = response;
  if (status >= 200 && status < 300) {
    await response.body?.cancel();
    return { ok: true, refused: false, error: "", movedTo: null };
  }
  const { description, movedTo } = await details(response);
  return {
    ok: false,
    refused: status >= 400 && status < 500 && status !== 429,
    error: `${status} ${description}`.trim().slice(0, MAX_ERROR_LENGTH),
    movedTo,
  };
}
