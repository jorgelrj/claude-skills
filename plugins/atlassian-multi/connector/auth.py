"""Sign-in for the connector: OAuth 2.1 for exactly one person, with one password.

The MCP SDK serves the OAuth endpoints and checks PKCE; this file decides who gets in and what a token is.
- Any client may register, but only with Claude's own callback, so a code can only ever go to Claude.
  A registration is a signed id, not a stored row, so strangers cannot fill the disk with them.
- /sign-in asks for the owner's password and the Atlassian accounts before a code exists.
- The accounts, API tokens included, are never stored here. They are encrypted into the access and refresh
  tokens, which Claude keeps and sends back; this server keeps only the key. The database holds the
  password's hash and the ids that rotation and signing out need.
"""
import asyncio
import base64
import collections
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs

import anyio.to_thread
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
                                      RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import Field
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
SCOPE = "jira.read"
MIN_PASSWORD = 14

REQUEST_TTL = 10 * 60
CODE_TTL = 2 * 60
ACCESS_TTL = 60 * 60
REFRESH_TTL = 90 * 24 * 60 * 60
# Claude may repeat a refresh whose answer it never got; within this window the old token still works.
ROTATION_GRACE = 2 * 60
MAX_FAILURES, FAILURE_WINDOW = 5, 5 * 60
MAX_FORM_BYTES = 32 * 1024
# A token travels in a request header on every call. Past about this size proxies start refusing it.
MAX_TOKEN_CHARS = 8 * 1024


def _scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


