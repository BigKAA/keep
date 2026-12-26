from datetime import datetime


_SUPPRESSING_STATES = {"active", "delete_pending"}


def is_suppressing_silence(state: str, now: datetime, ends_at: datetime) -> bool:
    return state in _SUPPRESSING_STATES and ends_at > now


def effective_alert_status(status: str, silence_states: list[str]) -> str:
    if status == "resolved":
        return status
    if any(state in _SUPPRESSING_STATES for state in silence_states):
        return "suppressed"
    return status
