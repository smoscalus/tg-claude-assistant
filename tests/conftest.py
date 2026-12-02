"""Keep tests away from a real installation: no .env, no inherited settings, no real data/."""
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from assistant import config, store  # noqa: E402

SETTINGS = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in SETTINGS | {config.INTERNAL_ENV_FLAG}:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(config, "SAFE_WORKDIR", tmp_path / "workspace")
    monkeypatch.setenv("IPC_PORT", "1")  # never talk to a running assistant
    data = tmp_path / "data"
    for name, value in list(vars(store).items()):
        if name.isupper() and isinstance(value, Path):
            monkeypatch.setattr(store, name, data if value == store.DATA_DIR else data / value.name)
    assert os.getenv("IPC_TOKEN") is None
