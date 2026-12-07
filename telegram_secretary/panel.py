r"""Control panel for the Telegram secretary (Tkinter).

Closing the window stops the bot process, as requested: the panel owns the bot
lifecycle, so there is never a stray bot running after the window is gone.

Run:  python panel.py
"""
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import supervisor

BASE = Path(__file__).resolve().parent
LOG_PATH = BASE / "panel_bot.log"

def load_model_profiles():
    """Read the available model profiles from assistant_sandbox/config.py.

    Keeps the panel in sync with the single source of truth instead of a
    hard-coded list that drifts every time a profile is added.
    """
    import sys
    project_root = Path(__file__).resolve().parent.parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    try:
        from assistant_sandbox import config as agent_config
        merged = agent_config.load()
    except Exception as exc:
        # No invented fallback profile: without settings there is no known model.
        print(f"[panel] could not read config.py: {exc}")
        return []

    profiles = []
    for key in sorted(merged.get("models", {})):
        profile = merged["models"][key]
        name = profile.get("name", "?")
        notes = []
        think = profile.get("think")
        if think is False:
            notes.append("thinking=off")
        elif think is True:
            notes.append("thinking=ON (slow)")
        if profile.get("num_ctx"):
            notes.append(f"ctx={profile['num_ctx']}")
        risky = bool(profile.get("risky"))
        marker = "  \u26a0 GPU→CPU" if risky else ""
        label = f"{key}  ->  {name}" + (f"  ({', '.join(notes)})" if notes else "") + marker
        profiles.append((key, label, name, profile.get("description", ""), risky))
    return profiles


MODEL_PROFILES = load_model_profiles()


