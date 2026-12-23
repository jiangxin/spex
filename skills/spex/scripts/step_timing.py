"""Accumulate execution intervals independently of task phase and display."""

from datetime import datetime


def _seconds(start, end):
    stamps = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (start, end)]
    if any(stamp.tzinfo is None for stamp in stamps):
        raise ValueError("step timestamps require a time zone")
    return max(0, int((stamps[1] - stamps[0]).total_seconds()))


def timing_of(task):
    """Ignore incomplete or corrupt records, including legacy tasks without timing."""
    data = task.get("timing")
    if not isinstance(data, dict):
        return None
    elapsed = data.get("elapsed_seconds")
    if type(elapsed) is not int or elapsed < 0 or type(data.get("estimated")) is not bool:
        return None
    start = data.get("running_since")
    if start is not None:
        last = data.get("last_active_at")
        if not isinstance(start, str) or not isinstance(last, str):
            return None
        try:
            _seconds(start, last)
        except (ValueError, OverflowError):
            return None
    elif "running_since" not in data:
        return None
    return data


def elapsed_seconds(data, now):
    start = data["running_since"]
    return data["elapsed_seconds"] + (_seconds(start, now) if start else 0)


def stop(task, now, *, interrupted=False):
    """Settle an open interval once, optionally clipping it to observed progress."""
    data = timing_of(task)
    if not data or not data["running_since"]:
        return False
    end = data["last_active_at"] if interrupted else now
    data.update(elapsed_seconds=elapsed_seconds(data, end), running_since=None,
                estimated=data["estimated"] or interrupted)
    data.pop("session_id", None)
    return True


def start(task, now, session_id):
    """Associate a running interval with the public lock ID, never the owner token."""
    if task.get("completed_at"):
        return False
    data = timing_of(task)
    if data is None:
        data = task["timing"] = {"elapsed_seconds": 0, "estimated": False}
    elif data["running_since"]:
        if data.get("session_id") == session_id:
            return False
        stop(task, now, interrupted=True)
    data.update(running_since=now, last_active_at=now, session_id=session_id)
    return True


def touch(task, now):
    data = timing_of(task)
    if not data or not data["running_since"]:
        return False
    data["last_active_at"] = now
    return True
