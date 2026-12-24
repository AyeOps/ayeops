import { dayStart, utcDay } from "./cron";
import type { Database } from "./db";
import { STATES } from "./states";
import type { Tenant } from "./tenant";
import {
  HISTORY_DAYS,
  historyOf,
  readStatus,
  type CountRow,
  type IncidentRow,
  type LatestRow,
  type MaintenanceRow,
  type StatusData,
} from "./view";

export const SNAPSHOT_VERSION = 1;

const STORE =
  "INSERT INTO snapshots (tenant_id, made_at, data) " +
  "SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), json_extract(value, '$[2]') " +
  "FROM json_each(?) WHERE true " +
  "ON CONFLICT (tenant_id) DO UPDATE SET made_at = excluded.made_at, data = excluded.data " +
  "WHERE excluded.made_at >= snapshots.made_at";

export const DAILY_SINCE =
  `SELECT d.tenant_id, d.component_id, d.day, ${STATES.map((state) => `d.${state}`).join(", ")} ` +
  "FROM components c CROSS JOIN daily d " +
  "ON d.tenant_id = c.tenant_id AND d.component_id = c.id AND d.day >= ?";

export interface Recorded {
  tenant_id: string;
  id: string;
  title: string;
}

function parse(raw: string): StatusData | null {
  const data = JSON.parse(raw) as StatusData & { version: number };
  return data.version === SNAPSHOT_VERSION ? data : null;
}

async function store(db: Database, now: number, found: ReadonlyMap<string, StatusData>): Promise<void> {
  const rows = [...found].map(([tenantId, data]) => [tenantId, now, { ...data, version: SNAPSHOT_VERSION }]);
  await db.prepare(STORE).bind(JSON.stringify(rows)).run();
}

export async function refreshSnapshot(db: Database, tenant: Tenant, now: number): Promise<StatusData> {
  const data = await readStatus(db, tenant.id, now);
  await store(db, now, new Map([[tenant.id, data]]));
  return data;
}

export async function currentStatus(db: Database, tenant: Tenant, now: number): Promise<StatusData> {
  const row = await db
    .prepare("SELECT data FROM snapshots WHERE tenant_id = ?")
    .bind(tenant.id)
    .first<{ data: string }>();
  return (row && parse(row.data)) ?? refreshSnapshot(db, tenant, now);
}

function continues(previous: StatusData | undefined, day: string, ids: readonly string[]): boolean {
  return previous?.day === day && ids.every((id) => Object.hasOwn(previous.daily, id));
}

export async function storeSnapshots(
  db: Database,
  now: number,
  components: readonly Recorded[],
  latest: readonly (LatestRow & { tenant_id: string })[],
  incidents: readonly IncidentRow[],
  maintenance: readonly MaintenanceRow[],
): Promise<void> {
  const day = utcDay(now);
  const { results } = await db.prepare("SELECT tenant_id, data FROM snapshots").all<{
    tenant_id: string;
    data: string;
  }>();
  const previous = new Map(
    results.flatMap((row) => {
      const data = parse(row.data);
      return data === null ? [] : [[row.tenant_id, data] as const];
    }),
  );
  const tenants = [...new Set(components.map((row) => row.tenant_id))].map((id) => {
    const own = components.filter((row) => row.tenant_id === id);
    return { id, own, ids: own.map((row) => row.id) };
  });
  const kept = tenants.every(({ id, ids }) => continues(previous.get(id), day, ids));
  const since = kept ? day : utcDay(dayStart(now) - (HISTORY_DAYS - 1) * 86400);
  const daily = await db.prepare(DAILY_SINCE).bind(since).all<CountRow & { tenant_id: string }>();
  const snapshots = new Map<string, StatusData>();
  for (const { id, own, ids } of tenants) {
    const mine = <T extends { tenant_id: string }>(rows: readonly T[]) => rows.filter((row) => row.tenant_id === id);
    const fresh = historyOf(ids, mine(daily.results));
    const before = kept ? (previous.get(id)?.daily ?? {}) : {};
    snapshots.set(id, {
      day,
      components: own.map((row) => ({ id: row.id, title: row.title })),
      latest: mine(latest).map((row) => ({ component_id: row.component_id, minute: row.minute, state: row.state })),
      daily: Object.fromEntries(ids.map((component) => [component, { ...before[component], ...fresh[component] }])),
      incidents: mine(incidents),
      maintenance: mine(maintenance),
    });
  }
  await store(db, now, snapshots);
}
