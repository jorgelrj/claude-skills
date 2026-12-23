# Jira connector for Claude

A small server that lets Claude (claude.ai, the apps, Claude Duet) read several
companies' Jira sites through one custom connector. It runs the same
[`atl.py`](../skills/atlassian-multi) as the skill, with the same accounts file and
the same routing: a project key picks its company, and an unclear one is refused
instead of guessed.

You host it. The Atlassian tokens stay on your machine: Claude calls tools and gets
issue text back, never a token.

| Tool | What it does |
|---|---|
| `list_accounts` | The accounts, their sites and project keys; `check` also tests each token |
| `my_issues` | Everything assigned to you, in every company at once |
| `search_issues` | JQL inside one project; the key picks the company |
| `search_all_accounts` | One JQL search on every company at once |
| `get_issue` | One issue by key or URL, with its newest comments |

When one company fails (expired token, site down), the answer names it and still
holds the others' results.

It only reads. The server refuses to send anything but reads, but the API tokens
themselves can write, because `atl` needs the unscoped kind. Guard the machine that
holds them accordingly.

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

**2. Choose the connector's password.** You type it once, when you connect Claude.
Leave it empty to have a strong one made for you.

```sh
docker compose run --rm jira-connector python server.py set-password
```

**3. Add each company.** Make a new token for this server at
<https://id.atlassian.com/manage-profile/security/api-tokens> (**Create API token**,
not the one with scopes), so you can revoke it without touching your laptop's. The
command asks for the token without showing it. Never paste a token into a chat with
Claude or put it on the command line.

```sh
docker compose run --rm jira-connector atl accounts add acme --site acme.atlassian.net --email me@acme.com
docker compose run --rm jira-connector atl accounts list
```

**4. Start it and give it the hostname.** Pick the case that fits:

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

**5. Check it from outside.** This must say `401`. If it says `200`, stop and look at
what is answering.

```sh
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://jira.example.com/mcp
```

**6. Connect Claude.** In Claude's connector settings (Settings > Plugins in Claude
Duet) choose **Add custom connector**, enter `https://jira.example.com/mcp` and
connect. If it asks for a sign-in method, choose OAuth with automatic registration
(DCR). Your own sign-in page opens: enter the password from step 2. Then ask Claude
"what's assigned to me in Jira?".

## Who can get in

- Every call needs a token that only the sign-in gives out. The server will not start
  without a password or on a plain `http://` address.
- The sign-in is OAuth 2.1 with PKCE, which is what Claude's custom connectors use. It
  accepts only Claude's own return address (`https://claude.ai/api/mcp/auth_callback`),
  so a code cannot be sent elsewhere.
- Access tokens last an hour. Refresh tokens rotate and last 90 days since the last
  use. Only hashes of them are stored, and reusing an old one signs that connection out.
- Five wrong passwords in five minutes pause sign-in for everyone. Claude stays
  connected meanwhile.
- Open the sign-in page only when you just pressed Connect yourself. Someone who sends
  you a link to it wants your password to connect *their* Claude.

**To cut Claude off**, run step 2 again with a new password: it ends every connection
at once. To cut off one company, revoke its token at Atlassian or run
`docker compose run --rm jira-connector atl accounts remove acme`.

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

- **Tokens expire** after a year at most. Claude then reports that account as FAILED with
  `HTTP 401`. Renew it with
  `docker compose run --rm jira-connector atl accounts edit acme --prompt-token`.
  Changes to accounts apply at once, with no restart.
- **Update** with `git pull && docker compose up -d --build`.
- **Logs** (`docker compose logs`) name the tools called and refused sign-ins, never
  tokens or issue text.
- **The `data` volume** holds `accounts.json`, with the Atlassian tokens in plain text, as
  `atl` keeps them. Treat a backup of it like a password file.

If Claude says it couldn't reach the server, repeat step 5, then look for blocked
requests in Cloudflare's security events. The hostname must have a public IPv4 address
and must not redirect.

## Tests

They run a real server against two fake Jira sites and play Claude's side of the
sign-in. No network or real accounts needed.

```sh
python3 -m venv .venv && .venv/bin/pip install -r plugins/atlassian-multi/connector/requirements.txt
.venv/bin/python -m unittest discover -s plugins/atlassian-multi/connector/tests -v
```

Dependencies are the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
and what it needs, pinned with hashes in `requirements.txt`. The skill itself still has none.
