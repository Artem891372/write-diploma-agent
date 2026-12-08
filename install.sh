#!/usr/bin/env bash
# Установка навыка в каталоги агентов.
#
# Примеры:
#   ./install.sh                         # автоопределение
#   ./install.sh --target all            # ~/.claude и ~/.agents
#   ./install.sh --target project --project .
#   ./install.sh --path ~/skills/write-diploma-agent
#   ./install.sh --uninstall --target all
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
NAME="write-diploma-agent"
MODE="auto"
PROJECT=""
EXPLICIT_PATH=""
FORCE=0
DRY_RUN=0
UNINSTALL=0

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --target) MODE="${2:?--target требует значение}"; shift 2 ;;
    --project) PROJECT="${2:?--project требует путь}"; shift 2 ;;
    --path) EXPLICIT_PATH="${2:?--path требует путь}"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
  esac
done

targets=()
add_target() {
  local path="$1"
  local seen=0
  for existing in "${targets[@]:-}"; do
    [ "$existing" = "$path" ] && seen=1
  done
  [ "$seen" -eq 0 ] && targets+=("$path")
}

if [ -n "$EXPLICIT_PATH" ]; then
  add_target "$EXPLICIT_PATH"
else
  case "$MODE" in
    claude)
      add_target "${CLAUDE_HOME:-$HOME/.claude}/skills/$NAME"
      ;;
    agents)
      add_target "${AGENTS_HOME:-$HOME/.agents}/skills/$NAME"
      ;;
    project)
      project_dir="${PROJECT:-$PWD}"
      add_target "$project_dir/.agents/skills/$NAME"
      add_target "$project_dir/.claude/skills/$NAME"
      ;;
    all)
      add_target "${CLAUDE_HOME:-$HOME/.claude}/skills/$NAME"
      add_target "${AGENTS_HOME:-$HOME/.agents}/skills/$NAME"
      ;;
    auto)
      detected=0
      if [ -d "${CLAUDE_HOME:-$HOME/.claude}" ]; then
        add_target "${CLAUDE_HOME:-$HOME/.claude}/skills/$NAME"
        detected=1
      fi
      if [ -d "${AGENTS_HOME:-$HOME/.agents}" ]; then
        add_target "${AGENTS_HOME:-$HOME/.agents}/skills/$NAME"
        detected=1
      fi
      if [ "$detected" -eq 0 ]; then
        add_target "${AGENTS_HOME:-$HOME/.agents}/skills/$NAME"
      fi
      ;;
    *)
      echo "Неизвестный --target: $MODE (auto, claude, agents, project, all)" >&2
      exit 2
      ;;
  esac
fi

for dest in "${targets[@]}"; do
  case "$dest" in
    */"$NAME") ;;
    *) echo "Отказ: путь должен заканчиваться на /$NAME: $dest" >&2; exit 2 ;;
  esac

  if [ "$UNINSTALL" -eq 1 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "[dry-run] удалить $dest"
    elif [ -d "$dest" ]; then
      rm -rf "$dest"
      echo "Удалено: $dest"
    else
      echo "Нет каталога: $dest"
    fi
    continue
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] установить $SRC → $dest"
    continue
  fi

  if [ -e "$dest" ]; then
    dest_real="$(cd "$dest" && pwd -P)"
    case "$SRC/" in
      "$dest_real/"*)
        echo "Отказ: цель содержит исходный каталог плагина: $dest" >&2
        exit 2
        ;;
    esac
  fi

  if [ -e "$dest" ] && [ "$FORCE" -ne 1 ]; then
    echo "Уже существует: $dest" >&2
    echo "Повторите с --force, чтобы заменить." >&2
    exit 1
  fi
  if [ -e "$dest" ]; then
    rm -rf "$dest"
  fi
  mkdir -p "$dest"
  # Копируем содержимое без служебных каталогов репозитория.
  tar -C "$SRC" \
    --exclude=.git --exclude=.github \
    --exclude=__pycache__ --exclude=.pytest_cache \
    -cf - . | tar -C "$dest" -xf -
  chmod +x "$dest/scripts/oformitel" "$dest/scripts/validate.py" \
    "$dest/setup.sh" "$dest/install.sh" 2>/dev/null || true
  echo "Установлено: $dest"
done

if [ "$UNINSTALL" -eq 0 ]; then
  echo
  echo "Дальше:"
  echo "  cd <каталог плагина> && ./setup.sh"
  echo "  ./scripts/oformitel login"
  echo "  ./scripts/oformitel doctor"
fi
