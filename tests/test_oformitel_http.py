"""Тесты HTTP-режима плагина: мок urllib.request.urlopen, без сети."""
from __future__ import annotations

import email.message
import importlib.util
import io
import json
import stat
import urllib.error
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "oformitel_http.py"

_spec = importlib.util.spec_from_file_location("oformitel_http", MODULE_PATH)
assert _spec and _spec.loader
oformitel_http = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oformitel_http)


class FakeResponse:
    """Минимальный ответ urllib: read/context manager/status."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.headers = {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeApi:
    """Очередь ответов и журнал запросов вместо реальной сети."""

    def __init__(self) -> None:
        self.responses: list[object] = []
        self.calls = []

    def queue(self, *items: object) -> "FakeApi":
        self.responses.extend(items)
        return self

    def __call__(self, request, timeout=None):
        self.calls.append(request)
        if not self.responses:
            raise AssertionError(f"неожиданный запрос: {request.full_url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _json_response(data, **envelope) -> FakeResponse:
    body = {"ok": True, "data": data}
    body.update(envelope)
    return FakeResponse(json.dumps(body, ensure_ascii=False).encode("utf-8"))


def _http_error(url: str, status: int, code: str, message: str,
                **extra) -> urllib.error.HTTPError:
    payload = {"ok": False, "error": {"code": code, "message": message,
                                      **extra}}
    return urllib.error.HTTPError(
        url, status, message, email.message.Message(),
        io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")))


def _setup(monkeypatch, tmp_path, responses) -> FakeApi:
    api = FakeApi().queue(*responses)
    monkeypatch.setattr(oformitel_http.urllib.request, "urlopen", api)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("OFORMITEL_CONFIG_DIR", raising=False)
    monkeypatch.setenv("OFORMITEL_API_URL", "https://api.example")
    monkeypatch.delenv("OFORMITEL_HTTP_TIMEOUT", raising=False)
    monkeypatch.chdir(tmp_path)
    return api


def _seed_token(tmp_path: Path, token: str = "test-token") -> Path:
    path = tmp_path / "config" / "oformitel" / "agent.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "access_token": token,
        "token_id": "tid-1",
        "expires_at": "2027-01-01T00:00:00",
        "api_url": "https://api.example",
    }), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_login_prints_link_polls_and_saves_token(tmp_path, monkeypatch,
                                                 capsys):
    sleeps: list[float] = []
    monkeypatch.setattr(oformitel_http.time, "sleep",
                        lambda seconds: sleeps.append(seconds))
    _setup(monkeypatch, tmp_path, [
        _json_response({
            "device_code": "device-raw",
            "user_code": "ABCD-EFGH",
            "verification_uri_complete":
                "https://site.example/agent/connect?code=ABCD-EFGH",
            "expires_in": 600,
            "interval": 1,
        }),
        _http_error("https://api.example/api/agent/v1/device/token", 400,
                    "AUTHORIZATION_PENDING",
                    "Пользователь ещё не подтвердил вход."),
        _json_response({
            "access_token": "secret-token",
            "token_type": "Bearer",
            "expires_at": "2027-01-01T00:00:00",
            "expires_in": 3600,
        }),
        _json_response({
            "user_id": "u1", "email": "student@example.com",
            "token_id": "tid-login",
            "package": {"active": False},
        }),
    ])

    code = oformitel_http.main(["login"])

    out = capsys.readouterr().out
    assert code == 0
    assert "https://site.example/agent/connect?code=ABCD-EFGH" in out
    assert "ABCD-EFGH" in out
    assert sleeps == [1.0]
    saved = json.loads(_token_path(tmp_path).read_text(encoding="utf-8"))
    assert saved == {
        "access_token": "secret-token",
        "token_id": "tid-login",
        "expires_at": "2027-01-01T00:00:00",
        "api_url": "https://api.example",
    }
    assert stat.S_IMODE(_token_path(tmp_path).stat().st_mode) == 0o600


def _token_path(tmp_path: Path) -> Path:
    return tmp_path / "config" / "oformitel" / "agent.json"


def test_save_token_forces_0600_on_existing_file(tmp_path, monkeypatch):
    path = _seed_token(tmp_path)
    path.chmod(0o644)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    oformitel_http.save_token({
        "access_token": "new", "token_id": "t2",
        "expires_at": "", "api_url": "https://api.example",
    })

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_limits_prints_warning(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    _setup(monkeypatch, tmp_path, [
        _json_response({
            "account": {"user_id": "u1", "email": "student@example.com"},
            "package": {"active": True, "title": "Месяц Инструменты",
                        "expires_at": "2027-01-01T00:00:00", "days_left": 30},
            "limits": {
                "editor": {"limit": 5, "used": 3, "remaining": 2,
                           "low": False},
            },
            "daily": {"used": 1, "limit": 5, "remaining": 4},
            "warnings": [{
                "code": "LIMIT_LOW", "severity": "warning",
                "tool": "editor", "remaining": 2,
                "message": "Осталось 2 сборки из 5.",
            }],
        }),
    ])

    code = oformitel_http.main(["limits"])

    out = capsys.readouterr().out
    assert code == 0
    assert "Осталось 2 сборки из 5." in out
    assert "editor" not in out
    assert "сборка" in out
    assert "3 / 5" in out


def test_render_posts_json_and_downloads_artifacts(tmp_path, monkeypatch,
                                                   capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n\nТекст.\n", encoding="utf-8")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({
            "job_id": "job-1",
            "findings": [],
            "artifacts": {
                "docx": "/api/agent/v1/artifacts/job-1/docx",
                "pdf": "/api/agent/v1/artifacts/job-1/pdf",
            },
            "pdf_error": None,
            "pages": 3,
        }),
        FakeResponse(b"DOCX-BYTES"),
        FakeResponse(b"PDF-BYTES"),
    ])
    out = tmp_path / "build"

    code = oformitel_http.main([
        "render", str(md), "--profile", "gost_7.32", "--pdf",
        "--out", str(out),
    ])

    assert code == 0
    post = api.calls[0]
    body = json.loads(post.data)
    assert body["kind"] == "md"
    assert body["profile"] == "gost_7.32"
    assert body["formats"] == ["docx", "pdf"]
    assert body["source"].startswith("# Работа")
    key = post.get_header("Idempotency-key")
    assert key and len(key) >= 16
    assert str(uuid.UUID(hex=key)) == key
    assert api.calls[1].get_header("Authorization") == "Bearer test-token"
    assert (out / "paper.docx").read_bytes() == b"DOCX-BYTES"
    assert (out / "paper.pdf").read_bytes() == b"PDF-BYTES"
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["docx"].endswith("paper.docx")
    assert result["pdf"].endswith("paper.pdf")
    assert result["pages"] == 3


def test_render_retry_reuses_idempotency_key(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n", encoding="utf-8")
    sleeps: list[float] = []
    monkeypatch.setattr(oformitel_http.time, "sleep",
                        lambda seconds: sleeps.append(seconds))
    api = _setup(monkeypatch, tmp_path, [
        urllib.error.URLError(ConnectionResetError("reset")),
        _json_response({
            "job_id": "job-2",
            "findings": [],
            "artifacts": {
                "docx": "/api/agent/v1/artifacts/job-2/docx",
            },
            "pdf_error": None,
        }),
        FakeResponse(b"DOCX"),
    ])

    code = oformitel_http.main([
        "render", str(md), "--out", str(tmp_path / "out"),
    ])

    assert code == 0
    assert len(api.calls) == 3
    first = api.calls[0].get_header("Idempotency-key")
    second = api.calls[1].get_header("Idempotency-key")
    assert first and first == second
    assert sleeps == [1]


def test_figure_creates_project_and_downloads_files(tmp_path, monkeypatch,
                                                    capsys):
    _seed_token(tmp_path)
    api = _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-1", "plan": "single",
                        "figures": []}),
        _json_response({
            "project": "proj-1",
            "figure": {
                "id": "fig-1",
                "number": "2",
                "engine": "flowchart",
                "title": "Схема процесса",
                "reference": "Рисунок 2",
                "alt": "Схема процесса",
                "source": "digraph { a -> b }",
                "source_ext": "dot",
                "watermark": False,
                "warnings": [],
                "files": {
                    "png": "/api/agent/v1/figures/projects/proj-1/"
                           "figures/fig-1/file?name=png&v=1",
                    "source": "/api/agent/v1/figures/projects/proj-1/"
                              "figures/fig-1/file?name=source&v=1",
                    "md": "/api/agent/v1/figures/projects/proj-1/"
                          "figures/fig-1/file?name=md&v=1",
                },
            },
        }, usage={
            "tool": "figure", "package_id": "pkg-1",
            "used": 1, "limit": 10, "remaining": 9,
        }, request_id="req-fig-1"),
        FakeResponse(b"PNG-BYTES"),
        FakeResponse(b"digraph { a -> b }"),
        FakeResponse("![Схема](assets/figure-2.png)\n".encode("utf-8")),
    ])
    out = tmp_path / "fig2"

    code = oformitel_http.main([
        "figure",
        "--description", "Схема процесса из пяти шагов с проверками",
        "--number", "2", "--engine", "flowchart",
        "--out", str(out),
    ])

    assert code == 0
    project_body = json.loads(api.calls[0].data)
    assert project_body == {"plan": "single"}
    generate_body = json.loads(api.calls[1].data)
    assert generate_body["description"].startswith("Схема процесса")
    assert generate_body["engine"] == "flowchart"
    assert generate_body["number"] == "2"
    assert generate_body["source"] == ""
    assert api.calls[1].get_header("Idempotency-key")
    assert (out / "assets" / "figure-2.png").read_bytes() == b"PNG-BYTES"
    assert (out / "figure-2-source.dot").read_text(encoding="utf-8") == \
        "digraph { a -> b }"
    result = json.loads(capsys.readouterr().out)
    assert result["png"].endswith("assets/figure-2.png")
    assert result["project"] == "proj-1"
    assert result["watermark"] is False
    assert result["usage"]["tool"] == "figure"
    assert result["request_id"] == "req-fig-1"


def test_figure_edit_posts_instruction_and_saves_files(tmp_path, monkeypatch,
                                                       capsys):
    """AI-правка идёт в /edit и сохраняет edits_left, не создавая рисунок."""
    _seed_token(tmp_path)
    file_url = ("/api/agent/v1/figures/projects/proj-1/figures/fig-1/"
                "file?name=png&v=2")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({
            "project": "proj-1",
            "figure": {
                "id": "fig-1", "number": "1", "engine": "flowchart",
                "title": "Схема процесса",
                "reference": "Рисунок 1",
                "source": "digraph { a -> b }",
                "source_ext": "dot",
                "watermark": False,
                "edits_left": 2,
                "warnings": [],
                "files": {"png": file_url},
            },
        }, request_id="req-edit-1"),
        FakeResponse(b"PNG-EDITED"),
    ])
    out = tmp_path / "fig1"

    code = oformitel_http.main([
        "figure-edit",
        "--project", "proj-1",
        "--figure-id", "fig-1",
        "--instruction", "Поправь подпись у стрелки A → B",
        "--out", str(out),
    ])

    assert code == 0
    call = api.calls[0]
    assert call.full_url.endswith("/api/agent/v1/figures/projects/"
                                  "proj-1/edit")
    body = json.loads(call.data)
    assert body["figure_id"] == "fig-1"
    assert body["instruction"].startswith("Поправь")
    assert call.get_header("Idempotency-key")
    assert (out / "assets" / "figure-1.png").read_bytes() == b"PNG-EDITED"
    result = json.loads(capsys.readouterr().out)
    assert result["figure_id"] == "fig-1"
    assert result["edits_left"] == 2
    assert result["request_id"] == "req-edit-1"
    assert result["watermark"] is False


def test_figure_watermark_is_reported_and_warned(tmp_path, monkeypatch,
                                                 capsys):
    """Бесплатный рисунок с водяным знаком виден в JSON и предупреждении."""
    _seed_token(tmp_path)
    _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-wm", "plan": "single",
                        "figures": []}),
        _json_response({
            "project": "proj-wm",
            "figure": {
                "id": "fig-wm",
                "number": "1",
                "engine": "flowchart",
                "watermark": True,
                "warnings": [],
                "files": {
                    "png": "/api/agent/v1/figures/projects/proj-wm/"
                           "figures/fig-wm/file?name=png",
                },
            },
        }),
        FakeResponse(b"PNG-WM"),
    ])
    out = tmp_path / "fig-wm"

    code = oformitel_http.main([
        "figure",
        "--description", "Схема процесса из пяти шагов с проверками",
        "--number", "1", "--engine", "flowchart",
        "--out", str(out),
    ])

    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["watermark"] is True
    assert result["usage"] is None
    assert any("водяным знаком" in item for item in result["warnings"])
    assert (out / "assets" / "figure-1.png").read_bytes() == b"PNG-WM"


def test_401_asks_to_run_login(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    _setup(monkeypatch, tmp_path, [
        _http_error("https://api.example/api/agent/v1/limits", 401,
                    "UNAUTHORIZED", "Необходима авторизация."),
    ])

    code = oformitel_http.main(["limits"])

    out = capsys.readouterr().out
    assert code == 1
    assert "Выполните `oformitel login`" in out


def test_logout_removes_token_even_on_401(tmp_path, monkeypatch, capsys):
    path = _seed_token(tmp_path)
    _setup(monkeypatch, tmp_path, [
        _http_error("https://api.example/api/agent/v1/logout", 401,
                    "UNAUTHORIZED", "Токен уже отозван."),
    ])

    code = oformitel_http.main(["logout"])

    assert code == 0
    assert not path.exists()
    assert "Выполните `oformitel login`" in capsys.readouterr().out


def test_read_style_saves_json(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    docx = tmp_path / "sample.docx"
    docx.write_bytes(b"PK\x03\x04fake")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({
            "md": "# Работа\n",
            "style": {"name": "kafedra", "base": "gost_7.32"},
            "style_name": "kafedra",
            "style_warns": [],
        }),
    ])
    out = tmp_path / "styles" / "kafedra.json"

    code = oformitel_http.main([
        "read-style", str(docx), "--out", str(out),
    ])

    assert code == 0
    request = api.calls[0]
    assert request.full_url.endswith("/api/agent/v1/ingest/docx")
    assert request.get_header("Content-type").startswith(
        "multipart/form-data; boundary=")
    assert b'name="file"' in request.data
    assert b"PK\x03\x04fake" in request.data
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "name": "kafedra", "base": "gost_7.32"}


def test_validation_sends_json_style_inline(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n", encoding="utf-8")
    style = tmp_path / "style.json"
    style.write_text(json.dumps({"name": "kafedra",
                                 "base": "gost_7.32"}), encoding="utf-8")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({"valid": True, "findings": []}),
    ])

    code = oformitel_http.main([
        "validate", str(md), "--style", str(style),
    ])

    assert code == 0
    body = json.loads(api.calls[0].data)
    assert body["style"] == {"name": "kafedra", "base": "gost_7.32"}
    assert body["kind"] == "md"


def test_sources_summary_does_not_request_full(tmp_path, monkeypatch,
                                               capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text(
        "# Работа\n\n# Список использованных источников\n\n"
        "- {#a} Иванов И. И. Книга. — М.: Наука, 2020.\n",
        encoding="utf-8")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({
            "summary": {"ok": 1, "warn": 0, "bad": 0, "unknown": 0},
            "preview": [{"text": "Иванов И. И. Книга.",
                         "verdict": "ok", "flags": []}],
        }),
    ])
    out = tmp_path / "sources"

    code = oformitel_http.main([
        "sources", str(md), "--no-ai", "--out", str(out),
    ])

    assert code == 0
    body = json.loads(api.calls[0].data)
    assert body["detail"] == "summary"
    assert body["use_ai"] is False
    assert "Иванов" in body["text"]
    assert (out / "summary.json").is_file()
    assert (out / "sources-report.md").is_file()


def test_figure_render_updates_title_reference_and_warns_alt(
        tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    source = tmp_path / "chart.vl.json"
    source.write_text('{"mark": "bar"}\n', encoding="utf-8")
    file_url = ("/api/agent/v1/figures/projects/proj-1/figures/fig-1/"
                "file?name=png&v=1")
    api = _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-1", "plan": "single"}),
        _json_response({
            "project": "proj-1",
            "figure": {
                "id": "fig-1", "number": "2", "engine": "bar",
                "title": "", "reference": "", "source": '{"mark": "bar"}',
                "files": {"png": file_url},
            },
        }),
        _json_response({
            "project": "proj-1",
            "figure": {
                "id": "fig-1", "number": "2", "engine": "bar",
                "title": "Выручка по годам",
                "reference": "Рисунок 2",
                "source": '{"mark": "bar"}',
                "files": {"png": file_url + "&v=2"},
            },
        }),
        FakeResponse(b"PNG"),
    ])

    code = oformitel_http.main([
        "figure-render",
        "--source-file", str(source),
        "--engine", "bar",
        "--number", "2",
        "--title", "Выручка по годам",
        "--reference", "Рисунок 2",
        "--alt", "Столбчатая диаграмма выручки",
        "--out", str(tmp_path / "fig2"),
    ])

    assert code == 0
    update = api.calls[2]
    assert update.full_url.endswith("/api/agent/v1/figures/projects/"
                                    "proj-1/update")
    update_body = json.loads(update.data)
    assert update_body["figure_id"] == "fig-1"
    assert update_body["title"] == "Выручка по годам"
    assert update_body["reference"] == "Рисунок 2"
    assert api.calls[3].get_header("Authorization") == "Bearer test-token"
    result = json.loads(capsys.readouterr().out)
    assert result["title"] == "Выручка по годам"
    assert result["reference"] == "Рисунок 2"
    assert any("alt" in warning for warning in result["warnings"])
    assert (tmp_path / "fig2" / "figure.json").is_file()


def test_render_saves_job_metadata_before_download_and_survives_failure(
        tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n", encoding="utf-8")
    out = tmp_path / "build"
    seen = {}

    def fail_download(url, token, dest, *, long=False):
        seen["build"] = json.loads(
            (out / "build.json").read_text(encoding="utf-8"))
        raise oformitel_http.NetworkError("обрыв при скачивании")

    monkeypatch.setattr(oformitel_http, "_download", fail_download)
    api = _setup(monkeypatch, tmp_path, [
        _json_response({
            "job_id": "job-preserved",
            "artifacts": {
                "docx": "/api/agent/v1/artifacts/job-preserved/docx",
            },
            "findings": [],
        }),
    ])

    code = oformitel_http.main([
        "render", str(md), "--out", str(out),
    ])

    assert code == 1
    assert seen["build"]["job_id"] == "job-preserved"
    assert seen["build"]["artifacts"]["docx"].endswith("/docx")
    result = json.loads(capsys.readouterr().out)
    assert result["job_id"] == "job-preserved"
    assert str(out / "build.json") == result["build_json"]
    saved = json.loads((out / "build.json").read_text(encoding="utf-8"))
    assert saved["job_id"] == "job-preserved"
    assert saved["download_errors"]


def test_figure_saves_project_and_files_before_download_failure(
        tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    out = tmp_path / "fig1"
    seen = {}

    def fail_download(url, token, dest, *, long=False):
        seen["figure"] = json.loads(
            (out / "figure.json").read_text(encoding="utf-8"))
        raise oformitel_http.NetworkError("обрыв при скачивании")

    monkeypatch.setattr(oformitel_http, "_download", fail_download)
    _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-2", "plan": "single"}),
        _json_response({
            "project": "proj-2",
            "figure": {
                "id": "fig-2", "number": "1", "engine": "flowchart",
                "files": {"png": "/api/agent/v1/figures/projects/proj-2/"
                                 "figures/fig-2/file?name=png"},
            },
        }),
    ])

    code = oformitel_http.main([
        "figure", "--description", "Схема процесса из пяти шагов",
        "--out", str(out),
    ])

    assert code == 1
    assert seen["figure"]["project"] == "proj-2"
    assert seen["figure"]["figure_id"] == "fig-2"
    assert "png" in seen["figure"]["files"]
    result = json.loads(capsys.readouterr().out)
    assert "proj-2" in result["error"]
    assert str(out / "figure.json") in result["error"]
    saved = json.loads((out / "figure.json").read_text(encoding="utf-8"))
    assert saved["project"] == "proj-2"
    assert saved["figure_id"] == "fig-2"


def test_download_bearer_only_same_origin_https(tmp_path, monkeypatch):
    api = _setup(monkeypatch, tmp_path, [
        FakeResponse(b"CROSS"),
        FakeResponse(b"SAME"),
    ])

    oformitel_http._download("https://cdn.example/file.png", "secret",
                             tmp_path / "cross.bin")
    oformitel_http._download("https://api.example/file.png", "secret",
                             tmp_path / "same.bin")

    assert api.calls[0].get_header("Authorization") is None
    assert api.calls[1].get_header("Authorization") == "Bearer secret"


def test_remote_http_api_url_is_rejected(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    _setup(monkeypatch, tmp_path, [])
    monkeypatch.setenv("OFORMITEL_API_URL", "http://api.example")

    code = oformitel_http.main(["limits"])

    out = capsys.readouterr().out
    assert code == 1
    assert "http:// разрешён только для localhost" in out


def test_save_token_sets_config_dir_0700(tmp_path, monkeypatch):
    _setup(monkeypatch, tmp_path, [])
    path = oformitel_http.save_token({
        "access_token": "new", "token_id": "t2",
        "expires_at": "", "api_url": "https://api.example",
    })

    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_doctor_uses_root_healthz_with_prefixed_base(tmp_path, monkeypatch,
                                                      capsys):
    _seed_token(tmp_path)
    api = _setup(monkeypatch, tmp_path, [
        FakeResponse(b"ok"),
        _json_response({"user_id": "u1", "email": "student@example.com",
                        "token_id": "tid-1", "package": {"active": False}}),
        _json_response({"account": {"user_id": "u1"},
                        "package": {"active": False}, "limits": {},
                        "warnings": []}),
    ])
    monkeypatch.setenv("OFORMITEL_API_URL",
                       "https://api.example/api/agent/v1")

    code = oformitel_http.main(["doctor"])

    assert code == 0
    assert api.calls[0].full_url == "https://api.example/healthz"
    assert api.calls[1].full_url.endswith("/api/agent/v1/me")
    assert api.calls[2].full_url.endswith("/api/agent/v1/limits")
    assert "healthz: ok" in capsys.readouterr().out


def test_limits_json_outputs_data_without_envelope(tmp_path, monkeypatch,
                                                   capsys):
    _seed_token(tmp_path)
    data = {
        "account": {"user_id": "u1", "email": "student@example.com"},
        "package": {"active": True, "title": "Месяц Инструменты"},
        "limits": {"editor": {"limit": 5, "used": 1, "remaining": 4}},
        "warnings": [],
    }
    _setup(monkeypatch, tmp_path, [_json_response(data)])

    code = oformitel_http.main(["limits", "--json"])

    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == data
    assert "ok" not in printed


def test_figure_render_saves_metadata_before_update_401(
        tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    source = tmp_path / "chart.vl.json"
    source.write_text('{"mark": "bar"}\n', encoding="utf-8")
    out = tmp_path / "fig-401"
    png = ("/api/agent/v1/figures/projects/proj-401/figures/fig-401/"
           "file?name=png")
    _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-401", "plan": "single"}),
        _json_response({
            "project": "proj-401",
            "figure": {
                "id": "fig-401", "number": "1", "engine": "bar",
                "files": {"png": png},
            },
        }),
        _http_error(
            "https://api.example/api/agent/v1/figures/projects/"
            "proj-401/update", 401, "UNAUTHORIZED",
            "Необходима авторизация."),
    ])

    code = oformitel_http.main([
        "figure-render", "--source-file", str(source),
        "--engine", "bar", "--title", "Схема", "--reference", "Рисунок 1",
        "--out", str(out),
    ])

    assert code == 1
    assert "Выполните `oformitel login`" in capsys.readouterr().out
    saved = json.loads((out / "figure.json").read_text(encoding="utf-8"))
    assert saved["project"] == "proj-401"
    assert saved["figure_id"] == "fig-401"
    assert saved["files"]["png"] == png
    assert saved["update_applied"] is False
    assert saved["update_error"] is None


def test_render_artifact_401_is_login_error(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n", encoding="utf-8")
    out = tmp_path / "build-401"
    _setup(monkeypatch, tmp_path, [
        _json_response({
            "job_id": "job-401",
            "artifacts": {
                "docx": "/api/agent/v1/artifacts/job-401/docx",
            },
        }),
        _http_error(
            "https://api.example/api/agent/v1/artifacts/job-401/docx",
            401, "UNAUTHORIZED", "Необходима авторизация."),
    ])

    code = oformitel_http.main([
        "render", str(md), "--out", str(out),
    ])

    assert code == 1
    assert "Выполните `oformitel login`" in capsys.readouterr().out
    saved = json.loads((out / "build.json").read_text(encoding="utf-8"))
    assert saved["job_id"] == "job-401"
    assert saved["artifacts"]["docx"].endswith("/docx")


def _request_has_header(request, name):
    wanted = name.lower()
    return any(
        key.lower() == wanted
        for store in (request.headers, request.unredirected_hdrs)
        for key in store)


def test_redirect_strips_authorization_and_proxy_authorization():
    handler = oformitel_http._SafeRedirectHandler()

    request = oformitel_http.urllib.request.Request(
        "https://api.example/start")
    request.add_header("Authorization", "Bearer secret")
    request.add_header("Proxy-Authorization", "Basic proxy-secret")
    request.add_unredirected_header("Proxy-Authorization", "Basic hidden")

    redirected = handler.redirect_request(
        request, io.BytesIO(b""), 302, "Found", {},
        "https://cdn.example/file")

    assert redirected is not None
    assert not _request_has_header(redirected, "Authorization")
    assert not _request_has_header(redirected, "Proxy-Authorization")

    downgrade = oformitel_http.urllib.request.Request(
        "https://api.example/start")
    downgrade.add_header("Authorization", "Bearer secret")
    downgrade.add_header("Proxy-Authorization", "Basic proxy-secret")
    downgrade.add_unredirected_header("Proxy-Authorization", "Basic hidden")

    downgraded = handler.redirect_request(
        downgrade, io.BytesIO(b""), 302, "Found", {},
        "http://api.example/other")

    assert downgraded is not None
    assert not _request_has_header(downgraded, "Authorization")
    assert not _request_has_header(downgraded, "Proxy-Authorization")

    same_origin = oformitel_http.urllib.request.Request(
        "https://api.example/start")
    same_origin.add_header("Authorization", "Bearer secret")
    same_origin.add_header("Proxy-Authorization", "Basic proxy-secret")
    kept = handler.redirect_request(
        same_origin, io.BytesIO(b""), 302, "Found", {},
        "https://api.example/other")
    assert kept is not None
    assert kept.get_header("Authorization") == "Bearer secret"
    assert _request_has_header(kept, "Proxy-Authorization")


def test_localhost_http_artifact_gets_bearer(tmp_path, monkeypatch):
    api = _setup(monkeypatch, tmp_path, [FakeResponse(b"LOCAL")])
    monkeypatch.setenv("OFORMITEL_API_URL", "http://localhost:8123")

    oformitel_http._download("http://localhost:8123/file.docx", "secret",
                             tmp_path / "local.docx")

    assert api.calls[0].get_header("Authorization") == "Bearer secret"


def test_render_requires_requested_docx(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    md = tmp_path / "paper.md"
    md.write_text("# Работа\n", encoding="utf-8")
    out = tmp_path / "build-no-docx"
    _setup(monkeypatch, tmp_path, [
        _json_response({
            "job_id": "job-no-docx",
            "artifacts": {},
        }),
    ])

    code = oformitel_http.main([
        "render", str(md), "--out", str(out),
    ])

    assert code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert any(item["format"] == "docx"
               for item in result["download_errors"])


def test_non_png_figure_401_is_login_error(tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    out = tmp_path / "fig-non-png-401"
    _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-md", "plan": "single"}),
        _json_response({
            "project": "proj-md",
            "figure": {
                "id": "fig-md", "number": "1", "engine": "flowchart",
                "files": {
                    "md": "/api/agent/v1/figures/projects/proj-md/"
                          "figures/fig-md/file?name=md",
                },
            },
        }),
        _http_error(
            "https://api.example/api/agent/v1/figures/projects/proj-md/"
            "figures/fig-md/file?name=md", 401, "UNAUTHORIZED",
            "Необходима авторизация."),
    ])

    code = oformitel_http.main([
        "figure", "--description", "Схема процесса из пяти шагов",
        "--out", str(out),
    ])

    assert code == 1
    assert "Выполните `oformitel login`" in capsys.readouterr().out
    saved = json.loads((out / "figure.json").read_text(encoding="utf-8"))
    assert saved["project"] == "proj-md"
    assert saved["figure_id"] == "fig-md"


def test_update_failure_is_not_reported_as_full_success(
        tmp_path, monkeypatch, capsys):
    _seed_token(tmp_path)
    source = tmp_path / "chart.vl.json"
    source.write_text('{"mark": "bar"}\n', encoding="utf-8")
    out = tmp_path / "fig-update-error"
    _setup(monkeypatch, tmp_path, [
        _json_response({"project": "proj-upd", "plan": "single"}),
        _json_response({
            "project": "proj-upd",
            "figure": {
                "id": "fig-upd", "number": "1", "engine": "bar",
                "files": {
                    "png": "/api/agent/v1/figures/projects/proj-upd/"
                           "figures/fig-upd/file?name=png",
                },
            },
        }),
        _http_error(
            "https://api.example/api/agent/v1/figures/projects/"
            "proj-upd/update", 500, "INTERNAL", "Сбой update."),
        FakeResponse(b"PNG"),
    ])

    code = oformitel_http.main([
        "figure-render", "--source-file", str(source),
        "--engine", "bar", "--title", "Схема", "--out", str(out),
    ])

    assert code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert result["update_applied"] is False
    assert "Сбой update" in result["update_error"]
    saved = json.loads((out / "figure.json").read_text(encoding="utf-8"))
    assert saved["ok"] is False
    assert saved["update_error"]
