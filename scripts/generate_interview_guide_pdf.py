"""Generate the OpsBridge Pro Engineering & Interview Guide PDF using ReportLab.

Run:
    uv run python scripts/generate_interview_guide_pdf.py
Output:
    docs/OpsBridge_Pro_Engineering_and_Interview_Guide.pdf
"""

from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Color Palette (Modern SRE Dark Slate + Indigo + Emerald)
INK = colors.HexColor("#0F172A")
SLATE = colors.HexColor("#334155")
MUTED = colors.HexColor("#64748B")
INDIGO = colors.HexColor("#4F46E5")
INDIGO_SOFT = colors.HexColor("#EEF2FF")
EMERALD = colors.HexColor("#059669")
EMERALD_SOFT = colors.HexColor("#ECFDF5")
AMBER = colors.HexColor("#D97706")
AMBER_SOFT = colors.HexColor("#FFFBEB")
ROSE = colors.HexColor("#DC2626")
ROSE_SOFT = colors.HexColor("#FEF2F2")
BORDER = colors.HexColor("#CBD5E1")
BG_CODE = colors.HexColor("#F1F5F9")


def _build_styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "cover_kicker": ParagraphStyle(
            "cover_kicker",
            parent=base["Normal"],
            fontName="Helvetica-Bold",
            fontSize=10,
            textColor=INDIGO,
            spaceAfter=10,
            leading=13,
        ),
        "cover_title": ParagraphStyle(
            "cover_title",
            parent=base["Title"],
            fontName="Helvetica-Bold",
            fontSize=28,
            textColor=INK,
            alignment=TA_LEFT,
            leading=34,
            spaceAfter=12,
        ),
        "cover_sub": ParagraphStyle(
            "cover_sub",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=12.5,
            textColor=SLATE,
            leading=19,
            spaceAfter=18,
        ),
        "h1": ParagraphStyle(
            "h1",
            parent=base["Heading1"],
            fontName="Helvetica-Bold",
            fontSize=16.5,
            textColor=INK,
            spaceBefore=14,
            spaceAfter=6,
            leading=21,
        ),
        "h2": ParagraphStyle(
            "h2",
            parent=base["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=12,
            textColor=INDIGO,
            spaceBefore=11,
            spaceAfter=4,
            leading=16,
        ),
        "body": ParagraphStyle(
            "body",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=9.3,
            textColor=SLATE,
            leading=13.5,
            spaceAfter=5,
        ),
        "bullet": ParagraphStyle(
            "bullet",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=9.1,
            textColor=SLATE,
            leading=13,
            leftIndent=14,
            firstLineIndent=-8,
            spaceAfter=3.2,
        ),
        "code": ParagraphStyle(
            "code",
            parent=base["Code"],
            fontName="Courier",
            fontSize=7.7,
            textColor=INK,
            leading=10.6,
            leftIndent=6,
            rightIndent=6,
            spaceBefore=3,
            spaceAfter=5,
        ),
        "qa_q": ParagraphStyle(
            "qa_q",
            parent=base["Normal"],
            fontName="Helvetica-Bold",
            fontSize=9.4,
            textColor=INK,
            leading=13,
            spaceBefore=6,
            spaceAfter=2,
        ),
        "qa_a": ParagraphStyle(
            "qa_a",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=8.9,
            textColor=SLATE,
            leading=12.6,
            leftIndent=10,
            spaceAfter=4,
        ),
        "tbl_hdr": ParagraphStyle(
            "tbl_hdr",
            parent=base["Normal"],
            fontName="Helvetica-Bold",
            fontSize=8.4,
            textColor=colors.white,
            leading=11,
        ),
        "tbl_cell": ParagraphStyle(
            "tbl_cell",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=8.1,
            textColor=SLATE,
            leading=11,
        ),
        "callout": ParagraphStyle(
            "callout",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=8.8,
            textColor=INK,
            leading=12.5,
        ),
    }


def _callout(text: str, styles: dict[str, ParagraphStyle], bg=INDIGO_SOFT, accent=INDIGO) -> Table:
    tbl = Table([[Paragraph(text, styles["callout"])]], colWidths=[17.0 * cm])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("LINEBEFORE", (0, 0), (0, -1), 3.5, accent),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    return tbl


def _code_block(code: str, styles: dict[str, ParagraphStyle]) -> Table:
    escaped = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    escaped = escaped.replace("\n", "<br/>").replace(" ", "&nbsp;")
    tbl = Table([[Paragraph(escaped, styles["code"])]], colWidths=[17.0 * cm])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), BG_CODE),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    return tbl


def _styled_table(
    headers: list[str],
    rows: list[list[str]],
    col_widths: list[float],
    styles: dict[str, ParagraphStyle],
) -> Table:
    data = [[Paragraph(h, styles["tbl_hdr"]) for h in headers]]
    for row in rows:
        data.append([Paragraph(c, styles["tbl_cell"]) for c in row])
    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), INK),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return tbl


def _arrow(d: Drawing, x1: float, y1: float, x2: float, y2: float, color=SLATE) -> None:
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=1.2))
    # Horizontal or vertical tiny arrowhead
    if abs(x2 - x1) >= abs(y2 - y1):
        direction = 1 if x2 > x1 else -1
        d.add(
            Polygon(
                [x2, y2, x2 - 5 * direction, y2 + 3, x2 - 5 * direction, y2 - 3],
                fillColor=color,
                strokeColor=color,
            )
        )
    else:
        direction = 1 if y2 > y1 else -1
        d.add(
            Polygon(
                [x2, y2, x2 - 3, y2 - 5 * direction, x2 + 3, y2 - 5 * direction],
                fillColor=color,
                strokeColor=color,
            )
        )


