import { describe, expect, it } from "vitest";
import { AccessKeys } from "../src/access";
import { ACCESS_HEADER } from "../src/admin";
import { handle } from "../src/app";
import { dayStart, runMinute, utcDay } from "../src/cron";
import type { Edge } from "../src/edge";
import { DAILY_SINCE, SNAPSHOT_VERSION } from "../src/snapshot";
import {
  CountedD1,
  FakeCerts,
  FakeNet,
  NOW,
  accessClaims,
  acmeDatabase,
  addGlobex,
  request,
  rsaKey,
  signJwt,
  type FakeSite,
  type SqliteD1,
} from "./helpers";

const KEY = await rsaKey("acme-2026-10");
const KEYS = new AccessKeys(new FakeCerts([KEY]).fetcher);
const DAY = 86400;

class FakeEdge implements Edge {
  readonly stored = new Map<string, Response>();
  readonly tasks: Promise<unknown>[] = [];
  cache = {
    match: async (key: string) => this.stored.get(key)?.clone(),
    put: async (key: string, response: Response) => {
      this.stored.set(key, response);
    },
  };
  later = (task: Promise<unknown>) => {
    this.tasks.push(task);
  };
}

async function tick(db: SqliteD1 | CountedD1, at = NOW, sites: Record<string, FakeSite> = {}) {
  const net = new FakeNet(sites);
  await runMinute(db, at, net.fetcher, net.clock);
}

function view(db: SqliteD1 | CountedD1, path = "/api/status", now = NOW, edge?: Edge, init: RequestInit = {}) {
  return handle(request(path, init), db, now, KEYS, edge);
}

function addDay(db: SqliteD1, day: number, outage: number) {
  db.exec(
    "INSERT INTO daily (tenant_id, component_id, day, operational, outage) VALUES ('acme', 'website', ?, 100, ?)",
    utcDay(day),
    outage,
  );
}

async function admin(db: SqliteD1, path: string, method: string, body?: unknown) {
  const token = await signJwt(KEY, accessClaims(NOW));
  const init = { method, headers: { [ACCESS_HEADER]: token }, ...(body ? { body: JSON.stringify(body) } : {}) };
  return handle(request(path, init), db, NOW, KEYS);
}

describe("a view of the page", () => {
  it("reads the tenant and one snapshot row, whatever the number of components and days", async () => {
    const db = acmeDatabase();
    await tick(db);
    const counted = new CountedD1(db);
    for (const path of ["/", "/api/status"]) {
      counted.counts.queries = 0;
      expect((await view(counted, path)).status).toBe(200);
      expect(counted.counts.queries).toBe(2);
    }
  });

  it("never touches the history tables once a snapshot exists", async () => {
    const db = acmeDatabase();
    await tick(db);
    const before = await (await view(db)).text();
    for (const table of ["components", "minutes", "daily", "incidents", "maintenance"]) {
      db.raw.exec(`DROP TABLE ${table}`);
    }
    expect(await (await view(db)).text()).toBe(before);
  });

  it("builds and stores the snapshot itself before the first cron minute", async () => {
    const db = acmeDatabase();
    await view(db);
    expect(db.rows("SELECT tenant_id, made_at FROM snapshots")).toEqual([{ tenant_id: "acme", made_at: NOW }]);
    const counted = new CountedD1(db);
    await view(counted);
    expect(counted.counts.queries).toBe(2);
  });

  it("rebuilds a snapshot of another format", async () => {
    const db = acmeDatabase();
    db.exec("INSERT INTO snapshots VALUES ('acme', 0, ?)", JSON.stringify({ version: SNAPSHOT_VERSION + 1 }));
    const body = (await (await view(db)).json()) as { components: unknown[] };
    expect(body.components).toHaveLength(4);
    expect(db.rows("SELECT made_at FROM snapshots")).toEqual([{ made_at: NOW }]);
  });
});

