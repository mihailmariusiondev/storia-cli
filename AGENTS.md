# Storia CLI

Read public Storia.ro listings and compare locally stored price observations.

- `src/storia_cli/` contains the CLI, HTTP client, parsers and SQLite history.
- `tests/` uses synthetic responses. `skill/` documents command selection.
- Run `uv sync --locked --group dev`, then `uv run --locked pytest` for offline tests.
- Run `uv run --locked python scripts/command-inventory.py` after changing CLI help.
- Use public GETs, respect robots.txt and stop when the site blocks a request.
- Never commit personal data. Put local settings in `$XDG_CONFIG_HOME/storia/config` or environment variables.
