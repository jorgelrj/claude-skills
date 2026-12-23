# Jira connector for Claude

A small server that lets Claude (claude.ai, the apps, Claude Duet) read several
companies' Jira sites through one custom connector. It runs the same
[`atl.py`](../skills/atlassian-multi) as the skill, with the
same routing: a project key picks its company, and an unclear one is refused
instead of guessed.

You host it, but it stores no Atlassian account. You paste your API tokens once, on its
own sign-in page. It encrypts them and hands them to Claude, which sends them back with
each call. The server keeps only the key.

| Tool | What it does |
|---|---|
| `list_accounts` | The accounts, their sites and project keys, and whether each token still works |
| `my_issues` | Everything assigned to you, in every company at once |
| `search_issues` | JQL inside one project; the key picks the company |
| `search_all_accounts` | One JQL search on every company at once |
| `get_issue` | One issue by key or URL, with its newest comments |

When one company fails (expired token, site down), the answer names it and still
holds the others' results.

It only reads: the server refuses to send anything else.

## Set it up

You need a machine with Docker that stays on, and a hostname that reaches it over
HTTPS on port 443. The steps use a Cloudflare Tunnel; any HTTPS reverse proxy works.

**1. Get the code and set the address.**

```sh
git clone https://github.com/jorgelrj/claude-skills
cd claude-skills/plugins/atlassian-multi/connector
cp .env.example .env      # set PUBLIC_URL, e.g. https://jira.example.com
docker compose build
```

**2. Make the connector's password.** Press Enter at the prompt to get a random one, and
save it in your password manager. It is shown only once.

```sh
docker compose run --rm jira-connector python server.py set-password
```

**3. Start it and give it the hostname.** Pick the case that fits:

- **No tunnel yet:** create one in the Cloudflare dashboard (Networking > Tunnels),
  put its token in `.env` as `TUNNEL_TOKEN`, and run
  `docker compose --profile tunnel up -d`. Add a published application route from
  your hostname to `http://jira-connector:8765`.
- **`cloudflared` already runs in Docker:** let the connector join its network with a
  `compose.override.yaml` beside `compose.yaml`, run `docker compose up -d`, and add a
  route to `http://jira-connector:8765`.

  ```yaml
  services:
    jira-connector:
      networks: [default, tunnel]
  networks:
    tunnel:
      external: true
      name: NAME_FROM_docker_network_ls
  ```
- **`cloudflared` or a proxy runs on the machine itself:** run `docker compose up -d`
  and point it at `http://localhost:8765`.

**4. Check it from outside.** This must say `401`. If it says `200`, stop and look at
what is answering.

```sh
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://jira.example.com/mcp
```

**5. Make a token for each company** at
<https://id.atlassian.com/manage-profile/security/api-tokens>, signed in as that company's
account. Choose **Create API token with scopes**, the Jira app, and only the scopes
`read:jira-work` and `read:jira-user`. A token like that cannot change anything, even if
it leaks. If the sign-in in step 6 refuses it, a plain **Create API token** works too, but
it can do everything you can.

Write one line per company, and keep the lines as a secure note in your password manager.
You need them again whenever something changes:

```
acme acme.atlassian.net me@acme.com ATATT3x...
other other.atlassian.net me@other.com ATATT3x...
```

**6. Connect Claude.** In Claude's connector settings (Settings > Plugins in Claude
Duet) choose **Add custom connector**, enter `https://jira.example.com/mcp` and
connect. If it asks for a sign-in method, choose OAuth with automatic registration
(DCR). The connector's own page opens: enter the password and paste the lines. It tries
every token before it lets Claude in. Then ask Claude "what's assigned to me in Jira?".

Paste tokens only into that page, at your own address. Never into a chat with Claude.

## Adding, changing or removing a company

Edit the note, then disconnect the connector in Claude, connect it again and paste all the
lines. The new list replaces the old one. The same goes for a token that expired (they
last a year at most): Claude reports that account as FAILED with `HTTP 401`, and the
others keep working meanwhile.

## What is where

| Place | Holds |
|---|---|
| Claude | The accounts and API tokens, encrypted. Claude cannot read them |
| Volume `key` | The key that opens them (AES-256-GCM) |
| Volume `data` | The password's hash, a signing key and the ids of live connections |
| Memory of the server | The accounts, while it answers a call or finishes a sign-in; project keys |
| Logs | Tool names, times and refused sign-ins. No tokens, emails or issue text |

A stolen disk or backup therefore holds no Jira token. **Leave the `key` volume out of
backups.** The key together with a copy of what Claude holds opens the tokens, and if you
lose the key you only have to connect again.

## What is still a risk

- **Someone breaks into the running server.** They can read the tokens as calls pass
  through, and take the key. Revoke the tokens at Atlassian if you suspect it. Scoped,
  read-only tokens limit the damage to reading.
- **Someone gets your Claude account or an unlocked session.** They can ask it to read
  these Jira sites, as with any connector.
- **Whatever ends HTTPS in front of the server** sees the traffic in clear. With a
  Cloudflare Tunnel that is Cloudflare, including the page you paste the tokens into.
- **The password leaks.** On its own it opens nothing, because the tokens are not here. But
  a changed server or a look-alike page could collect what you paste, so check the address
  first, and open the page only when you just pressed Connect yourself.

**To cut Claude off,** run step 2 again. It makes a new password and a new key, so nothing
handed out before can be opened again. To cut off one company, revoke its token at
Atlassian.

How the sign-in protects itself: it is OAuth 2.1 with PKCE, as Claude's custom connectors
expect, and accepts only Claude's own return address
(`https://claude.ai/api/mcp/auth_callback`). The server will not start without a password or
on a plain `http://` address. Access tokens last an hour. Refresh tokens rotate, last 90 days
since the last use, and reusing an old one ends that connection. Five wrong passwords in five
minutes pause sign-in, not Claude. API tokens are only ever sent to `*.atlassian.net` and
Atlassian's own API gateway, and redirects are not followed.

**Do not put a login wall such as Cloudflare Access in front.** Claude's servers call
this address themselves and cannot pass one. If you want a second layer, add a WAF rule
that blocks this hostname unless the request comes from
[Anthropic's published range](https://platform.claude.com/docs/en/api/ip-addresses) or
is for `/authorize` or `/sign-in`, which your own browser opens.

## The companies' own rules

Issue text from each company passes through your machine and goes to Claude, under your
Claude account. Check that each company allows that before you add it. An Atlassian
admin can see API token use and can block tokens for outside users; if one does, that
account shows as FAILED and the rest keep working.

## Looking after it

- **Update** with `git pull && docker compose up -d --build`. Claude stays connected.
- **If Claude says it couldn't reach the server,** repeat step 4, then look for blocked
  requests in Cloudflare's security events. The hostname must have a public IPv4 address
  and must not redirect.
- **How many companies fit:** the encrypted accounts travel in a request header, so one
  connection carries about 15 companies at most.

## Tests

They run a real server against two fake Jira sites and play Claude's side of the
sign-in. No network or real accounts needed.

```sh
python3 -m venv .venv && .venv/bin/pip install -r plugins/atlassian-multi/connector/requirements.txt
.venv/bin/python -m unittest discover -s plugins/atlassian-multi/connector/tests -v
```

Dependencies are the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
and what it needs, pinned with hashes in `requirements.txt`. The skill itself still has none.
