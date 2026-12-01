"""M0 spike: prove OAuth, metadata-only fetch, batch rate, and the trash/undo label round trip.

Run:  uv run python m0_spike.py                      # read-only checks
      uv run python m0_spike.py --trash-test MSG_ID  # also round-trips ONE message you choose (send yourself a test mail)
Needs %LOCALAPPDATA%\\MailPilot\\credentials.json (Desktop-app OAuth client). Token is stored DPAPI-encrypted.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from mailpilot.secure_store import load_token, save_token

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
HEADERS = ["Subject", "From", "Date", "Authentication-Results"]
HOME = Path(os.environ["LOCALAPPDATA"]) / "MailPilot"
TOKEN = HOME / "token.dpapi"
SPIKE_LABEL = "MailPilot-Spike"


def get_creds() -> Credentials:
    raw = load_token(TOKEN)
    c = Credentials.from_authorized_user_info(json.loads(raw), SCOPES) if raw else None
    if c and c.expired and c.refresh_token:
        c.refresh(Request())  # RefreshError/invalid_grant = expired or revoked: delete token.dpapi, re-auth
    elif not c or not c.valid:
        secrets = HOME / "credentials.json"
        if not secrets.exists():
            sys.exit(f"Missing {secrets}. See docs/SETUP.md section 2.")
        c = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES).run_local_server(port=0)
    save_token(TOKEN, c.to_json())
    return c


def get_meta(svc, mid):
    return svc.users().messages().get(userId="me", id=mid, format="metadata", metadataHeaders=HEADERS)


def dmarc(headers: list[dict]) -> str:
    # Gmail prepends its own Authentication-Results; only the first one (authserv-id mx.google.com) is trustworthy.
    ar = next((h["value"] for h in headers if h["name"] == "Authentication-Results"), "")
    if not ar.startswith("mx.google.com"):
        return "none"
    return next((t.split("=")[1].split()[0] for t in ar.split(";") if t.strip().startswith("dmarc=")), "none")


def sample(svc) -> None:
    ids = svc.users().messages().list(userId="me", maxResults=10).execute().get("messages", [])
    t0 = time.time()
    for m in ids:
        r = get_meta(svc, m["id"]).execute()
        h = r["payload"]["headers"]
        v = {x["name"]: x["value"] for x in h}
        print(r["id"], r["sizeEstimate"], r["internalDate"], f"dmarc={dmarc(h)}", v.get("From"), "|", v.get("Subject"))
    print(f"serial: {len(ids)} msgs, {(time.time() - t0) / max(len(ids), 1) * 1000:.0f} ms each")


def batch_rate(svc, n: int = 50) -> None:
    ids = [m["id"] for m in svc.users().messages().list(userId="me", maxResults=n).execute().get("messages", [])]
    results = []
    batch = svc.new_batch_http_request(callback=lambda _rid, resp, exc: results.append(exc or resp))
    for mid in ids:
        batch.add(get_meta(svc, mid))
    t0 = time.time()
    batch.execute()
    dt = time.time() - t0
    errors = sum(isinstance(r, Exception) for r in results)
    total = svc.users().getProfile(userId="me").execute()["messagesTotal"]
    per = dt / max(len(ids), 1)
    print(f"batch: {len(ids)} msgs in {dt:.1f}s ({per * 1000:.0f} ms each, {errors} errors); "
          f"mailbox {total} msgs -> backfill approx {total * per / 60:.0f} min at this rate (quota cap ~3000/min)")


def labels_of(svc, mid) -> set[str]:
    return set(svc.users().messages().get(userId="me", id=mid, format="minimal").execute()["labelIds"])


def trash_round_trip(svc, mid: str) -> None:
    """Stage -> trash (add TRASH, remove staging label) -> undo (restore labels), exactly as apply.py will."""
    mods = svc.users().messages().batchModify
    labels = svc.users().labels()
    before = labels_of(svc, mid)
    if before & {"STARRED", "IMPORTANT", "TRASH"}:
        sys.exit(f"Refusing: {mid} is starred/important/already trashed. Use a throwaway test message.")
    existing = {lb["name"]: lb["id"] for lb in labels.list(userId="me").execute()["labels"]}
    stage = existing.get(SPIKE_LABEL) or labels.create(userId="me", body={"name": SPIKE_LABEL}).execute()["id"]
    try:
        mods(userId="me", body={"ids": [mid], "addLabelIds": [stage]}).execute()
        mods(userId="me", body={"ids": [mid], "addLabelIds": ["TRASH"], "removeLabelIds": [stage]}).execute()
        trashed = labels_of(svc, mid)
        print("trash via batchModify:", "OK" if "TRASH" in trashed and stage not in trashed else f"FAIL {trashed}")
        mods(userId="me", body={"ids": [mid], "removeLabelIds": ["TRASH"]}).execute()
        restored = labels_of(svc, mid)
        print("undo via batchModify:", "OK" if restored == before else f"FAIL before={before} after={restored}")
    finally:
        if "TRASH" in labels_of(svc, mid):
            svc.users().messages().untrash(userId="me", id=mid).execute()  # never leave the test mail in Trash
        labels.delete(userId="me", id=stage).execute()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trash-test", metavar="MSG_ID", help="round-trip one throwaway message through trash and undo")
    args = ap.parse_args()
    HOME.mkdir(parents=True, exist_ok=True)
    svc = build("gmail", "v1", credentials=get_creds(), cache_discovery=False)
    sample(svc)
    batch_rate(svc)
    if args.trash_test:
        trash_round_trip(svc, args.trash_test)
    print(f"token: {TOKEN} (DPAPI-encrypted)")


if __name__ == "__main__":
    main()
