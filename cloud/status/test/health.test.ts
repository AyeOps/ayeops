import { describe, expect, it, vi } from "vitest";
import { AccessKeys } from "../src/access";
import { ACCESS_HEADER } from "../src/admin";
import { handle } from "../src/app";
import { runMinute } from "../src/cron";
import { CHECK_SECONDS, FORGET_SECONDS, RECHECK_SECONDS, readHealth } from "../src/health";
import { MAX_ERROR_LENGTH, TELEGRAM_API, callTelegram } from "../src/telegram";
import {
  FakeCerts,
  FakeNet,
  NOW,
  PUSH,
  accessClaims,
  acmeDatabase,
  pushRequest,
  request,
  rsaKey,
  signJwt,
  type FakeSite,
} from "./helpers";

const TOKEN = "123456:test-token";
const SEND = `${TELEGRAM_API}/bot${TOKEN}/sendMessage`;
const CHECK = `${TELEGRAM_API}/bot${TOKEN}/getChat`;
const CHAT = "-1001234567890";
const REFUSED = { ok: false, error_code: 400, description: "Bad Request: chat not found" };
const START = Math.floor(NOW / 60) * 60;
const KEY = await rsaKey("acme-2026-10");
const KEYS = new AccessKeys(new FakeCerts([KEY]).fetcher);

class Watch {
  readonly db = acmeDatabase();
  readonly sites: Record<string, FakeSite> = {};
  readonly net = new FakeNet(this.sites);

  constructor() {
    this.db.exec("UPDATE tenants SET notify_min = 'outage'");
  }

  async run(at: number, token: string | null = TOKEN) {
    return runMinute(this.db, at, this.net.fetcher, this.net.clock, token);
  }

  calls(url: string): Record<string, unknown>[] {
    return this.net.bodies
      .filter((call) => call.url === url)
      .map((call) => JSON.parse(call.body ?? "{}") as Record<string, unknown>);
  }

  health(now = START) {
    return readHealth(this.db, "acme", now);
  }
}

describe("the hourly check of the chat", () => {
  it("finds a chat that refuses the bot while nothing is wrong on the page", async () => {
    const watch = new Watch();
    watch.sites[CHECK] = { status: [400], body: REFUSED };
    const run = await watch.run(START);
    expect(run.notices).toEqual({ sent: 0, failed: 0 });
    expect(watch.calls(CHECK)).toEqual([{ chat_id: CHAT }]);
    expect(watch.calls(SEND)).toEqual([]);
    expect(await watch.health()).toEqual({
      state: "refused",
      error: "400 Bad Request: chat not found",
      checked_at: START,
      moved_to: null,
    });
  });

  it("runs once an hour while it passes and every five minutes while it is refused", async () => {
    const watch = new Watch();
    await watch.run(START);
    expect(await watch.health()).toMatchObject({ state: "ok", error: "", checked_at: START });
    await watch.run(START + CHECK_SECONDS - 60);
    expect(watch.calls(CHECK)).toHaveLength(1);
    watch.sites[CHECK] = { status: [403], body: { description: "Forbidden: bot was kicked" } };
    const failed = START + CHECK_SECONDS;
    await watch.run(failed);
    expect(watch.calls(CHECK)).toHaveLength(2);
    await watch.run(failed + RECHECK_SECONDS - 60);
    expect(watch.calls(CHECK)).toHaveLength(2);
    watch.sites[CHECK] = { status: [200] };
    await watch.run(failed + RECHECK_SECONDS);
    expect(await watch.health(failed + RECHECK_SECONDS)).toMatchObject({ state: "ok", error: "" });
  });

  it("checks a new chat on the next minute and forgets the answer of the old one", async () => {
    const watch = new Watch();
    watch.sites[CHECK] = { status: [400, 200], body: REFUSED };
    await watch.run(START);
    watch.db.exec("UPDATE tenants SET notify_chat = '-42'");
    expect(await watch.health()).toEqual({ state: "unchecked", error: "", checked_at: null, moved_to: null });
    await watch.run(START + 60);
    expect(watch.calls(CHECK).at(-1)).toEqual({ chat_id: "-42" });
    expect(await watch.health(START + 60)).toMatchObject({ state: "ok" });
  });

  it("records nothing while Telegram is down or limits the rate, and asks again next minute", async () => {
    const watch = new Watch();
    for (const [index, status] of [0, 500, 429].entries()) {
      watch.sites[CHECK] = { status: [status] };
      await watch.run(START + index * 60);
    }
    expect(watch.calls(CHECK)).toHaveLength(3);
    expect(watch.db.rows("SELECT * FROM notice_health")).toEqual([]);
  });

  it("goes back to unchecked when no check has got through for three hours", async () => {
    const watch = new Watch();
    await watch.run(START);
    expect(await watch.health(START + FORGET_SECONDS)).toMatchObject({ state: "ok" });
    expect(await watch.health(START + FORGET_SECONDS + 1)).toMatchObject({ state: "unchecked" });
  });

  it("does not run without a bot token, and a tenant without a chat has no health", async () => {
    const watch = new Watch();
    await watch.run(START, null);
    expect(watch.calls(CHECK)).toEqual([]);
    watch.db.exec("UPDATE tenants SET notify_chat = NULL");
    await watch.run(START + 60);
    expect(watch.calls(CHECK)).toEqual([]);
    expect(await watch.health()).toBeNull();
  });
});

