import json
from pathlib import Path
import requests

API_URL = "http://localhost:8000/events/ingest"

for file in Path("events").glob("*.jsonl"):

    events = []

    with open(file, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                events.append(json.loads(line))

    if not events:
        continue

    r = requests.post(API_URL, json=events)

    print(
        file.name,
        r.status_code,
        r.json()
    )