"""End-to-end tests: a real connector on localhost, two fake Jira sites, and Claude's side of the sign-in.

Run: python -m unittest discover -s plugins/atlassian-multi/connector/tests -v
"""
import base64
import hashlib
import http.client
import json
import logging
import os
import re
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import auth  # noqa: E402
import server  # noqa: E402

PASSWORD = "correct horse battery"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
TOKENS = {"work": "work-secret-token", "client": "client-secret-token"}


class FakeJira:
    """Just enough of Jira Cloud's REST API, with a login of its own; records what it was asked."""

    def __init__(self, email, token, projects, me):
        self.projects, self.me, self.requests, self.broken = projects, me, [], None
        self.auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
                u = urlparse(self.path)
                site.requests.append((self.command, u.path, body))
                if self.headers.get("Authorization") != site.auth:
                    status, payload = 401, {"errorMessages": ["Client must be authenticated"]}
                elif site.broken:
                    status, payload = site.broken
                else:
                    status, payload = site.route(self.command, u.path, parse_qs(u.query), body)
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def issue(self, n):
        return {"key": f"{self.projects[0]}-{n}", "fields": {
            "summary": f"Issue {n}\nof {self.me}", "status": {"name": "In Progress"}, "issuetype": {"name": "Bug"},
            "priority": {"name": "High"}, "assignee": {"displayName": self.me}, "reporter": {"displayName": "Bob"},
            "labels": ["api"], "description": "h2. Steps", "created": "2026-12-01T09:00:00.000-0300",
            "updated": "2026-12-20T10:11:12.000-0300", "duedate": "2026-12-30"}}

    def route(self, method, path, q, body):
        if path == "/rest/api/2/myself":
            return 200, {"displayName": self.me}
        if path == "/rest/api/2/project/search":
            return 200, {"isLast": True, "values": [{"key": k} for k in self.projects]}
        if path == "/wiki/api/v2/spaces":
            return 200, {"results": []}
        if (method, path) == ("POST", server.SEARCH_PATH):
            n = min(3, body["maxResults"])
            return 200, {"issues": [self.issue(i) for i in range(1, n + 1)], "isLast": n == 3}
        if re.fullmatch(r"/rest/api/2/issue/[A-Z]+-\d+", path):
            return 200, self.issue(path.rsplit("-", 1)[1])
        if path.endswith("/comment"):
            newest_first = [{"id": str(i), "author": {"displayName": "Ann"}, "created": "t", "body": f"comment {i}"}
                            for i in range(5, 0, -1)]
            assert q["orderBy"] == ["-created"]
            return 200, {"total": 5, "comments": newest_first[:int(q["maxResults"][0])]}
        return 404, {"errorMessages": ["no such thing"]}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.sites = {"work": FakeJira("me@work.com", TOKENS["work"], ["DB", "RM"], "Me at Work"),
                      "client": FakeJira("me@client.com", TOKENS["client"], ["CL"], "Me at Client")}
        self.write_accounts()
        os.environ["ATL_CONFIG"] = str(self.dir / "accounts.json")
        server._live_projects.clear()
        server._reindexed_at = float("-inf")

        self.logs = []
        handler = logging.Handler()
        handler.emit = lambda r: self.logs.append(handler.format(r))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger().removeHandler, handler)

        self.store = auth.Store(self.dir / "state" / "connector.db")
        self.addCleanup(self.store.db.close)
        self.store.set_password(PASSWORD)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.uv = uvicorn.Server(uvicorn.Config(server.build_app(self.url, self.store), port=self.port, log_config=None,
                                                access_log=False))
        thread = threading.Thread(target=self.uv.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, self.uv, "should_exit", True)
        deadline = time.time() + 10
        while not self.uv.started and time.time() < deadline:
            time.sleep(0.01)

    def write_accounts(self, **changes):
        accts = {a: {"site": s.url, "email": f"me@{a}.com", "token": TOKENS[a], "projects": list(s.projects), "spaces": []}
                 for a, s in self.sites.items()}
        for alias, change in changes.items():
            accts[alias].update(change)
        (self.dir / "accounts.json").write_text(json.dumps({"accounts": accts}))

    # ---- HTTP, with no redirect following

    def http(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        self.addCleanup(c.close)
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        text = r.read().decode()
        return r.status, r.headers, json.loads(text) if "json" in (r.headers["Content-Type"] or "") and text else text

    def form(self, path, **fields):
        return self.http("POST", path, urlencode(fields), {"Content-Type": "application/x-www-form-urlencoded"})

    # ---- Claude's side of the sign-in

    def register(self, redirect=auth.CLAUDE_CALLBACK, method="none"):
        return self.http("POST", "/register", json.dumps({
            "client_name": "Claude", "redirect_uris": [redirect], "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}),
            {"Content-Type": "application/json"})

    def authorize(self, client_id, **extra):
        q = {"response_type": "code", "client_id": client_id, "redirect_uri": auth.CLAUDE_CALLBACK, "state": "st",
             "code_challenge": CHALLENGE, "code_challenge_method": "S256", "resource": self.url + "/mcp", **extra}
        return self.http("GET", "/authorize?" + urlencode(q))

    def pending(self, client_id):
        location = self.authorize(client_id)[1]["Location"]
        self.assertTrue(location.startswith(self.url + "/sign-in?request="), location)
        return parse_qs(urlparse(location).query)["request"][0]

    def code(self, client_id):
        status, headers, _ = self.form("/sign-in", request=self.pending(client_id), password=PASSWORD)
        self.assertEqual(status, 303)
        self.assertTrue(headers["Location"].startswith(auth.CLAUDE_CALLBACK + "?"))
        q = parse_qs(urlparse(headers["Location"]).query)
        self.assertEqual(q["state"], ["st"])
        return q["code"][0]

    def trade(self, client_id, code, **extra):
        return self.form("/token", **{"grant_type": "authorization_code", "code": code, "client_id": client_id,
                                      "redirect_uri": auth.CLAUDE_CALLBACK, "code_verifier": VERIFIER, **extra})

    def refresh(self, client_id, token):
        return self.form("/token", grant_type="refresh_token", client_id=client_id, refresh_token=token)

    def connect(self):
        client_id = self.register()[2]["client_id"]
        status, _, tokens = self.trade(client_id, self.code(client_id))
        self.assertEqual(status, 200)
        return client_id, tokens

    def rpc(self, method, params=None, token=None, **headers):
        return self.http("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
                         {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                          "MCP-Protocol-Version": "2025-11-25", **({"Authorization": f"Bearer {token}"} if token else {}),
                          **headers})

    def call(self, tool, **args):
        """(text, is_error) of a tool call from a signed-in Claude."""
        if not hasattr(self, "access"):
            self.access = self.connect()[1]["access_token"]
        status, _, r = self.rpc("tools/call", {"name": tool, "arguments": args}, self.access)
        self.assertEqual(status, 200, r)
        text = "".join(c["text"] for c in r["result"]["content"])
        for secret in TOKENS.values():
            self.assertNotIn(secret, text)
        return text, r["result"].get("isError", False)


class SignIn(Case):
    def test_nothing_is_served_without_a_token(self):
        for token in (None, "made-up"):
            for method in ("tools/list", "tools/call", "initialize"):
                status, headers, _ = self.rpc(method, {"name": "list_accounts", "arguments": {}}, token)
                self.assertEqual(status, 401)
                self.assertIn(f'resource_metadata="{self.url}/.well-known/oauth-protected-resource/mcp"',
                              headers["WWW-Authenticate"])
        self.assertEqual([s.requests for s in self.sites.values()], [[], []])

    def test_discovery_says_what_claude_needs(self):
        _, _, resource = self.http("GET", "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(resource["resource"], self.url + "/mcp")
        self.assertEqual(resource["authorization_servers"], [self.url])
        _, _, meta = self.http("GET", "/.well-known/oauth-authorization-server")
        self.assertEqual(meta["issuer"], self.url)
        self.assertEqual(meta["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(meta["registration_endpoint"], self.url + "/register")

    def test_only_claudes_callback_can_register(self):
        for uri in ("https://evil.example/cb", "https://claude.ai.evil.example/api/mcp/auth_callback",
                    "http://localhost:3118/callback", "https://claude.ai/other"):
            status, _, r = self.register(uri)
            self.assertEqual((status, r["error"]), (400, "invalid_redirect_uri"), uri)

    def test_a_registration_survives_a_restart_and_cannot_be_forged(self):
        client_id = self.register()[2]["client_id"]
        self.assertEqual(self.authorize(client_id)[0], 302)
        self.assertEqual(self.authorize(client_id[:-1] + ("A" if client_id[-1] != "A" else "B"))[0], 400)
        again = auth.OwnerAuth(auth.Store(self.dir / "state" / "connector.db"), self.url, server.log)
        self.addCleanup(again.store.db.close)
        import asyncio
        self.assertEqual(asyncio.run(again.get_client(client_id)).client_id, client_id)

    def test_a_client_with_a_secret_must_use_it(self):
        client = self.register(method="client_secret_post")[2]
        code = self.code(client["client_id"])
        self.assertEqual(self.trade(client["client_id"], code)[0], 401)
        self.assertEqual(self.trade(client["client_id"], code, client_secret="wrong")[0], 401)
        self.assertEqual(self.trade(client["client_id"], code, client_secret=client["client_secret"])[0], 200)

    def test_the_password_is_required(self):
        sealed = self.pending(self.register()[2]["client_id"])
        status, headers, page = self.http("GET", "/sign-in?" + urlencode({"request": sealed}))
        self.assertEqual(status, 200)
        self.assertIn("Allow Claude to read", page)
        self.assertIn("form-action 'self' https://claude.ai", headers["Content-Security-Policy"])
        for fields in ({}, {"password": ""}, {"password": PASSWORD + "x"}):
            status, headers, _ = self.form("/sign-in", request=sealed, **fields)
            self.assertEqual((status, headers["Location"]), (401, None))

    def test_guessing_is_stopped_even_for_the_right_password(self):
        sealed = self.pending(self.register()[2]["client_id"])
        for _ in range(auth.MAX_FAILURES):
            self.assertEqual(self.form("/sign-in", request=sealed, password="wrong")[0], 401)
        self.assertEqual(self.form("/sign-in", request=sealed, password=PASSWORD)[0], 429)

    def test_a_made_up_or_expired_request_is_refused(self):
        sealed = self.pending(self.register()[2]["client_id"])
        text, sig = sealed.split(".")
        for bad in ("", "x", "x.y", text + "." + sig[::-1], text[:-2] + "." + sig):
            self.assertEqual(self.form("/sign-in", request=bad, password=PASSWORD)[0], 400, bad)
        real, auth.time.time = auth.time.time, lambda: real() + auth.REQUEST_TTL + 1
        try:
            self.assertEqual(self.form("/sign-in", request=sealed, password=PASSWORD)[0], 400)
        finally:
            auth.time.time = real

    def test_another_servers_address_is_refused(self):
        _, headers, _ = self.authorize(self.register()[2]["client_id"], resource="https://other.example/mcp")
        self.assertIn("error=invalid_target", headers["Location"])

    def test_a_code_works_once_and_only_with_its_verifier(self):
        client_id = self.register()[2]["client_id"]
        code = self.code(client_id)
        self.assertEqual(self.trade(client_id, code, code_verifier="w" * 64)[2]["error"], "invalid_grant")
        self.assertEqual(self.trade(client_id, code)[0], 200)
        self.assertEqual(self.trade(client_id, code)[2]["error"], "invalid_grant")
        other = self.register()[2]["client_id"]
        self.assertEqual(self.trade(other, self.code(client_id))[2]["error"], "invalid_grant")

    def test_refresh_rotates_and_a_replay_signs_out(self):
        client_id, first = self.connect()
        status, _, second = self.refresh(client_id, first["refresh_token"])
        self.assertEqual(status, 200)
        self.assertNotEqual(second["refresh_token"], first["refresh_token"])
        self.assertEqual(self.rpc("tools/list", token=second["access_token"])[0], 200)
        # Claude may ask again when the first answer got lost.
        self.assertEqual(self.refresh(client_id, first["refresh_token"])[0], 200)
        self.store.db.execute("UPDATE tokens SET rotated_at = rotated_at - ?", (auth.ROTATION_GRACE + 1,))
        self.assertEqual(self.refresh(client_id, first["refresh_token"])[2]["error"], "invalid_grant")
        self.assertEqual(self.refresh(client_id, second["refresh_token"])[2]["error"], "invalid_grant")
        self.assertEqual(self.rpc("tools/list", token=second["access_token"])[0], 401)

    def test_tokens_expire_and_a_refresh_token_is_no_access_token(self):
        _, tokens = self.connect()
        self.assertEqual(self.rpc("tools/list", token=tokens["refresh_token"])[0], 401)
        self.store.db.execute("UPDATE tokens SET expires_at = 1")
        self.assertEqual(self.rpc("tools/list", token=tokens["access_token"])[0], 401)

    def test_a_new_password_signs_everything_out(self):
        client_id, tokens = self.connect()
        auth.Store(self.dir / "state" / "connector.db").set_password("another long password")  # as the CLI does
        self.assertEqual(self.rpc("tools/list", token=tokens["access_token"])[0], 401)
        self.assertEqual(self.refresh(client_id, tokens["refresh_token"])[2]["error"], "invalid_grant")
        self.assertEqual(self.form("/sign-in", request=self.pending(client_id), password=PASSWORD)[0], 401)

    def test_nothing_secret_is_readable_on_disk_or_in_the_log(self):
        _, tokens = self.connect()
        self.call("list_accounts", check=True)
        self.write_accounts(client={"token": "client-expired-token"})
        self.call("my_issues")
        db = self.dir / "state" / "connector.db"
        self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)
        everything = db.read_bytes().decode("latin-1") + "\n".join(self.logs)
        self.assertTrue("search_all_accounts took" in everything, "tool calls are logged by name")
        for secret in (tokens["access_token"], tokens["refresh_token"], PASSWORD, "client-expired-token", *TOKENS.values()):
            for form in (secret, base64.b64encode(f"me@client.com:{secret}".encode()).decode()):
                self.assertFalse(form in everything, f"{secret} leaked")

    def test_it_will_not_start_open(self):
        empty = auth.Store(self.dir / "empty" / "connector.db")
        self.addCleanup(empty.db.close)
        with self.assertRaisesRegex(ValueError, "no sign-in password"):
            server.build_app("https://jira.example.com", empty)
        for url in ("", "http://jira.example.com", "https://jira.example.com/mcp", "jira.example.com"):
            with self.assertRaisesRegex(ValueError, "PUBLIC_URL"):
                server.build_app(url, self.store)
        with self.assertRaises(ValueError):
            self.store.set_password("short")

    def test_another_host_name_is_refused(self):
        _, tokens = self.connect()
        self.assertEqual(self.rpc("tools/list", token=tokens["access_token"], Host="evil.example")[0], 421)


class Tools(Case):
    def test_every_tool_is_marked_read_only(self):
        _, tokens = self.connect()
        tools = self.rpc("tools/list", token=tokens["access_token"])[2]["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"list_accounts", "my_issues", "search_issues", "search_all_accounts", "get_issue"})
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))

    def test_list_accounts(self):
        text, _ = self.call("list_accounts")
        self.assertEqual(text.splitlines(), [
            f"[client] {self.sites['client'].url} | projects: CL", f"[work] {self.sites['work'].url} | projects: DB, RM"])
        self.assertEqual(self.sites["work"].requests, [])
        self.write_accounts(client={"token": "expired"})
        text, _ = self.call("list_accounts", check=True)
        self.assertIn("token works, signed in as Me at Work", text)
        self.assertRegex(text, r"\[client\].*FAILED: .*401")

    def test_my_issues_reads_every_company(self):
        text, error = self.call("my_issues")
        self.assertFalse(error)
        self.assertIn("2 of 2 account(s) answered.", text)
        self.assertIn("CL-1 [In Progress] Bug | High | Me at Client | updated 2026-12-20T10:11 | due 2026-12-30 | "
                      "Issue 1 of Me at Client  [client]", text)
        self.assertIn("DB-3", text)
        self.assertEqual(self.sites["work"].requests[-1][2]["jql"],
                         "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC")
        self.call("my_issues", include_done=True)
        self.assertEqual(self.sites["work"].requests[-1][2]["jql"], "assignee = currentUser() ORDER BY updated DESC")

    def test_one_failing_company_does_not_hide_the_others(self):
        breaks = {"expired token": lambda: self.write_accounts(client={"token": "expired"}),
                  "no token": lambda: self.write_accounts(client={"token": ""}),
                  "unreachable": lambda: self.write_accounts(client={"site": "http://127.0.0.1:1"}),
                  "server error": lambda: setattr(self.sites["client"], "broken", (500, {"message": "down"})),
                  "not json": lambda: setattr(self.sites["client"], "broken", (200, b"<html>maintenance</html>"))}
        for name, break_it in breaks.items():
            with self.subTest(name):
                self.write_accounts()
                break_it()
                text, error = self.call("my_issues")
                self.assertFalse(error)
                self.assertIn("1 of 2 account(s) answered. FAILED: client.", text)
                self.assertIn("## client: FAILED, nothing from this account is included", text)
                self.assertIn("[work]", text)

    def test_all_failing_is_an_error(self):
        for site in self.sites.values():
            site.broken = (500, {"message": "down"})
        text, error = self.call("my_issues")
        self.assertTrue(error)
        self.assertIn("FAILED: client, work", text)

    def test_search_goes_only_to_the_projects_company(self):
        text, error = self.call("search_issues", project="db", jql="status = Open ORDER BY created", limit=2)
        self.assertFalse(error)
        self.assertIn("2 issue(s) (there are more", text)
        self.assertEqual(self.sites["work"].requests[-1][2]["jql"], 'project = "DB" AND (status = Open) ORDER BY created')
        self.assertEqual(self.sites["client"].requests, [])

    def test_routing_refuses_instead_of_guessing(self):
        self.write_accounts(client={"projects": ["CL", "DB"]})
        text, error = self.call("search_issues", project="DB")
        self.assertTrue(error)
        self.assertIn("exist on several accounts (client, work); pass the account parameter", text)
        self.assertFalse(self.call("search_issues", project="DB", account="work")[1])
        for args, why in (({"project": "CL", "account": "work"}, "account work does not match"),
                          ({"project": "RM,CL"}, "not on the same account"), ({"project": "NOPE"}, "not on any account"),
                          ({"project": "DB", "account": "nobody"}, "unknown account"), ({"project": " "}, "name a project")):
            text, error = self.call("search_issues", **args)
            self.assertTrue(error, args)
            self.assertIn(why, text)

    def test_a_new_project_is_found_without_a_sync(self):
        self.sites["client"].projects.append("NEW")
        self.assertFalse(self.call("search_issues", project="NEW")[1])
        self.assertIn("projects: CL, NEW", self.call("list_accounts")[0])

    def test_search_all_accounts_can_be_narrowed(self):
        text, _ = self.call("search_all_accounts", jql="updated >= -7d", accounts_only=["client"])
        self.assertIn("1 of 1 account(s) answered.", text)
        self.assertEqual(self.sites["work"].requests, [])
        self.assertTrue(self.call("search_all_accounts", jql="x = 1", accounts_only=["nobody"])[1])

    def test_get_issue_with_its_newest_comments(self):
        text, _ = self.call("get_issue", issue="cl-7", comments=2)
        self.assertIn(f"{self.sites['client'].url}/browse/CL-7  [client]", text)
        self.assertIn("h2. Steps", text)
        self.assertIn("## Comments (2 of 5)", text)
        self.assertLess(text.index("comment 4"), text.index("comment 5"))
        self.assertNotIn("comment 3", text)
        by_url, _ = self.call("get_issue", issue=f"{self.sites['client'].url}/browse/CL-7", comments=2)
        self.assertEqual(by_url, text)
        self.assertNotIn("## Comments", self.call("get_issue", issue="CL-7", comments=0)[0])
        for bad in ("hello", f"{self.sites['work'].url}/browse/CL-7"):
            self.assertTrue(self.call("get_issue", issue=bad)[1])

    def test_long_answers_are_cut_with_a_note(self):
        old, server.MAX_CHARS = server.MAX_CHARS, 50
        try:
            self.assertIn("[cut here: the full text has", self.call("get_issue", issue="CL-7")[0])
        finally:
            server.MAX_CHARS = old

    def test_the_client_cannot_write(self):
        client = server.client_for(["DB"])
        for method, path in (("POST", "/rest/api/2/issue"), ("PUT", "/rest/api/2/issue/DB-1"), ("DELETE", "/rest/api/2/issue/DB-1"),
                             ("POST", "/rest/api/2/issue/DB-1/comment")):
            with self.assertRaisesRegex(server.atl.ApiError, "only reads"):
                client.request(method, path, body={}, read=True)
        self.assertEqual(self.sites["work"].requests, [])

    def test_no_accounts_yet(self):
        (self.dir / "accounts.json").unlink()
        for tool, args in (("list_accounts", {}), ("my_issues", {}), ("search_issues", {"project": "DB"})):
            self.assertTrue(self.call(tool, **args)[1])


if __name__ == "__main__":
    unittest.main()