class Panel:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.bot = supervisor.BotProcess()
        self.log_queue = queue.Queue()
        self._log_pos = 0
        self._after_ids = set()
        self._closing = False
        self._error_state = ""
        self._busy = False

        root.title("Telegram Secretary - Control Panel")
        root.geometry("720x700+40+40")
        root.minsize(660, 600)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self._build()
        self._load_config()
        self._refresh_models_label()
        self._start_log_tail()
        self._after(500, self._refresh_state)

    def _after(self, ms, func):
        """Schedule a callback and remember its id so close() can cancel it."""
        ident = self.root.after(ms, func)
        self._after_ids.add(ident)
        return ident

    def _cancel_afters(self):
        for ident in list(self._after_ids):
            try:
                self.root.after_cancel(ident)
            except Exception:
                pass
        self._after_ids.clear()

    # ------------------------------------------------------------------ UI
    def _build(self):
        pad = {"padx": 10, "pady": 6}

        status = ttk.LabelFrame(self.root, text="Status")
        status.pack(fill="x", **pad)
        self.status_var = tk.StringVar(value="stopped")
        self.status_label = tk.Label(status, textvariable=self.status_var,
                                     font=("Segoe UI", 11, "bold"), fg="#c0392b")
        self.status_label.pack(anchor="w", padx=10, pady=(8, 2))
        self.info_var = tk.StringVar(value="")
        ttk.Label(status, textvariable=self.info_var).pack(anchor="w", padx=10, pady=(0, 8))

        buttons = ttk.Frame(self.root)
        buttons.pack(fill="x", **pad)
        self.start_btn = ttk.Button(buttons, text="Start", command=self.on_start, width=14)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ttk.Button(buttons, text="Stop", command=self.on_stop, width=14)
        self.stop_btn.pack(side="left", padx=(0, 8))
        self.check_btn = ttk.Button(buttons, text="Test model", command=self.on_check, width=14)
        self.check_btn.pack(side="left")

        # Unloading is a separate action: it frees RAM/VRAM but does NOT touch
        # the bot process, so it gets its own clearly-labelled row.
        memory_row = ttk.LabelFrame(self.root, text="Model memory (works with the bot stopped or running)")
        memory_row.pack(fill="x", **pad)
        self.unload_btn = ttk.Button(memory_row, text="Unload model", command=self.on_unload, width=16)
        self.unload_btn.pack(side="left", padx=(10, 12), pady=8)
        self.models_var = tk.StringVar(value="…")
        ttk.Label(memory_row, textvariable=self.models_var, foreground="#3a3a3a").pack(side="left")

        settings = ttk.LabelFrame(self.root, text="Settings")
        settings.pack(fill="x", **pad)

        ttk.Label(settings, text="Bot token:").grid(row=0, column=0, sticky="w", padx=10, pady=6)
        self.token_var = tk.StringVar()
        self.token_entry = ttk.Entry(settings, textvariable=self.token_var, show="*", width=52)
        self.token_entry.grid(row=0, column=1, sticky="we", pady=6)
        self.show_token = tk.BooleanVar(value=False)
        ttk.Checkbutton(settings, text="show", variable=self.show_token,
                        command=self._toggle_token).grid(row=0, column=2, padx=8)

        ttk.Label(settings, text="Admin chat id:").grid(row=1, column=0, sticky="w", padx=10, pady=6)
        self.admin_var = tk.StringVar()
        ttk.Entry(settings, textvariable=self.admin_var, width=52).grid(row=1, column=1, sticky="we", pady=6)

        ttk.Label(settings, text="Model profile:").grid(row=2, column=0, sticky="w", padx=10, pady=6)
        self.model_var = tk.StringVar()
        self.model_box = ttk.Combobox(settings, textvariable=self.model_var, state="readonly",
                                      values=[item[1] for item in MODEL_PROFILES], width=52)
        self.model_box.grid(row=2, column=1, sticky="we", pady=(6, 0))
        self.model_hint = tk.Label(settings, text="", anchor="w",
                                   font=("Segoe UI", 8), foreground="#666666")
        self.model_hint.grid(row=3, column=1, sticky="we", pady=(0, 6))
        self.model_box.bind("<<ComboboxSelected>>", lambda _e: self._update_model_colour())
        # The popdown list is filled lazily; re-colour it each time it opens.
        self.model_box.bind("<Button-1>", lambda _e: self.root.after(30, self._colour_model_list), add="+")
        self.model_box.bind("<Down>", lambda _e: self.root.after(30, self._colour_model_list), add="+")

        save_row = ttk.Frame(settings)
        save_row.grid(row=4, column=0, columnspan=3, sticky="we", padx=10, pady=(4, 10))
        self.save_btn = ttk.Button(save_row, text="Save and restart", command=self.on_save)
        self.save_btn.pack(side="left")
        ttk.Label(save_row, text="  (writes config.env, then restarts the bot)",
                  foreground="#666").pack(side="left")

        settings.columnconfigure(1, weight=1)

        log_frame = ttk.LabelFrame(self.root, text="Live log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_frame, height=14, wrap="none", state="disabled",
                                font=("Consolas", 9), bg="#111", fg="#d0d0d0")
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _toggle_token(self):
        self.token_entry.configure(show="" if self.show_token.get() else "*")

    # ---------------------------------------------------------- model colours
    RISKY_BG = "#ffd6d6"
    RISKY_FG = "#a00000"
    NORMAL_FG = "#000000"

    def _selected_is_risky(self) -> bool:
        choice = self.model_var.get()
        return any(item[1] == choice and item[4] for item in MODEL_PROFILES)

    def _update_model_colour(self):
        """Make the selected profile red when it is a known-slow one."""
        risky = self._selected_is_risky()
        try:
            if risky:
                self.model_box.configure(foreground=self.RISKY_FG)
                self.model_hint.configure(
                    text="\u26a0 This profile runs mostly on the CPU (very slow).",
                    foreground=self.RISKY_FG)
            else:
                self.model_box.configure(foreground=self.NORMAL_FG)
                self.model_hint.configure(text="", foreground="#666666")
        except tk.TclError:
            pass

    def _colour_model_list(self):
        """Paint the dropdown rows: red for risky profiles.

        The popdown list is only populated when it is first opened, so this is
        also re-called on <Button-1> and after the dropdown is built.
        """
        try:
            popdown = self.root.tk.call("ttk::combobox::PopdownWindow", self.model_box)
            listbox = f"{popdown}.f.l"
            size = int(self.root.tk.call(listbox, "size"))
            for index in range(min(size, len(MODEL_PROFILES))):
                item = MODEL_PROFILES[index]
                if item[4]:
                    self.root.tk.call(listbox, "itemconfigure", index,
                                      "-background", self.RISKY_BG,
                                      "-foreground", self.RISKY_FG)
                else:
                    self.root.tk.call(listbox, "itemconfigure", index,
                                      "-background", "white",
                                      "-foreground", self.NORMAL_FG)
            return size
        except tk.TclError:
            return 0

    # -------------------------------------------------------------- config
    def _load_config(self):
        cfg = supervisor.read_config()
        self.token_var.set(cfg.get("TELEGRAM_BOT_TOKEN", ""))
        self.admin_var.set(cfg.get("ADMIN_CHAT_ID", "0"))
        current = cfg.get("OLLAMA_MODEL", "").strip()
        if not current:
            try:
                import sys
                project_root = Path(__file__).resolve().parent.parent
                if str(project_root) not in sys.path:
                    sys.path.insert(0, str(project_root))
                from assistant_sandbox import config as agent_config
                current = agent_config.resolve("assistant")["name"]
            except Exception as exc:
                # Never assume a model name: report it and leave the box empty.
                self._append_log(f"[panel] could not read a model name from settings: {exc}")
                current = ""
        self.model_var.set(self._model_choice(current))
        self._update_model_colour()

    def _model_choice(self, model_name: str) -> str:
        """Map a model name back to its combobox label."""
        for key, label, name, _, _risky in MODEL_PROFILES:
            if name == model_name:
                return label
        return MODEL_PROFILES[0][1] if MODEL_PROFILES else ""

    def _selected_model_name(self) -> str:
        choice = self.model_var.get()
        for key, label, name, _, _risky in MODEL_PROFILES:
            if label == choice:
                return name
        return MODEL_PROFILES[0][2] if MODEL_PROFILES else ""

    # -------------------------------------------------------------- workers
    def _run_bg(self, work, done=None, busy_text=""):
        """Run blocking Ollama/process work off the UI thread.

        Model unload and load can take tens of seconds; blocking Tk would look
        like a frozen window. `done` is called back on the UI thread.
        """
        if self._busy:
            return
        self._busy = True
        if busy_text:
            self.status_var.set(busy_text)
        self._set_controls(False)

        def runner():
            try:
                result = work()
            except Exception as exc:
                result = ("__error__", str(exc) or type(exc).__name__)
            self.root.after(0, lambda: self._finish_bg(result, done))

        threading.Thread(target=runner, daemon=True).start()

    def _finish_bg(self, result, done):
        self._busy = False
        if not self._closing:
            self._set_controls(True)
        if isinstance(result, tuple) and result and result[0] == "__error__":
            self._append_log(f"[panel] error: {result[1]}")
            messagebox.showerror("Error", result[1])
        elif done:
            try:
                done(result)
            except Exception as exc:
                self._append_log(f"[panel] error: {exc}")
                messagebox.showerror("Error", str(exc))
        self._refresh_state()

    def _set_controls(self, enabled: bool):
        for button in (self.start_btn, self.stop_btn, self.check_btn,
                       self.unload_btn, self.save_btn):
            try:
                button.state(["!disabled"] if enabled else ["disabled"])
            except Exception:
                pass

    def _log_lines(self, message, prefix="[panel] "):
        for line in str(message).splitlines():
            self._append_log(prefix + line)

    def _refresh_models_label(self):
        """Show which models are resident right now (one cheap /api/ps call)."""
        if not hasattr(self, "models_var"):
            return
        try:
            ok, models = supervisor.loaded_models()
        except Exception as exc:
            self.models_var.set(f"وضعیت Ollama خوانده نشد: {exc}")
            return
        if not ok:
            self.models_var.set(f"Ollama: {models}")
            return
        if not models:
            self.models_var.set("هیچ مدلی در حافظه نیست — RAM/VRAM آزاد است")
            return
        parts = [f"{m['name']} ({m['size'] // (1024 ** 2)} MB، {m['processor']})"
                 for m in models]
        self.models_var.set("در حافظه: " + " | ".join(parts))

    # -------------------------------------------------------------- actions
    def on_start(self):
        """Verify Ollama and the model first, then start the bot."""
        model = supervisor.resolve_model_name()
        if not model:
            messagebox.showerror("No model configured",
                                 "هیچ مدلی در تنظیمات پیدا نشد.\n"
                                 "یک پروفایل انتخاب کنید و Save and restart بزنید.")
            return
        self._append_log(f"[panel] checking Ollama and model '{model}' ...")

        def work():
            return supervisor.check_model(model)

        def done(result):
            ok, msg = result
            self._log_lines(msg)
            if not ok:
                self._error_state = "NOT READY - model unavailable"
                messagebox.showerror("Not ready - bot not started", msg)
                return
            self._error_state = ""
            started, start_msg = self.bot.start(LOG_PATH)
            self._append_log(f"[panel] {start_msg}")
            if not started:
                messagebox.showerror("Cannot start", start_msg)
            self._refresh_models_label()

        self._run_bg(work, done, f"checking '{model}' ...")

    def on_check(self):
        """Manual readiness check without starting the bot."""
        model = supervisor.resolve_model_name()
        if not model:
            messagebox.showerror("No model configured", "هیچ مدلی در تنظیمات پیدا نشد.")
            return
        self._append_log(f"[panel] checking '{model}' ...")

        def work():
            return supervisor.check_model(model)

        def done(result):
            ok, msg = result
            self._log_lines(msg)
            if ok:
                messagebox.showinfo("Ready", msg)
            else:
                messagebox.showerror("Not ready", msg)

        self._run_bg(work, done, f"testing '{model}' ...")

    def on_unload(self):
        """Free one model from Ollama memory. Independent of Start/Stop."""
        model = self._selected_model_name() or supervisor.resolve_model_name()
        if not model:
            messagebox.showerror("No model configured", "هیچ مدلی برای تخلیه مشخص نیست.")
            return
        self._append_log(f"[panel] unloading '{model}' ...")

        def work():
            return supervisor.unload_model(model)

        def done(result):
            ok, msg = result
            self._log_lines(msg)
            if ok:
                messagebox.showinfo("Unload model", msg)
            else:
                messagebox.showerror("Unload model", msg)
            self._refresh_models_label()

        self._run_bg(work, done, f"unloading '{model}' ...")

    def on_stop(self):
        """Stop the bot process ONLY. The model stays in Ollama memory."""
        ok, msg = self.bot.stop()
        self._append_log(f"[panel] {msg}")
        if ok:
            self._append_log("[panel] model kept in memory; "
                             "use 'Unload model' to free RAM/VRAM")
        else:
            messagebox.showerror("Cannot stop", msg)
        self._refresh_models_label()
        self._refresh_state()

    def on_save(self):
        """Write settings; when the model changes, swap it in a safe order."""
        token = self.token_var.get().strip()
        admin = self.admin_var.get().strip()
        if ":" not in token:
            messagebox.showerror("Invalid token", "A bot token looks like 123456:ABC-DEF...")
            return
        if not admin.lstrip("-").isdigit():
            messagebox.showerror("Invalid admin id", "The admin chat id must be a number.")
            return

        new_model = self._selected_model_name()
        old_model = supervisor.resolve_model_name()
        was_running = self.bot.running
        changed = bool(new_model) and supervisor._norm_model(new_model) != supervisor._norm_model(old_model)

        def work():
            lines = []
            if was_running:
                ok, msg = self.bot.stop()
                lines.append(msg)
                if not ok:
                    return False, lines, "ربات متوقف نشد؛ هیچ تغییری اعمال نشد."
            if changed:
                ok, msg = supervisor.unload_model(old_model)
                lines.append(msg)
                if not ok:
                    if was_running:
                        _, restart_msg = self.bot.start(LOG_PATH)
                        lines.append("rollback: " + restart_msg)
                    return False, lines, "مدل قبلی تخلیه نشد؛ تنظیمات تغییر نکرد."
            try:
                supervisor.write_config({
                    "TELEGRAM_BOT_TOKEN": token,
                    "ADMIN_CHAT_ID": admin,
                    "OLLAMA_MODEL": new_model,
                })
                lines.append("config.env saved")
            except Exception as exc:
                return False, lines, f"نوشتن config.env ناموفق بود: {exc}"
            if changed:
                ok, msg = supervisor.load_model(new_model)
                lines.append(msg)
                if not ok:
                    return False, lines, "مدل جدید لود نشد؛ ربات متوقف مانده است."
            if was_running:
                ok, msg = self.bot.start(LOG_PATH)
                lines.append(msg)
                if not ok:
                    return False, lines, "ربات با تنظیمات جدید بالا نیامد."
            return True, lines, ""

        def done(result):
            ok, lines, error = result
            for line in lines:
                self._append_log(f"[panel] {line}")
            if ok:
                messagebox.showinfo("Saved", "تنظیمات ذخیره شد.\n\n" + "\n".join(lines))
            else:
                messagebox.showerror("Model change failed", f"{error}\n\n" + "\n".join(lines))
            self._refresh_models_label()

        self._run_bg(work, done, "applying settings ...")

    # ------------------------------------------------------------- lifecycle
    def _refresh_state(self):
        if self._busy:
            # A background action owns the buttons and the status text.
            if not self._closing:
                self._after(700, self._refresh_state)
            return
        if self.bot.running:
            self.status_var.set(f"RUNNING  (PID {self.bot.pid})")
            self.status_label.configure(fg="#1e8449")
            self.info_var.set(f"admin={self.admin_var.get()} | model={self._selected_model_name()}")
            self.start_btn.state(["disabled"])
            self.stop_btn.state(["!disabled"])
        elif self._error_state:
            self.status_var.set(self._error_state)
            self.status_label.configure(fg="#c0392b")
            self.info_var.set("Press 'Test model' to check Ollama, or see the log.")
            self.start_btn.state(["!disabled"])
            self.stop_btn.state(["disabled"])
        else:
            self.status_var.set("STOPPED")
            self.status_label.configure(fg="#c0392b")
            self.info_var.set("The bot is not running.")
            self.start_btn.state(["!disabled"])
            self.stop_btn.state(["disabled"])
        if self._closing:
            return
        self._after(700, self._refresh_state)

    def _start_log_tail(self):
        """Poll the log file in a thread and push lines to the UI queue."""
        def worker():
            while True:
                try:
                    if LOG_PATH.exists():
                        size = LOG_PATH.stat().st_size
                        if size < self._log_pos:
                            self._log_pos = 0
                        if size > self._log_pos:
                            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
                                fh.seek(self._log_pos)
                                chunk = fh.read()
                                self._log_pos = fh.tell()
                            for line in chunk.splitlines():
                                self.log_queue.put(line)
                except Exception:
                    pass
                threading.Event().wait(0.6)

        threading.Thread(target=worker, daemon=True).start()
        self._after(300, self._drain_log)

    def _drain_log(self):
        try:
            while True:
                line = self.log_queue.get_nowait()
                self._append_log(line)
        except queue.Empty:
            pass
        if self._closing:
            return
        self._after(250, self._drain_log)

    def _append_log(self, line: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def on_close(self):
        """Closing the window stops the bot process, by design.

        The model is deliberately left in Ollama memory: closing the panel is
        not a request to free RAM/VRAM. Use 'Unload model' for that.
        """
        if self.bot.running:
            answer = messagebox.askyesno(
                "Stop the bot?",
                "Closing this window will stop the Telegram bot.\n\n"
                "The model stays loaded in Ollama (use 'Unload model' to free it).\n\n"
                "Continue?")
            if not answer:
                return
            ok, msg = self.bot.stop()
            self._append_log(f"[panel] {msg}")
            if not ok:
                messagebox.showerror("Cannot stop", msg)
                return
        self._closing = True
        self._cancel_afters()
        self.root.destroy()


def main():
    root = tk.Tk()
    Panel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
