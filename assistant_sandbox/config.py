r"""Model configuration: swap models without editing code.

Resolution order (first match wins):
  1. explicit CLI/env override  (--model NAME, ASSISTANT_MODEL)
  2. config.json  ->  models.<active>
  3. built-in default

A "profile" bundles everything that differs between models. Changing only the
model name is not enough in practice:

  * qwen35 spends ~17 s hidden "thinking" unless think=False (~0.4 s without).
  * qwen2.5:1.5b wants a small num_ctx; qwen3:4b with 65k ran on CPU and stalled.
  * keep_alive too short makes a 2.7 GB model reload on every turn.

config.json (never required; created from DEFAULTS on demand):

{
  "active": "hermes",
  "roles": {"assistant": "hermes", "translator": "fast"},
  "models": {
    "hermes": {"name": "hermes-gpu8k:latest", ...}
  }
}
"""
import copy
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.getenv("ASSISTANT_CONFIG") or (BASE_DIR / "config.json"))

DEFAULT_PROFILE = "hermes"

# num_ctx values come from `ollama show` metadata plus measured behaviour, not guesses.
DEFAULTS = {
    "active": "hermes",
    "roles": {
        "assistant": "hermes",
        "translator": "fast",
    },
    "models": {
        "hermes": {
            "name": "hermes-gpu8k:latest",
            "num_ctx": 8192,
            "keep_alive": "5m",
            "temperature": 0,
            "think": None,
            "description": "Small 1.5B Q4 model; fastest reliable tool caller here.",
        },
        "qwen35": {
            "name": "qwen35-2b-gpu20:latest",
            "risky": True,
            # The Modelfile pins PARAMETER num_gpu 20 for num_ctx 4096.
            # A larger num_ctx does not fit in VRAM and Ollama fails to load
            # the model ("failed to fit params ... n_gpu_layers set by user"), the
            # API returns 503. Keep this at 4096 unless the Modelfile changes.
            "num_ctx": 4096,
            "keep_alive": "5m",
            "temperature": 0,
            "think": False,
            "description": ("2B Q8 vision (2.9 GB). On a 2 GB GPU it partially offloads to CPU "
                            "and can fail to load (503). Use hermes for reliability."),
        },
        "qwen35-nothink": {
            "name": "qwen35-nothink:latest",
            "risky": True,
            # Same model as qwen35 but built with num_ctx=4096. Thinking MUST be
            # off: measured 68.9 s with thinking vs 2.8 s without on this GPU.
            "num_ctx": 4096,
            "keep_alive": "10m",
            "temperature": 0,
            "think": False,
            "description": "Qwen3.5 2B, no thinking; ~25x faster than default. Best quality here.",
        },
        "q35-gpu20": {
            "name": "q35-ng20:latest",
            # Built from qwen3.5:2b with num_ctx=4096 and num_gpu=20. That is the
            # largest GPU share measured on this 2 GB card (38%/62% CPU/GPU);
            # the full model does not fit, so 100% GPU is impossible here.
            "num_ctx": 4096,
            "keep_alive": "10m",
            "temperature": 0,
            "think": False,
            "description": "Qwen3.5 2B, best GPU split measured (62% GPU), no thinking.",
        },
        "fast": {
            "name": "qwen2.5:1.5b",
            "num_ctx": 4096,
            "keep_alive": "5m",
            "temperature": 0,
            "think": None,
            "description": "Fallback used by the translator role.",
        },
    },
}


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[config] could not read {path.name}: {exc}; using defaults")
        return {}
    return data if isinstance(data, dict) else {}


def load() -> dict:
    """Return the merged configuration (DEFAULTS <- config.json)."""
    config = copy.deepcopy(DEFAULTS)
    disk = _read_json(CONFIG_FILE)
    for key in ("active", "roles"):
        if key in disk:
            config[key] = disk[key]
    models = disk.get("models")
    if isinstance(models, dict):
        for profile, values in models.items():
            if isinstance(values, dict):
                config["models"].setdefault(profile, {}).update(values)
    for key, profile in _RUNTIME_PROFILES.items():
        config["models"].setdefault(key, {}).update(profile)
    # Environment override wins over the file.
    env_model = os.getenv("ASSISTANT_MODEL", "").strip()
    if env_model:
        config.setdefault("models", {})["_env"] = {
            "name": env_model, "num_ctx": 8192, "keep_alive": "5m",
            "temperature": 0, "think": None, "description": "from ASSISTANT_MODEL",
        }
        config["active"] = "_env"
    return config


def save(config: dict) -> None:
    """Persist configuration atomically."""
    temp = CONFIG_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(CONFIG_FILE)


