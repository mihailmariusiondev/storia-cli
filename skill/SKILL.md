---
name: storia-cli
description: "Use for any Storia.ro task: search Romanian real-estate listings (apartament, casă, teren), read one, export results, compare asking prices, list agencies and developers, read an agency, a developer or a new-build development. The storia CLI does it with no browser, so never open storia.ro in Chrome for these."
---

# Storia CLI

1. Check `command -v storia`.
2. Run `storia doctor --json` for offline configuration, robots and cooldown state.
3. Storia reads are anonymous. Start with a bounded search and pass returned listing URLs to detail. A run stops after 20 requests (200 with `--all`, detail pages included) and returns `next_cursor` with `truncated`: repeat with `--cursor`; `--dry-run` prints the estimate. Use `--details` only when the detail fields are needed.
4. Commands use public GET requests. Snapshot records observations in local SQLite. Repeat the same search scope before running diff.
5. Stop on exit 5 and honor the stated cooldown. The CLI has no login or challenge handling.
6. `agencies` and `developers` list companies (`--county`, `--city`, `--page`); `agency SLUG` and `developer SLUG` give a profile and one page of its listings; `project SLUG` reads a new-build development (`detail` on one says so). `docs/COVERAGE.md` lists every site page and what has no command.
7. Use `storia --help` and each subcommand's `--help` for flags and output.

```sh
storia doctor --json
storia search --city Brașov --limit 5 --json   # a town finds its county; villages need --county
storia search --city Brașov --sort newest --json
storia selftest --json
storia drift --json
```

## Traps

- Pipes: `set -o pipefail` first, or the exit code you see is the pipe's, not the CLI's. Never `| head -c N` on JSON (it cuts the envelope mid-object): use `--json | jq '...'` or the limit flag (`--limit N`).
- Exit codes: 0 ok or preview, 1 local failure, 2 usage (fix the arguments), 3 not logged in or session expired, 4 upstream failed or response drift (`write_unverified`: a write may have landed, read it back, never resend), 5 blocked or cool-down (stop and report, never loop). Read `ok`, `outcome`, `exit_code` and the `next_step` hint of the JSON envelope, not the message text.
- Search flags match the sibling CLIs (olx, publi24, imobiliare): `storia search --city Brașov --deal sale --kind land --price-max 50000 --limit 5 --json`; `--transaction`, `--estate`, `--property`, `--category`, `--max-price`, `--amount`, `--all-pages` are accepted aliases, rooms are `--rooms N` or `--rooms-min`/`--rooms-max`. `--fields id,price` trims each row. A wrong flag exits 2 with the corrected command in `error.next_step`.
- A town finds its county; a village needs `--county`. `storia detail URL_OR_SLUG --json` reads one listing.
