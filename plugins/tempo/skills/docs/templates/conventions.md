# Conventions

## Code style
- {{naming, layout, module boundaries}}: e.g. `{{path:line}}`
- Formatter and linter: `{{config path}}`

## Patterns: copy the recommended one
| Concern | Recommended (copy this) | Legacy (do not copy) |
|---|---|---|
| {{state, data access, errors, DI}} | {{pattern}} in `{{path}}` | {{old pattern}} in `{{path}}`, or NIL |

## Errors and logging
- {{how errors are raised, mapped and logged}}: `{{path}}`

## Tests
- Framework and location: {{framework}}, `{{test folder}}`, names `{{pattern}}`
- What every change needs: {{unit | integration | widget | e2e}}
- Test data: {{fixtures, factories, seeds}} in `{{path}}`

## Comments
- {{The project's bar, e.g. "no comment unless it states a why the code cannot"}}

## Gotchas
- {{A trap that bit someone, and how to avoid it}}: `{{path}}`
