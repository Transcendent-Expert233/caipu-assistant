"""Local presentation only; persisted timestamps and ordering remain untouched."""
from datetime import datetime

def local_time(timestamp, zone=None):
    if not timestamp:
        return "—"
    text = str(timestamp)
    try:
        parsed = datetime.fromisoformat(text[:-1]+"+00:00" if text.endswith("Z") else text)
        if parsed.tzinfo is None:   # unknown historical convention
            return text
        return parsed.astimezone(zone).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return text
