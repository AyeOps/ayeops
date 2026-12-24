import { dayStart, scopeIds, utcDay } from "./cron";
import type { Database } from "./db";
import {
  STALE_SECONDS,
  STATES,
  dayState,
  emptyCounts,
  isState,
  overall,
  uptime,
  type Counts,
  type State,
} from "./states";
import type { Tenant } from "./tenant";

export const HISTORY_DAYS = 90;
export const RECENT_INCIDENT_SECONDS = 86400;
export const MAX_WINDOWS = 20;

export interface DayView {
  day: string;
  state: State;
  uptime: number | null;
  counts: Counts;
}

export interface ComponentView {
  id: string;
  title: string;
  state: State;
  days: DayView[];
}

export interface IncidentView {
  id: number;
  title: string;
  body: string;
  state: string;
  impact: string;
  components: string[];
  startedAt: number;
  updatedAt: number;
  resolvedAt: number | null;
}

export interface MaintenanceView {
  id: number;
  title: string;
  body: string;
  components: string[];
  startsAt: number;
  endsAt: number;
  active: boolean;
}

export interface StatusView {
  tenant: { id: string; title: string; locale: string };
  overall: State;
  updatedAt: number | null;
  components: ComponentView[];
  incidents: IncidentView[];
  maintenance: MaintenanceView[];
}

export type CountRow = { component_id: string; day: string } & Counts;

export interface LatestRow {
  component_id: string;
  minute: number;
  state: string;
}

export interface IncidentRow {
  tenant_id: string;
  id: number;
  title: string;
  body: string;
  state: string;
  impact: string;
  components: string;
  started_at: number;
  updated_at: number;
  resolved_at: number | null;
}

export interface MaintenanceRow {
  tenant_id: string;
  id: number;
  title: string;
  body: string;
  components: string;
  starts_at: number;
  ends_at: number;
}

export type History = Record<string, Record<string, number[]>>;

export interface StatusData {
  day: string;
  components: { id: string; title: string }[];
  latest: LatestRow[];
  daily: History;
  incidents: IncidentRow[];
  maintenance: MaintenanceRow[];
}

export const INCIDENTS =
  "SELECT tenant_id, id, title, body, state, impact, components, started_at, updated_at, resolved_at " +
  "FROM incidents WHERE (resolved_at IS NULL OR resolved_at > ?)";

export const MAINTENANCE =
  "SELECT tenant_id, id, title, body, components, starts_at, ends_at FROM maintenance WHERE ends_at > ?";

export function historyOf(ids: readonly string[], rows: readonly CountRow[]): History {
  const history: History = Object.fromEntries(ids.map((id) => [id, {}]));
  for (const row of rows) {
    const days = Object.hasOwn(history, row.component_id) ? history[row.component_id] : undefined;
    if (days !== undefined) {
      days[row.day] = STATES.map((state) => row[state]);
    }
  }
  return history;
}

function counts(values: readonly number[] | undefined): Counts {
  const result = emptyCounts();
  STATES.forEach((state, index) => {
    result[state] = values?.[index] ?? 0;
  });
  return result;
}

export async function readStatus(db: Database, tenantId: string, now: number): Promise<StatusData> {
  const today = dayStart(now);
  const [components, latest, daily, incidents, maintenance] = await Promise.all([
    db
      .prepare("SELECT id, title FROM components WHERE tenant_id = ? ORDER BY position, id")
      .bind(tenantId)
      .all<{ id: string; title: string }>(),
    db
      .prepare(
        "SELECT m.component_id, m.minute, m.state FROM components c JOIN minutes m " +
          "ON m.tenant_id = c.tenant_id AND m.component_id = c.id AND m.minute = " +
          "(SELECT MAX(minute) FROM minutes WHERE tenant_id = c.tenant_id AND component_id = c.id) " +
          "WHERE c.tenant_id = ?",
      )
      .bind(tenantId)
      .all<LatestRow>(),
    db
      .prepare(
        `SELECT component_id, day, ${STATES.join(", ")} FROM daily ` +
          "WHERE tenant_id = ? AND day >= ?",
      )
      .bind(tenantId, utcDay(today - (HISTORY_DAYS - 1) * 86400))
      .all<CountRow>(),
    db
      .prepare(`${INCIDENTS} AND tenant_id = ? ORDER BY started_at DESC`)
      .bind(now - RECENT_INCIDENT_SECONDS, tenantId)
      .all<IncidentRow>(),
    db
      .prepare(`${MAINTENANCE} AND tenant_id = ? ORDER BY starts_at`)
      .bind(now, tenantId)
      .all<MaintenanceRow>(),
  ]);
  return {
    day: utcDay(today),
    components: components.results,
    latest: latest.results,
    daily: historyOf(
      components.results.map((row) => row.id),
      daily.results,
    ),
    incidents: incidents.results,
    maintenance: maintenance.results,
  };
}

