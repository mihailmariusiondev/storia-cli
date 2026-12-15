"""Offline contracts for the command flags and public response parsers."""
import json

import pytest

from storia_cli import site
from storia_cli.cli import parser
from storia_cli.transport import Failure

from test_storia import DETAIL, SEARCH, document, html, props

SOURCE = {"source_url": site.ORIGIN + DETAIL, "time": 0}
SOURCE_FIELDS = {"source_url": SOURCE["source_url"], "retrieved_utc": "1970-01-01T00:00:00+00:00"}
QUERY_FLAGS = [
    "--transaction", "rent", "--estate", "house", "--county", "Sibiu", "--city", "Mediaș",
    "--price-min", "0", "--price-max", "800", "--surface-min", "25", "--surface-max", "175",
    "--rooms-min", "1", "--rooms-max", "4", "--floor-min", "-1", "--floor-max", "2",
    "--currency", "ron", "--seller", "agency",
]
QUERY_EXPECTED = {
    "transaction": "rent", "estate": "house", "county": "Sibiu", "city": "Mediaș",
    "price_min": 0.0, "price_max": 800.0, "surface_min": 25.0, "surface_max": 175.0,
    "rooms_min": 1, "rooms_max": 4, "floor_min": -1, "floor_max": 2,
    "currency": "RON", "seller": "agency",
}


@pytest.mark.parametrize("name, flags, expected", [
    ("search", [*QUERY_FLAGS, "--limit", "1000", "--cursor", "99999999:123", "--details",
                "--sort", "price-desc", "--fresh", "--format", "csv", "--soft-drift"],
     {**QUERY_EXPECTED, "limit": 1000, "all": False, "cursor": (99999999, 123), "details": True,
      "sort": "price-desc", "fresh": True, "format": "csv", "soft_drift": True}),
    ("search", ["--all"], {"all": True, "limit": 36, "cursor": (1, 0), "details": False,
                           "transaction": "sale", "estate": "apartment", "fresh": False}),
    ("snapshot", [*QUERY_FLAGS, "--soft-drift"], {**QUERY_EXPECTED, "soft_drift": True}),
    ("diff", [*QUERY_FLAGS, "--format", "jsonl"], {**QUERY_EXPECTED, "format": "jsonl"}),
    ("detail", [DETAIL, "--fresh", "--format", "csv", "--soft-drift"],
     {"listing": DETAIL, "fresh": True, "format": "csv", "soft_drift": True}),
    ("history", ["123", "--format", "jsonl"], {"listing_id": "123", "format": "jsonl"}),
    ("raw", [SEARCH, "--fresh", "--soft-drift"], {"path": SEARCH, "fresh": True, "soft_drift": True}),
    ("doctor", ["--live"], {"live": True}),
    ("drift", ["--live", "--url", DETAIL, "--fresh", "--soft-drift"],
     {"live": True, "url": DETAIL, "fresh": True, "soft_drift": True}),
    ("selftest", ["--live"], {"live": True}),
])
def test_flag_values(name, flags, expected):
    root = parser()
    assert root.prog == "storia"
    for argv in (["--json", name, *flags], [name, *flags, "--json"]):
        args = root.parse_args(argv)
        assert args.command == name and args.json is True
        assert {key: getattr(args, key) for key in expected} == expected
    assert root.parse_args([name, *flags]).json is False


@pytest.mark.parametrize("argv", [
    [], ["--js", "doctor"], ["doctor", "--liv"], ["search", "--all", "--limit", "1"],
    ["search", "--transaction", "buy"], ["search", "--estate", "garage"], ["search", "--currency", "USD"],
    ["search", "--seller", "unknown"], ["search", "--sort", "random"], ["search", "--format", "xml"],
    ["search", "--price-min", "-inf"], ["search", "--price-min", "NaN"], ["search", "--surface-max", "-0.01"],
    ["search", "--limit", "1001"], ["search", "--limit", "0"], ["search", "--cursor", "0:1"],
    ["search", "--cursor", "4:01"], ["search", "--cursor", "100000000:0"],
    ["search", "--cursor", "1:100000000"], ["search", "--cursor", "1:1tail"],
    ["history"], ["raw"], ["detail"],
])
def test_invalid_flags_are_usage_errors(argv):
    with pytest.raises(Failure) as error:
        parser().parse_args(argv)
    assert error.value.exit_code == 2 and error.value.code == "usage"
    assert error.value.next_step.startswith(("Run `storia", "Did you mean `storia"))


