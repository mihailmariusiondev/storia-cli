---
name: storia-cli
description: Search public Romanian real estate on Storia.ro, read listing details, export results, and compare local asking-price snapshots with storia.
---

# Storia CLI

1. Check `command -v storia`.
2. Run `storia doctor --json` for offline configuration, robots and cooldown state.
3. Storia reads are anonymous. Start with a bounded search and pass returned listing URLs to detail. Use `--all --details` only for a sufficiently narrow search.
4. Commands use public GET requests. Snapshot records observations in local SQLite. Repeat the same search scope before running diff.
5. Stop on exit 5 and honor the stated cooldown. The CLI has no login or challenge handling.
6. Use `storia --help` and each subcommand's `--help` for flags and output.

```sh
storia doctor --json
storia search --city Brașov --limit 5 --json   # a town finds its county; villages need --county
storia search --city Brașov --sort newest --json
storia selftest --json
storia drift --json
```