def profile_names(config: dict = None) -> list:
    return sorted((config or load()).get("models", {}))


def resolve(role: str = "assistant", config: dict = None) -> dict:
    """Return the concrete profile dict used for a role."""
    config = config or load()
    models = config.get("models", {})
    if role == "assistant" and _SESSION_OVERRIDE:
        profile_key = _SESSION_OVERRIDE
    else:
        profile_key = config.get("roles", {}).get(role, config.get("active", DEFAULT_PROFILE))
    if profile_key not in models:
        profile_key = DEFAULT_PROFILE if DEFAULT_PROFILE in models else next(iter(models), None)
    profile = dict(models.get(profile_key, {}))
    profile.setdefault("name", "hermes-gpu8k:latest")
    profile.setdefault("num_ctx", 8192)
    profile.setdefault("keep_alive", "5m")
    profile.setdefault("temperature", 0)
    profile.setdefault("think", None)
    profile["profile"] = profile_key
    return profile


def chat_kwargs(role: str = "assistant", config: dict = None) -> dict:
    """Keyword arguments for ollama.chat() for the given role.

    `think` is only passed for models that support it; Ollama rejects the
    argument for older models.
    """
    profile = resolve(role, config)
    kwargs = {
        "model": profile["name"],
        "options": {
            "temperature": profile["temperature"],
            "num_ctx": profile["num_ctx"],
        },
        "keep_alive": profile["keep_alive"],
    }
    if profile.get("think") is not None:
        kwargs["think"] = profile["think"]
    return kwargs


def describe(config: dict = None) -> str:
    """Human-readable summary for /model and startup output."""
    config = config or load()
    active = _SESSION_OVERRIDE or config.get("active")
    lines = [f"active profile: {active}"]
    for key in sorted(config.get("models", {})):
        profile = config["models"][key]
        marker = "*" if key == active else " "
        think = profile.get("think")
        think_note = "thinking=off" if think is False else ("thinking=on" if think else "")
        extra = f" | {think_note}" if think_note else ""
        desc = profile.get("description", "")
        lines.append(f" {marker} {key:10} {profile.get('name', '?'):30} "
                     f"ctx={profile.get('num_ctx')} keep={profile.get('keep_alive')}{extra}")
        if desc:
            lines.append(f"             {desc}")
    roles = config.get("roles", {})
    if roles:
        lines.append("roles: " + ", ".join(f"{k}={v}" for k, v in roles.items()))
    return "\n".join(lines)


# In-process override: a session switch must not require writing config.json.
_SESSION_OVERRIDE = None
_RUNTIME_PROFILES = {}


def set_active(profile: str, persist: bool = False) -> str:
    """Switch the active model profile (session only, or persisted)."""
    global _SESSION_OVERRIDE
    merged = load()
    if profile not in merged["models"]:
        return (f"Unknown model profile '{profile}'. "
                f"Available: {', '.join(profile_names(merged))}")
    _SESSION_OVERRIDE = profile
    if persist:
        # Persist the raw file values, then set active/role.
        disk = _read_json(CONFIG_FILE)
        disk.setdefault("models", {})
        disk["active"] = profile
        disk.setdefault("roles", {})["assistant"] = profile
        save(disk)
        return f"Switched to '{profile}' ({merged['models'][profile]['name']}) and saved."
    return f"Switched to '{profile}' ({merged['models'][profile]['name']}) for this session."


def add_runtime_profile(key: str, model_name: str, **overrides) -> dict:
    """Register a profile in memory only (not written to config.json).

    Used by hosts that pin a model at runtime, e.g. telegram config.env.
    """
    global _RUNTIME_PROFILES
    profile = {
        "name": model_name,
        "num_ctx": overrides.get("num_ctx", 8192),
        "keep_alive": overrides.get("keep_alive", "5m"),
        "temperature": overrides.get("temperature", 0),
        "think": overrides.get("think"),
        "description": overrides.get("description", "runtime profile"),
    }
    _RUNTIME_PROFILES[key] = profile
    return profile


def current_profile_key(config: dict = None) -> str:
    if _SESSION_OVERRIDE:
        return _SESSION_OVERRIDE
    config = config or load()
    return config.get("roles", {}).get("assistant", config.get("active", DEFAULT_PROFILE))


# ---------------------------------------------------------------------------
# Local Ollama must bypass any system proxy.
# ---------------------------------------------------------------------------
def disable_proxy_for_localhost() -> None:
    """Kept for compatibility; the logic lives in netenv (single source)."""
    try:
        from . import netenv
    except ImportError:  # direct execution from this folder
        import netenv
    netenv.ensure_localhost_no_proxy()


disable_proxy_for_localhost()
