// MCP server over the published data: https://ph-energy-data.vercel.app/mcp (vercel.json rewrites /mcp here).
// Read-only, no key, no state. It reads the same static files the site and the JSON API serve (built by pipeline/publish.py),
// so it can't disagree with them. Serves the 2026-07-28 protocol and, from the same address, 2025-era clients.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { createMcpHandler, McpServer } from "@modelcontextprotocol/server";
import * as z from "zod";

const SITE = join(process.cwd(), "site");
const URL_BASE = "https://ph-energy-data.vercel.app";
const CLASSES = ["residential", "commercial", "industrial"];
const cache = new Map();

function data(path) {
  if (!cache.has(path)) cache.set(path, readFileSync(join(SITE, path), "utf8"));
  return cache.get(path);
}
const json = (path) => {
  const key = `json:${path}`;
  if (!cache.has(key)) cache.set(key, JSON.parse(data(path)));
  return cache.get(key);
};

/** Franchise areas: the CSV has quoted fields (qualifiers contain commas). */
function areas() {
  if (!cache.has("areas")) {
    const rows = data("data/utility_areas.csv").trim().split(/\r?\n/).map((line) =>
      [...line.matchAll(/(?:^|,)(?:"((?:[^"]|"")*)"|([^,]*))/g)].map((m) => m[1]?.replaceAll('""', '"') ?? m[2]));
    const [head, ...body] = rows;
    cache.set("areas", body.map((r) => Object.fromEntries(head.map((h, i) => [h, r[i]]))));
  }
  return cache.get("areas");
}

const plain = (s) => s.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\b(city|municipality) of\b|\bcity\b/g, "").replace(/[^a-z0-9]+/g, " ").trim();
const utilities = () => json("api/utilities.json").utilities;
const utility = (id) => utilities().find((u) => u.utility_id === id);
const SOURCE = "Department of Energy (DOE) electricity rates per distribution utility, as compiled by DOE; via PH electricity rates (prototype)";

const ok = (value) => ({ content: [{ type: "text", text: JSON.stringify({ ...value, source: SOURCE }) }] });
const fail = (text) => ({ content: [{ type: "text", text }], isError: true });
const unknown = (id) => fail(`No utility with id "${id}". Use find_utility to look one up by name or place.`);

const month = z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/).describe("YYYY-MM");
const utilityId = z.string().describe('utility_id from find_utility, e.g. "meralco"');
const annotations = { readOnlyHint: true, openWorldHint: false };

