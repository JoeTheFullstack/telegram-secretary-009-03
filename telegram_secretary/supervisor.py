"""Start/stop supervisor for the Telegram bot process.

The GUI must never `import bot`: a token change only takes effect in a NEW
process. This module owns the child process so the panel can start it, stop it,
and restart it safely.
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROJECT_ROOT = BASE.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from assistant_sandbox import netenv  # noqa: E402,F401  (localhost must bypass proxies)
BOT_SCRIPT = BASE / "bot.py"
CONFIG_ENV = BASE / "config.env"


def read_config() -> dict:
    """Parse config.env into a dict (comments ignored)."""
    cfg = {}
    if not CONFIG_ENV.exists():
        return cfg
    for line in CONFIG_ENV.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        cfg[key.strip()] = value.strip().strip('"')
    return cfg


def write_config(values: dict) -> None:
    """Rewrite config.env atomically, preserving comments and unknown keys."""
    lines = []
    if CONFIG_ENV.exists():
        lines = CONFIG_ENV.read_text(encoding="utf-8-sig").splitlines()
    handled = set()
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in values:
                out.append(f"{key}={values[key]}")
                handled.add(key)
                continue
        out.append(line)
    for key, value in values.items():
        if key not in handled:
            out.append(f"{key}={value}")
    tmp = CONFIG_ENV.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_ENV)


class BotProcess:
    """Owns one bot.py child process."""

    def __init__(self):
        self.proc = None
        self._log_file = None

    # ---------------------------------------------------------------- state
    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self):
        return self.proc.pid if self.running else None

    # ---------------------------------------------------------------- start
    def start(self, log_path: Path) -> tuple:
        """Start the bot. Returns (ok, message)."""
        if self.running:
            return False, f"Already running (PID {self.pid})."
        if not BOT_SCRIPT.exists():
            return False, f"bot.py not found: {BOT_SCRIPT}"
        self._log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", str(BOT_SCRIPT)],
                cwd=str(BASE),
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=flags,
            )
        except Exception as exc:
            self._close_log()
            return False, f"Could not start: {exc}"
        time.sleep(1.5)
        if self.proc.poll() is not None:
            code = self.proc.returncode
            self._close_log()
            return False, f"The bot exited immediately (code {code}). Check the log."
        return True, f"Started (PID {self.pid})."

    # ----------------------------------------------------------------- stop
    def stop(self, timeout: float = 8.0) -> tuple:
        """Stop the bot and wait until the process is really gone."""
        if not self.running:
            self._close_log()
            return True, "Already stopped."
        proc = self.proc
        try:
            # Graceful first: the bot handles Ctrl+C (KeyboardInterrupt).
            if hasattr(signal, "CTRL_BREAK_EVENT") and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return False, "Could not stop the bot process."
        except Exception as exc:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                return False, f"Stop failed: {exc}"
        self.proc = None
        self._close_log()
        return True, "Stopped."

    def restart(self, log_path: Path) -> tuple:
        ok, msg = self.stop()
        if not ok:
            return False, msg
        time.sleep(1.0)
        return self.start(log_path)

    # -------------------------------------------------------------- cleanup
    def _close_log(self):
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None


# ---------------------------------------------------------------------------
# Model readiness check
# ---------------------------------------------------------------------------
def resolve_model_name() -> str:
    """Return the model the bot will actually use.

    Mirrors bot.py: OLLAMA_MODEL in config.env wins, otherwise the profile from
    assistant_sandbox/config.json.
    """
    pinned = read_config().get("OLLAMA_MODEL", "").strip()
    if pinned:
        return pinned
    try:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from assistant_sandbox import config as agent_config
        return agent_config.resolve("assistant")["name"]
    except Exception:
        # No guessed model name: the caller must report a configuration problem.
        return ""


def ping_ollama(timeout: float = 5.0) -> tuple:
    """Fast liveness check. Detects a hung Ollama (port open, no answers)."""
    import urllib.request
    import time as _time
    started = _time.time()
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=timeout) as resp:
            if resp.status == 200:
                return True, f"Ollama responding ({_time.time()-started:.1f}s)"
    except Exception as exc:
        text = str(exc) or type(exc).__name__
        if "timed out" in text.lower() or "timeout" in text.lower():
            return False, ("Ollama is NOT responding (the port is open but requests time out).\n"
                           "It is probably stuck. Restart it as Administrator:\n"
                           "    Stop-Process -Name ollama,'ollama app',llama-server -Force\n"
                           "then open Ollama again.")
        if "refused" in text.lower() or "connect" in text.lower():
            return False, "Ollama is not running. Start it with: ollama serve"
        return False, f"Ollama check failed: {text}"
    return False, "Ollama did not answer."


def check_model(model: str, timeout: float = 90.0) -> tuple:
    """Load the model and answer a trivial prompt.

    Returns (ok, message). Catches the case where the bot connects to Telegram
    but every answer fails with 503 because the model cannot be loaded.
    """
    ok, msg = ping_ollama()
    if not ok:
        return False, msg
    try:
        import json as _json
        import urllib.request
        payload = _json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "keep_alive": "5m",
            "options": {"num_predict": 1},
        }).encode("utf-8")
        req = urllib.request.Request(
            "http://localhost:11434/api/chat",
            data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return True, f"Model ready: {model}"
            return False, f"Ollama returned HTTP {resp.status} for {model}"
    except Exception as exc:
        text = str(exc) or type(exc).__name__
        if "503" in text:
            return False, (f"The model '{model}' could NOT be loaded (Ollama 503).\n"
                           f"It probably does not fit in GPU memory.\n"
                           f"Try the 'hermes' profile or check: ollama ps")
        if "timed out" in text.lower():
            return False, f"Loading '{model}' timed out after {timeout:.0f}s. It may be too large for this GPU."
        return False, f"Model check failed for '{model}': {text}"


def unload_ollama_models(timeout: float = 20.0) -> tuple:
    """Unload every currently resident Ollama model without stopping Ollama itself.

    Ollama's keep_alive timer otherwise leaves weights in RAM/VRAM after the GUI
    and bot close. This uses /api/ps then sends keep_alive=0 for each loaded model.
    """
    import json
    import urllib.request
    url = "http://localhost:11434"
    try:
        req = urllib.request.Request(url + "/api/ps")
        with urllib.request.urlopen(req, timeout=5) as response:
            loaded = json.load(response).get("models", [])
    except Exception as exc:
        text = str(exc) or type(exc).__name__
        if "refused" in text.lower() or "connect" in text.lower():
            return True, "Ollama is not running; no resident models to unload."
        return False, f"Could not inspect Ollama models: {text}"
    unloaded = []
    errors = []
    for item in loaded:
        name = item.get("name") or item.get("model")
        if not name:
            continue
        payload = json.dumps({"model": name, "keep_alive": 0}).encode("utf-8")
        request = urllib.request.Request(url + "/api/generate", data=payload,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
            unloaded.append(name)
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    if errors:
        return False, "Some models may still be loaded: " + "; ".join(errors)
    if not unloaded:
        return True, "No Ollama models were resident."
    return True, "Unloaded Ollama model(s): " + ", ".join(unloaded)


# ---------------------------------------------------------------------------
# Model lifecycle: unload one model, verify with /api/ps, report memory
# ---------------------------------------------------------------------------
OLLAMA_HOST = "http://localhost:11434"


def _ollama_cli() -> str:
    """Path to the ollama executable, or '' when it is not on PATH."""
    import shutil
    return shutil.which("ollama") or ""


def _norm_model(name: str) -> str:
    text = str(name or "").strip().lower()
    return text[:-7] if text.endswith(":latest") else text


def loaded_models(timeout: float = 5.0) -> tuple:
    """Ask Ollama which models are resident. Returns (ok, list|message)."""
    import json as _json
    import urllib.request
    try:
        with urllib.request.urlopen(OLLAMA_HOST + "/api/ps", timeout=timeout) as response:
            data = _json.load(response)
    except Exception as exc:
        text = str(exc) or type(exc).__name__
        if "refused" in text.lower() or "connect" in text.lower():
            return False, "Ollama is not running (nothing can be loaded)."
        return False, f"Could not read /api/ps: {text}"
    models = []
    for item in data.get("models", []):
        size = int(item.get("size") or 0)
        vram = int(item.get("size_vram") or 0)
        # Ollama only reports sizes here; derive the GPU/CPU split honestly.
        if item.get("processor"):
            processor = str(item["processor"])
        elif size and vram:
            percent = round(vram * 100 / size)
            processor = "100% GPU" if percent >= 99 else f"{percent}% GPU / {100 - percent}% CPU"
        elif size:
            processor = "100% CPU"
        else:
            processor = "?"
        models.append({
            "name": item.get("name") or item.get("model") or "",
            "size": size,
            "vram": vram,
            "processor": processor,
            "context": item.get("context_length") or "",
            "parameters": (item.get("details") or {}).get("parameter_size", ""),
            "expires_at": item.get("expires_at", ""),
        })
    return True, models


def model_is_loaded(name: str) -> bool:
    ok, models = loaded_models()
    if not ok:
        return False
    wanted = _norm_model(name)
    return any(_norm_model(item["name"]) == wanted for item in models)


def wait_until_unloaded(name: str, timeout: float = 20.0) -> bool:
    """Poll /api/ps until the model is gone. True = confirmed unloaded."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not model_is_loaded(name):
            return True
        time.sleep(0.5)
    return not model_is_loaded(name)


