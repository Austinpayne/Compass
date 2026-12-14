#!/usr/bin/env python3
"""Import Overland's daily iCloud GeoJSON files and verify them through Compass."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def request(url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    headers = {"Content-Type": "application/json"} if body else {}
    with urlopen(Request(url, data=body, headers=headers), timeout=60) as response:
        return json.load(response)


def key(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def records_for_day(base, token, day):
    params = urlencode({
        "token": token,
        "tz": "UTC",
        "start": f"{day} 00:00:00",
        "end": f"{day + timedelta(days=1)} 00:00:00",
    })
    result = request(f"{base}/api/query?{params}")
    if not isinstance(result.get("locations"), list):
        raise ValueError(f"Query failed for {day}: {result}")
    return [record for record in result["locations"]
            if datetime.fromisoformat(record["properties"]["timestamp"].replace("Z", "+00:00"))
            .astimezone(timezone.utc).date() == day]


def import_file(path, base, write_token, read_token, batch_size):
    day = date.fromisoformat(path.stem)
    document = json.loads(path.read_text())
    if document.get("type") != "FeatureCollection" or not isinstance(document.get("features"), list):
        raise ValueError(f"{path}: expected a GeoJSON FeatureCollection")

    expected, seen = [], set()
    skipped = Counter()
    for record in document["features"]:
        props = record["properties"]
        timestamp = datetime.fromisoformat(props["timestamp"].replace("Z", "+00:00"))
        if timestamp.astimezone(timezone.utc).date() != day:
            raise ValueError(f"{path}: record outside its UTC day")
        if record["geometry"]["coordinates"][:2] == [0, 0]:
            skipped["0,0"] += 1
            continue
        # Compass's cache uses whole seconds and a separate key for trip records.
        dedupe_key = (int(timestamp.timestamp()), props.get("type") == "trip")
        if dedupe_key in seen:
            skipped["same second"] += 1
            continue
        seen.add(dedupe_key)
        expected.append(record)

    existing = Counter(map(key, records_for_day(base, read_token, day)))
    missing = Counter(map(key, expected)) - existing
    to_send = []
    for record in expected:
        record_key = key(record)
        if missing[record_key]:
            to_send.append(record)
            missing[record_key] -= 1

    for offset in range(0, len(to_send), batch_size):
        batch = to_send[offset:offset + batch_size]
        result = request(f"{base}/api/input", {"token": write_token, "locations": batch})
        if result.get("result") != "ok":
            raise ValueError(f"{path}: upload failed: {result}")

    actual = Counter(map(key, records_for_day(base, read_token, day)))
    absent = Counter(map(key, expected)) - actual
    if absent:
        raise ValueError(f"{path}: {sum(absent.values())} expected records missing after upload")
    print(f"{path}: {len(to_send)} uploaded, {len(expected)} verified"
          f", {sum(skipped.values())} excluded by Compass ({dict(skipped)})")
    return len(to_send), len(expected), skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="one daily .geojson file or the 2026 directory")
    parser.add_argument("--base", default="http://localhost:8080")
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()
    write_token = os.environ.get("COMPASS_WRITE_TOKEN")
    read_token = os.environ.get("COMPASS_READ_TOKEN")
    if not write_token or not read_token or args.batch_size < 1:
        parser.error("set COMPASS_WRITE_TOKEN and COMPASS_READ_TOKEN; batch size must be positive")
    files = [args.path] if args.path.is_file() else sorted(args.path.rglob("*.geojson"))
    if not files:
        parser.error("no GeoJSON files found")

    uploaded = verified = 0
    skipped = Counter()
    for path in files:
        sent, checked, excluded = import_file(path, args.base.rstrip("/"),
                                              write_token, read_token, args.batch_size)
        uploaded += sent
        verified += checked
        skipped.update(excluded)
    print(f"Done: {uploaded} uploaded, {verified} verified, {sum(skipped.values())} excluded")


if __name__ == "__main__":
    main()
