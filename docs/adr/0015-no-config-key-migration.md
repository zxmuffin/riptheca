<!-- doc-class: living -->
# ADR 0015 — Remove config-key migration

- Status: Accepted (supersedes the migration clauses of ADR 0012 and ADR 0014)

## Context
- The project is single-user; migrating renamed config keys between releases is not needed.
- The migration layer for renamed config keys added duplicated logic and precedence/order bugs.

## Decision
Drop all config-key migration and tracking of retired names. Renamed and removed key names are handled like any unknown key: on load it is ignored with one warning, reported as `unknown key 'x' — ignored`, and the owning file is rewritten without the line (`config.cfg` and `config_extended.cfg`); no value is mapped. This supersedes the migration clauses of ADR 0012 and ADR 0014.

## Consequences
- Old keys fall back to their defaults; the owner edits the new names manually.
- No list of retired names; removed and legacy names behave exactly like typos.
- No user data migration; `config.cfg`/`config_extended.cfg` are rewritten on load when stale lines are present.
