"""Compact trend chart drawing for an existing tkinter Canvas."""

from .typography import font as typefont, SECONDARY_INK, TIME_INK
from .token_display import compact


def _format_value(value):
    return compact(round(value))


def _format_percent(value):
    value = float(value)
    return f"{value:.0f}" if value.is_integer() else f"{value:.1f}"


def draw(canvas, points, percent=True):
    """Redraw two time series on *canvas* from ascending (time, a, b) points."""
    canvas.delete("all")

    width = int(canvas.winfo_width())
    height = int(canvas.winfo_height())
    if width <= 1:
        width = int(canvas.winfo_reqwidth())
    if height <= 1:
        height = int(canvas.winfo_reqheight())
    width = max(width, 120)
    height = max(height, 90)

    blue, cyan = "#8ab6ff", "#72d2d7"
    grid, muted = "#35445c", SECONDARY_INK
    series_names = ("5小时", "每周") if percent else ("总 Token", "缓存 Token")
    font = typefont("axis")

    if not points:
        canvas.create_text(width / 2, height / 2, text="暂无数据", fill=muted, font=font)
        return

    times = [str(point[0]) for point in points]
    values_a = [float(point[1]) for point in points]
    values_b = [float(point[2]) for point in points]
    all_values = values_a + values_b

    if percent:
        low, high = 0.0, 100.0
        ticks = [0, 25, 50, 75, 100]
    else:
        low, high = min(all_values), max(all_values)
        if low == high:
            padding = max(abs(low) * 0.1, 1.0)
        else:
            padding = (high - low) * 0.12
        low, high = low - padding, high + padding
        ticks = [low + (high - low) * index / 4 for index in range(5)]

    labels = [f"{tick:.0f}%" if percent else _format_value(tick) for tick in ticks]
    line = int(canvas.tk.call("font", "metrics", font, "-linespace"))
    left, right = max(int(canvas.tk.call("font", "measure", font, t)) for t in labels) + 10, width - 10
    top, bottom = line + line // 2 + 7, height - line - line // 2 - 5
    if right <= left or bottom <= top:
        canvas.create_text(width / 2, height / 2, text="请放大图表", fill=muted, font=font)
        return
    plot_height = bottom - top

    def y_position(value):
        return bottom - (value - low) / (high - low) * plot_height

    for tick, label in zip(ticks, labels):
        y = y_position(tick)
        canvas.create_line(left, y, right, y, fill=grid, width=1)
        canvas.create_text(left - 6, y, text=label, fill=muted, anchor="e", font=font)

    latest_a = _format_percent(values_a[-1]) if percent else _format_value(values_a[-1])
    latest_b = _format_percent(values_b[-1]) if percent else _format_value(values_b[-1])
    canvas.create_text(5, line // 2 + 2, text=f"{series_names[0]}  {latest_a}{'%' if percent else ''}",
                       fill=blue, anchor="w", font=font)
    canvas.create_text(width - 5, line // 2 + 2, text=f"{series_names[1]}  {latest_b}{'%' if percent else ''}",
                       fill=cyan, anchor="e", font=font)

    count = len(points)
    if count == 1:
        x_positions = [(left + right) / 2]
    else:
        x_positions = [left + (right - left) * index / (count - 1) for index in range(count)]

    for values, color in ((values_a, blue), (values_b, cyan)):
        coordinates = []
        for x, value in zip(x_positions, values):
            coordinates.extend((x, y_position(value)))
        if count > 1:
            canvas.create_line(*coordinates, fill=color, width=2, capstyle="round", joinstyle="round")
        for index in range(count):
            x, y = coordinates[index * 2:index * 2 + 2]
            canvas.create_oval(x - 2.5, y - 2.5, x + 2.5, y + 2.5,
                               fill=color, outline=color)

    if count == 1:
        canvas.create_text((left + right) / 2, height - 7, text=times[0],
                           fill=TIME_INK, anchor="s", font=font)
    else:
        canvas.create_text(left, height - 7, text=times[0], fill=TIME_INK,
                           anchor="sw", font=font)
        canvas.create_text(right, height - 7, text=times[-1], fill=TIME_INK,
                           anchor="se", font=font)
