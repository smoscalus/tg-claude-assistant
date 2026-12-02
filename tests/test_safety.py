import pytest

import setup as wizard
from assistant import config, personas, usage
from assistant.claude_bridge import ClaudeSession


@pytest.mark.parametrize("value, mode", [(None, "full"), ("full", "full"), (" Full ", "full"),
                                         ("restricted", "restricted"), ("", "restricted"), ("ful", "restricted")])
def test_permission_mode(monkeypatch, value, mode):
    if value is not None:
        monkeypatch.setenv("CLAUDE_PERMISSIONS", value)
    assert config.permission_mode() == mode


def test_full_mode_keeps_the_old_command_line():
    cfg = config.load_config(False)
    args = ClaudeSession(cfg)._args()
    assert "--dangerously-skip-permissions" in args and "--allowedTools" not in args
    assert cfg.claude_workdir == config.PROJECT_ROOT and cfg.usage_source == "api"
    assert "shutdown" in cfg.voice_prompt.lower()


def test_restricted_mode(monkeypatch):
    monkeypatch.setenv("CLAUDE_PERMISSIONS", "restricted")
    monkeypatch.setenv("CLAUDE_ALLOWED_TOOLS", "Bash(git status:*); Bash(npm test:*)")
    cfg = config.load_config(False)
    assert cfg.claude_workdir == config.SAFE_WORKDIR and cfg.claude_workdir.is_dir()
    assert "restricted mode" in cfg.voice_prompt and "shutdown /s" not in cfg.voice_prompt
    assert len(cfg.voice_prompt) < 7000
    for worker in (False, True):
        args = ClaudeSession(cfg, worker=worker)._args()
        assert "--dangerously-skip-permissions" not in args
        assert args[args.index("--permission-mode") + 1] == "acceptEdits"
        assert "Bash(npm test:*)" in args and f"Bash({config.script_cmd('notify.py')}:*)" in args
        assert (f"Bash({config.script_cmd('remind.py')}:*)" in args) is (not worker)
        assert "Read(**/.env)" in args
        assert (f"Bash({config.script_cmd('agents.py')}:*)" in args) is (not worker)
    own = ClaudeSession(cfg, worker=True, workdir=str(config.PROJECT_ROOT))._args()
    assert own[own.index("--permission-mode") + 1] == "plan" and "--allowedTools" not in own


def test_assistant_folders_are_protected():
    root = config.PROJECT_ROOT
    for folder in (root, root.parent, root / "scripts", root / "assistant", root / "sessions"):
        assert config.exposes_assistant(folder), folder
    for folder in (root / "orchestrator", root / "workspace", root.parent / "another-project"):
        assert not config.exposes_assistant(folder), folder


def test_only_the_user_changes_projects_in_restricted_mode(monkeypatch):
    from scripts import agents

    monkeypatch.setenv("CLAUDE_PERMISSIONS", "restricted")
    agents.check_may_change_projects()  # a terminal
    monkeypatch.setenv(config.INTERNAL_ENV_FLAG, "1")  # the assistant's Claude
    with pytest.raises(SystemExit):
        agents.check_may_change_projects()
    monkeypatch.setenv("CLAUDE_PERMISSIONS", "full")
    agents.check_may_change_projects()


def test_children_do_not_get_secrets_that_env_file_holds(monkeypatch):
    config.ENV_PATH.write_text("API_HASH=from-file\nIPC_TOKEN=from-file\n", encoding="utf-8")
    for key in ("API_HASH", "IPC_TOKEN", "OWNER_ID"):
        monkeypatch.setenv(key, "value")
    env = config.child_env()
    assert "API_HASH" not in env and "IPC_TOKEN" not in env
    assert env["OWNER_ID"] == "value"  # not in .env: a script could not load it again
    assert env[config.INTERNAL_ENV_FLAG] == "1"


def test_cli_usage_source_never_reads_the_token(monkeypatch, tmp_path):
    def forbidden(*_):
        raise AssertionError("the OAuth token was used")

    monkeypatch.setattr(usage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(usage, "CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(usage, "_api", forbidden)
    monkeypatch.setattr(usage, "_read_oauth", forbidden)
    monkeypatch.setattr(usage, "_run_cli", lambda _: "Current session: 12% used\nCurrent week (all models): 34% used")
    windows = usage.fetch("claude", "cli")
    assert windows["five_hour"].used == 12 and windows["seven_day"].used == 34


def test_setup_defaults(tmp_path):
    example = config.PROJECT_ROOT / ".env.example"
    new = wizard.load_settings(example, tmp_path / "none")
    assert (new["CLAUDE_PERMISSIONS"], new["USAGE_SOURCE"], new["CLAUDE_WORKDIR"]) == ("restricted", "cli", "workspace")
    old = tmp_path / "old.env"
    old.write_text("OWNER_ID=1\nCLAUDE_WORKDIR=orchestrator\n", encoding="utf-8")
    kept = wizard.load_settings(example, old)
    assert (kept["CLAUDE_PERMISSIONS"], kept["USAGE_SOURCE"], kept["CLAUDE_WORKDIR"]) == ("full", "api", "orchestrator")


def test_project_names_with_a_prefix_left_out_or_added():
    names = ("acmetools", "big-warehouse", "pdf", "shop", "claude-assistant", "tg-claude-assistant")
    projects = [{"name": n} for n in names]
    for heard, name in [("tools", "acmetools"), ("warehouse", "big-warehouse"), ("acme pdf", "pdf"), ("shop", "shop"),
                        ("claude assistant", "claude-assistant")]:
        found = personas.match_project(heard, projects)
        assert found and found["name"] == name, (heard, found)
    assert personas.match_project("assistant", projects) is None  # two candidates: let Claude ask
    assert personas.match_project("something else", projects) is None
