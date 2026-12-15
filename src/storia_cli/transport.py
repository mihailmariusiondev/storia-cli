"""Unauthenticated, same-origin GET transport with a shared request clock."""
import hashlib
import json
import os
import random
import re
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import fcntl

ORIGIN = "https://www.storia.ro"
AGENT = "storia-cli"
ROBOTS = "/robots.txt"
MAX_BODY = 16 * 1024 * 1024
EXIT = {
    0: "success",
    1: "local failure",
    2: "usage",
    3: "authentication required",
    4: "upstream failure or unverified response",
    5: "blocked",
}


class Failure(Exception):
    def __init__(self, exit_code, code, message, next_step=None, retryable=False):
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.next_step = next_step
        self.retryable = retryable


def utc(seconds=None):
    stamp = time.time() if seconds is None else seconds
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")


def xdg(kind, fallback):
    # The XDG spec ignores relative directory overrides.
    value = Path(os.environ.get(f"XDG_{kind}_HOME") or fallback).expanduser()
    return (value if value.is_absolute() else Path(fallback).expanduser()) / "storia"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     delete=False) as handle:
        try:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)


def settings():
    path = xdg("CONFIG", "~/.config") / "config"
    names = {"STORIA_MAX_AGE": 300, "STORIA_TIMEOUT": 20}
    file_values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in names:
                file_values[key.strip()] = value.strip().strip("\"'")
    values = {}
    for key, default in names.items():
        try:
            values[key] = int(os.environ.get(key, file_values.get(key, default)))
            if not 0 <= values[key] <= 86400 or key == "STORIA_TIMEOUT" and values[key] == 0:
                raise ValueError
        except ValueError:
            raise Failure(2, "invalid_config", f"Invalid integer setting {key}.") from None
    return path, values, sorted(file_values), sorted(names.keys() & os.environ.keys())


def normalize_rep(value):
    def normalize_escape(match):
        decoded = unquote(match[0])
        if re.fullmatch(r"[A-Za-z0-9._~-]", decoded):
            return decoded
        return match[0].upper()

    return re.sub(r"%[a-fA-F0-9]{2}", normalize_escape, quote(value, safe="/?&=:%*+$,;@!()'[]"))


def robots_rules(body):
    groups = []
    agents, rules = [], []
    for line in body.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent" and value:
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif key in {"allow", "disallow"} and agents:
            rules.append((key == "allow", normalize_rep(value)))
    groups.append((agents, rules))
    selected = [rules for agents, rules in groups if AGENT in agents]
    if not selected:
        selected = [rules for agents, rules in groups if "*" in agents]
    return [(allow, rule) for group in selected for allow, rule in group if rule.startswith("/")]