export function statusView(tenant: Tenant, data: StatusData, now: number): StatusView {
  const firstDay = dayStart(now) - (HISTORY_DAYS - 1) * 86400;
  const newest = data.latest.reduce<number | null>(
    (max, row) => (max === null || row.minute > max ? row.minute : max),
    null,
  );
  const current = new Map(
    data.latest
      .filter((row) => now - row.minute <= STALE_SECONDS)
      .map((row) => [row.component_id, row.state]),
  );
  const titles = new Map(data.components.map((row) => [row.id, row.title]));
  const views: ComponentView[] = data.components.map((component) => {
    const state = current.get(component.id);
    const days: DayView[] = [];
    for (let index = 0; index < HISTORY_DAYS; index += 1) {
      const day = utcDay(firstDay + index * 86400);
      const dayCounts = counts(data.daily[component.id]?.[day]);
      days.push({ day, state: dayState(dayCounts), uptime: uptime(dayCounts), counts: dayCounts });
    }
    return {
      id: component.id,
      title: component.title,
      state: isState(state) ? state : "no_data",
      days,
    };
  });
  const named = (raw: string): string[] =>
    scopeIds(raw).flatMap((id) => {
      const title = titles.get(id);
      return title === undefined ? [] : [title];
    });
  return {
    tenant: { id: tenant.id, title: tenant.title, locale: tenant.locale },
    overall: overall(views.map((view) => view.state)),
    updatedAt: newest,
    components: views,
    incidents: data.incidents.map((row) => ({
      id: row.id,
      title: row.title,
      body: row.body,
      state: row.state,
      impact: row.impact,
      components: named(row.components),
      startedAt: row.started_at,
      updatedAt: row.updated_at,
      resolvedAt: row.resolved_at,
    })),
    maintenance: data.maintenance.filter((row) => row.ends_at > now).slice(0, MAX_WINDOWS).map((row) => ({
      id: row.id,
      title: row.title,
      body: row.body,
      components: named(row.components),
      startsAt: row.starts_at,
      endsAt: row.ends_at,
      active: row.starts_at <= now,
    })),
  };
}

export function publicJson(view: StatusView): unknown {
  return {
    tenant: view.tenant.id,
    title: view.tenant.title,
    overall: view.overall,
    updated_at: view.updatedAt,
    components: view.components.map((component) => ({
      id: component.id,
      title: component.title,
      state: component.state,
      uptime_90d: uptime(
        component.days.reduce((total, day) => {
          for (const state of STATES) {
            total[state] += day.counts[state];
          }
          return total;
        }, emptyCounts()),
      ),
    })),
    incidents: view.incidents.map((incident) => ({
      id: incident.id,
      title: incident.title,
      body: incident.body,
      state: incident.state,
      impact: incident.impact,
      components: incident.components,
      started_at: incident.startedAt,
      updated_at: incident.updatedAt,
      resolved_at: incident.resolvedAt,
    })),
    maintenance: view.maintenance.map((window) => ({
      id: window.id,
      title: window.title,
      body: window.body,
      components: window.components,
      starts_at: window.startsAt,
      ends_at: window.endsAt,
    })),
  };
}
