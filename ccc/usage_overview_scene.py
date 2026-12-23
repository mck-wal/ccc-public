"""Retained, windowless painting for the usage overview.

The host owns scrolling, filters and the billing model. This scene paints only
its own tagged Canvas items and uses the dashboard's already calculated data.
"""
import tkinter as tk
from tkinter import font as tkfont, messagebox
from functools import lru_cache

from .fee_layout import FEE_BASIS, wrap_lines
from .hover_help import HoverHelp
from .token_display import compact, compact_chart, exact
from .typography import font as typefont, PRIMARY_INK, SECONDARY_INK, LABEL_INK, TIME_INK
from .usage_charts import number

CARD, BORDER, TRACK = "#181c20", "#2a3035", "#252c31"
BLUE, GREEN, ORANGE, PURPLE = "#9ec9eb", "#8acbae", "#e9b47f", "#bca9dc"
ACCENT_PANEL = "#233342"
PALETTE = (BLUE, ORANGE, GREEN, PURPLE, "#8acccc", "#d29da9", "#cec079", "#a4aed8")


def _text_value(value, fallback="—"):
    """Accept existing Labels/StringVars or the light data adapters in tests."""
    if value is None:
        return fallback
    if callable(getattr(value, "cget", None)):
        value = value.cget("text")
    elif callable(getattr(value, "get", None)):
        value = value.get()
    return str(value) if value not in (None, "") else fallback


