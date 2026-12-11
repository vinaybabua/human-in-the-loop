"""Google Calendar, Gmail and People clients built from the saved OAuth token (token.json)."""

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from backend.config import settings

# Least-privilege scopes for the tools:
#   calendar.freebusy       -> get_available_slots   (freebusy.query)
#   calendar.events         -> create_calendar_event (events.insert)
#   gmail.compose           -> create_email_draft / send_email (drafts.create, drafts.update, drafts.send)
#   contacts.readonly       -> search_contacts       (people.searchContacts)
#   contacts.other.readonly -> search_contacts       (otherContacts.search)
SCOPES = [
    "https://www.googleapis.com/auth/calendar.freebusy",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/contacts.other.readonly",
]


def load_credentials() -> Credentials:
    """Load token.json, refreshing the access token if it has expired."""
    token_path = settings.token_path
    if not token_path.exists():
        raise RuntimeError(
            f"{token_path.name} not found. Run `python -m scripts.google_auth` first."
        )

    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json())
        else:
            raise RuntimeError(
                "Google token is invalid or revoked. "
                "Run `python -m scripts.google_auth` again."
            )

    return creds


# A new service per call: the underlying httplib2 client is not thread-safe,
# and FastAPI runs sync endpoints in a thread pool.
def calendar_service():
    return build("calendar", "v3", credentials=load_credentials(), cache_discovery=False)


def gmail_service():
    return build("gmail", "v1", credentials=load_credentials(), cache_discovery=False)


def people_service():
    return build("people", "v1", credentials=load_credentials(), cache_discovery=False)