describe("the edge cache", () => {
  it("answers repeated views without a D1 query and with the same headers", async () => {
    const db = acmeDatabase();
    await tick(db);
    const counted = new CountedD1(db);
    const edge = new FakeEdge();
    for (const path of ["/?lang=en", "/api/status"]) {
      const first = await view(counted, path, NOW, edge);
      await Promise.all(edge.tasks);
      counted.counts.queries = 0;
      const second = await view(counted, path, NOW + 1, edge);
      expect(counted.counts.queries).toBe(0);
      expect(second.status).toBe(200);
      expect([...second.headers]).toEqual([...first.headers]);
      expect(second.headers.get("cache-control")).toBe("public, max-age=30");
      expect(await second.text()).toBe(await first.text());
    }
  });

  it("keeps one entry per hostname and locale, whatever else the URL and the headers say", async () => {
    const db = acmeDatabase();
    const edge = new FakeEdge();
    for (const path of ["/", "/?x=1", "/?lang=xx", "/?lang=en", "/?lang=en&x=2", "/api/status", "/api/status?x=3"]) {
      await view(db, path, NOW, edge);
    }
    await view(db, "/", NOW, edge, { headers: { "accept-language": "ru-UA,ru;q=0.9" } });
    expect([...edge.stored.keys()].sort()).toEqual([
      "https://status.acme.example/?lang=default",
      "https://status.acme.example/?lang=en",
      "https://status.acme.example/?lang=ru",
      "https://status.acme.example/api/status",
    ]);
  });

  it("does not mix the tenants of two hostnames", async () => {
    const db = acmeDatabase();
    addGlobex(db);
    const edge = new FakeEdge();
    await view(db, "/api/status", NOW, edge);
    const other = await handle(request("/api/status", {}, "https://status.globex.example"), db, NOW, KEYS, edge);
    expect(await other.json()).toMatchObject({ tenant: "globex" });
  });

  it("answers HEAD without a body and still stores the whole page", async () => {
    const db = acmeDatabase();
    const edge = new FakeEdge();
    for (let index = 0; index < 2; index += 1) {
      const head = await view(db, "/", NOW, edge, { method: "HEAD" });
      expect(head.status).toBe(200);
      expect(await head.text()).toBe("");
      expect(head.headers.get("content-type")).toBe("text/html; charset=utf-8");
    }
    expect(await (await view(db, "/", NOW, edge)).text()).toContain("</html>");
  });

  it("stores no push, admin request, unknown path or unknown hostname", async () => {
    const db = acmeDatabase();
    const edge = new FakeEdge();
    await view(db, "/api/push", NOW, edge, { method: "POST", body: "{}" });
    await view(db, "/", NOW, edge, { method: "POST", body: "{}" });
    await view(db, "/api/admin/notices", NOW, edge);
    await view(db, "/nothing", NOW, edge);
    await handle(request("/", {}, "https://status.unknown.example"), db, NOW, KEYS, edge);
    expect(edge.stored.size).toBe(0);
    expect(edge.tasks).toEqual([]);
  });
});

