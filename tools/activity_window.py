"""«فعالیت ابزارها و فایل‌ها» — a read-only activity window fed by the JSONL log.

Shows, live, which tool the local model called, which file it touched and from
which absolute path, how long it took and whether it succeeded. It is a separate
window on purpose: the control panel stays as it is.

Run:  python tools/activity_window.py
Log:  logs/tool_events.jsonl  (written by assistant_sandbox/activity.py)
"""
import json
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG = PROJECT_ROOT / "logs" / "tool_events.jsonl"
LOG_FILE = Path(os.environ.get("SHERKAT_ACTIVITY_LOG", str(DEFAULT_LOG)))

REFRESH_MS = 700
MAX_ROWS = 800
ROW_COLUMNS = ("time", "tool", "path", "ms", "ok", "summary")
HEADINGS = {
    "time": "زمان",
    "tool": "ابزار",
    "path": "مسیر فایل",
    "ms": "مدت (ms)",
    "ok": "وضعیت",
    "summary": "خلاصهٔ نتیجه",
}
WIDTHS = {"time": 85, "tool": 120, "path": 390, "ms": 75, "ok": 70, "summary": 360}


def parse_line(line: str):
    line = line.strip()
    if not line:
        return None
    try:
        event = json.loads(line)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


class ActivityWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.position = 0
        self.paused = False
        self.counts = {"total": 0, "errors": 0}
        self.events = []
        self._partial = ""

        root.title("فعالیت ابزارها و فایل‌ها")
        root.geometry("1180x620+120+80")
        root.minsize(860, 420)

        self._build()
        self._read_new_lines()
        self._schedule()

    # ------------------------------------------------------------------ UI
    def _build(self):
        header = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        header.pack(fill="x")

        ttk.Label(header, text="لاگ:", font=("Segoe UI", 9, "bold")).pack(side="right")
        self.path_var = tk.StringVar(value=str(LOG_FILE))
        ttk.Label(header, textvariable=self.path_var, foreground="#555").pack(
            side="right", padx=(4, 16))

        self.status_var = tk.StringVar(value="در حال خواندن…")
        ttk.Label(header, textvariable=self.status_var, font=("Segoe UI", 9, "bold")
                  ).pack(side="left")

        toolbar = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        toolbar.pack(fill="x")

        self.pause_btn = ttk.Button(toolbar, text="توقف", width=10, command=self.toggle_pause)
        self.pause_btn.pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="پاک‌کردن نمایش", width=14,
                   command=self.clear_view).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="بازخوانی از ابتدا", width=16,
                   command=self.reload_from_start).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="بازکردن پوشهٔ لاگ", width=18,
                   command=self.open_log_folder).pack(side="left", padx=(0, 12))

        self.errors_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(toolbar, text="فقط خطاها", variable=self.errors_only,
                        command=self.rebuild).pack(side="left", padx=(0, 12))

        ttk.Label(toolbar, text="جست‌وجو:").pack(side="left")
        self.filter_var = tk.StringVar()
        entry = ttk.Entry(toolbar, textvariable=self.filter_var, width=28)
        entry.pack(side="left", padx=(4, 0))
        entry.bind("<KeyRelease>", lambda _event: self.rebuild())

        body = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        body.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(body, columns=ROW_COLUMNS, show="headings", height=18)
        for column in ROW_COLUMNS:
            self.tree.heading(column, text=HEADINGS[column])
            self.tree.column(column, width=WIDTHS[column],
                             anchor="center" if column in ("time", "ms", "ok") else "w",
                             stretch=column in ("path", "summary"))
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("error", foreground="#b00020")
        self.tree.tag_configure("tool", foreground="#123d6b")
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self.show_detail())

        detail_frame = ttk.LabelFrame(self.root, text="جزئیات فراخوانی", padding=6)
        detail_frame.pack(fill="x", padx=10, pady=(0, 8))
        self.detail = tk.Text(detail_frame, height=6, wrap="none",
                              font=("Consolas", 9), bg="#101418", fg="#d8dde3")
        self.detail.pack(fill="both", expand=True)
        self.detail.configure(state="disabled")

    # ------------------------------------------------------------- reading
    def _read_new_lines(self):
        """Append any complete new lines from the log to the table."""
        try:
            if not LOG_FILE.exists():
                return
            size = LOG_FILE.stat().st_size
            if size < self.position:      # file truncated or rotated
                self.position = 0
                self._partial = ""
            if size == self.position:
                return
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as handle:
                handle.seek(self.position)
                chunk = handle.read()
                self.position = handle.tell()
        except OSError as exc:
            self.status_var.set(f"خواندن لاگ ناموفق بود: {exc}")
            return
        # A half-written line (writer still busy) is kept for the next pass
        # instead of being thrown away.
        chunk = self._partial + chunk
        lines = chunk.split("\n")
        self._partial = lines.pop() if lines else ""
        for line in lines:
            event = parse_line(line)
            if event is not None:
                self.add_event(event)

    def reload_from_start(self):
        """Re-read the whole file (useful if the window was opened late)."""
        self.position = 0
        self._partial = ""
        self.events = []
        self.counts = {"total": 0, "errors": 0}
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._read_new_lines()
        self.update_status()

    def add_event(self, event: dict):
        self.events.append(event)
        self.counts["total"] += 1
        if not event.get("ok", True):
            self.counts["errors"] += 1
        if self.matches(event):
            self._insert(event)
        self.update_status()

    def matches(self, event: dict) -> bool:
        if self.errors_only.get() and event.get("ok", True):
            return False
        needle = self.filter_var.get().strip().lower()
        if not needle:
            return True
        haystack = " ".join([
            str(event.get("tool", "")),
            " ".join(event.get("paths") or []),
            json.dumps(event.get("args") or {}, ensure_ascii=False),
            str(event.get("summary", "")),
        ]).lower()
        return needle in haystack

    def _insert(self, event: dict):
        paths = event.get("paths") or []
        first_path = paths[0] if paths else self._args_hint(event)
        ok = event.get("ok", True)
        self.tree.insert("", "end", values=(
            str(event.get("ts", ""))[-8:],
            event.get("tool", ""),
            first_path,
            event.get("ms", ""),
            "موفق" if ok else "خطا",
            self._short(event.get("summary", ""), 140),
        ), tags=() if ok else ("error",))
        children = self.tree.get_children()
        if len(children) > MAX_ROWS:
            self.tree.delete(*children[:len(children) - MAX_ROWS])

    @staticmethod
    def _args_hint(event: dict) -> str:
        args = event.get("args") or {}
        for key in ("query", "sheet", "text", "topic", "content"):
            if args.get(key):
                return f"{key}={ActivityWindow._short(args[key], 60)}"
        return ""

    @staticmethod
    def _short(text, limit: int) -> str:
        text = str(text).replace("\n", " ")
        return text if len(text) <= limit else text[:limit] + "…"

    def rebuild(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for event in self.events:
            if self.matches(event):
                self._insert(event)
        self.update_status()

    def update_status(self):
        paused = "  ⏸ متوقف" if self.paused else ""
        if self.counts["total"] == 0:
            self.status_var.set(
                "هنوز رویدادی ثبت نشده — به‌محض اینکه مدل ابزاری را صدا بزند "
                f"اینجا می‌آید (فایل: {LOG_FILE.name}){paused}")
            return
        self.status_var.set(
            f"{self.counts['total']} رویداد | {self.counts['errors']} خطا | "
            f"{len(self.tree.get_children())} ردیف نمایش‌داده‌شده{paused}")

    # ------------------------------------------------------------- actions
    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.configure(text="ادامه" if self.paused else "توقف")
        self.update_status()

    def clear_view(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.events = []
        self.counts = {"total": 0, "errors": 0}
        # Keep the read position: only the view is cleared, not the log file.
        self.update_status()

    def open_log_folder(self):
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            os.startfile(LOG_FILE.parent)  # type: ignore[attr-defined]
        except Exception as exc:
            self.status_var.set(f"بازکردن پوشه ممکن نشد: {exc}")

    def show_detail(self):
        selection = self.tree.selection()
        if not selection:
            return
        values = self.tree.item(selection[0], "values")
        if not values:
            return
        # Find the event that produced this row (newest matching time + tool).
        target_time, target_tool = values[0], values[1]
        for event in reversed(self.events):
            if str(event.get("ts", ""))[-8:] == target_time and event.get("tool") == target_tool:
                self.detail.configure(state="normal")
                self.detail.delete("1.0", "end")
                self.detail.insert("1.0", json.dumps(event, ensure_ascii=False, indent=2))
                self.detail.configure(state="disabled")
                return

    def _schedule(self):
        def tick():
            if not self.paused:
                self._read_new_lines()
            self.root.after(REFRESH_MS, tick)

        self.root.after(REFRESH_MS, tick)


def main():
    root = tk.Tk()
    ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    ActivityWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
