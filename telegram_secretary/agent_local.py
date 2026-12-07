"""Compatibility facade for the shared assistant package. No absolute paths."""
import sys
import types
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from assistant_sandbox import assistant as _assistant

class _AgentModule(types.ModuleType):
    def __getattr__(self, name):
        return getattr(_assistant, name)
    def __setattr__(self, name, value):
        if name.startswith("__") or name == "_assistant":
            object.__setattr__(self, name, value)
        else:
            setattr(_assistant, name, value)

_this = sys.modules[__name__]
_this.__class__ = _AgentModule
for _name in ("TOOLS", "run_turn", "run_tool", "remember", "recall_notes",
              "explicit_note", "is_note_question", "show_saved_notes", "load_notes",
              "fresh_messages"):
    globals()[_name] = getattr(_assistant, _name)

# Keep Telegram's durable memory separate from the CLI assistant's memory.
_assistant.memory.MEMORY_FILE = Path(__file__).resolve().parent / "memory.json"
__all__ = ["TOOLS", "run_turn", "run_tool", "remember", "recall_notes",
           "explicit_note", "is_note_question", "show_saved_notes", "load_notes",
           "fresh_messages"]
