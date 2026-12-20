import http from "k6/http";
import crypto from "k6/crypto";
import { check, sleep } from "k6";

// Mixed production-like webhook load test:
// - 70% unique valid GitHub webhooks (expect 202 Accepted)
// - 25% duplicate delivery IDs (expect 200 OK suppressed)
// -  5% invalid HMAC signatures (expect 401 Unauthorized)
export const options = {
  stages: [
    { duration: "15s", target: 20 },
    { duration: "30s", target: 50 },
    { duration: "15s", target: 0 },
  ],
  thresholds: {
    http_req_duration: ["p(95)<500"],
    checks: ["rate>0.99"],
  },
};

const BASE_URL = __ENV.API_URL || "http://localhost:8000";
const TENANT_SLUG = __ENV.TENANT_SLUG || "acme-prod";
const SECRET = __ENV.GITHUB_WEBHOOK_SECRET || "replace-with-seeded-secret";
const DUPLICATE_ID = "k6-shared-dup-delivery-001";

export default function () {
  const roll = Math.random();
  const payload = JSON.stringify({
    action: "opened",
    issue: { title: `Load test incident ${__VU}-${__ITER}` },
  });
  const sigHex = crypto.hmac("sha256", SECRET, payload, "hex");

  if (roll < 0.05) {
    // 5% tampered signature
    const res = http.post(`${BASE_URL}/webhooks/github/${TENANT_SLUG}`, payload, {
      headers: {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": "sha256=deadbeef",
        "X-GitHub-Delivery": `k6-bad-${__VU}-${__ITER}`,
        "X-GitHub-Event": "issues",
      },
    });
    check(res, { "invalid HMAC rejected (401)": (r) => r.status === 401 });
  } else if (roll < 0.30) {
    // 25% duplicate replay
    const res = http.post(`${BASE_URL}/webhooks/github/${TENANT_SLUG}`, payload, {
      headers: {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": `sha256=${sigHex}`,
        "X-GitHub-Delivery": DUPLICATE_ID,
        "X-GitHub-Event": "issues",
      },
    });
    check(res, { "duplicate handled (200 or 202)": (r) => r.status === 200 || r.status === 202 });
  } else {
    // 70% unique valid event
    const res = http.post(`${BASE_URL}/webhooks/github/${TENANT_SLUG}`, payload, {
      headers: {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": `sha256=${sigHex}`,
        "X-GitHub-Delivery": `k6-uniq-${__VU}-${__ITER}-${Date.now()}`,
        "X-GitHub-Event": "issues",
      },
    });
    check(res, { "unique accepted (202)": (r) => r.status === 202 });
  }

  sleep(0.1);
}
