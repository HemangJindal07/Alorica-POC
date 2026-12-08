"""
SharePoint access through the Microsoft Graph API, signed in as a user (delegated).

How sign-in works
-----------------
Run  `python sharepoint_login.py`  once (from the project root). A browser window opens
for you to sign in, and the result is saved in a token cache file. After that the dashboard
and the orchestrator sign in silently from the cache, with no browser. The cache holds a
refresh token, so treat it like a password (it is git-ignored). If it ever expires, the
dashboard shows an error asking you to run the login script again.

Settings (environment variables or a .env file in the project root):
    AZURE_TENANT_ID       Directory (tenant) ID of the app registration
    AZURE_CLIENT_ID       Application (client) ID of the app registration
    SHAREPOINT_HOSTNAME   e.g. yourcompany.sharepoint.com
    SHAREPOINT_SITE       (optional) default site name offered in the onboarding form
    SHAREPOINT_LIBRARY    (optional) default library name offered in the onboarding form
"""

import hashlib
import os
import threading
from pathlib import Path
from urllib.parse import quote

import requests

from .database import PROJECT_ROOT

try:   # python-dotenv is optional: without it, settings must be real environment variables
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    pass

GRAPH_URL = "https://graph.microsoft.com/v1.0"
SCOPES = ["https://graph.microsoft.com/Sites.Selected"]
REQUIRED_SETTINGS = ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "SHAREPOINT_HOSTNAME")
TOKEN_CACHE_PATH = Path(os.environ.get("SHAREPOINT_TOKEN_CACHE", PROJECT_ROOT / "data" / "sharepoint_token_cache.json"))
SIGN_IN_HINT = "Run  python sharepoint_login.py  to sign in again."

# The library people see as "Shared Documents" is called "Documents" in Graph.
LIBRARY_ALIASES = {"shared documents": "documents"}

_token_lock = threading.Lock()


AUTH, UNAVAILABLE = "auth", "unavailable"


class SharePointError(Exception):
    """Any problem reaching or reading from SharePoint, with a message safe to show the analyst.

    kind is AUTH for sign-in / access problems (needs a person to fix them) or UNAVAILABLE
    for everything else (worth retrying).
    """

    def __init__(self, message: str, kind: str = UNAVAILABLE) -> None:
        super().__init__(message)
        self.kind = kind


def default_site() -> str:
    return os.environ.get("SHAREPOINT_SITE", "")


def default_library() -> str:
    return os.environ.get("SHAREPOINT_LIBRARY", "")


# --------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------
def _settings() -> dict:
    missing = [k for k in REQUIRED_SETTINGS if not os.environ.get(k)]
    if missing:
        raise SharePointError(
            f"SharePoint isn't configured (missing: {', '.join(missing)}). Add them to the .env file.", AUTH
        )
    return {k: os.environ[k] for k in REQUIRED_SETTINGS}


def _open_cache():
    import msal

    cache = msal.SerializableTokenCache()
    if TOKEN_CACHE_PATH.exists():
        cache.deserialize(TOKEN_CACHE_PATH.read_text(encoding="utf-8"))
    return cache


def _save_cache(cache) -> None:
    TOKEN_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_CACHE_PATH.write_text(cache.serialize(), encoding="utf-8")
    try:
        os.chmod(TOKEN_CACHE_PATH, 0o600)   # best effort (no effect on Windows)
    except OSError:
        pass


def _app(cfg: dict, cache):
    import msal

    return msal.PublicClientApplication(
        cfg["AZURE_CLIENT_ID"],
        authority=f"https://login.microsoftonline.com/{cfg['AZURE_TENANT_ID']}",
        token_cache=cache,
    )


def sign_in() -> dict:
    """Interactive browser sign-in (used by sharepoint_login.py). Saves the token cache."""
    cfg = _settings()
    with _token_lock:
        cache = _open_cache()
        result = _app(cfg, cache).acquire_token_interactive(scopes=SCOPES)
        if "access_token" not in result:
            reason = result.get("error_description") or result.get("error") or "unknown error"
            raise SharePointError(f"Sign-in failed: {reason.splitlines()[0]}")
        _save_cache(cache)
    return result.get("id_token_claims", {})


def _access_token() -> str:
    """A valid access token from the saved sign-in, refreshed silently when needed."""
    cfg = _settings()
    with _token_lock:
        cache = _open_cache()   # re-read every time: the dashboard and orchestrator share the file
        app = _app(cfg, cache)
        accounts = app.get_accounts()
        result = app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
        if cache.has_state_changed:
            _save_cache(cache)
    if not result or "access_token" not in result:
        raise SharePointError(f"SharePoint sign-in is missing or has expired. {SIGN_IN_HINT}", AUTH)
    return result["access_token"]


