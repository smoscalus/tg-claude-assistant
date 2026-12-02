"""Who is speaking on the phone: the orchestrator (Jarvis), a project worker or the friend.

The speaker is `None` for the orchestrator, the project name for a worker, or FRIEND.
This module also recognises "switch me to ..." phrases locally, so switching is
instant and costs no tokens; unusual wording still reaches Claude, which can run
scripts/switch.py.
"""

from __future__ import annotations

import difflib
import re

FRIEND = "@friend"  # the speaker id of the friend (never a project name)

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
        "friend_intro": "This is {friend}!",
        "friend_listening": "Hey! What's up?",
        "still_friend": "{friend} is still on the line.",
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
        "friend_intro": "Привет, это {friend}!",
        "friend_listening": "Ну что, рассказывай!",
        "still_friend": "На линии по-прежнему {friend}.",
    },
}


def phrase(cfg, key: str, project: str = "") -> str:
    lang = "ru" if cfg.whisper_language == "ru" else "en"
    return PHRASES[lang][key].format(name=cfg.assistant_name, project=project, friend=cfg.friend_name)


def intro(cfg, speaker: str | None) -> str:
    """How a speaker introduces themselves (INTRO_TEXT / WORKER_INTRO_TEXT)."""
    if speaker == FRIEND:
        return phrase(cfg, "friend_intro")
    template = cfg.worker_intro_text if speaker else cfg.intro_text
    if not template:
        return phrase(cfg, "worker_intro" if speaker else "intro", speaker or "")
    return template.format(name=cfg.assistant_name, project=speaker or "")


def introduced(cfg, speaker: str | None, text: str) -> str:
    return f"{intro(cfg, speaker)} {text}".strip()


# ---------------------------------------------------------------- switching
# Speech recognition mangles the friend's name ("зяблика", "за блик", "зяблек", "ябликом" ...).
_FRIEND = r"(?:и?з[яеиа] ?б[лр][иыея][кгхч]\w*|[яи]б[лр]ик\w*|зябл\w*|zy?[aei]+bl?[iy]c?k\w*)"
_FRIEND_WORDS = r"(?:болтать|поболтать|поговорить|пообщаться|поболтаем|поговорим|пообщаемся)"
_TO_FRIEND = (
    r"(?:свяж\w+|переключ\w+|соедин\w+|дай(?:те)?|позови(?:те)?|включи(?:те)?|верни(?:те)?|набери(?:те)?) "
    r"(?:(?:меня|мне|нас|обратно|снова) )*(?:(?:к|на|с|со) )?(?:(?:меня|мне|нас|обратно|снова) )*{name}",
    r"(?:хочу|давай(?:те)?|можно) (?:\w+ )?" + _FRIEND_WORDS + r" (?:с|со) {name}",
    r"{name} (?:на связь|ты где|ты тут|вернись|привет)",
    r"(?:switch|connect|put|give|get|take|bring back) (?:(?:me|us|back) )*(?:to |with )?{name}",
)

_FILLER = (r"(?:(?:так|ну|а|и|всё|все|ладно|хорошо|окей|ок|теперь|пожалуйста|можешь|давай|хватит|стоп|слушай|алло|"
           r"спасибо|эй|please|ok|okay|now|stop) )*")
_TAIL = r"(?: (?:обратно|пожалуйста|снова|на связь|please|back))*"
_JARVIS = r"(?:д?жарвис\w*|ярвис\w*|jarvis)"
_SELF = r"(?:(?:меня|мне|нас|обратно|снова|пожалуйста|me|back) )*"

