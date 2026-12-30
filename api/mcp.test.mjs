// The MCP server against the committed data, through a real client in both protocol generations. Run: npm test
import assert from "node:assert/strict";
import { test } from "node:test";
import { Client, StreamableHTTPClientTransport } from "@modelcontextprotocol/client";
import mcp from "./mcp.js";

for (const mode of ["legacy", { pin: "2026-07-28" }]) {
  test(`tools over ${mode.pin ?? "the 2025 protocol"}`, async () => {
    const client = new Client({ name: "test", version: "0" }, { versionNegotiation: { mode } });
    await client.connect(new StreamableHTTPClientTransport(new URL("https://example.test/mcp"), {
      fetch: (url, init) => mcp.fetch(new Request(url, init)),
    }));
    const call = async (name, args = {}) => {
      const r = await client.callTool({ name, arguments: args });
      return r.isError ? { error: r.content[0].text } : JSON.parse(r.content[0].text);
    };
    const { tools } = await client.listTools();
    assert.equal(tools.length, 6);
    assert.ok(tools.every((t) => t.annotations.readOnlyHint));

    const ids = async (query) => (await call("find_utility", { query })).matches.map((m) => m.utility_id);
    assert.ok((await ids("Meralco")).includes("meralco"));
    assert.ok((await ids("Naga City")).includes("casureco2"));
    assert.ok((await ids("0305409000")).includes("aec")); // Mabalacat, a PSGC code with a leading zero
    assert.deepEqual(await ids("Atlantis"), []);

    const rates = await call("get_rates", { utility_id: "meralco", from: "2026-09", to: "2026-10", series: ["residential"] });
    assert.deepEqual(rates.series.residential.map((r) => r.month), ["2026-09", "2026-10"]);
    assert.match((await call("get_rates", { utility_id: "nope" })).error, /find_utility/);

    const top = await call("compare_rates", { limit: 3 });
    assert.ok(top.utilities.length === 3 && top.utilities[0].php_per_kwh >= top.utilities[1].php_per_kwh);
    assert.match((await call("compare_rates", { region: "Bicol" })).error, /Region 5/);

    const checks = await call("get_source_checks", { utility_id: "celcor", status: "mismatch" });
    assert.ok(checks.total > 0 && checks.checks.every((c) => c.status === "mismatch" && c.utility_document));
    assert.match((await call("get_source_checks", { utility_id: "beneco" })).note, /not read yet/);
    assert.ok((await call("get_interruptions", { utility_id: "beneco" })).quarters.length > 0);
    assert.equal((await call("get_interruptions", { utility_id: "meralco" })).quarters.length, 0);
    assert.equal((await call("about_the_data")).utilities, 141);
    await client.close();
  });
}

test("any web page may call it", async () => {
  const r = await mcp.fetch(new Request("https://example.test/mcp", { method: "OPTIONS" }));
  assert.equal(r.status, 204);
  assert.equal(r.headers.get("access-control-allow-origin"), "*");
});