def _nvidia_vram() -> dict:
    """Used/total VRAM in MiB, or {} when nvidia-smi is unavailable."""
    import shutil
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            [exe, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6, creationflags=flags)
        if out.returncode != 0:
            return {}
        used, total = out.stdout.strip().splitlines()[0].split(",")
        return {"vram_used_mb": int(used.strip()), "vram_total_mb": int(total.strip())}
    except Exception:
        return {}


def memory_snapshot() -> dict:
    """System RAM and GPU VRAM right now. Never raises."""
    info = {}
    try:
        import ctypes

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        total = status.ullTotalPhys / (1024 ** 3)
        available = status.ullAvailPhys / (1024 ** 3)
        info["ram_total_gb"] = round(total, 1)
        info["ram_used_gb"] = round(total - available, 1)
    except Exception as exc:
        info["ram_error"] = str(exc) or type(exc).__name__
    info.update(_nvidia_vram())
    try:
        ok, models = loaded_models()
        if ok:
            info["resident_models"] = len(models)
            info["resident_vram_mb"] = int(sum(m["vram"] for m in models) / (1024 ** 2))
    except Exception:
        pass
    return info


def format_memory(info: dict) -> str:
    """One readable line from memory_snapshot()."""
    parts = []
    if "ram_used_gb" in info:
        parts.append(f"RAM {info['ram_used_gb']}/{info['ram_total_gb']} GB")
    else:
        parts.append("RAM: unavailable")
    if "vram_used_mb" in info:
        parts.append(f"VRAM {info['vram_used_mb']}/{info['vram_total_mb']} MB")
    else:
        parts.append("VRAM: nvidia-smi unavailable")
    if "resident_models" in info:
        parts.append(f"Ollama resident: {info['resident_models']} model(s), "
                     f"{info.get('resident_vram_mb', 0)} MB on GPU")
    return " | ".join(parts)


