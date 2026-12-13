import json
import os
from typing import Any, Dict


DEFAULT_STATE: Dict[str, Any] = {
    "last_update_id": 0,
    "seen_ids": [],
    "content_hashes": [],
    "cooldowns": {},
    "covid_cache": {
        "last_modified": "",
        "etag": "",
        "last_date": "",
        "last_totals": {}
    },
    "queue": {}
}


def load_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default if default is not None else {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def load_state(path: str) -> Dict[str, Any]:
    raw = load_json(path, {})
    state = json.loads(json.dumps(DEFAULT_STATE))
    if isinstance(raw, dict):
        state.update(raw)
        if not isinstance(state.get("seen_ids"), list):
            state["seen_ids"] = []
        if not isinstance(state.get("content_hashes"), list):
            state["content_hashes"] = []
        if not isinstance(state.get("cooldowns"), dict):
            state["cooldowns"] = {}
        if not isinstance(state.get("covid_cache"), dict):
            state["covid_cache"] = dict(DEFAULT_STATE["covid_cache"])
        if not isinstance(state.get("queue"), dict):
            state["queue"] = {}
    return state


def trim_seen(state: Dict[str, Any], max_seen: int = 2000) -> None:
    seen = state.get("seen_ids", [])
    if len(seen) > max_seen:
        state["seen_ids"] = seen[-max_seen:]
    hashes = state.get("content_hashes", [])
    if len(hashes) > max_seen:
        state["content_hashes"] = hashes[-max_seen:]
