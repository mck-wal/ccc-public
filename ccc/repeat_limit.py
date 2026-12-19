from tkinter import ttk


def parse(value):
    if not isinstance(value,str):
        raise ValueError("期数格式无效")
    value = value.strip()
    if not value or value == "0":
        return 0
    if len(value)<=4 and value.isascii() and value.isdigit():
        number = int(value)
        if 1 <= number <= 9999:
            return number
    raise ValueError("请输入 1 到 9999 的整数，或留空/输入 0 表示不限")


def build(parent, pattern_var, remaining=0):
    entry = ttk.Entry(parent, width=5)
    entry.insert(0, str(remaining) if remaining else "")
    entry.pack(side="right")
    ttk.Label(parent, text="期数（含本期）").pack(side="right")

    def update_state(*_):
        entry.configure(state="disabled" if pattern_var.get() == "仅一次" else "normal")

    pattern_var.trace_add("write", update_state)
    update_state()

    def collect():
        return 0 if pattern_var.get() == "仅一次" else parse(entry.get())

    return collect
