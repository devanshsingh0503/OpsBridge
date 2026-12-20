import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const SRC_ROOT = path.resolve(import.meta.dirname, "..", "src");

test("opsbridge_web exposes all required console routes", () => {
  const expectedRoutes = [
    "app/page.tsx",
    "app/login/page.tsx",
    "app/api/auth/[...path]/route.ts",
    "app/dlq/page.tsx",
    "app/evals/page.tsx",
    "app/settings/page.tsx",
    "app/traces/page.tsx",
    "app/traces/[traceId]/page.tsx",
  ];
  for (const rel of expectedRoutes) {
    assert.equal(fs.existsSync(path.join(SRC_ROOT, rel)), true, `Missing route: ${rel}`);
  }
});

test("Sidebar does not hardcode non-UUID demo trace link", () => {
  const sidebar = fs.readFileSync(path.join(SRC_ROOT, "components/Sidebar.tsx"), "utf8");
  assert.equal(sidebar.includes("trc-pg-53300"), false);
  assert.equal(sidebar.includes('href: "/traces"'), true);
});

test("api.ts wires X-CSRF-Token header on mutations", () => {
  const apiTs = fs.readFileSync(path.join(SRC_ROOT, "lib/api.ts"), "utf8");
  assert.equal(apiTs.includes("X-CSRF-Token"), true);
  assert.equal(apiTs.includes('credentials: "include"'), true);
  assert.equal(apiTs.includes('rawApiUrl === "/"'), true);
});

test("next.config.js defines BACKEND_INTERNAL_URL same-origin rewrites", () => {
  const nextConfigPath = path.resolve(SRC_ROOT, "..", "next.config.js");
  const content = fs.readFileSync(nextConfigPath, "utf8");
  assert.equal(content.includes("BACKEND_INTERNAL_URL"), true);
  assert.equal(content.includes("/api/v1/:path*"), true);
  assert.equal(content.includes("/webhooks/:path*"), true);
});

test("Neon Auth session exchange wires bearer JWT to /api/v1/auth/neon-exchange", () => {
  const exchange = fs.readFileSync(path.join(SRC_ROOT, "lib/auth/exchange.ts"), "utf8");
  assert.equal(exchange.includes("/api/v1/auth/neon-exchange"), true);
  assert.equal(exchange.includes("Authorization"), true);
});
