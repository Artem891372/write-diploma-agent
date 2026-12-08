#!/usr/bin/env python3
"""CLI «Оформителя» для агента: публичный Agent API.

Вход — ``oformitel login``: ссылка и код подтверждения в браузере, затем
локальный bearer-токен. Токен лежит в ``~/.config/oformitel/agent.json``
(``XDG_CONFIG_HOME`` поддерживается), права файла — ``0600``. Внутри:
``{access_token, token_id, expires_at, api_url}``.

Клиент собран только на стандартной библиотеке: работает на Python 3.8+ без
``requests``. PyYAML нужен лишь для чтения YAML-стиля через ``--style``;
JSON-стиль читается всегда.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DEFAULT_API_URL = "https://xn--e1afkbjaosn1g.com"
AGENT_PREFIX = "/api/agent/v1"
# User-Agent уходит в HTTP-заголовок, а он кодируется в latin-1: кириллица
# в домене ломает urllib. Домен — в punycode.
USER_AGENT = "write-diploma-agent/1.0 (+https://xn--e1afkbjaosn1g.com)"
DEFAULT_TIMEOUT = 60.0
LONG_TIMEOUT = 900.0
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_DEVICE_TTL = 600
LOGIN_MESSAGE = "Выполните `oformitel login`."

# Названия инструментов для человекочитаемого `limits`.
TOOL_LABELS = {
    "editor": "сборка",
    "format": "форматирование",
    "framedoc": "наложение рамки",
    "verify": "проверка источников",
    "ai_text": "проверка на ИИ",
    "ai_rewrite": "переписывание",
    "figure": "рисунок",
    "diary": "дневник",
    "practice": "пакет практики",
    "spec": "спецификация",
}


class CliError(Exception):
    """Понятная пользователю ошибка без трейсбека."""

    exit_code = 1


class LoginRequired(CliError):
    """Нет токена или сервер ответил 401."""


class NetworkError(CliError):
    """Сеть недоступна, запрос не дошёл или оборвался."""


class ApiError(CliError):
    """Сервер вернул JSON-ошибку Agent API."""

    def __init__(self, status: int, message: str, code: str = "",
                 payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.payload = payload


# ── токен и конфигурация ────────────────────────────────────────────────────

def config_dir() -> Path:
    """Каталог конфигурации: OFORMITEL_CONFIG_DIR / XDG_CONFIG_HOME / ~/.config."""
    override = (os.environ.get("OFORMITEL_CONFIG_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg).expanduser()
    return Path("~/.config").expanduser()


def token_path() -> Path:
    """Путь к файлу токена агента."""
    return config_dir() / "oformitel" / "agent.json"


def load_token() -> dict[str, Any] | None:
    """Прочитать токен; ``None`` — файла ещё нет."""
    path = token_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(
            f"Не удалось прочитать {path}: {exc}. Выполните `oformitel login`."
        ) from None
    if not isinstance(data, dict) or not data.get("access_token"):
        raise CliError(
            f"Файл токена {path} повреждён. Выполните `oformitel login`."
        )
    return data


def save_token(data: dict[str, Any]) -> Path:
    """Атомарно записать токен с правами 0600 и каталогом 0700."""
    path = token_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Каталог с токеном не должен быть доступен другим пользователям.
        os.chmod(path.parent, 0o700)
    except OSError as exc:
        raise CliError(
            f"Не удалось установить права 0700 на {path.parent}: {exc}") from None
    payload = {
        "access_token": str(data.get("access_token") or ""),
        "token_id": str(data.get("token_id") or ""),
        "expires_at": str(data.get("expires_at") or ""),
        "api_url": str(data.get("api_url") or DEFAULT_API_URL),
    }
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except OSError as exc:
        raise CliError(f"Не удалось сохранить токен {path}: {exc}") from None
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return path


def remove_token() -> None:
    """Удалить файл токена, если он есть."""
    try:
        token_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise CliError(f"Не удалось удалить {token_path()}: {exc}") from None


def api_url() -> str:
    """Адрес API: env важнее сохранённого в токене, затем боевой сайт."""
    raw = (os.environ.get("OFORMITEL_API_URL") or "").strip()
    if raw:
        return raw.rstrip("/")
    try:
        saved = load_token()
    except CliError:
        saved = None
    if saved and saved.get("api_url"):
        return str(saved["api_url"]).rstrip("/")
    return DEFAULT_API_URL


def _normalized_base() -> str:
    """Привести адрес к ASCII (IDN), проверить схему и убрать хвостовой слэш."""
    raw = api_url()
    if "://" not in raw:
        raw = "https://" + raw
    parts = urllib.parse.urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    if scheme not in ("http", "https"):
        raise CliError(
            f"OFORMITEL_API_URL: поддерживаются только http/https, "
            f"а не {scheme or 'пустая схема'}.")
    host = parts.hostname or ""
    if not host:
        raise CliError("OFORMITEL_API_URL: в адресе нет хоста.")
    if scheme == "http" and host.lower() not in ("localhost", "127.0.0.1",
                                                  "::1"):
        raise CliError(
            "OFORMITEL_API_URL: http:// разрешён только для localhost/"
            "127.0.0.1. Для удалённого сервера используйте https://.")
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except UnicodeError:
        host_ascii = host
    # IPv6-хост в URL должен быть в квадратных скобках.
    netloc = f"[{host_ascii}]" if ":" in host_ascii else host_ascii
    if parts.port:
        netloc += f":{parts.port}"
    path = parts.path.rstrip("/")
    return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))


def _url(path: str) -> str:
    """Склеить базовый адрес и путь Agent API."""
    if path.startswith(("http://", "https://")):
        return path
    base = _normalized_base()
    if path == "/healthz":
        # healthz всегда корневой, даже если OFORMITEL_API_URL содержит
        # /api/agent/v1: doctor не должен проверять префиксную заглушку.
        parts = urllib.parse.urlsplit(base)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc,
                                        "/healthz", "", ""))
    if not path.startswith("/"):
        path = "/" + path
    base_has_prefix = base.rstrip("/").endswith(AGENT_PREFIX)
    if base_has_prefix and path.startswith(AGENT_PREFIX + "/"):
        path = path[len(AGENT_PREFIX):]
    if (path != AGENT_PREFIX and not path.startswith(AGENT_PREFIX + "/")
            and not base_has_prefix):
        path = AGENT_PREFIX + path
    return base + path


def _absolute(url: str) -> str:
    """Абсолютная ссылка из ответа API (обычно путь /api/agent/v1/...)."""
    if url.startswith(("http://", "https://")):
        return url
    base = _normalized_base()
    if not url.startswith("/"):
        url = "/" + url
    if (base.rstrip("/").endswith(AGENT_PREFIX)
            and url.startswith(AGENT_PREFIX + "/")):
        url = url[len(AGENT_PREFIX):]
    return base + url


def _require_token() -> str:
    """Токен для Bearer-запроса или понятная ошибка входа."""
    token = load_token()
    if not token or not token.get("access_token"):
        raise LoginRequired(LOGIN_MESSAGE)
    return str(token["access_token"])


# ── HTTP ────────────────────────────────────────────────────────────────────

def _timeout(long: bool = False) -> float:
    """Таймаут запроса; сборка/рисунки ждут дольше обычных проверок."""
    raw = (os.environ.get("OFORMITEL_HTTP_TIMEOUT") or "").strip()
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            pass
    return LONG_TIMEOUT if long else DEFAULT_TIMEOUT


def _raw_request(method: str, url: str, *, data: bytes | None = None,
                 token: str = "", headers: dict[str, str] | None = None,
                 timeout: float | None = None) -> tuple[int, bytes]:
    """HTTP-запрос без разбора JSON; ошибка статуса возвращается числом."""
    # Стандартный urllib переносит Authorization на cross-origin redirect.
    # Устанавливаем opener с безопасным обработчиком до первого запроса.
    _ensure_safe_redirects()
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Accept", "application/json, */*")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(
                request, timeout=timeout if timeout is not None
                else _timeout()) as response:
            return int(getattr(response, "status", 200)), response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        finally:
            exc.close()
        return int(exc.code), body
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise NetworkError(
            f"Не удалось связаться с {url}: {reason}") from None
    except (TimeoutError, OSError) as exc:
        raise NetworkError(
            f"Не удалось связаться с {url}: {exc}") from None


def _decode(body: bytes) -> Any:
    """JSON из ответа; не-JSON оставляем строкой для текста ошибки."""
    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _raise_api(status: int, payload: Any, fallback: str) -> None:
    """Превратить JSON-envelope ошибки в исключение без трейсбека."""
    code = ""
    message = ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
            message = str(error.get("message") or "")
        elif isinstance(error, str):
            message = error
    if status == 401:
        raise LoginRequired(LOGIN_MESSAGE)
    if not message:
        if isinstance(payload, str) and payload:
            message = payload[:500]
        else:
            message = fallback
    raise ApiError(status, message, code, payload)


def _api(method: str, path: str, *, payload: Any = None, token: str = "",
         idem_key: str = "", long: bool = False,
         raw_data: bytes | None = None,
         content_type: str = "") -> tuple[Any, Any]:
    """Запрос к Agent API; возвращает ``(data, envelope)``.

    При наличии ``idem_key`` один раз повторяет сетевой сбой или 502/503/504
    с тем же ключом: платная ручка не должна списываться дважды.
    """
    url = _url(path)
    data: bytes | None = raw_data
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    elif content_type:
        headers["Content-Type"] = content_type
    if idem_key:
        headers["Idempotency-Key"] = idem_key

    attempts = 2 if idem_key else 1
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            status, body = _raw_request(
                method, url, data=data, token=token, headers=headers,
                timeout=_timeout(long))
        except NetworkError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(1)
                continue
            raise
        decoded = _decode(body)
        if 200 <= status < 300:
            if isinstance(decoded, dict) and decoded.get("ok") is False:
                _raise_api(status, decoded, "Сервис сообщил об ошибке.")
            if isinstance(decoded, dict) and decoded.get("ok") is True:
                return decoded.get("data"), decoded
            return decoded, None
        if status in (502, 503, 504) and attempt + 1 < attempts:
            last_exc = ApiError(status, "Сервис временно недоступен.",
                                payload=decoded)
            time.sleep(1)
            continue
        _raise_api(status, decoded,
                   f"Ошибка API ({status}).")
    raise last_exc or ApiError(500, "Неизвестная ошибка API.")


def _api_data(method: str, path: str, **kwargs: Any) -> Any:
    """Только ``data`` из успешного envelope."""
    data, _meta = _api(method, path, **kwargs)
    return data


def _is_loopback_host(host: str) -> bool:
    """Локальный хост, для которого допустим http:// только в разработке."""
    return host.lower() in ("localhost", "127.0.0.1", "::1")


