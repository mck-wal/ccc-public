"""Searchable editor for automatic continuation rules."""

import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox, ttk

from .rules_picker import filter_candidates, model_candidates, parse_session_paste, session_candidates
from .thread_ids import parse
from .dialog_position import show_centered, wrap_to


class _RulePicker:
    def __init__(self, parent, *, kind, candidates, selected, label):
        self.kind = kind
        self.candidates = candidates
        self.selected = list(dict.fromkeys(selected))
        self.on_change = lambda: None
        self.frame = ttk.LabelFrame(parent, text=label, padding=8)
        self.frame.columnconfigure(0, weight=1)
        self.frame.columnconfigure(1, weight=1)
        self.frame.rowconfigure(1, weight=1)
        self.query = tk.StringVar(self.frame)
        self.search = ttk.Entry(self.frame, textvariable=self.query)
        self.search_placeholder = "搜索会话（标题/模型/ID）" if kind == "session" else "搜索模型"
        self.query.set(self.search_placeholder)
        self.search.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 4))
        self.search.bind("<FocusIn>", self._clear_search_placeholder)
        self.search.bind("<FocusOut>", self._restore_search_placeholder)
        ttk.Label(self.frame, text="已选规则").grid(row=0, column=1, sticky="w")
        available_box = ttk.Frame(self.frame)
        chosen_box = ttk.Frame(self.frame)
        available_box.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        chosen_box.grid(row=1, column=1, sticky="nsew")
        for box in (available_box, chosen_box):
            box.columnconfigure(0, weight=1)
            box.rowconfigure(0, weight=1)
        self.available = ttk.Treeview(available_box, show="tree", selectmode="extended", height=6)
        self.chosen = ttk.Treeview(chosen_box, show="tree", selectmode="extended", height=6)
        self.available.grid(row=0, column=0, sticky="nsew")
        self.chosen.grid(row=0, column=0, sticky="nsew")
        self.available_scroll = ttk.Scrollbar(available_box, orient="vertical", command=self.available.yview)
        self.selected_scroll = ttk.Scrollbar(chosen_box, orient="vertical", command=self.chosen.yview)
        self.available.configure(yscrollcommand=self.available_scroll.set)
        self.chosen.configure(yscrollcommand=self.selected_scroll.set)
        self.available_scroll.grid(row=0, column=1, sticky="ns")
        self.selected_scroll.grid(row=0, column=1, sticky="ns")
        actions = ttk.Frame(self.frame)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        ttk.Button(actions, text="加入选中项 →", command=self.add).pack(side="left")
        ttk.Button(actions, text="移除选中项", command=self.remove).pack(side="left", padx=6)
        self.paste = ttk.Entry(actions)
        self.paste.pack(side="left", fill="x", expand=True, padx=(8, 4))
        self.placeholder = "可粘贴会话链接或 ID" if kind == "session" else "可粘贴模型名（逗号或换行分隔）"
        self.paste.insert(0, self.placeholder)
        self.paste.bind("<FocusIn>", self._clear_placeholder)
        self.paste.bind("<FocusOut>", self._restore_placeholder)
        ttk.Button(actions, text="批量加入", command=self.add_pasted).pack(side="right")
        self.query.trace_add("write", lambda *_: self.refresh_available())
        style = ttk.Style(self.frame)
        font_spec = style.lookup("Treeview", "font") or "TkDefaultFont"
        self._label_font = tkfont.Font(root=self.frame, font=font_spec)
        self._pending_label_refresh = set()
        for tree in (self.available, self.chosen):
            tree.bind("<Configure>", self._schedule_label_refresh, add="+")
        self.available.bind("<Double-1>", lambda _event: self.add())
        self.available.bind("<Return>", lambda _event: self.add())
        self.available.bind("<Delete>", lambda _event: self.remove())
        self.chosen.bind("<Delete>", lambda _event: self.remove())
        self.search.bind("<Down>", lambda _event: self._focus_first())
        self.refresh_available()
        self.refresh_selected()

    def _label(self, value, tree=None, pixel_width=None):
        if self.kind == "model":
            return value
        item = next((row for row in self.candidates if row["id"] == value), None)
        if not item:
            return f"未匹配索引 · {self._short_id(value)}"
        metadata = []
        if item.get("model"):
            metadata.append(str(item["model"]))
        date = ""
        if item.get("ts"):
            import datetime
            date = datetime.datetime.fromtimestamp(item["ts"]).strftime("%m-%d")
        short_id = self._short_id(value)
        if pixel_width is None:
            pixel_width = int(tree.column("#0", "width")) if tree is not None else 360
        width = max(24, int(pixel_width) - 22)
        title = str(item.get("title") or "未命名会话")
        separator = "  ·  "

        def compose(details, minimum_title=0):
            tail=separator.join(details)
            measure=self._label_font.measure
            if measure(tail)>width:
                return None
            title_width=width-measure(separator+tail)
            if title_width<minimum_title:
                return None
            clipped=self._ellipsize_middle(title,max(0,title_width))
            return f"{clipped}{separator}{tail}" if clipped else tail

        ending=[date,short_id] if date else [short_id]
        measure=self._label_font.measure
        # At high DPI, yield model text before truncating a short session title.
        title_floor=min(measure(title),measure("\u4f1a\u8bdd\u6807\u9898"))
        label=compose(metadata+ending,minimum_title=title_floor)
        if label is not None:
            return label
        # Model names can be long at high DPI. Preserve a complete date and
        # recognizable ID before spending the entire width on the model.
        if metadata:
            margin=title_floor+measure(separator*2+separator.join(ending))
            budget=max(0,min(int(width*.40),width-margin))
            model=self._ellipsize_middle(metadata[0],budget)
            if model:
                label=compose([model]+ending,minimum_title=title_floor)
                if label is not None:
                    return label
        return compose(ending) or short_id

    def _ellipsize_middle(self, text, pixel_width):
        if self._label_font.measure(text) <= pixel_width:
            return text
        ellipsis = "…"
        if self._label_font.measure(ellipsis) > pixel_width:
            return ""
        for kept in range(len(text) - 1, -1, -1):
            left = (kept + 1) // 2
            right = kept - left
            candidate = text[:left] + ellipsis + (text[-right:] if right else "")
            if self._label_font.measure(candidate) <= pixel_width:
                return candidate
        return ellipsis

    def _schedule_label_refresh(self, event):
        tree = event.widget
        if tree in self._pending_label_refresh:
            return
        self._pending_label_refresh.add(tree)
        tree.after_idle(lambda target=tree: self._refresh_tree_labels(target))

    def _refresh_tree_labels(self, tree):
        self._pending_label_refresh.discard(tree)
        if not tree.winfo_exists():
            return
        for iid in tree.get_children():
            tags = tree.item(iid, "tags")
            if tags:
                text = self._label(tags[0], tree=tree)
                if tree.item(iid, "text") != text:
                    tree.item(iid, text=text)

    def _short_id(self, value):
        identifiers = {row["id"] for row in self.candidates if isinstance(row, dict) and row.get("id")}
        identifiers.update(self.selected)
        size = 8
        while size < len(value) and any(other != value and other.endswith(value[-size:])
                                        for other in identifiers):
            size += 1
        if size > 10:
            tail = value[-8:]
            for head_size in range(1, size-9):
                head = value[:head_size]
                if not any(other != value and other.startswith(head) and other.endswith(tail)
                           for other in identifiers):
                    return head + "\u2026" + tail
        return value[-size:]

    def _clear_search_placeholder(self, _event=None):
        if self.query.get() == self.search_placeholder:
            self.query.set("")

    def _restore_search_placeholder(self, _event=None):
        if not self.query.get().strip():
            self.query.set(self.search_placeholder)

    def refresh_available(self):
        self.available.delete(*self.available.get_children())
        query = "" if self.query.get() == self.search_placeholder else self.query.get()
        matches = filter_candidates(self.candidates, query, self.kind)
        for index, item in enumerate(matches):
            value = item["id"] if self.kind == "session" else item
            if value in self.selected:
                continue
            self.available.insert("", "end", iid=f"candidate_{index}",
                                  text=self._label(value, tree=self.available), tags=(value,))

    def refresh_selected(self):
        self.chosen.delete(*self.chosen.get_children())
        for index, value in enumerate(self.selected):
            self.chosen.insert("", "end", iid=f"selected_{index}",
                               text=self._label(value, tree=self.chosen), tags=(value,))

    def _focus_first(self):
        rows = self.available.get_children()
        if rows:
            self.available.focus(rows[0])
            self.available.selection_set(rows[0])
            self.available.focus_set()
        return "break"

    def add_values(self, values):
        known = set(self.selected)
        for value in values:
            if value not in known:
                self.selected.append(value)
                known.add(value)
        self.refresh_available()
        self.refresh_selected()
        self.on_change()

    def add(self):
        values = [self.available.item(iid, "tags")[0] for iid in self.available.selection()]
        self.add_values(values)

    def remove(self):
        iids = set(self.chosen.selection())
        values = {self.chosen.item(iid, "tags")[0] for iid in iids}
        if values:
            self.selected = [value for value in self.selected if value not in values]
            self.refresh_available()
            self.refresh_selected()
            self.on_change()

    def add_pasted(self):
        raw = self.paste.get().strip()
        if not raw or raw == self.placeholder:
            return
        if self.kind == "session":
            values = parse_session_paste(raw)
        else:
            values = [part.strip() for line in raw.splitlines() for part in line.split(",") if part.strip()]
        self.add_values(values)
        self.paste.delete(0, "end")

    def _clear_placeholder(self, _event=None):
        if self.paste.get() == self.placeholder:
            self.paste.delete(0, "end")

    def _restore_placeholder(self, _event=None):
        if not self.paste.get().strip():
            self.paste.insert(0, self.placeholder)


