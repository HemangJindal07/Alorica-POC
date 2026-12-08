"""
One-time SharePoint sign-in.

    python sharepoint_login.py

A browser window opens for you to sign in. The sign-in is saved to a token cache file
(data/sharepoint_token_cache.json) so the dashboard and the orchestrator can read from
SharePoint afterwards without a browser. Run it again if the dashboard says the
sign-in has expired.

Needs AZURE_TENANT_ID, AZURE_CLIENT_ID and SHAREPOINT_HOSTNAME in the .env file.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from ingestion import sharepoint  # noqa: E402


def main() -> None:
    try:
        claims = sharepoint.sign_in()
        print("Signed in as:", claims.get("preferred_username") or claims.get("name") or "(unknown account)")
        print("Sign-in saved to:", sharepoint.TOKEN_CACHE_PATH)

        # Quick check: read back what this sign-in can see.
        client = sharepoint.SharePointClient()
        site = os.environ.get("SHAREPOINT_SITE") or input("SharePoint site name (e.g. Alorica-POC): ").strip()
        print(f"\nSite: {site}")
        for library in client.libraries(site):
            print(f"  Library: {library['name']}")
            for item in client.children(library["id"])[:20]:
                print("     ", "[folder]" if "folder" in item else "[file]  ", item["name"])
    except sharepoint.SharePointError as exc:
        sys.exit(f"\n{exc}")


if __name__ == "__main__":
    main()