describe("a notice Telegram refuses", () => {
  it("is recorded with Telegram's reason and logged", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const watch = new Watch();
    watch.sites["https://acme.example"] = { status: [0] };
    watch.sites[SEND] = { status: [403], body: { description: "Forbidden: bot was blocked" } };
    await watch.run(START);
    const run = await watch.run(START + 60);
    expect(run.notices).toEqual({ sent: 0, failed: 1 });
    expect(await watch.health(START + 60)).toMatchObject({ state: "refused", error: "403 Forbidden: bot was blocked" });
    expect(warn).toHaveBeenCalledWith("status notice for acme not sent: 403 Forbidden: bot was blocked");
    warn.mockRestore();
  });

  it("reaches the supergroup a group was upgraded to, on the next minute and from then on", async () => {
    const watch = new Watch();
    watch.sites["https://acme.example"] = { status: [0] };
    const moved = { description: "Bad Request: group chat was upgraded", parameters: { migrate_to_chat_id: -100777 } };
    watch.sites[SEND] = { status: [400], body: moved };
    await watch.run(START);
    await watch.run(START + 60);
    expect(await watch.health(START + 60)).toMatchObject({ state: "refused", moved_to: "-100777" });
    watch.sites[SEND] = { status: [200] };
    const run = await watch.run(START + 120);
    expect(run.notices).toEqual({ sent: 1, failed: 0 });
    expect(watch.calls(SEND).map((call) => call.chat_id)).toEqual([CHAT, "-100777"]);
    expect(await watch.health(START + 120)).toMatchObject({ state: "ok", moved_to: "-100777" });
    await watch.run(START + 120 + CHECK_SECONDS);
    expect(watch.calls(CHECK).at(-1)).toEqual({ chat_id: "-100777" });
  });

  describe("after the outage is over", () => {
    const BLOCKED = "403 Forbidden: bot was blocked by the user";

    async function refusedOnce(site: FakeSite) {
      const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
      const watch = new Watch();
      watch.sites["https://acme.example"] = { status: [0] };
      watch.sites[SEND] = site;
      await watch.run(START);
      await watch.run(START + 60);
      warn.mockRestore();
      watch.sites["https://acme.example"] = { status: [200] };
      return watch;
    }

    const blocked = () =>
      refusedOnce({ status: [403], body: { description: "Forbidden: bot was blocked by the user" } });

    async function runAll(watch: Watch, from: number, to: number) {
      for (let at = from; at <= to; at += 60) {
        await watch.run(at);
      }
    }

    it("stays refused with its reason, however often the chat itself is found", async () => {
      const watch = await blocked();
      const recheck = START + 60 + RECHECK_SECONDS;
      await runAll(watch, START + 120, recheck);
      expect(watch.calls(CHECK)).toHaveLength(2);
      expect(await watch.health(recheck)).toEqual({
        state: "refused",
        error: BLOCKED,
        checked_at: recheck,
        moved_to: null,
      });
      await watch.run(recheck + CHECK_SECONDS);
      expect(watch.calls(CHECK)).toHaveLength(3);
      expect(watch.calls(SEND)).toHaveLength(1);
      expect(await watch.health(recheck + CHECK_SECONDS)).toMatchObject({ state: "refused", error: BLOCKED });
    });

    it("names the newer refusal of the chat check and returns to its own once that passes", async () => {
      const watch = await blocked();
      const recheck = START + 60 + RECHECK_SECONDS;
      watch.sites[CHECK] = { status: [400, 200], body: REFUSED };
      await watch.run(recheck);
      expect(await watch.health(recheck)).toMatchObject({ error: "400 Bad Request: chat not found" });
      await watch.run(recheck + RECHECK_SECONDS);
      expect(await watch.health(recheck + RECHECK_SECONDS)).toMatchObject({ state: "refused", error: BLOCKED });
    });

    it("is cleared by the next notice that arrives", async () => {
      const watch = await blocked();
      const recheck = START + 60 + RECHECK_SECONDS;
      await watch.run(recheck);
      watch.sites["https://acme.example"] = { status: [0] };
      watch.sites[SEND] = { status: [200] };
      await watch.run(recheck + 60);
      expect((await watch.run(recheck + 120)).notices).toEqual({ sent: 1, failed: 0 });
      expect(await watch.health(recheck + 120)).toMatchObject({ state: "ok", error: "" });
    });

    it("is forgotten with the chat it came from", async () => {
      const watch = await blocked();
      watch.db.exec("UPDATE tenants SET notify_chat = '-42'");
      await watch.run(START + 120);
      expect(await watch.health(START + 120)).toMatchObject({ state: "ok", error: "" });
    });

    it("does not hold a group whose new id Telegram has named", async () => {
      const watch = await refusedOnce({
        status: [400],
        body: { description: "Bad Request: upgraded", parameters: { migrate_to_chat_id: -100777 } },
      });
      expect(await watch.health(START + 60)).toMatchObject({ state: "refused" });
      const recheck = START + 60 + RECHECK_SECONDS;
      await watch.run(recheck);
      expect(watch.calls(CHECK).at(-1)).toEqual({ chat_id: "-100777" });
      expect(await watch.health(recheck)).toMatchObject({ state: "ok", error: "", moved_to: "-100777" });
    });
  });
});