def unload_model(name: str, timeout: float = 30.0) -> tuple:
    """Unload ONE model and prove it left memory.

    Uses the official `ollama stop MODEL` first and falls back to the documented
    HTTP equivalent (keep_alive=0) only if the CLI is missing or fails. After
    either path the result is verified against /api/ps: a failed unload is
    reported as a failure, never as freed memory.
    """
    name = (name or "").strip()
    if not name:
        return False, "No model name to unload (check the settings)."

    ok, models = loaded_models()
    if not ok:
        return False, models
    if not any(_norm_model(item["name"]) == _norm_model(name) for item in models):
        return True, f"'{name}' is not loaded; nothing to free."

    before = memory_snapshot()
    attempts = []

    cli = _ollama_cli()
    if cli:
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            done = subprocess.run([cli, "stop", name], capture_output=True,
                                  text=True, timeout=timeout, creationflags=flags)
            detail = (done.stderr or done.stdout or "").strip()
            attempts.append(f"ollama stop: exit {done.returncode}"
                            + (f" ({detail[:160]})" if detail else ""))
        except Exception as exc:
            attempts.append(f"ollama stop failed: {str(exc) or type(exc).__name__}")
    else:
        attempts.append("ollama CLI not on PATH")

    if wait_until_unloaded(name, timeout=min(15.0, timeout)):
        after = memory_snapshot()
        return True, (f"Unloaded '{name}' via ollama stop. "
                      f"{format_memory(before)} -> {format_memory(after)}")

    # Fallback: the HTTP API with keep_alive=0.
    import json as _json
    import urllib.request
    try:
        payload = _json.dumps({"model": name, "keep_alive": 0}).encode("utf-8")
        request = urllib.request.Request(OLLAMA_HOST + "/api/generate", data=payload,
                                         headers={"Content-Type": "application/json"},
                                         method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
        attempts.append("HTTP keep_alive=0: sent")
    except Exception as exc:
        attempts.append(f"HTTP keep_alive=0 failed: {str(exc) or type(exc).__name__}")

    if wait_until_unloaded(name, timeout=timeout):
        after = memory_snapshot()
        return True, (f"Unloaded '{name}' via HTTP keep_alive=0. "
                      f"{format_memory(before)} -> {format_memory(after)}")

    after = memory_snapshot()
    return False, (f"'{name}' is STILL loaded; memory was NOT freed. "
                   f"Tried: " + "; ".join(attempts) +
                   f". Now: {format_memory(after)}")


def _profile_for(model: str) -> dict:
    """Find the config.py profile that pins this exact model name."""
    try:
        from assistant_sandbox import config as agent_config
        merged = agent_config.load()
        for profile in (merged.get("models") or {}).values():
            if _norm_model(profile.get("name", "")) == _norm_model(model):
                return profile
    except Exception:
        pass
    return {}


def load_model(name: str, timeout: float = 180.0) -> tuple:
    """Load a model and confirm it appears in /api/ps. Returns (ok, message)."""
    name = (name or "").strip()
    if not name:
        return False, "No model name to load (check the settings)."
    ok, msg = ping_ollama()
    if not ok:
        return False, msg
    # Use the profile that belongs to THIS model: a too-large num_ctx pushes
    # weights onto the CPU and makes every answer slow.
    profile = _profile_for(name)
    keep_alive = profile.get("keep_alive") or "5m"
    options = {"num_predict": 1}
    if profile.get("num_ctx"):
        try:
            options["num_ctx"] = int(profile["num_ctx"])
        except (TypeError, ValueError):
            pass
    import json as _json
    import urllib.request
    started = time.time()
    try:
        payload = _json.dumps({
            "model": name,
            "messages": [{"role": "user", "content": "سلام"}],
            "stream": False,
            "keep_alive": keep_alive,
            "options": options,
        }).encode("utf-8")
        request = urllib.request.Request(OLLAMA_HOST + "/api/chat", data=payload,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
    except Exception as exc:
        text = str(exc) or type(exc).__name__
        if "503" in text:
            return False, (f"'{name}' could not be loaded (Ollama 503): it probably does not "
                           f"fit in GPU memory. Try the 'hermes' profile.")
        return False, f"Loading '{name}' failed: {text}"
    elapsed = time.time() - started
    if not model_is_loaded(name):
        return False, f"'{name}' answered but does not appear in /api/ps; treat it as not loaded."
    ok, models = loaded_models()
    detail = ""
    for item in (models if ok else []):
        if _norm_model(item["name"]) == _norm_model(name):
            detail = (f"{item['size'] / (1024 ** 2):.0f} MB, "
                      f"{item['vram'] / (1024 ** 2):.0f} MB on GPU, "
                      f"processor={item['processor'] or '?'}")
    return True, f"Loaded '{name}' in {elapsed:.1f}s ({detail or 'size unknown'}). {format_memory(memory_snapshot())}"