def test_parser_boundaries_and_query_mapping():
    args = parser().parse_args(["search", "--limit", "1", "--cursor", "1:0", *QUERY_FLAGS, "--sort", "newest"])
    assert (args.limit, args.cursor) == (1, (1, 0))
    query = site.search_query(args)
    assert query == {**QUERY_EXPECTED, "county": "sibiu", "city": "medias", "sort": "newest"}
    assert site.search_path(query, 2) == "/ro/rezultate/inchiriere/casa/sibiu/medias?by=LATEST&direction=DESC&page=2"
    assert site.search_path(site.search_query(parser().parse_args(["search"])), 1) ==         "/ro/rezultate/vanzare/apartament/toata-romania"
    with pytest.raises(Failure, match="--floor-min exceeds --floor-max"):
        site.search_query(parser().parse_args(["search", "--floor-min", "2", "--floor-max", "1"]))


def test_search_scope_explicit_county_equal_bounds_and_invalid_location():
    parse = parser().parse_args
    with pytest.raises(Failure, match="Use a county or city name"):
        site.slug("???")
    assert site.search_query(parse(["search", "--county", "Sibiu"]))["county"] == "sibiu"
    assert site.search_query(parse(["search", "--county", "Cluj", "--city", "Mediaș"]))["county"] == "cluj"
    assert site.search_query(parse(["search", "--county", "Cluj", "--city", "Cluj"]))["city"] == "cluj"
    assert site.search_query(parse(["search", "--county", "București", "--city", "București"]))["city"] is None
    for city, reason in [("Ștefănești", "several towns share this name"), ("Rășinari", "not a town")]:
        with pytest.raises(Failure, match=reason):
            site.search_query(parse(["search", "--city", city]))
    same_bounds = site.search_query(parse(["search", "--rooms-min", "3", "--rooms-max", "3"]))
    assert same_bounds["rooms_min"] == same_bounds["rooms_max"] == 3


@pytest.mark.parametrize("value, expected", [
    (True, None), (None, None), ({}, None), (12, 12), (-3.5, -3.5),
    (float("inf"), None), (float("nan"), None), ("-3", -3), ("-3.25", -3.25),
    ("floor_27", 27), ("floor_BASEMENT", -1), ("SECOND", 2), ("THREE", 3),
    ("unknown", None), ("123.", None), ("9" * 400 + ".5", None),
    ("9" * 5000, None), ("floor_" + "9" * 5000, None),
])
def test_response_numbers(value, expected):
    assert site.number(value) == expected


@pytest.mark.parametrize("kind, agency, expected", [
    ("private", None, "private"), ("private_person", None, "private"), ("individual", {}, "private"),
    ("agency", None, "agency"), ("agent", None, "agency"), ("real_estate_agency", None, "agency"),
    ("business", {"name": "Agency"}, "agency"), ("business", None, "business"), (None, True, None),
])
def test_seller_labels(kind, agency, expected):
    assert site.seller_kind(kind, agency) == expected


@pytest.mark.parametrize("body", ["[]", "{}", '{"props":{"pageProps":null}}', '{"pageProps":[]}',
                                  '{"pageProps":{"a":NaN}}', '{"pageProps":{"a":Infinity}}', "<html>"])
def test_invalid_next_data_names_its_command(body):
    with pytest.raises(Failure) as error:
        site.unpack(body, "raw")
    assert error.value.exit_code == 4 and error.value.code == "drift"
    assert str(error.value) == "storia raw: pageProps is missing or is not a valid Next.js object."


def test_public_next_data_and_empty_search():
    page = document("search")
    for body in (html(page), json.dumps(page), json.dumps({"pageProps": props(page)})):
        payload, build = site.unpack(body, "search")
        assert payload == props(page)
        assert build == (page["buildId"] if "buildId" in body else None)
        rows, pagination = site.search_payload(payload)
        assert len(rows) == 2 and pagination == {
            "itemsPerPage": 36, "currentPage": 1, "totalPages": 1, "totalItems": 2,
        }
    assert site.search_payload({"data": {"searchAds": {"__typename": "NoAds"}}}) == (
        [], {"totalPages": 0, "totalItems": 0},
    )
    page = props(page)
    page["data"]["searchAds"]["__typename"] = "NoAds"
    assert len(site.search_payload(page)[0]) == 2
    with pytest.raises(KeyError, match="items"):
        site.search_payload({"data": {"searchAds": {"__typename": "FoundAds"}}})


