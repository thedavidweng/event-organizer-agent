import base64
import difflib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from bs4 import BeautifulSoup
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
if os.environ.get("VERCEL"):
    os.environ.setdefault("EVENT_AGENT_DATA", "/tmp/event-organizer-agent-data")
DATA_DIR = Path(os.environ.get("EVENT_AGENT_DATA", BASE_DIR.parent / "event-organizer-agent-data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
PLANS_FILE = DATA_DIR / "plans.json"
CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
SEED_CACHE_DIR = BASE_DIR / "seed_cache"
_SEED_CACHE_COPIED = False

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 EventOrganizerAgent/1.0"
REQUEST_TIMEOUT = 8
PLAN_RATE_LIMIT = 8
PLAN_RATE_WINDOW_SECONDS = 600
_PLAN_REQUESTS_BY_IP: dict[str, list[float]] = {}
PLAN_LOCK = threading.RLock()
BLOB_API_URL = "https://vercel.com/api/blob/"
BLOB_API_VERSION = "13"
BLOB_CACHE_MAX_AGE = 60
logger = logging.getLogger(__name__)
LUMA_CITY_ALIASES = {
    "san-francisco": "sf",
    "sanfrancisco": "sf",
    "sf-bay-area": "sf",
    "bay-area": "sf",
    "new-york": "nyc",
    "new-york-city": "nyc",
    "nyc": "nyc",
    "manhattan": "nyc",
    "brooklyn": "nyc",
    "los-angeles": "la",
    "la": "la",
}
CITY_MATCH_FAMILIES = (
    {"san-francisco", "sanfrancisco", "sf", "sf-bay-area", "bay-area"},
    {"new-york", "new-york-city", "nyc", "manhattan", "brooklyn"},
    {"los-angeles", "la"},
)

CURATED_VENUES = {
    "vancouver": [
        {
            "name": "Science World",
            "address": "1455 Quebec St, Vancouver, BC",
            "capacity": "150-800",
            "cost": "$$$",
            "fit": "High-energy tech demos, hackathons, sponsor showcases",
            "url": "https://www.scienceworld.ca/",
        },
        {
            "name": "Vancouver Public Library, Central Branch",
            "address": "350 W Georgia St, Vancouver, BC",
            "capacity": "40-300",
            "cost": "$",
            "fit": "Community talks, workshops, civic tech and learning events",
            "url": "https://www.vpl.ca/",
        },
        {
            "name": "The Beaumont Studios",
            "address": "316 W 5th Ave, Vancouver, BC",
            "capacity": "80-250",
            "cost": "$$",
            "fit": "Creative technologist meetups, demos, small summits",
            "url": "https://thebeaumontstudios.com/",
        },
        {
            "name": "Launch Academy",
            "address": "128 W Hastings St, Vancouver, BC",
            "capacity": "50-180",
            "cost": "$$",
            "fit": "Startup, AI, founder and investor programming",
            "url": "https://www.launchacademy.ca/",
        },
        {
            "name": "SFU Harbour Centre",
            "address": "515 W Hastings St, Vancouver, BC",
            "capacity": "50-300",
            "cost": "$$",
            "fit": "Conferences, talks and workshops downtown",
            "url": "https://www.sfu.ca/sfu-community/harbour-centre.html",
        },
        {
            "name": "UBC Robson Square",
            "address": "800 Robson St, Vancouver, BC",
            "capacity": "40-350",
            "cost": "$$",
            "fit": "Lectures, panels and civic tech",
            "url": "https://robsonsquare.ubc.ca/",
        },
        {
            "name": "BCIT Downtown Campus",
            "address": "555 Seymour St, Vancouver, BC",
            "capacity": "30-200",
            "cost": "$$",
            "fit": "Hands-on workshops and bootcamps",
            "url": "https://www.bcit.ca/",
        },
        {
            "name": "Vancouver Convention Centre",
            "address": "1055 Canada Pl, Vancouver, BC",
            "capacity": "300-1000+",
            "cost": "$$$$",
            "fit": "Flagship conferences and large expos",
            "url": "https://www.vancouverconventioncentre.com/",
        },
    ],
    "san francisco": [
        {
            "name": "Manny's",
            "address": "3092 16th St, San Francisco, CA",
            "capacity": "40-150",
            "cost": "$$",
            "fit": "Civic, tech-policy and community conversations",
            "url": "https://welcometomannys.com/",
        },
        {
            "name": "The Pearl",
            "address": "601 19th St, San Francisco, CA",
            "capacity": "100-500",
            "cost": "$$$",
            "fit": "Launch events, large demos, sponsor receptions",
            "url": "https://thepearlsf.com/",
        },
    ],
    "seattle": [
        {
            "name": "The Collective Seattle",
            "address": "400 Dexter Ave N, Seattle, WA",
            "capacity": "50-250",
            "cost": "$$",
            "fit": "Founder, product and technology communities",
            "url": "https://www.thecollective.com/",
        }
    ],
    "new york": [
        {
            "name": "Civic Hall",
            "address": "124 E 14th St, New York, NY",
            "capacity": "50-300",
            "cost": "$$",
            "fit": "Civic tech, AI policy, community and work-innovation events",
            "url": "https://civichall.org/",
        }
    ],
}

CURATED_PARTNERS = {
    "vancouver": [
        {"name": "BC Tech Association", "url": "https://wearebctech.com/"},
        {"name": "Launch Academy", "url": "https://www.launchacademy.ca/"},
        {"name": "SFU VentureLabs", "url": "https://www.venturelabs.ca/"},
        {"name": "Spring Activator", "url": "https://www.spring.is/"},
        {"name": "Innovate BC", "url": "https://innovatebc.ca/"},
    ]
}

CITY_SUGGESTIONS = sorted(set(CURATED_VENUES) | {"toronto", "london", "berlin", "los angeles", "austin", "boston"})


def suggest_city(city: str) -> str:
    matches = difflib.get_close_matches(city.strip().lower(), CITY_SUGGESTIONS, n=1, cutoff=0.78)
    return matches[0].title() if matches else ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_local_plans() -> dict[str, Any]:
    if not PLANS_FILE.exists():
        return {}
    try:
        plans = json.loads(PLANS_FILE.read_text())
        return plans if isinstance(plans, dict) else {}
    except Exception:
        return {}


def _write_local_plans(plans: dict[str, Any]) -> None:
    tmp = PLANS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(plans, indent=2, ensure_ascii=False))
    os.replace(tmp, PLANS_FILE)


def _blob_headers(token: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "x-api-version": BLOB_API_VERSION,
        "x-api-blob-request-id": uuid.uuid4().hex,
        "x-api-blob-request-attempt": "1",
    }
    token_parts = token.split("_")
    if len(token_parts) > 3 and token_parts[:3] == ["vercel", "blob", "rw"]:
        headers["x-vercel-blob-store-id"] = token_parts[3]
    return headers


def _blob_put_plan(plan_id: str, plan: dict[str, Any], token: str) -> None:
    pathname = f"plans/{plan_id}.json"
    headers = {
        **_blob_headers(token),
        "Content-Type": "application/json",
        "x-content-type": "application/json",
        "x-vercel-blob-access": "private",
        "x-add-random-suffix": "0",
        "x-allow-overwrite": "1",
        "x-cache-control-max-age": str(BLOB_CACHE_MAX_AGE),
    }
    response = requests.put(
        BLOB_API_URL,
        params={"pathname": pathname},
        data=json.dumps(plan, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()


def _blob_load_plan(plan_id: str, token: str) -> dict[str, Any] | None:
    pathname = f"plans/{plan_id}.json"
    headers = _blob_headers(token)
    response = requests.get(
        BLOB_API_URL,
        params={"prefix": pathname},
        headers=headers,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    blobs = response.json().get("blobs", [])
    blob = next((item for item in blobs if item.get("pathname") == pathname), None)
    blob_url = blob.get("url") if isinstance(blob, dict) else None
    if not blob_url:
        return None

    response = requests.get(
        blob_url,
        params={"cacheBust": uuid.uuid4().hex},
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    plan = response.json()
    return plan if isinstance(plan, dict) else None


def _plan_revision(plan: dict[str, Any]) -> int:
    try:
        return int(plan.get("revision") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def load_plan(plan_id: str) -> dict[str, Any] | None:
    with PLAN_LOCK:
        plans = _read_local_plans()
        local_plan = plans.get(plan_id)
        token = os.environ.get("BLOB_READ_WRITE_TOKEN")
        if not token:
            return local_plan if isinstance(local_plan, dict) else None
        try:
            plan = _blob_load_plan(plan_id, token)
        except Exception as exc:
            logger.warning("Vercel Blob read failed for plan %s: %s", plan_id, exc)
            return local_plan if isinstance(local_plan, dict) else None
        if isinstance(plan, dict):
            if isinstance(local_plan, dict) and _plan_revision(local_plan) > _plan_revision(plan):
                return local_plan
            plans[plan_id] = plan
            try:
                _write_local_plans(plans)
            except Exception as exc:
                logger.warning("Local plan cache write failed for plan %s: %s", plan_id, exc)
            return plan
        return local_plan if isinstance(local_plan, dict) else None


def store_plan(plan: dict[str, Any]) -> None:
    stored_plan = dict(plan)
    stored_plan["revision"] = _plan_revision(plan) + 1
    raw_token = stored_plan.get("edit_token")
    if raw_token and not stored_plan.get("edit_token_hash"):
        stored_plan["edit_token_hash"] = hashlib.sha256(str(raw_token).encode()).hexdigest()
    stored_plan.pop("edit_token", None)
    plan_id = stored_plan["id"]

    with PLAN_LOCK:
        plans = _read_local_plans()
        plans[plan_id] = stored_plan
        _write_local_plans(plans)

        token = os.environ.get("BLOB_READ_WRITE_TOKEN")
        if not token:
            return
        try:
            _blob_put_plan(plan_id, stored_plan, token)
        except Exception as exc:
            logger.warning("Vercel Blob write failed for plan %s: %s", plan_id, exc)


def seed_cache_if_needed() -> None:
    global _SEED_CACHE_COPIED
    if _SEED_CACHE_COPIED or not os.environ.get("VERCEL"):
        return
    for source in SEED_CACHE_DIR.glob("*.json"):
        target = CACHE_DIR / source.name
        if target.exists():
            continue
        try:
            with source.open("rb") as source_file, target.open("xb") as target_file:
                shutil.copyfileobj(source_file, target_file)
        except FileExistsError:
            continue
    _SEED_CACHE_COPIED = True


def cache_path(url: str, params: dict[str, Any] | None = None) -> Path:
    seed_cache_if_needed()
    key = hashlib.sha256(json.dumps([url, params or {}], sort_keys=True).encode()).hexdigest()
    return CACHE_DIR / f"{key}.json"


def read_cached_json(url: str, params: dict[str, Any] | None = None) -> Any | None:
    path = cache_path(url, params)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def api_json(
    url: str,
    params: dict[str, Any] | None = None,
    required_key: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[Any | None, str | None, str]:
    error = None
    try:
        response = http_get(url, params=params or {}, headers=headers or {})
        if response.status_code != 200:
            error = f"{url} returned HTTP {response.status_code}"
        else:
            data = response.json()
            if required_key and required_key not in data:
                error = f"{url} response shape changed: missing {required_key}"
            else:
                cache_path(url, params).write_text(json.dumps(data))
                return data, None, "live"
    except Exception as exc:
        error = f"{url} failed: {exc.__class__.__name__}"
    cached = read_cached_json(url, params)
    if cached is not None and (not required_key or required_key in cached):
        return cached, (error or "live source unavailable") + "; replayed cached response", "cache"
    return None, error or f"{url} failed", "failed"


def normalize_slug(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def is_vancouver_city(city: str) -> bool:
    slug = normalize_slug(str(city).replace(".", ""))
    if slug == "vancouver":
        return True
    return slug.startswith("vancouver-") and all(
        token in {"bc", "british", "columbia", "canada", "ca"}
        for token in slug.split("-")[1:]
    )


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-zA-Z0-9]+", text.lower()) if len(t) > 2]


def compact(text: Any, limit: int = 260) -> str:
    if text is None:
        return ""
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def indefinite_article(phrase: str) -> str:
    first = re.match(r"[A-Za-z]+", phrase.strip())
    if not first:
        return "a"
    word = first.group(0)
    lower = word.casefold()
    if lower.startswith(("honest", "honor", "hour", "heir")):
        return "an"
    if lower.startswith(("uni", "use", "euro", "ewe", "one", "once")):
        return "a"
    if word.isupper() and len(word) > 1 and word[0] in "AEFHILMNORSX":
        return "an"
    return "an" if lower[0] in "aeiou" else "a"


def count_phrase(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else plural or f'{singular}s'}"


def extract_next_data(html: str) -> dict[str, Any] | None:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except Exception:
        return None


def http_get(url: str, **kwargs: Any) -> requests.Response:
    headers = kwargs.pop("headers", {})
    headers.setdefault("User-Agent", USER_AGENT)
    headers.setdefault("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    return requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT, **kwargs)


def allow_plan_request(request) -> bool:
    client_ip = ""
    if os.environ.get("VERCEL"):
        client_ip = (
            request.headers.get("x-vercel-forwarded-for", "")
            or request.headers.get("x-real-ip", "")
        ).split(",", 1)[0].strip()
    elif os.environ.get("TRUST_PROXY") == "1":
        forwarded_for = request.headers.get("X-Forwarded-For", "")
        client_ip = forwarded_for.split(",", 1)[0].strip() if forwarded_for.strip() else ""
    if not client_ip:
        client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    cutoff = now - PLAN_RATE_WINDOW_SECONDS
    timestamps = _PLAN_REQUESTS_BY_IP.setdefault(client_ip, [])
    while timestamps and timestamps[0] <= cutoff:
        timestamps.pop(0)
    if len(timestamps) >= PLAN_RATE_LIMIT:
        return False
    timestamps.append(now)
    return True


def rate_limit_response() -> JSONResponse:
    return JSONResponse(
        {"error": "You’ve reached the plan limit. Please wait a few minutes before trying again."},
        status_code=429,
    )


def decode_duckduckgo_link(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href:
        query = parse_qs(urlparse(href).query)
        if query.get("uddg"):
            return unquote(query["uddg"][0])
    return href


def web_search(query: str, limit: int = 5) -> tuple[list[dict[str, str]], str | None, str]:
    url = "https://html.duckduckgo.com/html/"
    params = {"q": query}
    try:
        response = http_get(url, params=params)
        if response.status_code not in (200, 202):
            error = f"Web search returned HTTP {response.status_code}"
        else:
            soup = BeautifulSoup(response.text, "html.parser")
            results = []
            for result in soup.select(".result")[:limit]:
                anchor = result.select_one(".result__a")
                snippet = result.select_one(".result__snippet")
                if not anchor:
                    continue
                href = decode_duckduckgo_link(anchor.get("href", ""))
                title = compact(anchor.get_text(" "), 140)
                if not href or not title:
                    continue
                results.append(
                    {
                        "title": title,
                        "url": href,
                        "snippet": compact(snippet.get_text(" ") if snippet else "", 240),
                        "query": query,
                    }
                )
            if results:
                cache_path(url, params).write_text(json.dumps({"results": results}))
                return results, None, "live"
            error = "Web search returned no parseable results"
    except Exception as exc:
        error = f"Web search failed: {exc.__class__.__name__}"
    cached = read_cached_json(url, params)
    if cached and cached.get("results"):
        rows = cached["results"][:limit]
        for row in rows:
            row["cached"] = True
        return rows, error + "; replayed cached response", "cache"
    return [], error, "failed"


def parse_luma_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    try:
        initial = payload["props"]["pageProps"]["initialData"]
    except Exception:
        return [], None
    if initial.get("kind") == "discover-place":
        data = initial.get("data", {})
        return data.get("events", []) or [], data.get("place")
    places = initial.get("places") or []
    return [], {"places": places}


def luma_city_input_slug(city: str) -> str | None:
    city_input = str(city).strip()
    candidate_url = city_input if re.match(r"^[a-z][a-z0-9+.-]*://", city_input, re.IGNORECASE) else f"https://{city_input}"
    parsed_url = urlparse(candidate_url)
    if (parsed_url.hostname or "").lower() in {"luma.com", "www.luma.com", "lu.ma", "www.lu.ma"}:
        path_parts = parsed_url.path.strip("/").split("/", 1)
        if path_parts and path_parts[0]:
            return unquote(path_parts[0])
    return None


def normalize_luma_city_slug(city: str) -> str:
    city_input = luma_city_input_slug(city) or str(city).strip()
    normalized_slug = normalize_slug(city_input)
    return LUMA_CITY_ALIASES.get(normalized_slug, normalized_slug)


def fetch_luma_city(city: str) -> dict[str, Any]:
    slug = normalize_luma_city_slug(city)
    errors: list[str] = []
    place = None
    events: list[dict[str, Any]] = []
    rungs: list[str] = []
    states: list[str] = []
    place_data, place_error, place_state = api_json("https://api.lu.ma/discover/get-place", {"slug": slug}, "place")
    states.append(place_state)
    if place_error:
        errors.append(place_error)
    if place_data:
        place = place_data.get("place")
    if place and place.get("api_id"):
        params = {"discover_place_api_id": place["api_id"], "pagination_limit": 50}
        event_data, event_error, event_state = api_json("https://api.lu.ma/discover/get-paginated-events", params, "entries")
        states.append(event_state)
        if event_error:
            errors.append(event_error)
        if event_data and event_data.get("entries"):
            events = event_data["entries"]
            rungs.append(f"keyless Luma discovery API ({place_state}/{event_state})")
    if not events:
        static_url = f"https://luma.com/{slug}"
        try:
            response = http_get(static_url)
            if response.status_code == 200:
                payload = extract_next_data(response.text)
                static_events, static_place = parse_luma_payload(payload or {})
                if static_events:
                    events = static_events
                    place = place or static_place
                    rungs.append("static Luma city page fallback")
                    states.append("fallback")
                else:
                    errors.append("static Luma city page did not expose events")
            else:
                errors.append(f"{static_url} returned HTTP {response.status_code}")
        except Exception as exc:
            errors.append(f"static Luma fallback failed: {exc.__class__.__name__}")
    place_name = (place.get("name") or place.get("title")) if isinstance(place, dict) else ""
    if place_name:
        for event in events:
            event.setdefault("_luma_place_name", place_name)
    return {
        "events": events,
        "place": place,
        "errors": errors,
        "url": f"https://luma.com/{slug}",
        "rungs": rungs or ["no Luma rung succeeded"],
        "state": (
            "fallback"
            if "fallback" in states and events
            else "cache"
            if events and "cache" in states
            else "live"
            if events
            else "failed"
        ),
    }


def event_slug(url: str) -> str:
    return urlparse(url).path.strip("/").split("/")[0]


def enrich_event_records(records: list[dict[str, Any]], limit: int = 7) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    enriched = list(records)
    for index, record in enumerate(enriched[:limit]):
        slug = event_slug(record.get("url", ""))
        if not slug:
            continue
        payload, error, state = api_json("https://api.lu.ma/url", {"url": slug}, "data")
        record["detail_state"] = state
        if error:
            errors.append(error)
        if not payload or payload.get("kind") != "event":
            continue
        detail = payload.get("data", {})
        detail["_source"] = record.get("source", "city discovery")
        replacement = event_record(detail)
        replacement["luma_place_name"] = record.get("luma_place_name", "")
        replacement["score"] = record.get("score", 0)
        replacement["why_relevant"] = record.get("why_relevant", "")
        replacement["detail_state"] = state
        enriched[index] = replacement
    return enriched, errors


def company_slug_candidates(company: str) -> list[str]:
    base = normalize_slug(company)
    squashed = base.replace("-", "")
    first = base.split("-")[0]
    candidates = [base, squashed, first]
    return list(dict.fromkeys(x for x in candidates if x))


def fetch_company_calendar(company: str) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    for slug in company_slug_candidates(company):
        payload, error, state = api_json("https://api.lu.ma/url", {"url": slug}, "data")
        if error:
            errors.append(error)
        if payload and payload.get("kind") == "calendar":
            data = payload.get("data", {})
            calendar = data.get("calendar") if isinstance(data, dict) else None
            data = dict(calendar or data)
            data["lookup_company"] = company
            data["lookup_slug"] = slug
            data["lookup_state"] = state
            return data, errors
    return None, errors


def fetch_calendar_history(calendar_api_id: str, limit: int = 25) -> tuple[list[dict[str, Any]], str | None, str]:
    params = {"calendar_api_id": calendar_api_id, "pagination_limit": limit, "period": "past"}
    payload, error, state = api_json("https://api.lu.ma/calendar/get-items", params, "entries")
    if payload and payload.get("entries"):
        return payload["entries"], error, state
    return [], error or "calendar history unavailable", state


def event_record(raw: dict[str, Any]) -> dict[str, Any]:
    event = raw.get("event", {})
    geo = event.get("geo_address_info") or {}
    calendar = raw.get("calendar") or {}
    hosts = raw.get("hosts") or []
    host_names = []
    host_profiles = []
    for host in hosts:
        person = host.get("user") or host.get("host") or host
        name = person.get("name") or person.get("full_name") or person.get("username")
        handle = person.get("twitter_handle") or person.get("x_handle") or person.get("twitter_username")
        if handle:
            handle = str(handle).strip().lstrip("@").rstrip("/")
            if "x.com/" in handle or "twitter.com/" in handle:
                handle = handle.split("/", 1)[-1]
        if name:
            host_names.append(name)
            host_profiles.append({"name": name, "handle": handle or ""})
        elif handle:
            host_profiles.append({"name": handle, "handle": handle})
    event_url = event.get("url") or ""
    if event_url and not event_url.startswith("http"):
        event_url = f"https://luma.com/{event_url}"
    guest_count = raw.get("guest_count") or raw.get("ticket_count") or 0
    try:
        guest_count = int(guest_count)
    except Exception:
        guest_count = 0
    raw_categories = event.get("categories") or event.get("tags") or raw.get("categories") or raw.get("tags") or []
    if isinstance(raw_categories, (str, dict)):
        raw_categories = [raw_categories]
    categories = []
    for category in raw_categories:
        if isinstance(category, dict):
            value = category.get("name") or category.get("label") or category.get("slug")
        else:
            value = category
        if value:
            categories.append(compact(value, 60))
    single_category = event.get("category") or raw.get("category")
    if isinstance(single_category, dict):
        single_category = single_category.get("name") or single_category.get("label")
    if single_category:
        categories.append(compact(single_category, 60))
    return {
        "id": raw.get("api_id") or event.get("api_id") or event.get("event_api_id") or str(uuid.uuid4()),
        "name": event.get("name") or "Untitled event",
        "url": event_url,
        "start_at": event.get("start_at"),
        "end_at": event.get("end_at"),
        "timezone": event.get("timezone"),
        "venue": geo.get("description") or geo.get("address") or geo.get("short_address") or "Venue not public",
        "address": geo.get("full_address") or geo.get("short_address") or geo.get("address") or "",
        "city": geo.get("city") or "",
        "luma_place_name": raw.get("_luma_place_name") or raw.get("luma_place_name") or "",
        "host_names": host_names,
        "host_profiles": host_profiles,
        "host_handles": list(dict.fromkeys(profile["handle"] for profile in host_profiles if profile["handle"])),
        "categories": list(dict.fromkeys(categories)),
        "calendar_name": calendar.get("name") or calendar.get("title") or "",
        "calendar_description": compact(calendar.get("description_short") or calendar.get("description") or "", 220),
        "guest_count": guest_count,
        "cover_url": event.get("cover_url") or event.get("social_image_url") or "",
        "location_type": event.get("location_type") or "unknown",
        "source": raw.get("_source") or raw.get("source") or "city discovery",
    }


def score_events(events: list[dict[str, Any]], theme: str, companies: list[str]) -> list[dict[str, Any]]:
    theme_tokens = tokens(theme)
    company_tokens = [c.lower() for c in companies]
    scored = []
    for item in events:
        haystack = " ".join(
            [
                item.get("name", ""),
                item.get("calendar_name", ""),
                item.get("calendar_description", ""),
                " ".join(item.get("host_names", [])),
                item.get("venue", ""),
            ]
        ).lower()
        score = 0
        reasons = []
        for token in theme_tokens:
            if token in haystack:
                score += 4
                reasons.append(f"matches “{token}”")
        for company in company_tokens:
            if company and company in haystack:
                score += 8
                reasons.append(f"mentions {company}")
        if item.get("guest_count", 0) >= 80:
            score += 2
            reasons.append(f"{item['guest_count']} attendees")
        if item.get("location_type") == "offline":
            score += 1
        item["score"] = score
        item["why_relevant"] = "; ".join(reasons[:3]) or "Useful local format, venue or host evidence"
        scored.append(item)
    return sorted(scored, key=lambda x: (x["score"], x.get("guest_count", 0)), reverse=True)


def select_comparable_events(
    events: list[dict[str, Any]],
    companies: list[str],
    limit: int = 8,
    city: str | None = None,
) -> list[dict[str, Any]]:
    if city:
        events = sorted(
            (event for event in events if event_matches_city(event, city)),
            key=lambda event: (event.get("score", 0), event.get("guest_count", 0)),
            reverse=True,
        )
    selected = list(events[:limit])
    selected_ids = {str(event.get("id")) for event in selected}
    for company in companies:
        source = f"partner calendar: {company}".casefold()
        partner_event = next((event for event in events if event.get("source", "").casefold() == source), None)
        if partner_event and str(partner_event.get("id")) not in selected_ids:
            selected.append(partner_event)
            selected_ids.add(str(partner_event.get("id")))
    return selected


def select_partner_format_history(
    events: list[dict[str, Any]],
    companies: list[str],
    city: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    requested_companies = {dedupe_key(company) for company in companies}
    history = []
    for event in events:
        source = event.get("source", "")
        if not source.startswith("partner calendar: ") or event_matches_city(event, city):
            continue
        company = source.removeprefix("partner calendar: ").strip()
        if dedupe_key(company) in requested_companies:
            history.append(event)
    return sorted(history, key=lambda event: (event.get("score", 0), event.get("guest_count", 0)), reverse=True)[:limit]


def dedupe_key(text: str) -> str:
    value = str(text)
    key = re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)
    return key or value.strip().casefold()


def event_matches_city(event: dict[str, Any], city: str) -> bool:
    city_key = normalize_slug(city)
    if not city_key:
        return False
    city_aliases = {city_key}
    for family in CITY_MATCH_FAMILIES:
        if city_key in family or any(alias in city_key for alias in family if "-" in alias):
            city_aliases.update(family)
            break
    short_aliases = {"la", "sf", "nyc"}
    city_locations = [
        normalize_slug(str(event.get(field) or ""))
        for field in ("city", "region", "luma_place_name")
    ]
    all_locations = city_locations + [
        normalize_slug(str(event.get(field) or ""))
        for field in ("address", "venue")
    ]
    for location in all_locations:
        if not location:
            continue
        for alias in city_aliases:
            if alias in short_aliases:
                if location in city_locations and alias in location.split("-"):
                    return True
                continue
            if ("-" in alias and alias in location) or ("-" not in alias and alias in location.split("-")):
                return True
    return False


def event_start_time(event: dict[str, Any]) -> datetime | None:
    start_at = event.get("start_at")
    if not isinstance(start_at, str) or not start_at.strip():
        return None
    try:
        parsed = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def derive_venues(
    events: list[dict[str, Any]],
    city: str,
    attendees: int,
    theme: str,
    partner_companies: list[str] | None = None,
) -> list[dict[str, Any]]:
    venues: dict[str, dict[str, Any]] = {}
    now = datetime.now(timezone.utc)
    for event in events:
        event_city = event.get("city") or ""
        if event_city and normalize_slug(city) not in normalize_slug(event_city):
            continue
        if not event_matches_city(event, city):
            continue
        address = event.get("address") or ""
        venue_name = event.get("venue") or ""
        if not address or "not public" in venue_name.lower():
            continue
        key = dedupe_key(address or venue_name)
        entry = venues.setdefault(
            key,
            {
                "name": venue_name.split(".")[0][:90] or address,
                "address": address,
                "city": event.get("city") or "",
                "capacity": "Unknown — infer from past attendance",
                "cost": "Ask venue",
                "fit": "Observed hosting comparable Luma events",
                "url": "",
                "evidence": [],
                "max_attendance": 0,
                "upcoming_count": 0,
                "source_type": "partner-calendar" if event.get("source", "").startswith("partner calendar: ") else "luma",
                "partner_host_counts": {},
            },
        )
        if event.get("source") == "city discovery":
            entry["source_type"] = "luma"
        if event.get("city") and not entry.get("city"):
            entry["city"] = event["city"]
        start_time = event_start_time(event)
        if start_time and start_time < now:
            entry["evidence"].append(event.get("name", "Luma event"))
            entry["max_attendance"] = max(entry["max_attendance"], int(event.get("guest_count") or 0))
            source = event.get("source", "")
            if source.startswith("partner calendar: "):
                company = source.removeprefix("partner calendar: ").strip()
                if company:
                    entry["partner_host_counts"][company] = entry["partner_host_counts"].get(company, 0) + 1
        elif start_time and start_time >= now:
            entry["upcoming_count"] += 1
    result = list(venues.values())
    city_key = city.strip().lower()
    for key, rows in CURATED_VENUES.items():
        matches_city = (
            is_vancouver_city(city)
            if key == "vancouver"
            else key in city_key or city_key in key
        )
        if matches_city:
            for row in rows:
                k = dedupe_key(row["address"])
                if k not in venues:
                    item = dict(row)
                    item.update({"evidence": ["Curated starting point — verify availability"], "max_attendance": 0, "source_type": "curated"})
                    result.append(item)
    for venue in result:
        if venue.get("upcoming_count"):
            count = venue["upcoming_count"]
            venue["evidence"].append(f"upcoming: {count} {'event' if count == 1 else 'events'}")
        for company, count in venue.get("partner_host_counts", {}).items():
            venue["evidence"].append(f"{company} hosted {count} {'event' if count == 1 else 'events'} here")
        venue["evidence"] = list(dict.fromkeys(venue.get("evidence", [])))
        numeric_capacity = 0
        nums = [int(n) for n in re.findall(r"\d+", venue.get("capacity", ""))]
        if nums:
            numeric_capacity = max(nums)
        score = 0
        if venue.get("source_type") == "luma":
            score += 5
        elif venue.get("source_type") == "partner-calendar":
            score += 1
        if event_matches_city(venue, city):
            score += 4
        if venue.get("max_attendance", 0) >= attendees:
            score += 4
        elif numeric_capacity >= attendees:
            score += 3
        if any(token in (venue.get("fit", "") + venue.get("name", "")).lower() for token in tokens(theme)):
            score += 2
        venue["score"] = score
        if venue.get("max_attendance"):
            venue["capacity"] = f"Observed {venue['max_attendance']}+ attendees"
        venue["verification"] = "Verify date, insurance, AV, staffing, catering and total cost before booking"
    def venue_rank(venue: dict[str, Any]) -> tuple[int, int, int, int]:
        if venue.get("source_type") != "curated":
            return 1, venue["score"], 0, 0
        capacity = [int(number) for number in re.findall(r"\d+", venue.get("capacity", ""))]
        if len(capacity) < 2:
            return 0, 0, -10**9, venue["score"]
        lower, upper = capacity[:2]
        if lower <= attendees <= upper:
            return 0, 1, 0, venue["score"]
        return 0, 0, -min(abs(attendees - lower), abs(attendees - upper)), venue["score"]

    ranked = sorted(result, key=venue_rank, reverse=True)
    shortlist = ranked[:6]
    protected_companies: set[str] = set()
    for company in partner_companies or []:
        if any(venue.get("partner_host_counts", {}).get(company) for venue in shortlist):
            protected_companies.add(company)
            continue
        candidate = next(
            (venue for venue in ranked if venue.get("partner_host_counts", {}).get(company)),
            None,
        )
        if not candidate:
            continue
        replaceable = [
            index
            for index, venue in enumerate(shortlist)
            if not any(venue.get("partner_host_counts", {}).get(name) for name in protected_companies)
        ]
        if replaceable:
            replace_index = min(replaceable, key=lambda index: shortlist[index]["score"])
            shortlist[replace_index] = candidate
            shortlist = sorted(shortlist, key=venue_rank, reverse=True)
        protected_companies.add(company)
    return shortlist


def collect_web_resources(city: str, theme: str, companies: list[str]) -> tuple[list[dict[str, str]], list[str], dict[str, str]]:
    company_text = " ".join(companies[:2])
    queries = [
        ("luma", f"site:lu.ma {city} {theme} {company_text}".strip()),
        ("venue", f"{city} {theme} event venue rental"),
        ("partner", f"{city} {theme} community sponsor meetup {company_text}".strip()),
    ]
    resources: list[dict[str, str]] = []
    errors: list[str] = []
    health: dict[str, str] = {}
    for kind, query in queries:
        rows, error, state = web_search(query, 5)
        health[kind] = state
        if error:
            errors.append(f"{kind}: {error}")
        for row in rows:
            row["kind"] = kind
            resources.append(row)
    return resources[:16], errors, health


def fetch_x_resources(
    city: str,
    theme: str,
    companies: list[str],
) -> tuple[list[dict[str, str]], list[str], str]:
    query = f'"{city}" "{theme}" event {" ".join(companies[:2])}'.strip()
    token = os.environ.get("X_BEARER_TOKEN")
    if token:
        payload, error, state = api_json(
            "https://api.x.com/2/tweets/search/recent",
            {"query": query, "max_results": 10, "expansions": "author_id", "user.fields": "name,username"},
            "data",
            {"Authorization": f"Bearer {token}"},
        )
        if payload and isinstance(payload.get("data"), list):
            users = {
                user.get("id"): user
                for user in payload.get("includes", {}).get("users", [])
                if user.get("id")
            }
            resources = []
            for post in payload["data"]:
                author = users.get(post.get("author_id"), {})
                handle = author.get("username")
                post_id = post.get("id")
                url = f"https://x.com/{handle}/status/{post_id}" if handle and post_id else "https://x.com"
                resources.append(
                    {
                        "title": compact(post.get("text") or "Recent public X post", 140),
                        "url": url,
                        "snippet": compact(post.get("text") or "", 240),
                        "query": query,
                        "kind": "x",
                        "source_state": state,
                    }
                )
            return resources, ([error] if error else []), state
        if error:
            errors = [f"x: {error}"]
        else:
            errors = ["x: X search returned no usable data"]
    else:
        errors = []

    rows, error, state = web_search(f"site:x.com {city} {theme} event {' '.join(companies[:2])}".strip(), 5)
    if error:
        errors.append(f"x fallback: {error}")
    for row in rows:
        row["kind"] = "x"
        row["source_state"] = "fallback"
        row["confidence"] = "exploratory"
        row["title"] = f"Exploratory lead · {row.get('title', 'X search result')}"
    return rows, errors, "fallback" if rows else "failed"


def recommend_partners(events: list[dict[str, Any]], resources: list[dict[str, str]], companies: list[str], city: str) -> list[dict[str, Any]]:
    partners: dict[str, dict[str, Any]] = {}
    for company in companies:
        if not company:
            continue
        partners[dedupe_key(company)] = {
            "name": company,
            "type": "Requested collaborator",
            "evidence": ["Named by organizer as a desired partner"],
            "angle": "Ask for co-hosting, speaker time, credits, venue access or demo judges",
            "confidence": "high",
        }
    for event in events:
        source = event.get("source", "")
        if source.startswith("partner calendar: ") and not event_matches_city(event, city):
            company = source.removeprefix("partner calendar: ").strip()
            partner = partners.get(dedupe_key(company))
            event_name = event.get("name")
            if partner and event_name:
                line = f"Format evidence: {event_name}"
                if line not in partner["evidence"]:
                    partner["evidence"].append(line)
    local_events = [event for event in events if event_matches_city(event, city)]
    for event in local_events[:10]:
        for name in [event.get("calendar_name", "")]:
            if not name or len(name) < 3 or name.strip().lower() == "personal":
                continue
            key = dedupe_key(name)
            entry = partners.setdefault(
                key,
                {
                    "name": name,
                    "type": "Luma host/community",
                    "evidence": [],
                    "angle": "Potential co-host, community distribution channel or speaker source",
                    "confidence": "medium",
                },
            )
            entry["evidence"].append(event.get("name", "Luma event"))
        for host in event.get("host_profiles", []):
            name = host.get("name")
            if not name or len(name) < 3:
                continue
            key = dedupe_key(name)
            entry = partners.setdefault(
                key,
                {
                    "name": name,
                    "type": "Luma host/community",
                    "evidence": [],
                    "angle": "Potential co-host, community distribution channel or speaker source",
                    "confidence": "medium",
                },
            )
            entry["evidence"].append(event.get("name", "Luma event"))
            if host.get("handle"):
                entry["x_url"] = f"https://x.com/{host['handle']}"
    for row in resources:
        if row.get("kind") != "partner":
            continue
        domain = urlparse(row.get("url", "")).netloc.replace("www.", "")
        if not domain or "duckduckgo" in domain:
            continue
        key = dedupe_key(domain)
        partners.setdefault(
            key,
            {
                "name": domain,
                "type": "Web-discovered ecosystem resource",
                "evidence": [row.get("title", "Search result")],
                "angle": "Research for sponsorship, speakers, venue referrals or community distribution",
                "confidence": "exploratory",
            },
        )
    output = list(partners.values())
    for partner in output:
        partner["evidence"] = list(dict.fromkeys(partner.get("evidence", [])))[:3]
    evidence_partners = [partner for partner in output if partner.get("confidence") != "exploratory"]
    exploratory_partners = [partner for partner in output if partner.get("confidence") == "exploratory"]
    ranked_partners = (evidence_partners + exploratory_partners)[:8]
    curated_partners = []
    existing_keys = {
        dedupe_key(partner.get("name", ""))
        for partner in ranked_partners
    }
    existing_keys.update(
        dedupe_key(urlparse(partner.get("url", "")).netloc.removeprefix("www."))
        for partner in ranked_partners
        if partner.get("url")
    )
    if is_vancouver_city(city):
        for candidate in CURATED_PARTNERS["vancouver"]:
            name_key = dedupe_key(candidate["name"])
            domain_key = dedupe_key(urlparse(candidate["url"]).netloc.removeprefix("www."))
            if name_key in existing_keys or domain_key in existing_keys:
                continue
            curated_partners.append(
                {
                    **candidate,
                    "type": "Vancouver ecosystem (curated)",
                    "evidence": ["Curated local ecosystem lead — verify fit and contacts"],
                    "angle": "Potential local introduction; confirm fit and public contact before outreach",
                    "confidence": "curated",
                }
            )
            existing_keys.update((name_key, domain_key))
            if len(curated_partners) == 3:
                break
    return ranked_partners + curated_partners


def make_outreach(
    city: str,
    theme: str,
    companies: list[str],
    attendees: int,
    venues: list[dict[str, Any]],
    partners: list[dict[str, Any]],
    has_local_evidence: bool = False,
    unverified_companies: set[str] | None = None,
) -> list[dict[str, Any]]:
    venue = venues[0]["name"] if venues else ""
    partner = partners[0]["name"] if partners else (companies[0] if companies else "your team")
    company_line = ", ".join(companies) if companies else "relevant ecosystem partners"
    unverified_companies = unverified_companies or set()
    partner_unverified = dedupe_key(partner) in {dedupe_key(company) for company in unverified_companies}
    article = indefinite_article(theme)
    partner_evidence = (
        f"I couldn't verify your public event footprint from the references I have, so I wanted to check whether you're the right team before assuming a fit."
        if partner_unverified
        else f"Local comparable events suggest a possible fit with {company_line}."
        if has_local_evidence
        else f"We're exploring whether {company_line} may be a fit for this event."
    )
    partner_title = (
        f"Verify and ask {partner} to co-host or sponsor"
        if partner_unverified
        else f"Ask {partner} to co-host or sponsor"
    )
    venue_title = f"Check availability at {venue}" if venue else f"Ask about venue options in {city}"
    venue_body = (
        f"Hello — I'm exploring {venue} for {article} {theme} event in {city}."
        if venue
        else f"Hello — we're looking for a suitable space in {city} for {article} {theme} event."
    )
    return [
        {
            "id": "partner-outreach",
            "kind": "Partner outreach",
            "title": partner_title,
            "status": "pending",
            "why": "Partnerships affect money, distribution and speakers, so the agent prepares outreach for human review.",
            "body": f"Hi {partner} team — I'm organizing {article} {theme} event in {city} for roughly {attendees} builders and operators. {partner_evidence} Would you be open to a 20-minute conversation about co-hosting, providing a speaker/judge, or supporting venue and catering costs? I can share the one-page brief and draft run of show.",
        },
        {
            "id": "venue-inquiry",
            "kind": "Venue inquiry",
            "title": venue_title,
            "status": "pending",
            "why": "A venue inquiry creates a real-world commitment thread; a human must approve the exact dates, budget ceiling and requirements.",
            "body": f"{venue_body} Expected attendance is about {attendees}. Could you share recommendations, availability in the next 6-10 weeks, rental pricing, included AV/staffing, insurance requirements, catering rules and any blackout dates?",
        },
        {
            "id": "speaker-invites",
            "kind": "Speaker outreach",
            "title": "Invite speakers and demo judges",
            "status": "pending",
            "why": "Names and personalized notes are suggested from evidence, but sending reputationally sensitive messages stays human-approved.",
            "body": f"Hi — we're assembling a small speaker and judge bench for {article} {theme} event in {city}. The format is a focused demo night with practical operator lessons, not a generic panel. Would you be interested in giving a 10-minute talk or judging demos? Happy to send the brief and coordinate around your schedule.",
        },
    ]


def failure_playbook(source_health: dict[str, str], errors: list[str]) -> list[dict[str, str]]:
    rows = [
        {
            "failure": "Luma page missing, private or rate-limited",
            "agent_response": "Marks Luma degraded, keeps any parsed evidence, and asks the organizer to upload/export target event links rather than inventing data.",
        },
        {
            "failure": "Web or X search returns weak results",
            "agent_response": "Shows source health, separates verified evidence from exploratory leads, and queues manual research instead of silently failing.",
        },
        {
            "failure": "Venue capacity, price or availability is unknown",
            "agent_response": "Blocks booking, creates a venue inquiry approval card, and keeps a backup shortlist.",
        },
        {
            "failure": "Partner does not reply",
            "agent_response": "Recommends follow-up after three business days and a second contact; no autonomous spam or repeated sending.",
        },
    ]
    if errors:
        rows.insert(0, {"failure": "Observed in this run", "agent_response": "; ".join(errors[:3])})
    if source_health.get("x") != "live":
        rows.append({"failure": "X/Twitter public search is incomplete", "agent_response": "Treats X as a hint source only and labels those leads exploratory."})
    return rows


def combined_source_state(states: list[str], has_data: bool = False) -> str:
    if not states:
        return "failed"
    if "fallback" in states:
        return "fallback"
    if "failed" in states and has_data:
        return "fallback"
    if "live" in states:
        return "live"
    if "cache" in states:
        return "cache"
    return "failed"


def build_runbook(theme: str, city: str, attendees: int) -> list[dict[str, str]]:
    runbook = [
        {"phase": "Today", "action": f"Confirm event thesis: {theme} in {city}; pick one audience promise and one measurable outcome."},
        {"phase": "Next 24 hours", "action": f"Approve venue and partner outreach; hold two dates; target capacity {attendees}."},
        {"phase": "Week 1", "action": "Publish Luma page, recruit 3 speakers/demos, open a waitlist, and start sponsor conversations."},
        {"phase": "Weeks 2-4", "action": "Weekly cohort outreach, partner amplification, speaker confirmations and venue logistics checklist."},
        {"phase": "Event week", "action": "Run tech check, print run of show, confirm emergency contacts, capture photos/leads and send post-event follow-ups."},
    ]
    if is_vancouver_city(city):
        runbook.insert(
            1,
            {
                "phase": "Local logistics",
                "action": "Favour venues a short walk from SkyTrain (Waterfront, Granville, Main Street–Science World); plan for rain Oct–Apr with coat check and a covered line-up; cross-post to Luma's Vancouver city calendar.",
            },
        )
    return runbook


def create_plan(payload: dict[str, Any]) -> dict[str, Any]:
    started = time.time()
    warnings: list[str] = []
    raw_city = compact(payload.get("city"), 80)
    raw_theme = compact(payload.get("theme"), 140)
    city = raw_city or "Vancouver"
    theme = raw_theme or "AI agent builder showcase"
    if not raw_city:
        warnings.append("No city was supplied; using Vancouver as the default so the plan can still be reviewed.")
    if not raw_theme:
        warnings.append("No theme was supplied; using “AI agent builder showcase” as the default.")
    companies_input = payload.get("companies")
    if isinstance(companies_input, list):
        companies_raw = ", ".join(
            item.strip() for item in companies_input if isinstance(item, str) and item.strip()
        )
    elif isinstance(companies_input, str):
        companies_raw = companies_input
    else:
        companies_raw = ""
    companies = [compact(x, 60) for x in re.split(r"[,;\n]+", companies_raw) if x.strip()][:5]
    raw_attendees = payload.get("attendees")
    try:
        if isinstance(raw_attendees, bool):
            raise ValueError("Boolean is not an attendee count")
        parsed_attendees = int(raw_attendees) if raw_attendees not in (None, "") else 120
        attendees = max(20, min(1000, parsed_attendees))
        if raw_attendees not in (None, "") and parsed_attendees != attendees:
            warnings.append(f"Expected attendees was adjusted to the supported range of 20–1000 (using {attendees}).")
    except (TypeError, ValueError, OverflowError):
        attendees = 120
        if raw_attendees not in (None, ""):
            warnings.append("Expected attendees was not a number; using 120.")
    trace: list[dict[str, Any]] = []

    def log(step: str, detail: str, status: str = "done") -> None:
        trace.append({"step": step, "detail": detail, "status": status, "at": utc_now()})

    log("Understand brief", f"City={city}; theme={theme}; collaborators={', '.join(companies) or 'none'}; audience≈{attendees}")
    luma_input_slug = luma_city_input_slug(city)
    luma = fetch_luma_city(city)
    if luma_input_slug:
        place = luma.get("place")
        place_name = ""
        if isinstance(place, dict):
            place_name = place.get("name") or place.get("display_name") or place.get("title") or ""
        city = compact(place_name or luma_input_slug.replace("-", " ").replace("_", " ").title(), 80)
        trace[0]["detail"] = f"City={city}; theme={theme}; collaborators={', '.join(companies) or 'none'}; audience≈{attendees}"
    raw_events = luma.get("events", [])
    city_events = score_events([event_record(x) for x in raw_events], theme, companies)
    city_trace_index = len(trace)
    if city_events:
        log(
            "Search Luma city events",
            f"Parsed {count_phrase(len(city_events), 'public event')} from {luma.get('url')}",
            "done" if luma.get("state") == "live" else "fallback",
        )
    else:
        log(
            "Search Luma city events",
            "; ".join(luma.get("errors", [])[:2]) or "No public Luma events found",
            "fallback" if luma.get("state") != "failed" else "failed",
        )
    city_unverified = not city_events and luma.get("state") == "failed"
    if city_unverified:
        suggestion = suggest_city(city)
        warning = f"No public Luma city page was found or reachable for “{city}”; do not treat the venue shortlist as local evidence yet."
        if suggestion and suggestion.lower() != city.lower():
            warning += f" Did you mean {suggestion}?"
        warnings.append(warning)

    enriched_city_events, detail_errors = enrich_event_records(city_events)
    detail_states = [event.get("detail_state") for event in enriched_city_events if event.get("detail_state")]
    luma_detail_state = combined_source_state(detail_states, any(event.get("detail_state") in {"live", "cache"} for event in enriched_city_events))
    enriched_count = sum(1 for event in enriched_city_events if event.get("detail_state") in {"live", "cache"})
    log(
        "Enrich Luma event details",
        f"Enriched {count_phrase(enriched_count, 'event')} of {count_phrase(len(city_events), 'city event')} with host and attendance details",
        "done" if luma_detail_state == "live" else "fallback" if city_events or not detail_states else "failed",
    )

    partner_events: list[dict[str, Any]] = []
    partner_states: list[str] = []
    partner_errors: list[str] = []
    partner_calendar_lookup_states: dict[str, str] = {}
    resolved_companies: set[str] = set()
    unverified_companies: set[str] = set()
    for company in companies:
        calendar, calendar_errors = fetch_company_calendar(company)
        calendar_not_found = not calendar and (
            not calendar_errors or all("returned HTTP 404" in error for error in calendar_errors)
        )
        partner_errors.extend(
            f"{company}: {error}"
            for error in calendar_errors
            if not calendar_not_found
        )
        calendar_state = (
            calendar.get("lookup_state", "failed")
            if calendar
            else "fallback"
            if calendar_not_found
            else "failed"
        )
        partner_calendar_lookup_states[dedupe_key(company)] = (
            "missing" if not calendar else calendar_state
        )
        if calendar:
            resolved_companies.add(company)
        else:
            unverified_companies.add(company)
        log(
            f"Resolve {company} Luma calendar",
            f"Resolved {calendar.get('name') or calendar.get('title') or calendar.get('api_id')}" if calendar else "No matching public Luma calendar found",
            "done" if calendar and calendar_state == "live" else "fallback" if calendar or calendar_state == "fallback" else "failed",
        )
        entries: list[dict[str, Any]] = []
        history_state = "failed"
        if calendar and calendar.get("api_id"):
            entries, history_error, history_state = fetch_calendar_history(calendar["api_id"])
            if history_error:
                partner_errors.append(f"{company}: {history_error}")
        partner_states.append(calendar_state)
        partner_states.append(history_state)
        for entry in entries:
            raw = dict(entry)
            raw["_source"] = f"partner calendar: {company}"
            partner_events.append(event_record(raw))
        log(
            f"Read {company} past calendar events",
            f"Added {count_phrase(len(entries), 'past event')} from {calendar.get('name') or company}" if entries else "No past events returned",
            "done" if entries and history_state == "live" else "fallback" if entries or not calendar or history_error == "calendar history unavailable" else "failed",
        )

    if not companies:
        log("Resolve partner calendars", "Skipped — no partner companies were entered", "skipped")

    scored_partner_events = score_events(partner_events, theme, companies)
    merged_by_id: dict[str, dict[str, Any]] = {}
    for event in enriched_city_events + scored_partner_events:
        merged_by_id.setdefault(str(event.get("id")), event)
    parsed_events = sorted(
        merged_by_id.values(),
        key=lambda event: (event.get("score", 0), event.get("guest_count", 0)),
        reverse=True,
    )

    resources, web_errors, web_health = collect_web_resources(city, theme, companies)
    web_resource_count = len(resources)
    web_state = combined_source_state(list(web_health.values()), bool(resources))
    x_resources, x_errors, x_state = fetch_x_resources(city, theme, companies)
    resources.extend(x_resources)
    known_handles: dict[str, str] = {}
    for event in parsed_events:
        for host in event.get("host_profiles", []):
            if host.get("handle"):
                known_handles.setdefault(host["handle"], host.get("name") or host["handle"])
    for handle, name in known_handles.items():
        resources.append(
            {
                "title": f"Known event host: {name} (@{handle})",
                "url": f"https://x.com/{handle}",
                "snippet": "Host account from Luma event details; identity should be verified before outreach.",
                "kind": "x-host",
                "source_state": "live" if any(event.get("detail_state") == "live" for event in parsed_events) else "cache",
            }
        )
    resources = resources[:20]
    other_source_data = bool(city_events or partner_events or x_resources or known_handles)
    log(
        "Search web resources",
        f"Collected {count_phrase(web_resource_count, 'web result')}",
        "done" if web_resource_count and web_state == "live" else "fallback" if web_resource_count or other_source_data or not web_errors else "failed",
    )
    log(
        "Search X resources",
        f"Collected {count_phrase(len(x_resources), 'exploratory X result' if x_state == 'fallback' else 'X result')} and {count_phrase(len(known_handles), 'known host handle')}",
        "done" if x_resources and x_state == "live" else "fallback" if x_resources or other_source_data or not x_errors else "failed",
    )
    venues = derive_venues(parsed_events, city, attendees, theme, companies)
    venue_status = (
        "done"
        if any(venue.get("source_type") in {"luma", "partner-calendar"} for venue in venues)
        else "fallback"
        if venues
        else "failed"
    )
    log(
        "Rank venues",
        f"Ranked {count_phrase(len(venues), 'venue candidate')} using observed attendance, local evidence and fit",
        venue_status,
    )
    partners = recommend_partners(parsed_events, resources, companies, city)
    unverified_keys = {dedupe_key(company) for company in unverified_companies}
    for partner in partners:
        partner_key = dedupe_key(partner.get("name", ""))
        if partner_key in unverified_keys:
            partner["type"] = "Requested collaborator · unverified"
            partner["evidence"] = ["Named by organizer; public Luma calendar or event history could not be verified"]
            partner["angle"] = "Verify the organization and the correct contact before treating it as a co-host or sponsor"
            partner["confidence"] = "low"
        elif (
            partner.get("type") == "Requested collaborator"
            and partner_calendar_lookup_states.get(partner_key) in {"failed", "missing"}
        ):
            partner["confidence"] = "low"
    if unverified_companies:
        warnings.append(
            "Could not verify public Luma calendars or event history for "
            + ", ".join(sorted(unverified_companies))
            + "; treat those collaborators as unverified leads, not confirmed partners."
        )
    partner_status = (
        "done"
        if any(partner.get("type") != "Requested collaborator" for partner in partners)
        else "fallback"
        if partners
        else "fallback"
    )
    log(
        "Map partner graph",
        f"Identified {count_phrase(len(partners), 'collaborator/community target')}",
        partner_status,
    )
    if not city_events and luma.get("state") == "failed" and (partner_events or web_resource_count or x_resources or venues):
        trace[city_trace_index]["status"] = "fallback"
    if other_source_data:
        for item in trace:
            if item["status"] == "failed" and (
                item["step"].startswith(("Resolve ", "Read "))
                or item["step"] in {"Search Luma city events", "Search web resources", "Search X resources"}
            ):
                item["status"] = "fallback"

    partner_state = (
        "skipped"
        if not companies
        else combined_source_state(partner_states, bool(partner_events or city_events or resources))
    )
    source_health = {
        "luma_city": luma.get("state", "failed"),
        "luma_detail": luma_detail_state,
        "partner_calendars": partner_state,
        "web": web_state,
        "x": x_state,
    }
    errors = list(luma.get("errors", [])) + detail_errors + partner_errors + web_errors + x_errors
    local_events = [event for event in parsed_events if event_matches_city(event, city)]
    degraded_sources = [
        name.replace("_", " ")
        for name, state in source_health.items()
        if state in {"fallback", "failed"}
    ]
    if degraded_sources:
        warnings.append(
            "Research is degraded for "
            + ", ".join(degraded_sources)
            + "; cached or fallback leads are labelled and must be verified before commitments."
        )
    approvals = make_outreach(
        city,
        theme,
        companies,
        attendees,
        venues,
        partners,
        has_local_evidence=bool(local_events),
        unverified_companies=unverified_companies,
    )
    best_event = local_events[0] if local_events else None
    best_venue = venues[0] if venues else None
    public_calendar_companies = [company for company in companies if company in resolved_companies]
    unverified_list = [company for company in companies if company in unverified_companies]
    if not companies:
        collaborator_phrase = "with local ecosystem partners still to be identified"
    elif unverified_list and not public_calendar_companies:
        collaborator_phrase = f"with requested collaborator {', '.join(unverified_list)} still unverified"
    else:
        collaborator_phrase = "with partner research described below"
    concept = (
        f"A {attendees}-person {theme} gathering in {city}, {collaborator_phrase}, grounded in comparable local event formats."
        if local_events
        else f"A {attendees}-person {theme} gathering in {city}, {collaborator_phrase}, developed from the brief because no local comparable events were found in this run."
    )
    partner_claims = [
        f"{company} has a public Luma calendar (not a confirmed co-host)"
        for company in public_calendar_companies
    ]
    partner_claims.extend(f"{company} is still unverified" for company in unverified_list)
    if partner_claims:
        concept += " Partner research: " + "; ".join(partner_claims) + "."
    if city_unverified:
        concept += f" “{city}” could not be verified as a public Luma city, so the location evidence needs manual confirmation."
    if best_event:
        concept += f" Closest observed comparable: {best_event['name']}."
    recommended_next_step = (
        "Verify the city spelling or paste a known Luma city/event link before approving any outreach."
        if city_unverified
        else "Approve the venue inquiry and partner outreach drafts, then hold a date before publishing the Luma page."
    )
    plan = {
        "id": uuid.uuid4().hex[:10],
        "edit_token": secrets.token_urlsafe(16),
        "created_at": utc_now(),
        "input": {"city": city, "theme": theme, "companies": companies, "attendees": attendees},
        "summary": {
            "concept": concept,
            "recommended_next_step": recommended_next_step,
            "best_venue": best_venue,
            "best_comparable": best_event,
            "confidence": "low" if city_unverified else "medium" if parsed_events or resources else "low",
        },
        "warnings": warnings,
        "events": select_comparable_events(parsed_events, companies, city=city),
        "partner_format_history": select_partner_format_history(parsed_events, companies, city),
        "luma_rungs": luma.get("rungs", []),
        "venues": venues,
        "partners": partners,
        "resources": resources,
        "approvals": approvals,
        "audit": [],
        "runbook": build_runbook(theme, city, attendees),
        "failure_playbook": failure_playbook(source_health, errors),
        "source_health": source_health,
        "agent_trace": trace,
        "demo_pitch": {
            "impact": "Turns weeks of scattered event research into an evidence-backed operating plan for a clear user: community and startup event organizers.",
            "agentic": "Plans, calls Luma/web connectors, ranks venues and partners, drafts outreach, decides when human approval is required, and degrades safely when sources fail.",
            "innovation": "Uses the local event graph as institutional memory: what worked before becomes the starting point for the next event.",
        },
        "duration_ms": int((time.time() - started) * 1000),
    }
    store_plan(plan)
    return plan


async def home(request):
    return FileResponse(STATIC_DIR / "index.html")


async def plan_page(request):
    return FileResponse(STATIC_DIR / "index.html")


async def api_plan(request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Request body must be a JSON object"}, status_code=400)
    if not allow_plan_request(request):
        return rate_limit_response()
    try:
        plan = await run_in_threadpool(create_plan, payload)
        return JSONResponse(plan)
    except Exception as exc:
        return JSONResponse(
            {
                "error": "The agent hit an unexpected failure before it could produce a plan.",
                "detail": exc.__class__.__name__,
                "failure_handling": "No outreach was sent and no booking action was taken. Retry, or narrow the city/theme inputs.",
            },
            status_code=500,
        )


async def api_get_plan(request):
    plan_id = request.path_params["plan_id"]
    plan = await run_in_threadpool(load_plan, plan_id)
    if not plan:
        return JSONResponse({"error": "Plan not found"}, status_code=404)
    return JSONResponse(
        {key: value for key, value in plan.items() if key not in {"edit_token", "edit_token_hash"}}
    )


def _apply_decision(
    plan_id: str,
    item_id: str,
    decision: str,
    edit_token: str | None,
    body: Any,
) -> JSONResponse:
    if decision not in {"approved", "rejected", "edited"}:
        return JSONResponse({"error": "Decision must be approved, rejected or edited"}, status_code=400)
    with PLAN_LOCK:
        plan = load_plan(plan_id)
        if not plan:
            return JSONResponse({"error": "Plan not found"}, status_code=404)
        if not edit_token:
            return JSONResponse({"error": "Open this plan from the organizer's device to approve changes"}, status_code=401)
        stored_hash = plan.get("edit_token_hash")
        if stored_hash:
            provided_hash = hashlib.sha256(str(edit_token).encode()).hexdigest()
            token_matches = secrets.compare_digest(str(stored_hash), provided_hash)
        else:
            legacy_token = plan.get("edit_token")
            token_matches = bool(legacy_token) and secrets.compare_digest(str(edit_token), str(legacy_token))
        if not token_matches:
            return JSONResponse({"error": "This plan's edit token is not valid"}, status_code=403)
        found = None
        for item in plan.get("approvals", []):
            if item.get("id") == item_id:
                found = item
                break
        if not found:
            return JSONResponse({"error": "Approval item not found"}, status_code=404)
        if isinstance(body, str) and len(body) > 8000:
            return JSONResponse({"error": "Draft body must be 8,000 characters or fewer."}, status_code=413)
        body_changed = isinstance(body, str) and body != found.get("body", "")
        if decision in {"approved", "edited"} and isinstance(body, str):
            found["body"] = body.strip()
        if decision == "approved":
            found["status"] = "approved — ready to send"
            found["decision"] = "approved"
        else:
            found["status"] = decision
            found["decision"] = decision
        found["decided_at"] = utc_now()
        audit_entry = {
            "at": found["decided_at"],
            "action": decision,
            "item_id": item_id,
            "title": found.get("title", ""),
            "note": (
                "Approved edited draft for a human to send; no outreach was sent."
                if decision == "approved" and body_changed
                else "Approved for a human to send; no outreach was sent."
                if decision == "approved"
                else "Draft edit saved; no outreach was sent."
                if decision == "edited"
                else "Draft rejected; no outreach was sent."
            ),
        }
        if decision in {"approved", "edited"}:
            audit_entry["body"] = found.get("body", "")
        plan.setdefault("audit", []).append(audit_entry)
        store_plan(plan)
        return JSONResponse({"ok": True, "approval": found, "plan_id": plan_id})


async def api_decision(request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    return await run_in_threadpool(
        _apply_decision,
        payload.get("plan_id"),
        payload.get("item_id"),
        payload.get("decision"),
        payload.get("edit_token") or request.headers.get("X-Edit-Token"),
        payload.get("body"),
    )


def parse_message_brief(text: str) -> dict[str, Any]:
    text = compact(text, 1200)
    parts = [compact(part, 140) for part in re.split(r"\s*(?:/|\||\n)\s*", text) if part.strip()]
    if len(parts) >= 3:
        return {"city": parts[0], "theme": parts[1], "companies": parts[2]}
    if len(parts) == 2:
        return {"city": parts[0], "theme": parts[1], "companies": ""}

    def clean_theme(value: str) -> str:
        value = re.sub(r"[.!?]+$", "", value.strip())
        value = re.sub(
            r"^(?:please\s+)?(?:i\s+(?:want|would like)\s+to\s+)?(?:help\s+me\s+)?(?:host|organize|plan|run|create)\s+",
            "",
            value,
            flags=re.IGNORECASE,
        ).strip()
        return compact(re.sub(r"^(?:an|a)\s+", "", value, flags=re.IGNORECASE).strip(), 140)

    def finish(city: str, theme_text: str, companies: str = "") -> dict[str, Any]:
        city = compact(re.sub(r"[.!?]+$", "", city.strip()), 80)
        companies = compact(re.sub(r"[.!?]+$", "", companies.strip()), 180)
        theme_text = clean_theme(theme_text)
        if city and theme_text:
            return {"city": city, "theme": theme_text, "companies": companies}
        return {"city": city or "Vancouver", "theme": text or "AI agents hackathon", "companies": companies}

    activity_terms = {
        "demo",
        "demos",
        "food",
        "pizza",
        "workshop",
        "workshops",
        "talk",
        "talks",
        "networking",
        "panel",
        "panels",
        "mentor",
        "mentors",
    }
    article_terms = {"a", "an", "the"}
    known_org_tokens = {"anthropic", "aws", "cognition", "devin", "google", "meta", "microsoft", "nvidia", "openai", "vercel"}
    known_org_names = {"center for ai safety", "women in ai"}

    def words(value: str) -> list[str]:
        return re.findall(r"\b[^\W_]+\b", value.casefold(), re.UNICODE)

    def contains_activity(value: str) -> bool:
        return bool(set(words(value)) & activity_terms) or bool(re.search(r"\bq\s*&\s*a\b", value, re.IGNORECASE))

    def parse_company_clause(value: str) -> str:
        clause = value.strip(" \t\r\n,;:.!?")
        if not clause or contains_activity(clause):
            return ""
        normalized_name = " ".join(words(clause))
        if normalized_name in known_org_names:
            return clause
        if re.search(r"[,;]|\s+(?:and|&)\s+", clause, re.IGNORECASE):
            items = [
                item.strip()
                for item in re.split(r"\s*(?:[,;]|\s+(?:and|&)\s+)\s*", clause, flags=re.IGNORECASE)
                if item.strip()
            ]
            if items and all(
                0 < len(words(item)) <= 3
                and not (set(words(item)) & (article_terms | activity_terms | {"on", "for"}))
                for item in items
            ):
                return ", ".join(items)
            return ""
        tokens = set(words(clause))
        first_letter = next((character for character in clause if character.isalpha()), "")
        if tokens & article_terms:
            return ""
        return clause if tokens & known_org_tokens or first_letter.isupper() else ""

    city_names = {
        *CITY_SUGGESTIONS,
        *CURATED_VENUES.keys(),
        "paris",
        *(alias.replace("-", " ").replace("_", " ") for family in CITY_MATCH_FAMILIES for alias in family),
        *(alias.replace("-", " ").replace("_", " ") for alias in LUMA_CITY_ALIASES),
    }
    city_patterns = []
    for city_name in sorted(city_names, key=lambda name: (-len(name), name)):
        city_words = re.sub(r"[-_]+", " ", city_name.casefold()).split()
        if city_words:
            city_patterns.append(r"\s+".join(re.escape(word) for word in city_words))

    def remove_spans(value: str, spans: list[tuple[int, int]]) -> str:
        for start, end in sorted(spans, reverse=True):
            value = value[:start] + value[end:]
        return value

    location_markers = list(re.finditer(r"\s+in\s+", text, re.IGNORECASE))
    selected_location = None
    for location_match in location_markers:
        suffix = text[location_match.end() :]
        for city_pattern in city_patterns:
            city_match = re.match(
                rf"(?P<city>{city_pattern})(?=$|[,\.;!?]|\s+(?:with|for|about|on)\b)",
                suffix,
                re.IGNORECASE,
            )
            if city_match:
                selected_location = (
                    location_match.start(),
                    location_match.end() + city_match.end("city"),
                    city_match.group("city"),
                )
                break

    known_city_location = selected_location is not None
    if selected_location is None and location_markers:
        location_match = location_markers[-1]
        suffix = text[location_match.end() :]
        city_name = re.split(r"\s+(?:about|for|on|with)\b|[,;.!?]", suffix, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        if city_name and len(city_name) <= 80:
            selected_location = (
                location_match.start(),
                location_match.end() + len(city_name),
                city_name,
            )

    companies = ""
    company_span = None
    with_matches = list(re.finditer(r"\s+with\s+", text, re.IGNORECASE))
    for with_match in with_matches:
        clause_end = selected_location[0] if selected_location and with_match.start() < selected_location[0] else len(text)
        if clause_end < with_match.end():
            continue
        candidate = text[with_match.end() : clause_end]
        left_trimmed = candidate.lstrip()
        candidate = left_trimmed.strip(" \t\r\n,;:.!?")
        exact_org = " ".join(words(candidate)) in known_org_names
        boundary = None if exact_org else re.search(r"\s+(?:about|on|for)\s+", candidate, re.IGNORECASE)
        company_candidate = candidate[: boundary.start()].rstrip() if boundary else candidate
        normalized_companies = parse_company_clause(company_candidate)
        if normalized_companies:
            companies = normalized_companies
            company_end = with_match.end() + len(candidate) - len(candidate.lstrip())
            company_end += len(company_candidate)
            company_span = (with_match.start(), company_end)
            break

    if selected_location:
        city_start, city_end, city = selected_location
        spans = [(city_start, city_end)]
        if company_span:
            spans.append(company_span)
        theme_text = remove_spans(text, spans)
        suffix_end = company_span[0] if company_span and company_span[0] > city_end else len(text)
        after_city = text[city_end:suffix_end].strip()
        theme_connector = re.match(r"(?:for|about|on)\s+(?P<theme>.+?)\s*[.!?]*$", after_city, re.IGNORECASE)
        if known_city_location and theme_connector:
            theme_text = theme_connector.group("theme")
        return finish(city, theme_text, companies)

    core = remove_spans(text, [company_span] if company_span else [])
    comma_parts = [part.strip() for part in core.split(",")]
    prefix_text = comma_parts[0] if len(comma_parts) > 1 and not company_span else core
    city_prefix_candidates = {
        *CITY_SUGGESTIONS,
        "seattle",
        *(alias.replace("-", " ") for alias in LUMA_CITY_ALIASES),
        *(alias.replace("-", " ") for family in CITY_MATCH_FAMILIES for alias in family),
    }
    for city_name in sorted(city_prefix_candidates, key=lambda name: (-len(name), name)):
        normalized_city = re.sub(r"[-_]+", " ", city_name)
        city_pattern = r"\s+".join(re.escape(word) for word in normalized_city.split())
        match = re.match(rf"^\s*(?P<city>{city_pattern})(?=$|[\s,.;!?])", prefix_text, re.IGNORECASE)
        if not match:
            continue
        theme_text = prefix_text[match.end("city") :].strip(" ,;:-")
        if not companies and len(comma_parts) > 1:
            comma_companies = ", ".join(comma_parts[1:])
            companies = parse_company_clause(comma_companies)
        if theme_text:
            return finish(match.group("city"), theme_text, companies)
        if companies:
            return finish(match.group("city"), core[match.end("city") :], companies)
    if companies:
        return finish("Vancouver", core, companies)
    return {"city": "Vancouver", "theme": text or "AI agents hackathon", "companies": ""}


_KEIKI_TURN_KEYS: dict[str, str] | None = None
_KEIKI_TURN_KEYS_LOADED_AT = 0.0


def keiki_turn_public_keys() -> dict[str, str] | None:
    global _KEIKI_TURN_KEYS, _KEIKI_TURN_KEYS_LOADED_AT
    if _KEIKI_TURN_KEYS and time.time() - _KEIKI_TURN_KEYS_LOADED_AT < 3600:
        return _KEIKI_TURN_KEYS
    try:
        response = requests.get("https://onkeiki.com/.well-known/keiki-turn-keys.json", timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            return None
        keys = response.json().get("keys", [])
        _KEIKI_TURN_KEYS = {
            key["kid"]: key["x"]
            for key in keys
            if key.get("kty") == "OKP" and key.get("crv") == "Ed25519" and key.get("kid") and key.get("x")
        }
        _KEIKI_TURN_KEYS_LOADED_AT = time.time()
        return _KEIKI_TURN_KEYS
    except Exception:
        return None


def verify_keiki_signature(raw_body: bytes, signature_header: str | None, turn_token: str | None) -> bool | None:
    if not signature_header or not turn_token:
        return False
    fields = {}
    for field in signature_header.split(","):
        key, separator, value = field.partition("=")
        if separator:
            fields[key.strip()] = value.strip()
    timestamp = fields.get("t")
    key_id = fields.get("kid")
    signature = fields.get("v1")
    try:
        if not timestamp or abs(time.time() - int(timestamp)) > 300 or not key_id or not signature:
            return False
        keys = keiki_turn_public_keys()
        if keys is None:
            return None
        encoded_key = keys.get(key_id)
        if not encoded_key:
            return False
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.urlsafe_b64decode(encoded_key + "=" * (-len(encoded_key) % 4))
        )
        signature_bytes = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        signed_body = f"{timestamp}.{turn_token}.".encode() + raw_body
        public_key.verify(signature_bytes, signed_body)
        return True
    except (ValueError, InvalidSignature):
        return False


def keiki_turn_complete_url(turn_url: str) -> str | None:
    parsed = urlparse(turn_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not (host == "onkeiki.com" or host.endswith(".onkeiki.com"))
        or parsed.port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/api/v1/turns/")
    ):
        return None
    return turn_url.rstrip("/") + "/complete"


def keiki_message_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    texts = []
    for message in messages:
        if not isinstance(message, dict) or message.get("silent"):
            continue
        value = message.get("text") or message.get("content") or ""
        if isinstance(value, list):
            value = " ".join(
                item.get("text", "") for item in value if isinstance(item, dict) and item.get("type") == "text"
            )
        if not isinstance(value, str):
            continue
        value = re.sub(r"^\s*\[Message;\s*message_id=[^\]]+\]\s*", "", value).strip()
        if value:
            texts.append(value)
    return compact("\n".join(texts), 1200)


def complete_keiki_turn(turn_url: str, turn_token: str, status: str, error: str | None = None) -> bool:
    payload: dict[str, str] = {"status": status}
    if error:
        payload["error"] = error
    try:
        response = requests.post(
            turn_url,
            json=payload,
            headers={"Authorization": f"Bearer {turn_token}"},
            timeout=REQUEST_TIMEOUT,
        )
        return 200 <= response.status_code < 300
    except Exception:
        return False


async def handle_keiki_turn(request, payload: dict[str, Any], turn_token: str):
    keiki = payload.get("keiki") if isinstance(payload.get("keiki"), dict) else {}
    conversation_id = payload.get("conversationId")
    turn_id = payload.get("turnId") or request.headers.get("Keiki-Turn-Id")
    complete_url = keiki_turn_complete_url(keiki.get("turnUrl", "")) if isinstance(keiki.get("turnUrl"), str) else None
    text = keiki_message_text(payload.get("messages"))
    api_key = os.environ.get("KEIKI_API_KEY")
    if not isinstance(conversation_id, str) or not conversation_id or not turn_id or not complete_url or not text:
        return JSONResponse({"error": "Invalid Keiki turn payload"}, status_code=400)
    if not api_key:
        return JSONResponse({"error": "Keiki messaging is not configured"}, status_code=503)

    try:
        plan = await run_in_threadpool(create_plan, parse_message_brief(text))
        plan_url = str(request.url_for("plan_page", plan_id=plan["id"]))
        edit_url = f"{plan_url}?t={quote_plus(plan['edit_token'])}"
        reply = f"Plan ready for {plan['input']['city']}: {plan['input']['theme']}. Review it here: {edit_url}"
        send_response = await run_in_threadpool(
            requests.post,
            "https://onkeiki.com/api/v1/developer/messaging/messages",
            json={"target": {"conversationId": conversation_id}, "text": reply},
            headers={
                "Authorization": f"Bearer {api_key}",
                "Idempotency-Key": f"event-organizer-{str(turn_id)[:160]}",
            },
            timeout=REQUEST_TIMEOUT,
        )
        if not 200 <= send_response.status_code < 300:
            await run_in_threadpool(
                complete_keiki_turn, complete_url, turn_token, "failed", "Keiki message delivery failed"
            )
            return JSONResponse({"error": "Keiki message delivery failed"}, status_code=502)
        if not await run_in_threadpool(complete_keiki_turn, complete_url, turn_token, "completed"):
            return JSONResponse({"error": "Keiki turn completion failed"}, status_code=502)
        return JSONResponse({"ok": True, "plan_id": plan["id"], "plan_url": plan_url})
    except Exception:
        await run_in_threadpool(
            complete_keiki_turn, complete_url, turn_token, "failed", "Event plan generation failed"
        )
        return JSONResponse({"error": "Event plan generation failed"}, status_code=500)


async def api_message(request):
    try:
        raw_body = await request.body()
        payload = json.loads(raw_body)
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if payload.get("type") == "keiki.turn":
        turn_token = request.headers.get("Keiki-Turn-Token")
        verified = await run_in_threadpool(
            verify_keiki_signature,
            raw_body,
            request.headers.get("Keiki-Signature-Ed25519"),
            turn_token,
        )
        if verified is None:
            return JSONResponse({"error": "Keiki signature verification unavailable"}, status_code=503)
        if not verified:
            return JSONResponse({"error": "Invalid Keiki signature"}, status_code=401)
        return await handle_keiki_turn(request, payload, turn_token)
    text = payload.get("text", "")
    if not isinstance(text, str) or not text.strip():
        return JSONResponse({"error": "text is required"}, status_code=400)
    if not allow_plan_request(request):
        return rate_limit_response()
    plan = await run_in_threadpool(create_plan, parse_message_brief(text))
    plan_url = str(request.url_for("plan_page", plan_id=plan["id"]))
    edit_url = f"{plan_url}?t={quote_plus(plan['edit_token'])}"
    return JSONResponse(
        {
            "reply": f"Plan ready for {plan['input']['city']}: {plan['input']['theme']}. Review it here: {edit_url}",
            "plan_id": plan["id"],
            "plan_url": plan_url,
            "edit_url": edit_url,
        }
    )


routes = [
    Route("/", home),
    Route("/plan/{plan_id}", plan_page, methods=["GET"], name="plan_page"),
    Route("/api/plan", api_plan, methods=["POST"]),
    Route("/api/plan/{plan_id}", api_get_plan, methods=["GET"], name="get_plan"),
    Route("/api/decision", api_decision, methods=["POST"]),
    Route("/api/message", api_message, methods=["POST"]),
    Mount("/static", app=StaticFiles(directory=STATIC_DIR), name="static"),
]

middleware = [Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])]
app = Starlette(debug=False, routes=routes, middleware=middleware)
