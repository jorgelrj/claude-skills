# atlassian-multi changelog

Newest first.

<!-- Every change adds its lines under Unreleased and leaves plugin.json alone. Promoting develop to main (scripts/promote.py) bumps the version and renames the heading. -->
## Unreleased

- **Claude can read every company's Jira as one custom connector.** `connector/` is a read-only MCP server around `atl.py` that you host with your own tokens, for claude.ai and the apps, where the skill cannot run. It lists the accounts, finds what is assigned to you everywhere, searches one project or all companies, and reads an issue with its comments. It has its own password sign-in, and one company failing does not hide the others. See [connector/README.md](connector/README.md).
