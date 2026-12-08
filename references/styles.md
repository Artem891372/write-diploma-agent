# Стили: базовый и кастомный

## Базовые стили

В архиве:

- `styles/gost_7.32.yml` — ГОСТ 7.32-2017, обычная студенческая работа;
- `styles/gost_2.105.yml` — ГОСТ 2.105 с рамкой 2.104 (ЕСКД);
- `styles/custom.example.yml` — пример кастомного стиля кафедры;
- `styles/coursework.example.yml` — курсовая на базе 7.32 с минимумом 10 источников.

`--profile` на сервере принимает только реальные пресеты из `styles/`
(`gost_7.32`, `gost_2.105`). Остальное — через `--style <файл>.yml`.

Команда:

```bash
./scripts/oformitel render paper.md --profile gost_7.32 --pdf --out out/build
./scripts/oformitel render paper.md --profile gost_2.105 --pdf --out out/build
```

`--profile` ищет файл в `styles/` на сервере. Базовые пресеты уже лежат в repo
`styles/`.

## Кастомный стиль

Два пути.

### 1. Из готового DOCX

Если у пользователя есть пример оформления:

```bash
./scripts/oformitel read-style sample.docx --out styles/kafedra.yml
```

Затем проверьте YAML:

- `name` — уникальное имя;
- `base: gost_7.32` (или `gost_2.105`);
- поля, шрифт, интервалы, заголовки, подписи, список источников.

Используйте:

```bash
./scripts/oformitel render paper.md --style styles/kafedra.yml --pdf --out out/build
```

### 2. Вручную из шаблона

Скопируйте `styles/custom.example.yml` и измените только то, что требует
методичка. Пример:

```yaml
style:
  name: kafedra_2026
  base: gost_7.32
  version: 1

  defaults:
    font: {family: "Times New Roman", size: 14}
    typography:
      hyphenation: true
      quotes: ru

  subtypes:
    body:
      first_line: 1.25cm
      line_spacing: 1.5
    heading.1:
      page_break_before: true

  sections:
    default_page:
      margins: {l: 30mm, r: 15mm, t: 20mm, b: 20mm}
```

Полный формат — `references/style-format.md`. Неизвестные поля внутри объектов
запрещены; неизвестные ключи подтипов допустимы.

## Наследование заголовков

`heading.2` в базовом ГОСТ наследует `heading.1`:

```yaml
heading.1: {align: center, caps: true, bold: true}
heading.2: {inherit: "heading.1", page_break_before: false}
```

Поэтому `heading.2` получит и `align: center`, и `caps: true`, если их не
перекрыть. В методичке, где главы идут прописными по центру, а параграфы —
строчными с абзацного отступа, нужно явно:

```yaml
heading.2:
  align: left
  caps: false
  first_line: 1.25cm
  bold: true
  page_break_before: false
```

Если параграфы тоже должны быть по центру:

```yaml
heading.2:
  align: center
  caps: false
  first_line: 0
  bold: true
```

Проверять в PDF: подраздел не должен быть ПРОПИСНЫМИ и не должен
унаследовать `page_break_before` от главы.

## Что проверить перед сборкой

- формат страницы и поля;
- шрифт и кегль основного текста;
- абзацный отступ и интервал;
- заголовки: с новой страницы / прописные / полужирные;
- подписи таблиц и рисунков;
- список источников;
- рамка и графы штампа для 2.105;
- нумерация страниц (титул без номера).

Если методичка противоречит базовому ГОСТу — **методичка важнее**. Стиль
должен повторять её, а не «идеальный ГОСТ».
