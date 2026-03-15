#!/usr/bin/env python3
"""Export the APS Global Physics Summit 2026 schedule from APS backend JSON."""

from __future__ import annotations

import argparse
import csv
import json
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


BASE_DATA_URL = "https://makoshark-data.aps.org"
PUBLIC_MEETING_BASE_URL = "https://summit.aps.org/smt/2026"
DEFAULT_MEETING_ID = 441
DEFAULT_WORKERS = 16
USER_AGENT = "aps-schedule-export/1.0"


class _HTMLTextExtractor(HTMLParser):
    """Convert simple HTML fragments into readable text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "hr"}:
            self.parts.append("\n")
        elif tag in {"p", "div", "section", "article", "li"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "section", "article", "li"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

    def get_text(self) -> str:
        text = "".join(self.parts)
        lines = [line.strip() for line in text.splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(value: str | None) -> str | None:
    if value is None:
        return None
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.get_text() or unescape(value).strip() or None


def utc_iso_to_local(iso_value: str | None, timezone_name: str) -> dict[str, str | None]:
    if not iso_value:
        return {"utc": None, "local": None, "date": None}
    dt_utc = datetime.fromisoformat(iso_value.replace("Z", "+00:00")).astimezone(UTC)
    dt_local = dt_utc.astimezone(ZoneInfo(timezone_name))
    return {
        "utc": dt_utc.isoformat().replace("+00:00", "Z"),
        "local": dt_local.isoformat(),
        "date": dt_local.date().isoformat(),
    }


def sanitize_text(value: str | None) -> str:
    return "" if value is None else value.replace("\r\n", "\n").replace("\r", "\n").strip()


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Failure:
    entity_type: str
    entity_id: int | str
    error: str


class APSClient:
    def __init__(self, base_url: str, meeting_id: int, cache_dir: Path, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.meeting_id = meeting_id
        self.cache_dir = cache_dir
        self.timeout = timeout
        self._lock = threading.Lock()
        self._verified_ssl_context = self._build_verified_ssl_context()
        self._insecure_ssl_context = ssl._create_unverified_context()

    def _url_for_path(self, path: str) -> str:
        return f"{self.base_url}/{self.meeting_id}/{path.lstrip('/')}"

    def _cache_path(self, path: str) -> Path:
        return self.cache_dir / path

    def _build_verified_ssl_context(self) -> ssl.SSLContext:
        try:
            import certifi  # type: ignore

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()

    def _load_url_json(self, url: str, *, insecure: bool = False) -> Any:
        request = Request(url, headers={"User-Agent": USER_AGENT})
        context = self._insecure_ssl_context if insecure else self._verified_ssl_context
        with urlopen(request, timeout=self.timeout, context=context) as response:
            return json.load(response)

    def fetch_json_path(self, path: str, use_cache: bool = True, retries: int = 3) -> Any:
        cache_path = self._cache_path(path)
        if use_cache and cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        url = self._url_for_path(path)
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                data = self._load_url_json(url)
                with self._lock:
                    cache_path.write_text(
                        json.dumps(data, ensure_ascii=False),
                        encoding="utf-8",
                    )
                return data
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if self._is_ssl_verification_error(exc):
                    print(
                        f"Warning: SSL verification failed for {url}; retrying without certificate verification.",
                        file=sys.stderr,
                    )
                    data = self._load_url_json(url, insecure=True)
                    with self._lock:
                        cache_path.write_text(
                            json.dumps(data, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    return data
                if attempt == retries:
                    break
                time.sleep(min(2**attempt, 5))
        raise RuntimeError(f"Failed to fetch {url}: {last_error}") from last_error

    @staticmethod
    def _is_ssl_verification_error(exc: Exception) -> bool:
        if isinstance(exc, URLError):
            return isinstance(exc.reason, ssl.SSLCertVerificationError)
        return isinstance(exc, ssl.SSLCertVerificationError)

    def fetch_entity(self, entity_type: str, entity_id: int | str, use_cache: bool = True) -> Any:
        return self.fetch_json_path(f"{entity_type}/{entity_id}.json", use_cache=use_cache)


def fetch_many_entities(
    client: APSClient,
    entity_type: str,
    ids: Iterable[int | str],
    workers: int,
    failures: list[Failure],
    *,
    use_cache: bool = True,
) -> dict[int | str, Any]:
    ids_list = sorted(set(ids), key=lambda item: str(item))
    if not ids_list:
        return {}

    print(f"Fetching {len(ids_list)} {entity_type} records...", file=sys.stderr)
    results: dict[int | str, Any] = {}
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_id = {
            executor.submit(client.fetch_entity, entity_type, entity_id, use_cache): entity_id
            for entity_id in ids_list
        }
        for future in as_completed(future_to_id):
            entity_id = future_to_id[future]
            try:
                results[entity_id] = future.result()
            except Exception as exc:  # pragma: no cover - best effort collection
                failures.append(Failure(entity_type=entity_type, entity_id=entity_id, error=str(exc)))
            completed += 1
            if completed == len(ids_list) or completed % 100 == 0:
                print(
                    f"  {entity_type}: {completed}/{len(ids_list)}",
                    file=sys.stderr,
                )
    return results


def build_person_summary(individual: dict[str, Any] | None, organizations: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    if not individual:
        return None
    affiliation_ids = individual.get("affiliation_ids") or []
    affiliations = [
        organizations[aff_id]["name"]
        for aff_id in affiliation_ids
        if aff_id in organizations and organizations[aff_id].get("name")
    ]
    first_name = individual.get("first_name")
    last_name = individual.get("last_name")
    full_name = " ".join(part for part in [first_name, last_name] if part).strip() or None
    return {
        "id": individual.get("id"),
        "first_name": first_name,
        "last_name": last_name,
        "full_name": full_name,
        "external_id": individual.get("external_id"),
        "affiliation_ids": affiliation_ids,
        "affiliations": affiliations,
    }


def build_location_summary(location: dict[str, Any] | None) -> dict[str, Any] | None:
    if not location:
        return None
    building = location.get("building")
    room = location.get("room")
    label = ", ".join(part for part in [building, room] if part) or None
    return {
        "id": location.get("id"),
        "type": location.get("type"),
        "building": building,
        "room": room,
        "label": label,
    }


def build_schedule_export(
    meeting: dict[str, Any],
    events: dict[int, dict[str, Any]],
    presentations: dict[int, dict[str, Any]],
    individuals: dict[int, dict[str, Any]],
    organizations: dict[int, dict[str, Any]],
    locations: dict[int, dict[str, Any]],
    timezone_name: str,
) -> dict[str, Any]:
    export_events: list[dict[str, Any]] = []

    def event_sort_key(item: dict[str, Any]) -> tuple[str, str]:
        periods = item.get("periods") or []
        first_start = periods[0].get("start") if periods else ""
        return first_start or "", item.get("code") or ""

    for event in sorted(events.values(), key=event_sort_key):
        event_locations = [
            build_location_summary(locations.get(location_id))
            for location_id in event.get("location_ids") or []
            if locations.get(location_id)
        ]
        periods = []
        for period in event.get("periods") or []:
            start_data = utc_iso_to_local(period.get("start"), timezone_name)
            end_data = utc_iso_to_local(period.get("end"), timezone_name)
            periods.append(
                {
                    "start_utc": start_data["utc"],
                    "end_utc": end_data["utc"],
                    "start_local": start_data["local"],
                    "end_local": end_data["local"],
                    "date_local": start_data["date"],
                }
            )

        event_presentations: list[dict[str, Any]] = []
        for presentation_id in event.get("presentation_ids") or []:
            presentation = presentations.get(presentation_id)
            if not presentation:
                continue
            start_data = utc_iso_to_local(presentation.get("start"), timezone_name)
            end_data = utc_iso_to_local(presentation.get("end"), timezone_name)
            author_summaries = [
                build_person_summary(individuals.get(author_id), organizations)
                for author_id in presentation.get("author_ids") or []
                if individuals.get(author_id)
            ]
            presenter_summaries = [
                build_person_summary(individuals.get(presenter_id), organizations)
                for presenter_id in presentation.get("presenter_ids") or []
                if individuals.get(presenter_id)
            ]
            event_presentations.append(
                {
                    "id": presentation.get("id"),
                    "external_id": presentation.get("external_id"),
                    "sort_order": presentation.get("sort_order"),
                    "title": presentation.get("title"),
                    "type": presentation.get("type"),
                    "is_invited": presentation.get("is_invited"),
                    "is_withdrawn": presentation.get("is_withdrawn"),
                    "start_utc": start_data["utc"],
                    "end_utc": end_data["utc"],
                    "start_local": start_data["local"],
                    "end_local": end_data["local"],
                    "date_local": start_data["date"],
                    "abstract_html": presentation.get("abstract"),
                    "abstract_text": html_to_text(presentation.get("abstract")),
                    "funding_acknowledgement": presentation.get("funding_acknowledgement"),
                    "publication_reference": presentation.get("publication_reference"),
                    "topics": presentation.get("topics") or [],
                    "author_ids": presentation.get("author_ids") or [],
                    "presenter_ids": presentation.get("presenter_ids") or [],
                    "authors": [summary for summary in author_summaries if summary],
                    "presenters": [summary for summary in presenter_summaries if summary],
                    "presentation_location": presentation.get("presentation_location"),
                }
            )

        presiders = []
        for presider in event.get("presiders") or []:
            summary = build_person_summary(individuals.get(presider.get("individual_id")), organizations)
            presiders.append(
                {
                    "role": presider.get("type"),
                    "individual_id": presider.get("individual_id"),
                    "person": summary,
                }
            )

        first_period = periods[0] if periods else {}
        export_events.append(
            {
                "id": event.get("id"),
                "type": event.get("type"),
                "code": event.get("code"),
                "external_id": event.get("external_id"),
                "title": event.get("title"),
                "description_html": event.get("description"),
                "description_text": html_to_text(event.get("description")),
                "event_url": f"{PUBLIC_MEETING_BASE_URL}/events/{quote(event.get('code', ''))}",
                "legacy_event_url": f"https://summit.aps.org/events/{quote(event.get('code', ''))}/",
                "date_local": first_period.get("date_local"),
                "start_local": first_period.get("start_local"),
                "end_local": first_period.get("end_local"),
                "start_utc": first_period.get("start_utc"),
                "end_utc": first_period.get("end_utc"),
                "timezone": timezone_name,
                "periods": periods,
                "presiders": presiders,
                "topics": event.get("topics") or [],
                "tags": event.get("tags") or {},
                "sponsor_units": event.get("sponsor_units") or [],
                "presentation_ids": event.get("presentation_ids") or [],
                "location_ids": event.get("location_ids") or [],
                "locations": event_locations,
                "presentations": event_presentations,
            }
        )

    return {
        "generated_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "meeting": {
            "id": meeting.get("id"),
            "code": meeting.get("code"),
            "title": meeting.get("title"),
            "label": meeting.get("label"),
            "year": meeting.get("year"),
            "meeting_open": meeting.get("meeting_open"),
            "meeting_close": meeting.get("meeting_close"),
            "timezone": timezone_name,
            "path": meeting.get("path"),
            "url": meeting.get("url"),
            "event_count": len(export_events),
            "presentation_count": sum(len(event["presentations"]) for event in export_events),
        },
        "events": export_events,
    }


def write_events_csv(path: Path, export_data: dict[str, Any]) -> None:
    fieldnames = [
        "event_id",
        "event_code",
        "event_type",
        "title",
        "date_local",
        "start_local",
        "end_local",
        "timezone",
        "locations",
        "presiders",
        "sponsor_units",
        "topics",
        "tags_json",
        "description_text",
        "event_url",
        "legacy_event_url",
        "presentation_count",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for event in export_data["events"]:
            writer.writerow(
                {
                    "event_id": event["id"],
                    "event_code": event["code"],
                    "event_type": event["type"],
                    "title": sanitize_text(event["title"]),
                    "date_local": event["date_local"],
                    "start_local": event["start_local"],
                    "end_local": event["end_local"],
                    "timezone": event["timezone"],
                    "locations": "; ".join(
                        location["label"] for location in event["locations"] if location and location.get("label")
                    ),
                    "presiders": "; ".join(
                        presider["person"]["full_name"]
                        for presider in event["presiders"]
                        if presider.get("person") and presider["person"].get("full_name")
                    ),
                    "sponsor_units": "; ".join(event["sponsor_units"]),
                    "topics": "; ".join(event["topics"]),
                    "tags_json": json_dumps(event["tags"]),
                    "description_text": sanitize_text(event["description_text"]),
                    "event_url": event["event_url"],
                    "legacy_event_url": event["legacy_event_url"],
                    "presentation_count": len(event["presentations"]),
                }
            )


def write_presentations_csv(path: Path, export_data: dict[str, Any]) -> None:
    fieldnames = [
        "event_id",
        "event_code",
        "event_title",
        "presentation_id",
        "presentation_external_id",
        "sort_order",
        "presentation_title",
        "presentation_type",
        "is_invited",
        "is_withdrawn",
        "date_local",
        "start_local",
        "end_local",
        "presenters",
        "authors",
        "affiliations",
        "topics",
        "abstract_text",
        "event_url",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for event in export_data["events"]:
            for presentation in event["presentations"]:
                authors = [author["full_name"] for author in presentation["authors"] if author.get("full_name")]
                presenters = [
                    presenter["full_name"] for presenter in presentation["presenters"] if presenter.get("full_name")
                ]
                affiliations = sorted(
                    {
                        affiliation
                        for person in presentation["authors"]
                        for affiliation in person.get("affiliations", [])
                    }
                )
                writer.writerow(
                    {
                        "event_id": event["id"],
                        "event_code": event["code"],
                        "event_title": sanitize_text(event["title"]),
                        "presentation_id": presentation["id"],
                        "presentation_external_id": presentation["external_id"],
                        "sort_order": presentation["sort_order"],
                        "presentation_title": sanitize_text(presentation["title"]),
                        "presentation_type": presentation["type"],
                        "is_invited": presentation["is_invited"],
                        "is_withdrawn": presentation["is_withdrawn"],
                        "date_local": presentation["date_local"],
                        "start_local": presentation["start_local"],
                        "end_local": presentation["end_local"],
                        "presenters": "; ".join(presenters),
                        "authors": "; ".join(authors),
                        "affiliations": "; ".join(affiliations),
                        "topics": "; ".join(presentation["topics"]),
                        "abstract_text": sanitize_text(presentation["abstract_text"]),
                        "event_url": event["event_url"],
                    }
                )


def collect_unique_ids(records: Iterable[dict[str, Any]], key: str) -> set[int]:
    result: set[int] = set()
    for record in records:
        for value in record.get(key) or []:
            if isinstance(value, int):
                result.add(value)
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--meeting-id", type=int, default=DEFAULT_MEETING_ID)
    parser.add_argument("--base-url", default=BASE_DATA_URL)
    parser.add_argument("--out-dir", default=".")
    parser.add_argument("--cache-dir", default=".cache/aps_schedule")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--timezone", default=None, help="Override meeting timezone, e.g. America/Denver.")
    parser.add_argument("--refresh", action="store_true", help="Ignore local cache and refetch from APS.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(args.cache_dir).resolve() / str(args.meeting_id)
    cache_dir.mkdir(parents=True, exist_ok=True)

    client = APSClient(args.base_url, args.meeting_id, cache_dir=cache_dir)
    failures: list[Failure] = []

    print("Fetching meeting metadata...", file=sys.stderr)
    meeting = client.fetch_json_path("meeting.json", use_cache=not args.refresh)

    event_ids = meeting.get("event_ids") or []
    print(f"Meeting {meeting.get('code')} contains {len(event_ids)} event IDs.", file=sys.stderr)
    events = fetch_many_entities(
        client,
        "event",
        event_ids,
        args.workers,
        failures,
        use_cache=not args.refresh,
    )

    location_ids = collect_unique_ids(events.values(), "location_ids")
    presentation_ids = collect_unique_ids(events.values(), "presentation_ids")
    presider_ids = {
        presider["individual_id"]
        for event in events.values()
        for presider in event.get("presiders") or []
        if presider.get("individual_id") is not None
    }

    locations = fetch_many_entities(
        client,
        "location",
        location_ids,
        args.workers,
        failures,
        use_cache=not args.refresh,
    )
    presentations = fetch_many_entities(
        client,
        "presentation",
        presentation_ids,
        args.workers,
        failures,
        use_cache=not args.refresh,
    )

    author_ids = collect_unique_ids(presentations.values(), "author_ids")
    presenter_ids = collect_unique_ids(presentations.values(), "presenter_ids")
    individual_ids = presider_ids | author_ids | presenter_ids

    individuals = fetch_many_entities(
        client,
        "individual",
        individual_ids,
        args.workers,
        failures,
        use_cache=not args.refresh,
    )

    organization_ids = collect_unique_ids(individuals.values(), "affiliation_ids")
    organizations = fetch_many_entities(
        client,
        "organization",
        organization_ids,
        args.workers,
        failures,
        use_cache=not args.refresh,
    )

    export_timezone = args.timezone or meeting.get("timezone") or "UTC"

    export_data = build_schedule_export(
        meeting=meeting,
        events=events,
        presentations=presentations,
        individuals=individuals,
        organizations=organizations,
        locations=locations,
        timezone_name=export_timezone,
    )

    summary = {
        "generated_at_utc": export_data["generated_at_utc"],
        "meeting_id": args.meeting_id,
        "meeting_code": export_data["meeting"]["code"],
        "meeting_title": export_data["meeting"]["title"],
        "timezone": export_timezone,
        "event_count": len(export_data["events"]),
        "presentation_count": sum(len(event["presentations"]) for event in export_data["events"]),
        "individual_count": len(individuals),
        "organization_count": len(organizations),
        "location_count": len(locations),
        "failure_count": len(failures),
        "failures": [failure.__dict__ for failure in failures],
    }

    json_path = out_dir / "aps_schedule_full.json"
    events_csv_path = out_dir / "aps_schedule_events.csv"
    presentations_csv_path = out_dir / "aps_schedule_presentations.csv"
    summary_path = out_dir / "aps_schedule_summary.json"

    json_path.write_text(
        json.dumps(export_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_events_csv(events_csv_path, export_data)
    write_presentations_csv(presentations_csv_path, export_data)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
