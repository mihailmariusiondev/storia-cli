"""Parse the data embedded in Storia's public Next.js pages."""
import json
import math
import re
import unicodedata
from importlib.resources import files
from urllib.parse import urlencode, urlsplit

from .schema import drift, schema, validate
from .transport import ORIGIN, Failure, public_path, public_query, utc

TRANSACTIONS = {"sale": "vanzare", "rent": "inchiriere"}
ESTATES = {"apartment": "apartament", "house": "casa", "land": "teren"}
NUMBERS = dict(zip(
    "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN FIFTEEN".split(),
    range(16),
))
NUMBERS.update(GROUND=0, BASEMENT=-1, CELLAR=-1, SEMI_BASEMENT=-1, SUTEREN=-1,
               FIRST=1, SECOND=2, THIRD=3, FOURTH=4, FIFTH=5, SIXTH=6, SEVENTH=7,
               EIGHTH=8, NINTH=9, TENTH=10, ELEVENTH=11, TWELFTH=12,
               THIRTEENTH=13, FOURTEENTH=14, FIFTEENTH=15)
FILTERS = ("price_min", "price_max", "rooms_min", "rooms_max", "surface_min",
           "surface_max", "floor_min", "floor_max", "seller", "currency")
# Storia runs on Otodom's platform: by/direction are the sort keys its result URLs use (seen on otodom.pl; Storia
# itself answered this CLI with a CloudFront 403, so not verified there).
SORTS = {"newest": ("LATEST", "DESC"), "price-asc": ("PRICE", "ASC"), "price-desc": ("PRICE", "DESC")}
NEXT_DATA = re.compile(r'<script\b[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.S)


def resource(name):
    return json.loads(files(__package__).joinpath(name).read_text(encoding="utf-8"))


# Romania's 319 towns (municipii and orase) -> county slug, from Wikidata; null = a name two towns share
TOWNS = resource("towns.json")


def invalid_shape(message):
    return Failure(4, "shape_changed", message, "Report the unexpected page to the CLI maintainer.")


def slug(value):
    text = unicodedata.normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if not text:
        raise Failure(2, "invalid_location", "Use a county or city name or its Storia URL slug.")
    return text


def search_query(args):
    county = slug(args.county) if args.county else None
    city = slug(args.city) if args.city else None
    if city and not county:
        county = TOWNS.get(city)
        if not county:
            raise Failure(2, "county_required", f"--city {args.city}: " + ("several towns share this name" if city in TOWNS
                          else "not a town (municipiu/oras) in the bundled list") + "; add --county.")
    if county == city == "bucuresti":  # Bucharest is its own county page
        city = None
    query = {"transaction": args.transaction, "estate": args.estate, "county": county, "city": city}
    if getattr(args, "sort", None):  # only search has --sort; snapshot scopes stay as they were
        query["sort"] = args.sort
    query.update({key: getattr(args, key) for key in FILTERS if getattr(args, key) is not None})
    for key in ("price", "rooms", "surface", "floor"):
        minimum, maximum = query.get(key + "_min"), query.get(key + "_max")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise Failure(2, "inverted_range", f"--{key}-min exceeds --{key}-max.")
    return query


def search_path(query, page):
    parts = ["", "ro", "rezultate", TRANSACTIONS[query["transaction"]], ESTATES[query["estate"]],
             query["county"] or "toata-romania"]
    if query["city"]:
        parts.append(query["city"])
    # page=1 is identical to the published canonical URL.
    params = dict(zip(("by", "direction"), SORTS[query["sort"]])) if query.get("sort") else {}
    if page > 1:
        params["page"] = page
    return "/".join(parts) + (f"?{urlencode(params)}" if params else "")


def get_public_path(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise Failure(2, "invalid_url", "Use a public Storia path or URL.") from None
    if parsed.netloc or parsed.scheme:
        if f"{parsed.scheme}://{parsed.netloc}" != ORIGIN:
            raise Failure(2, "invalid_url", "Use a public URL on https://www.storia.ro.")
    if not public_path(parsed.path) or parsed.fragment or not public_query(parsed.query):
        raise Failure(2, "invalid_path", "Use a public search or listing path.")
    return parsed.path + ("?" + parsed.query if parsed.query else "")


def detail_path(value):
    if "/" not in value:
        value = "/ro/oferta/" + value
    # Ignore tracking parameters on copied listing links.
    path = get_public_path(value.partition("?")[0])
    if not re.fullmatch(r"/ro/oferta/[A-Za-z0-9_-]+", path):
        raise Failure(2, "invalid_listing", "Pass a public /ro/oferta/ URL or full listing slug.")
    return path


def reject_constant(value):
    raise ValueError(f"Invalid JSON number {value}.")


def unpack(body, command="drift"):
    try:
        next_data = NEXT_DATA.search(body)
        document = json.loads(next_data[1] if next_data else body, parse_constant=reject_constant)
        props = document.get("props", document)["pageProps"]
        if not isinstance(props, dict):
            raise TypeError
        return props, document.get("buildId")
    except (AttributeError, KeyError, ValueError, TypeError) as exc:
        raise drift(command, "pageProps", "is missing or is not a valid Next.js object") from exc


def search_payload(props):
    data = props["data"]["searchAds"]
    if data.get("__typename") == "NoAds" and "items" not in data:
        return [], {"totalPages": 0, "totalItems": 0}
    return data["items"], data["pagination"]


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    integer = re.fullmatch(r"-?\d+", value)
    floor = re.fullmatch(r"floor_(\d+)", value)
    if integer or floor:
        try:
            return int(floor[1] if floor else value)
        except ValueError:
            return None
    if re.fullmatch(r"-?\d+\.\d+", value):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    return NUMBERS.get(value.removeprefix("floor_").upper())


def first(*values):
    return next((value for value in values if value is not None and value != ""), None)


def money(value):
    if isinstance(value, dict):
        return {"value": number(value.get("value")), "currency": value.get("currency") or None}
    return {"value": number(value), "currency": None}


def seller_kind(value, agency=None):
    if value in {"private", "private_person", "individual"}:
        return "private"
    if value in {"agency", "agent", "real_estate_agency"} or value == "business" and agency:
        return "agency"
    return value


def public_fields(value):
    """Drop account, contact, session and tracking fields from nested material."""
    if isinstance(value, list):
        return [public_fields(item) for item in value]
    if isinstance(value, dict):
        return {key: public_fields(item) for key, item in value.items()
                if not re.search(r"token|cookie|session|phone|email|contact|password|"
                                 r"resolvedPhone|ownerAccount|advertOwner|sellerId|userId|"
                                 r"organisationAssignedMember|highlightedAds|targeting", key, re.I)
                and key not in {"owner", "target", "userAdverts", "tracking", "currentUser"}}
    return value


def location_fields(location):
    address = location.get("address") or {}
    street = address.get("street") or {}
    levels = (location.get("reverseGeocoding") or {}).get("locations") or []
    districts = [entry.get("name") for entry in levels if entry.get("locationLevel")
                 in {"district", "subdistrict", "neighbourhood", "neighborhood", "quarter"}]
    return {
        "address": address or None,
        "address_text": " ".join(str(part) for part in (street.get("name"), street.get("number"))
                                 if part) or location.get("streetName"),
        "neighbourhood": first(address.get("subdistrict"), address.get("district"),
                               districts[-1] if districts else None),
        "location_hierarchy": levels,
        "coordinates": location.get("coordinates"),
        "map_details": location.get("mapDetails"),
    }


def listing_url(slug_value):
    return ORIGIN + detail_path(slug_value)


def search_row(ad, response):
    url = listing_url(ad["slug"])
    price = money(ad.get("totalPrice"))
    if price["value"] is None and not ad.get("hidePrice"):
        price = money(ad.get("rentPrice"))
    if ad.get("hidePrice"):
        price = money(None)
    photos = [image["url"] for image in ad.get("images") or [] if image.get("url")]
    seller = ad.get("extendedAdvertiserType")
    is_private = ad.get("isPrivateOwner")
    return {
        "id": str(ad["id"]), "url": url, "title": ad.get("title"),
        "estate": ad.get("estate"), "transaction": ad.get("transaction"),
        "price": price, "price_per_m2": money(None if ad.get("hidePrice") else ad.get("pricePerSquareMeter")),
        "usable_m2": number(ad.get("areaInSquareMeters")),
        "land_m2": number(ad.get("terrainAreaInSquareMeters")), "rooms": number(ad.get("roomsNumber")),
        "floor": number(ad.get("floorNumber")), "floor_label": ad.get("floorNumber"),
        "seller_type": seller_kind(seller or ("private" if is_private else None), ad.get("agency")),
        "created_at": first(ad.get("createdAtFirst"), ad.get("dateCreated")),
        "refreshed_at": ad.get("pushedUpAt"), "photo_urls": photos,
        "description": ad.get("shortDescription"),
        **location_fields(ad.get("location") or {}),
        "source_url": response["source_url"], "retrieved_utc": utc(response["time"]),
    }


def detail_row(props, response):
    ad = props.get("ad")
    if ad is None:
        return None
    unified = props.get("unifiedAd") or {}
    attrs = ad.get("attributes") or unified.get("attributes") or {}
    characteristics = {item["key"]: item for item in ad["characteristics"]}
    attributes = {**{key: item.get("value") for key, item in characteristics.items()}, **attrs}
    lifecycle = unified.get("lifecycle") or {}
    unified_price = unified.get("price") or {}
    listing_price = money(characteristics.get("price"))
    if listing_price["value"] is None and not unified_price.get("onRequest"):
        listing_price = money(first(unified_price.get("salePrice"), unified_price.get("rentPrice")))
    category = ad.get("adCategory") or {}
    location = {**(unified.get("location") or {}), **(ad.get("location") or {})}
    price_info = {**(ad.get("price") or {}), **unified_price}
    per_m2 = money(characteristics.get("price_per_m"))
    if per_m2["value"] is None:
        per_m2 = {"value": number(attributes.get("price_per_m")), "currency": listing_price["currency"]}
    photos = [img["url"] for img in ad.get("images") or [] if img.get("url") and not img.get("isFloorPlan")]
    floor = attributes.get("floor_no")
    return {
        "id": str(ad["id"]), "url": response["source_url"], "title": ad.get("title"),
        "estate": category.get("name"), "transaction": category.get("type"),
        "price": listing_price, "price_per_m2": per_m2,
        "built_m2": number(first(ad.get("builtArea"), attributes.get("built_area"))),
        "usable_m2": number(attributes.get("m")), "land_m2": number(attributes.get("terrain_area")),
        "rooms": number(attributes.get("rooms_num")), "floor": number(floor), "floor_label": floor,
        "total_floors": number(attributes.get("building_floors_num")),
        "year_built": number(attributes.get("build_year")),
        **location_fields(location),
        "seller_type": seller_kind(first(attrs.get("extended_seller_type"), ad.get("advertiserType")), ad.get("agency")),
        "created_at": first(ad.get("createdAt"), lifecycle.get("createdAt")),
        "refreshed_at": ad.get("pushedUpAt"),
        "modified_at": first(ad.get("modifiedAt"), lifecycle.get("updatedAt")),
        "view_count": number(first(ad.get("viewCount"), ad.get("viewsCount"))),
        "previous_price": first(ad.get("previousPrice"), price_info.get("previousPrice")),
        "price_history": first(ad.get("priceHistory"), price_info.get("priceHistory")),
        "photo_urls": photos, "description": ad.get("description"),
        "listing_fields": public_fields(ad),
        "unified_fields": public_fields({key: unified[key] for key in
                                        ("price", "lifecycle", "location", "investmentDetails", "aiSummary")
                                        if key in unified}),
        "source_url": response["source_url"], "retrieved_utc": utc(response["time"]),
    }


def fetch_detail(site, path, command="detail", warnings=None):
    response = site.get(path)
    if response["status"] in {404, 410}:
        return None
    if "/ro/ansamblu/" in response["source_url"]:
        raise Failure(2, "is_project", "This link is a development (ansamblu), not one listing.", "Run `storia project " + path.rsplit("/", 1)[-1] + "`.")
    props, _ = unpack(response["body"], command)
    check_shape("detail", props, command, warnings)
    return detail_row(props, response)


def matches(query, row):
    for key, value in (("price", row["price"]["value"]), ("rooms", row["rooms"]),
                       ("surface", first(row["usable_m2"], row["land_m2"])), ("floor", row["floor"])):
        minimum, maximum = query.get(key + "_min"), query.get(key + "_max")
        if minimum is not None and (value is None or value < minimum):
            return False
        if maximum is not None and (value is None or value > maximum):
            return False
    return all(key not in query or value == query[key] for key, value in
               (("seller", row["seller_type"]), ("currency", row["price"]["currency"])))


BUDGET, BUDGET_ALL = 20, 200  # CONTRACT rule 16: network requests per run, then stop with next_cursor
PAGE_ROWS = 36  # assumed rows per search page (the default --limit; no capture of the page size exists), only for the --dry-run estimate


def fetch_search(site, query, page=1, offset=0, limit=None, progress=None, *, command="search", warnings=None,
                 details=False, budget=BUDGET):
    rows, seen, pages, start = [], set(), 0, site.requests
    total = pagination = build_id = None

    def done(cursor):
        return {"items": rows, "pages": pages, "total_pages": total, "site_total": pagination["totalItems"],
                "next_cursor": cursor, "max_requests": budget, "build_id": build_id}

    while True:
        if pages and site.requests - start >= budget:
            return done(f"{page}:{offset}")
        response = site.get(search_path(query, page))
        if response["status"] != 200:
            raise Failure(4, "search_unavailable", f"The requested search returned HTTP {response['status']}.")
        props, build_id = unpack(response["body"], command)
        check_shape("search", props, command, warnings)
        expected_path = urlsplit(search_path(query, page)).path
        if urlsplit(response["source_url"]).path.rstrip("/") != expected_path:
            raise invalid_shape("Storia redirected the search to a different location or category.")
        if props.get("canonicalURL") and urlsplit(props["canonicalURL"]).path.rstrip("/") != expected_path:
            raise invalid_shape("Storia returned a different canonical search location or category.")
        items, pagination = search_payload(props)
        total = pagination["totalPages"]
        if pagination.get("currentPage", 1) != page or (not items and total >= page):
            raise invalid_shape("Storia returned an unexpected search page.")
        if offset and offset >= len(items):
            raise Failure(2, "invalid_cursor", "The cursor is outside the current page.")
        pages += 1
        if progress is not None:
            progress["pages"] = pages
        for index, ad in enumerate(items[offset:], start=offset):
            row = search_row(ad, response)
            if row["id"] in seen or not matches(query, row):
                continue
            seen.add(row["id"])
            if details:  # one detail page per row, never to filter: the card decides the match
                if site.requests - start >= budget:
                    return done(f"{page}:{index}")
                result = fetch_detail(site, detail_path(row["url"]), command, warnings)
                if result is not None and row["id"] != result["id"]:
                    raise Failure(4, "listing_mismatch", "Storia returned a different listing for the requested URL.")
                row = {**row, **(result or {}), "detail_outcome": "ok" if result else "not_found"}
                if progress is not None:
                    progress["detail_pages"] += 1
            rows.append(row)
            if progress is not None:
                progress["matched_rows"] = len(rows)
            if limit is not None and len(rows) >= limit:
                if index + 1 < len(items):
                    cursor = f"{page}:{index + 1}"
                else:
                    cursor = f"{page + 1}:0" if page < total else None
                return done(cursor)
        if page >= total:
            return done(None)
        page += 1
        offset = 0


COMPANIES = {"agency": "agentii", "developer": "dezvoltatori"}
COMPANY_SLUG = re.compile(r"[a-z0-9-]+-ID[0-9]+")


def location_slug(value):
    return slug(value).replace("-", "--")  # Storia writes a hyphen inside a name as a double hyphen: cluj--napoca


def company_list_path(kind, county, city, page):
    parts = ["", "ro", "companii", COMPANIES[kind], "lista"]
    if county:
        parts.append(location_slug(county))
        if city and location_slug(city) != location_slug(county):
            parts.append(location_slug(city))
    elif city:
        raise Failure(2, "county_required", "--city needs --county here: the company lists are addressed county first.")
    return "/".join(parts) + (f"?page={page}" if page > 1 else "")


def company_path(kind, value, page=1):
    name = urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]
    if not COMPANY_SLUG.fullmatch(name):
        raise Failure(2, "invalid_company", "Pass the company slug or URL from `storia agencies` or `storia developers` (it ends in -ID and digits).")
    return f"/ro/companii/{COMPANIES[kind]}/{name}" + (f"?page={page}" if page > 1 else "")


def company_row(company, kind):
    stats = company.get("statistics") or {}
    sell, rent = stats.get("adsSell") or {}, stats.get("adsRent") or {}
    where = company.get("location") or {}
    slug_value = (company.get("attributes") or {}).get("slug")
    return {
        "id": company["id"], "type": company.get("type"), "name": company.get("name"), "slug": slug_value,
        "url": f"{ORIGIN}/ro/companii/{COMPANIES[kind]}/{slug_value}" if slug_value else None,
        "address": where.get("address"), "postal_code": where.get("postalCode"), "place": where.get("fullName"),
        "phone": (company.get("contacts") or {}).get("phone"), "created_at": company.get("createdAt"),
        "sale_ads": sell.get("activeAdsCount"), "sale_price_min": sell.get("minPrice"), "sale_price_max": sell.get("maxPrice"),
        "rent_ads": rent.get("activeAdsCount"), "photo": company.get("photo"),
    }


def fetch_companies(site, kind, county, city, page, command, warnings):
    path = company_list_path(kind, county, city, page)
    response = site.get(path)
    if response["status"] in {404, 410}:
        return None
    props, build_id = unpack(response["body"], command)
    try:
        block = props["companies"]
        rows = [company_row(c, kind) for c in block["companies"]]
        more = bool(block["pagination"]["hasNext"])
    except (KeyError, TypeError) as exc:
        raise drift(command, "companies", "has an unexpected shape") from exc
    return {"items": rows, "site_total": block.get("total"), "page": page, "next_cursor": page + 1 if more else None,
            "truncated": more, "build_id": build_id, "source_url": response["source_url"], "retrieved_utc": utc(response["time"])}


def fetch_company(site, kind, value, page, command, warnings):
    response = site.get(company_path(kind, value, page))
    if response["status"] in {404, 410}:
        return None
    props, build_id = unpack(response["body"], command)
    try:
        owner = props["owner"]
        account = owner["account"]
        ads, pagination = props["searchAds"]["items"], props["searchAds"]["pagination"]
        stats = props.get("ownerStatistics") or {}
        profile = {**company_row({"id": owner["id"], "type": account.get("type"), "name": account.get("name"),
                                  "photo": account.get("photo"), "location": account.get("location"),
                                  "attributes": account.get("attributes")}, kind),
                   "description": account.get("description"), "website": (account.get("contacts") or {}).get("website"),
                   "sale_ads": stats.get("sellAds"), "rent_ads": stats.get("rentAds"), "investment_ads": stats.get("investmentAds"),
                   "cities_with_ads": stats.get("citiesWithAds"), "member_since": stats.get("createdAt")}
        rows = [search_row(ad, response) for ad in ads]
    except (KeyError, TypeError) as exc:
        raise drift(command, "owner", "has an unexpected shape") from exc
    more = pagination["currentPage"] < pagination["totalPages"]
    return {"company": profile, "items": rows, "site_total": pagination["totalItems"], "page": page,
            "total_pages": pagination["totalPages"], "next_cursor": page + 1 if more else None, "truncated": more, "build_id": build_id}


def fetch_project(site, value, command, warnings):
    """A development (ansamblu): the page behind a /ro/oferta/ link that Storia redirects."""
    name = urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise Failure(2, "invalid_project", "Pass a development slug or URL such as mrm-estate-IDJw14.")
    response = site.get("/ro/ansamblu/" + name)
    if response["status"] in {404, 410} or urlsplit(response["source_url"]).path.rstrip("/") != "/ro/ansamblu/" + name:
        return None
    props, _ = unpack(response["body"], command)
    try:
        ad, unified, contact = props["ad"], props.get("unifiedAd") or {}, props.get("contactDetails") or {}
        return {"id": str(ad["id"]), "title": ad.get("title"), "url": response["source_url"], "attributes": ad.get("attributes"),
                "description": unified.get("description"), "location": public_fields(unified.get("location") or ad.get("location")),
                "developer": contact.get("name"), "developer_type": contact.get("type"),
                "photo_urls": [i["url"] for i in ad.get("images") or [] if i.get("url")],
                "source_url": response["source_url"], "retrieved_utc": utc(response["time"])}
    except (KeyError, TypeError) as exc:
        raise drift(command, "ad", "has an unexpected shape") from exc


def raw_payload(kind, props):
    if kind == "detail":
        return public_fields({key: props[key] for key in ("ad", "unifiedAd") if key in props})
    return public_fields(props.get("data"))


def check_shape(kind, props, command="drift", warnings=None):
    rule = schema(kind)
    if kind == "search":
        data = props.get("data")
        ads = data.get("searchAds") if isinstance(data, dict) else None
        if isinstance(ads, dict) and ads.get("__typename") == "NoAds" and "items" not in ads:
            return {"kind": kind, "fields_checked": 1, "sample_present": False}
    validate(props, rule, command, "pageProps", [] if warnings is None else warnings)
    if kind == "search":
        items, pagination = search_payload(props)
        item_properties = rule["properties"]["data"]["properties"]["searchAds"]["properties"]["items"]["items"]["properties"]
        fields = 2 + len(pagination.keys() & {"currentPage", "totalPages", "totalItems", "itemsPerPage"})
        fields += sum(len(item.keys() & item_properties.keys()) for item in items)
        sample = bool(items)
    else:
        ad = props.get("ad")
        fields = len(ad.keys() & rule["properties"]["ad"]["properties"].keys()) if ad else 1
        sample = ad is not None
    return {"kind": kind, "fields_checked": fields, "sample_present": sample}


def coverage():
    for entry in resource("endpoints.json"):
        fields = ", ".join(entry["response_fields"])
        print(f"- `{entry['method']} {entry['host']}{entry['path']}`"
              f" — {len(entry['response_fields'])} response fields. {fields}. {entry['evidence']}")


if __name__ == "__main__":
    coverage()
