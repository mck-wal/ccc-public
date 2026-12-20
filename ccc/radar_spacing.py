"""Observed spacing of public, temporary automatic resets; never a forecast."""
from dataclasses import dataclass
from collections.abc import Mapping
from math import isfinite
import re


@dataclass(frozen=True)
class ResetSpacing:
    events: int
    average_seconds: float | None

    @property
    def gaps(self):
        return max(0, self.events - 1)

    @property
    def caption(self):
        if self.average_seconds is None:
            return "样本不足"
        if self.average_seconds < 3600:
            return "不足 1 小时"
        days, hours = divmod(round(self.average_seconds / 3600), 24)
        duration = " ".join(part for part in (
            f"{days} 天" if days else "", f"{hours} 小时" if hours else ""
        ) if part)
        return "约 " + duration


def _completion_stamp(e):
    stamp = e.get("completed_at")
    event_id = e.get("id")
    if (stamp is None and isinstance(event_id, str) and event_id.startswith("aisentry:history:")
            and e.get("source_name") == "AI 哨兵"):
        # Older AI Sentry rows already mapped completedAt to observed_at.
        # CodexRadar's synthetic midnight must never be treated as an instant.
        stamp = e.get("observed_at")
    return stamp if type(stamp) in (int, float) and isfinite(stamp) else None


def merge_calendar_history(events):
    """Join corroborated history by reset type, Beijing date and exact post/round ID."""
    def ids(e):
        values=[e.get("round_key")]
        raw=e.get("id") or ""
        if isinstance(raw,str) and raw.startswith("codexradar:x:"):
            values.append(raw.rsplit(":",1)[-1])
        values.extend(e.get("linked_posts") or ())
        original=e.get("original_url") or ""
        m=re.fullmatch(r"https://(?:x|twitter)\.com/[^/]+/status/([0-9]{6,25})/?",original)
        if m: values.append(m[1])
        return {v for v in values if isinstance(v,str) and re.fullmatch(r"[0-9]{6,25}",v)}
    base=[]
    for raw in sorted((e for e in events if isinstance(e,Mapping)),
                      key=lambda e:e.get("source_name")=="AI 哨兵"):
        e=dict(raw)
        if e.get("status")!="confirmed" or not e.get("date_label") or not ids(e):
            base.append(e)
            continue
        candidates=[v for v in base if v.get("status")=="confirmed"
                    and v.get("kind")==e.get("kind") and v.get("date_label")==e.get("date_label")
                    and v.get("source_name")!=e.get("source_name") and ids(v)&ids(e)]
        if len(candidates)!=1:
            base.append(e)
            continue
        old=candidates[0]
        # Keep the precise completion observation even when the preferred
        # calendar row is a CodexRadar date-only entry. Never average conflicts.
        first,second=_completion_stamp(old),_completion_stamp(e)
        if first is not None and second is not None and first!=second:
            old["completion_conflict"]=True
        elif second is not None and first is None:
            old["completed_at"]=second
        if e.get("source_conflict") or e.get("completion_conflict"):
            old["completion_conflict"]=True
        old["source_labels"]=list(dict.fromkeys((old.get("source_labels") or [old.get("source_name")])
                                   +(e.get("source_labels") or [e.get("source_name")])))
        old["secondary_url"]=e.get("source_url")
        old["cross_checked"]=True
    return base

def public_reset_spacing_90d(events, now):
    """Compute adjacent gaps between in-window completions, not notice dates."""
    cutoff = now - 90 * 86400
    clocks = {}
    for e in merge_calendar_history(events):
        if (not isinstance(e, Mapping) or e.get("kind") != "automatic"
                or e.get("status") != "confirmed" or e.get("source_conflict")
                or e.get("completion_conflict") or e.get("current")):
            continue
        event_id = e.get("id")
        if not isinstance(event_id, str) or not event_id:
            continue
        stamp = _completion_stamp(e)
        if stamp is None:
            continue
        key = e.get("round_key") or event_id
        if isinstance(key, str):
            clocks.setdefault(key, set()).add(stamp)
    # Conflicting clocks for the same round are not competing samples.
    times = sorted(t for values in clocks.values() if len(values) == 1
                   for t in values if cutoff <= t <= now)
    gaps = [right - left for left, right in zip(times, times[1:])]
    return ResetSpacing(len(times), sum(gaps) / len(gaps) if gaps else None)
