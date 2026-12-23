"""Sign-in for the connector: OAuth 2.1 for exactly one person, with one password.

The MCP SDK serves the OAuth endpoints and checks PKCE; this file decides who gets in.
- Any client may register, but only with Claude's own callback, so a code can only ever go to Claude.
  A registration is a signed id, not a stored row, so strangers cannot fill the disk with them.
- /sign-in asks for the owner's password before a code exists.
- Tokens are random and stored as SHA-256 hashes. Refresh tokens rotate, and reusing an old one
  signs that connection out.
"""
import base64
import collections
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs

import anyio.to_thread
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
                                      RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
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
MAX_FORM_BYTES = 16 * 1024


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


class Store:
    """The connector's own state: a signing key, the password's hash and the hashes of live tokens."""

    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS tokens (
                hash TEXT PRIMARY KEY, kind TEXT NOT NULL, family TEXT NOT NULL, client_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL, rotated_at INTEGER);
        """)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES ('signing_key', ?)", (secrets.token_bytes(32),))
        self.signing_key = self._meta("signing_key")

    def _meta(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row and row[0]

    def set_password(self, password):
        """Saves the password and ends every existing sign-in."""
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"use at least {MIN_PASSWORD} characters")
        salt = secrets.token_bytes(16)
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('password', ?)", (salt + _scrypt(password, salt),))
        self.db.execute("DELETE FROM tokens")
        self.db.execute("COMMIT")

    def password_record(self):
        return self._meta("password")

    def add_token(self, token, kind, family, client_id, ttl):
        self.db.execute("DELETE FROM tokens WHERE expires_at < ?", (int(time.time()),))
        self.db.execute("INSERT INTO tokens VALUES (?, ?, ?, ?, ?, NULL)",
                        (_hash(token), kind, family, client_id, int(time.time()) + ttl))

    def token(self, token, kind):
        """(family, client_id, expires_at, rotated_at) of a live token, or None."""
        return self.db.execute("SELECT family, client_id, expires_at, rotated_at FROM tokens "
                               "WHERE hash = ? AND kind = ? AND expires_at >= ?",
                               (_hash(token), kind, int(time.time()))).fetchone()

    def mark_rotated(self, token):
        self.db.execute("UPDATE tokens SET rotated_at = ? WHERE hash = ? AND rotated_at IS NULL",
                        (int(time.time()), _hash(token)))

    def revoke_family(self, family):
        self.db.execute("DELETE FROM tokens WHERE family = ?", (family,))


class OwnerAuth:
    """The MCP SDK's OAuthAuthorizationServerProvider, plus the /sign-in page."""

    def __init__(self, store, public_url, log):
        self.store = store
        self.public_url = public_url
        self.resource = public_url + "/mcp"
        self.log = log
        self.codes = {}
        self.failures = collections.deque()

    # ------------------------------------------------------------- signed values

    def _sign(self, purpose, text):
        digest = hmac.new(self.store.signing_key, f"{purpose}:{text}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")

    def _seal(self, data):
        text = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
        return f"{text}.{self._sign('request', text)}"

    def _unseal(self, sealed):
        text, _, sig = sealed.partition(".")
        if not hmac.compare_digest(sig.encode(), self._sign("request", text).encode()):
            return None
        data = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        return data if data["exp"] >= time.time() else None

    # ------------------------------------------------------------- clients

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
        sealed = self._seal({"exp": time.time() + REQUEST_TTL, "client_id": client.client_id,
                             "params": params.model_dump(mode="json")})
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
        pending = self._unseal(sealed)
        if not pending:
            return _page("<p>This sign-in has expired. Go back to Claude and press Connect again.</p>", 400)
        if request.method == "GET":
            return _form(sealed)
        if self._locked():
            self.log.warning("sign-in refused: too many wrong passwords")
            return _form(sealed, "Too many wrong passwords. Wait five minutes and try again.", 429)
        if not await self._password_ok(form.get("password", [""])[0]):
            self.log.warning("sign-in refused: wrong password")
            return _form(sealed, "That password is not right.", 401)
        params = AuthorizationParams.model_validate(pending["params"])
        code = secrets.token_urlsafe(32)
        self.codes = {k: v for k, v in self.codes.items() if v.expires_at > time.time()}
        self.codes[code] = AuthorizationCode(
            code=code, scopes=[SCOPE], expires_at=time.time() + CODE_TTL, client_id=pending["client_id"],
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=self.resource)
        self.log.info("signed in")
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                                status_code=303, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------- tokens

    def _issue(self, client_id, family):
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.store.add_token(access, "access", family, client_id, ACCESS_TTL)
        self.store.add_token(refresh, "refresh", family, client_id, REFRESH_TTL)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh, scope=SCOPE)

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        if not self.codes.pop(authorization_code.code, None):
            raise TokenError("invalid_grant", "authorization code was already used")
        return self._issue(client.client_id, secrets.token_hex(16))

    async def load_refresh_token(self, client, refresh_token):
        row = self.store.token(refresh_token, "refresh")
        if not row or row[1] != client.client_id:
            return None
        family, client_id, expires_at, rotated_at = row
        if rotated_at and rotated_at < time.time() - ROTATION_GRACE:
            self.log.warning("an old refresh token was used again; that connection is signed out")
            self.store.revoke_family(family)
            return None
        return RefreshToken(token=refresh_token, client_id=client_id, scopes=[SCOPE], expires_at=expires_at)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        row = self.store.token(refresh_token.token, "refresh")
        if not row:
            raise TokenError("invalid_grant", "refresh token does not exist")
        self.store.mark_rotated(refresh_token.token)
        return self._issue(client.client_id, row[0])

    async def load_access_token(self, token):
        row = self.store.token(token, "access")
        return row and AccessToken(token=token, client_id=row[1], scopes=[SCOPE], expires_at=row[2],
                                   resource=self.resource, subject="owner")

    async def revoke_token(self, token):
        row = self.store.token(token.token, "access") or self.store.token(token.token, "refresh")
        if row:
            self.store.revoke_family(row[0])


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
body { max-width: 24rem; margin: 15vh auto; padding: 0 1.25rem; }
h1 { font-size: 1.25rem; }
input, button { font: inherit; width: 100%; box-sizing: border-box; padding: .6rem .75rem; margin-top: .5rem; }
.error { color: light-dark(#b00020, #ff8a80); }
"""


def _page(body, status=200):
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
                        f'content="width=device-width"><title>Jira connector</title><style>{_STYLE}</style>'
                        f"<h1>Jira connector</h1>{body}</html>", status, _HEADERS)


def _form(sealed, error=None, status=200):
    return _page((f'<p class="error" role="alert">{html.escape(error)}</p>' if error else "") + f"""
<p>Claude (claude.ai) is asking to read the Jira issues of every account on this server. It cannot change anything.</p>
<p>Continue only if you just pressed Connect in your own Claude settings.</p>
<form method="post" action="/sign-in">
<input type="hidden" name="request" value="{html.escape(sealed)}">
<input type="text" name="username" value="jira-connector" autocomplete="username" hidden>
<label>Connector password
<input type="password" name="password" autocomplete="current-password" required autofocus></label>
<button>Allow Claude to read</button>
</form>""", status)