describe("Telegram's answer", () => {
  const ask = (site: FakeSite) =>
    callTelegram(new FakeNet({ [CHECK]: site }).fetcher, TOKEN, "getChat", { chat_id: CHAT });

  it.each([
    [399, false],
    [400, true],
    [401, true],
    [404, true],
    [429, false],
    [499, true],
    [500, false],
  ])("with status %i is refused for good: %s", async (status, refused) => {
    expect(await ask({ status: [status] })).toEqual({ ok: false, refused, error: `${status}`, movedTo: null });
  });

  it("never carries more than a short reason", async () => {
    const answer = await ask({ status: [400], body: { description: "x".repeat(1000) } });
    expect(answer.error).toHaveLength(MAX_ERROR_LENGTH);
  });
});

describe("where the owner sees it", () => {
  async function push(watch: Watch) {
    const valid = PUSH.valid[0];
    const response = await handle(pushRequest(valid?.body ?? "", valid?.signature ?? ""), watch.db, NOW);
    return ((await response.json()) as { notices: unknown }).notices;
  }

  it("answers an accepted push with the health of the notices", async () => {
    const watch = new Watch();
    watch.sites[CHECK] = { status: [400], body: REFUSED };
    await watch.run(START);
    expect(await push(watch)).toEqual({ state: "refused", error: "400 Bad Request: chat not found" });
    watch.db.exec("UPDATE tenants SET notify_chat = NULL");
    expect(await push(watch)).toBeNull();
  });

  it("shows it to the admin and keeps it off the public page and JSON", async () => {
    const watch = new Watch();
    watch.sites[CHECK] = { status: [400], body: REFUSED };
    await watch.run(START);
    const token = await signJwt(KEY, accessClaims(NOW));
    const ask = (method: string, headers: Record<string, string> = { [ACCESS_HEADER]: token }) =>
      handle(request("/api/admin/notices", { method, headers }), watch.db, NOW, KEYS);
    const answer = await ask("GET");
    expect(answer.status).toBe(200);
    expect(await answer.json()).toEqual({
      notices: { state: "refused", error: "400 Bad Request: chat not found", checked_at: START, moved_to: null },
    });
    expect((await ask("GET", {})).status).toBe(403);
    const wrong = await ask("POST");
    expect([wrong.status, wrong.headers.get("allow")]).toEqual([405, "GET"]);
    for (const path of ["/", "/api/status"]) {
      expect(await (await handle(request(path), watch.db, NOW)).text()).not.toContain("chat not found");
    }
  });
});
