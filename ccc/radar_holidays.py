"""Calendar annotations only. Never feed a holiday into alerts, statistics or quota logic."""
from datetime import date


# The source reports that the reset had happened, not the delivery timestamp for any
# particular account. Only include dates with a documented connection to this promotion.
_POST = "https://x.com/thsottiaux/status/2004100061933064395"
_ARCHIVE = "https://nextreset.org/codex-reset-history/"
_CHRISTMAS = date(2025, 12, 25)
_NEW_YEAR = date(2026, 1, 1)
_FACT = ("2025 年 12 月 25 日下午 04:01（北京时间），Codex 团队成员公布："
         "使用额度已重置，并临时提高至平时的两倍，到 1 月 1 日。"
         "这是公布时间，不是每个账号的到账时间。")


def holiday_row(day):
    """Optional view-only (kind, caption, info) in the calendar's Beijing date."""
    if day < _CHRISTMAS:
        return None
    month_day = (day.month, day.day)
    if month_day == (12, 25):
        if day == _CHRISTMAS:
            caption, title, detail = "圣诞节 · 历史先例", "2025 年圣诞确有重置", _FACT
        else:
            caption, title = "圣诞节 · 观察", "圣诞节为什么值得留意？"
            detail = _FACT + "\n\n这不是每年都有的安排；节日本身不是今年的重置预告，也不代表概率会上升。"
    elif month_day == (1, 1):
        caption, title = "元旦 · 节日观察", "元旦不是固定重置日"
        detail = (_FACT + "\n\n" + ("这一天" if day == _NEW_YEAR else "2026 年元旦")
                  + "是上次活动公告列出的截止日，不是另一次重置的证明。")
    else:
        return None
    return ("holiday", caption, dict(title=title, detail=detail, url=_POST,
                                     secondary_url=_ARCHIVE))
