# Workflow

## Branches and commits
- {{branch naming and base branch}}; commits {{convention}}

## Review
- {{who reviews, required checks, PR template}}: `{{.github/pull_request_template.md}}`

## Tests and checks
- Run commands are in `.tempo/config.yaml` (`commands:`); this doc says when each is required: {{before push, in CI}}
- CI: `{{workflow path}}`: {{what it runs on a PR}}

## Release and deploy
- {{how code reaches production}}: `{{path}}`

## Environment setup
- {{tools and versions}}: `{{.nvmrc, .tool-versions, pom.xml}}`
- Env vars: {{NAME}} ({{what it is}}). Names only, never values. Example file: `{{.env.example}}`