_TO_MAIN = (
    (r"(?:верни(?:те|сь)?|позови(?:те)?|дай(?:те)?|переключи(?:те|сь)?|соедини(?:те)?|свяжи(?:те)?|включи(?:те)?|"
     rf"вернуться|хочу (?:вернуться|поговорить)) {_SELF}(?:(?:к|на|с|со) )?{_SELF}{{name}}"),
    r"{name} (?:вернись|ты где|на связь)",
    rf"(?:назад|обратно|вернуться|вернись) (?:(?:к|на|с|со) )?{_SELF}{{name}}",
    rf"(?:мне )?(?:нужен|нужна|хочу|хотим) {_SELF}{{name}}",
    rf"(?:верни(?:те)?|вернуть|давай(?:те)?|обратно к|вернись к) {_SELF}(?:(?:к|на|с|со) )?{{name}}",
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
    return re.sub(r"[^a-z0-9]", "", text.replace("c", "k"))


def _likeness(heard: str, name: str) -> float:
    """How much the spoken words sound like a project name.

    People tend to leave out a brand or namespace prefix of a name, or to add one,
    so besides the whole strings this accepts: either side without its first word
    ("my-shop" / "shop"), and the exact end of a name if it is at least half of it
    ("webshop" / "shop").
    """
    def without_first(words: list[str]) -> str:
        tail = _sound(" ".join(words[1:]))
        return tail if len(tail) >= 3 else ""

    def ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0

    full_heard, full_name = _sound(heard), _sound(name)
    parts = re.findall(r"[A-ZА-ЯЁ]+(?![a-zа-яё])|[A-ZА-ЯЁ]?[a-zа-яё]+|\d+", name)
    suffix = 0.9 if len(full_heard) >= 4 and 2 * len(full_heard) >= len(full_name) \
        and full_name.endswith(full_heard) else 0.0
    # The shortened forms score a little lower, so that a full name wins over them.
    return max(ratio(full_heard, full_name), suffix,
               ratio(full_heard, without_first(parts)) - 0.06,
               ratio(without_first(_plain(heard).split()), full_name) - 0.06)


def match_project(spoken: str, projects: list[dict], threshold: float = 0.72) -> dict | None:
    """The registered project that sounds like `spoken`, if one clearly does."""
    if not _sound(spoken):
        return None
    scored = sorted(((_likeness(spoken, p["name"]), i) for i, p in enumerate(projects)), reverse=True)
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None  # ambiguous: let Claude ask
    return projects[scored[0][1]]


def _canonical(plain: str, name: str, friend: str, drop_address: bool) -> str:
    """Repair what speech recognition does to the names ("эджарвису", "харвисом", "зябликс, ...")."""
    words = plain.split()
    target = _plain(name).split()[0] if name.lower() not in ("джарвис", "jarvis") and _plain(name) else "джарвис"

    def sounds_like(word: str, ref: str) -> bool:
        return any(difflib.SequenceMatcher(None, word[:n], ref).ratio() >= 0.8
                   for n in (len(ref) - 1, len(ref), len(ref) + 1))

    out = []
    for i, word in enumerate(words):
        if len(word) >= 5 and not re.fullmatch(_FRIEND, word) and sounds_like(word, "джарвис"):
            word = target
        out.append(word)
    # The friend addressed by name ("Зябликс, верни меня к Джарвису"): the address is not part of the request.
    fr = _plain(friend)
    while drop_address and len(out) > 1 and (re.fullmatch(_FRIEND, out[0]) or (fr and sounds_like(out[0], fr))):
        out.pop(0)
    return " ".join(out)


def parse_switch(text: str, name: str, projects: list[dict], friend: str = "Зяблик") -> tuple[str, str | None] | None:
    """("main", None), ("worker", project name), ("friend", FRIEND) or None if this is ordinary speech.

    Only a phrase that is nothing but the request counts, so "give Jarvis this
    task: ..." is left alone.
    """
    plain = _canonical(_plain(text), name, friend, False)
    result = _parse(plain, name, projects, friend)
    if result is None:  # maybe the friend was addressed by name first: "Зяблик, верни мне Джарвиса"
        result = _parse(_canonical(_plain(text), name, friend, True), name, projects, friend)
    return result


def _parse(plain: str, name: str, projects: list[dict], friend: str) -> tuple[str, str | None] | None:
    names = _JARVIS
    if name.lower() not in ("джарвис", "jarvis"):
        names = rf"(?:{_JARVIS}|{re.escape(_plain(name))}\w*)"
    for pattern in _TO_MAIN:
        if re.fullmatch(_FILLER + pattern.replace("{name}", names) + _TAIL, plain):
            return "main", None
    friends = _FRIEND
    if _plain(friend) and not re.fullmatch(_FRIEND, _plain(friend)):
        friends = rf"(?:{_FRIEND}|{re.escape(_plain(friend))}\w*)"
    for pattern in _TO_FRIEND:
        if re.fullmatch(_FILLER + pattern.replace("{name}", friends) + _TAIL, plain):
            return "friend", FRIEND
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