def _origin(url: str) -> tuple[str, str, int] | None:
    """Схема, хост и порт URL; ``None`` для некорректного адреса."""
    try:
        parts = urllib.parse.urlsplit(url)
        scheme = (parts.scheme or "").lower()
        if scheme not in ("http", "https"):
            return None
        default_port = 443 if scheme == "https" else 80
        return scheme, (parts.hostname or "").lower(), parts.port or default_port
    except ValueError:
        return None


def _same_origin_trusted(left: str, right: str) -> bool:
    """Same-origin и защищённый канал: HTTPS или localhost HTTP."""
    left_origin = _origin(left)
    right_origin = _origin(right)
    if not left_origin or not right_origin or left_origin != right_origin:
        return False
    scheme, host, _port = left_origin
    return scheme == "https" or (scheme == "http" and _is_loopback_host(host))


def _same_origin_https(url: str) -> bool:
    """Можно ли отправить Bearer на скачивание.

    Имя сохранено для совместимости: кроме same-origin HTTPS разрешаем
    same-origin HTTP для localhost/127.0.0.1, если локальный API так настроен.
    """
    return _same_origin_trusted(url, _normalized_base())


def _remove_header_any_case(request, name: str) -> None:
    """Удалить заголовок из ``headers`` и ``unredirected_hdrs``.

    ``urllib`` нормализует имя ``Proxy-Authorization`` в
    ``Proxy-authorization``, поэтому ``Request.remove_header`` с точным именем
    его не находит. Удаляем без учёта регистра из обоих хранилищ.
    """
    wanted = name.lower()
    for store in (request.headers, request.unredirected_hdrs):
        for key in list(store):
            if key.lower() == wanted:
                del store[key]


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Не переносить Bearer на другой origin при redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_request = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if (new_request is not None
                and not _same_origin_trusted(req.full_url,
                                             new_request.full_url)):
            # urllib копирует заголовки исходного запроса, включая
            # Authorization. На чужом origin или при downgrade токен лишний.
            _remove_header_any_case(new_request, "Authorization")
            _remove_header_any_case(new_request, "Proxy-Authorization")
        return new_request


_SAFE_REDIRECTS_INSTALLED = False


def _ensure_safe_redirects() -> None:
    """Один раз установить opener с безопасной обработкой redirect."""
    global _SAFE_REDIRECTS_INSTALLED
    if _SAFE_REDIRECTS_INSTALLED:
        return
    urllib.request.install_opener(
        urllib.request.build_opener(_SafeRedirectHandler()))
    _SAFE_REDIRECTS_INSTALLED = True


def _download(url: str, token: str, dest: Path, *, long: bool = False) -> None:
    """Скачать артефакт; Bearer — same-origin HTTPS или localhost HTTP."""
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CliError(f"Не удалось создать каталог {dest.parent}: "
                       f"{exc}") from None
    absolute = _absolute(url)
    # Не утекаем токеном на CDN, удалённый HTTP или чужой origin. Локальный
    # HTTP разрешён только для localhost/127.0.0.1/::1.
    download_token = token if _same_origin_https(absolute) else ""
    status, body = _raw_request(
        "GET", absolute, token=download_token, timeout=_timeout(long))
    if status >= 400:
        _raise_api(status, _decode(body), f"Не удалось скачать {absolute}")
    try:
        dest.write_bytes(body)
    except OSError as exc:
        raise CliError(f"Не удалось записать {dest}: {exc}") from None


# ── файлы, стиль, multipart ─────────────────────────────────────────────────