describe("the snapshot of the cron", () => {
  it("equals what the tables say, on the first minute, the next one and after midnight", async () => {
    const db = acmeDatabase();
    const midnight = dayStart(NOW) + DAY;
    addDay(db, midnight - DAY * 90, 7);
    addDay(db, midnight - DAY * 89, 8);
    addDay(db, midnight - DAY * 2, 9);
    for (const at of [midnight - 120, midnight - 60, midnight, midnight + 60]) {
      await tick(db, at, { "https://acme.example": { status: [0] } });
      const kept = db.rows<{ data: string }>("SELECT data FROM snapshots")[0]?.data ?? "";
      const page = await (await view(db, "/?lang=en", at)).text();
      db.exec("DELETE FROM snapshots");
      expect(await (await view(db, "/?lang=en", at)).text()).toBe(page);
      db.exec("UPDATE snapshots SET data = ?", kept);
    }
  });

  it("reads the closed days once a day and only today's rows in between", async () => {
    const db = acmeDatabase();
    addDay(db, NOW - DAY, 5);
    await tick(db, NOW);
    db.exec("UPDATE daily SET outage = 50 WHERE day = ?", utcDay(NOW - DAY));
    await tick(db, NOW + 60);
    const daily = () => {
      const row = db.rows<{ data: string }>("SELECT data FROM snapshots")[0];
      return (JSON.parse(row?.data ?? "{}") as { daily: Record<string, Record<string, number[]>> }).daily.website;
    };
    expect(daily()).toEqual({ [utcDay(NOW - DAY)]: [100, 0, 5, 0, 0], [utcDay(NOW)]: [2, 0, 0, 0, 0] });
    await tick(db, dayStart(NOW) + DAY);
    expect(daily()?.[utcDay(NOW - DAY)]).toEqual([100, 0, 50, 0, 0]);
  });

  it("finds today's rows by primary key", () => {
    const db = acmeDatabase();
    const plan = db.rows<{ detail: string }>(`EXPLAIN QUERY PLAN ${DAILY_SINCE}`, "2026-10-23");
    expect(plan.map((row) => row.detail).at(-1)).toContain("(tenant_id=? AND component_id=? AND day>?)");
  });

  it("follows a component that joins or leaves within the minute", async () => {
    const db = acmeDatabase();
    await tick(db, NOW);
    db.exec("DELETE FROM components WHERE id = 'docs'");
    db.exec("INSERT INTO components (tenant_id, id, title, position, push) VALUES ('acme', 'shop', 'Shop', 9, 0)");
    db.exec("INSERT INTO daily (tenant_id, component_id, day, outage) VALUES ('acme', 'shop', ?, 1)", utcDay(NOW - DAY));
    await tick(db, NOW + 60);
    const body = (await (await view(db, "/api/status", NOW + 60)).json()) as {
      components: { id: string; uptime_90d: number | null }[];
    };
    expect(body.components.map((row) => row.id)).toEqual(["website", "api", "payments-checkout", "shop"]);
    expect(body.components.at(-1)?.uptime_90d).toBe(0);
  });

  it("does not replace a newer snapshot with an older one", async () => {
    const db = acmeDatabase();
    await view(db, "/api/status", NOW + 30);
    await tick(db, NOW);
    expect(db.rows("SELECT made_at FROM snapshots")).toEqual([{ made_at: NOW + 30 }]);
  });

  it("keeps the tenants apart", async () => {
    const db = acmeDatabase();
    addGlobex(db);
    await tick(db);
    const data = db.rows<{ tenant_id: string; data: string }>("SELECT tenant_id, data FROM snapshots ORDER BY tenant_id");
    expect(data.map((row) => row.tenant_id)).toEqual(["acme", "globex"]);
    expect(data[1]?.data).toContain("Shop");
    expect(data[1]?.data).not.toContain("website");
  });
});

describe("an admin change", () => {
  it("is on the page at once, not only after the next cron minute", async () => {
    const db = acmeDatabase();
    await tick(db);
    const created = await admin(db, "/api/admin/incidents", "POST", { title: "Checkout fails", impact: "outage" });
    const { id } = (await created.json()) as { id: number };
    expect(await (await view(db)).text()).toContain("Checkout fails");
    await admin(db, `/api/admin/incidents/${id}`, "PATCH", { title: "Checkout is slow" });
    expect(await (await view(db)).text()).toContain("Checkout is slow");
  });

  it("that is refused leaves the snapshot alone", async () => {
    const db = acmeDatabase();
    expect((await admin(db, "/api/admin/incidents", "POST", { title: "Hm" })).status).toBe(400);
    expect(db.rows("SELECT * FROM snapshots")).toEqual([]);
  });

  it("shows a maintenance window until it ends, also when the cron stopped", async () => {
    const db = acmeDatabase();
    db.exec(
      "INSERT INTO maintenance (tenant_id, title, starts_at, ends_at) VALUES ('acme', 'Upgrade', ?, ?)",
      NOW - 60,
      NOW + 60,
    );
    await tick(db);
    expect(await (await view(db, "/api/status", NOW + 59)).text()).toContain("Upgrade");
    expect(await (await view(db, "/api/status", NOW + 60)).text()).not.toContain("Upgrade");
  });
});
