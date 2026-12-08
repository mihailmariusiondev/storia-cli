# storia-cli
Read public Storia.ro listings and keep local price snapshots (SQLite) to diff.
Skill: `skill/SKILL.md`

## Commands
| Task | Command |
|------|---------|
| Test | `uv sync --locked --group dev && uv run --locked pytest` |
| Test one | `uv run --locked pytest tests/test_storia.py -k <name>` |
| README command table | `uv run --locked python scripts/command-inventory.py` (`--check` is what CI runs) |

## Runtime
- `uv`, Python >=3.10; no runtime dependencies.

## Gotchas
- Tests run with sockets disabled (`--disable-socket`) on synthetic responses.
- Settings `STORIA_MAX_AGE`, `STORIA_TIMEOUT`: environment first, then `${XDG_CONFIG_HOME:-~/.config}/storia/config`. Cache, state and history use the other XDG dirs under `storia/`.
- Anonymous GETs only, robots.txt obeyed; exit 5 means blocked, stop and honor the cooldown.
- `--live` (doctor, drift, selftest) hits the real site: manual only.
