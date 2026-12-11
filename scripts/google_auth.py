"""One-time Google OAuth consent for your own account.

Run from the project root:
    python -m scripts.google_auth

Opens a browser, asks you to approve Calendar + Gmail access, and saves token.json.
Re-run it whenever the token expires (about weekly while the app is in "Testing").
"""

from datetime import datetime, timedelta

from google_auth_oauthlib.flow import InstalledAppFlow

from backend.config import settings
from backend.google_clients import SCOPES, calendar_service


def main() -> None:
    if not settings.credentials_path.exists():
        raise SystemExit(f"{settings.credentials_path} not found (see PLAN.md, Step 0).")

    flow = InstalledAppFlow.from_client_secrets_file(str(settings.credentials_path), SCOPES)
    # prompt="consent" makes Google issue a fresh refresh token every time.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    settings.token_path.write_text(creds.to_json())

    print(f"Saved {settings.token_path.name}")
    print("Granted scopes:")
    for scope in sorted(creds.scopes or []):
        print(f"  - {scope}")

    missing = set(SCOPES) - set(creds.scopes or [])
    if missing:
        print(f"WARNING: these scopes were not granted: {sorted(missing)}")
        print("Re-run and tick every permission checkbox on the consent screen.")
        return

    # Quick check that the token works: read your free/busy blocks for today.
    tz = settings.tz
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    result = calendar_service().freebusy().query(body={
        "timeMin": start.isoformat(),
        "timeMax": (start + timedelta(days=1)).isoformat(),
        "timeZone": settings.timezone,
        "items": [{"id": "primary"}],
    }).execute()

    busy = result["calendars"]["primary"]["busy"]
    print(f"\nCalendar check OK: {len(busy)} busy block(s) today ({settings.timezone}).")
    for block in busy:
        s = datetime.fromisoformat(block["start"]).astimezone(tz)
        e = datetime.fromisoformat(block["end"]).astimezone(tz)
        print(f"  - {s:%H:%M} to {e:%H:%M}")


if __name__ == "__main__":
    main()
