"""Who is speaking on the phone: the orchestrator (Jarvis) or a project worker.

The speaker is `None` for the orchestrator, or the project name for a worker.
This module also recognises "switch me to ..." phrases locally, so switching is
instant and costs no tokens; unusual wording still reaches Claude, which can run
scripts/switch.py.
"""

from __future__ import annotations

import difflib
import re

PHRASES = {
    "en": {
        "intro": "This is {name}.",
        "worker_intro": "This is the worker of project {project}.",
        "listening": "I'm listening.",
        "still_main": "{name} is still on the line.",
        "still_worker": "The worker of project {project} is still on the line.",
        "report_hint": "I'm staying on the line. If you want {name} back, just say so.",
        "busy": "The worker of project {project} is busy with a task right now, so I won't open a second "
                "conversation. Dictate a message and I'll pass it on.",
        "talking": "The worker of project {project} is still finishing your previous request. Try again a bit later.",
        "limit": "All worker slots are taken, so I can't connect the worker of project {project} right now.",
    },
    "ru": {
        "intro": "Говорит {name}.",
        "worker_intro": "Говорит работник проекта {project}.",
        "listening": "Слушаю.",
        "still_main": "На линии по-прежнему {name}.",
        "still_worker": "На линии по-прежнему работник проекта {project}.",
        "report_hint": "Я остаюсь на линии. Если нужен {name}, так и скажите.",
        "busy": "Работник проекта {project} сейчас занят задачей, поэтому второй разговор с ним я не открываю. "
                "Продиктуйте сообщение, и я ему передам.",
        "talking": "Работник проекта {project} ещё выполняет вашу прошлую просьбу. Попробуйте чуть позже.",
        "limit": "Все места для работников заняты, поэтому соединить с работником проекта {project} сейчас не могу.",
    },
}


def phrase(cfg, key: str, project: str = "") -> str:
    lang = "ru" if cfg.whisper_language == "ru" else "en"
    return PHRASES[lang][key].format(name=cfg.assistant_name, project=project)


def intro(cfg, speaker: str | None) -> str:
    """How a speaker introduces themselves (INTRO_TEXT / WORKER_INTRO_TEXT)."""
    template = cfg.worker_intro_text if speaker else cfg.intro_text
    if not template:
        return phrase(cfg, "worker_intro" if speaker else "intro", speaker or "")
    return template.format(name=cfg.assistant_name, project=speaker or "")


def introduced(cfg, speaker: str | None, text: str) -> str:
    return f"{intro(cfg, speaker)} {text}".strip()


# ---------------------------------------------------------------- switching
_FILLER = r"(?:(?:так|ну|а|и|всё|все|ладно|хорошо|окей|ок|теперь|пожалуйста|можешь|давай|please|ok|okay|now) )*"
_TAIL = r"(?: (?:обратно|пожалуйста|снова|на связь|please|back))*"
_JARVIS = r"(?:д?жарвис\w*|ярвис\w*|jarvis)"
_SELF = r"(?:(?:меня|мне|нас|обратно|снова|me|back) )*"

_TO_MAIN = (
    (r"(?:верни(?:те|сь)?|позови(?:те)?|дай(?:те)?|переключи(?:те|сь)?|соедини(?:те)?|включи(?:те)?|"
     rf"хочу (?:вернуться|поговорить)) {_SELF}(?:(?:к|на|с|со) )?{_SELF}{{name}}"),
    r"{name} (?:вернись|ты где|на связь)",
    rf"(?:switch|connect|take|get|put|give) {_SELF}(?:to )?{{name}}",
    r"back to {name}",
)

_VERBS = (r"(?:переключи(?:те|сь)?|соедини(?:те)?|дай(?:те)?|позови(?:те)?|включи(?:те)?|"
          r"хочу поговорить|switch|connect|put|give)")
_TO_WORKER = (
    # With the word "worker" any of these verbs will do ...
    ((rf"{_VERBS} {_SELF}(?:(?:на|с|со|к|to|with|the) )*(?:работник\w*|воркер\w*|worker) "
      r"(?:(?:в|по|of|for|on|in|the) )*(?:(?:проект\w*|project) )?(?P<target>.+)"), 0.72),
    # ... without it only "switch/connect me to <project>", and the name must match well.
    ((rf"(?:переключи(?:те|сь)?|соедини(?:те)?|switch|connect) {_SELF}(?:(?:на|с|со|к|to|with) )+"
      r"(?:(?:проект\w*|project) )?(?P<target>.+)"), 0.8),
)

_TRANSLIT = dict(zip("абвгдезийклмнопрстуфхыэ", "abvgdeziiklmnoprstufhie")) | {
    "ж": "zh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ю": "yu", "я": "ya", "ь": "", "ъ": "",
}


def _plain(text: str) -> str:
    text = text.lower().replace("ё", "е")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _sound(name: str) -> str:
    """A rough common spelling for Latin project names and Russian speech recognition."""
    text = "".join(_TRANSLIT.get(c, c) for c in _plain(name))
    text = re.sub(r"[^a-z0-9]", "", text.replace("c", "k"))
    return text.removeprefix("mosk") or text


def match_project(spoken: str, projects: list[dict], threshold: float = 0.72) -> dict | None:
    """The registered project that sounds like `spoken`, if one clearly does."""
    heard = _sound(spoken)
    if not heard:
        return None
    scored = sorted(((difflib.SequenceMatcher(None, heard, _sound(p["name"])).ratio(), i)
                     for i, p in enumerate(projects)), reverse=True)
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None  # ambiguous: let Claude ask
    return projects[scored[0][1]]


def parse_switch(text: str, name: str, projects: list[dict]) -> tuple[str, str | None] | None:
    """("main", None), ("worker", project name) or None if this is ordinary speech.

    Only a phrase that is nothing but the request counts, so "give Jarvis this
    task: ..." is left alone.
    """
    plain = _plain(text)
    names = _JARVIS
    if name.lower() not in ("джарвис", "jarvis"):
        names = rf"(?:{_JARVIS}|{re.escape(_plain(name))}\w*)"
    for pattern in _TO_MAIN:
        if re.fullmatch(_FILLER + pattern.replace("{name}", names) + _TAIL, plain):
            return "main", None
    for pattern, threshold in _TO_WORKER:
        m = re.fullmatch(_FILLER + pattern, plain)
        if not m:
            continue
        target = re.sub(r"(?: (?:обратно|пожалуйста|снова|please|back))+$", "", m["target"])
        if len(target.split()) <= 4:
            project = match_project(target, projects, threshold)
            if project:
                return "worker", project["name"]
    return None