class UsageOverviewScene:
    def __init__(self, canvas, page):
        self.canvas, self.page = canvas, page
        self.tag = f"ccc-usage-overview-{id(self):x}"
        self._control = self.tag + "-control"
        self._fonts = {role: tkfont.Font(root=canvas, font=typefont(role))
                       for role in ("caption", "label", "section", "value")}
        self._line = max(f.metrics("linespace") for f in self._fonts.values()) + 4
        self._fit = lru_cache(maxsize=1200)(self._fit_text)
        self._summary_geometry = lru_cache(maxsize=64)(self._summary_geometry_uncached)
        self._fee_tag = self.tag + "-fee-help"
        self._fee_action = None
        self._fee_hint = HoverHelp(canvas, FEE_BASIS, title="API 参考费用", delay_ms=480, canvas_tag=self._fee_tag)
        self._live, self._actions, self._pending_focus = {}, {}, None
        self._cue, self._screen = None, None
        self._cursor, self._serial = None, 0
        self._day_offset, self._range_key = 0, None
        self._last = None
        self._bindings = []
        for ev, fn in (("<Button-1>", self._click), ("<Button-3>", self._right_click),
                       ("<Enter>", self._enter), ("<Leave>", self._leave)):
            canvas.tag_bind(self._control, ev, fn)
        for ev, fn in (("<Tab>", lambda e: self._tab(1)), ("<Shift-Tab>", lambda e: self._tab(-1)),
                       ("<Return>", self._activate), ("<space>", self._activate),
                       ("<FocusOut>", self._blur)):
            self._bindings.append((ev, canvas.bind(ev, fn, add="+")))

    def _fit_text(self, role, text, width):
        font = self._fonts[role]
        if width <= 0:
            return ""
        if font.measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        if font.measure("…") > width:
            return ""
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid] + "…") <= width:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…"

    def _summary_geometry_uncached(self, width, price):
        unit, gap = self._line, 5
        normal = max(102, self._fonts["label"].measure("缓存命中率")+18)
        inner = max(1, width-36)
        cols = next((n for n in (5, 3, 2) if inner >= n*normal+(n-1)*gap), 1)
        placements, y = [], 6
        font = self._fonts["value"]
        for start in range(0, 5, cols):
            count = min(cols, 5-start)
            avail = inner-(count-1)*gap
            widths = [avail/count]*count
            if start <= 1 < start+count:
                pos = 1-start
                need = max(font.measure(price)+20,
                           self._fonts["label"].measure("API 参考费用")+unit+20)
                widths[pos] = min(max(widths[pos], need), avail-(count-1)*normal)
                if count > 1:
                    other = (avail-widths[pos])/(count-1)
                    widths = [widths[pos] if i==pos else other for i in range(count)]
                lines = wrap_lines(price, widths[pos]-18, font.measure)
            else:
                lines = ()
            row_height = (1+max(1,len(lines)))*unit+10
            x = 18
            for i, cell in enumerate(widths, start):
                placements.append((x,y,cell,row_height,lines if i==1 else ()))
                x += cell+gap
            y += row_height+gap
        return cols, placements, y+1

    def _layout(self, width):
        unit = self._line
        price = _text_value(getattr(self.page, "price_value", None), "暂无记录")
        cols, _, summary_height = self._summary_geometry(width, price)
        if callable(getattr(self.page,"open_export",None)):
            summary_height += unit
        quota_cols = 2 if width >= max(520, unit * 16) else 1
        by_size = (summary_height,
                   (2 // quota_cols) * (3 * unit + 13) + unit + 19,
                   7 * unit + 56,
                   (2 if width < 460 else 1) * (2 * unit + 8) + 3 * unit + 12,
                   9 * (unit + 5) + 14, unit + 10)
        y, sections = 0, []
        for name, height in zip(("summary", "quota", "daily", "composition", "models", "sessions"), by_size):
            sections.append((name, y, height))
            y += height + 9
        return y, cols, quota_cols, sections

    def measure(self, width):
        return self._layout(max(1, int(width)))[0]

    def translated(self, dx, dy):
        """Keep retained positions aligned if the host translates all items."""
        if dx or dy:
            self._fee_hint.dismiss()
        if self._screen is not None:
            x, y = self._screen
            self._screen = (x + dx, y + dy)
        if self._last is not None:
            top, width, height, y0, x0 = self._last
            self._last = (top, width, height, y0+dy, x0+dx)
        if self._pending_focus is not None and not self._is_visible(self._pending_focus):
            self._focus(None)

    def clear(self):
        self.canvas.delete(self.tag)
        self._leave(None)
        self._fee_hint.dismiss()
        self._live.clear()
        self._actions.clear()
        self._focus(None)
        self._screen = None
        self._last = None

    def close(self):
        self.clear()
        for ev, bind_id in self._bindings:
            if bind_id:
                self.canvas.unbind(ev, bind_id)
        self._bindings.clear()
        for ev in ("<Button-1>", "<Button-3>", "<Enter>", "<Leave>"):
            self.canvas.tag_unbind(self._control, ev)
        self._fee_hint.close()
        self._summary_geometry.cache_clear()
        self._fit.cache_clear()

    def _source(self):
        p = self.page
        values = getattr(p, "summary_values", {}) or {}
        summary = tuple(_text_value(values.get(k)) for k in ("total", "sessions", "rounds", "cache"))
        quotas = getattr(p, "quota_widgets", {}) or {}
        quota = tuple((quotas.get(k, {}).get("remaining"), _text_value(quotas.get(k, {}).get("note"),
                      "重置时间待确认")) for k in ("five_used", "week_used"))
        composition = getattr(p, "composition_usage", {}) or {}
        return (summary, _text_value(getattr(p, "price_value", None), "暂无记录"), quota,
                _text_value(getattr(p, "quota_history_label", None), "暂无历史采样"),
                tuple(number(composition.get(k)) for k in ("non_cached", "cached", "output")),
                number(composition.get("total")) if composition else None)

    def paint(self, top, width, height, y_origin=0, x_origin=0):
        top, width, height, y0, x0 = map(round, (top, width, height, y_origin, x_origin))
        total, self._cols, self._qcols, sections = self._layout(max(1, width))
        if height <= 0 or top >= total or top + height <= 0 or width < 4:
            if self._live:
                self.clear()
            return
        p = self.page
        daily = getattr(p, "daily_series", None) or ()
        models = getattr(p, "model_data", None) or ()
        month_range = getattr(p, "_daily_range_key", None)
        now_range = month_range() if callable(month_range) else _text_value(getattr(p, "range_var", None))
        if now_range != self._range_key:
            self._day_offset, self._range_key = 0, now_range
        data = self._source()
        cover = _text_value(getattr(p, "daily_coverage_var", None), "")
        can_history = callable(getattr(p, "open_quota", None))
        can_export = callable(getattr(p, "open_export", None))
        active = getattr(p, "active_day", None)
        model_filter = _text_value(getattr(p, "model_var", None), "全部模型")
        segs = (data[:2] + (data[5], can_export), (data[2], data[3], can_history),
                (id(daily), len(daily), getattr(p, "_data_revision", None), cover, active, self._day_offset),
                (data[4], data[5] is not None), (id(models), len(models), getattr(p, "_data_revision", None), model_filter),
                _text_value(getattr(p, "list_meta_var", None), ""))
        if self._screen is not None:
            dx, dy = x0 - self._screen[0], y0 - top - self._screen[1]
            if dx or dy:
                self.canvas.move(self.tag, dx, dy)
        self._screen = (x0, y0 - top)
        self._last = (top, width, height, y0, x0)
        for (name, yy, hh), signature in zip(sections, segs):
            if top >= yy + hh or top + height <= yy:
                self._evict(name)
                continue
            signature = (width, signature)
            previous = self._live.get(name)
            if previous is not None and previous[0] == signature:
                continue
            self._evict(name)
            self._serial += 1
            self._g = self.tag + "-g" + str(self._serial)
            self._live[name] = (signature, self._g, [])
            self._active_group = self._live[name][2]
            self._w, self._x, self._y = width, x0, y0 - top + yy
            (getattr(self, "_paint_" + name))(hh, data, daily, models, cover, active, model_filter)
        if self._pending_focus is not None and self._pending_focus not in self._actions:
            self._pending_focus = None

    def _evict(self, name):
        previous = self._live.pop(name, None)
        if previous is None:
            return
        _, group, tags = previous
        if name == "summary":
            self._fee_hint.dismiss()
            self._fee_action = None
        for tag in tags:
            if self._pending_focus == tag:
                self._focus(None)
            self._actions.pop(tag, None)
        self.canvas.delete(group)

    def _rect(self, x, y, x2, y2, fill, outline="", tags=()):
        return self.canvas.create_rectangle(self._x+x, self._y+y, self._x+x2, self._y+y2,
            fill=fill, outline=outline, tags=(self.tag, self._g, *tags))

    def _label(self, x, y, value, *, role="caption", ink=PRIMARY_INK,
               limit=None, anchor="nw", tags=()):
        value = str(value)
        if limit is not None:
            value = self._fit(role, value, int(limit))
        if value:
            return self.canvas.create_text(self._x+x, self._y+y, text=value, fill=ink,
                font=self._fonts[role], anchor=anchor, tags=(self.tag, self._g, *tags))

    def _panel(self, hh):
        self._rect(13, 1, self._w-13, hh-1, CARD, BORDER)

    def _action(self, action, exact_action=None):
        self._serial += 1
        tag = self.tag + "-a" + str(self._serial)
        self._actions[tag] = (action, exact_action)
        self._active_group.append(tag)
        return (self._control, tag)

    def _button(self, x, y, width, label, action, *, exact_action=None):
        tags = self._action(action, exact_action)
        self._rect(x, y, x+width, y+self._line+2, ACCENT_PANEL, BORDER, tags)
        self._label(x+width/2, y+(self._line+2)/2, label, role="caption", ink=BLUE,
                    limit=width-14, anchor="center", tags=tags)

    def _paint_summary(self, hh, data, *_):
        summary, price, _, _, _, total = data
        self._panel(hh)
        unit, gap = self._line, 5
        tiles = (("Token 总量", summary[0]), ("API 参考费用", price),
                 ("会话数", summary[1]), ("轮次", summary[2]), ("缓存命中率", summary[3]))
        _, placements, _ = self._summary_geometry(self._w, price)
        for i, ((title, value), (x,y,col,row_height,lines)) in enumerate(zip(tiles, placements)):
            tags = ()
            if i == 0 and total is not None:
                def show(number_=total):
                    self._details("精确 Token 数量", "Token 总量  " + exact(number_))
                tags = self._action(show, show)
            elif i == 1:
                tags = self._action(self.page._show_prices)
            self._rect(x, y, x+col, y+row_height, ACCENT_PANEL if i == 0 else CARD, BORDER, tags)
            title_item = self._label(x+7, y+4, title, role="label", ink=LABEL_INK,
                        limit=col-14-(unit if i==1 else 0), tags=tags)
            if i == 1:
                help_tags = self._action(self._fee_hint._show)
                self._fee_action = help_tags[1]
                help_tags += (self._fee_tag,)
                # The hit area belongs to the heading, not the much taller
                # amount row. Use the actual Tk text bbox at this DPI.
                label_height = self._fonts["label"].metrics("linespace")
                box = self.canvas.bbox(title_item) if title_item else None
                cy = (box[1]+box[3])/2-self._y if box else y+4+label_height/2
                hit = label_height + 4
                right = box[2]-self._x if box else x+7
                cx = min(x+col-hit/2-4, right+4+hit/2)
                self._rect(cx-hit/2, cy-hit/2, cx+hit/2, cy+hit/2, CARD, tags=help_tags)
                # An unboxed, centered glyph; a focus outline is drawn
                # independently by _focus (keyboard users retain a large target).
                self._label(cx, cy, "?", role="label", ink=BLUE, anchor="center", tags=help_tags)
                for j, part in enumerate(lines):
                    self._label(x+7,y+(j+1)*unit+4,part,role="value",tags=tags+("ccc-fee-value",))
            else:
                self._label(x+7, y+unit+4, value, role="value", limit=col-14, tags=tags)
        if callable(getattr(self.page, "open_export", None)):
            self._label(self._w-24, hh-6, "更多统计与导出 ↗", role="caption", ink=BLUE,
                        anchor="se", tags=self._action(self.page._open_legacy_export))

    def _paint_quota(self, hh, data, *_):
        _, _, quota, history_note, *_ = data
        self._panel(hh)
        y, unit = 7, self._line
        self._label(25, y, "当前账号额度", role="section")
        note_x = 32 + self._fonts["section"].measure("当前账号额度")
        history = getattr(self.page, "open_quota", None)
        right = self._w-24
        if callable(history):
            w = self._fonts["caption"].measure("额度历史 ↗")+16
            self._button(right-w, y, w, "额度历史 ↗", lambda: self.page._navigate(history))
            right -= w+6
        self._label(note_x, y+2, history_note, ink=TIME_INK, limit=right-note_x)
        col_w = (self._w-50-8*(self._qcols-1))/self._qcols
        for i, (title, (pct, note)) in enumerate(zip(("五小时额度", "每周额度"), quota)):
            x, y = 25+(i%self._qcols)*(col_w+8), 9+unit+(i//self._qcols)*(3*unit+13)
            self._rect(x, y, x+col_w, y+3*unit+7, CARD, BORDER)
            self._label(x+7, y+4, title+" · 剩余", role="label", ink=LABEL_INK, limit=col_w-85)
            self._label(x+col_w-7, y+3, "待核实" if pct is None else f"{pct:g}%",
                        role="label", ink=SECONDARY_INK if pct is None else PRIMARY_INK, anchor="ne")
            self._rect(x+8, y+unit+2, x+col_w-8, y+unit+8, TRACK)
            if isinstance(pct,(int,float)) and pct > 0:
                self._rect(x+8, y+unit+2, x+8+(col_w-16)*min(100,pct)/100, y+unit+8,
                           GREEN if pct>=30 else ORANGE)
            self._label(x+7, y+2*unit, note, ink=TIME_INK, limit=col_w-14)

    def _page_days(self, direction, step, total):
        self._day_offset = 0 if direction == 0 else max(0,min(total-step,self._day_offset+direction*step))
        if self._last is not None:
            self.paint(*self._last)

    def _filter_day(self, day):
        p = self.page
        p.active_day = None if p.active_day == day else day
        p.limit = getattr(p, "_scene_initial_count", 2)
        p.render()

    def _show_day(self, row):
        body = [f"Token 总量  {exact(number(row.get('total')))}"]
        if not row.get("has_records", True):
            body = ["本机没有可核对的用量记录"]
        else:
            for name, count in sorted((row.get("models") or {}).items(), key=lambda part: -number(part[1])):
                body.append(f"{name}  {exact(number(count))}")
            if row.get("interrupted_turns", 0):
                body.append(f"其中失败／中断 {row['interrupted_turns']} 轮 · {exact(number(row.get('interrupted_tokens')))}")
        self._details(str(row.get("day", "日期未知")), "\n".join(body))

    def _paint_daily(self, hh, _data, daily, _models, cover, active, _model_filter):
        self._panel(hh)
        unit = self._line
        self._label(25, 7, "每日 Token 用量", role="section")
        if not daily:
            self._label(self._w/2, hh/2, "暂无每日用量记录", ink=SECONDARY_INK, anchor="center")
            return
        usable = max(1, self._w - 75)
        step = min(14, max(1, int(usable/max(49, unit*2.25))), len(daily))
        self._day_offset = min(self._day_offset, max(0,len(daily)-step))
        end = len(daily) - self._day_offset
        start = max(0, end-step)
        visible = daily[start:end]
        rx = self._w - 25
        if callable(getattr(self.page,"_open_tools",None)) and "daily" in getattr(self.page,"_tool_views",{}):
            title = "完整趋势 ↗"
            button_w = self._fonts["caption"].measure(title)+16
            self._button(rx-button_w,7,button_w,title,lambda:self.page._open_tools("daily"))
            rx -= button_w+5
        if len(daily)>step:
            for arrow, direction in (("较新 ›", -1), ("较早 ‹", 1)):
                if (direction<0 and end<len(daily)) or (direction>0 and start>0):
                    w = self._fonts["caption"].measure(arrow)+16
                    self._button(rx-w, 7, w, arrow, lambda d=direction:self._page_days(d,step,len(daily)))
                    rx -= w+5
            if end<len(daily):
                w = self._fonts["caption"].measure("最新")+16
                self._button(rx-w, 7, w, "最新", lambda:self._page_days(0,step,len(daily)))
        self._label(25, unit+8, cover, ink=TIME_INK, limit=self._w-50)
        plot_top, baseline = 3*unit+7, hh-2*unit-8
        x0, plot_w = 48, max(1,self._w-72)
        w_slot = plot_w/len(visible)
        max_total = max(1,max(number(row.get("total")) for row in visible))
        colors = getattr(self.page, "daily_color_map", {}) or {}
        for i, row in enumerate(visible):
            day = str(row.get("day", ""))
            selected = active==day
            left, right = x0+i*w_slot, x0+(i+1)*w_slot
            tags = self._action(lambda d=day:self._filter_day(d),
                                lambda item=row:self._show_day(item))
            self._rect(left+1, plot_top-unit, right-1, baseline+2*unit+4,
                       ACCENT_PANEL if selected else CARD, BORDER if selected else "", tags)
            center = (left+right)/2
            for frac in (0., .5, 1.):
                line = baseline-(baseline-plot_top)*frac
                self._rect(left,line,right,line+1,BORDER,tags=tags)
            total = max(0,number(row.get("total")))
            bar_top = baseline-total/max_total*(baseline-plot_top)
            current = baseline
            if not row.get("has_records", True):
                self._rect(center-4, baseline-2, center+4, baseline, SECONDARY_INK, tags=tags)
            if total:
                raw = row.get("models") or {}
                parts = dict(raw)
                if "其他模型" in colors:
                    parts = {model: count for model,count in raw.items() if model in colors}
                    parts["其他模型"] = sum(number(count) for model,count in raw.items() if model not in colors) + number(parts.get("其他模型"))
                if not parts:
                    parts = {"": total}
                denominator = max(1,sum(max(0,number(x)) for x in parts.values()))
                half = min(18,w_slot*.29)
                for model,v in parts.items():
                    dy = max(0,number(v))/denominator*(baseline-bar_top)
                    if dy:
                        self._rect(center-half,current-dy,center+half,current,
                                   colors.get(model,GREEN if selected else BLUE),tags=tags)
                        current -= dy
            self._label(center, max(plot_top-unit,bar_top-unit), "—" if not row.get("has_records",True) else compact_chart(total),
                        role="caption", anchor="n", limit=w_slot-3, tags=tags)
            self._label(center, baseline+3, day[5:].replace("-","/"), role="caption", ink=TIME_INK,
                        anchor="n", limit=w_slot-3, tags=tags)
        self._label(25, hh-5, "点日期筛选；右键看精确数量与模型拆分。", ink=SECONDARY_INK,
                    anchor="sw", limit=self._w-50)

    def _paint_composition(self, hh, data, *_):
        self._panel(hh)
        unit = self._line
        self._label(25, 7, "Token 类型构成", role="section")
        x0, x1, y = 25, self._w-25, unit+13
        self._rect(x0, y, x1, y+8, TRACK)
        values = data[4]
        colors = ORANGE, BLUE, PURPLE
        total_parts = sum(values)
        if total_parts:
            x = x0
            for value, color in zip(values,colors):
                end = x+(x1-x0)*value/total_parts
                if end > x:
                    self._rect(x, y, end, y+8, color)
                x = end
        cols = 3 if self._w>=460 else 2
        colw=(x1-x0)/cols
        for i,(title,value,color) in enumerate(zip(("非缓存输入", "缓存读取", "输出"),values,colors)):
            x, yy = x0+(i%cols)*colw, y+15+(i//cols)*2*unit
            tags = ()
            if data[5] is not None:
                def show(name=title,n=value):
                    self._details("精确 Token 数量",f"{name}  {exact(n)}")
                tags=self._action(show,show)
            self._label(x,yy,title,role="label",ink=color,limit=colw-7,tags=tags)
            self._label(x,yy+unit,compact(value) if data[5] is not None else "—",role="value",limit=colw-7,tags=tags)
        self._label(25, hh-6, "缓存读取属于输入；推理 Token 已计入输出。", ink=SECONDARY_INK,
                    anchor="sw", limit=self._w-50)

    def _filter_model(self, model):
        var = getattr(self.page, "model_var", None)
        if var is not None:
            var.set("全部模型" if var.get()==model else model)

    def _paint_models(self, hh, _data, _daily, models, _cover, _active, model_filter):
        self._panel(hh)
        unit = self._line
        self._label(25, 8, "模型消耗排名", role="section")
        if not models:
            self._label(25, unit+17, "暂无模型用量记录", ink=SECONDARY_INK)
            return
        rows = models[:7]
        max_total = max(1,max(number(row.get("total")) for row in rows))
        text_w = max(45, min(245,self._w*.34))
        bar_left, bar_right = 34+text_w, self._w-115
        sl = unit+5
        for i,row in enumerate(rows):
            y = 11+unit+i*sl
            model = str(row.get("model") or "未知模型")
            count = number(row.get("total"))
            tags = self._action(lambda name=model:self._filter_model(name),
                 lambda name=model, n=count:self._details("精确 Token 数量", f"{name}  {exact(n)}"))
            self._rect(24,y,self._w-24,y+sl-2,ACCENT_PANEL if model==model_filter else CARD,
                       BORDER if model==model_filter else "",tags)
            self._label(31,y+2,model,role="label",limit=text_w-9,tags=tags)
            self._label(self._w-30,y+2,compact(count),role="label",anchor="ne",tags=tags)
            if bar_right>bar_left:
                bottom=y+sl-8
                self._rect(bar_left,bottom-6,bar_right,bottom,TRACK,tags=tags)
                if count:
                    self._rect(bar_left,bottom-6,bar_left+(bar_right-bar_left)*count/max_total,bottom,
                               GREEN if model==model_filter else PALETTE[i],tags=tags)
        lead = f"显示前 {len(rows)} 个模型 · " if len(models)>len(rows) else ""
        self._label(25, hh-5, lead+"点模型筛选；右键看精确数量。",
                    ink=SECONDARY_INK,anchor="sw",limit=self._w-50)

    def _paint_sessions(self, hh, *_):
        self._label(25, 3, "会话明细", role="section")
        meta = _text_value(getattr(self.page, "list_meta_var", None), "")
        self._label(self._w-25, 4, meta, ink=SECONDARY_INK,
                    anchor="ne", limit=max(0,self._w-155))
        self._rect(18, hh-2, self._w-18, hh-1, BORDER)

    def _details(self, title, body):
        return messagebox.showinfo(title, body, parent=self.page.page)

    def _current(self):
        if not self._live:
            return None
        return next((tag for tag in self.canvas.gettags("current") if tag in self._actions),None)

    def _click(self, _event):
        tag = self._current()
        if tag is None:
            return None
        self._focus(tag)
        self.canvas.focus_set()
        self._actions[tag][0]()
        return "break"

    def _right_click(self, _event):
        tag = self._current()
        if tag is None or self._actions[tag][1] is None:
            return None
        self._actions[tag][1]()
        return "break"

    def _enter(self, _event):
        if self._current() and self._cursor is None:
            self._cursor = self.canvas.cget("cursor")
            self.canvas.configure(cursor="hand2")

    def _leave(self, _event):
        if self._cursor is not None:
            try:
                if self.canvas.winfo_exists() and self.canvas.cget("cursor")=="hand2":
                    self.canvas.configure(cursor=self._cursor)
            except tk.TclError:
                pass
            self._cursor=None

    def _is_visible(self, tag):
        box=self.canvas.bbox(tag)
        return bool(box and box[0]<self.canvas.winfo_width() and box[2]>0 and
                    0 <= (box[1]+box[3])/2 < self.canvas.winfo_height())

    def _visible_actions(self):
        return [tag for _,_,group in self._live.values() for tag in group if self._is_visible(tag)]

    def focus_first(self, reverse=False):
        """Select one visible action. The host owns keyboard focus transfer."""
        tags=self._visible_actions()
        if not tags:
            return False
        self._focus(tags[-1] if reverse else tags[0])
        return True

    def _tab(self, direction):
        if getattr(self.canvas,"_ccc_scene_focus",None) is not self or self._pending_focus not in self._actions:
            return None
        tags=self._visible_actions()
        if self._pending_focus not in tags:
            self._focus(None)
            return None
        index=tags.index(self._pending_focus)+direction
        if not 0<=index<len(tags):
            self._blur(None)
            return None
        self._focus(tags[index])
        return "break"

    def _activate(self, _event):
        if (getattr(self.canvas,"_ccc_scene_focus",None) is not self or
                self._pending_focus not in self._actions or not self._is_visible(self._pending_focus)):
            return None
        self._actions[self._pending_focus][0]()
        return "break"

    def _focus(self, tag):
        if self._cue is not None:
            self.canvas.delete(self._cue)
            self._cue = None
        if self._pending_focus == self._fee_action and self._fee_action is not None:
            self._fee_hint.dismiss()
        self._pending_focus = tag
        if tag is not None and tag == self._fee_action:
            self._fee_hint._on_enter()
        owner=getattr(self.canvas,"_ccc_scene_focus",None)
        if tag is None:
            if owner is self:
                self.canvas._ccc_scene_focus=None
            return
        if owner is not None and owner is not self:
            clear_focus=getattr(owner,"_focus",None)
            if callable(clear_focus):
                clear_focus(None)
        self.canvas._ccc_scene_focus=self
        box = self.canvas.bbox(tag)
        if box:
            self._cue=self.canvas.create_rectangle(*box, outline=BLUE, width=2, tags=(self.tag,), state="disabled")

    def _blur(self, _event):
        self._focus(None)
