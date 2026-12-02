# tg-claude-assistant: разговор с Claude Code по телефону

Вы звоните со своего аккаунта Telegram на второй аккаунт (userbot), говорите с Claude, а когда задача готова, он
перезванивает. Полное описание и все настройки: [README.md](README.md) (на английском).

## Прежде чем ставить

- Звонок управляет Claude Code на вашем компьютере. Кто получил ваш основной Telegram, тот управляет и им. По
  умолчанию включён **ограниченный** режим; перед полным доступом прочитайте [SECURITY.md](SECURITY.md).
- Userbot: это неофициальный клиент. Telegram наблюдает за такими аккаунтами и может их заблокировать.
- У каждого своя копия, свои аккаунты Telegram и свой вход в Claude. Пускать других через свою подписку нельзя.

## Что понадобится

- Компьютер, который остаётся включённым (проверено на Windows 11; Linux и macOS не проверялись).
- Python 3.12, [FFmpeg](https://ffmpeg.org/) (`winget install Gyan.FFmpeg`).
- [Claude Code](https://docs.claude.com/en/docs/claude-code): установить и один раз запустить `claude`, чтобы войти.
- Основной аккаунт Telegram и **второй аккаунт на отдельном номере**.
- Около 1 ГБ на диске (пакеты и модель распознавания `small`), с GPU заметно больше.

## Установка (PowerShell)

```powershell
git clone https://github.com/smoscalus/tg-claude-assistant.git
cd tg-claude-assistant
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.lock.txt
python setup.py
python -m assistant
```

`setup.py` спросит номер второго аккаунта, коды из Telegram, ваш основной аккаунт, язык (введите `ru`), модель
распознавания, нужен ли полный доступ (по умолчанию нет) и ставить ли хук «позвони, когда закончишь».

В основном аккаунте разрешите звонки от userbot (*Конфиденциальность → Звонки*, проще добавить его в контакты).
Первый запуск несколько минут скачивает модели. Потом просто позвоните второму аккаунту.

## Права

| `CLAUDE_PERMISSIONS` | Что может Claude |
|---|---|
| `restricted` | читать и менять файлы в своей папке (работник: в своём проекте) и запускать скрипты ассистента |
| `full` | выполнять любые команды без подтверждения |

В ограниченном режиме проекты для работников добавляете только вы, в терминале:
`python scripts/agents.py project-add shop D:/code/shop "описание"` (и `ORCHESTRATOR=true`,
`CLAUDE_WORKDIR=orchestrator` в `.env`).

Дополнительные разрешения: `CLAUDE_ALLOWED_TOOLS=Bash(git status:*);Bash(npm test:*)`. Ограниченный режим не
является песочницей.

## Автозапуск (Windows)

```powershell
python scripts/autostart.py install     # также: status | restart | uninstall
```

## Если не работает

- Нет `.env` или сессии: `python setup.py`.
- Порт занят: ассистент уже запущен.
- Не находит `claude`: пропишите `CLAUDE_BIN` в `.env`.
- Userbot не может дозвониться: проверьте приватность звонков.
- Claude говорит, что ему нельзя: это ограниченный режим.
- Логи: `logs/assistant.log`.