def test_search_row_projects_public_fields_and_fallbacks():
    card = props(document("search"))["data"]["searchAds"]["items"][0]
    card.update(
        totalPrice=None, rentPrice={"value": "850.5", "currency": "RON"},
        estate="HOUSE", transaction="RENT", createdAtFirst="", dateCreated="date",
        pushedUpAt="refreshed", shortDescription="summary", images=[{"url": "photo"}, {"url": ""}, {}],
        terrainAreaInSquareMeters="200", hidePrice=False, extendedAdvertiserType=None,
    )
    card["location"].update(reverseGeocoding={"locations": [
        {"name": "Town", "locationLevel": "city"},
        {"name": "Borough", "locationLevel": "district"},
        {"name": "Neighbourhood", "locationLevel": "neighborhood"},
    ]}, coordinates={"longitude": 25}, mapDetails={"radius": 80})
    card["location"]["address"]["street"]["number"] = 8
    assert site.search_row(card, SOURCE) == {
        "id": "11000001", "url": SOURCE["source_url"], "title": "Synthetic apartment",
        "estate": "HOUSE", "transaction": "RENT", "price": {"value": 850.5, "currency": "RON"},
        "price_per_m2": {"value": 1600, "currency": "EUR"}, "usable_m2": 60,
        "land_m2": 200, "rooms": 3, "floor": 0, "floor_label": "GROUND", "seller_type": "private",
        "created_at": "date", "refreshed_at": "refreshed", "photo_urls": ["photo"], "description": "summary",
        "address": {"street": {"name": "Example Street", "number": 8}}, "address_text": "Example Street 8",
        "neighbourhood": "Neighbourhood", "location_hierarchy": [
            {"name": "Town", "locationLevel": "city"},
            {"name": "Borough", "locationLevel": "district"},
            {"name": "Neighbourhood", "locationLevel": "neighborhood"},
        ],
        "coordinates": {"longitude": 25}, "map_details": {"radius": 80}, **SOURCE_FIELDS,
    }
    card.update(hidePrice=True, totalPrice=999)
    hidden = site.search_row(card, SOURCE)
    assert hidden["price"] == hidden["price_per_m2"] == {"value": None, "currency": None}
    assert site.search_row({"id": 3, "slug": "test", "isPrivateOwner": False}, SOURCE)["seller_type"] is None


def test_scalar_price_and_empty_currency():
    assert site.money("400") == {"value": 400, "currency": None}
    assert site.money({"value": "400", "currency": ""}) == {"value": 400, "currency": None}


def test_detail_row_projects_public_fields_and_fallbacks():
    page = props(document("detail"))
    ad, unified = page["ad"], page["unifiedAd"]
    ad.update(builtArea="65", viewCount="12", previousPrice={"value": 100000}, priceHistory=[91000, 96000],
              pushedUpAt="refreshed", createdAt=None, modifiedAt=None, privateSession="removed",
              images=[{"url": "photo"}, {"url": "plan", "isFloorPlan": True}, {}])
    ad["attributes"]["terrain_area"] = "70"
    ad["location"]["address"]["subdistrict"] = "Small District"
    unified["attributes"] = {"m": "900"}
    unified["location"] = {"streetName": "Inherited", "mapDetails": {"radius": 200}}
    unified["investmentDetails"] = {"status": "open", "contact": "removed"}
    unified["aiSummary"] = "summary"
    ad["characteristics"] = [{"key": "m", "value": "500"}]
    ad["attributes"]["price_per_m"] = "1200"
    assert site.detail_row(page, SOURCE) == {
        "id": "11000001", "url": SOURCE["source_url"], "title": "Synthetic apartment",
        "estate": "FLAT", "transaction": "SELL", "price": {"value": 96000, "currency": "EUR"},
        "price_per_m2": {"value": 1200, "currency": "EUR"}, "built_m2": 65, "usable_m2": 60,
        "land_m2": 70, "rooms": 3, "floor": 0, "floor_label": "ground", "total_floors": 4, "year_built": 1990,
        "address": {"street": {"name": "Example Street", "number": None},
                    "district": "Example District", "subdistrict": "Small District"},
        "address_text": "Example Street", "neighbourhood": "Small District", "location_hierarchy": [],
        "coordinates": {"latitude": 45.0, "longitude": 25.0}, "map_details": {"radius": 150},
        "seller_type": "private", "created_at": "2025-01-01T12:00:00Z", "refreshed_at": "refreshed",
        "modified_at": "2025-01-06T12:00:00Z", "view_count": 12,
        "previous_price": {"value": 100000}, "price_history": [91000, 96000],
        "photo_urls": ["photo"], "description": "<p>A fabricated test description.</p>",
        "listing_fields": {key: val for key, val in ad.items() if key != "privateSession"},
        "unified_fields": {"price": unified["price"], "lifecycle": unified["lifecycle"],
                           "location": unified["location"], "investmentDetails": {"status": "open"},
                           "aiSummary": "summary"}, **SOURCE_FIELDS,
    }
    unified["price"]["onRequest"] = True
    assert site.detail_row(page, SOURCE)["price"] == {"value": None, "currency": None}
    assert site.detail_row({"ad": None}, SOURCE) is None


