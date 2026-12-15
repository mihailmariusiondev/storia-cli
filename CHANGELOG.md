# Changelog

## Unreleased

- Rule 16 request budget: `search` and `snapshot` stop after 20 network requests per run (200 with `--all`, and for `snapshot`), detail pages included, and return `next_cursor` with `truncated`. This replaces the old five-page scan limit of a bounded search. `--details` now reads each row's detail right after its card, inside the budget, so a cut run returns only rows that have their detail. A snapshot cut by the budget is not saved (`snapshot_id` null, a warning). New `--dry-run` on both prints `estimated_requests` and `max_requests` without a request.

- New public reads from the site's own route table (`docs/COVERAGE.md` maps every page): `agencies`, `developers`, `agency`, `developer` and `project`. `detail` on a development link now says to run `project`.
- Generate the command inventory from CLI help and add an example configuration.
- Treat oversized optional numeric strings as unavailable.

- Public reads warn in the JSON envelope about missing or malformed optional fields. Required fields still report drift with the command and field.

- Added fixture and live selftests, and validation of public data against a JSON Schema on every read.
- Pace requests at 10–11 seconds and explain the next step for unexpected upstream authentication.

- `--city` alone works for Romania's 319 towns: the county comes from a bundled table (`towns.json`, from Wikidata); villages and shared names still need `--county`.
- `search --sort newest|price-asc|price-desc` sends Otodom's `by`/`direction` keys (not verified live on storia.ro, which answers 403).

## 0.2.0 (2026-11-29)

- Release files: MIT `LICENSE`, `SECURITY.md`, this changelog, licence in `pyproject.toml`.

## 0.1.0

- Read-only client with the JSON envelope (schema 2), documented exit codes, offline `doctor`, cool-down on 403/429/challenges and an offline test suite. Earlier history is in git.
