# MailPilot setup guide (Windows)

Legend: ✅ validated on this machine (2026-12-01) · 📄 confirmed in Google docs · ⚠️ you must verify (needs your Google account).

## 0. Validated environment

| Item | Result |
|---|---|
| Python | ✅ 3.14.2 (`C:\Python314`, also via Chocolatey). ⚠️ Update to latest 3.14 patch (3.14.6 on 2026-12-01): python.org installer or `choco upgrade python314`, then `uv sync && uv run pytest`. Don't use 3.15 (beta only). Extra 3.11 installs are unused; the project pin ignores them. |
| uv | ✅ 0.11.21 |
| git | ✅ 2.49.0 |
| gh CLI | Optional, not installed. `git` alone pushes to a repo created in the browser. Install (`winget install GitHub.cli`, then `gh auth login`) only to manage PRs/CI from the terminal. |
| Local time zone | ✅ No change needed. Windows ID `Singapore Standard Time` is displayed as "(UTC+08:00) Kuala Lumpur, Singapore" (Windows' zone for KL; no DST). The app converts to `Asia/Kuala_Lumpur` itself; only Task Scheduler uses the OS zone, so "08:00" = 08:00 MYT. |
| Project | ✅ `pyproject.toml` + `uv.lock` created, deps installed, `.python-version` = 3.14 |
| `m0_spike.py` | ✅ `ruff` clean, `--help` runs (not run against Gmail: needs your credentials) |
| DPAPI token store | ✅ `uv run pytest`: 4 tests pass (round trip, plaintext migration, tamper rejected) |
| uv-managed Python 3.12 | ❌ broken on this machine ("Missing expected target directory for Python minor version link"). Don't use `--python 3.12`; use the installed 3.14. |

**Decision:** `requires-python = ">=3.14"` (the only version developed and tested), CI on 3.14.

## 1. Project (done)

Already initialised in the repo root. On a fresh clone:
```powershell
uv sync --locked
uv run pytest
```
To add a dependency: `uv add <pkg>` and commit `pyproject.toml` + `uv.lock` together. `.gitignore` already blocks secrets, the DB, tokens and logs. Secrets and the DB live in `%LOCALAPPDATA%\MailPilot\`, outside the repo.

## 2. Google Cloud (⚠️ manual, ~15 min)

1. console.cloud.google.com → new project `mailpilot`. Use a Google account with 2-step verification on.
2. **APIs & Services → Library → Gmail API → Enable.**
3. **Google Auth Platform** (or "OAuth consent screen"): app name, your email as support/developer contact. **User type depends on the mailbox MailPilot will manage:**
   - Mailbox in the **same Google Workspace org** as the Cloud project → **Internal** (best: no publishing status, no 7-day token expiry, no unverified-app warning). Skip step 5 and the warning in step 7.
   - Personal `@gmail.com` or another org's mailbox → **External**, then step 5.
   - **Make internal** grayed out = the project has no Workspace organisation behind it. External is then the only option and is correct.
   - **Branding page (required before step 5):** fill app name, user support email and developer contact email, then **Save**. **Publish app** stays grayed out ("you must complete your configuration on the Branding page") until these are saved; the Branding page marks anything still missing. Don't upload a logo: a logo needs Google review before it can show. For an External app, **Publish app** also needs a **homepage URL** and **privacy policy URL** (the tooltip on the grayed button says so), and both must sit on an **authorised domain**. Free way, via GitHub Pages:
     1. Create a new **public** repo, e.g. `mailpilot-privacy` (any name; it doesn't touch an existing `<github-username>.github.io` portfolio). Upload the three files in `docs/oauth-pages/` (`index.html`, `privacy.html`, `style.css`) to its root. Upload nothing else.
     2. Repo **Settings → Pages → Build and deployment → Source: Deploy from a branch → Branch: `main`, folder `/ (root)` → Save.** After a minute or two the page shows "Your site is live at `https://<github-username>.github.io/mailpilot-privacy/`". Open it and the privacy link to confirm both load.
     3. Branding → App domain: homepage `https://<github-username>.github.io/mailpilot-privacy/`, privacy `https://<github-username>.github.io/mailpilot-privacy/privacy.html`. Leave Terms of Service blank. URLs are lowercase, even if your username has capitals.
     4. Authorised domains → **Add domain** → `<github-username>.github.io` (domain only, no `/mailpilot-privacy`) → **Save**.
     - If your portfolio repo has a **custom domain** (Settings → Pages shows one), every project site redirects to it, e.g. `https://yourdomain.com/mailpilot-privacy/`. Then use those URLs and authorise `yourdomain.com` instead.
     Search Console ownership checks only apply if you submit for verification, which you won't.
4. **Data Access → Add or remove scopes** (Gmail API must be enabled first, step 2, or it isn't listed):
   - Filter for `gmail.modify` and tick the row whose scope is exactly `https://www.googleapis.com/auth/gmail.modify` (not `https://mail.google.com/`, which allows permanent delete). If it isn't in the table, paste the URL into **Manually add scopes** → **Add to table**.
   - **Update** → **Save**. It now appears under **Your restricted scopes**. Add nothing else.
   - A "verification required" notice for restricted scopes is expected. **Don't submit for verification**: an unverified app is allowed for your own account (up to 100 users).
   - (📄 `gmail.metadata` can't use `q=` and isn't accepted by `batchModify`, so it can't do this job.)
5. **External only: Audience → Publish app → Confirm** (status changes from Testing to "In production") **BEFORE the first sign-in.** 📄 In "Testing" with External users, refresh tokens expire after 7 days (`invalid_grant`). Tokens issued while in Testing keep that 7-day life, so if you authorized first, delete `token.dpapi` and sign in again after switching.
6. **Clients → Create client → Desktop app** → download JSON → save as `%LOCALAPPDATA%\MailPilot\credentials.json`. Delete the copy in Downloads; never put it in the repo folder.
7. External only: expect an "unverified app" warning at sign-in (fine for one personal account): Advanced → Go to mailpilot (unsafe) → allow. Check the consent screen lists only Gmail.

**Revoking access** (lost laptop, suspected leak): myaccount.google.com/connections → mailpilot → remove access, then delete `%LOCALAPPDATA%\MailPilot\token.dpapi`. To rotate the client secret, delete and recreate the Desktop client in step 6.

## 3. M0 spike (the go/no-go gate)

```powershell
uv run python m0_spike.py                        # read-only checks
uv run python m0_spike.py --trash-test <MSG_ID>  # trash + undo round trip on one message
```
For `--trash-test`, email yourself a throwaway message, run the read-only check, and copy its ID (the first column of the sample). The spike refuses starred, important or already-trashed messages, and always un-trashes the message and deletes its temporary `MailPilot-Spike` label afterwards.

Pass criteria, all must hold:

| # | Check | If it fails |
|---|---|---|
| 1 | Browser consent opens, then 10 lines of `id size date dmarc=… From \| Subject` print | `credentials.json` path wrong, Gmail API not enabled, or not a Desktop client |
| 2 | Second run opens **no** browser; `%LOCALAPPDATA%\MailPilot` holds `token.dpapi` and **no** `token.json` | Token not written; check the folder |
| 3 | `serial` and `batch` lines print; batch should be ≥ 5x faster, with 0 errors; note the backfill estimate | Errors = rate limit: lower batch size to 25 |
| 4 | `--trash-test` prints `trash via batchModify: OK` and `undo via batchModify: OK` | Plan falls back to `messages.trash`/`untrash` (PLAN §11) |
| 5 | Bank/shop rows show `dmarc=pass` | If real senders show `none`/`fail`, auto mark-read rarely fires; note which domains |
| 6 | **Day 8:** run again, no `RefreshError` / `invalid_grant` | Status was still Testing, or the app was changed: redo step 5 |
| 7 | Sign-in warns about unverified app but allows continue | If Google blocks restricted scopes for unverified production apps, fall back to Workspace-internal, or `gmail.readonly` + dry-run only, and replan |

Record the results in the "M0 results" line of `PLAN.md` §11.

## 4. CI (after M1 starts)

`.github/workflows/ci.yml` on `windows-latest` (so the DPAPI tests run): `astral-sh/setup-uv`, Python 3.14, `uv sync --locked`, `uv run ruff check`, `uv run pytest`. Pin actions to commit SHAs. No secrets in CI; Gmail is mocked.

## 5. Known issues to address

| Issue | Action |
|---|---|
| uv 3.12 managed-Python error | Ignore. Optional cleanup: delete `%APPDATA%\uv\python\cpython-3.12.13-windows-x86_64-none` and retry. |
| Step 5 ordering mistake (authorizing in Testing) | Delete `token.dpapi`, re-auth after publishing |
| Old plaintext `token.json` from an earlier spike | Migrated to `token.dpapi` and deleted automatically on next run |
| `token.dpapi` copied to another PC or Windows account | Won't decrypt (by design); sign in again there |
| Task Scheduler on a sleeping laptop | Enable "Run task as soon as possible after a scheduled start is missed" and optionally "Wake the computer" |
| Scheduler must use the venv and your account | Action: `uv run --project <repo> python -m mailpilot digest` (full path to `uv.exe`); run it as your own Windows account, never SYSTEM (DPAPI is per-user; another account can't decrypt the token) |
| Domain seed list is a guess | Tune from your own inbox in M1 |
