#!/usr/bin/env python3
"""Build JSON Schema from the packaged replay and optional local site captures."""
import argparse
import json
from pathlib import Path

from storia_cli import site

TYPES = {dict: "object", list: "array", str: "string", int: "integer",
         float: "number", bool: "boolean", type(None): "null"}

# Structural keys fail closed. Fields with parser fallbacks can be missing.
SEARCH_REQUIRED = ("id", "slug", "title")
DETAIL_REQUIRED = ("id", "slug", "title", "characteristics", "images")
AMOUNT = {"type": ["number", "string"]}
TEXT = {"type": "string"}
BOOLEAN = {"type": "boolean"}
OBJECT = {"type": "object"}
MONEY = {"type": ["object", "number", "string"], "properties": {"value": AMOUNT, "currency": TEXT}}
IMAGE = {"type": "array", "items": {"type": "object", "properties": {"url": TEXT}}}
LOCATION = {
    "type": "object",
    "properties": {
        "address": {"type": "object", "properties": {"street": OBJECT}},
        "reverseGeocoding": {"type": "object", "properties": {
            "locations": {"type": "array", "items": {"type": "object", "properties": {"locationLevel": TEXT}}},
        }},
        "coordinates": OBJECT,
        "mapDetails": OBJECT,
    },
}
ATTRIBUTES = {"type": "object", "properties": {"extended_seller_type": TEXT}}
PRICE = {"type": "object", "properties": {"salePrice": MONEY, "rentPrice": MONEY, "onRequest": BOOLEAN}}
PAGINATION_REQUIRED = ("currentPage", "totalPages", "totalItems")


def object_rule(properties, required=()):
    return {"type": "object", "required": list(required), "properties": properties}


def fields(rows, required, optional):
    rules = {}
    for key in required:
        if not rows or any(row.get(key) is None for row in rows):
            raise ValueError(f"Required field {key} is absent or null in the training corpus")
        rules[key] = {"type": sorted({TYPES[type(row[key])] for row in rows})}
    rules["id"] = {"anyOf": [{"type": "integer", "minimum": 1},
                             {"type": "string", "pattern": "^[1-9][0-9]*$"}]}
    rules["slug"] = {"type": "string", "pattern": "^[A-Za-z0-9_-]+$"}
    return object_rule({**rules, **optional}, required)

def build(search_pages, details):
    items = [item for page in search_pages for item in page["items"]]
    item = fields(items, SEARCH_REQUIRED, {
        "totalPrice": MONEY, "rentPrice": MONEY, "pricePerSquareMeter": MONEY,
        "hidePrice": BOOLEAN, "isPrivateOwner": BOOLEAN, "location": LOCATION,
        "images": IMAGE, "agency": OBJECT,
        **dict.fromkeys(("areaInSquareMeters", "terrainAreaInSquareMeters", "roomsNumber", "floorNumber"), AMOUNT),
        **dict.fromkeys(("extendedAdvertiserType", "estate", "transaction", "createdAtFirst",
                         "dateCreated", "pushedUpAt", "shortDescription"), TEXT),
    })
    ad = fields(details, DETAIL_REQUIRED, {
        "attributes": ATTRIBUTES, "location": LOCATION, "agency": OBJECT, "price": OBJECT,
        "adCategory": object_rule({"name": TEXT, "type": TEXT}),
        **dict.fromkeys(("description", "createdAt", "modifiedAt", "pushedUpAt", "advertiserType"), TEXT),
        **dict.fromkeys(("builtArea", "viewCount", "viewsCount"), AMOUNT),
    })
    ad["properties"]["images"] = {"type": "array", "items": object_rule({"url": TEXT, "isFloorPlan": BOOLEAN})}
    ad["properties"]["characteristics"]["items"] = object_rule({"key": TEXT}, ("key",))
    pages = [page["pagination"] for page in search_pages]
    pagination = {key: {"type": sorted({TYPES[type(page[key])] for page in pages}), "minimum": 0}
                  for key in PAGINATION_REQUIRED}
    pagination["itemsPerPage"] = {"type": "integer", "minimum": 0}
    pagination["currentPage"]["minimum"] = 1
    search_ads = object_rule({
        "items": {"type": "array", "items": item},
        "pagination": object_rule(pagination, PAGINATION_REQUIRED),
    }, ("items", "pagination"))
    search = object_rule({"data": object_rule({"searchAds": search_ads}, ("searchAds",)),
                          "canonicalURL": TEXT}, ("data",))
    detail = object_rule({
        "ad": ad,
        "unifiedAd": object_rule({"attributes": ATTRIBUTES, "location": LOCATION, "price": PRICE,
                                  "lifecycle": object_rule({"createdAt": TEXT, "updatedAt": TEXT})}),
    })
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$comment": f"Training corpus: {len(pages)} search pages / {len(items)} cards and {len(details)} listings.",
        "$defs": {"search": search, "detail": detail},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--search-html", action="append", type=Path, default=[])
    parser.add_argument("--details-json", action="append", type=Path, default=[])
    parser.add_argument("--detail-html", action="append", type=Path, default=[])
    args = parser.parse_args()
    fixtures = site.resource("fixtures.json")
    search = [fixtures["search"]["props"]["pageProps"], *(site.unpack(p.read_text())[0] for p in args.search_html)]
    details = [fixtures["detail"]["props"]["pageProps"]["ad"]]
    for path in args.details_json:
        details.extend(row["ad"] for row in json.loads(path.read_text()) if row.get("ad") is not None)
    details.extend(site.unpack(p.read_text())[0]["ad"] for p in args.detail_html)
    document = build([page["data"]["searchAds"] for page in search], details)
    print(json.dumps(document, indent=2))


if __name__ == "__main__":
    main()