def test_detail_uses_sparse_public_data_and_preserves_primary_price():
    page = {"ad": {"id": 7, "characteristics": [{"key": "price", "value": "300", "currency": "RON"}],
                   "price": {"previousPrice": 350}, "images": []}}
    bare = site.detail_row(page, SOURCE)
    assert bare["price"] == {"value": 300, "currency": "RON"}
    assert bare["previous_price"] == 350 and bare["photo_urls"] == [] and bare["estate"] is None
    page["unifiedAd"] = {"price": {"salePrice": 1000}, "attributes": {"m": "40"},
                         "location": {"streetName": "Unified Street"}}
    row = site.detail_row(page, SOURCE)
    assert row["price"] == bare["price"]
    assert row["usable_m2"] == 40 and row["address_text"] == "Unified Street"
    page["unifiedAd"].pop("price")
    page["ad"].pop("price")
    assert site.detail_row(page, SOURCE)["previous_price"] is None


def test_raw_public_payload_recursively_omits_private_fields():
    tree = {"items": [{"sessionKey": "redacted", "contactDetails": {}, "owner": {},
                      "tracking": {}, "userAdverts": [], "name": "public", "currentUser": {}}]}
    assert site.raw_payload("search", {"data": tree}) == {"items": [{"name": "public"}]}
    assert site.raw_payload("detail", {"ad": tree, "unifiedAd": {"sellerId": 10, "price": 100},
                                       "private": True}) == {
        "ad": {"items": [{"name": "public"}]}, "unifiedAd": {"price": 100},
    }


def test_inclusive_filters_apply_to_listing_values():
    row = {"price": {"value": 70, "currency": "EUR"}, "rooms": 3, "usable_m2": None,
           "land_m2": 30, "floor": 0, "seller_type": "agency"}
    query = {"price_min": 70, "price_max": 70, "rooms_min": 3, "rooms_max": 3,
             "surface_min": 30, "surface_max": 30, "floor_min": 0, "floor_max": 0,
             "seller": "agency", "currency": "EUR"}
    assert site.matches(query, row)
    for field in ("price", "rooms", "surface", "floor"):
        assert not site.matches({f"{field}_min": query[f"{field}_min"] + 1}, row)
        assert not site.matches({f"{field}_max": query[f"{field}_max"] - 1}, row)
    assert not site.matches({"seller": "private"}, row)
    assert not site.matches({"currency": "RON"}, row)
    assert not site.matches({"floor_max": 2}, {**row, "floor": None})
    assert not site.matches({"floor_min": 0}, {**row, "floor": None})


def test_shape_checks_distinguish_empty_search_from_missing_required_data():
    assert site.check_shape("search", {"data": {"searchAds": {"__typename": "NoAds"}}}) == {
        "kind": "search", "fields_checked": 1, "sample_present": False,
    }
    for payload, field in [({}, "data"), ({"data": {"searchAds": []}}, "data.searchAds"),
                           ({"data": {"searchAds": {"__typename": "FoundAds"}}}, "data.searchAds.items")]:
        with pytest.raises(Failure, match=rf"storia drift: pageProps\.{field} "):
            site.check_shape("search", payload)
    page = props(document("search"))
    page["data"]["searchAds"]["__typename"] = "NoAds"
    assert site.check_shape("search", page)["sample_present"]
    assert site.check_shape("detail", props(document("detail")))["fields_checked"] > 1


def test_usage_hints_name_the_fix():
    for argv, word, fix in (
        (["doctr"], "doctr", "Did you mean `storia doctor`?"),
        (["search", "--cit", "Sibiu"], "--cit", "Did you mean `storia search --city Sibiu`?"),
        (["search", "--transaction", "sael"], "sael", "Did you mean `storia search --transaction sale`?"),
        (["search", "--zzz"], "--zzz", "Run `storia search --help`."),
    ):
        with pytest.raises(Failure) as error:
            parser().parse_args(argv)
        assert word in str(error.value) and error.value.next_step == fix


def test_sibling_spellings_are_aliases():
    parse = parser().parse_args
    args = parse(["search", "--deal", "rent", "--kind", "houses", "--min-price", "5", "--max-surface", "90", "--rooms", "3", "--floor", "0",
                  "--amount", "7"])
    assert (args.transaction, args.estate, args.price_min, args.surface_max, args.limit) == ("rent", "house", 5, 90, 7)
    assert (args.rooms_min, args.rooms_max, args.floor_min, args.floor_max) == (3, 3, 0, 0)
    assert parse(["search", "--estate", "lands"]).estate == "land" and parse(["search", "--all-pages"]).all is True