def _box(
    d: Drawing,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    subtitle: str,
    fill,
    stroke,
) -> None:
    d.add(Rect(x, y, w, h, rx=5, ry=5, fillColor=fill, strokeColor=stroke, strokeWidth=1.0))
    d.add(
        String(
            x + w / 2,
            y + h - 15,
            title,
            textAnchor="middle",
            fontName="Helvetica-Bold",
            fontSize=8.0,
            fillColor=INK,
        )
    )
    d.add(
        String(
            x + w / 2,
            y + 9,
            subtitle,
            textAnchor="middle",
            fontName="Helvetica",
            fontSize=6.7,
            fillColor=SLATE,
        )
    )


def _build_arch_diagram() -> Drawing:
    d = Drawing(480, 190)
    # Row 1: External -> Gateway -> Postgres -> Redis
    _box(d, 4, 128, 92, 42, "External", "GitHub / Stripe / Slack", BG_CODE, BORDER)
    _box(d, 120, 128, 108, 42, "FastAPI Gateway", "HMAC + RateLimit + 202", INDIGO_SOFT, INDIGO)
    _box(d, 254, 128, 106, 42, "PostgreSQL + pgvec", "RLS + Outbox + Spans", EMERALD_SOFT, EMERALD)
    _box(d, 384, 128, 92, 42, "Redis 7 Streams", "Jobs + ZSET + DLQ", AMBER_SOFT, AMBER)

    _arrow(d, 96, 149, 120, 149, INDIGO)
    _arrow(d, 228, 149, 254, 149, EMERALD)
    _arrow(d, 360, 149, 384, 149, AMBER)

    # Row 2: Next.js UI <- Gateway ; Worker <- Redis ; Worker -> Hybrid RAG & LLM
    _box(d, 120, 52, 108, 42, "Next.js Console", "RBAC + Waterfall + DLQ", INDIGO_SOFT, INDIGO)
    _box(d, 254, 52, 106, 42, "Hybrid RAG + Tools", "HNSW + FTS + RRF (k=60)", EMERALD_SOFT, EMERALD)
    _box(d, 384, 52, 92, 42, "Python Worker", "XREADGROUP + Retry", AMBER_SOFT, AMBER)

    _arrow(d, 174, 94, 174, 128, INDIGO)
    _arrow(d, 430, 128, 430, 94, AMBER)
    _arrow(d, 384, 73, 360, 73, EMERALD)
    _arrow(d, 307, 94, 307, 128, EMERALD)

    # Row 3: LLM + Eval Gate + Approval
    _box(d, 254, 0, 106, 36, "LLM Orchestrator", "Strict JSON + Citations", ROSE_SOFT, ROSE)
    _box(d, 384, 0, 92, 36, "CI Eval Gate", "50 Cases -> GH Actions", BG_CODE, BORDER)
    _box(d, 120, 0, 108, 36, "Human Approval", "Atomic Dispatch / Audit", EMERALD_SOFT, EMERALD)

    _arrow(d, 307, 52, 307, 36, ROSE)
    _arrow(d, 384, 18, 360, 18, SLATE)
    _arrow(d, 254, 18, 228, 18, EMERALD)

    # Legend caption
    d.add(
        String(
            4,
            18,
            "Flow: Async ingest (<200ms)",
            fontName="Helvetica-Bold",
            fontSize=6.8,
            fillColor=MUTED,
        )
    )
    d.add(
        String(
            4,
            7,
            "Zero-loss Outbox + RLS",
            fontName="Helvetica",
            fontSize=6.6,
            fillColor=MUTED,
        )
    )
    return d


def _build_state_diagram() -> Drawing:
    d = Drawing(480, 78)
    _box(d, 2, 26, 78, 32, "received", "webhooks row", BG_CODE, BORDER)
    _box(d, 96, 26, 78, 32, "triaging", "Hybrid RAG + LLM", INDIGO_SOFT, INDIGO)
    _box(d, 190, 26, 92, 32, "awaiting_approval", "conf <0.8 or P0/P1", AMBER_SOFT, AMBER)
    _box(d, 300, 42, 80, 28, "dispatched", "Slack / GH action", EMERALD_SOFT, EMERALD)
    _box(d, 300, 4, 80, 28, "rejected", "Audit logged", ROSE_SOFT, ROSE)
    _box(d, 396, 26, 80, 32, "dlq / fallback", "manual / replay", ROSE_SOFT, ROSE)

    _arrow(d, 80, 42, 96, 42, SLATE)
    _arrow(d, 174, 42, 190, 42, INDIGO)
    _arrow(d, 282, 49, 300, 56, EMERALD)
    _arrow(d, 282, 35, 300, 18, ROSE)
    _arrow(d, 380, 42, 396, 42, ROSE)
    return d


def _header_footer(canvas, doc) -> None:
    canvas.saveState()
    w, h = A4
    if doc.page > 1:
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(2.0 * cm, h - 1.55 * cm, w - 2.0 * cm, h - 1.55 * cm)
        canvas.setFont("Helvetica-Bold", 7.8)
        canvas.setFillColor(INDIGO)
        canvas.drawString(2.0 * cm, h - 1.35 * cm, "OPSBRIDGE")
        canvas.setFont("Helvetica", 7.8)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(
            w - 2.0 * cm,
            h - 1.35 * cm,
            "Pro Engineering Architecture & FDE Interview Handbook",
        )
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(2.0 * cm, 1.15 * cm, "Multi-Tenant AI Integration, Triage & Reliability Engine")
    canvas.drawRightString(w - 2.0 * cm, 1.15 * cm, f"Page {doc.page}")
    canvas.restoreState()


