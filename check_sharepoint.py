import os, sys
import msal, requests
from dotenv import load_dotenv
 
load_dotenv()
tenant, client_id, host, site = (
    os.environ[k] for k in
    ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "SHAREPOINT_HOSTNAME", "SHAREPOINT_SITE")
)
# Delegated flow: a user signs in through the browser, so no client secret is used.
app = msal.PublicClientApplication(client_id, authority=f"https://login.microsoftonline.com/{tenant}")
token = app.acquire_token_interactive(scopes=["https://graph.microsoft.com/Sites.Selected"])
if "access_token" not in token:
    sys.exit("Sign-in failed: " + token.get("error_description", token.get("error", "unknown error")))
print("Granted scopes:", token.get("scope"))
 
headers = {"Authorization": "Bearer " + token["access_token"]}
graph = "https://graph.microsoft.com/v1.0"
r = requests.get(f"{graph}/sites/{host}:/sites/{site}", headers=headers, timeout=30)
print("Site lookup:", r.status_code)
print("Status Code:", r.status_code)
print("Error Response:", r.text)
r.raise_for_status()
 
site_id = r.json()["id"]
for lib in requests.get(f"{graph}/sites/{site_id}/drives", headers=headers, timeout=30).json()["value"]:
    print("Library:", lib["name"])
    items = requests.get(f"{graph}/drives/{lib['id']}/root/children", headers=headers, timeout=30).json().get("value", [])
    for item in items[:20]:
        print("   ", "[folder]" if "folder" in item else "[file]  ", item["name"])