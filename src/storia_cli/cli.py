"""Command-line interface and schema-version 2 envelopes."""
import argparse
import csv
import difflib
import fcntl
import json
import math
import re
import shlex
import sqlite3
import sys
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from . import history, site
from .transport import EXIT, Failure, Site, read_json, utc


ARGV = []  # the arguments being parsed: a usage error's hint quotes them with the typo fixed


def hint(parser, argv, message):
    """next_step of an argparse error: the full corrected command when a valid word is close to the bad one, else the --help to run.
    Same function as cli_session.cli.hint (this CLI does not depend on cli-session). shortcut: reads argparse's private _actions."""
    sub, path = parser, [parser.prog]
    for tok in argv:
        for a in sub._actions:
            if isinstance(a, argparse._SubParsersAction) and tok in a.choices:
                sub = a.choices[tok]
                path.append(tok)
                break
    bad = re.match(r"unrecognized arguments: (\S+)", message) or re.search(r"invalid choice: '([^']*)'", message)
    if bad:
        word = bad[1].split("=")[0]
        if word.startswith("-"):
            pool = [s for a in sub._actions for s in a.option_strings]
        else:
            pool = re.sub(r"['\"]", "", (re.search(r"choose from (.*)\)", message) or [None, ""])[1]).split(", ")
        close = difflib.get_close_matches(word, pool, 1, 0.6)
        if close:
            return "Did you mean `%s`?" % shlex.join([parser.prog] + [close[0] + t[len(word):] if t.split("=")[0] == word else t for t in argv])
    return f"Run `{' '.join(path)} --help`."


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def parse_args(self, args=None, namespace=None):
        ARGV[:] = sys.argv[1:] if args is None else args
        return super().parse_args(args, namespace)

    def error(self, message):
        raise Failure(2, "usage", message, hint(parser(), ARGV, message))


class Exact(argparse.Action):
    """--rooms 3 and --floor 0 (the sibling CLIs' exact filters) set both bounds."""

    def __call__(self, parser, namespace, value, option_string=None):
        setattr(namespace, self.dest + "_min", value)
        setattr(namespace, self.dest + "_max", value)


def estate_kind(value):
    return {"apartments": "apartment", "houses": "house", "lands": "land"}.get(value, value)


def fields(value):
    return [f for f in value.split(",") if f]


def positive(value):
    parsed = int(value)
    if not 1 <= parsed <= 1000:
        raise argparse.ArgumentTypeError("expected an integer from 1 to 1000")
    return parsed


def finite(value):
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number")
    return parsed


def cursor(value):
    if not re.fullmatch(r"[1-9][0-9]{0,7}:(?:0|[1-9][0-9]{0,7})", value):
        raise argparse.ArgumentTypeError("expected the PAGE:OFFSET cursor from a search")
    return tuple(map(int, value.split(":")))


