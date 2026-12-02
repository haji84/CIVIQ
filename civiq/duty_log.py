"""Validate one CIVIQ duty log entry."""

import json
import sys
from datetime import date, datetime, timedelta

JST_OFFSET = timedelta(hours=9)
ONE_MINUTE = timedelta(minutes=1)


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonblank string")
    return value


def _timestamp(value: object, field: str) -> datetime:
    timestamp = datetime.fromisoformat(_text(value, field))
    if timestamp.utcoffset() != JST_OFFSET or timestamp.second or timestamp.microsecond:
        raise ValueError(f"{field} must use +09:00 and whole minutes")
    return timestamp


def normalize_entry(data: object) -> dict:
    """Return validated fields and the duration in integer minutes."""
    if not isinstance(data, dict):
        raise ValueError("entry must be an object")
    duty_date = _text(data.get("duty_date"), "duty_date")
    if date.fromisoformat(duty_date).isoformat() != duty_date:
        raise ValueError("duty_date must use YYYY-MM-DD")
    start = _timestamp(data.get("starts_at"), "starts_at")
    end = _timestamp(data.get("ends_at"), "ends_at")
    if end <= start:
        raise ValueError("ends_at must be after starts_at")

    participants = data.get("participant_ids")
    if not isinstance(participants, list) or not participants:
        raise ValueError("participant_ids must be a nonempty list")
    participant_ids = [_text(value, "participant_ids") for value in participants]
    if len(participant_ids) != len(set(participant_ids)):
        raise ValueError("participant_ids must be unique")

    result = {
        "event_id": _text(data.get("event_id"), "event_id"),
        "duty_date": duty_date,
        "category": _text(data.get("category"), "category"),
        "starts_at": start.isoformat(timespec="minutes"),
        "ends_at": end.isoformat(timespec="minutes"),
        "participant_ids": participant_ids,
        "duration_minutes": (end - start) // ONE_MINUTE,
    }
    if "dispatch_type" in data:
        result["dispatch_type"] = _text(data["dispatch_type"], "dispatch_type")
    return result


def main() -> int:
    try:
        result = normalize_entry(json.load(sys.stdin))
    except ValueError:
        print("Invalid duty log entry.", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
