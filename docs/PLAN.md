# MailPilot (working name): Gmail triage for Malaysian inboxes

Local, free, Windows-first app. Scans Gmail **metadata only**, auto-labels, stages clutter for review, trashes on approval (always undoable), and produces a daily digest.
Audience: stakeholders (sections 1, 2, 10, 11) and developers (all). Status: **v1.1 plan (security pass + conflict fixes, 2026-12-01), ready for M0.**

---

## 1. Outcome

A single-user dashboard that replaces "delete 50 emails at a time in Gmail" with: **auto-label → stage → review in bulk (by sender) → trash → undo**. Success looks like:

| Metric | Target |
|---|---|
| Time to clear 10k old emails | < 15 min of review (vs hours manually) |
| Wrongly trashed mail | 0 permanent loss; any trash restorable ≤ 30 days |
| Rule accuracy (golden set of ~50 real sender + subject pairs) | ≥ 95% correct bucket, 0 protected mail staged |
| Running cost | RM 0, no paid APIs, no cloud |
| Security | No plaintext secrets on disk; no mailbox data leaves the machine except to Gmail |

## 2. Scope

| In (v1) | Out (cut, with reason) |
|---|---|
| Headers only: Subject, From, Date, Authentication-Results, `internalDate`, `sizeEstimate`, label IDs | Bodies, attachments, PDF parsing (privacy, size, complexity) |
| Deterministic `rules.yaml` (sender domain + regex) | LLMs, ML, paid APIs (RAM, cost, non-determinism) |
| One Gmail account, local OAuth, token encrypted with Windows DPAPI | Multi-account, IMAP/Outlook, hosting |
| Label, mark read, **stage → trash**, undo log | Permanent delete / `messages.delete`, "Empty Trash" |
| FastAPI + HTMX (+ Alpine for selection only) | React/Next, Electron, mobile |
| Windows Task Scheduler + GitHub Actions (ruff, pytest) | Docker, Celery/Redis, K8s |

Backlog (opt-in later): List-Unsubscribe surfacing, Windows toast, rule-toggle UI, auto-archive of staged mail, saved queries, secret scanning in CI (gitleaks).

## 3. Key decisions