def _read_text(path: Path) -> str:
    """Прочитать MD/TXT как UTF-8 с понятной ошибкой."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(f"Не удалось прочитать {path}: {exc}") from None
    except UnicodeDecodeError as exc:
        raise CliError(f"{path} не похож на UTF-8: {exc}") from None


def _read_ai_text(path: Path) -> str:
    """Текст для ai-check: MD/TXT, DOCX (stdlib), PDF — с понятным отказом."""
    suffix = path.suffix.lower()
    if suffix == ".docx":
        import zipfile
        import xml.etree.ElementTree as ET

        try:
            with zipfile.ZipFile(path) as archive:
                xml = archive.read("word/document.xml")
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            raise CliError(f"Не удалось прочитать DOCX {path}: {exc}") from None
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            raise CliError(f"Повреждён DOCX {path}: {exc}") from None
        paragraphs: list[str] = []
        for paragraph in root.iter(ns + "p"):
            chunks: list[str] = []
            for node in paragraph.iter():
                if node.tag == ns + "t" and node.text:
                    chunks.append(node.text)
                elif node.tag == ns + "tab":
                    chunks.append("\t")
                elif node.tag == ns + "br":
                    chunks.append("\n")
            line = "".join(chunks).strip()
            if line:
                paragraphs.append(line)
        return "\n\n".join(paragraphs)
    if suffix == ".pdf":
        raise CliError(
            "PDF не разбирается HTTP-клиентом без зависимостей: сохраните "
            "текст в .md/.txt или проверьте PDF на сайте «Оформителя».")
    return _read_text(path)


def load_style(path: str) -> dict[str, Any]:
    """Прочитать inline-стиль: JSON всегда, YAML — только с PyYAML."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise CliError(f"Нет файла стиля: {p}")
    text = _read_text(p)
    try:
        data = json.loads(text)
    except ValueError:
        try:
            import yaml  # type: ignore
        except ImportError:
            raise CliError(
                "Установите PyYAML (`pip install PyYAML`) или сохраните стиль "
                "в профиле как JSON: файл .json читается без зависимостей."
            ) from None
        try:
            data = yaml.safe_load(text)
        except Exception as exc:  # noqa: BLE001 — PyYAML бывает разным
            raise CliError(f"Не удалось разобрать стиль {p}: {exc}") from None
    if isinstance(data, dict) and isinstance(data.get("style"), dict):
        data = data["style"]
    if not isinstance(data, dict):
        raise CliError(f"Стиль {p}: ожидался JSON/YAML-объект style.")
    return data


def _multipart(path: Path, field: str = "file") -> tuple[bytes, str]:
    """Тело multipart/form-data с одним файлом (без requests)."""
    boundary = "----oformitel" + uuid.uuid4().hex
    name = path.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
    quoted = urllib.parse.quote(path.name)
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; '
        f'filename="{name}"; filename*=UTF-8\'\'{quoted}\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise CliError(f"Не удалось прочитать {path}: {exc}") from None
    return head + payload + tail, (
        f"multipart/form-data; boundary={boundary}")


def _safe_name(name: str) -> str:
    """Имя файла без разделителей пути и мусорных символов."""
    base = re.sub(r"[^\w.\-А-Яа-яЁё]+", "-", (name or "").strip(),
                  flags=re.UNICODE)
    return base.strip("-.") or "paper"


def _default_out(stem: str, kind: str = "") -> Path:
    """Каталог результата по умолчанию."""
    name = f"{stem}-{kind}" if kind else stem
    return Path.cwd() / "oformitel-out" / name


