#https://console.developers.google.com/apis/api/people.googleapis.com/overview?project=385718966094

# Click Enable.

import requests
from googleapiclient.errors import HttpError

from backend.google_clients import load_credentials, people_service

creds = load_credentials()
info = requests.get("https://oauth2.googleapis.com/tokeninfo",
                    params={"access_token": creds.token}, timeout=10).json()
print("GRANTED SCOPES:", *info.get("scope", str(info)).split(), sep="\n  ")

service = people_service()
for label, resource in [("saved", service.people().searchContacts),
                        ("other", service.otherContacts().search)]:
    try:
        resource(query="", readMask="names,emailAddresses").execute()
        print(label, "OK")
    except HttpError as e:
        print(label, "FAILED:", e.status_code, e.content.decode())