def open_rules(root, store, wake, row=None):
    """Open the searchable continuation-rule editor without reading conversation bodies."""
    window = tk.Toplevel(root)
    window.withdraw()
    window.title("自动续作范围")
    # The picker area can shrink and scroll so the action row stays reachable on short screens.
    window.minsize(700, 560)
    window.columnconfigure(0, weight=1)
    window.rowconfigure(1, weight=1)

    top = ttk.Frame(window, padding=(12, 10, 12, 4))
    top.grid(row=0, column=0, sticky="ew")
    top.columnconfigure(0, weight=1)
    intro=ttk.Label(top,text="从当前账号的本地会话索引和已缓存模型中搜索；不读取对话正文。排除规则优先。",
                    wraplength=770,justify="left")
    intro.grid(row=0,column=0,sticky="ew")
    wrap_to(intro,top,padding=26)
    only = tk.BooleanVar(window, bool(store.get("only_listed")))
    ttk.Checkbutton(top, text="只续作允许列表中的会话", variable=only).grid(row=1, column=0, sticky="w", pady=(6, 0))

    notebook = ttk.Notebook(window)
    notebook.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
    indexed = session_candidates(store)
    models = model_candidates(store)
    excluded_threads = _RulePicker(notebook, kind="session", candidates=indexed,
                                   selected=store.get("skip_threads") or [], label="禁止自动续作的会话")
    excluded_models = _RulePicker(notebook, kind="model", candidates=models,
                                  selected=store.get("skip_models") or [], label="禁止自动续作的模型")
    allowed_threads = _RulePicker(notebook, kind="session", candidates=indexed,
                                  selected=store.get("allow_threads") or [], label="只允许续作的会话")
    for title, picker in (("排除会话", excluded_threads), ("排除模型", excluded_models), ("允许会话", allowed_threads)):
        notebook.add(picker.frame, text=title)

    impact = tk.StringVar(window)
    preview = ttk.Label(window, textvariable=impact, padding=(12, 6), wraplength=780, justify="left")
    preview.grid(row=2, column=0, sticky="ew")
    wrap_to(preview,window,padding=26)

    def preview_impact(*_):
        excluded = len(excluded_threads.selected) + len(excluded_models.selected)
        if only.get():
            if allowed_threads.selected:
                effect = f"只允许列表启用：{len(allowed_threads.selected)} 个会话可进入后续检查；排除规则优先。"
            else:
                effect = "警示：允许列表为空，勾选后将禁用全部自动续作。"
        else:
            effect = "只允许列表关闭；仍按排除的会话和模型过滤。"
        impact.set(f"保存影响预览：排除 {len(excluded_threads.selected)} 个会话、{len(excluded_models.selected)} 个模型。{effect}")

    for picker in (excluded_threads, excluded_models, allowed_threads):
        picker.on_change = preview_impact
    only.trace_add("write", preview_impact)
    preview_impact()

    if isinstance(row, dict):
        actions = ttk.Frame(window, padding=(12, 0))
        actions.grid(row=3, column=0, sticky="ew")
        thread_id = row.get("thread_id")
        if isinstance(thread_id, str) and thread_id.strip():
            ttk.Button(actions, text="排除当前会话", command=lambda: excluded_threads.add_values(parse(thread_id))).pack(side="left", padx=(0, 6))
            ttk.Button(actions, text="添加当前会话到允许列表", command=lambda: allowed_threads.add_values(parse(thread_id))).pack(side="left", padx=(0, 6))
        model = row.get("model")
        if isinstance(model, str) and model.strip():
            ttk.Button(actions, text="加入当前任务模型", command=lambda: excluded_models.add_values([model.strip()])).pack(side="left")

    buttons = ttk.Frame(window, padding=(12, 4, 12, 10))
    buttons.grid(row=4, column=0, sticky="ew")
    buttons.columnconfigure(0, weight=1)

    def save():
        try:
            skip_threads = parse("\n".join(excluded_threads.selected))
            allow_threads = parse("\n".join(allowed_threads.selected))
            skip_models = list(excluded_models.selected)
            if only.get() and not allow_threads:
                if not messagebox.askokcancel("确认禁用自动续作",
                        "只允许列表已勾选且为空；保存后将禁用全部会话的自动续作。仍要保存吗？",
                        default="cancel", parent=window):
                    return
            rules = dict(skip_threads=skip_threads, skip_models=skip_models,
                         allow_threads=allow_threads, only_listed=only.get())
            if store.get("recovery") and any(store.get(key) != value for key, value in rules.items()):
                if not messagebox.askokcancel("变更续作范围",
                        "变更会影响已等待的任务。放开的原会话可能立即按原权限自动续作，确认保存？",
                        default="cancel", parent=window):
                    return
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=window)
            return
        try:
            store.set(**rules)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=window)
            return
        try:
            wake()
        except Exception as exc:
            messagebox.showwarning("规则已保存", f"规则已保存，但通知任务刷新时出错。\n{exc}", parent=window)
            return
        window.destroy()

    ttk.Button(buttons, text="取消", command=window.destroy).pack(side="right", padx=(8, 0))
    ttk.Button(buttons, text="保存", style="Primary.TButton", command=save).pack(side="right")
    window.bind("<Escape>", lambda _event: window.destroy())
    window.transient(root)
    show_centered(window,root,(820,730))
    window.grab_set()
    window.focus_set()
    return window
