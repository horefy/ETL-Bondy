"""Service d'acces aux APIs Google (Drive, Sheets, Gmail) via OAuth 2.0.

Ce module permet de :
- Recuperer un jeton d'acces valide pour un compte Google (avec rafraichissement automatique).
- Appeler les APIs Google Drive, Google Sheets et Gmail au nom de l'utilisateur connecte.
"""
import base64
import hashlib
import json
import logging
import os
from datetime import timedelta
from urllib import error as url_error, parse, request as request_module

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils import timezone

from .domain_models import GoogleAccount, GoogleAccountStatus

logger = logging.getLogger(__name__)
TOKEN_PREFIX = "enc1:"

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_API = "https://www.googleapis.com/drive/v3/files"
GOOGLE_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{range}"
GOOGLE_GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"


def _decode(value):
    if value is None:
        return None
    try:
        if value.startswith(TOKEN_PREFIX):
            return _token_cipher().decrypt(value[len(TOKEN_PREFIX):].encode("ascii")).decode("utf-8")
        return base64.b64decode(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError):
        logger.warning("Echec du decodage du jeton Google stocke.")
        return None


def _encode(value):
    if value is None:
        return None
    encrypted = _token_cipher().encrypt(value.encode("utf-8")).decode("ascii")
    return f"{TOKEN_PREFIX}{encrypted}"


