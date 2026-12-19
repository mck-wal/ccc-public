"""Shared CCC presentation clock. Machine timestamps and file formats stay unchanged."""
from datetime import datetime
import re

INPUT_HINT="本机时间，例如 2026-12-20 上午 08:00"
_NEW=re.compile(r"(\d{4}-\d{2}-\d{2})\s+(上午|下午|AM|PM)\s*(\d{1,2}):(\d{2})",re.I)
_LEGACY=re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
_LOG=re.compile(r"(?<![\d-])((?:\d{4}-)?\d{2}-\d{2}) ([01]\d|2[0-3]):([0-5]\d)(:[0-5]\d)?(?!\d)")

def format_dt(dt,pattern="%Y-%m-%d %H:%M"):
    """Localize the explicit clock marker, but not date formats or durations."""
    hour=f"{dt.hour%12 or 12:02d}"
    period="上午" if dt.hour<12 else "下午"
    return dt.strftime(pattern.replace("%H",period+" "+hour))

def format_ts(value,pattern="%Y-%m-%d %H:%M",*,tz=None):
    return format_dt(datetime.fromtimestamp(value,tz),pattern)

def parse_local_datetime(text):
    """Accept the new display format and legacy 24-hour input without shifting time."""
    if isinstance(text,str):
        s=text.strip()
        match=_NEW.fullmatch(s)
        if match:
            day,period,h,m=match.groups()
            h=int(h)
            if 1<=h<=12:
                return datetime.strptime(f"{day} {h%12+12*(period.upper() in ('PM','下午')):02d}:{m}",
                                         "%Y-%m-%d %H:%M")
        elif _LEGACY.fullmatch(s):
            return datetime.strptime(s,"%Y-%m-%d %H:%M")
    raise ValueError("请输入有效的"+INPUT_HINT+"。")

def localize_dated_text(text):
    """Normalize dates from existing log strings at display only, never durations."""
    def repl(m):
        date,hh,mm,ss=m.groups()
        h=int(hh)
        return f"{date} {'上午' if h<12 else '下午'} {h%12 or 12:02d}:{mm}{ss or ''}"
    return _LOG.sub(repl,str(text))