# --------------------------------------------------------------------------
# Graph client
# --------------------------------------------------------------------------
class SharePointClient:
    """Reads folders and files from SharePoint document libraries."""

    def __init__(self) -> None:
        self._host = _settings()["SHAREPOINT_HOSTNAME"]
        self._token = _access_token()
        self._sites: dict = {}
        self._drives: dict = {}

    def _get(self, url: str, not_found: str, stream: bool = False) -> requests.Response:
        try:
            resp = requests.get(
                url, headers={"Authorization": f"Bearer {self._token}"}, timeout=(10, 120), stream=stream
            )
        except requests.RequestException as exc:
            raise SharePointError(f"Couldn't reach SharePoint ({exc.__class__.__name__}).") from exc

        problem, kind = None, UNAVAILABLE
        if resp.status_code == 404:
            problem = not_found
        elif resp.status_code == 401:
            problem, kind = f"SharePoint rejected the sign-in. {SIGN_IN_HINT}", AUTH
        elif resp.status_code == 403:
            problem, kind = "SharePoint denied access. Ask IT to check the app's access to this site and library.", AUTH
        elif resp.status_code >= 400:
            problem = f"SharePoint returned an error (HTTP {resp.status_code}). Try again shortly."
        if problem:
            resp.close()
            raise SharePointError(problem, kind)
        return resp

    def site_id(self, site: str) -> str:
        if site not in self._sites:
            resp = self._get(
                f"{GRAPH_URL}/sites/{self._host}:/sites/{quote(site)}",
                not_found=f"SharePoint site “{site}” was not found.",
            )
            self._sites[site] = resp.json()["id"]
        return self._sites[site]

    def libraries(self, site: str) -> list:
        resp = self._get(f"{GRAPH_URL}/sites/{self.site_id(site)}/drives", not_found="No document libraries found.")
        return resp.json().get("value", [])

    def drive_id(self, site: str, library: str) -> str:
        key = (site, library.lower())
        if key not in self._drives:
            drives = self.libraries(site)
            wanted = LIBRARY_ALIASES.get(library.lower(), library.lower())
            drive = next((d for d in drives if d["name"].lower() == wanted), None)
            if drive is None:
                available = ", ".join(d["name"] for d in drives) or "none"
                raise SharePointError(
                    f"Document library “{library}” was not found on “{site}” (available: {available})."
                )
            self._drives[key] = drive["id"]
        return self._drives[key]

    def children(self, drive_id: str, subpath: str = "") -> list:
        """Everything directly inside a folder (files and folders), following paging."""
        if subpath:
            url = f"{GRAPH_URL}/drives/{drive_id}/root:/{quote(subpath)}:/children?$top=200"
        else:
            url = f"{GRAPH_URL}/drives/{drive_id}/root/children?$top=200"
        items = []
        while url:
            page = self._get(url, not_found=f"Folder “{subpath}” was not found.").json()
            items.extend(page.get("value", []))
            url = page.get("@odata.nextLink")
        return items

    def list_files(self, site: str, folder_path: str) -> list:
        """The files directly inside "<Library> / <folder> / <subfolder>" (subfolders are not entered).

        Each entry: {drive_id, id, name, size, key}. `key` identifies this exact version of
        the file, so an unchanged file doesn't have to be downloaded again.
        """
        parts = [p.strip() for p in folder_path.split("/") if p.strip()]
        if not parts:
            raise SharePointError("The SharePoint folder path is empty.")
        library, subpath = parts[0], "/".join(parts[1:])
        drive_id = self.drive_id(site, library)
        try:
            items = self.children(drive_id, subpath)
        except SharePointError as exc:
            if "was not found" in str(exc) and subpath:
                raise SharePointError(f"Folder “{folder_path}” was not found on “{site}”.", exc.kind) from exc
            raise
        return [
            {
                "drive_id": drive_id,
                "id": item["id"],
                "name": item["name"],
                "size": item.get("size"),
                "key": f"{item['id']}|{item.get('cTag') or item.get('eTag') or ''}",
            }
            for item in items
            if "file" in item
        ]

    def download(self, drive_id: str, item_id: str, destination: Path) -> str:
        """Download a file to `destination` and return its SHA-256."""
        resp = self._get(
            f"{GRAPH_URL}/drives/{drive_id}/items/{item_id}/content",
            not_found="The file is no longer in SharePoint.",
            stream=True,
        )
        digest = hashlib.sha256()
        try:
            with open(destination, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    digest.update(chunk)
                    fh.write(chunk)
        except requests.RequestException as exc:
            raise SharePointError(f"The download was interrupted ({exc.__class__.__name__}).") from exc
        finally:
            resp.close()
        return digest.hexdigest()