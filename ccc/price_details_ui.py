"""Read-only presentation of the existing token_pricing report (all amounts in USD)."""
import tkinter as tk
from tkinter import font as tkfont, ttk

from . import token_pricing as prices
from .fee_layout import FEE_BASIS
from .hover_help import help_badge
from .dialog_position import show_centered, wrap_to
from .scroll_viewport import FrameViewport
from .token_display import compact

BG, CARD, BORDER = "#11171c", "#1b232a", "#34414c"
FG, MUTED, GREEN, BLUE, AMBER = "#f2f6fa", "#b2bdc7", "#93dbc0", "#a1cdf8", "#efc383"
FONT = "Microsoft YaHei UI"


def label(parent, text, *, size=10, color=FG, bold=False, **kw):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=color, bd=0,
                    font=(FONT, size, "bold" if bold else "normal"),
                    anchor="w", justify="left", **kw)


def line(parent, text, **kwargs):
    result = label(parent, text, wraplength=400, **kwargs)
    result.pack(fill="x", pady=(2, 4))
    bind_width(result)
    return result


def _form(panel):
    panel.columnconfigure(0, weight=1)
    panel.rowconfigure(0, weight=1)
    canvas = tk.Canvas(panel, bg=CARD, bd=0, highlightthickness=0, width=120, height=100)
    canvas.grid(row=0, column=0, sticky="nsew")
    body = tk.Frame(canvas, bg=CARD, padx=12, pady=8)
    viewport = FrameViewport(canvas, body, ttk.Scrollbar(panel, command=canvas.yview))
    viewport.bind_wheel(panel.winfo_toplevel())
    return body


def _section(body, title, value):
    label(body, title, color=BLUE, bold=True).pack(anchor="w", pady=(5, 0))
    line(body, value)


def _coverage(part):
    return f"{part.known:,} / {part.seen:,} 轮"