function createServer() {
  const server = new McpServer({ name: "ph-energy-data", version: "0.1.0" }, {
    instructions:
      "Philippine electricity rates per distribution utility, from the Department of Energy's monthly sheet. Start with find_utility to turn " +
      "a name, city or PSGC code into a utility_id. Rates are PHP/kWh. A missing month means DOE has no figure, not zero. DOE does not state " +
      "how it derives residential rates; get_source_checks shows where they differ from a utility's own documents.",
  });

  server.registerTool("find_utility", {
    title: "Find a utility",
    description: "Find distribution utilities by name or acronym, by the city, municipality or province they serve, or by 10-digit PSGC code. " +
      "Returns each one's utility_id, type, region and latest rates.",
    inputSchema: z.object({ query: z.string().min(2).describe('Name, acronym, place or PSGC code, e.g. "Meralco", "Naga", "0305409000"') }),
    annotations,
  }, async ({ query }) => {
    const code = /^\d{9,10}$/.test(query.trim()) ? query.trim().padStart(10, "0") : null;
    const q = plain(query);
    if (!code && !q) return fail("Give a name, a place or a PSGC code.");
    const hits = new Map();
    const add = (id, why) => hits.set(id, [...(hits.get(id) ?? []), why]);
    for (const u of utilities()) {
      if (code ? [u.psgc_region_code, ...`${u.psgc_province_codes};${u.psgc_independent_city_codes}`.split(";")].includes(code)
        : plain(`${u.doe_name} ${u.name} ${u.utility_id}`).includes(q)) add(u.utility_id, code ? "serves this area" : "name");
      else if (!code && u.psgc_provinces.split(";").some((p) => plain(p) === q)) add(u.utility_id, "serves this province");
    }
    for (const a of areas()) {
      if (code ? a.psgc_code === code : plain(a.psgc_name) === q || plain(a.area_as_listed) === q) {
        add(a.utility_id, `serves ${a.psgc_name} (PSGC ${a.psgc_code})${a.qualifier ? `: ${a.qualifier}` : ""}`);
      }
    }
    if (!hits.size) return ok({ matches: [], note: "Nothing matched. Try the acronym, or the city or municipality alone." });
    const matches = [...hits].slice(0, 25).map(([id, why]) => {
      const u = utility(id);
      return { utility_id: id, name: u.name || u.doe_name, doe_name: u.doe_name, type: u.du_type === "PIOU" ? "private" : "electric cooperative",
        grid: u.grid, region: u.region, provinces: u.psgc_provinces, matched_on: why.slice(0, 5), latest_php_per_kwh: u.latest };
    });
    return ok({ total: hits.size, matches, page: URL_BASE });
  });

  server.registerTool("get_rates", {
    title: "Get a utility's monthly rates",
    description: "Monthly rates in PHP/kWh for one utility: residential, commercial, industrial and the generation charge, since January 2018.",
    inputSchema: z.object({
      utility_id: utilityId, from: month.optional(), to: month.optional(),
      series: z.array(z.enum([...CLASSES, "generation"])).optional().describe("Which series to return; all four if left out"),
    }),
    annotations,
  }, async ({ utility_id, from = "0000", to = "9999", series }) => {
    if (!utility(utility_id)) return unknown(utility_id);
    const r = json(`api/rates/${utility_id}.json`);
    const out = Object.fromEntries((series ?? [...CLASSES, "generation"]).map((s) =>
      [s, r.series[s].filter(([m]) => m >= from && m <= to).map(([m, v]) => ({ month: m, php_per_kwh: v }))]));
    return ok({ utility_id, name: utility(utility_id).name, unit: r.unit, series: out,
      left_out_as_implausible: r.flagged_by_qa.filter((f) => f.month >= from && f.month <= to),
      page: `${URL_BASE}/#du=${utility_id}` });
  });

  server.registerTool("compare_rates", {
    title: "Compare utilities in a month",
    description: "Rank utilities by rate for one month and customer class, optionally within a region or grid, with the national median.",
    inputSchema: z.object({
      customer_class: z.enum(CLASSES).default("residential"),
      month: month.optional().describe("YYYY-MM; the latest month DOE has started filling if left out"),
      region: z.string().optional().describe('As DOE prints it, e.g. "Region 5", "NCR", "BARMM"'),
      grid: z.enum(["ONGRID", "OFFGRID"]).optional(),
      order: z.enum(["highest", "lowest"]).default("highest"),
      limit: z.number().int().min(1).max(141).default(20),
    }),
    annotations,
  }, async ({ customer_class, month: m, region, grid, order, limit }) => {
    const panel = json("api/panel.json");
    m ??= json("api/stats.json").latest_month;
    const i = panel.months.indexOf(m);
    if (i < 0) return fail(`No data for ${m}. Months run from ${panel.months[0]} to ${panel.months.at(-1)}.`);
    const regions = [...new Set(utilities().map((u) => u.region))].sort();
    if (region && !regions.includes(region)) return fail(`No region "${region}". DOE prints: ${regions.join(", ")}.`);
    const pool = utilities().filter((u) => (!region || u.region === region) && (!grid || u.grid === grid));
    const rows = pool.map((u) => ({ utility_id: u.utility_id, name: u.name || u.doe_name, region: u.region, grid: u.grid,
      php_per_kwh: panel.series[customer_class][u.utility_id][i] })).filter((r) => r.php_per_kwh != null)
      .sort((a, b) => (order === "highest" ? b.php_per_kwh - a.php_per_kwh : a.php_per_kwh - b.php_per_kwh));
    return ok({ month: m, customer_class, unit: "PHP/kWh", national_median: json("api/medians.json").national[customer_class][m] ?? null,
      with_a_figure: rows.length, without_a_figure: pool.length - rows.length, utilities: rows.slice(0, limit),
      note: "The median counts each utility once, whatever its number of customers." });
  });

  server.registerTool("get_source_checks", {
    title: "Check DOE's figures against the utility's own documents",
    description: "DOE's figure next to the one in the utility's own published document, with links to both. Covers the utilities whose documents " +
      "are read automatically.",
    inputSchema: z.object({
      utility_id: utilityId.optional(), status: z.enum(["match", "mismatch", "doe_missing"]).optional().describe("doe_missing: the utility published a figure DOE's sheet lacks"),
      from: month.optional(), to: month.optional(), limit: z.number().int().min(1).max(200).default(50),
    }),
    annotations,
  }, async ({ utility_id, status, from = "0000", to = "9999", limit }) => {
    if (utility_id && !utility(utility_id)) return unknown(utility_id);
    const { checks, sources } = json("api/checks.json");
    const covered = sources.map((s) => s.utility_id);
    if (utility_id && !checks.some((c) => c.utility_id === utility_id)) {
      return ok({ checks: [], note: `${utility_id}'s own documents are not read yet. Covered: ${covered.join(", ")}.` });
    }
    const rows = checks.filter((c) => (!utility_id || c.utility_id === utility_id) && (!status || c.status.startsWith(status)) && c.month >= from && c.month <= to)
      .sort((a, b) => b.month.localeCompare(a.month));
    return ok({ total: rows.length, checks: rows.slice(0, limit).map((c) => ({ utility_id: c.utility_id, month: c.month, measure: c.measure,
      status: c.status, check_type: c.check_type, doe_value: c.doe_value, utility_value: c.source_value, method: c.method, explanation: c.explain,
      utility_document: c.source_url, doe_cell: c.doe_cell_url })),
      note: "check_type: same = the same figure; change = the month-on-month change; floor = DOE's all-in rate can't be below this. " +
        "A mismatch is a question for DOE, not an error found.", page: `${URL_BASE}/checks.html` });
  });

  server.registerTool("get_interruptions", {
    title: "Get a cooperative's power interruptions",
    description: "How often (SAIFI) and how long (SAIDI, minutes) customers of an electric cooperative lost power, by quarter, from the National " +
      "Electrification Administration. Private utilities are not covered.",
    inputSchema: z.object({ utility_id: utilityId }),
    annotations,
  }, async ({ utility_id }) => {
    if (!utility(utility_id)) return unknown(utility_id);
    const r = json("api/reliability.json");
    if (!r.utilities[utility_id]) return ok({ utility_id, quarters: [], note: r.covers });
    return ok({ utility_id, quarters: r.utilities[utility_id], medians: r.medians, basis: r.basis, yearly_standards: r.standards,
      looks_wrong: r.issues[utility_id] ?? [], interruption_source: r.source });
  });

  server.registerTool("about_the_data", {
    title: "About the data",
    description: "When the data was last built, what it covers, how much DOE marks as no data, and its license and download links.",
    inputSchema: z.object({}),
    annotations,
  }, async () => ok({ ...json("api/stats.json"), license: "Compiled data ODC-BY 1.0; source data under its publishers' terms",
    downloads: `${URL_BASE}/data.html`, methodology: `${URL_BASE}/methodology.html`, openapi: `${URL_BASE}/openapi.json` }));

  return server;
}

// Read at start-up, so a deployment without its data files fails at once instead of on someone's first question.
areas();
for (const u of utilities()) json(`api/rates/${u.utility_id}.json`);
for (const f of ["stats", "panel", "medians", "checks", "reliability"]) json(`api/${f}.json`);

const handler = createMcpHandler(createServer);
// Public, read-only data with no cookies or keys: any web page may call it.
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST, OPTIONS", "Access-Control-Allow-Headers": "*" };

export default {
  async fetch(request) {
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    const response = await handler.fetch(request);
    const headers = new Headers(response.headers);
    for (const [k, v] of Object.entries(CORS)) headers.set(k, v);
    return new Response(response.body, { status: response.status, headers });
  },
};
