"""Read JSON state that may be missing or unreadable."""

import json
from pathlib import Path


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def read_dict(path):
    data = read_json(path)
    return data if isinstance(data, dict) else {}