def _out_dir(raw: str | None, stem: str, kind: str = "") -> Path:
    """Каталог результата: явный --out или oformitel-out/<stem>-<kind>."""
    path = Path(raw).expanduser() if raw else _default_out(stem, kind)
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(path: Path, data: Any) -> None:
    """Сохранить JSON с отступами и переводом строки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def _print(data: Any) -> None:
    """Вывести JSON в stdout."""
    print(json.dumps(data, ensure_ascii=False, indent=2))


# ── login / logout ─────────────────────────────────────────────────────────

def _device_name() -> str:
    """Человеческое имя устройства для страницы подтверждения."""
    host = (os.environ.get("HOSTNAME") or "").strip()
    if not host:
        try:
            host = os.uname().nodename
        except (AttributeError, OSError):
            host = "cli"
    return host[:120] or "write-diploma-agent"


def cmd_login(_args) -> int:
    """Device flow: показать ссылку/код, дождаться токена и сохранить его."""
    start = _api_data("POST", "/device/start", payload={
        "client_name": "write-diploma-agent",
        "device_name": _device_name(),
    })
    if not isinstance(start, dict) or not start.get("device_code"):
        raise CliError("Сервис не выдал код устройства. Повторите позже.")
    device_code = str(start["device_code"])
    user_code = str(start.get("user_code") or "")
    verify = str(start.get("verification_uri_complete")
                 or start.get("verification_uri") or "")
    interval = start.get("interval")
    try:
        interval = max(0.0, float(interval if interval is not None
                                  else DEFAULT_POLL_INTERVAL))
    except (TypeError, ValueError):
        interval = DEFAULT_POLL_INTERVAL
    try:
        expires_in = max(1, int(start.get("expires_in") or DEFAULT_DEVICE_TTL))
    except (TypeError, ValueError):
        expires_in = DEFAULT_DEVICE_TTL

    print("Вход в «Оформитель»")
    if verify:
        print(f"1. Откройте ссылку: {verify}")
    if user_code:
        print(f"2. Подтвердите код: {user_code}")
    print("Ожидаю подтверждения в браузере...")

    deadline = time.monotonic() + expires_in
    access_token = ""
    expires_at = ""
    while True:
        try:
            token_data = _api_data("POST", "/device/token", payload={
                "device_code": device_code})
        except ApiError as exc:
            if exc.code == "AUTHORIZATION_PENDING":
                if time.monotonic() >= deadline:
                    raise CliError(
                        "Код устройства истёк. Запустите `oformitel login` "
                        "заново.") from None
                time.sleep(interval)
                continue
            if exc.code == "SLOW_DOWN":
                if time.monotonic() >= deadline:
                    raise CliError(
                        "Код устройства истёк. Запустите `oformitel login` "
                        "заново.") from None
                error = ((exc.payload or {}).get("error")
                         if isinstance(exc.payload, dict) else {}) or {}
                try:
                    interval = max(interval + 1.0,
                                   float(error.get("interval") or 0))
                except (TypeError, ValueError):
                    interval += 1.0
                time.sleep(interval)
                continue
            raise
        if not isinstance(token_data, dict) or not token_data.get("access_token"):
            raise CliError("Сервис не вернул access_token. Повторите login.")
        access_token = str(token_data["access_token"])
        expires_at = str(token_data.get("expires_at") or "")
        token_id = str(token_data.get("token_id") or "")
        break

    email = ""
    try:
        me = _api_data("GET", "/me", token=access_token)
        if isinstance(me, dict):
            token_id = str(me.get("token_id") or token_id)
            email = str(me.get("email") or "")
    except Exception as exc:  # noqa: BLE001 — /me только дополняет токен
        print(f"Предупреждение: не удалось уточнить устройство: {exc}",
              file=sys.stderr)

    path = save_token({
        "access_token": access_token,
        "token_id": token_id,
        "expires_at": expires_at,
        "api_url": api_url(),
    })
    print("Готово: токен сохранён.")
    if email:
        print(f"Аккаунт: {email}")
    print(f"Токен: {path} (права 0600)")
    print("Проверьте доступ: ./scripts/oformitel limits")
    return 0


def cmd_logout(_args) -> int:
    """Отозвать токен на сервере и удалить файл даже при 401/сети."""
    warning = ""
    try:
        token = load_token()
    except CliError as exc:
        warning = str(exc)
        print(f"Предупреждение: {warning}", file=sys.stderr)
        token = None
    if token and token.get("access_token"):
        try:
            _api_data("POST", "/logout", token=str(token["access_token"]))
        except CliError as exc:
            # 401 или сеть: локальный файл всё равно удаляем.
            warning = str(exc)
            print(f"Предупреждение: {warning}", file=sys.stderr)
    remove_token()
    result = {"ok": True, "logged_out": True}
    if warning:
        result["warning"] = warning
    _print(result)
    return 0


# ── doctor / limits ────────────────────────────────────────────────────────

def _package_line(package: dict[str, Any]) -> str:
    """Строка о пакете для doctor/limits."""
    if not package or not package.get("active"):
        return "Пакет: не активен (доступны только бесплатные операции)."
    title = package.get("title") or package.get("sku") or "активен"
    expires = package.get("expires_at") or ""
    days = package.get("days_left")
    tail = f", осталось {days} дн." if days is not None else ""
    return f"Пакет: {title}, до {expires}{tail}"


def _print_limits(data: dict[str, Any]) -> None:
    """Человекочитаемые остатки и предупреждения из GET /limits."""
    account = data.get("account") or {}
    email = account.get("email") or "—"
    user_id = account.get("user_id") or "—"
    print(f"Аккаунт: {email} ({user_id})")
    print(_package_line(data.get("package") or {}))
    limits = data.get("limits") or {}
    if isinstance(limits, dict) and limits:
        print("Лимиты:")
        for tool, info in limits.items():
            label = TOOL_LABELS.get(tool, tool)
            if not isinstance(info, dict):
                print(f"  {label:<22} {info}")
                continue
            print(f"  {label:<22} {info.get('used', 0)} / "
                  f"{info.get('limit', 0)}  "
                  f"осталось {info.get('remaining', 0)}")
    daily = data.get("daily") or {}
    if daily:
        print(f"Суточные сборки: {daily.get('used', 0)} / "
              f"{daily.get('limit', 0)}, осталось {daily.get('remaining', 0)}")
    warnings = data.get("warnings") or []
    print("Предупреждения:")
    if warnings:
        for warning in warnings:
            if isinstance(warning, dict):
                severity = warning.get("severity") or "info"
                message = warning.get("message") or warning.get("code") or ""
            else:
                severity, message = "info", str(warning)
            print(f"  [{severity}] {message}")
    else:
        print("  нет")


def cmd_limits(args) -> int:
    """Остатки пакета: человекочитаемо или JSON по --json."""
    data = _api_data("GET", "/limits", token=_require_token())
    if args.json:
        _print(data)
    else:
        _print_limits(data if isinstance(data, dict) else {})
    return 0


def cmd_doctor(_args) -> int:
    """Проверить healthz, вход и лимиты; без трейсбеков."""
    print("Оформитель: HTTP-режим")
    print(f"API: {_normalized_base()}")
    print(f"Токен: {token_path()}")
    health_ok = False
    try:
        health = _api_data("GET", "/healthz")
        health_ok = True
        if isinstance(health, dict):
            status = health.get("status") or ("ok" if health.get("ok") else "")
        else:
            status = str(health or "ok")
        print(f"healthz: {status or 'ok'}")
    except CliError as exc:
        print(f"healthz: ошибка — {exc}")

    try:
        token = load_token()
    except CliError as exc:
        print(f"Токен: ошибка — {exc}")
        return 1
    if not token:
        print(f"Токен: нет. {LOGIN_MESSAGE}")
        return 1

    token_value = str(token.get("access_token") or "")
    try:
        me = _api_data("GET", "/me", token=token_value)
        limits = _api_data("GET", "/limits", token=token_value)
    except LoginRequired:
        print(f"Вход: {LOGIN_MESSAGE}")
        return 1
    except CliError as exc:
        print(f"Вход: ошибка — {exc}")
        return 1

    if isinstance(me, dict):
        print(f"Аккаунт: {me.get('email') or '—'} "
              f"({me.get('user_id') or '—'})")
        print(f"Устройство: {me.get('token_id') or '—'}")
        package = (me.get("package") or {})
        print(_package_line({
            "active": package.get("active"),
            "title": package.get("title"),
            "expires_at": package.get("expires_at"),
        }))
    if isinstance(limits, dict):
        warnings = limits.get("warnings") or []
        print(f"Предупреждений: {len(warnings)}")
        for warning in warnings:
            if isinstance(warning, dict):
                print(f"  [{warning.get('severity') or 'info'}] "
                      f"{warning.get('message') or warning.get('code') or ''}")
            else:
                print(f"  [info] {warning}")
    return 0 if health_ok else 1


# ── validate / render ──────────────────────────────────────────────────────

def _style_payload(args) -> dict[str, Any] | None:
    """Inline-стиль из --style или None."""
    return load_style(args.style) if getattr(args, "style", None) else None


def cmd_validate(args) -> int:
    """POST /validate: findings и код 1 при hard-error."""
    md = Path(args.file).expanduser().resolve()
    source = _read_text(md)
    payload: dict[str, Any] = {"source": source, "kind": "md"}
    if args.profile:
        payload["profile"] = args.profile
    style = _style_payload(args)
    if style is not None:
        payload["style"] = style
    data = _api_data("POST", "/validate", payload=payload,
                     token=_require_token())
    data = data if isinstance(data, dict) else {}
    valid = bool(data.get("valid"))
    findings = data.get("findings") or []
    result = {
        "ok": valid,
        "file": str(md),
        "style": args.style or args.profile or "gost_7.32",
        "valid": valid,
        "hard_error": not valid,
        "findings": findings,
    }
    _print(result)
    return 0 if valid else 1


def cmd_render(args) -> int:
    """POST /render JSON, затем скачать DOCX/PDF по Bearer-ссылкам."""
    md = Path(args.file).expanduser().resolve()
    source = _read_text(md)
    out = _out_dir(args.out, _safe_name(md.stem), "build")
    name = _safe_name(args.name or md.stem)
    formats = ["docx"] + (["pdf"] if args.pdf else [])
    payload: dict[str, Any] = {
        "source": source,
        "kind": "md",
        "formats": formats,
    }
    if args.profile:
        payload["profile"] = args.profile
    style = _style_payload(args)
    if style is not None:
        payload["style"] = style

    token = _require_token()
    # Один ключ на всю операцию, включая внутренний retry.
    idem_key = str(uuid.uuid4())
    data = _api_data("POST", "/render", payload=payload, token=token,
                     idem_key=idem_key, long=True)
    data = data if isinstance(data, dict) else {}
    artifacts = data.get("artifacts") or {}
    build_json = out / "build.json"
    result: dict[str, Any] = {
        # Пишем метаданные сразу после платного POST: даже если скачивание
        # оборвётся, пользователь сможет повторить GET по job_id/artifacts.
        "ok": False,
        "file": str(md),
        "style": args.style or args.profile or "gost_7.32",
        "profile": args.profile,
        "job_id": data.get("job_id"),
        "artifacts": artifacts,
        "downloads": {},
        "download_errors": [],
        "pdf_error": data.get("pdf_error"),
        "pages": data.get("pages"),
        "findings": data.get("findings") or [],
        "local_out": str(out),
        "build_json": str(build_json),
    }
    _write_json(build_json, result)
    saved: dict[str, str] = {}
    for fmt in ("docx", "pdf"):
        url = artifacts.get(fmt)
        if not url:
            continue
        dest = out / f"{name}.{fmt}"
        try:
            _download(str(url), token, dest, long=True)
        except LoginRequired:
            # Артефакт защищён тем же токеном: 401 должен вести на login,
            # а не выглядеть как обычная ошибка скачивания.
            raise
        except (CliError, OSError) as exc:
            result["download_errors"].append({
                "format": fmt,
                "url": str(url),
                "error": str(exc),
            })
            continue
        saved[fmt] = str(dest)
    if "docx" in formats and not saved.get("docx") and not any(
            item.get("format") == "docx"
            for item in result["download_errors"]):
        result["download_errors"].append({
            "format": "docx",
            "error": "API не вернул ссылку на DOCX для запрошенного формата.",
        })
    try:
        (out / f"{name}.md").write_text(source, encoding="utf-8")
    except OSError as exc:
        result["download_errors"].append({"format": "md", "error": str(exc)})
    errors = result["download_errors"]
    result.update({
        "ok": not errors,
        "docx": saved.get("docx"),
        "pdf": saved.get("pdf"),
        "downloads": saved,
    })
    if errors:
        result["error"] = (
            f"Сборка сохранена: job_id={result.get('job_id') or '—'}; "
            f"метаданные и ссылки — {build_json}. "
            "Повторите только скачивание, новый POST не нужен.")
    _write_json(build_json, result)
    _print(result)
    return 0 if not errors else 1


# ── DOCX → MD / style ──────────────────────────────────────────────────────

def _ingest_docx(path: Path, token: str) -> dict[str, Any]:
    """Общий POST /ingest/docx для read-style и ingest."""
    body, content_type = _multipart(path)
    data = _api_data("POST", "/ingest/docx", raw_data=body,
                     content_type=content_type, token=token, long=True)
    return data if isinstance(data, dict) else {}


def cmd_read_style(args) -> int:
    """Извлечь стиль из DOCX и сохранить его как JSON (валидный YAML)."""
    docx = Path(args.file).expanduser().resolve()
    data = _ingest_docx(docx, _require_token())
    style = data.get("style")
    if not isinstance(style, dict):
        raise CliError("Не удалось извлечь стиль из DOCX: сервис вернул пусто.")
    out = Path(args.out).expanduser()
    if out.is_dir() or not out.suffix:
        out = out / f"{_safe_name(docx.stem)}.json"
    out = out.resolve()
    _write_json(out, style)
    _print({
        "ok": True,
        "file": str(docx),
        "style": str(out),
        "style_name": data.get("style_name"),
        "warnings": data.get("style_warns") or [],
    })
    return 0


def cmd_ingest(args) -> int:
    """DOCX → MD-диалект; сохранить Markdown и служебные поля."""
    docx = Path(args.file).expanduser().resolve()
    data = _ingest_docx(docx, _require_token())
    md = data.get("md")
    if not isinstance(md, str) or not md.strip():
        raise CliError("Сервис не вернул Markdown для DOCX.")
    if args.out:
        out = Path(args.out).expanduser()
        if out.suffix.lower() == ".md":
            dest = out.resolve()
        else:
            dest = (out / f"{_safe_name(docx.stem)}.md").resolve()
    else:
        dest = (_out_dir(None, _safe_name(docx.stem), "md")
                / f"{_safe_name(docx.stem)}.md").resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(md, encoding="utf-8")
    _print({
        "ok": True,
        "file": str(docx),
        "md": str(dest),
        "style_name": data.get("style_name"),
        "warnings": data.get("style_warns") or [],
    })
    return 0


# ── источники и ИИ-текст ───────────────────────────────────────────────────

_BIB_HEAD = re.compile(
    r"(?i)^\s*#{1,6}\s+(список\s+использованных\s+источников|"
    r"список\s+литературы|библиографический\s+список)\s*$")


def _bibliography(md: str) -> str:
    """Вырезать раздел источников из MD."""
    lines = md.splitlines()
    start = None
    for index, line in enumerate(lines):
        if _BIB_HEAD.match(line):
            start = index + 1
            break
    if start is None:
        return ""
    out: list[str] = []
    for line in lines[start:]:
        if re.match(r"^\s*#{1,6}\s+", line):
            break
        if line.strip():
            out.append(line.rstrip())
    return "\n".join(out).strip()


def _sources_report(summary: dict[str, Any],
                    preview: Any) -> str:
    """Markdown-отчёт по бесплатной сводке источников."""
    lines = ["# Проверка источников", ""]
    lines.append(f"**Итого**: ✅ {summary.get('ok', 0)} · "
                 f"⚠️ {summary.get('warn', 0)} · "
                 f"❌ {summary.get('bad', 0)} · "
                 f"❓ {summary.get('unknown', 0)}")
    rows = preview if isinstance(preview, list) else []
    if rows:
        lines += ["", "| Источник | Вердикт | Флаги |", "| --- | --- | --- |"]
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or row.get("title")
                       or row.get("source") or "")
            text = text[:120].replace("|", "\\|").replace("\n", " ")
            verdict = str(row.get("verdict") or "")
            flags = row.get("flags") or []
            if isinstance(flags, (list, tuple)):
                flags_text = ", ".join(str(x) for x in flags)
            else:
                flags_text = str(flags)
            lines.append(f"| {text} | {verdict} | {flags_text} |")
    else:
        lines += ["", "Краткая сводка без списка записей."]
    lines += ["", "Полный отчёт с деталями доступен в платном режиме "
                  "`detail=full` на сайте."]
    return "\n".join(lines) + "\n"


def cmd_sources(args) -> int:
    """POST /sources/check в режиме summary; сохранить сводку и отчёт."""
    md = Path(args.file).expanduser().resolve()
    bibliography = _bibliography(_read_text(md))
    if not bibliography:
        raise CliError(
            "В MD не найден раздел «Список использованных источников».")
    entries = [line for line in bibliography.splitlines() if line.strip()]
    if args.limit:
        entries = entries[:max(0, int(args.limit))]
    if not entries:
        raise CliError("В списке источников нет записей.")
    data = _api_data("POST", "/sources/check", payload={
        "text": "\n".join(entries),
        "use_ai": not args.no_ai,
        "detail": "summary",
    }, token=_require_token(), long=True)
    data = data if isinstance(data, dict) else {}
    summary = data.get("summary") or {}
    preview = data.get("preview") or []
    out = _out_dir(args.out, _safe_name(md.stem), "sources")
    summary_path = out / "summary.json"
    preview_path = out / "sources.json"
    report_path = out / "sources-report.md"
    _write_json(summary_path, summary)
    _write_json(preview_path, preview)
    report_path.write_text(_sources_report(summary, preview), encoding="utf-8")
    _print({
        "ok": True,
        "file": str(md),
        "report": str(report_path),
        "json": str(preview_path),
        "summary": summary,
        "sources": len(entries),
        "local_out": str(out),
    })
    return 0


def cmd_ai_check(args) -> int:
    """POST /ai-text/check в режиме summary; сохранить сводку."""
    src = Path(args.file).expanduser().resolve()
    text = _read_ai_text(src)
    if not text.strip():
        raise CliError(f"В {src} не найден текст для проверки.")
    data = _api_data("POST", "/ai-text/check", payload={
        "text": text,
        "name": src.stem,
        "detail": "summary",
    }, token=_require_token(), long=True)
    data = data if isinstance(data, dict) else {}
    summary = data.get("summary") or {}
    preview = data.get("preview") or []
    out = _out_dir(args.out, _safe_name(src.stem), "ai")
    report_path = out / "ai-summary.json"
    _write_json(report_path, data)
    result: dict[str, Any] = {
        "ok": True,
        "file": str(src),
        "summary": summary,
        "preview": preview,
        "report": str(report_path),
        "local_out": str(out),
    }
    if isinstance(summary, dict):
        for key in ("score", "verdict", "label", "ai_share", "ai",
                    "percent", "char_percent"):
            if key in summary:
                result[key] = summary[key]
    _print(result)
    return 0


# ── рисунки ────────────────────────────────────────────────────────────────

def _figure_project(token: str) -> str:
    """Создать проект рисунка с тарифом single и вернуть его id."""
    data = _api_data("POST", "/figures/projects",
                     payload={"plan": "single"}, token=token)
    data = data if isinstance(data, dict) else {}
    project = data.get("project") or data.get("token")
    if not project:
        raise CliError("Сервис не вернул id проекта рисунка.")
    return str(project)


def _figure_view(data: dict[str, Any]) -> dict[str, Any]:
    """Публичное представление рисунка из ответа generate."""
    figure = data.get("figure")
    if isinstance(figure, dict):
        return figure
    figures = data.get("figures")
    if isinstance(figures, list) and figures and isinstance(figures[-1], dict):
        return figures[-1]
    return {}


def _figure_dest(out: Path, figure: dict[str, Any], name: str) -> Path:
    """Куда сохранить файл рисунка по его роли (png/source/md/...)."""
    safe = _safe_name(str(figure.get("number") or "1"))
    if name == "png":
        return out / "assets" / f"figure-{safe}.png"
    if name == "source":
        ext = str(figure.get("source_ext") or "txt").lstrip(".")
        return out / f"figure-{safe}-source.{ext}"
    if name == "caption":
        # Сервер отдаёт caption как PNG (подпись «Рисунок N — ...»).
        return out / "assets" / f"figure-{safe}-caption.png"
    if name in ("md", "docx", "pdf", "zip"):
        return out / f"figure-{safe}.{name}"
    return out / f"figure-{safe}-{_safe_name(name)}"


def _save_figure_files(out: Path, figure: dict[str, Any], token: str
                       ) -> tuple[dict[str, str], list[str]]:
    """Скачать все доступные файлы рисунка по Bearer-ссылкам."""
    files = figure.get("files") or {}
    saved: dict[str, str] = {}
    warnings: list[str] = []
    if not isinstance(files, dict):
        return saved, ["Сервис не вернул ссылки на файлы рисунка."]
    for name, url in files.items():
        if not url:
            continue
        dest = _figure_dest(out, figure, str(name))
        try:
            _download(str(url), token, dest, long=True)
        except LoginRequired:
            # Даже необязательный файл с 401 означает проблему входа,
            # а не частичный успех с предупреждением.
            raise
        except CliError as exc:
            if name == "png":
                raise
            warnings.append(f"{name}: {exc}")
            continue
        saved[str(name)] = str(dest)
    return saved, warnings


def _run_figure(args, *, imported: bool) -> int:
    """Общая часть figure/figure-render: проект → generate → update → файлы."""
    title = str(getattr(args, "title", "") or "").strip()
    reference = str(getattr(args, "reference", "") or "").strip()
    alt = str(getattr(args, "alt", "") or "").strip()
    if imported:
        source_path = Path(args.source_file).expanduser().resolve()
        source = _read_text(source_path)
        if not source.strip():
            raise CliError(f"Исходник рисунка пуст: {source_path}")
        description = (args.description or title or "").strip()
        if not description:
            description = "Рисунок по исходнику"
    else:
        source = ""
        description = (args.description or "").strip()
        if args.description_file:
            description = _read_text(
                Path(args.description_file).expanduser().resolve()).strip()
        if len(description) < 15:
            raise CliError(
                "Описание рисунка слишком короткое (минимум 15 символов).")
    if not description:
        raise CliError("Нужно описание рисунка: --description или "
                       "--description-file.")

    token = _require_token()
    project = _figure_project(token)
    project_path = f"/figures/projects/{urllib.parse.quote(project, safe='')}"
    body: dict[str, Any] = {
        "description": description,
        "engine": args.engine,
        "number": str(args.number),
        "console_style": args.console_style,
        "source": source,
        "imported": imported,
    }
    data, envelope = _api("POST", project_path + "/generate", payload=body,
                          token=token, idem_key=str(uuid.uuid4()), long=True)
    data = data if isinstance(data, dict) else {}
    envelope = envelope if isinstance(envelope, dict) else {}
    figure = _figure_view(data)
    figure_id = str(figure.get("id") or "")
    warnings = list(figure.get("warnings") or [])
    watermark = bool(figure.get("watermark"))
    if watermark:
        warnings.append(
            "Рисунок с водяным знаком: использована бесплатная квота, "
            "пакет не списан.")

    out = _out_dir(args.out, f"figure-{_safe_name(str(args.number))}")
    figure_json = out / "figure.json"
    figure_meta: dict[str, Any] = {
        "ok": False,
        "project": project,
        "figure_id": figure_id or None,
        "files": figure.get("files") or {},
        "title": figure.get("title") or title or None,
        "reference": figure.get("reference") or reference or None,
        "alt": figure.get("alt") or None,
        "update_applied": False,
        "update_error": None,
        "watermark": watermark,
        "usage": envelope.get("usage"),
        "request_id": envelope.get("request_id"),
        "warnings": warnings,
        "local_out": str(out),
        "figure_json": str(figure_json),
    }
    # Сохраняем метаданные сразу после оплаченного generate, ДО update и
    # скачивания. Тогда 401/сетевой сбой на любом следующем шаге не потеряет
    # project/figure_id/files, и не придётся запускать платную генерацию снова.
    _write_json(figure_json, figure_meta)

    # --title/--reference в Agent API
    # generate их не принимает, поэтому после генерации делаем бесплатный
    # update и скачиваем уже перерисованные файлы.
    update_applied = False
    update_error = ""
    update_requested = bool(title or reference)
    if update_requested and not figure_id:
        update_error = "сервис не вернул id рисунка"
        warnings.append(f"update не применился: {update_error}.")
    elif figure_id and update_requested:
        update_body: dict[str, Any] = {
            "figure_id": figure_id,
            "console_style": args.console_style,
        }
        if title:
            update_body["title"] = title
        if reference:
            update_body["reference"] = reference
        try:
            updated = _api_data("POST", project_path + "/update",
                                payload=update_body, token=token, long=True)
        except LoginRequired:
            # figure.json уже записан выше: после повторного login можно
            # повторить update/GET, не создавая новый платный рисунок.
            # update_error здесь намеренно не ставим: это не ошибка update,
            # а требование повторного входа; пользователь видит login-подсказку.
            raise
        except CliError as exc:
            update_error = str(exc)
            warnings.append(f"update не применился: {exc}")
        else:
            updated_figure = _figure_view(
                updated if isinstance(updated, dict) else {})
            if updated_figure:
                old_files = figure.get("files") or {}
                figure = updated_figure
                if not figure.get("files") and old_files:
                    # Не теряем ссылки, если update вернул только метаданные.
                    figure["files"] = old_files
                figure_id = str(figure.get("id") or figure_id)
                warnings = warnings + list(figure.get("warnings") or [])
                update_applied = True
            else:
                update_error = "сервис не вернул рисунок"
                warnings.append(f"update не применился: {update_error}.")
    if alt:
        # В AgentFigureUpdateRequest поля alt нет; молча терять его нельзя.
        warning = ("alt не передаётся: Agent API не поддерживает alt "
                   "при generate/update. Подпись задайте через --title.")
        warnings.append(warning)
        print(f"Предупреждение: {warning}", file=sys.stderr)

    # Дополняем файл после update (или фиксируем ошибку update), но всё ещё
    # до скачивания артефактов.
    figure_meta.update({
        "figure_id": figure_id or None,
        "files": figure.get("files") or {},
        "title": figure.get("title") or title or None,
        "reference": figure.get("reference") or reference or None,
        "alt": figure.get("alt") or None,
        "update_applied": update_applied,
        "update_error": update_error or None,
        "warnings": warnings,
    })
    _write_json(figure_json, figure_meta)
    try:
        saved, download_warnings = _save_figure_files(out, figure, token)
    except LoginRequired:
        # 401 на любом файле — проблема входа, а не частичный успех.
        raise
    except (CliError, OSError) as exc:
        figure_meta["error"] = str(exc)
        _write_json(figure_json, figure_meta)
        raise CliError(
            f"Рисунок проекта {project} (figure_id={figure_id or '—'}) "
            f"не скачался: {exc}. Метаданные и ссылки: {figure_json}") from None
    warnings.extend(download_warnings)
    if not saved.get("png"):
        figure_meta["error"] = "Сервис не вернул PNG рисунка."
        figure_meta["warnings"] = warnings
        _write_json(figure_json, figure_meta)
        raise CliError(
            f"Сервис не вернул PNG рисунка (project={project}, "
            f"figure_id={figure_id or '—'}). Метаданные: {figure_json}")

    result = {
        "ok": not bool(update_error),
        "project": project,
        "figure_id": figure_id or None,
        "png": saved.get("png"),
        "caption": saved.get("caption"),
        "source": saved.get("source"),
        "md": saved.get("md"),
        "docx": saved.get("docx"),
        "pdf": saved.get("pdf"),
        "zip": saved.get("zip"),
        "engine": figure.get("engine") or args.engine,
        "title": figure.get("title") or title or None,
        "reference": figure.get("reference") or reference or None,
        "alt": figure.get("alt") or None,
        "update_applied": update_applied,
        "update_error": update_error or None,
        "watermark": watermark,
        "usage": envelope.get("usage"),
        "request_id": envelope.get("request_id"),
        "warnings": warnings,
        "description": description,
        "local_out": str(out),
        "figure_json": str(figure_json),
    }
    if update_error:
        result["error"] = (
            f"Рисунок создан, но title/reference не применились: "
            f"{update_error}. Файлы скачаны; метаданные: {figure_json}")
    figure_meta.update({"ok": not bool(update_error), "downloads": saved,
                        "title": result["title"],
                        "reference": result["reference"],
                        "warnings": warnings,
                        "update_error": update_error or None})
    if update_error:
        figure_meta["error"] = result["error"]
    _write_json(figure_json, figure_meta)
    _print(result)
    return 1 if update_error else 0


def cmd_figure(args) -> int:
    """Сгенерировать рисунок по описанию через два HTTP-вызова."""
    return _run_figure(args, imported=False)


def cmd_figure_render(args) -> int:
    """Отрендерить готовый исходник схемы (imported=true)."""
    return _run_figure(args, imported=True)


def cmd_figure_edit(args) -> int:
    """AI-правка существующего рисунка без новой генерации.

    Это отдельный роут ``/edit``: он сохраняет project/figure id, расходует
    одну AI-правку (3 у бесплатного рисунка, 5 у пакетного) и не создаёт
    новый рисунок. Именно его должен вызывать агент при замечаниях, а не
    повторный ``figure``.
    """
    project = str(getattr(args, "project", "") or "").strip()
    figure_id = str(getattr(args, "figure_id", "") or "").strip()
    if not project or not figure_id:
        raise CliError("Нужны --project и --figure-id из figure.json.")
    instruction = str(getattr(args, "instruction", "") or "").strip()
    if args.instruction_file:
        instruction = _read_text(
            Path(args.instruction_file).expanduser().resolve()).strip()
    if not instruction:
        raise CliError("Нужна инструкция правки: --instruction или "
                       "--instruction-file.")
    if len(instruction) > 2000:
        raise CliError("Инструкция правки длиннее 2000 символов.")

    token = _require_token()
    project_path = f"/figures/projects/{urllib.parse.quote(project, safe='')}"
    body: dict[str, Any] = {
        "figure_id": figure_id,
        "instruction": instruction,
        "console_style": args.console_style,
    }
    if args.engine:
        body["engine"] = args.engine
    data, envelope = _api("POST", project_path + "/edit", payload=body,
                          token=token, idem_key=str(uuid.uuid4()), long=True)
    data = data if isinstance(data, dict) else {}
    envelope = envelope if isinstance(envelope, dict) else {}
    figure = _figure_view(data)
    if not figure:
        raise CliError("Сервис не вернул рисунок после AI-правки.")
    figure_id = str(figure.get("id") or figure_id)
    number = str(figure.get("number") or "1")
    watermark = bool(figure.get("watermark"))
    edits_left = figure.get("edits_left")
    warnings = list(figure.get("warnings") or [])
    if watermark:
        warnings.append("Рисунок с водяным знаком: пакет не списан.")
    if edits_left == 0:
        warnings.append(
            "AI-правки рисунка закончились; дальше меняйте исходник через "
            "figure-render или update.")
    elif edits_left == 1:
        warnings.append(
            "Осталась 1 AI-правка рисунка; дальше меняйте исходник через "
            "figure-render или update.")

    out = _out_dir(args.out, f"figure-{_safe_name(number)}")
    figure_json = out / "figure.json"
    figure_meta: dict[str, Any] = {
        "ok": False,
        "project": project,
        "figure_id": figure_id,
        "files": figure.get("files") or {},
        "title": figure.get("title") or None,
        "reference": figure.get("reference") or None,
        "alt": figure.get("alt") or None,
        "watermark": watermark,
        "edits_left": edits_left,
        "usage": envelope.get("usage"),
        "request_id": envelope.get("request_id"),
        "warnings": warnings,
        "local_out": str(out),
        "figure_json": str(figure_json),
    }
    _write_json(figure_json, figure_meta)

    try:
        saved, download_warnings = _save_figure_files(out, figure, token)
    except LoginRequired:
        raise
    except (CliError, OSError) as exc:
        figure_meta["error"] = str(exc)
        _write_json(figure_json, figure_meta)
        raise CliError(
            f"Правка применена (project={project}, figure_id={figure_id}), "
            f"но файлы не скачались: {exc}. Метаданные: {figure_json}") from None
    warnings.extend(download_warnings)
    if not saved.get("png"):
        figure_meta["error"] = "Сервис не вернул PNG рисунка."
        figure_meta["warnings"] = warnings
        _write_json(figure_json, figure_meta)
        raise CliError(
            f"Сервис не вернул PNG после правки (project={project}, "
            f"figure_id={figure_id}). Метаданные: {figure_json}")

    result = {
        "ok": True,
        "project": project,
        "figure_id": figure_id,
        "png": saved.get("png"),
        "caption": saved.get("caption"),
        "source": saved.get("source"),
        "md": saved.get("md"),
        "docx": saved.get("docx"),
        "pdf": saved.get("pdf"),
        "zip": saved.get("zip"),
        "engine": figure.get("engine") or args.engine or None,
        "title": figure.get("title") or None,
        "reference": figure.get("reference") or None,
        "alt": figure.get("alt") or None,
        "watermark": watermark,
        "edits_left": edits_left,
        "usage": envelope.get("usage"),
        "request_id": envelope.get("request_id"),
        "warnings": warnings,
        "instruction": instruction,
        "local_out": str(out),
        "figure_json": str(figure_json),
    }
    figure_meta.update({"ok": True, "downloads": saved, "warnings": warnings,
                        "edits_left": edits_left})
    _write_json(figure_json, figure_meta)
    _print(result)
    return 0


# ── прочее ─────────────────────────────────────────────────────────────────

def cmd_styles(_args) -> int:
    """Список встроенных профилей (GET /profiles)."""
    data = _api_data("GET", "/profiles", token=_require_token())
    if isinstance(data, dict) and "profiles" in data:
        styles = data["profiles"]
    else:
        styles = data
    _print({"ok": True, "styles": styles})
    return 0


# ── CLI ────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    """Команды HTTP-клиента: вход, лимиты, проверки, рисунки и сборка."""
    parser = argparse.ArgumentParser(
        prog="oformitel", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="вход через браузер").set_defaults(
        fn=cmd_login)
    sub.add_parser("logout", help="отозвать токен").set_defaults(
        fn=cmd_logout)
    sub.add_parser("doctor", help="проверить API и вход").set_defaults(
        fn=cmd_doctor)

    limits = sub.add_parser("limits", help="остатки пакета")
    limits.add_argument("--json", action="store_true",
                        help="вывести только data из ответа API, без envelope")
    limits.set_defaults(fn=cmd_limits)

    sub.add_parser("styles", help="встроенные профили").set_defaults(
        fn=cmd_styles)

    validate = sub.add_parser("validate", help="проверить MD")
    validate.add_argument("file")
    validate.add_argument("--profile", default=None)
    validate.add_argument("--style", default=None)
    validate.set_defaults(fn=cmd_validate)

    render = sub.add_parser("render", help="собрать DOCX/PDF")
    render.add_argument("file")
    render.add_argument("--out", default=None)
    render.add_argument("--profile", default=None)
    render.add_argument("--style", default=None)
    render.add_argument("--pdf", action="store_true")
    render.add_argument("--name", default="")
    render.set_defaults(fn=cmd_render)

    read_style = sub.add_parser("read-style", help="стиль из DOCX")
    read_style.add_argument("file")
    read_style.add_argument("--out", required=True)
    read_style.set_defaults(fn=cmd_read_style)

    ingest = sub.add_parser("ingest", help="DOCX → Markdown")
    ingest.add_argument("file")
    ingest.add_argument("--out", default=None)
    ingest.set_defaults(fn=cmd_ingest)

    figure = sub.add_parser("figure", help="сгенерировать рисунок")
    figure.add_argument("--description", default="")
    figure.add_argument("--description-file", default=None)
    figure.add_argument("--number", default="1")
    figure.add_argument("--engine", default="auto")
    figure.add_argument("--console-style", default="ubuntu")
    figure.add_argument("--out", default=None)
    figure.add_argument("--fragment", action="store_true",
                        help="принято для совместимости: HTTP всегда "
                             "возвращает доступные DOCX/PDF")
    figure.set_defaults(fn=cmd_figure)

    figure_render = sub.add_parser("figure-render",
                                   help="рисунок из готового исходника")
    figure_render.add_argument("--source-file", required=True)
    figure_render.add_argument("--description", default="")
    figure_render.add_argument("--title", default="")
    figure_render.add_argument("--reference", default="")
    figure_render.add_argument("--alt", default="")
    figure_render.add_argument("--number", default="1")
    figure_render.add_argument("--engine", required=True)
    figure_render.add_argument("--console-style", default="ubuntu")
    figure_render.add_argument("--out", default=None)
    figure_render.add_argument("--fragment", action="store_true")
    figure_render.set_defaults(fn=cmd_figure_render)

    figure_edit = sub.add_parser(
        "figure-edit", help="AI-правка существующего рисунка")
    figure_edit.add_argument("--project", required=True)
    figure_edit.add_argument("--figure-id", required=True)
    figure_edit.add_argument("--instruction", default="")
    figure_edit.add_argument("--instruction-file", default=None)
    figure_edit.add_argument("--engine", default="")
    figure_edit.add_argument("--console-style", default="ubuntu")
    figure_edit.add_argument("--out", default=None)
    figure_edit.set_defaults(fn=cmd_figure_edit)

    sources = sub.add_parser("sources", help="проверить источники")
    sources.add_argument("file")
    sources.add_argument("--out", default=None)
    sources.add_argument("--ai", action="store_true",
                         help="глубокая проверка с ИИ (по умолчанию)")
    sources.add_argument("--no-ai", action="store_true",
                         help="без ИИ, только эвристика")
    sources.add_argument("--limit", type=int, default=0)
    sources.add_argument("--workers", type=int, default=4,
                         help="принято для совместимости; API решает сам")
    sources.set_defaults(fn=cmd_sources)

    ai_check = sub.add_parser("ai-check", help="проверить текст на ИИ")
    ai_check.add_argument("file")
    ai_check.add_argument("--ai", action="store_true")
    ai_check.add_argument("--out", default=None)
    ai_check.set_defaults(fn=cmd_ai_check)

    return parser


def main(argv=None) -> int:
    """Точка входа HTTP-режима; ошибки печатаются как JSON без трейсбека."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except LoginRequired as exc:
        _print({"ok": False, "error": str(exc)})
        return 1
    except ApiError as exc:
        body: dict[str, Any] = {"ok": False, "error": str(exc)}
        if exc.code:
            body["code"] = exc.code
        body["status"] = exc.status
        _print(body)
        return 1
    except CliError as exc:
        _print({"ok": False, "error": str(exc)})
        return 1
    except KeyboardInterrupt:
        _print({"ok": False, "error": "Прервано."})
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI не должен сыпать трейсбеком
        _print({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