def parser():
    root = Parser(prog="storia", description="Read public Storia.ro listings.", formatter_class=argparse.RawDescriptionHelpFormatter,
                  epilog="Exit codes: " + "; ".join(f"{k} {v}" for k, v in EXIT.items()))
    root.add_argument("--json", action="store_true", help="emit the JSON envelope (omit with --format csv or jsonl)")
    subs = root.add_subparsers(dest="command", required=True)
    summaries = {
        "search": "search public listings",
        "detail": "show a normalized listing by URL or slug",
        "snapshot": "record a complete search in local SQLite",
        "diff": "compare the last two snapshots of the same search",
        "history": "read local observations for a listing ID",
        "agencies": "list real-estate agencies, 20 per page, optionally for one county or town",
        "developers": "list property developers, 20 per page, optionally for one county or town",
        "agency": "an agency's profile and one page of its listings (slug from `storia agencies`)",
        "developer": "a developer's profile and one page of its listings and projects (slug from `storia developers`)",
        "project": "a new-build development (ansamblu) by slug or URL",
        "raw": "show public fields from the original response payload by path or URL",
        "doctor": "report local setup and optionally check robots.txt",
        "drift": "validate bundled fixture shapes offline or check a single live page",
        "selftest": "check the read workflow on fixtures or public pages",
    }
    commands = {}
    for command, summary in summaries.items():
        sub = subs.add_parser(command, help=summary, description=summary)
        commands[command] = sub
        sub.epilog = {
            "search": "Example: storia search --city Brașov --limit 5. Leave --county unset for a known town.",
            "detail": "Examples: storia detail listing-IDexample --fresh | storia detail listing-IDexample --format csv",
            "raw": "Example: storia raw /ro/oferta/listing-IDexample --json",
        }.get(command)
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                         help="emit the JSON envelope (omit with --format csv or jsonl)")
    for command in ("search", "snapshot", "diff"):
        sub = commands[command]
        sub.add_argument("--transaction", "--deal", choices=site.TRANSACTIONS, default="sale", help="sale or rent")
        sub.add_argument("--estate", "--kind", "--property", "--category", type=estate_kind, choices=site.ESTATES, default="apartment",
                         help="property type; the plural spellings (apartments, houses) work too")
        sub.add_argument("--rooms", action=Exact, type=int, help="exactly this many rooms (sets --rooms-min and --rooms-max)")
        sub.add_argument("--floor", action=Exact, type=int, help="exactly this floor (sets --floor-min and --floor-max)")
        sub.add_argument("--county", help="county (judet) name or Storia slug; optional with a town --city")
        sub.add_argument("--city", help="city name or Storia slug; a town (municipiu/oras) finds its own county, a village or commune needs --county")
        for key, number in (("price", finite), ("surface", finite), ("rooms", int), ("floor", int)):
            for bound in ("min", "max"):
                sub.add_argument(f"--{key}-{bound}", *((f"--{bound}-{key}",) if key in ("price", "surface") else ()), type=number,
                                 help=f"inclusive {bound}imum {key}")
        sub.add_argument("--currency", type=str.upper, choices=("EUR", "RON"), help="exact price currency")
        sub.add_argument("--seller", choices=("private", "agency"), help="seller type")
    for command in ("search", "snapshot"):
        commands[command].add_argument("--dry-run", action="store_true", help="send nothing; print the estimated and the maximum request count")
    search = commands["search"]
    page_limit = search.add_mutually_exclusive_group()
    page_limit.add_argument("--all", "--all-pages", action="store_true", help="explicitly collect every result (omit for a normal search)")
    page_limit.add_argument("--limit", "--amount", "--count", "--max", type=positive, default=36, help="return at most N matching listings")
    search.add_argument("--cursor", type=cursor, default=(1, 0), help="resume at a returned PAGE:OFFSET")
    search.add_argument("--details", action="store_true", help="read one detail page per returned listing, inside the request budget (20 per run, 200 with --all)")
    search.add_argument("--sort", choices=tuple(site.SORTS), help="Storia's own order: newest, price-asc or price-desc (default: the site's)")
    for command in ("search", "detail", "snapshot", "raw", "drift"):
        commands[command].add_argument("--soft-drift", action="store_true",
                                       help="warn about malformed optional site fields (default)")
    for command in ("search", "detail", "raw", "drift"):
        commands[command].add_argument("--fresh", action="store_true", help="bypass the page cache")
    for command in ("search", "detail", "diff", "history"):
        commands[command].add_argument("--format", choices=("jsonl", "csv"), help="export rows in CSV or JSON Lines (omit --json)")
    for command in ("search", "diff", "history"):
        commands[command].add_argument("--fields", type=fields, metavar="A,B", help="keep only these keys of each row (for example id,title,price)")
    for command in ("agencies", "developers"):
        commands[command].add_argument("--county", help="county (judet) name or slug")
        commands[command].add_argument("--city", help="town name or slug inside --county")
    for command in ("agency", "developer"):
        commands[command].add_argument("company", help="company slug or URL ending in -ID and digits")
    for command in ("agencies", "developers", "agency", "developer"):
        commands[command].add_argument("--page", "--cursor", type=positive, default=1, help="page number; next_cursor is the next one")
        commands[command].add_argument("--limit", "--amount", "--count", "--max", type=positive, help="keep only this many rows of the page")
        commands[command].add_argument("--fields", type=fields, metavar="A,B", help="keep only these keys of each row (for example id,name)")
        commands[command].add_argument("--fresh", action="store_true", help="bypass the page cache")
    commands["project"].add_argument("slug", help="development slug or URL, for example mrm-estate-IDJw14")
    commands["project"].add_argument("--fresh", action="store_true", help="bypass the page cache")
    commands["detail"].add_argument("listing", help="full /ro/oferta/ URL or listing slug")
    commands["history"].add_argument("listing_id", help="numeric ID returned by search or detail")
    commands["raw"].add_argument("path", help="public /ro/rezultate/ or /ro/oferta/ path or URL")
    commands["doctor"].add_argument("--live", action="store_true", help="make one robots.txt GET")
    commands["drift"].add_argument("--live", action="store_true", help="check one public page over HTTPS (a default search page if no --url)")
    commands["drift"].add_argument("--url", help="public search or listing URL for --live")
    commands["selftest"].add_argument("--live", action="store_true", help="exercise public GETs with the shared cooldown and pacing")
    return root


