# write-diploma-agent

Навык для ИИ-агента: полный цикл работы над ВКР, курсовой, НИР или отчётом —
от исследования и текста до проверки и готового DOCX/PDF в «Оформителе».

Плагин работает через публичный Agent API «Оформителя»:

- пишет в Markdown-диалекте ГОСТ 7.32;
- проверяет диалект офлайн и на сервере;
- генерирует и правит рисунки, схемы и графики;
- проверяет источники и текст на признаки ИИ;
- собирает DOCX/PDF с базовым или кастомным стилем;
- извлекает стиль из готового DOCX и переводит DOCX в Markdown.

Работает через HTTPS Agent API «Оформителя» по персональному токену.

## Требования

- Python 3.8+ (только стандартная библиотека);
- любой агент, который читает `SKILL.md` и умеет запускать команды;
- аккаунт «Оформителя» и пакет — для платных операций. `validate` и бесплатные
  сводки работают без пакета.

## Установка

Скачайте ZIP из GitHub Releases или с [оформитель.com/ai-plugin](https://оформитель.com/ai-plugin),
распакуйте и выполните:

```bash
./setup.sh
```

Затем установите навык в каталог агента:

```bash
./install.sh --target auto
```

Установщик сам найдёт `~/.claude` и `~/.agents`. Если нужно явно:

```bash
./install.sh --target claude      # ~/.claude/skills/write-diploma-agent/
./install.sh --target agents      # ~/.agents/skills/write-diploma-agent/
./install.sh --target project --project .
./install.sh --target all
```

Другие флаги: `--path DIR`, `--force`, `--dry-run`, `--uninstall`.

Если не хотите запускать установщик, просто положите папку
`write-diploma-agent/` в:

- `~/.agents/skills/` — opencode, Codex-подобные агенты;
- `~/.claude/skills/` — Claude Code;
- `.agents/skills/` или `.claude/skills/` проекта — локально для проекта.

## Вход

```bash
./scripts/oformitel login
```

Команда покажет ссылку и код. Подтвердите вход в браузере — токен сохранится
локально в `~/.config/oformitel/agent.json`. Токен персональный: не коммитьте
его и не передавайте другим.

Проверка:

```bash
./scripts/oformitel doctor
./scripts/oformitel limits
```

## Быстрый старт

```bash
# офлайн-проверка
python3 scripts/validate.py examples/paper-skeleton.md

# проверка на сервере
./scripts/oformitel validate examples/paper-skeleton.md --profile gost_7.32

# рисунок
./scripts/oformitel figure --description-file examples/figure-flowchart.txt \
  --number 1 --engine flowchart --out out/fig1

# источники и ИИ-текст
./scripts/oformitel sources examples/paper-skeleton.md --no-ai --out out/sources
./scripts/oformitel ai-check examples/paper-skeleton.md --out out/ai

# сборка DOCX/PDF
./scripts/oformitel render examples/paper-skeleton.md \
  --profile gost_7.32 --pdf --out out/build
```

## Команды

| Команда | Что делает |
|---|---|
| `login`, `logout` | вход и отзыв токена |
| `doctor`, `limits` | проверка API и остатки пакета |
| `validate` | проверка Markdown на сервере |
| `render` | сборка DOCX/PDF |
| `sources` | проверка списка источников |
| `ai-check` | оценка текста на признаки ИИ |
| `figure`, `figure-edit`, `figure-render` | генерация, правка и рендер рисунков |
| `read-style`, `ingest` | стиль из DOCX и DOCX → Markdown |
| `styles` | встроенные профили оформления |

`figure-edit` — это AI-правка уже созданного рисунка. Не запускайте `figure`
заново из-за замечаний: новая генерация создаст новый рисунок и спишет ещё
одну единицу пакета. У бесплатного рисунка 3 AI-правки, у пакетного — 5.

Платные POST защищены `Idempotency-Key`: повтор после сетевого сбоя не списывает
пакет второй раз. Если скачивание `render`/`figure` оборвалось, метаданные
(`build.json`/`figure.json`) уже сохранены — повторяйте только скачивание.

## Пакет и бесплатный режим

Без активного пакета доступны:

- офлайн-валидатор;
- бесплатные сводки `sources` и `ai-check`;
- `validate` на сервере.

Платные команды (`render`, `figure`, полный отчёт) вернут понятную ошибку с
предложением продлить пакет. Не обходите лимиты и не просите чужой токен.
Остатки — `./scripts/oformitel limits`.

## Что внутри

```
SKILL.md                 инструкция агенту
references/              диалект, Humanizer, содержание, рисунки, источники
scripts/oformitel        CLI Agent API
scripts/oformitel_http.py HTTP-клиент (stdlib)
scripts/validate.py      офлайн-валидатор
examples/                примеры работы и рисунков
styles/                  базовые и примерные стили
install.sh               установка в каталоги агентов
setup.sh                 проверка Python и прав
```

## Безопасность

- В архиве нет секретов и токенов.
- Токен хранится только на компьютере пользователя.
- `OFORMITEL_API_URL` с `http://` разрешён только для `localhost`/`127.0.0.1`;
  для удалённого сервера — только HTTPS.
- Bearer при скачивании отправляется только на same-origin HTTPS; при
  cross-origin redirect `Authorization` снимается.

## Лицензия

MIT. Серверная часть «Оформителя» и Agent API — отдельный сервис, в этот
репозиторий не входят.