class Vault:
    """Encrypts what Claude carries for us (AES-256-GCM), with a key kept in a file of its own."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.exists():
            self.new_key()

    def new_key(self):
        """Replaces the key, which makes every token given out so far unreadable."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)  # mkstemp makes it 0600
        with os.fdopen(fd, "wb") as f:
            f.write(AESGCM.generate_key(256))
        os.replace(tmp, self.path)

    def _cipher(self):
        return AESGCM(self.path.read_bytes())  # read each time, so a new key works at once

    def seal(self, kind, data, ttl):
        nonce = secrets.token_bytes(12)
        text = json.dumps({**data, "exp": int(time.time()) + ttl}, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(nonce + self._cipher().encrypt(nonce, text, kind.encode())).decode().rstrip("=")

    def open(self, kind, sealed):
        """The data sealed as this kind, or None when it is not ours, altered, of another kind or expired."""
        try:
            raw = base64.urlsafe_b64decode(sealed.encode() + b"=" * (-len(sealed) % 4))
            data = json.loads(self._cipher().decrypt(raw[:12], raw[12:], kind.encode()))
        except (ValueError, InvalidTag):
            return None
        return data if data["exp"] >= time.time() else None


class Store:
    """The connector's own state: a signing key, the password's hash and which refresh tokens are live."""

    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS refresh (
                id TEXT PRIMARY KEY, connection TEXT NOT NULL, expires_at INTEGER NOT NULL, rotated_at INTEGER);
        """)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES ('signing_key', ?)", (secrets.token_bytes(32),))
        self.signing_key = self._meta("signing_key")

    def _meta(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row and row[0]

    def set_password(self, password):
        """Saves the password and ends every existing connection."""
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"use at least {MIN_PASSWORD} characters")
        salt = secrets.token_bytes(16)
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('password', ?)", (salt + _scrypt(password, salt),))
        self.db.execute("DELETE FROM refresh")
        self.db.execute("COMMIT")

    def password_record(self):
        return self._meta("password")

    def add_refresh(self, connection):
        """Records a new refresh token for a connection and returns its id."""
        now, refresh_id = int(time.time()), secrets.token_hex(16)
        self.db.execute("DELETE FROM refresh WHERE expires_at < ?", (now,))
        self.db.execute("INSERT INTO refresh VALUES (?, ?, ?, NULL)", (refresh_id, connection, now + REFRESH_TTL))
        return refresh_id

    def rotated_at(self, refresh_id):
        """(when it was swapped for a new one, or None,) of a live refresh token; None if it is not live."""
        return self.db.execute("SELECT rotated_at FROM refresh WHERE id = ? AND expires_at >= ?",
                               (refresh_id, int(time.time()))).fetchone()

    def mark_rotated(self, refresh_id):
        self.db.execute("UPDATE refresh SET rotated_at = ? WHERE id = ? AND rotated_at IS NULL",
                        (int(time.time()), refresh_id))

    def is_connected(self, connection):
        return bool(self.db.execute("SELECT 1 FROM refresh WHERE connection = ? AND expires_at >= ? LIMIT 1",
                                    (connection, int(time.time()))).fetchone())

    def disconnect(self, connection):
        self.db.execute("DELETE FROM refresh WHERE connection = ?", (connection,))


# The SDK hands these back to us; repr=False keeps the accounts out of anything that prints them.
class CodeWithAccounts(AuthorizationCode):
    accounts: list = Field(repr=False)


class AccessWithAccounts(AccessToken):
    accounts: list = Field(repr=False)


class RefreshWithAccounts(RefreshToken):
    accounts: list = Field(repr=False)
    connection: str
    refresh_id: str


class OwnerAuth:
    """The MCP SDK's OAuthAuthorizationServerProvider, plus the /sign-in page."""

    def __init__(self, store, vault, public_url, check_accounts, log):
        """check_accounts(text) turns what the owner pasted into ([account, ...], [problem, ...])."""
        self.store = store
        self.vault = vault
        self.check_accounts = check_accounts
        self.public_url = public_url
        self.resource = public_url + "/mcp"
        self.log = log
        self.codes = {}
        self.failures = collections.deque()

    # ------------------------------------------------------------- clients

    def _sign(self, purpose, text):
        digest = hmac.new(self.store.signing_key, f"{purpose}:{text}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")

    def _client(self, client_id, method):
        return OAuthClientInformationFull(
            client_id=client_id,
            client_secret=None if method == "none" else self._sign("client-secret", client_id),
            client_secret_expires_at=None if method == "none" else 0,
            redirect_uris=[CLAUDE_CALLBACK], token_endpoint_auth_method=method, scope=SCOPE)

    async def register_client(self, client_info):
        if [str(u) for u in client_info.redirect_uris or []] != [CLAUDE_CALLBACK]:
            raise RegistrationError("invalid_redirect_uri", f"this server only signs in Claude ({CLAUDE_CALLBACK})")
        method = client_info.token_endpoint_auth_method
        stem = f"{secrets.token_urlsafe(12)}.{method}"
        client = self._client(f"{stem}.{self._sign('client', stem)}", method)
        # The SDK sends back this same object, so the id and secret it made up are replaced here.
        client_info.client_id, client_info.client_secret = client.client_id, client.client_secret
        client_info.scope = SCOPE

    async def get_client(self, client_id):
        stem, _, sig = client_id.rpartition(".")
        if not hmac.compare_digest(sig.encode(), self._sign("client", stem).encode()):
            return None
        return self._client(client_id, stem.rpartition(".")[2])

    # ------------------------------------------------------------- authorize and sign in

    async def authorize(self, client, params: AuthorizationParams):
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError("invalid_target", "that is not this server's address")
        sealed = self.vault.seal("request", {"client_id": client.client_id, "params": params.model_dump(mode="json")},
                                 REQUEST_TTL)
        return f"{self.public_url}/sign-in?request={sealed}"

    def _locked(self):
        while self.failures and self.failures[0] < time.time() - FAILURE_WINDOW:
            self.failures.popleft()
        return len(self.failures) >= MAX_FAILURES

    async def _password_ok(self, password):
        record = self.store.password_record()
        if not record:
            return False
        # Counted before the slow hash, so parallel guesses cannot slip past the limit.
        self.failures.append(time.time())
        given = await anyio.to_thread.run_sync(_scrypt, password, record[:16])
        if not hmac.compare_digest(given, record[16:]):
            return False
        self.failures.clear()
        return True

    async def sign_in(self, request: Request) -> Response:
        if request.method == "GET":
            sealed = request.query_params.get("request", "")
            form = {}
        else:
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > MAX_FORM_BYTES:
                    return _page("<p>That form is too large.</p>", 413)
            form = parse_qs(raw.decode("utf-8", errors="replace"))
            sealed = form.get("request", [""])[0]
        pending = self.vault.open("request", sealed)
        if not pending:
            return _page("<p>This sign-in has expired. Go back to Claude and press Connect again.</p>", 400)
        if request.method == "GET":
            return _form(sealed)
        if self._locked():
            self.log.warning("sign-in refused: too many wrong passwords")
            return _form(sealed, "Too many wrong passwords. Wait five minutes and try again.", status=429)
        if not await self._password_ok(form.get("password", [""])[0]):
            self.log.warning("sign-in refused: wrong password")
            return _form(sealed, "That password is not right. Paste the lines again too.", status=401)
        accounts, problems = await anyio.to_thread.run_sync(self.check_accounts, form.get("accounts", [""])[0])
        if not problems and len(self._access(pending["client_id"], "0" * 32, accounts)) > MAX_TOKEN_CHARS:
            problems = ["That is more companies than one connection can carry. Leave some out."]
        if problems:
            return _form(sealed, *problems, "Nothing was saved, so paste all the lines again.", status=422)
        params = AuthorizationParams.model_validate(pending["params"])
        code = secrets.token_urlsafe(32)
        # In memory for the moment it takes Claude to trade the code, two minutes at most, and nowhere else.
        asyncio.get_running_loop().call_later(CODE_TTL, self.codes.pop, code, None)
        self.codes[code] = CodeWithAccounts(
            accounts=accounts, code=code, scopes=[SCOPE], expires_at=time.time() + CODE_TTL, client_id=pending["client_id"],
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=self.resource)
        self.log.info("signed in with %d account(s)", len(accounts))
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                                status_code=303, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------- tokens

    def _access(self, client_id, connection, accounts):
        return self.vault.seal("access", {"client": client_id, "connection": connection, "accounts": accounts}, ACCESS_TTL)

    def _issue(self, client_id, connection, accounts):
        refresh = {"client": client_id, "connection": connection, "accounts": accounts, "id": self.store.add_refresh(connection)}
        return OAuthToken(access_token=self._access(client_id, connection, accounts), token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=self.vault.seal("refresh", refresh, REFRESH_TTL), scope=SCOPE)

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        if not self.codes.pop(authorization_code.code, None):
            raise TokenError("invalid_grant", "authorization code was already used")
        return self._issue(client.client_id, secrets.token_hex(16), authorization_code.accounts)

    async def load_refresh_token(self, client, refresh_token):
        data = self.vault.open("refresh", refresh_token)
        live = data and data["client"] == client.client_id and self.store.rotated_at(data["id"])
        if not live:
            return None
        if live[0] and live[0] < time.time() - ROTATION_GRACE:
            self.log.warning("an old refresh token was used again; that connection is signed out")
            self.store.disconnect(data["connection"])
            return None
        return RefreshWithAccounts(token=refresh_token, client_id=data["client"], scopes=[SCOPE], expires_at=data["exp"],
                                   accounts=data["accounts"], connection=data["connection"], refresh_id=data["id"])

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        self.store.mark_rotated(refresh_token.refresh_id)
        return self._issue(client.client_id, refresh_token.connection, refresh_token.accounts)

    async def load_access_token(self, token):
        data = self.vault.open("access", token)
        if not data or not self.store.is_connected(data["connection"]):
            return None
        return AccessWithAccounts(token=token, client_id=data["client"], scopes=[SCOPE], expires_at=data["exp"],
                                  resource=self.resource, subject="owner", accounts=data["accounts"])

    async def revoke_token(self, token):
        data = self.vault.open("access", token.token) or self.vault.open("refresh", token.token)
        if data:
            self.store.disconnect(data["connection"])


# --------------------------------------------------------------------------- pages

# form-action also covers where the form's answer redirects to, so Claude has to be on it.
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://claude.ai; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
_STYLE = """
:root { color-scheme: light dark; font: 16px/1.5 system-ui, sans-serif; }
body { max-width: 36rem; margin: 10vh auto; padding: 0 1.25rem; }
h1 { font-size: 1.25rem; }
input, textarea, button { font: inherit; width: 100%; box-sizing: border-box; padding: .6rem .75rem; margin-top: .5rem; }
label { display: block; margin-top: 1rem; }
textarea { font: 14px/1.5 ui-monospace, monospace; }
code { font-size: .9em; }
.error { color: light-dark(#b00020, #ff8a80); }
"""


def _page(body, status=200):
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
                        f'content="width=device-width"><title>Jira connector</title><style>{_STYLE}</style>'
                        f"<h1>Jira connector</h1>{body}</html>", status, _HEADERS)


def _form(sealed, *errors, status=200):
    # Nothing typed is ever put back into the page. spellcheck is off because browsers may send that text away.
    return _page("".join(f'<p class="error" role="alert">{html.escape(e)}</p>' for e in errors) + f"""
<p>Claude (claude.ai) is asking to read the Jira issues of the companies you list below. It cannot change anything.</p>
<p>Continue only if you just pressed Connect in your own Claude settings.</p>
<form method="post" action="/sign-in" autocomplete="off">
<input type="hidden" name="request" value="{html.escape(sealed)}">
<input type="text" name="username" value="jira-connector" autocomplete="username" hidden>
<label>Connector password
<input type="password" name="password" autocomplete="current-password" required autofocus></label>
<label>Companies, one per line: <code>name site email api-token</code>
<textarea name="accounts" rows="6" required autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
placeholder="acme acme.atlassian.net me@acme.com ATATT3x..."></textarea></label>
<p>The tokens are encrypted and handed to Claude to keep. This server does not store them.</p>
<button>Allow Claude to read</button>
</form>""", status)
