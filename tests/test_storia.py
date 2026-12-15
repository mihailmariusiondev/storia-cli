import csv
import io
import json
import shutil
import socket
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest
from pytest_socket import SocketBlockedError

from storia_cli import site, transport
from storia_cli.cli import main, parser

SEARCH = "/ro/rezultate/vanzare/apartament/brasov/brasov"
DETAIL = "/ro/oferta/sample-apartment-IDTest1"
QUERY = ["--county", "Brașov", "--city", "Brașov"]


class Response(io.BytesIO):
    def __init__(self, status, body, headers=None):
        super().__init__(body.encode())
        self.code = status
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value


@pytest.fixture(autouse=True)
def xdg_tmp(monkeypatch, tmp_path):
    for kind in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{kind}_HOME", str(tmp_path / kind))
    for name in ("STORIA_MAX_AGE", "STORIA_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)


@pytest.fixture
def http(monkeypatch):
    """Simulate native HTTP responses at the open() boundary."""
    calls = []
    routes = {"/robots.txt": (200, "User-agent: *\nDisallow:\n")}

    def open_request(request, timeout):
        assert request.get_method() == "GET" and request.data is None
        assert not request.has_header("Authorization") and not request.has_header("Cookie")
        path = request.full_url.removeprefix(transport.ORIGIN)
        calls.append(path)
        response = Response(*routes[path])
        if response.code >= 300:
            raise HTTPError(request.full_url, response.code, "", response.headers, response)
        return response

    monkeypatch.setattr(transport, "build_opener",
                        lambda *_: type("MockOpener", (), {"open": staticmethod(open_request)})())
    return routes, calls


def document(kind):
    return site.resource("fixtures.json")[kind]


def props(page):
    return page["props"]["pageProps"]


def html(page):
    return '<script type="application/json" id="__NEXT_DATA__">' + json.dumps(page) + "</script>"


def envelope(capsys, *args, code=0):
    assert main(list(args)) == code
    result = json.loads(capsys.readouterr().out)
    assert set(result) - {"warnings"} == {"schema_version", "ok", "outcome", "exit_code", "data", "error"}
    assert all(isinstance(warning, str) for warning in result.get("warnings", []))
    assert result["schema_version"] == 2 and result["exit_code"] == code
    assert result["ok"] is (code == 0)
    if code:
        assert set(result["error"]) == {"code", "message", "retryable", "write_happened", "next_step"}
        assert result["error"]["write_happened"] is False
    else:
        assert result["error"] is None
    return result


def test_socket_guard():
    with pytest.warns(UserWarning, match="socket"), pytest.raises(SocketBlockedError):
        socket.socket()


def test_every_help(capsys):
    subcommands = next(action for action in parser()._actions if action.dest == "command")
    assert set(subcommands.choices) == {"search", "detail", "snapshot", "diff", "history", "raw", "doctor", "drift", "selftest",
                                         "agencies", "developers", "agency", "developer", "project"}
    for name in subcommands.choices:
        with pytest.raises(SystemExit) as exit_info:
            main([name, "--help"])
        assert exit_info.value.code == 0
        assert "usage: storia " + name in capsys.readouterr().out


def test_doctor_and_contract(capsys, monkeypatch, tmp_path):
    config = tmp_path / "CONFIG/storia/config"
    config.parent.mkdir(parents=True)
    config.write_text("STORIA_MAX_AGE=8\nUNRECOGNIZED=ignored\n", encoding="utf-8")
    monkeypatch.setenv("STORIA_MAX_AGE", "13")
    assert transport.Site().values["STORIA_MAX_AGE"] == 13
    doctor = envelope(capsys, "--json", "doctor")["data"]
    assert doctor["config_names_present"] == doctor["env_names_present"] == ["STORIA_MAX_AGE"]
    assert doctor["auth_source"] == "none" and doctor["secret_names_present"] == []
    assert doctor["requests"] == 0 and doctor["robots"]["state"] == "unchecked"
    assert set(doctor["exit_codes"]) == set("012345")
    envelope(capsys, "search", "--json", "--pri-max", "3", code=2)
    envelope(capsys, "--js", "doctor", "--json", code=2)
    envelope(capsys, "search", "--json", "--city", "Ștefănești", code=2)  # two towns share the name
    envelope(capsys, "search", "--json", "--city", "Rășinari", code=2)  # a village: --county needed
    envelope(capsys, "search", "--json", "--price-min", "nan", code=2)
    monkeypatch.setenv("STORIA_TIMEOUT", "0")
    envelope(capsys, "doctor", "--json", code=2)


@pytest.mark.parametrize("status,expected", [(401, 3), (403, 5), (429, 5), (500, 4), (200, 5)])
def test_http_failure_halts_across_clients(http, capsys, status, expected):
    routes, calls = http
    headers = {"Retry-After": "60"}
    if status == 200:
        headers["cf-mitigated"] = "challenge"
    routes["/robots.txt"] = (status, "Unavailable", headers)
    result = envelope(capsys, "doctor", "--json", "--live", code=expected)
    assert result["data"]["requests"] == 1
    if expected == 5:
        doctor = result["data"]["doctor"]
        assert doctor["robots"]["state"] == "blocked"
        assert doctor["robots"]["status"] == status and doctor["cooldown_until_utc"]
    if status != 401:
        result = envelope(capsys, "--json", "search", *QUERY, code=expected)
        assert result["data"]["requests"] == 0
    assert calls == ["/robots.txt"]


def test_robots_rules_and_redirect(http, capsys):
    routes, calls = http
    routes["/robots.txt"] = (200, "User-agent: *\nDisallow: /ro/\nAllow: /ro/rezultate/*/brasov$\n")
    routes[SEARCH] = (302, "", {"Location": DETAIL})
    result = envelope(capsys, "search", *QUERY, "--json", code=5)
    assert result["error"]["code"] == "robots_disallowed" and calls == ["/robots.txt", SEARCH]
    assert transport.robots_allows(transport.robots_rules("User-agent: *\nDisallow: /ro/\n"
                                                         "User-agent: storia-cli\nAllow: /ro/"), SEARCH)
    assert not transport.robots_allows(transport.robots_rules("User-agent: *\nDisallow: /off%2fer"), "/off%2Fer")


def test_cache_max_age_and_jitter(http, capsys, monkeypatch):
    routes, calls = http
    waits = []
    now = 1000
    monkeypatch.setattr(transport.time, "time", lambda: now)
    monkeypatch.setattr(transport.time, "sleep", waits.append)
    monkeypatch.setattr(transport.random, "uniform", lambda *_: 1.5)
    routes[SEARCH] = (200, html(document("search")), {"Cache-Control": "max-age=2"})
    envelope(capsys, "search", *QUERY, "--json")
    assert waits == [0, 1.5]
    result = envelope(capsys, "search", *QUERY, "--json")["data"]
    assert (result["requests"], result["cache_hits"]) == (0, 1)
    original_retrieved = result["items"][0]["retrieved_utc"]
    now += 3
    result = envelope(capsys, "search", *QUERY, "--json")["data"]
    assert (result["requests"], result["cache_hits"]) == (1, 0)
    assert result["items"][0]["retrieved_utc"] > original_retrieved
    envelope(capsys, "search", *QUERY, "--fresh", "--json")
    assert calls == ["/robots.txt", SEARCH, SEARCH, SEARCH]


def test_public_search_full_pagination_details_and_filters(http, capsys):
    routes, calls = http
    first = document("search")
    ads = props(first)["data"]["searchAds"]
    ads["pagination"].update(totalPages=2, totalItems=2)
    page_two = document("search")
    second_ads = props(page_two)["data"]["searchAds"]
    second_ads["pagination"].update(currentPage=2, totalPages=2, totalItems=2)
    second_ads["items"] = second_ads["items"][1:]
    routes[SEARCH] = (200, html(first))
    routes[SEARCH + "?page=2"] = (200, html(page_two))
    routes[DETAIL] = (200, html(document("detail")))
    routes["/ro/oferta/second-apartment-IDTest2"] = (404, "")
    result = envelope(capsys, "search", *QUERY, "--all", "--details", "--json")["data"]
    assert [row["id"] for row in result["items"]] == ["11000001", "11000002"]
    assert (result["pages"], result["requests"], result["next_cursor"]) == (2, 5, None)
    assert result["items"][0]["detail_outcome"] == "ok" and result["items"][1]["detail_outcome"] == "not_found"
    assert calls == ["/robots.txt", SEARCH, DETAIL, "/ro/oferta/second-apartment-IDTest2", SEARCH + "?page=2"]  # a detail follows its card
    command = ["search", *QUERY, "--seller", "agency", "--floor-min", "2", "--rooms-min", "3",
               "--surface-min", "65", "--price-max", "125000", "--currency", "EUR"]
    assert main(command + ["--format", "csv"]) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert [row["id"] for row in rows] == ["11000002"]
    assert main(command + ["--format", "jsonl"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "11000002"
    result = envelope(capsys, "search", *QUERY, "--limit", "1", "--json")["data"]
    assert result["next_cursor"] == "1:1" and result["truncated"] is True
    fields = envelope(capsys, "search", *QUERY, "--limit", "1", "--fields", "id,url", "--json")["data"]
    assert [set(row) for row in fields["items"]] == [{"id", "url"}]
    bad = envelope(capsys, "search", *QUERY, "--fields", "idd", "--json", code=2)["error"]
    assert "'idd'" in bad["message"] and "Did you mean 'id'?" in bad["next_step"]
    next_result = envelope(capsys, "search", *QUERY, "--cursor", "1:1", "--limit", "1", "--json")["data"]
    assert [row["id"] for row in next_result["items"]] == ["11000002"]


def test_detail_raw_drifts_and_missing(http, capsys):
    routes, calls = http
    page = document("detail")
    props(page)["ad"]["contactDetails"] = {"phone": "unpublished"}
    routes[DETAIL] = (200, html(page))
    detail = envelope(capsys, "detail", DETAIL, "--json")["data"]
    assert detail["price"] == {"value": 96000, "currency": "EUR"}
    assert (detail["floor"], detail["total_floors"], detail["year_built"]) == (0, 4, 1990)
    assert detail["address_text"] == "Example Street" and detail["neighbourhood"] == "Example District"
    assert detail["coordinates"]["latitude"] == 45.0 and detail["map_details"]["radius"] == 150
    assert detail["price_history"] is detail["previous_price"] is detail["view_count"] is detail["built_m2"] is None
    assert detail["url"] == detail["source_url"] and detail["retrieved_utc"]
    assert "contactDetails" not in detail["listing_fields"]
    data_path = f"/_next/data/{page['buildId']}{DETAIL}.json"
    routes[data_path] = (200, json.dumps({"pageProps": props(page)}))
    raw = envelope(capsys, "raw", data_path, "--json")["data"]
    assert "contactDetails" not in raw["payload"]["ad"]
    assert envelope(capsys, "drift", "--json")["data"]["requests"] == 0
    assert envelope(capsys, "drift", "--live", "--url", DETAIL, "--json")["data"]["build_id"] == page["buildId"]
    del props(page)["ad"]["images"]
    routes[DETAIL] = (200, html(page))
    assert envelope(capsys, "drift", "--live", "--url", DETAIL, "--json", code=4)["error"]["code"] == "drift"
    routes[DETAIL] = (410, "")
    assert envelope(capsys, "detail", DETAIL, "--fresh", "--json")["outcome"] == "not_found"


def test_invalid_urls_do_not_contact_site(http, capsys):
    _, calls = http
    for path in ("https://example.invalid/ro/oferta/example", "/api/private",
                 "/ro/oferta/example?token=hidden", "/ro/oferta/../example"):
        envelope(capsys, "raw", path, "--json", code=2)
    assert calls == []


def test_snapshot_history_diff_and_partial_failure(http, capsys):
    routes, calls = http
    page = document("search")
    routes[SEARCH] = (200, html(page))
    first = envelope(capsys, "snapshot", *QUERY, "--json")["data"]
    ads = props(page)["data"]["searchAds"]
    ads["items"][0]["totalPrice"]["value"] -= 1000
    replacement = ads["items"][1]
    replacement.update(id=11000003, slug="new-apartment-IDTest3")
    routes[SEARCH] = (200, html(page))
    second = envelope(capsys, "snapshot", *QUERY, "--json")["data"]
    assert second["snapshot_id"] == first["snapshot_id"] + 1
    assert len(envelope(capsys, "history", "11000001", "--json")["data"]["items"]) == 2
    result = envelope(capsys, "diff", *QUERY, "--json")["data"]
    assert [row["change"] for row in result["items"]] == ["repriced", "removed", "new"]
    ads["pagination"]["totalPages"] = 2
    routes[SEARCH] = (200, html(page))
    routes[SEARCH + "?page=2"] = (429, "blocked")
    result = envelope(capsys, "snapshot", *QUERY, "--json", code=5)
    assert result["data"]["pages"] == 1
    assert envelope(capsys, "diff", *QUERY, "--json")["data"]["latest"]["id"] == second["snapshot_id"]
    assert envelope(capsys, "diff", "--county", "Sibiu", "--json")["outcome"] == "empty"
    assert calls == ["/robots.txt", SEARCH, SEARCH, SEARCH, SEARCH + "?page=2"]


def test_example_config_and_environment_override(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "config.example"
    config = tmp_path / "example" / "storia" / "config"
    config.parent.mkdir(parents=True)
    shutil.copyfile(example, config)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "example"))
    for name in ("STORIA_MAX_AGE", "STORIA_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)

    assert transport.settings()[1:3] == (
        {"STORIA_MAX_AGE": 300, "STORIA_TIMEOUT": 20}, ["STORIA_MAX_AGE", "STORIA_TIMEOUT"]
    )
    config.write_text(config.read_text().replace("=20", "='30'"))
    assert transport.settings()[1]["STORIA_TIMEOUT"] == 30
    monkeypatch.setenv("STORIA_TIMEOUT", "40")
    assert transport.settings()[1]["STORIA_TIMEOUT"] == 40


def test_town_finds_its_county_and_native_sort(http, capsys):
    routes, calls = http
    sorted_page = document("search")
    props(sorted_page)["data"]["searchAds"]["pagination"].update(totalPages=1, totalItems=2)
    routes[SEARCH + "?by=PRICE&direction=ASC"] = (200, html(sorted_page))
    result = envelope(capsys, "search", "--city", "Brașov", "--sort", "price-asc", "--json")["data"]  # no --county
    assert result["items"] and calls == ["/robots.txt", SEARCH + "?by=PRICE&direction=ASC"]
    assert site.search_path({**site.search_query(parser().parse_args(["search", "--city", "București"]))}, 2) == \
        "/ro/rezultate/vanzare/apartament/bucuresti?page=2"


@pytest.mark.parametrize("command", ["search", "snapshot", "raw", "drift"])
@pytest.mark.parametrize("field", ["id", "slug", "title"])
def test_schema_checks_each_search_card(http, capsys, command, field):
    routes, _ = http
    page = document("search")
    del props(page)["data"]["searchAds"]["items"][1][field]
    routes[SEARCH] = (200, html(page))
    flags = {"search": [*QUERY, "--limit", "1"], "snapshot": QUERY, "raw": [SEARCH],
             "drift": ["--live", "--url", SEARCH]}[command]
    result = envelope(capsys, command, *flags, "--soft-drift", "--json", code=4)
    error = result["error"]
    assert error["code"] == "drift"
    assert f"storia {command}: pageProps.data.searchAds.items[1].{field}" in error["message"]
    assert error["next_step"] == "Report the named field and command to the CLI maintainer."
    assert not transport.Site().database.exists()


@pytest.mark.parametrize("value", [None, {}, "", [], 7])
@pytest.mark.parametrize("soft_flag", [[], ["--soft-drift"]])
def test_optional_drift_warns_and_leaves_other_fields(http, capsys, value, soft_flag):
    routes, _ = http
    page = document("search")
    props(page)["data"]["searchAds"]["items"][0]["location"] = value
    props(page)["data"]["searchAds"]["items"][0]["futureField"] = {"new": True}
    routes[SEARCH] = (200, html(page))
    result = envelope(capsys, "search", *QUERY, *soft_flag, "--json")
    row = result["data"]["items"][0]
    assert row["id"] == "11000001" and row["address"] is None
    reason = "is null or empty" if value != 7 else "must be object"
    assert f"storia search: pageProps.data.searchAds.items[0].location {reason}." in result["warnings"]
    assert not any("futureField" in warning for warning in result["warnings"])


def test_optional_nested_drift_keeps_siblings(http, capsys):
    routes, _ = http
    page = document("detail")
    ad = props(page)["ad"]
    ad["images"].append({"url": 100})
    del ad["description"]
    ad["location"]["reverseGeocoding"] = {"locations": [False, {"locationLevel": {"new": True}}]}
    props(page)["unifiedAd"]["lifecycle"] = "unavailable"
    routes[DETAIL] = (200, html(page))
    result = envelope(capsys, "detail", DETAIL, "--json")
    row = result["data"]
    assert row["description"] is None and row["photo_urls"] == ["https://example.invalid/photo.jpg"]
    for field in ("ad.description", "ad.images[1].url", "ad.location.reverseGeocoding.locations[0]",
                  "ad.location.reverseGeocoding.locations[1].locationLevel", "unifiedAd.lifecycle"):
        assert any(f"storia detail: pageProps.{field} " in warning for warning in result["warnings"])


@pytest.mark.parametrize("body", [{}, {"ad": None}, {"ad": []}, {"ad": 42}])
def test_missing_or_malformed_optional_ad(http, capsys, body):
    routes, _ = http
    routes[DETAIL] = (200, json.dumps({"pageProps": body}))
    result = envelope(capsys, "detail", DETAIL, "--json")
    assert result["data"] is None and result["outcome"] == "not_found"
    assert any("storia detail: pageProps.ad " in warning for warning in result["warnings"])
    raw = envelope(capsys, "raw", DETAIL, "--json")
    assert raw["outcome"] == "ok" and raw["data"]["payload"] == body


def test_selftest_drift_names_command_and_field(http, capsys):
    routes, _ = http
    routes[SEARCH] = (200, html(document("search")))
    page = document("detail")
    del props(page)["ad"]["id"]
    routes[DETAIL] = (200, html(page))
    result = envelope(capsys, "selftest", "--live", "--json", code=4)
    failures = [row for row in result["data"]["checks"] if row["status"] == "fail"]
    assert {(row["command"], row["reason"]) for row in failures} == {
        ("detail", "storia detail: pageProps.ad.id is missing."),
    }

def test_replay_and_empty_response_variants(http, capsys):
    routes, _ = http
    replay = envelope(capsys, "drift", "--json")["data"]["checks"]
    assert {check["kind"] for check in replay} == {"search", "detail"}
    assert all(check["sample_present"] for check in replay)
    routes[SEARCH] = (200, json.dumps({"pageProps": {"data": {"searchAds": {"__typename": "NoAds"}}}}))
    routes[DETAIL] = (200, json.dumps({"pageProps": {"ad": None}}))
    assert envelope(capsys, "search", *QUERY, "--json")["outcome"] == "empty"
    assert envelope(capsys, "detail", DETAIL, "--json")["outcome"] == "not_found"
    assert envelope(capsys, "drift", "--live", "--url", DETAIL, "--json")["data"]["sample_present"] is False


def test_network_failure_next_step_and_retry(http, capsys, monkeypatch):
    from urllib.error import URLError

    routes, calls = http
    opener = transport.build_opener
    request = opener().open

    def disconnected(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(transport, "build_opener",
                        lambda *_: type("MockOpener", (), {"open": staticmethod(disconnected)})())
    result = envelope(capsys, "doctor", "--live", "--json", code=4)
    assert result["error"]["next_step"] == "Check connectivity before retrying."
    assert result["error"]["retryable"] is True and calls == []

    monkeypatch.setattr(transport, "build_opener", lambda *_: type("MockOpener", (), {"open": staticmethod(request)})())
    routes[SEARCH] = (200, html(document("search")))
    assert envelope(capsys, "search", *QUERY, "--json")["outcome"] == "ok"


def test_offline_and_live_selftest(http, capsys):
    routes, calls = http
    offline = envelope(capsys, "selftest", "--json")["data"]["checks"]
    assert len(offline) == 8 and all(row["status"] == "ok" for row in offline)
    assert not transport.Site().database.exists()
    assert calls == []
    routes[SEARCH] = (200, html(document("search")))
    routes[DETAIL] = (200, html(document("detail")))
    live = envelope(capsys, "selftest", "--live", "--json")["data"]["checks"]
    assert len(live) == 8
    assert {row["command"] for row in live if row["status"] == "n.a."} == {"snapshot"}
    assert all(row["status"] == "ok" for row in live if row["command"] != "snapshot")
    assert calls == ["/robots.txt", SEARCH, DETAIL, SEARCH, SEARCH]
    assert not transport.Site().database.exists()


def test_live_selftest_does_not_make_requests_on_cooldown(http, capsys):
    routes, calls = http
    routes["/robots.txt"] = (403, "", {"Retry-After": "90"})
    first = envelope(capsys, "doctor", "--live", "--json", code=5)
    assert first["error"]["next_step"] == "Wait until " + first["data"]["doctor"]["cooldown_until_utc"] + "."
    blocked = envelope(capsys, "selftest", "--live", "--json", code=5)
    assert blocked["data"]["requests"] == 0
    assert {row["command"] for row in blocked["data"]["checks"] if row["status"] == "fail"} == {
        "search", "detail", "raw", "drift", "doctor",
    }
    assert calls == ["/robots.txt"]


@pytest.mark.parametrize("status, headers", [
    (403, {}), (429, {}), (200, {"cf-mitigated": "challenge"}),
])
def test_cooldown_guidance_recovers_only_after_the_deadline(http, capsys, monkeypatch, status, headers):
    routes, calls = http
    now = [100000.0]
    monkeypatch.setattr(transport.time, "time", lambda: now[0])
    routes[SEARCH] = (status, "Blocked", {"Retry-After": "60", **headers})
    result = envelope(capsys, "search", *QUERY, "--json", code=5)
    assert result["error"]["next_step"] == f"Wait until {transport.utc(now[0] + 60)}."
    routes[SEARCH] = (200, html(document("search")))
    now[0] += 59
    envelope(capsys, "search", *QUERY, "--json", code=5)
    assert calls == ["/robots.txt", SEARCH]
    now[0] += 1
    assert envelope(capsys, "search", *QUERY, "--json")["data"]["items"]
    assert calls == ["/robots.txt", SEARCH, SEARCH]


def test_unexpected_auth_suggests_anonymous_public_route(http, capsys):
    routes, calls = http
    routes[DETAIL] = (401, "Authentication required")
    routes[SEARCH] = (200, html(document("search")))
    result = envelope(capsys, "detail", DETAIL, "--json", code=3)
    assert result["error"]["next_step"] == "Use an anonymously available public listing or search URL."
    assert result["error"]["retryable"] is False
    assert envelope(capsys, "search", *QUERY, "--json")["data"]["items"]
    assert calls == ["/robots.txt", DETAIL, SEARCH]


@pytest.mark.parametrize("argument,value", [
    ("--limit", "0"), ("--limit", "1001"), ("--surface-min", "-1"),
    ("--price-min", "inf"), ("--cursor", "0:0"), ("--cursor", "1:01"),
])
def test_invalid_search_values_fail_before_transport(http, capsys, argument, value):
    _, calls = http
    envelope(capsys, "search", "--json", argument, value, code=2)
    assert calls == []


def test_required_drift_checks_nonempty_slug_and_numeric_id(http, capsys):
    routes, _ = http
    page = document("detail")
    ad = props(page)["ad"]
    for key, value in (("slug", ""), ("id", True), ("id", 0), ("id", "nonnumeric")):
        before = ad[key]
        ad[key] = value
        routes[DETAIL] = (200, html(page))
        result = envelope(capsys, "detail", DETAIL, "--fresh", "--json", code=4)
        assert result["error"]["code"] == "drift" and f"pageProps.ad.{key}" in result["error"]["message"]
        ad[key] = before


# Chaos matrix: corrupt state, unrecognised pages, server-error backoff.
@pytest.mark.parametrize("name", ["clock.json"])
@pytest.mark.parametrize("garbage", ["", "{not json", '"x"', "[]"])
def test_corrupt_clock_file_never_ends_ok(http, capsys, tmp_path, name, garbage):
    _, calls = http
    path = tmp_path / "STATE" / "storia"
    path.mkdir(parents=True)
    (path / name).write_text(garbage)
    assert main(["search", *QUERY, "--json"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False and result["error"]["code"]


@pytest.mark.parametrize("body", ["", "<html></html>", "\x00\xff garbage", '{"error":"login"}'])
@pytest.mark.parametrize("command", [["search", *QUERY], ["detail", DETAIL]])
def test_200_without_page_data_is_drift_not_ok(http, capsys, body, command):
    routes, _ = http
    routes[SEARCH] = routes[DETAIL] = (200, body)
    result = envelope(capsys, *command, "--json", code=4)
    assert result["ok"] is False and result["error"]["code"] == "drift"


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_error_backs_off_and_refuses_next_read_offline(http, capsys, monkeypatch, status):
    routes, calls = http
    now = [100000.0]
    monkeypatch.setattr(transport.time, "time", lambda: now[0])
    routes[DETAIL] = (status, "", {"Retry-After": "30"})
    result = envelope(capsys, "detail", DETAIL, "--json", code=4)
    assert result["error"]["retryable"] is True
    envelope(capsys, "detail", DETAIL, "--json", code=4)
    assert calls == ["/robots.txt", DETAIL]
    routes[DETAIL] = (200, html(document("detail")))
    now[0] += 30
    assert envelope(capsys, "detail", DETAIL, "--json")["ok"] is True
    assert calls == ["/robots.txt", DETAIL, DETAIL]


def test_details_mismatch_stops_instead_of_merging_another_listing(http, capsys):
    routes, _ = http
    page = document("detail")
    props(page)["ad"]["id"] = 99
    routes[SEARCH] = (200, html(document("search")))
    routes[DETAIL] = (200, html(page))
    result = envelope(capsys, "search", *QUERY, "--details", "--limit", "1", "--json", code=4)
    assert result["error"]["code"] == "listing_mismatch" and "items" not in (result["data"] or {})


def test_repeated_ad_id_in_one_search_is_returned_once(http, capsys):
    """Incident (09/12 sweep): Storia repeated an id inside one result set."""
    routes, _ = http
    page = document("search")
    items = props(page)["data"]["searchAds"]["items"]
    items.append(dict(items[0]))
    routes[SEARCH] = (200, html(page))
    ids = [row["id"] for row in envelope(capsys, "search", *QUERY, "--json")["data"]["items"]]
    assert len(ids) == len(set(ids)) and ids.count(str(items[0]["id"])) == 1


COMPANY = {"id": "c1", "type": "AGENCY", "name": "Example Estates", "photo": "https://img.example/1", "createdAt": "2024-01-01T00:00:00Z",
           "location": {"address": "Main St 1", "postalCode": "000000", "fullName": "Town, County"}, "contacts": {"phone": "+40000000000"},
           "attributes": {"slug": "example-estates-ID100"},
           "statistics": {"adsSell": {"activeAdsCount": 7, "minPrice": 1, "maxPrice": 9}, "adsRent": {"activeAdsCount": 0}}}


def page_of(**pageprops):
    return html({"props": {"pageProps": pageprops}, "buildId": "b"})


def test_company_lists_and_profiles(http, capsys):
    routes, calls = http
    routes["/ro/companii/agentii/lista/cluj/cluj--napoca"] = (200, page_of(companies={"total": 41, "companies": [COMPANY], "pagination": {"hasNext": True}}))
    result = envelope(capsys, "agencies", "--county", "Cluj", "--city", "Cluj-Napoca", "--json")
    data = result["data"]
    assert data["items"][0] == {**data["items"][0], "name": "Example Estates", "slug": "example-estates-ID100", "phone": "+40000000000",
                                "url": "https://www.storia.ro/ro/companii/agentii/example-estates-ID100", "sale_ads": 7, "place": "Town, County"}
    assert (data["site_total"], data["next_cursor"], data["truncated"]) == (41, 2, True)
    routes["/ro/companii/dezvoltatori/lista?page=2"] = (200, page_of(companies={"total": 1, "companies": [], "pagination": {"hasNext": False}}))
    assert envelope(capsys, "developers", "--page", "2", "--json")["outcome"] == "empty"
    ad = {**props(document("search"))["data"]["searchAds"]["items"][0]}
    routes["/ro/companii/agentii/example-estates-ID100"] = (200, page_of(
        owner={"id": "100", "account": {"type": "AGENCY", "name": "Example Estates", "description": "About us", "location": {"fullName": "Town, County"},
                                         "contacts": {"website": "https://example.invalid"}, "attributes": {"slug": "example-estates-ID100"}}},
        ownerStatistics={"sellAds": 7, "rentAds": 0, "createdAt": "2024-01-01"},
        searchAds={"items": [ad], "pagination": {"currentPage": 1, "totalPages": 2, "totalItems": 7}}))
    data = envelope(capsys, "agency", "https://www.storia.ro/ro/companii/agentii/example-estates-ID100", "--json")["data"]
    assert data["company"]["description"] == "About us" and data["company"]["website"] == "https://example.invalid"
    assert data["items"][0]["id"] == str(ad["id"]) and (data["site_total"], data["next_cursor"]) == (7, 2)
    bad = envelope(capsys, "agency", "not a slug", "--json", code=2)
    assert bad["error"]["code"] == "invalid_company"
    routes["/ro/companii/agentii/lista/cluj"] = (200, page_of(nothing=1))
    assert envelope(capsys, "agencies", "--county", "Cluj", "--json", code=4)["error"]["code"] == "drift"
    assert envelope(capsys, "agencies", "--city", "Cluj", "--json", code=2)["error"]["code"] == "county_required"


def test_project_page_and_the_detail_hint(http, capsys):
    routes, _ = http
    routes["/ro/ansamblu/sample-project-IDabc"] = (200, page_of(
        id="abc", ad={"id": 5, "title": "Sample Project", "attributes": {"floors_num": "7"}, "images": [{"url": "https://img.example/p"}]},
        unifiedAd={"description": "Nice", "location": {"address": {"city": "Town"}}}, contactDetails={"name": "Dev", "type": "developer", "phones": ["+40"]}))
    data = envelope(capsys, "project", "sample-project-IDabc", "--json")["data"]
    assert (data["id"], data["developer"], data["attributes"]) == ("5", "Dev", {"floors_num": "7"}) and "+40" not in json.dumps(data)
    routes["/ro/oferta/sample-project-IDabc"] = (307, "", {"Location": "/ro/ansamblu/sample-project-IDabc"})
    error = envelope(capsys, "detail", "sample-project-IDabc", "--json", code=2)["error"]
    assert error["code"] == "is_project" and "storia project sample-project-IDabc" in error["next_step"]


def serve_pages(routes, pages):
    """A search of `pages` pages, one distinct ad each, with a detail page for every ad."""
    for n in range(1, pages + 1):
        page, detail = document("search"), document("detail")
        ads = props(page)["data"]["searchAds"]
        ad = ads["items"][0]
        slug = f"ad-{n}-IDT{n}"
        ad.update(id=1000 + n, slug=slug)
        ads["pagination"].update(currentPage=n, totalPages=pages, totalItems=pages)
        ads["items"] = [ad]
        props(detail)["ad"].update(id=1000 + n, slug=slug)
        routes[SEARCH + (f"?page={n}" if n > 1 else "")] = (200, html(page))
        routes[f"/ro/oferta/{slug}"] = (200, html(detail))


@pytest.mark.parametrize("flags, ceiling", [(["--limit", "1000"], 20), (["--all"], 200)])
def test_request_budget_stops_with_a_cursor(http, capsys, flags, ceiling):
    routes, calls = http
    serve_pages(routes, 300)
    data = envelope(capsys, "search", *QUERY, *flags, "--json")["data"]
    assert len(calls) == ceiling and data["requests"] == ceiling  # robots.txt plus ceiling - 1 pages
    assert data["truncated"] and data["max_requests"] == ceiling and data["pages"] == ceiling - 1
    assert data["next_cursor"] == f"{ceiling}:0"


def test_details_spend_the_same_budget(http, capsys):
    routes, calls = http
    serve_pages(routes, 300)
    data = envelope(capsys, "search", *QUERY, "--limit", "1000", "--details", "--json")["data"]
    assert len(calls) == 20
    assert len(data["items"]) == 9 and data["next_cursor"] == "10:0" and data["truncated"]


def test_dry_run_sends_nothing(http, capsys):
    _, calls = http
    for args, estimate, ceiling in ((["search", "--limit", "10"], 1, 20), (["search", "--limit", "20", "--details"], 20, 20),
                                    (["search", "--all"], 200, 200), (["snapshot"], 200, 200)):
        data = envelope(capsys, *args, *QUERY, "--dry-run", "--json")["data"]
        assert (data["estimated_requests"], data["max_requests"]) == (estimate, ceiling)
    assert calls == []


def test_truncated_snapshot_is_not_saved(http, capsys):
    routes, calls = http
    serve_pages(routes, 300)
    data = envelope(capsys, "snapshot", *QUERY, "--json")["data"]
    assert len(calls) == 200 and data["truncated"] and data["next_cursor"] and data["snapshot_id"] is None
    assert envelope(capsys, "diff", *QUERY, "--json")["outcome"] == "empty"
