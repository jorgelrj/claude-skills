# Architecture

## Structure
```
{{top-level tree, two levels at most, each line annotated}}
src/            {{what lives here}}
```

## Key files
- `{{path}}`: {{its role}}

## Data flow
- {{entry point}} `{{path:line}}` -> {{step}} `{{path}}` -> {{store or output}} `{{path}}`

## Integrations
- {{external service, database, queue}}: {{what for}}. Client in `{{path}}`. Config: `{{ENV_VAR_NAME}}`

## Deployment
- {{where and how it runs: container, serverless, app store}}: `{{deploy config path}}`