1. **Scope `gmail.modify`**, not `gmail.metadata` (metadata scope can't label/trash and rejects `q=`). "Metadata-only" is enforced in code: always `format=metadata` + `metadataHeaders` (or `format=minimal` for label checks); a test asserts `full`/`raw` are never used.
2. **OAuth audience:** **Internal** if the mailbox is in the same Workspace org as the Cloud project (no publishing status, no token expiry); otherwise **External + "In production"** (unverified is OK for one user). External in "Testing" expires refresh tokens after 7 days and the scheduled job would die on day 8.
3. **Gmail is the source of truth.** Staging is a Gmail label (`Cleanup/To-Trash`), so the queue is visible on phone/web. SQLite is a cache plus the audit log.
4. **Stdlib `sqlite3` (WAL, `busy_timeout`)**, Pydantic for rule validation, `uv` with a committed `uv.lock`. No ORM.
5. **CLI-first engine**; the API and UI are thin wrappers over the same functions.
6. All timestamps stored UTC; rendered `Asia/Kuala_Lumpur`.
7. **Token encrypted at rest with Windows DPAPI** (`mailpilot/secure_store.py`, current-user scope, no extra dependency). A plaintext `token.json` is migrated and deleted on first load.
8. **All Gmail-sourced text is untrusted input.** Subjects and sender names are written by strangers: autoescape in templates, parameterised SQL, length-capped before regex, never passed to a shell.
9. **MailPilot only removes labels it owns** (its bucket labels, the staging label, `TRASH`, `UNREAD` via mark-read). Undo is the only path that restores other labels, from the logged `prev_labels`.

## 4. Architecture

```
Task Scheduler ──► CLI (python -m mailpilot ...) ─┐
Browser (HTMX) ──► FastAPI 127.0.0.1 + token ─────┤
                                                  ▼
 gmail.py ◄─ sync.py ─► db.py (SQLite) ◄─ planner.py ◄─ classifier.py ◄─ rules.py (rules.yaml)
     ▲                                        │
     └──────────── apply.py (batchModify, undo) ◄──┘        digest.py (SQL aggregation)
 secure_store.py (DPAPI) ─► gmail.py (credentials)
```

Repo layout:
```
mailpilot/  secure_store.py gmail.py sync.py rules.py classifier.py planner.py apply.py digest.py db.py cli.py api.py
            templates/ static/            # M3
rules.yaml   m0_spike.py   tests/  tests/fixtures/golden.yaml   .github/workflows/ci.yml   README.md
```
Runtime data in `%LOCALAPPDATA%\MailPilot\` (`credentials.json`, `token.dpapi`, `mailpilot.db`, `api.token`, logs, dated digests). All `.gitignore`d.

## 5. Engine design (build first)

### 5.1 Gmail client (`gmail.py`)
- OAuth installed-app flow, token refresh, single account; token read/written only through `secure_store`.
- `list_ids(q, page_token)`; `get_metadata(ids)` via HTTP batch (≤ 50 per batch) with backoff on 429/5xx. Quota: `messages.get` costs 5 units, cap 15,000 units/user/min ≈ 3,000 messages/min.
- `batch_modify(ids, add, remove)` in chunks ≤ 1000. Trash = add `TRASH`, remove staging label (verified in M0 `--trash-test`; fallback `messages.trash`/`untrash`).
- `ensure_labels()` creates the label tree on first run, parents before children (`Finance` before `Finance/MY`).
- No method for `delete`, `batchDelete` or `format=full|raw` exists in this module; a test greps for them.

### 5.2 Sync (`sync.py`)
- **Backfill** (one-time, resumable): page through all IDs, fetch metadata, store `page_token` in `sync_state`. Estimate from M0 batch rate.
- **Incremental**: `history.list` from stored `historyId` (messageAdded, labelAdded, labelRemoved). Falls back to a full re-sync if the history ID has expired (404).
- **Reconcile**: a label change counts as user intent **only if no `actions` row explains it** (same message and label, logged by MailPilot since the last sync). MailPilot's own changes (stage, trash, expiry, undo) are ignored here. User removed the staging label → `kept` + message exception; user added it by hand → `staged`.

### 5.3 Rules (`rules.yaml`, validated by Pydantic at load; bad regex or unknown key fails at startup)
First match wins; bucket order: Finance → Orders → Bills → Bloat. Within a rule, a match is: sender domain match **or** subject regex match.
- **Domain match** = the From address domain equals a listed domain or is a subdomain of it (`mail.shopee.com.my` matches `shopee.com.my`; `shopee.com.my.evil.io` does not).
- **Authenticated** = Gmail's own `Authentication-Results` (the first one, authserv-id `mx.google.com`) says `dmarc=pass`. Later `Authentication-Results` headers can be forged by the sender and are ignored.
- Subjects are truncated to 300 chars before matching (bounds regex cost on hostile input).
```yaml
version: 1
settings: { stage_cap: 500, bloat_min_mb: 5, promo_age_days: 14, staging_expiry_days: 30 }
protected: { labels: [STARRED, IMPORTANT], buckets: [Finance, Bills], keep_unread_keywords: [statement, penyata, alert, security, tertunggak] }
rules:
  - id: finance_my
    label: Finance/MY
    from_domains: [maybank2u.com.my, cimb.com.my, publicbank.com.my, tngdigital.com.my, lhdn.gov.my, kwsp.gov.my, perkeso.gov.my]
    subject_regex: ['\bmaybank\b','\bcimb\b','\bpublic bank\b',"touch 'n go|\\btng\\b",'\bduitnow\b','\bgrabpay\b','\blhdn\b','\b(epf|kwsp)\b','\bsocso\b','e-?invoice','\bresit\b']
    on_match: { mark_read: if_promo }
  - id: orders_my
    label: Orders/MY
    from_domains: [shopee.com.my, lazada.com.my, jtexpress.my, poslaju.com.my, ninjavan.co, spx.com.my, grab.com, foodpanda.my]
    subject_regex: ['\bshopee\b','\blazada\b','\bj&t\b','pos laju','ninja van','\bspx\b','grabfood','foodpanda']
    on_match: { mark_read: if_subject, mark_read_subjects: ['delivered','telah dihantar','sampai'] }
  - id: bills_my
    label: Bills/MY
    from_domains: [tnb.com.my, unifi.com.my, maxis.com.my, celcomdigi.com, myumobile.com, airselangor.com, iwk.com.my]
    subject_regex: ['\btnb\b','\bunifi\b','\bmaxis\b','celcom ?digi','u mobile','air selangor','indah water','\bbil\b']
    on_match: { mark_read: never }
  - id: bloat
    label: Cleanup/To-Trash         # staging label, never direct trash
    any_of:
      - { size_mb_gt: 5 }
      - { gmail_category: [PROMOTIONS, SOCIAL], unread: true, older_than_days: 14 }
```
- `on_match.mark_read` ∈ `never | if_promo | if_subject` (one schema for every rule). Any automatic mark-read additionally requires **domain match + authenticated**; a subject-only or unauthenticated match never marks read, and `keep_unread_keywords` always win.
- `grab.com` is listed only under Orders; GrabPay mail reaches Finance through the `grabpay` subject rule.
- "Protected" means never staged or trashed; labelling and mark-read still apply.
- Domains are a seed list; confirm real sender domains (and whether they pass DMARC) from your own inbox in M1.

### 5.4 Lifecycle (`planner.py`)
```
detected → staged (label) → approved → trashed → undone → kept (+ exception)
              ├─ rejected → kept (+ exception; never restaged)
              └─ 30 days unreviewed → expired (label removed; not restaged automatically)
```
Order of evaluation: exceptions → `kept`/`expired` status → protected guard → rules (first match) → bloat last.

### 5.5 Apply and undo (`apply.py`)
- Trash only messages that **still carry the staging label** and **re-pass the protected guard** at apply time; failures are skipped and reported.
- Chunked, resumable; one `batches` row plus an `actions` row per message holding `prev_labels`, written **before** the Gmail call so reconcile and crash recovery can see intent.
- Undo = remove `TRASH` and restore `prev_labels` **minus the staging label**; status → `kept` and a message exception is added, so undone mail is not re-queued.
- `DRY_RUN=true` is the default and logs only.

### 5.6 Digest (`digest.py`)
Pure SQL aggregation: unread priority subjects (Finance alerts, Bills), counts per bucket, staged count and **MB reclaimable**, **MB reclaimed** (applied only), circuit-breaker status. Renders to the dashboard and a dated HTML file (autoescaped).

## 6. Data model (SQLite)

| Table | Key columns |
|---|---|
| `messages` | id PK, thread_id, subject, sender, sender_domain, dmarc_pass, internal_date, size, label_ids (json), unread, bucket, status (`detected/staged/approved/trashed/kept/expired`), updated_at |
| `batches` | id, kind (`label/stage/trash/expire/undo`), created_at, count, bytes, source (`cli/api/scheduler`), undone_at |
| `actions` | id, batch_id, message_id, action, prev_labels (json), ts, dry_run |
| `exceptions` | id, kind (sender/message), value, created_at |
| `sync_state` | key, value (history_id, backfill_page_token, last_scan, pending_stage_count) |

Indexes: `(status)`, `(sender_domain)`, `(internal_date)`, `(bucket,status)`, `actions(message_id, ts)`. All SQL is parameterised.

## 7. Guardrails

### 7.1 Data safety

| Risk | Mitigation |
|---|---|
| Rule runaway / first backfill | **Circuit breaker:** if one scan would stage more than `stage_cap` (500) new messages, it stages none and records the planned count. Proceed with `scan --allow-stage N` (or the dashboard button), which runs only if the planned count ≤ N. Trashing is not capped; it always goes through review. |
| Silent rule change | Rule-diff dry run on every `rules.yaml` change ("+312 messages affected") |
| Wrong trash | Two-key check at apply (label + protected guard), confirm modal with count/MB |
| Stale queue | Staging label auto-removed after 30 days → `expired`; **nothing auto-trashes, ever** |
| Reconcile misreads own changes | Only changes without a matching `actions` row count as user intent (§5.2) |
| Spoofed "Maybank" | Domain-first matching; auto mark-read only on domain match + Gmail DMARC pass |
| Scheduler | Job runs `scan` (sync, label, stage, mark-read; breaker applies; all logged and undoable) + `digest`, never `apply` |
| Re-staging rejected or undone mail | Exceptions and `kept`/`expired` checked first |
| Concurrent writers (scheduler + UI) | SQLite WAL + `busy_timeout`; Gmail writes are idempotent label ops |

### 7.2 Security

| Threat | Mitigation |
|---|---|
| Stolen refresh token (full mailbox modify) | DPAPI-encrypted `token.dpapi`, user-scoped; never logged; revoke at myaccount.google.com/connections |
| Secrets committed to git | Secrets live outside the repo; `.gitignore` also blocks `credentials.json`, `token.*`, `*.db`, `.env` |
| Local CSRF from a browser tab | Bind `127.0.0.1`; random per-install token (`api.token`, compared with `hmac.compare_digest`) required on every write; writes also reject a foreign `Origin` |
| DNS rebinding (attacker site reads subjects via GET) | `TrustedHostMiddleware` allows only `127.0.0.1` and `localhost`; no CORS middleware |
| XSS via hostile subjects/sender names | Jinja autoescape on, never `|safe` on Gmail data, HTMX attributes always quoted; a test renders `<script>` in a subject |
| ReDoS / huge headers | Subjects capped at 300 chars before matching; rules use simple patterns, reviewed in golden tests |
| SQL injection | Parameterised queries only |
| Privacy leak via logs | Logs hold message IDs and counts, not subjects or tokens |
| Supply chain | `uv.lock` committed; CI uses `uv sync --locked`; GitHub Actions pinned to commit SHAs |

## 8. API (M2) and UI (M3)

Endpoints: `GET /health`, `POST /scan`, `GET /messages?filters`, `GET /senders`, `POST /stage`, `POST /keep`, `POST /apply`, `POST /undo/{batch}`, `GET /batches`, `GET /digest`. Verified first in Swagger `/docs` (enabled on localhost only). All `POST` routes require the token header (§7.2).

UI (one page, HTMX partials, Alpine for select state only):
1. **Digest card**: priority unread, counts per bucket, breaker status with planned count.
2. **Review queue**: sender-grouped table (count, MB, oldest/newest, DMARC status), expand to subjects, Keep / Trash per group, "select all N matching", filter bar (age, size, read state, category), confirm modal with protected-skipped count, progress bar.
3. **History**: batches with Undo.

## 9. Testing and CI

- Unit: classifier against `golden.yaml` (sender + subject pairs, including look-alikes such as "Maybank" from gmail.com, `shopee.com.my.evil.io`, and short tokens `bil`/`tng`/`spx`); planner guards (protected never staged/trashed, cap, exceptions, expired); undo round-trip (restores labels, ends `kept`); reconcile ignores own actions; rules loader rejects bad regex and unknown keys.
- Security: `format=full|raw`, `delete`, `batchDelete` never referenced; DPAPI round trip and tamper (`tests/test_secure_store.py`); write endpoints reject missing/wrong token and foreign Host/Origin; `<script>` subject renders escaped.
- Gmail mocked with a fake client; **no real credentials in CI**.
- `ruff` + `pytest` on `windows-latest` (so DPAPI tests run), Python 3.14, on push.

## 10. Milestones

| # | Deliverable | Acceptance | Est. |
|---|---|---|---|
| **M0 spike** | OAuth on Windows, DPAPI token, metadata sample, batch rate, trash/undo round trip, production status set | Token survives > 7 days; `--trash-test` OK; backfill estimate recorded | 0.5d |
| **M1 engine** | gmail, sync (backfill + incremental + reconcile), rules, classifier, planner, apply/undo, SQLite, CLI, `DRY_RUN` | Golden set ≥ 95%; dry-run scan on real mailbox produces a plan; stage → trash → undo round-trips on a test label; reconcile ignores own actions | 5d |
| **M2 API + digest** | Endpoints, digest, pytest | All endpoints exercised in `/docs`; protected/cap/token/host/XSS tests green | 2d |
| **M3 dashboard** | Cards, sender table, select-all-matching, confirm, progress, history | Trash 1k+ staged messages in one flow; undo restores them | 2.5d |
| **M4 automation + CI** | 8:00 MYT scheduled task (missed-run catch-up on), GitHub Actions, README | Digest present each morning; CI green on push | 1d |

Total ≈ 11 working days. Ship after M2 if time-boxed (CLI + API already deliver the core value).

## 11. Risks and open questions

| Item | Handling |
|---|---|
| Backfill time unknown | Measured by M0 batch rate; resumable design |
| `TRASH` via `batchModify` unverified | M0 `--trash-test`; fallback `messages.trash`/`untrash` in HTTP batches |
| History ID expiry after long downtime | Full re-sync fallback (M1) |
| Gmail marks many promos `IMPORTANT` | Stays protected (safe default). M1 reports how many bloat candidates were blocked only by `IMPORTANT`; decide then |
| Rule false positives on short tokens (`bil`, `tng`, `spx`) | Word boundaries + golden tests + domain-first |
| Domain seed list incomplete | Tune from your own inbox in M1; unmatched senders surface in the sender table |
| Quota limits on large mailboxes | Backoff + chunking; incremental sync after backfill |
| Open: label namespace (`Finance/MY` vs `MailPilot/Finance`) | Default as in `rules.yaml`; change before M1 if preferred |

M0 results (fill in): scope used: — · token at day 8: — · serial ms/msg: — · batch ms/msg: — · backfill estimate: — · trash round trip: —

## 12. First code-session instructions

1. ~~Repo skeleton, `.gitignore`, `pyproject.toml`, `uv.lock`, DPAPI token store~~ (done 2026-12-01).
2. Do **M0** and record results in §11.
3. Build M1 in this order: `db.py` → `rules.py` + `classifier.py` (+ golden test) → `gmail.py` → `sync.py` → `planner.py` → `apply.py` → `cli.py`.
4. Do not start M2 until the M1 acceptance checks pass. Add nothing from the Out-of-scope list.