def diagnostics(client):
    robots = client.cached_robots()
    state = read_json(client.clock)
    cooldown = state.get("cooldown_until", 0)
    blocked = cooldown > time.time()
    return {
        "version": version("storia-cli"), "python": sys.version.split()[0],
        "config_path": str(client.config), "config_present": client.config.is_file(),
        "config_names_present": client.file_names, "env_names_present": client.env_names,
        "secret_names_present": [], "auth_source": "none", "exit_codes": EXIT,
        "cache_path": str(client.cache), "state_path": str(client.state), "history_path": str(client.database),
        "robots": {"state": ("blocked" if blocked and state.get("block_context") == "robots.txt"
                            else "cached" if robots.get("expires", 0) > time.time()
                            else "stale" if robots else "unchecked"),
                   "status": state.get("last_block_status") if blocked and state.get("block_context") == "robots.txt"
                   else robots.get("status"),
                   "retrieved_utc": robots.get("retrieved_utc"),
                   "rules": robots.get("rules"),
                   "expires_utc": utc(robots["expires"]) if robots else None},
        "cooldown_until_utc": utc(cooldown) if blocked else None,
    }


def drift(client, args, warnings):
    if args.url and not args.live:
        raise Failure(2, "usage", "--url requires --live.")
    if not args.live:
        recorded = site.resource("fixtures.json")
        checks = [site.check_shape(kind, site.unpack(json.dumps(document))[0], warnings=warnings)
                  for kind, document in recorded.items()]
        return {"checks": checks, "build_ids": {kind: page["buildId"] for kind, page in recorded.items()}}
    path = site.get_public_path(args.url or "/ro/rezultate/vanzare/apartament/brasov/brasov")
    response = client.get(path)
    if response["status"] != 200:
        raise Failure(4, "drift_unverified", f"Drift page returned HTTP {response['status']}.")
    props, build = site.unpack(response["body"])
    kind = "detail" if "/oferta/" in urlsplit(path).path else "search"
    if not build and path.startswith("/_next/data/"):
        build = path.split("/")[3]
    return {**site.check_shape(kind, props, warnings=warnings), "build_id": build,
            "source_url": response["source_url"], "retrieved_utc": utc(response["time"])}


def selftest(client, live, progress, warnings):
    rows = []

    def check(name, *flags):
        args = parser().parse_args([name, *flags])
        try:
            outcome, data = run(client, args, {"pages": 0, "matched_rows": 0, "detail_pages": 0}, warnings)
        except Failure as error:
            rows.append({"command": name, "status": "fail", "reason": str(error), "exit_code": error.exit_code})
            return None
        rows.append({"command": name, "status": "ok", "reason": outcome})
        return data

    with TemporaryDirectory(prefix="storia-selftest-") as scratch:
        if not live:
            fixtures = site.resource("fixtures.json")
            props, _ = site.unpack(json.dumps(fixtures["search"]))
            search_route = urlsplit(props["canonicalURL"]).path
            detail_route = site.detail_path(fixtures["detail"]["props"]["pageProps"]["ad"]["slug"])

            def replay(path):
                kind = {search_route: "search", detail_route: "detail"}.get(path)
                return {"status": 200 if kind else 404,
                        "body": json.dumps(fixtures[kind]) if kind else "",
                        "source_url": site.ORIGIN + path, "time": 0}

            client.get = replay
            client.database = Path(scratch) / "history.sqlite3"

        check("doctor", *(("--live",) if live else ()))
        results = check("search", "--city", "Brașov", "--limit", "1", "--fresh")
        item = (results["items"] or [None])[0] if results is not None else None
        if item:
            client.fresh = True
            check("detail", item["url"])
            check("raw", item["source_url"])
        else:
            for name in ("detail", "raw"):
                rows.append({"command": name, "status": "fail" if results is None else "n.a.",
                             "reason": "the search yielded no listing from which to discover a URL"})
        check("drift", *(("--live",) if live else ()))
        if live:
            rows.append({"command": "snapshot", "status": "n.a.", "reason": "writes to the local history database"})
        else:
            check("snapshot", "--city", "Brașov")
        check("diff", "--city", "Brașov")
        if item:
            check("history", item["id"])
        else:
            rows.append({"command": "history", "status": "n.a.", "reason": "no listing ID discovered"})

    failed = [row for row in rows if row["status"] == "fail"]
    if failed:
        progress["checks"] = rows
        code = failed[0].get("exit_code", 4)
        raise Failure(code, "selftest_failed", f"{len(failed)} Storia selftest checks failed.",
                      "Read the failed rows and check the site cooldown with storia doctor.")
    return {"checks": rows, "requests": client.requests, "cache_hits": client.cache_hits}