class PriceDetails:
    def __init__(self, owner, report, scope):
        self.total, self.models, self.reasons = report
        total = self.total
        self.win = win = tk.Toplevel(owner)
        win.withdraw()
        win.transient(owner.winfo_toplevel())
        win.title("费用明细 · " + scope)
        win.configure(bg=BG)
        win.rowconfigure(1, weight=1)
        win.columnconfigure(0, weight=1)

        head = tk.Frame(win, bg=BG, padx=14, pady=7)
        head.grid(row=0, column=0, sticky="ew")
        heading = tk.Frame(head,bg=BG)
        heading.pack(fill="x")
        self.price_help_button = help_badge(heading,"API 参考费用",FEE_BASIS,background=BG)
        self.price_help_button.pack(side="right")
        label(heading, scope + "   /   API 参考估算", size=10, bold=True, color=MUTED).pack(side="left")
        self.headline = label(head, total.label, size=17, bold=True, color=GREEN if total.known else MUTED,
                              wraplength=500)
        self.headline.pack(fill="x")
        wrap_to(self.headline, head, padding=28)

        book = self.book = ttk.Notebook(win)
        book.grid(row=1, column=0, sticky="nsew", padx=12)
        listing = self.listing = tk.Frame(book, bg=CARD)
        basis = tk.Frame(book, bg=CARD)
        unpriced = tk.Frame(book, bg=CARD)
        book.add(listing, text="  模型明细  ")
        book.add(basis, text="  计价依据  ")
        book.add(unpriced, text=f"  未估价 · {total.seen-total.known:,}  ")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(1, weight=1)
        self._build_list(listing)
        self._build_basis(_form(basis))
        reasons_body = _form(unpriced)
        if self.reasons:
            _section(reasons_body, "以下轮次不计入上方金额", "没有单价或数据异常，不等于免费。")
            for reason, count in sorted(self.reasons.items(), key=lambda kv: (-kv[1], kv[0])):
                _section(reasons_body, f"{count:,} 轮", str(reason))
        else:
            line(reasons_body, "当前筛选没有记录。" if not total.seen else "每一轮都已纳入估算。", color=MUTED)
        footer = tk.Frame(win, bg=BG, padx=12, pady=7)
        footer.grid(row=2, column=0, sticky="ew")
        ttk.Button(footer, text="关闭", command=win.destroy).pack(side="right")
        win.bind("<Escape>", lambda _: win.destroy())
        win._price_details = self
        show_centered(win, owner.winfo_toplevel(), (735, 505))

    def _build_list(self, listing):
        total = self.total
        summary = tk.Frame(listing, bg=CARD, padx=7, pady=6)
        summary.grid(row=0, column=0, sticky="ew")
        specs = [("已估 / 全部轮次", _coverage(total), GREEN),
                 ("可确定为短档", f"{total.known-total.uncertain_turns:,} 轮", BLUE),
                 ("可能跨档", f"{total.uncertain_turns:,} 轮", AMBER if total.uncertain_turns else MUTED)]
        for col, (title, value, color) in enumerate(specs):
            tile = tk.Frame(summary, bg=BG, padx=6, pady=3)
            tile.grid(row=0, column=col, padx=2, sticky="nsew")
            summary.columnconfigure(col, weight=1, uniform="metric")
            for text, size, tint in ((title, 10, MUTED), (value, 12, color)):
                w = label(tile, text, size=size, color=tint, bold=(size==12), wraplength=140)
                w.pack(fill="x")
                wrap_to(w, tile, padding=12, floor=25)

        holder = tk.Frame(listing, bg=CARD)
        holder.grid(row=1, column=0, padx=8, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        tree = self.tree = ttk.Treeview(holder, columns=("model", "amount", "covered"),
                                         show="headings", height=5, selectmode="browse",
                                         style="CostDetails.Treeview")
        style = ttk.Style(tree)
        normal = tkfont.Font(root=tree, family=FONT, size=10)
        style.configure("CostDetails.Treeview", rowheight=max(26, normal.metrics("linespace")+10),
                        background=CARD, fieldbackground=CARD, foreground=FG, font=(FONT,10))
        style.map("CostDetails.Treeview", background=[("selected", "#314c62")],
                  foreground=[("selected", "#ffffff")])
        for i, bg in enumerate((CARD, "#212c35")):
            tree.tag_configure(str(i), background=bg, foreground=FG)
        ordered = sorted(self.models.items(), key=lambda kv: (-kv[1].nano, kv[0]))
        rows = [(model, part.label, _coverage(part)) for model, part in ordered]
        for idx, (col, name, cap) in enumerate((("model", "模型", 280), ("amount", "API 参考金额", 450),
                                                  ("covered", "已估 / 全部", 175))):
            anchor = "w" if not idx else "e"
            tree.heading(col, text=name, anchor=anchor)
            wanted = max(normal.measure(name), max((normal.measure(str(r[idx])) for r in rows), default=0)) + 26
            # Keep amounts complete even when the screen is narrow (scroll horizontally).
            # The detail page always wraps the complete model ID and amount.
            width = max(90, min(cap, wanted))
            tree.column(col, width=width, minwidth=width, anchor=anchor, stretch=idx<2)
        tree.grid(row=0, column=0, sticky="nsew")
        v = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        v.grid(row=0, column=1, sticky="ns")
        h = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
        def scroll(first, last):
            if float(last)-float(first) < .9999:
                h.grid(row=1, column=0, sticky="ew")
            else:
                h.grid_remove()
            h.set(first, last)
        tree.configure(yscrollcommand=v.set, xscrollcommand=scroll)
        for i, row in enumerate(rows):
            tree.insert("", "end", iid=str(i), values=row, tags=(str(i%2),))
        if rows:
            tree.selection_set("0")
            tree.focus("0")
        else:
            label(holder, "当前筛选没有可展示的模型", color=MUTED).place(relx=.5, rely=.6, anchor="center")
        self.model_names = [r[0] for r in rows]

        tools = tk.Frame(listing, bg=CARD)
        tools.grid(row=2, column=0, padx=8, pady=5, sticky="ew")
        self.inspect = ttk.Button(tools, text="查看所选模型 ›", command=self.show_model)
        self.inspect.pack(side="right")
        if not rows:
            self.inspect.state(["disabled"])
        def activate(event):
            if tree.identify_region(event.x, event.y) in ("tree", "cell"):
                self.show_model()
        tree.bind("<Double-1>", activate)
        tree.bind("<Return>", lambda _: self.show_model())

    def show_model(self):
        selected = self.tree.selection()
        if not selected:
            return
        model = self.model_names[int(selected[0])]
        part = self.models[model]
        if not hasattr(self, "selected_panel"):
            panel = self.selected_panel = tk.Frame(self.book, bg=CARD)
            outer = tk.Frame(panel, bg=CARD, padx=8, pady=5)
            outer.pack(side="bottom", fill="x")
            def back():
                self.book.select(self.listing)
                self.book.hide(panel)
                self.tree.focus_set()
            ttk.Button(outer, text="‹ 返回列表", command=back).pack(side="left")
            inner = tk.Frame(panel, bg=CARD)
            inner.pack(fill="both", expand=True)
            self.selected_body = _form(inner)
        panel, body = self.selected_panel, self.selected_body
        self.book.add(panel, text="  所选模型  ")
        self.book.select(panel)
        for widget in body.winfo_children():
            widget.destroy()
        line(body, model, size=12, bold=True)
        line(body, part.label, size=12, bold=True, color=GREEN if part.known else AMBER)
        _section(body, "已估 / 全部", _coverage(part) + f" · {compact(part.known_tokens)} / {compact(part.tokens)} Token")
        ref = prices.reference_model(model)
        if ref in prices.RATES:
            unit = prices.RATES[ref]
            _section(body, "参考模型" if ref != model else "单价来源",
                     f"借用 {ref} 的公开 API 价格，不是 Web 实扣。" if ref != model else "同名 API 模型公开价")
            for name, n in zip(("非缓存输入", "缓存读取", "输出"), unit):
                _section(body, name + "单价", f"US${n / 1000:g} / 百万 Token（短档）")
        else:
            _section(body, "单价来源", "无对应公开 API 价，不作估算。")
        _section(body, "上下文档位", f"可确定短档 {part.known-part.uncertain_turns:,} 轮；可能跨档 {part.uncertain_turns:,} 轮。")
        body.master.yview_moveto(0)

    def _build_basis(self, body):
        total = self.total
        _section(body, "估算范围", FEE_BASIS + f"已覆盖 {compact(total.known_tokens)} / {compact(total.tokens)} Token。"
                 f"其中 {total.reference_turns:,} 轮 Web 用量借用对应模型的 API 单价，不是 Web 账单。")
        _section(body, "确定短档的金额", total.exact_tier + "（仅看可确定档位的轮次）")
        if total.known:
            for name, n in (("非缓存输入", total.non_cached), ("缓存读取", total.cached), ("输出", total.output)):
                _section(body, "按短档拆分 · " + name, prices.usd(n))
        _section(body, "为什么是区间？", "单次请求的输入超过 27.2 万 Token 才跨档。记录只有整轮合计，"
                 "不能确认其中每次请求的长度。可能跨档的轮次按短档、长档分别估算上下限。")
        _section(body, "不重复计费", "非缓存输入 = 输入 − 缓存读取。推理已包含在输出内；不再单独计价。")
        _section(body, "采用的价格", f"{prices.AS_OF} 的 OpenAI Standard 文本 API 公开美元价；"
                 "不含缓存写入附加费、非标准速度、工具、税费或优惠。")
        line(body, prices.SOURCE, size=10, color=MUTED)


def open_price_details(parent, report, scope="当前筛选"):
    return PriceDetails(parent, report, scope).win

def bind_width(widget, padding=4):
    """Bind to the widget itself; rebuilding a detail never leaves stale callbacks."""
    def update(event):
        width = max(24, event.width - padding)
        if int(widget.cget("wraplength")) != width:
            widget.configure(wraplength=width)
    widget.bind("<Configure>", update, add="+")


def metric_grid(parent, metrics):
    """One labeled cell per metric, never a concatenated sentence or a fixed minimum width."""
    grid = tk.Frame(parent, bg=parent["bg"])
    grid.pack(fill="x", pady=(3, 0))
    cells = []
    for title, value in metrics:
        tile = tk.Frame(grid, bg=CARD, padx=6, pady=3)
        label(tile, title, size=10, color=MUTED).pack(anchor="w")
        number = label(tile, value, size=10, bold=True, wraplength=120)
        number.pack(fill="x")
        bind_width(number)
        cells.append(tile)
    em = max(1, tkfont.Font(root=grid, family=FONT, size=10).measure("0"))
    last = None
    def arrange(width):
        nonlocal last
        n = min(4, max(1, width // max(100, 17*em)))
        if last == n:
            return
        last = n
        for i in range(4):
            grid.columnconfigure(i, weight=int(i<n), uniform="unit" if i<n else "")
        for i, cell in enumerate(cells):
            cell.grid(row=i//n, column=i%n, sticky="nsew", padx=(0,3), pady=(0,3))
    arrange(620)
    grid.bind("<Configure>", lambda e: arrange(e.width), add="+")
    return grid
