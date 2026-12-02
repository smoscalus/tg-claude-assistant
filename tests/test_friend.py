import asyncio
import wave
from types import SimpleNamespace

import pytest

from assistant import personas, store
from assistant.call_session import CallSession
from assistant.claude_bridge import ClaudeSession
from assistant.config import load_config

PROJECTS = [{"name": "shop"}, {"name": "bot"}]


def test_switch_to_friend_phrases():
    for t in ["Свяжи меня с Зябликом", "Переключи на Зяблика", "давай поболтаем с зябликом", "верни Зяблика",
              "соедини с за блик", "зяблек на связь", "переключи на яблика", "switch me to Zyablik"]:
        assert personas.parse_switch(t, "Джарвис", PROJECTS) == ("friend", personas.FRIEND), t


def test_friend_name_as_command_still_switches():
    for t in ["Зяблик на связь", "зяблик вернись", "Зяблик ты где"]:
        assert personas.parse_switch(t, "Джарвис", PROJECTS) == ("friend", personas.FRIEND), t


def test_back_to_jarvis_phrases():
    for t in ["Верни Джарвиса", "верни, пожалуйста, Джарвиса", "давай Джарвиса", "свяжи меня с Джарвисом",
              "Джарвис, вернись", "вернись к Джарвису", "Верни мне Джарвиса", "назад к Джарвису",
              "вернуться к Джарвису", "Зябликс, верни меня к Эджарвису.", "Зяблик, верни мне Джарвиса",
              "хватит, верни мне Жарвиса пожалуйста", "мне нужен Джарвис", "Верни Джарвис."]:
        assert personas.parse_switch(t, "Джарвис", PROJECTS) == ("main", None), t


def test_ordinary_speech_is_left_alone():
    for t in ["расскажи про яблоки", "дай Джарвису задачу зяблика", "привет как дела", "верни мне деньги",
              "расскажи про Дарвина"]:
        assert personas.parse_switch(t, "Джарвис", PROJECTS) is None, t
    assert personas.parse_switch("переключи на работника проекта shop", "Джарвис", PROJECTS) == ("worker", "shop")


def test_friend_session_is_lean():
    cfg = load_config(False)
    s = ClaudeSession(cfg, workdir="x", worker=True, lite=True, prompt=cfg.friend_prompt, model=cfg.friend_model)
    a = s._args()
    assert a[a.index("--model") + 1] == "haiku"
    assert a[a.index("--tools") + 1] == "" and "--no-session-persistence" in a
    assert "--dangerously-skip-permissions" not in a and "--resume" not in a and "--continue" not in a
    assert len(cfg.friend_prompt) < 700


def test_friend_chat_restarts_small():
    cfg = SimpleNamespace(friend_clear_tokens=1000)
    s = ClaudeSession(cfg, workdir=".", lite=True, prompt="p", model="haiku")
    s._asked, s.context_tokens = "привет", 2000
    asyncio.run(s._lite_housekeeping("здорово"))
    assert s._fresh and list(s.recent) == [("привет", "здорово")]


def test_idea_is_stored_and_delivered_once():
    assert store.load(store.IDEAS) == []  # conftest.py points data/ at a temporary folder
    cs = CallSession.__new__(CallSession)
    cs.cfg = SimpleNamespace(friend_name="Зяблик")
    cs._remember_idea("Ого! Идея для Джарвиса: сделать кнопку шутки. Ещё что?")
    note = cs._take_ideas()
    assert "кнопку шутки" in note and "Зяблик" in note
    assert cs._take_ideas() is None


def test_pitch_keeps_speed_and_raises_voice(tmp_path, monkeypatch):
    from assistant.tts import PiperTTS, Voice
    monkeypatch.setenv("WHISPER_LANGUAGE", "ru")
    cfg = load_config(False)
    t = PiperTTS(cfg)
    if not t.installed() or not (cfg.models_dir / "piper" / f"{cfg.friend_piper_voice}.onnx").exists():
        pytest.skip("needs piper and the downloaded Russian voice (tests don't download models)")
    plain, high = tmp_path / "t_plain.wav", tmp_path / "t_high.wav"
    t._synthesize("Привет, это проверка голоса.", Voice("piper", "", cfg.friend_piper_voice, 1.0, 1.0), plain)
    t._synthesize("Привет, это проверка голоса.", Voice("piper", "", cfg.friend_piper_voice, 1.0, 1.22), high)
    dur = lambda p: wave.open(str(p)).getnframes() / wave.open(str(p)).getframerate()  # noqa: E731
    assert abs(dur(plain) - dur(high)) / dur(plain) < 0.05
    assert wave.open(str(high)).getframerate() > wave.open(str(plain)).getframerate() * 1.2
