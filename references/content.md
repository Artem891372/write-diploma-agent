# Content requirements

How to fill the paper in — what to write and in what shape. Workflow and markup
rules live in `SKILL.md` and `references/dialect.md`.

## Practical focus

A concrete organization/industry, a real problem, a measurable improvement over a
baseline (time, money, risk). Not "research for its own sake" and not "can be
applied in various fields".

## Structure by paper type

**Thesis (ВКР):** Abstract → Contents → Introduction → Normative references →
Terms and definitions → List of abbreviations → chapters (analysis → design →
implementation → testing/evaluation) → [optional «Экономическое обоснование» —
`references/economics.md`] → [optional «Безопасность и экологичность» —
`references/safety.md`] → Conclusion → References → Appendices. The department's
order and titles win.

**Coursework:** shorter, without mandatory economics/safety chapters unless the
department requires them.

**Research report (НИР):** the same reference-section skeleton; chapters follow
the client's plan (analysis, problem statement, methods, precedents), without the
thesis design chapters.

**Appendices:** an opener line `# Приложения`, then each appendix as a normal `#`
heading with its NAME in the text. The service adds the word "Приложение", the
letter, and the `{status=…}` attribute.

## Length and depth

- **Abstract** — shorter and more precise than a retelling of the chapters (soft
  limit 1800 characters, hard 2400). A statistics line with placeholders and full
  words ("страниц", "рисунков", "таблиц", not "с./рис./табл."). Then short
  sentences, one fact each: object, goal, status, a key number, what the set
  includes. No citations, no ";". 5–15 keywords in UPPERCASE.
- **Introduction** ≤6000 characters: context → who/where + why now + what it
  improves → goal → 5–8 tasks → object/subject → novelty → significance →
  structure.
- **Conclusion** ≤6000 characters: 6–9 results, novelty, significance, 2–3
  directions.
- **Depth:** no `###` headings. A `##` subsection is a single substantial block
  (many paragraphs, tables and figures inside). Merge a thin neighbouring `##`
  into its neighbour; the merged heading names all of the content. A `#` chapter
  holds one–three such `##`. No "Conclusions for the section" and no intro
  paragraph right under a chapter heading.

## Reference sections

Abstract, introduction, normative references, conclusion, sources — **no** tables,
figures, formulas, or code. Terms and abbreviations — no figures, formulas, or
code, but a **table is allowed**.

## Terms and abbreviations

One paragraph per entry "Term – definition" (the dash is typed by the author; the
service trims trailing punctuation; no first-line indent) OR a two-column
"term | definition" table (GOST 6.14/6.15). Entries of "Термины и определения",
"Перечень сокращений", and "Нормативные ссылки" get their own subtypes
(`term`/`abbrev`/`normref`) — their look (article numbering, bold up to the dash)
is configured in the style; the author does not mark them up.

## Object, not an organization's data sheet

The organization is a short characterization of the system under study (what is
processed, in which perimeters, who the operator is). Not an institution card:
full legal name, founder, addresses, working hours, director, email, tax IDs,
bank details.

## Finish the calculation — honestly

If the exact number is not in open sources, do not present an invented figure as a
fact. State an explicit assumption, name its basis (class average, published range,
expert estimate), and mark the value as estimated in the text. Then finish the chain
(level, model, measure set) instead of leaving it to an appendix "to be collected on
site".

Domain-specific method: for personal-data protection see `references/fstec.md`. For
other domains use the methodology the department requires.

## Grounds, not the author's device

For each task, write what was done and why it follows from a normative act or from a
fact the act does not contradict. Do not explain how the study is organized, and do
not add self-made scoring scales, selection thresholds, or notes about what was left
out.

## НИР is a stand-alone work

Do not write about transferring into a thesis, the thesis page budget, or "the
thesis practice chapter". The needed pieces are selected for the thesis later; in
the НИР text there is none of that.

## MD и финальный DOCX — разные артефакты

`paper.md` — исходник в диалекте. Финальные `paper.docx` и `paper.pdf`
могут содержать то, чего в MD нет:

- титульный лист;
- ярлыки «ГЛАВА N.»;
- подписи таблиц/рисунков в стиле кафедры;
- обновлённое оглавление с номерами страниц.

Это делается постобработкой (python-docx + LibreOffice UNO), потому что
диалект не умеет произвольный титул и ручные ярлыки глав. Если пересобрать
из MD без шага финализации, титул и «ГЛАВА» исчезнут, а TOC разойдётся
с фактическими страницами.

Правила:

- всегда отдавать вместе `paper.md`, `paper.docx`, `paper.pdf` и скрипт
  финализации;
- в отчёте писать, что именно добавлено постобработкой;
- если методичка требует титул/«ГЛАВА N.», не пытаться получить их
  из MD — делать финализацию;
- `build.json.pages` может быть `null`; считать страницы PDF отдельно
  (PyMuPDF), не полагаться на поле.

## Один абзац — одно утверждение

Абзац держится, если у него есть одно сообщение и первое предложение его
называет. Проверка обратным планом (reverse outlining):

1. Выписать тезис раздела одним предложением.
2. Выписать первые предложения всех абзацев.
3. Проверить: каждое первое предложение работает на тезис раздела?
4. Проверить: каждое следующее предложение связано с предыдущим —
   причиной, контрастом, следствием, уточнением или примером?
5. Абзац, который не ложится в схему, разделить, переставить или убрать.

Типичные поломки:

- в абзаце два сообщения — разделить;
- определение стоит после того, как термин уже использован, — перенести;
- переход заменён общим словом («также», «кроме того») — заменить
  на отношение: «поэтому», «однако», «напротив», «например»;
- абзац начинается с фона, а тезис в конце, — перевернуть;
- абзац повторяет предыдущий другими словами — убрать.

## Слепое чтение

Проверка того, что работа читается без контекста автора. Свежий агент
(субагент или новый чат) получает только текст работы, без плана,
переписки и подсказок, и отвечает:

1. Какой вопрос исследуется?
2. Какие задачи поставлены?
3. Какой главный вывод?
4. Какими источниками он подтверждён?
5. Что в работе противоречит чему?

Если ответы не совпадают с замыслом, проблема не в стиле, а в аргументе:
тезис не сформулирован, задачи не связаны с главами, вывод не следует
из глав. Править надо структуру, а не формулировки.
