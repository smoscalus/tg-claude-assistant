import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from assistant.claude_bridge import ClaudeSession  # noqa: E402
from assistant.config import load_config  # noqa: E402


def _session(worker, lean=True, limit=40000, tokens=0):
    cfg = SimpleNamespace(voice_prompt="p", claude_model="sonnet", claude_workdir=".", lean_orchestrator=lean,
                          auto_clear_tokens=limit)
    s = ClaudeSession(cfg, worker=worker)
    s.context_tokens = tokens
    return s


def test_lean_flags_only_for_orchestrator():
    assert "--tools" in _session(False)._args()
    assert "--tools" not in _session(True)._args()
    assert "--tools" not in _session(False, lean=False)._args()


def test_prompt_stays_short():
    assert len(load_config(False).voice_prompt) < 7000


def test_auto_clear_skipped_when_not_needed():
    for s in (_session(False, tokens=10000), _session(True, tokens=90000), _session(False, limit=0, tokens=90000)):
        s._maybe_compact()
        assert s._compacting is False


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
