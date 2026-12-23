# atlassian-multi changelog

Newest first.

<!-- Every change adds its lines under Unreleased and leaves plugin.json alone. Promoting develop to main (scripts/promote.py) bumps the version and renames the heading. -->
## Unreleased

- **Claude can read every company's Jira as one custom connector.** `connector/` is a read-only MCP server around `atl.py` that you host, for claude.ai and the apps, where the skill cannot run. It lists the accounts, finds what is assigned to you everywhere, searches one project or all companies, and reads an issue with its comments. One company failing does not hide the others. The server stores no API token: you paste them on its password-protected sign-in page, and it hands them to Claude encrypted, keeping only the key. See [connector/README.md](connector/README.md).
- **`atl.py` can send an account's requests to Atlassian's API gateway** when the account has an `api_base`, which is where scoped, read-only tokens work. The connector sets it; `atl accounts add` does not yet.
