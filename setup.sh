#!/usr/bin/env bash
# Подготовка распакованного плагина: проверка Python и права на CLI.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Не найден python3. Установите Python 3.8 или новее." >&2
  exit 1
fi

"$PYTHON" - <<'PY'
import sys
if sys.version_info < (3, 8):
    raise SystemExit("Нужен Python 3.8 или новее, найден %s.%s" % sys.version_info[:2])
PY

chmod +x scripts/oformitel scripts/validate.py
echo "Плагин готов. Дальше:"
echo "  ./scripts/oformitel login"
echo "  ./scripts/oformitel doctor"
echo "  ./scripts/oformitel limits"