def emit_selftest(rows, stream):
    print(f"{'Command':<10} {'Status':<7} Reason", file=stream)
    for row in rows:
        print(f"{row['command']:<10} {row['status']:<7} {row['reason']}", file=stream)


def run(client, args, progress, warnings):
    name = args.command
    if name == "selftest":
        return "ok", selftest(client, args.live, progress, warnings)
    if name == "doctor":
        if args.live:
            progress["doctor"] = diagnostics(client)
            try:
                client.get("/robots.txt", robots_only=True)
            finally:
                progress["doctor"] = diagnostics(client)
        return "ok", diagnostics(client)
    if name == "drift":
        client.fresh = args.live or args.fresh
        return "ok", drift(client, args, warnings)
    if name == "history":
        if not re.fullmatch(r"[0-9]+", args.listing_id):
            raise Failure(2, "invalid_id", "Pass the numeric ID returned by search or detail.")
        rows = history.history(client.database, args.listing_id)
        return ("ok" if rows else "not_found"), {"items": rows}
    if name == "raw":
        path = site.get_public_path(args.path)
        response = client.get(path)
        if response["status"] != 200:
            return "not_found", None
        props, build_id = site.unpack(response["body"], name)
        kind = "detail" if "/oferta/" in urlsplit(path).path else "search"
        payload = site.raw_payload(kind, props)
        site.check_shape(kind, props, name, warnings)
        return "ok", {"source_url": response["source_url"], "retrieved_utc": utc(response["time"]),
                      "build_id": build_id, "payload": payload}
    if name in ("agencies", "developers"):
        data = site.fetch_companies(client, {"agencies": "agency", "developers": "developer"}[name], args.county, args.city, args.page, name, warnings)
        if data and args.limit:
            data["items"] = data["items"][:args.limit]
        return ("ok" if data and data["items"] else "empty" if data else "not_found"), data
    if name in ("agency", "developer"):
        data = site.fetch_company(client, name, args.company, args.page, name, warnings)
        if data and args.limit:
            data["items"] = data["items"][:args.limit]
        return ("ok" if data else "not_found"), data
    if name == "project":
        row = site.fetch_project(client, args.slug, name, warnings)
        return ("ok" if row else "not_found"), row
    if name == "detail":
        row = site.fetch_detail(client, site.detail_path(args.listing), name, warnings)
        return ("ok" if row else "not_found"), row
    query = site.search_query(args)
    if getattr(args, "dry_run", False):
        every = name == "snapshot" or args.all
        rows = None if every else args.limit
        estimate = site.BUDGET_ALL if rows is None else min(site.BUDGET, -(-rows // site.PAGE_ROWS) + (rows if args.details else 0))
        return "ok", {"dry_run": True, "estimated_requests": estimate, "max_requests": site.BUDGET_ALL if every else site.BUDGET, "items": []}
    if name == "diff":
        data = history.diff(client.database, query)
        return ("ok" if data["items"] else "empty"), data
    if name == "snapshot":
        client.fresh = True
        client.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with client.database.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = site.fetch_search(client, query, progress=progress, command=name, warnings=warnings,
                                     budget=site.BUDGET_ALL)
            if data["next_cursor"]:  # a partial snapshot would make diff report the unread rest as removed
                warnings.append(f"The snapshot needs more than {site.BUDGET_ALL} requests, so it was not saved. Narrow the filters.")
                snapshot = {"snapshot_id": None}
            else:
                snapshot = history.store(client.database, query, data["items"])
        return "ok", {**snapshot, "pages": data["pages"], "next_cursor": data["next_cursor"],
                      "truncated": data["next_cursor"] is not None, "max_requests": site.BUDGET_ALL}
    page, offset = args.cursor
    every = args.all
    budget = site.BUDGET_ALL if every else site.BUDGET
    data = site.fetch_search(client, query, page, offset, None if every else args.limit, progress, command=name,
                             warnings=warnings, details=args.details, budget=budget)
    data["truncated"] = data["next_cursor"] is not None
    return ("ok" if data["items"] else "empty"), data


def project(rows, wanted):
    known = {key for row in rows for key in row}
    for field in wanted:
        if rows and field not in known:
            close = difflib.get_close_matches(field, sorted(known), 1, 0.6)
            raise Failure(2, "usage", f"unknown field {field!r} in --fields", (f"Did you mean {close[0]!r}? " if close else "") +
                          "The fields of this command's rows: " + ", ".join(sorted(known)) + ".")
    return [{field: row.get(field) for field in wanted} for row in rows]


def emit_rows(rows, export_format):
    if export_format == "jsonl":
        for row in rows:
            print(json.dumps(row, ensure_ascii=False, allow_nan=False))
        return
    headers = list(dict.fromkeys(key for row in rows for key in row))
    if not headers:
        return
    writer = csv.DictWriter(sys.stdout, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: json.dumps(value, ensure_ascii=False, allow_nan=False)
                         if isinstance(value, (list, dict)) else value for key, value in row.items()})


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        return execute(argv)
    except BrokenPipeError:
        # Prevent a second flush of the closed stdout at interpreter shutdown.
        sys.stdout = open("/dev/null", "w", encoding="utf-8")
        return 1


def execute(argv):
    args, client = None, None
    warnings = []
    progress = {"pages": 0, "matched_rows": 0, "detail_pages": 0}
    try:
        args = parser().parse_args(argv)
        if args.json and getattr(args, "format", None):
            raise Failure(2, "usage", "Choose either --json or --format.")
        client = Site(getattr(args, "fresh", False))
        outcome, data = run(client, args, progress, warnings)
        if getattr(args, "fields", None) and isinstance(data, dict):
            data["items"] = project(data["items"], args.fields)
        if isinstance(data, dict) and args.command in {"search", "snapshot", "drift", "doctor", "raw"}:
            data.update(requests=client.requests, cache_hits=client.cache_hits)
        envelope = {"schema_version": 2, "ok": True, "outcome": outcome,
                    "exit_code": 0, "data": data, "error": None}
    except (Failure, OSError, sqlite3.Error, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as error:
        if not isinstance(error, Failure):
            code = 1 if isinstance(error, (OSError, sqlite3.Error)) or client is None else 4
            error = Failure(code, "local_failure" if code == 1 else "invalid_data",
                            f"Could not complete the command ({type(error).__name__}).")
        if client:
            progress.update(requests=client.requests, cache_hits=client.cache_hits)
        envelope = {
            "schema_version": 2, "ok": False, "outcome": error.code, "exit_code": error.exit_code,
            "data": progress if client else None,
            "error": {"code": error.code, "message": str(error), "retryable": error.retryable,
                      "write_happened": False, "next_step": error.next_step},
        }
    if warnings:
        if "--json" in argv:
            envelope["warnings"] = list(dict.fromkeys(warnings))
        else:
            for warning in dict.fromkeys(warnings):
                print(warning, file=sys.stderr)
    if "--json" in argv:
        print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    elif args and args.command == "selftest" and envelope["data"] and "checks" in envelope["data"]:
        emit_selftest(envelope["data"]["checks"], sys.stdout if envelope["ok"] else sys.stderr)
    elif not envelope["ok"]:
        error = envelope["error"]
        print(" ".join(filter(None, [error["message"], error["next_step"]])), file=sys.stderr)
    elif getattr(args, "format", None):
        data = envelope["data"]
        rows = data.get("items", [data]) if data else []
        emit_rows(rows, args.format)
    else:
        print(json.dumps(envelope["data"], ensure_ascii=False, indent=2, allow_nan=False))
    return envelope["exit_code"]
