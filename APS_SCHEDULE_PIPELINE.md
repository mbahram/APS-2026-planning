# APS SMT 2026 Schedule Extraction Pipeline

This document explains exactly how the APS Global Physics Summit 2026 schedule was pulled into JSON/CSV so anyone can reproduce it from scratch.

## What was extracted

Run date:

- 2026-03-14

Current export counts:

- 1,306 events
- 12,227 presentations
- 32,114 individuals
- 3,470 organizations
- 118 locations
- 0 fetch failures

Primary outputs:

- `aps_schedule_full.json`
- `aps_schedule_events.csv`
- `aps_schedule_presentations.csv`
- `aps_schedule_summary.json`

Extractor:

- `pull_aps_schedule.py`

## High-level idea

The APS public schedule page is a frontend shell. The real schedule data is not hardcoded into the page HTML as a giant JSON blob. Instead, the page points to a backend data host and a search/index layer.

The reliable way to reproduce the pull is:

1. Inspect the schedule page shell.
2. Discover the backend data host and meeting ID.
3. Fetch `meeting.json` to get the full `event_ids` list.
4. Fetch each event JSON.
5. Fetch linked presentations, people, affiliations, and locations.
6. Normalize everything into one full JSON plus flat CSV exports.

## Where the data came from

Public schedule page:

- `https://summit.aps.org/schedule/`

Important values exposed in the schedule HTML shell:

- `meeting-data-host = https://makoshark-data.aps.org`
- `meeting-id = 441`
- hidden meeting config with the complete `event_ids` array

Relevant frontend JS discovered while tracing the site:

- `_astro/initializeSearch.hJCOXtUu.js`
- `_astro/index.tFFBDBqz.js`

Those scripts reveal that the site loads data from:

- `https://makoshark-data.aps.org/{meeting_id}/...`

For SMT 2026, the meeting ID is:

- `441`

## Backend URL patterns

These are the important backend files used by the extractor.

Meeting metadata:

```text
https://makoshark-data.aps.org/441/meeting.json
```

Per-entity JSON:

```text
https://makoshark-data.aps.org/441/event/{id}.json
https://makoshark-data.aps.org/441/presentation/{id}.json
https://makoshark-data.aps.org/441/individual/{id}.json
https://makoshark-data.aps.org/441/organization/{id}.json
https://makoshark-data.aps.org/441/location/{id}.json
```

Search/index metadata:

```text
https://makoshark-data.aps.org/441/_ndx/catalogs.json
```

`meeting.json` is the key starting point because it contains the full `event_ids` list for the meeting.

## Exact extraction pipeline

### 1. Fetch the meeting record

Start with:

```text
https://makoshark-data.aps.org/441/meeting.json
```

This provides:

- meeting code
- title
- open/close dates
- the full `event_ids` array

### 2. Fetch all events

For every ID in `meeting.event_ids`, fetch:

```text
https://makoshark-data.aps.org/441/event/{event_id}.json
```

Each event record contains fields such as:

- `id`
- `type`
- `code`
- `title`
- `description`
- `periods`
- `presiders`
- `topics`
- `tags`
- `sponsor_units`
- `presentation_ids`
- `location_ids`

### 3. Fetch all linked locations

Collect all unique `location_ids` from the event records, then fetch:

```text
https://makoshark-data.aps.org/441/location/{location_id}.json
```

Location records provide things like:

- `building`
- `room`

### 4. Fetch all linked presentations

Collect all unique `presentation_ids` from the event records, then fetch:

```text
https://makoshark-data.aps.org/441/presentation/{presentation_id}.json
```

Presentation records provide things like:

- `title`
- `abstract`
- `start`
- `end`
- `author_ids`
- `presenter_ids`
- `topics`
- `type`
- `is_invited`
- `is_withdrawn`

### 5. Fetch all linked individuals

Collect:

- `presider.individual_id` from events
- `author_ids` from presentations
- `presenter_ids` from presentations

Then fetch:

```text
https://makoshark-data.aps.org/441/individual/{individual_id}.json
```

Individual records provide things like:

- `first_name`
- `last_name`
- `affiliation_ids`

### 6. Fetch all linked organizations

Collect all unique `affiliation_ids` from the individual records, then fetch:

```text
https://makoshark-data.aps.org/441/organization/{organization_id}.json
```

Organization records provide the affiliation names.

### 7. Normalize and export

The script combines all of the above into:

- one nested event-centric JSON export
- one flat event CSV
- one flat presentation CSV
- one summary JSON

## Reproducible command

From this directory, run:

```bash
python3 pull_aps_schedule.py --out-dir . --timezone America/Denver
```

To ignore cache and force a fresh pull:

```bash
python3 pull_aps_schedule.py --out-dir . --timezone America/Denver --refresh
```

## What the script writes

### `aps_schedule_full.json`

Full nested export containing:

- meeting metadata
- all events
- each event's presentations
- resolved locations
- resolved presiders
- resolved authors/presenters
- resolved affiliations

### `aps_schedule_events.csv`

Flat event table with:

- event code
- title
- date/time
- locations
- presiders
- sponsor units
- topics
- description

### `aps_schedule_presentations.csv`

Flat talk table with:

- parent event code/title
- presentation title
- start/end
- presenters
- authors
- affiliations
- topics
- abstract text

### `aps_schedule_summary.json`

Run metadata and counts:

- generation timestamp
- meeting code/title
- timezone used
- counts for events/presentations/people/orgs/locations
- failure count

## Local cache

The extractor caches raw entity JSON under:

```text
.cache/aps_schedule/441/
```

This makes reruns much faster because already-fetched entities do not need to be downloaded again unless `--refresh` is used.

## Notes and caveats

### Time zone

The backend `meeting.json` did not expose the meeting timezone in the pulled record, so the exporter is run with:

- `--timezone America/Denver`

This keeps local event and presentation times aligned with the meeting's schedule timezone.

### TLS/certificate issue

In this environment, Python's default certificate store did not fully trust the APS backend certificate chain. The extractor therefore:

1. tries normal TLS verification first
2. only falls back if the local CA bundle is broken

If you run this on a normal machine with an up-to-date certificate store, the fallback may never be used.

### Why this approach is better than scraping rendered HTML

This pipeline avoids brittle browser scraping because it pulls the source JSON entities directly from the APS backend. That means:

- fewer page-rendering issues
- more structured data
- easier linking between sessions, talks, people, and affiliations
- easier reproducibility

## Minimal pseudocode

```text
fetch meeting.json
event_ids = meeting.event_ids

events = fetch all event/{id}.json
location_ids = unique event.location_ids
presentation_ids = unique event.presentation_ids
presider_ids = unique event.presiders[].individual_id

locations = fetch all location/{id}.json
presentations = fetch all presentation/{id}.json

author_ids = unique presentation.author_ids
presenter_ids = unique presentation.presenter_ids
individual_ids = presider_ids + author_ids + presenter_ids

individuals = fetch all individual/{id}.json
organization_ids = unique individuals.affiliation_ids
organizations = fetch all organization/{id}.json

join everything
write JSON + CSV outputs
```

## Repo-ready sharing recommendation

If you publish this on GitHub, include at minimum:

- `pull_aps_schedule.py`
- `APS_SCHEDULE_PIPELINE.md`
- `aps_schedule_summary.json`

Optionally include the exported files:

- `aps_schedule_full.json`
- `aps_schedule_events.csv`
- `aps_schedule_presentations.csv`

If the data files are too large for your repo, keep just the script and this pipeline doc, and let others rerun the export locally.