def _token_cipher():
    key = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _refresh_access_token(google_account):
    """Rafraichit le jeton d'acces Google a partir du refresh_token."""
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    refresh_token = _decode(google_account.encrypted_refresh_token)
    if not client_id or not client_secret or not refresh_token:
        logger.warning("Impossible de rafraichir le jeton Google : configuration ou refresh_token manquant.")
        return None

    payload = parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode()

    req = request_module.Request(GOOGLE_TOKEN_URL, data=payload, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with request_module.urlopen(req, timeout=15) as response:
            tokens = json.loads(response.read().decode("utf-8"))
    except (url_error.URLError, json.JSONDecodeError, KeyError) as error:
        logger.warning("Rafraichissement du jeton Google echoue: %s", error.__class__.__name__)
        google_account.status = GoogleAccountStatus.EXPIRED
        google_account.save(update_fields=["status"])
        return None

    access_token = tokens.get("access_token")
    expires_in = tokens.get("expires_in")
    if access_token:
        google_account.encrypted_access_token = _encode(access_token)
        update_fields = ["encrypted_access_token", "token_expires_at", "status"]
        if refresh_token and not google_account.encrypted_refresh_token.startswith(TOKEN_PREFIX):
            google_account.encrypted_refresh_token = _encode(refresh_token)
            update_fields.append("encrypted_refresh_token")
        if expires_in:
            google_account.token_expires_at = timezone.now() + timedelta(seconds=int(expires_in))
        if google_account.status != GoogleAccountStatus.ACTIVE:
            google_account.status = GoogleAccountStatus.ACTIVE
        google_account.save(update_fields=update_fields)
        return access_token
    return None


def get_valid_access_token(google_account):
    """Retourne un jeton d'acces Google valide, en le rafraichissant si necessaire."""
    if not google_account or google_account.status != GoogleAccountStatus.ACTIVE:
        return None

    access_token = _decode(google_account.encrypted_access_token)
    expires_at = google_account.token_expires_at
    update_fields = []
    if access_token and not google_account.encrypted_access_token.startswith(TOKEN_PREFIX):
        google_account.encrypted_access_token = _encode(access_token)
        update_fields.append("encrypted_access_token")
    refresh_token = _decode(google_account.encrypted_refresh_token)
    if refresh_token and not google_account.encrypted_refresh_token.startswith(TOKEN_PREFIX):
        google_account.encrypted_refresh_token = _encode(refresh_token)
        update_fields.append("encrypted_refresh_token")
    if update_fields:
        google_account.save(update_fields=update_fields)

    if access_token and expires_at and timezone.now() < expires_at - timedelta(seconds=60):
        return access_token

    return _refresh_access_token(google_account)


def _google_request(access_token, url, params=None):
    """Effectue une requete GET authentifiee vers une API Google."""
    headers = {"Authorization": f"Bearer {access_token}"}
    if params:
        url = f"{url}?{parse.urlencode(params)}"
    req = request_module.Request(url, headers=headers, method="GET")
    try:
        with request_module.urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except url_error.HTTPError as error:
        logger.error(
            "Erreur API Google %s (%s): HTTP %s",
            _google_endpoint_label(url),
            error.__class__.__name__,
            error.code,
        )
        return None
    except TimeoutError:
        logger.error(
            "Délai dépassé pendant la lecture de la réponse Google %s.",
            _google_endpoint_label(url),
        )
        return None
    except (url_error.URLError, json.JSONDecodeError) as error:
        logger.error(
            "Echec de requete API Google %s: %s",
            _google_endpoint_label(url),
            error.__class__.__name__,
        )
        return None


def _google_endpoint_label(url):
    parsed = parse.urlparse(url)
    if parsed.netloc == "www.googleapis.com" and parsed.path == "/drive/v3/files":
        return "Drive files.list"
    if parsed.netloc == "www.googleapis.com" and parsed.path.startswith("/drive/v3/files/"):
        return "Drive files.get"
    if parsed.netloc == "sheets.googleapis.com" and "/spreadsheets/" in parsed.path:
        return "Sheets spreadsheets"
    if parsed.netloc == "gmail.googleapis.com":
        return "Gmail API"
    return "Google API"


def list_drive_files(google_account, page_size=100, query=None, page_token=None, include_shared_drives=False):
    """Liste les fichiers Google Drive accessibles par le compte."""
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    params = {
        "pageSize": min(max(page_size, 1), 1000),
        "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,modifiedTime,driveId,parents,owners(emailAddress))",
    }
    if query:
        params["q"] = query
    if page_token:
        params["pageToken"] = page_token
    if include_shared_drives:
        params["includeItemsFromAllDrives"] = "true"
        params["supportsAllDrives"] = "true"
        params["corpora"] = "allDrives"
    return _google_request(access_token, GOOGLE_DRIVE_API, params)


def get_drive_file(google_account, file_id):
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    url = f"{GOOGLE_DRIVE_API}/{parse.quote(file_id, safe='')}"
    return _google_request(
        access_token,
        url,
        {
            "fields": "id,name,mimeType,driveId,parents,owners(emailAddress)",
            "supportsAllDrives": "true",
        },
    )


def download_drive_file(google_account, file_id):
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    params = parse.urlencode({"alt": "media", "supportsAllDrives": "true"})
    url = f"{GOOGLE_DRIVE_API}/{parse.quote(file_id, safe='')}?{params}"
    return _google_binary_request(access_token, url)


def read_sheet_values(google_account, spreadsheet_id, range_name):
    """Lit les valeurs d'une plage dans un Google Sheet."""
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    url = GOOGLE_SHEETS_API.format(
        spreadsheet_id=parse.quote(spreadsheet_id, safe=""),
        range=parse.quote(range_name, safe=""),
    )
    return _google_request(access_token, url)


def get_spreadsheet_metadata(google_account, spreadsheet_id):
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{parse.quote(spreadsheet_id, safe='')}"
    return _google_request(access_token, url, {"fields": "spreadsheetId,properties(title),sheets(properties(title,index))"})


def list_gmail_messages(google_account, max_results=100, query=None, page_token=None):
    """Liste les messages Gmail du compte connecte."""
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    params = {"maxResults": max_results}
    if query:
        params["q"] = query
    if page_token:
        params["pageToken"] = page_token
    return _google_request(access_token, GOOGLE_GMAIL_API, params)


def get_gmail_message(google_account, message_id):
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    url = f"{GOOGLE_GMAIL_API}/{parse.quote(message_id, safe='')}"
    return _google_request(access_token, url, {"format": "full"})


def get_gmail_attachment(google_account, message_id, attachment_id):
    access_token = get_valid_access_token(google_account)
    if not access_token:
        return None
    url = (
        f"{GOOGLE_GMAIL_API}/{parse.quote(message_id, safe='')}/attachments/"
        f"{parse.quote(attachment_id, safe='')}"
    )
    result = _google_request(access_token, url)
    if not result or not result.get("data"):
        return None
    try:
        return base64.urlsafe_b64decode(result["data"] + "===")
    except (ValueError, TypeError):
        logger.warning("Piece jointe Gmail invalide.")
        return None


def _google_binary_request(access_token, url):
    req = request_module.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    try:
        with request_module.urlopen(req, timeout=30) as response:
            return response.read()
    except url_error.HTTPError as error:
        logger.error(
            "Téléchargement Google %s refusé: HTTP %s",
            _google_endpoint_label(url),
            error.code,
        )
        return None
    except url_error.URLError as error:
        logger.error("Téléchargement Google impossible: %s", error.__class__.__name__)
        return None


def get_google_account_for_user(user):
    """Recupere le GoogleAccount associe a un utilisateur Django."""
    email = (user.email or "").strip().lower()
    if not email.endswith("@bondy.earth"):
        return None
    try:
        return GoogleAccount.objects.get(gmail_email=email, status=GoogleAccountStatus.ACTIVE)
    except GoogleAccount.DoesNotExist:
        return None