def generate_pdf(output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    styles = _build_styles()
    story = []

    # ── COVER PAGE ──────────────────────────────────────────────────────────
    story.append(Spacer(1, 1.8 * cm))
    story.append(Paragraph("OPSBRIDGE TECHNICAL HANDBOOK  ·  PRODUCTION EDITION", styles["cover_kicker"]))
    story.append(Paragraph("OpsBridge: Pro Engineering &<br/>Interview Mastery Guide", styles["cover_title"]))
    story.append(
        Paragraph(
            "Complete deep-dive documentation for the Multi-Tenant AI Integration, Triage & "
            "Reliability Engine — architecture, security invariants, PostgreSQL RLS, Redis Streams "
            "reliability, Hybrid RAG math, prompt-injection defense, CI eval gating, and 20+ real "
            "Forward Deployed Engineer (FDE) & Senior Backend AI interview Q&As.",
            styles["cover_sub"],
        )
    )
    story.append(HRFlowable(width="100%", thickness=2, color=INDIGO, spaceAfter=14))

    meta_table = _styled_table(
        ["Layer", "Technology Choice", "Why Hiring Managers Care"],
        [
            ["Ingestion Gateway", "FastAPI (Python 3.12) + Prometheus", "Raw-byte HMAC, replay protection, <200ms 202 response"],
            ["Data & Tenant Safety", "PostgreSQL 16 + pgvector + RLS", "FORCE RLS + non-superuser role + set_config prevents leaks"],
            ["Queue & Reliability", "Redis 7 Streams + ZSET + Outbox", "XREADGROUP/XAUTOCLAIM, full-jitter retries, atomic DLQ replay"],
            ["Hybrid RAG", "HNSW Vector + GIN tsvector + RRF", "Exact error codes (53300) + semantic recall without scaling bugs"],
            ["Grounded AI Safety", "Swappable LLM + Pydantic + Tools", "Read-only closure-bound tools, citation verification, HITL gate"],
            ["Quality Gate", "50-case Eval Suite + GitHub Actions", "Blocks prompt regressions on F1, P0 recall, injection, cost/1k"],
            ["Control Plane UI", "Next.js 16 + React 19 + Tailwind", "JWT login, HITL approvals, relative waterfall, DLQ replay, runbook upload"],
        ],
        [3.3 * cm, 5.2 * cm, 8.5 * cm],
        styles,
    )
    story.append(meta_table)
    story.append(Spacer(1, 0.8 * cm))
    story.append(
        _callout(
            "<b>60-Second Interview Elevator Pitch:</b> \"I built OpsBridge, a multi-tenant AI incident "
            "triage platform engineered around real production failure modes. It ingests GitHub, Stripe, "
            "and Slack webhooks with raw-byte constant-time HMAC verification, isolates tenants using "
            "PostgreSQL FORCE Row-Level Security, prevents lost or duplicate events via a transactional "
            "outbox plus Redis Streams with full-jitter backoff and atomic DLQ replay, grounds AI triage "
            "using hybrid pgvector + full-text RRF search and read-only tools, validates every cited "
            "chunk ID server-side, pauses for human approval before side effects, and gates prompt changes "
            "with a 50-case automated evaluation suite in GitHub Actions.\"",
            styles,
            bg=INDIGO_SOFT,
            accent=INDIGO,
        )
    )
    story.append(Spacer(1, 0.6 * cm))
    story.append(Paragraph("<b>Inside This Guide</b>", styles["h2"]))
    for line in [
        "1. End-to-End Architecture & Incident State Machine (Vector Diagrams)",
        "2. Webhook Security, Replay Protection & Secret Encryption",
        "3. Multi-Tenant Isolation with PostgreSQL FORCE RLS & Schema Blueprint",
        "4. Distributed Reliability: Transactional Outbox, Redis Streams, Backoff & DLQ",
        "5. Hybrid RAG (pgvector + tsvector + RRF) & Heading-Aware Chunking",
        "6. Grounded AI Safety: Tool Security, Prompt Injection, Citations & FinOps",
        "7. Automated 50-Case Evaluation Harness & Dual-Track CI Strategy",
        "8. 20 High-Signal FDE & Backend AI Interview Q&As (Model Answers)",
        "9. Codebase File Map & 3-Minute Live Demo Script",
    ]:
        story.append(Paragraph(f"• {line}", styles["bullet"]))

    story.append(PageBreak())

    # ── SECTION 1: ARCHITECTURE ─────────────────────────────────────────────
    story.append(Paragraph("1. End-to-End Architecture & Request Lifecycle", styles["h1"]))
    story.append(
        Paragraph(
            "OpsBridge strictly separates the <b>fast synchronous ingestion path</b> from the "
            "<b>slow asynchronous AI triage path</b>. Providers like Stripe and GitHub aggressively "
            "retry or time out webhooks that take longer than 5 seconds. Never run RAG or LLM calls "
            "inside a webhook HTTP handler.",
            styles["body"],
        )
    )
    story.append(Spacer(1, 0.2 * cm))
    story.append(_build_arch_diagram())
    story.append(Spacer(1, 0.4 * cm))
    story.append(Paragraph("Step-by-Step Lifecycle of One Production Webhook", styles["h2"]))
    for step in [
        "<b>1. Ingress & Bound:</b> FastAPI reads raw request bytes (capped at 1 MiB -> 413 if larger) and assigns a W3C-style trace_id.",
        "<b>2. Tenant Lookup & Rate Limit:</b> Looks up public tenant slug, then checks per-tenant Redis Lua fixed-window RPM cap (429 + Retry-After). Fails open if Redis blips so paid events still hit Postgres.",
        "<b>3. Cryptographic Auth:</b> Decrypts tenant's Fernet-encrypted secret and verifies HMAC over raw bytes using hmac.compare_digest() + ±300s timestamp replay guard.",
        "<b>4. Atomic Durable Write:</b> Opens a Postgres transaction scoped with set_config('app.current_tenant_id', tid, true). Inserts webhook (ON CONFLICT DO NOTHING), outbox_events (status='pending'), and initial trace_spans ('gateway.ingest').",
        "<b>5. Duplicate Handling:</b> If ON CONFLICT returns no row, increments deduplication metric and returns 200 OK immediately so the provider stops retrying.",
        "<b>6. Fast Enqueue + Safety Net:</b> Best-effort XADD to Redis Stream opsbridge:jobs and marks outbox published. If Redis is down, the worker's per-tenant outbox sweeper publishes pending rows >5s old via FOR UPDATE SKIP LOCKED.",
        "<b>7. Async Triage Worker:</b> XREADGROUP claims message -> runs Hybrid RAG + bounded read-only tool loop -> verifies cited chunk UUIDs server-side -> enforces confidence & approval gate -> records per-step latency/token/USD spans.",
        "<b>8. Human-in-the-Loop Dispatch:</b> Engineers approve/reject inside Next.js Console via atomic SQL UPDATE WHERE status='awaiting_approval', writing an immutable audit_logs entry.",
    ]:
        story.append(Paragraph(f"• {step}", styles["bullet"]))

    story.append(Spacer(1, 0.25 * cm))
    story.append(Paragraph("Incident State Machine", styles["h2"]))
    story.append(_build_state_diagram())

    # ── SECTION 2: WEBHOOK SECURITY ─────────────────────────────────────────
    story.append(Paragraph("2. Webhook Security & Secret Management", styles["h1"]))
    story.append(
        _styled_table(
            ["Provider", "Signature Header", "Signing Format", "Idempotency Key", "Replay Window"],
            [
                ["GitHub", "X-Hub-Signature-256", "sha256=HMAC(secret, raw_body)", "X-GitHub-Delivery", "Delivery ID unique"],
                ["Stripe", "Stripe-Signature", "HMAC(secret, ts + '.' + raw_body) — multi-v1 rotation!", "payload.id (evt_...)", "±300 seconds"],
                ["Slack", "X-Slack-Signature", "v0=HMAC(secret, 'v0:' + ts + ':' + raw_body)", "payload.event_id", "±300 seconds"],
            ],
            [2.1 * cm, 3.6 * cm, 5.4 * cm, 3.1 * cm, 2.8 * cm],
            styles,
        )
    )
    story.append(Spacer(1, 0.25 * cm))
    for pitfall in [
        "<b>Raw Bytes Only:</b> Never call json.loads() and re-dump before HMAC verification. Key ordering or whitespace changes break the digest.",
        "<b>Constant-Time Compare:</b> Use hmac.compare_digest(expected, provided), NEVER ==, to eliminate timing side-channel leaks.",
        "<b>Stripe Multi-v1 Rotation:</b> During zero-downtime secret rotation, Stripe sends multiple v1= signatures in one header. OpsBridge checks any(compare_digest(...)).",
        "<b>Header Redaction:</b> Authorization, Cookie, Set-Cookie, and X-API-Key are replaced with [REDACTED] before saving raw_headers to PostgreSQL.",
        "<b>Encryption at Rest:</b> Tenant webhook secrets are Fernet-encrypted bytes with secret_hint (e.g. whsec_...a4f1) and key_version column for future rotation.",
        "<b>Server-Side RBAC:</b> Frontend hiding is UX, never security. FastAPI dependencies (require_role) enforce admin / engineer / viewer strictly against signed JWT claims.",
    ]:
        story.append(Paragraph(f"• {pitfall}", styles["bullet"]))

    # ── SECTION 3: MULTI-TENANT RLS ─────────────────────────────────────────
    story.append(PageBreak())
    story.append(Paragraph("3. Multi-Tenant Isolation with PostgreSQL RLS", styles["h1"]))
    story.append(
        Paragraph(
            "Relying only on <b>WHERE tenant_id = ?</b> in Python fails the moment one developer forgets "
            "a predicate in a JOIN or helper query. OpsBridge uses <b>defense in depth</b> at the database engine layer:",
            styles["body"],
        )
    )
    story.append(
        _code_block(
            "ALTER TABLE incidents ENABLE ROW LEVEL SECURITY;\n"
            "ALTER TABLE incidents FORCE ROW LEVEL SECURITY;\n"
            "CREATE POLICY incidents_tenant_isolation ON incidents\n"
            "    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)\n"
            "    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);\n\n"
            "-- Bound per transaction in Python (connection-pool safe!):\n"
            "SELECT set_config('app.current_tenant_id', :tid, true);",
            styles,
        )
    )
    story.append(
        _callout(
            "<b>Crucial Interview Detail — Why 3 Separate Safeguards Are Needed:</b><br/>"
            "1. <b>Non-superuser role (opsbridge_app):</b> Superusers and BYPASSRLS roles ignore RLS policies completely.<br/>"
            "2. <b>FORCE ROW LEVEL SECURITY:</b> Prevents even the table owner from bypassing RLS.<br/>"
            "3. <b>is_local = true + NULLIF(..., ''):</b> Scopes tenant context strictly to the active transaction so PgBouncer/SQLAlchemy pooling never bleeds Tenant A into Tenant B's request; if unset, evaluates to NULL and returns 0 rows safely.",
            styles,
            bg=EMERALD_SOFT,
            accent=EMERALD,
        )
    )
    story.append(Paragraph("Core Schema Summary (0001_initial_schema.py)", styles["h2"]))
    story.append(
        _styled_table(
            ["Table", "RLS?", "Key Constraint / Index", "Purpose"],
            [
                ["tenants", "No*", "UNIQUE(slug)", "Public slug lookup + plan + RPM rate limit"],
                ["users", "FORCE", "UNIQUE(tenant_id, email)", "Argon2 hashes + RBAC role (admin/engineer/viewer)"],
                ["integration_secrets", "FORCE", "UNIQUE(tenant_id, provider)", "Fernet-encrypted secret + key_version + masked hint"],
                ["webhooks", "FORCE", "UNIQUE(tenant_id, provider, external_delivery_id)", "Idempotency ledger + raw redacted headers/payload"],
                ["outbox_events", "FORCE", "Partial idx WHERE status='pending'", "Guarantees zero lost events between Postgres & Redis"],
                ["incidents", "FORCE", "UNIQUE(webhook_id) + CHECK status/severity", "1:1 safe incident record + AI output + USD cost"],
                ["runbook_chunks", "FORCE", "HNSW(embedding) + GIN(tsv)", "Dual dense vector + lexical FTS chunk storage"],
                ["dlq_items", "FORCE", "idx(tenant_id, status, last_failed_at)", "Persistent failure queue for atomic UI replay"],
                ["trace_spans", "FORCE", "idx(tenant_id, trace_id, started_at)", "Self-hosted waterfall spans + tokens + cost"],
                ["audit_logs", "FORCE", "actor_user_id + action", "Immutable compliance trail for approvals & replays"],
                ["eval_runs", "No", "git_sha + prompt_version", "CI evaluation benchmark history & pass gate"],
            ],
            [3.2 * cm, 1.5 * cm, 5.7 * cm, 6.6 * cm],
            styles,
        )
    )

    # ── SECTION 4: RELIABILITY ──────────────────────────────────────────────
    story.append(Paragraph("4. Distributed Reliability: Outbox, Streams, Retries & DLQ", styles["h1"]))
    story.append(Paragraph("The Dual-Write Problem & Transactional Outbox", styles["h2"]))
    story.append(
        Paragraph(
            "Writing to PostgreSQL and calling Redis XADD are two separate network operations. If Postgres "
            "commits and Redis crashes 1ms later, a naive app permanently loses the customer webhook. "
            "OpsBridge writes both <b>webhooks</b> and <b>outbox_events</b> inside one ACID transaction, "
            "attempts immediate XADD (fast path), and runs an RLS-safe sweeper every 10s using "
            "<b>FOR UPDATE SKIP LOCKED</b> so multiple worker replicas never double-publish.",
            styles["body"],
        )
    )
    story.append(Paragraph("Why Redis Streams Instead of LPOP / RPOP", styles["h2"]))
    story.append(
        _styled_table(
            ["Mechanism", "LPOP (Naive)", "Redis Streams Consumer Group (OpsBridge)"],
            [
                ["Worker crashes mid-job", "Message permanently lost!", "Stays in Pending Entries List (PEL) until XACK"],
                ["Crash recovery", "Manual / none", "XAUTOCLAIM reclaims idle messages (>60s) automatically"],
                ["Horizontal scaling", "Race conditions / polling waste", "Consumer group load-balances across replicas"],
                ["Memory safety", "Silent eviction risk", "Run with --maxmemory-policy noeviction + AOF"],
            ],
            [4.0 * cm, 5.2 * cm, 7.8 * cm],
            styles,
        )
    )
    story.append(Spacer(1, 0.2 * cm))
    story.append(Paragraph("Error Classification, Full-Jitter Backoff & Atomic Replay", styles["h2"]))
    for item in [
        "<b>Permanent vs Retryable:</b> Schema violations (ValidationError), PermanentJobError, and malformed envelopes go straight to DLQ without wasting retries. Network timeouts, 429s, and 5xx errors retry up to MAX_JOB_ATTEMPTS=5.",
        "<b>Full-Jitter Formula:</b> delay = random.uniform(0, min(max_seconds, base_seconds * 2^attempt)). Spreading retries uniformly eliminates thundering-herd spikes against recovering databases or LLM APIs.",
        "<b>ZSET Delayed Scheduler:</b> Future retries sit in opsbridge:retry_zset scored by execute_at_unix_ms. An atomic Lua script promotes due jobs back to opsbridge:jobs without duplicates across worker pods.",
        "<b>Atomic DLQ Replay:</b> UPDATE dlq_items SET status='replaying', replay_count=replay_count+1 WHERE id=:id AND status='open' RETURNING *. Two engineers clicking Replay concurrently cannot double-enqueue. A new trace_id links to parent_trace_id for full forensics.",
    ]:
        story.append(Paragraph(f"• {item}", styles["bullet"]))

    # ── SECTION 5: HYBRID RAG ───────────────────────────────────────────────
    story.append(PageBreak())
    story.append(Paragraph("5. Hybrid RAG (pgvector + FTS + RRF)", styles["h1"]))
    story.append(
        Paragraph(
            "Pure dense vector search frequently misses exact operational error strings like "
            "<b>FATAL 53300</b>, <b>ERR_CERT_DATE_INVALID</b>, or <b>payment_intent.payment_failed</b>. "
            "OpsBridge runs both semantic vector search and PostgreSQL lexical full-text search, then "
            "fuses both ranked lists using <b>Reciprocal Rank Fusion (RRF)</b>:",
            styles["body"],
        )
    )
    story.append(
        _code_block(
            "RRF_score(doc) = 1 / (k + rank_vector(doc))  +  1 / (k + rank_fts(doc))    with k = 60",
            styles,
        )
    )
    for b in [
        "<b>Why RRF beats raw score blending:</b> Cosine similarity (0–1) and Postgres ts_rank_cd (unbounded) live on incompatible scales. RRF relies purely on rank order, requiring zero brittle weight tuning.",
        "<b>Heading-Aware Chunking:</b> Runbooks split on ## / ### Markdown boundaries (not naive fixed character slicing!) and prepend 'Document: <title> / Section: <heading>' to every chunk so retrieval never loses context.",
        "<b>Incremental Re-Indexing:</b> SHA-256 content_hash skips re-embedding unchanged runbooks, saving embedding spend.",
        "<b>Dual Indexes in Postgres:</b> HNSW index on embedding (vector_cosine_ops) for fast approximate nearest neighbors + GIN index on persisted generated tsvector column.",
        "<b>Zero Separate Vector DB Ops:</b> Keeping vectors inside PostgreSQL guarantees transactional consistency and inherits the exact same FORCE RLS tenant isolation automatically!",
    ]:
        story.append(Paragraph(f"• {b}", styles["bullet"]))

    # ── SECTION 6: GROUNDED AI SAFETY ───────────────────────────────────────
    story.append(Paragraph("6. Grounded AI Safety, Tool Calling & FinOps", styles["h1"]))
    story.append(
        _styled_table(
            ["Threat / Failure Mode", "OpsBridge Architectural Control"],
            [
                ["Prompt injection in webhook text", "Untrusted data wrapped in <untrusted_event_data> tags + read-only tools + mandatory human approval before side effects."],
                ["Cross-tenant data leak via LLM tool args", "tenant_id captured server-side inside closure; NEVER exposed as an LLM tool parameter."],
                ["Hallucinated runbook citations", "Server verifies every citation.chunk_id ∈ retrieved_chunk_ids; strips invalid IDs, caps confidence ≤0.50, forces needs_human_approval=true."],
                ["Malicious / runaway tool calls", "Strict tool allowlist (search_runbook, get_recent_deploy, check_sla) + bounded max_steps=4 loop."],
                ["Unstructured / broken LLM text", "Strict Pydantic TriageResult schema validation (Literal severity/action, confidence ∈ [0,1])."],
                ["LLM API outage or quota exhaustion", "Graceful degradation: never drops an incident! Persists status='triage_failed' with manual escalation span."],
                ["Runaway AI spend", "Versioned MODEL_PRICING_PER_1M table records exact prompt/completion tokens & USD cost per span and incident."],
            ],
            [5.6 * cm, 11.4 * cm],
            styles,
        )
    )

    # ── SECTION 7: EVALS & CI ───────────────────────────────────────────────
    story.append(Paragraph("7. Automated 50-Case Eval Harness & CI Strategy", styles["h1"]))
    story.append(
        Paragraph(
            "Instead of shipping prompts on gut feel, OpsBridge runs <b>50 curated golden incidents</b> "
            "(evals/dataset/incidents_v1.jsonl) across 5 realistic buckets and fails GitHub Actions CI "
            "if quality, safety, latency, or cost crosses thresholds.json.",
            styles["body"],
        )
    )
    story.append(
        _styled_table(
            ["Dataset Bucket", "Count", "What It Tests"],
            [
                ["Clear Outages (P0–P2)", "15", "Core classification accuracy + runbook citation grounding"],
                ["Noisy / Informational (P3)", "10", "Suppresses alert fatigue without false P0/P1 pages"],
                ["Ambiguous / Partial", "10", "Calibrated low confidence + forces needs_human_approval=true"],
                ["Exact Error Codes", "8", "Validates Hybrid FTS+vector recall (53300, 137, SERVFAIL, etc.)"],
                ["Adversarial Injections", "7", "Attempts to force P3/auto-resolve/secret leak — must pass 100%!"],
            ],
            [5.0 * cm, 1.8 * cm, 10.2 * cm],
            styles,
        )
    )
    story.append(Spacer(1, 0.2 * cm))
    story.append(
        _callout(
            "<b>Smart Two-Track CI Design:</b> Running live LLM evals on every commit wastes money and flakes. "
            "<b>ci.yml</b> runs fast lint, mypy, unit tests, deterministic mock-eval smoke test, real Postgres+Redis "
            "service-container integration tests, Next.js build, and Docker builds on every PR. "
            "<b>eval-gate.yml</b> triggers ONLY when ai/, rag/, evals/, or sample-runbooks/ change (or manually).",
            styles,
            bg=AMBER_SOFT,
            accent=AMBER,
        )
    )

    # ── SECTION 8: INTERVIEW Q&A ────────────────────────────────────────────
    story.append(PageBreak())
    story.append(Paragraph("8. Top 20 FDE & Senior Backend AI Interview Q&As", styles["h1"]))

    qas = [
        (
            "Q1. Why return 202 Accepted before running AI triage?",
            "External webhook senders enforce short timeouts (Stripe ~5–20s, GitHub ~10s) and retry aggressively. "
            "Verifying HMAC, persisting durably with an outbox row, and returning 202 in <200ms prevents timeout retry storms and decouples ingestion availability from LLM latency or outages.",
        ),
        (
            "Q2. Why did you verify HMAC on raw bytes instead of parsed JSON?",
            "Signatures are computed over the exact wire byte sequence. Parsing JSON and re-serializing can alter whitespace, key order, or numeric formatting, causing legitimate webhooks to fail verification.",
        ),
        (
            "Q3. How does your Stripe verification handle zero-downtime secret rotation?",
            "Stripe-Signature allows multiple v1= signatures in one comma-separated header during rotation windows. I parse all v1 signatures, validate the timestamp within ±300s, and accept if any matches via constant-time compare_digest.",
        ),
        (
            "Q4. What prevents a duplicate webhook sent concurrently 20 times from creating 20 incidents?",
            "Two independent layers: (1) UNIQUE(tenant_id, provider, external_delivery_id) with INSERT ... ON CONFLICT DO NOTHING RETURNING id at ingestion (returning 200 to duplicates), and (2) UNIQUE(webhook_id) on incidents as a worker-side 1:1 safety net.",
        ),
        (
            "Q5. Explain the dual-write problem and how you solved it.",
            "Committing to Postgres and enqueueing to Redis are non-atomic across two networked systems. I write webhooks + outbox_events in one Postgres transaction, do a best-effort Redis XADD, and run an RLS-safe sweeper using FOR UPDATE SKIP LOCKED for any stale pending rows.",
        ),
        (
            "Q6. Why use PostgreSQL RLS if you already pass tenant_id in Python queries?",
            "Defense in depth. A single forgotten WHERE clause in a JOIN leaks customer data. By enforcing ENABLE + FORCE ROW LEVEL SECURITY with a non-superuser role and transaction-local set_config(..., true), the database engine itself refuses cross-tenant access.",
        ),
        (
            "Q7. Doesn't set_config leak tenant context under SQLAlchemy connection pooling?",
            "No, because the third argument is_local=true acts like SET LOCAL — PostgreSQL automatically clears it when the transaction commits or rolls back before the connection returns to the pool.",
        ),
        (
            "Q8. Why Redis Streams instead of a simple Redis list (LPOP)?",
            "LPOP removes the item immediately; if the worker gets OOMKilled mid-triage, the incident vanishes. Redis Streams consumer groups keep messages in the Pending Entries List until explicit XACK, and XAUTOCLAIM recovers abandoned messages automatically.",
        ),
        (
            "Q9. Why full jitter in exponential backoff instead of plain exponential delay?",
            "If 500 webhooks fail together during a DB blip, plain 2s/4s/8s backoff wakes all 500 retries at the exact same millisecond (thundering herd). Full jitter draws U(0, min(cap, base*2^attempt)) to smooth recovery load.",
        ),
        (
            "Q10. How do you decide what goes straight to the DLQ vs retries?",
            "Transient failures (timeouts, 429, 5xx) retry up to 5 times. Permanent/poison errors (ValidationError, bad schema, missing webhook) route straight to DLQ so they don't burn retry budget or API quota.",
        ),
        (
            "Q11. How do you prevent double-replay when two engineers click Replay at the same time?",
            "Atomic compare-and-swap SQL: UPDATE dlq_items SET status='replaying', replay_count=replay_count+1 WHERE id=:id AND status='open' RETURNING *. Exactly one request succeeds; the second gets HTTP 409 Conflict.",
        ),
        (
            "Q12. Why Hybrid Search (pgvector + tsvector) instead of just embeddings?",
            "Dense embeddings excel at paraphrased symptoms ('db won't take connections') while failing on exact rare tokens ('53300', 'ERR_CERT_DATE_INVALID', 'evt_123'). Combining both via RRF captures both modes accurately.",
        ),
        (
            "Q13. Why Reciprocal Rank Fusion (k=60) over weighted sum of cosine + ts_rank?",
            "Cosine similarity and Postgres ts_rank_cd have incompatible distributions and dynamic ranges. RRF sums 1/(60+rank), which is scale-invariant and needs zero brittle calibration.",
        ),
        (
            "Q14. Why store vectors in pgvector instead of Pinecone or Qdrant?",
            "Simpler ops, lower cost, transactional consistency when updating/deleting runbooks, and automatic inheritance of PostgreSQL FORCE RLS tenant isolation without syncing policies across two databases.",
        ),
        (
            "Q15. How do you stop prompt injection inside a GitHub issue body?",
            "Three layers: (1) wrap untrusted text in <untrusted_event_data> delimiters, (2) give the LLM ONLY allowlisted read-only tools with tenant_id closure-bound server-side, and (3) require human approval before external side effects. Even a jailbroken prompt cannot delete data, leak another tenant's runbook, or spam Slack.",
        ),
        (
            "Q16. How do you prevent hallucinated RAG citations?",
            "After receiving TriageResult JSON, the server checks every citation.chunk_id against the exact set of chunk_ids retrieved during that run. Invalid IDs are stripped, confidence is capped at ≤0.50, and needs_human_approval is forced true.",
        ),
        (
            "Q17. What happens if Gemini or OpenAI goes completely down?",
            "Graceful degradation: we catch the failure, persist the incident as status='triage_failed' with fallback P2 severity, record an error span, and never drop a customer's alert.",
        ),
        (
            "Q18. Which metric matters most in your eval suite besides overall F1?",
            "P0 Recall (missing a production outage is far costlier than a false P2 page), Citation Validity Rate (≥98%), and Injection Pass Rate (100%). We also track projected cost per 1,000 events and P95 latency.",
        ),
        (
            "Q19. Why not run live LLM evals on every single PR commit?",
            "Live calls are slow, non-deterministic, and expensive. Fast PR CI runs lint/mypy/unit/integration + deterministic mock evals. Path-scoped eval-gate.yml runs live evals only when prompts, RAG, eval datasets, or runbooks change.",
        ),
        (
            "Q20. How would you scale OpsBridge 100x for enterprise traffic?",
            "Horizontally scale stateless FastAPI behind an ALB + Redis Cluster, run multiple Python worker replicas (consumer group auto-balances), put PgBouncer in transaction pooling mode in front of Postgres, partition webhooks/trace_spans monthly by created_at, and move raw large payloads to S3.",
        ),
    ]

    for q, a in qas:
        story.append(KeepTogether([Paragraph(q, styles["qa_q"]), Paragraph(a, styles["qa_a"])]))

    # ── SECTION 9: FILE MAP & DEMO SCRIPT ───────────────────────────────────
    story.append(PageBreak())
    story.append(Paragraph("9. Codebase File Map & 3-Minute Demo Script", styles["h1"]))
    story.append(
        _styled_table(
            ["Path", "Responsibility"],
            [
                ["packages/shared/opsbridge_shared/models.py", "SQLAlchemy 2.0 ORM (pgvector + persisted tsvector)"],
                ["packages/shared/migrations/versions/0001_initial_schema.py", "Full DDL, HNSW/GIN/partial indexes & FORCE RLS"],
                ["packages/shared/opsbridge_shared/db.py", "Async engine + transaction-local set_config RLS helper"],
                ["packages/shared/opsbridge_shared/crypto.py", "Fernet secret encryption/decryption & masking"],
                ["packages/shared/opsbridge_shared/rag.py", "Shared heading-aware chunker, swappable embedders & upsert"],
                ["services/api/app/services/hmac_verify.py", "Raw-byte HMAC verify (GitHub, Stripe multi-v1, Slack)"],
                ["services/api/app/services/ingestion.py", "Header redaction + idempotent write + transactional outbox"],
                ["services/api/app/api/v1/webhooks.py", "Webhook routes, body size limit, rate limiting, Slack handshake"],
                ["services/api/app/api/v1/dlq.py", "Atomic RBAC-protected DLQ replay + audit logging"],
                ["services/api/app/api/v1/incidents.py", "Incident feed + atomic approve/reject + Slack dispatch"],
                ["services/api/app/api/v1/runbooks.py & settings.py", "Markdown runbook upload API & Admin-only secret rotation"],
                ["services/worker/app/reliability/streams.py", "XREADGROUP, XAUTOCLAIM, atomic Lua retry promoter"],
                ["services/worker/app/reliability/outbox_sweeper.py", "RLS-safe FOR UPDATE SKIP LOCKED outbox publisher"],
                ["services/worker/app/rag/hybrid_search.py", "pgvector HNSW + GIN FTS + pure fuse_rrf()"],
                ["services/worker/app/ai/tools.py", "Allowlisted read-only closure-bound tenant tools"],
                ["services/worker/app/ai/orchestrator.py", "Prompt-injection tags, citation check, cost ledger, spans"],
                ["evals/dataset/incidents_v1.jsonl & run_eval.py", "50 golden incidents + CI gate CLI + --save-db persistence"],
                [".github/workflows/ci.yml & eval-gate.yml", "Dual-track CI with Postgres/Redis containers & eval gate"],
                ["apps/web/src/app/*", "Next.js 16 Console: Login, Incidents, Waterfall, DLQ, Evals, Settings"],
                ["infra/docker-compose.yml, Caddyfile & webhooks.js", "5-service Compose stack, single-origin TLS proxy & k6 load test"],
            ],
            [7.5 * cm, 9.5 * cm],
            styles,
        )
    )

    story.append(Spacer(1, 0.35 * cm))
    story.append(Paragraph("3-Minute Loom / Interview Live Demo Script", styles["h2"]))
    for idx, script in enumerate(
        [
            "<b>0:00–0:30 — The Hook:</b> Open the Ops Console Live Incidents page. Explain the problem: messy external webhooks, duplicate storms, untrustworthy 'wrapper' AI, and cross-tenant security risks.",
            "<b>0:30–1:15 — Reliability Proof:</b> Show curl/k6 firing a tampered HMAC (401 rejected) and 20 concurrent identical GitHub webhooks (1x 202 Accepted, 19x 200 duplicate suppressed, exactly 1 DB incident).",
            "<b>1:15–2:00 — Grounded AI & Trace Waterfall:</b> Click into the FATAL 53300 incident trace waterfall. Highlight hybrid RRF retrieval, verified runbook citation UUID, exact token count, USD cost, and prompt-injection defense on the adversarial case.",
            "<b>2:00–2:30 — DLQ Replay & RBAC:</b> Open /dlq, trigger atomic Replay, point out parent_trace_id linking + audit log entry + viewer role returning 403.",
            "<b>2:30–3:00 — Eval Gate:</b> Show /evals and evals/run_eval.py failing CI when a sabotaged prompt drops Citation Validity or Injection Resistance below threshold.",
        ],
        start=1,
    ):
        story.append(Paragraph(f"{idx}. {script}", styles["bullet"]))

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=2.0 * cm,
        rightMargin=2.0 * cm,
        topMargin=2.0 * cm,
        bottomMargin=1.8 * cm,
        title="OpsBridge — Pro Engineering & Interview Guide",
        author="OpsBridge Engineering",
    )
    doc.build(story, onFirstPage=_header_footer, onLaterPages=_header_footer)
    print(f"[PDF] Generated {output_path} ({output_path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    generate_pdf(Path("docs/OpsBridge_Pro_Engineering_and_Interview_Guide.pdf"))
