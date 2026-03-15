# APS Global Physics Summit 2026 — Schedule Export

Reproducible extraction of the full APS Global Physics Summit 2026 schedule (Denver, CO, March 15–20) from the APS backend data service. No browser scraping — pulls structured JSON directly from the APS data API.

## Dataset

As of 2026-03-14:

| Entity | Count |
|---|---|
| Events (sessions) | 1,306 |
| Presentations (talks/posters) | 12,227 |
| Individuals (authors/presenters) | 32,114 |
| Organizations (affiliations) | 3,470 |
| Locations (rooms) | 118 |
| Fetch failures | 0 |

## Files

| File | Description |
|---|---|
| `pull_aps_schedule.py` | Extractor script (Python 3.11+, stdlib only) |
| `APS_SCHEDULE_PIPELINE.md` | Step-by-step extraction pipeline documentation |
| `aps_schedule_full.json` | Full nested export — all events, presentations, people, affiliations, rooms |
| `aps_schedule_events.csv` | Flat event/session table |
| `aps_schedule_presentations.csv` | Flat presentation/talk table |
| `aps_schedule_summary.json` | Run metadata and counts |

The data files are included so you can use the schedule without running the script. To refresh, rerun the extractor.

## Quick start

```bash
python3 pull_aps_schedule.py --out-dir . --timezone America/Denver
```

Force a fresh pull (ignore local cache):

```bash
python3 pull_aps_schedule.py --out-dir . --timezone America/Denver --refresh
```

**Requirements:** Python 3.11+ with no external dependencies. The script uses only the standard library. If your system has certificate issues, `pip install certifi` may help.

## How it works

The APS schedule page at `https://summit.aps.org/schedule/` is a frontend shell backed by a JSON data service at `https://makoshark-data.aps.org`. The extractor:

1. Fetches `meeting.json` to get the full list of event IDs
2. Fetches every event, presentation, individual, organization, and location as JSON
3. Resolves all cross-references (authors, affiliations, rooms)
4. Exports joined CSV and JSON outputs

All fetched entities are cached locally under `.cache/aps_schedule/441/` for fast reruns.

For the full technical pipeline (backend discovery, URL patterns, entity schemas, caveats), see [APS_SCHEDULE_PIPELINE.md](APS_SCHEDULE_PIPELINE.md).

## Data source

- Public schedule: `https://summit.aps.org/schedule/`
- Backend API: `https://makoshark-data.aps.org/441/`
- Meeting ID: 441 (SMT26)