def robots_allows(rules, path):
    path = normalize_rep(path)
    matches = []
    for allow, rule in rules:
        literal = rule.removesuffix("$")
        pattern = ".*".join(re.escape(segment) for segment in literal.split("*"))
        if re.match(pattern + (r"\Z" if rule.endswith("$") else ""), path):
            matches.append((len(literal), allow))
    return max(matches, default=(0, True))[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def retry_delay(headers, default):
    value = headers.get("Retry-After", "")
    try:
        seconds = int(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return default
    return max(1, seconds) if seconds >= 0 else default


def challenge(status, headers, body):
    if status in {403, 429} or headers.get("cf-mitigated") == "challenge":
        return True
    if headers.get("x-amzn-waf-action", "").lower() in {"captcha", "challenge"}:
        return True
    sample = body[:12000].lower()
    if '__next_data__' in sample:
        return False
    return any(marker in sample for marker in (
        "captcha-delivery.com", "cf-chl-", "<title>just a moment",
        "request blocked.", "awswafcaptcha",
    ))


class Site:
    def __init__(self, fresh=False):
        self.config, self.values, self.file_names, self.env_names = settings()
        self.cache = xdg("CACHE", "~/.cache")
        self.state = xdg("STATE", "~/.local/state")
        self.clock = self.state / "clock.json"
        self.database = xdg("DATA", "~/.local/share") / "history.sqlite3"
        self.fresh = fresh
        self.requests = 0
        self.cache_hits = 0
        self.robots = self.cache / "robots.json"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def cached_robots(self):
        return read_json(self.robots)

    def block(self, shared, status, headers, context):
        shared["cooldown_until"] = time.time() + retry_delay(headers, 86400)
        shared["block_context"] = context
        shared["last_block_status"] = status
        save_json(self.clock, shared)
        raise Failure(5, "site_blocked", f"Storia blocked the {context} GET (HTTP {status}).",
                      f"Wait until {utc(shared['cooldown_until'])}.", True)

    def _get(self, path, shared):
        time.sleep(max(0, shared.get("last_request", 0) + random.uniform(10, 11) - time.time()))
        self.requests += 1
        response = None
        try:
            request = Request(ORIGIN + path, method="GET", headers={"User-Agent": AGENT})
            try:
                response = self.opener.open(request, timeout=self.values["STORIA_TIMEOUT"])
            except HTTPError as failure:
                response = failure
            with closing(response):
                status, headers = response.code, response.headers
                body = "" if status in {403, 429} else response.read(MAX_BODY + 1).decode("utf-8", "replace")
        except (URLError, OSError) as failure:
            raise Failure(4, "connection_failed", f"Storia request failed ({type(failure).__name__}).",
                          "Check connectivity before retrying.", True) from None
        finally:
            shared["last_request"] = time.time()
            save_json(self.clock, shared)
        if challenge(status, headers, body):
            self.block(shared, status, headers, "robots.txt" if path == ROBOTS else "page")
        if status == 401:
            raise Failure(3, "authentication_required", "Storia requested authentication.",
                          "Use an anonymously available public listing or search URL.")
        if status >= 500:
            shared["backoff_until"] = time.time() + retry_delay(headers, 60)
            save_json(self.clock, shared)
        if len(body) > MAX_BODY:
            raise Failure(4, "response_too_large", "The response exceeded the size limit.")
        return status, headers, body

    def _robots(self, shared, force=False):
        saved = self.cached_robots()
        if not force and saved.get("expires", 0) > time.time():
            return saved
        status, headers, body = self._get(ROBOTS, shared)
        if status not in {200, 404, 410} or status == 200 and body.lstrip().startswith("<"):
            raise Failure(4, "robots_unverified", f"Could not verify robots.txt (HTTP {status}).")
        age = min(self.values["STORIA_MAX_AGE"], 86400)
        seconds = re.search(r"\bmax-age=(\d+)", headers.get("Cache-Control", ""), re.I)
        if seconds:
            age = min(age, int(seconds[1]))
        saved = {"status": status, "rules": robots_rules(body) if status == 200 else [],
                 "retrieved_utc": utc(), "expires": time.time() + age}
        save_json(self.robots, saved)
        return saved

    def get(self, path, *, robots_only=False):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "request.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            shared = read_json(self.clock)
            for key, code, message in (
                ("cooldown_until", 5, "Storia cooldown is active."),
                ("backoff_until", 4, "Storia server-error backoff is active."),
            ):
                if shared.get(key, 0) > time.time():
                    raise Failure(code, key, message, f"Wait until {utc(shared[key])}.", True)
            rules = self._robots(shared, force=robots_only)
            if robots_only:
                return rules
            seen = set()
            while path not in seen and len(seen) < 5:
                seen.add(path)
                if not robots_allows(rules["rules"], path):
                    raise Failure(5, "robots_disallowed", "robots.txt disallows this Storia path.")
                cache_path = self.cache / (hashlib.sha256(path.encode()).hexdigest() + ".json")
                saved = read_json(cache_path)
                age = self.values["STORIA_MAX_AGE"]
                if not self.fresh and saved and time.time() - saved["time"] < age and time.time() < saved["expires"]:
                    self.cache_hits += 1
                    return saved
                status, headers, body = self._get(path, shared)
                if status in {301, 302, 303, 307, 308}:
                    target = urlsplit(urljoin(ORIGIN + path, headers.get("Location", "")))
                    if f"{target.scheme}://{target.netloc}" != ORIGIN or not public_path(target.path) or not public_query(target.query):
                        raise Failure(4, "redirect_out_of_scope", "Redirect left the supported public Storia routes.")
                    path = target.path + ("?" + target.query if target.query else "")
                    continue
                if status != 200 and status not in {404, 410}:
                    raise Failure(4, "http_error", f"Storia returned HTTP {status}.",
                                  retryable=status >= 500)
                cache_control = headers.get("Cache-Control", "").lower()
                max_age = re.search(r"\bmax-age=(\d+)", cache_control)
                stamp = time.time()
                saved = {"status": status, "body": body, "time": stamp, "source_url": ORIGIN + path,
                         "expires": stamp + min(age, int(max_age[1]) if max_age else age)}
                if status == 200 and age and not re.search(r"\b(?:no-store|no-cache|private)\b", cache_control):
                    save_json(cache_path, saved)
                return saved
            raise Failure(4, "redirect_loop", "Too many redirects within Storia.")


def public_path(path):
    return bool(re.fullmatch(
        r"(?:/_next/data/[A-Za-z0-9_-]+)?/ro/(?:rezultate/[A-Za-z0-9/-]+|oferta/[A-Za-z0-9_-]+|ansamblu/[A-Za-z0-9_-]+"
        r"|companii/(?:agentii|dezvoltatori)/(?:lista(?:/[a-z0-9-]+){0,2}|[a-z0-9-]+-ID[0-9]+)/?)(?:\.json)?",
        path,
    ))


def public_query(query):
    page = r"page=[1-9][0-9]{0,7}"  # companies and projects use page only
    return not query or bool(re.fullmatch(rf"by=(?:LATEST|PRICE)&direction=(?:ASC|DESC)(?:&{page})?|{page}", query))
