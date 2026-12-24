import type { Database } from "./db";
import type { ChatCall, TelegramAnswer } from "./telegram";

export const CHECK_SECONDS = 3600;
export const RECHECK_SECONDS = 300;
export const FORGET_SECONDS = 3 * CHECK_SECONDS;

export interface CheckedChat {
  id: string;
  notify_chat: string;
  moved_to: string | null;
  ok: number | null;
  checked_at: number | null;
  send_error: string | null;
}

export type HealthRow = [
  tenantId: string,
  chat: string,
  movedTo: string | null,
  ok: number,
  error: string,
  checkedAt: number,
  sendError: string | null,
];

export interface NoticeHealth {
  state: "ok" | "refused" | "unchecked";
  error: string;
  checked_at: number | null;
  moved_to: string | null;
}

const SAVE =
  "INSERT INTO notice_health (tenant_id, chat, moved_to, ok, error, checked_at, send_error) " +
  "SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), json_extract(value, '$[2]'), " +
  "json_extract(value, '$[3]'), json_extract(value, '$[4]'), json_extract(value, '$[5]'), " +
  "json_extract(value, '$[6]') " +
  "FROM json_each(?) WHERE true " +
  "ON CONFLICT (tenant_id) DO UPDATE SET chat = excluded.chat, moved_to = excluded.moved_to, " +
  "ok = excluded.ok, error = excluded.error, checked_at = excluded.checked_at, send_error = excluded.send_error";

const READ =
  "SELECT h.ok, h.error, h.checked_at, h.moved_to, h.send_error FROM tenants t " +
  "LEFT JOIN notice_health h ON h.tenant_id = t.id AND h.chat = t.notify_chat " +
  "WHERE t.id = ? AND t.notify_chat IS NOT NULL";

export function due(chat: CheckedChat, minute: number): boolean {
  return chat.checked_at === null || minute - chat.checked_at >= (chat.ok === 1 ? CHECK_SECONDS : RECHECK_SECONDS);
}

function sendError(chat: CheckedChat, call: ChatCall, answer: TelegramAnswer): string | null {
  if (call === "getChat") {
    return chat.send_error;
  }
  return answer.ok || answer.movedTo !== null ? null : answer.error;
}

export function healthRow(chat: CheckedChat, call: ChatCall, answer: TelegramAnswer, minute: number): HealthRow[] {
  if (!answer.ok && !answer.refused) {
    return [];
  }
  const movedTo = answer.movedTo ?? chat.moved_to;
  const kept = sendError(chat, call, answer);
  return [[chat.id, chat.notify_chat, movedTo, answer.ok ? 1 : 0, answer.error, minute, kept]];
}

export async function saveHealth(db: Database, rows: readonly HealthRow[]): Promise<void> {
  await db.prepare(SAVE).bind(JSON.stringify(rows)).run();
}

export async function readHealth(db: Database, tenantId: string, now: number): Promise<NoticeHealth | null> {
  const row = await db.prepare(READ).bind(tenantId).first<{
    ok: number | null;
    error: string | null;
    checked_at: number | null;
    moved_to: string | null;
    send_error: string | null;
  }>();
  if (row === null) {
    return null;
  }
  const known = row.checked_at !== null && now - row.checked_at <= FORGET_SECONDS;
  const error = row.error || (row.send_error ?? "");
  return {
    state: known ? (row.ok === 1 && row.send_error === null ? "ok" : "refused") : "unchecked",
    error,
    checked_at: row.checked_at,
    moved_to: row.moved_to,
  };
}
