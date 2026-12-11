# {{Project name}}: project docs

Read this file first, then only the docs that bear on your work. Each doc cites the code it describes by path.

## Profile
- Type: {{web app | mobile app | API service | library | CLI | infrastructure | other}}
- Stack: {{language, framework, database, hosting}}: `{{manifest path}}`
- {{One to three lines: what the project does and for whom.}}

## Docs
| Doc | Read it when | Status |
|---|---|---|
| [Charter](charter.md) | you need the scope, the goals or the constraints | {{complete | partial | TO BE COMPLETED}} |
| [Architecture](architecture.md) | you need where code lives, how data flows, what it integrates with | {{status}} |
| [Conventions](conventions.md) | you write or review code | {{status}} |
| [Domain](domain.md) | you touch business rules, validation or state | {{status}} |
| [API](api.md) | you change or call an endpoint | {{status}} |
| [Design system](design-system.md) | you build or change UI | {{status}} |
| [Workflow](workflow.md) | you branch, test, release or set up the project | {{status}} |
| [Troubleshooting](troubleshooting.md) | something fails in a known way | {{status}} |
| [Challenges](challenges.md) | you plan a change in a fragile area | {{status}} |
| [Decisions (ADRs)](adr/index.md) | you make or question an architecture choice | {{status}} |
| [Product](product/index.md) | you need users, journeys or strategy | {{status}} |

{{Drop the rows of docs the project does not need. An adopted doc links to its own path (`../README.md`, `../CONTRIBUTING.md`).}}
