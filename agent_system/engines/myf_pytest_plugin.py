"""myf_pytest_plugin — harness'ın pytest'e eklediği küçük eklenti (-p myf_pytest_plugin).

Test istemcisi (Flask test_client / Starlette-FastAPI TestClient) 5xx döndüğünde sunucunun gövdesini
rapora ekler. Uygulama hatayı `except Exception: return {"error": str(e)}, 500` ile yutunca model yalnızca
`assert 500 == 201` görüyordu (bench b1 todoapi); gerçek hata mesajı artık başarısız testin çıktısında.
"""
import pytest

_seen: list = []


def _record(method, url, status, body):
    if status >= 500 and len(_seen) < 5:
        _seen.append(f"{method} {url} -> {status}: {str(body)[:600]}")


def _patch_flask():
    try:
        from flask.testing import FlaskClient
    except Exception:
        return
    orig = FlaskClient.open
    if getattr(orig, "_myf", False):
        return

    def open(self, *args, **kwargs):
        resp = orig(self, *args, **kwargs)
        try:
            if resp.status_code >= 500 and not any("raised (server-side" in x for x in _seen):
                url = args[0] if args and isinstance(args[0], str) else kwargs.get("path", "")
                _record(kwargs.get("method", "GET"), url, resp.status_code, resp.get_data(as_text=True))
        except Exception:
            pass
        return resp
    open._myf = True
    FlaskClient.open = open
    try:
        from flask import got_request_exception
        got_request_exception.connect(_on_flask_exception)
    except Exception:
        pass


def _short_tb(exc) -> str:
    """Yalnızca proje frame'leri + son satır (site-packages/stdlib gürültüsü olmadan)."""
    import os
    import traceback
    frames = [f for f in traceback.extract_tb(exc.__traceback__)
              if "site-packages" not in f.filename and os.sep + "lib" + os.sep + "python" not in f.filename]
    lines = [f"  File {os.path.relpath(f.filename)}:{f.lineno} in {f.name}\n    {(f.line or '').strip()}"
             for f in frames[-4:]]
    return "\n".join(lines + [f"{type(exc).__name__}: {exc}"])


def _on_flask_exception(sender, exception=None, **kwargs):
    try:
        from flask import request
        where = f"{request.method} {request.path}"
    except Exception:
        where = "request"
    if exception is not None and len(_seen) < 5:
        _seen.append(f"{where} raised (server-side traceback):\n{_short_tb(exception)}")


def _patch_starlette():
    try:
        from starlette.testclient import TestClient
    except Exception:
        return
    orig = TestClient.request
    if getattr(orig, "_myf", False):
        return

    def request(self, method, url, *args, **kwargs):
        resp = orig(self, method, url, *args, **kwargs)
        try:
            if resp.status_code >= 500:
                _record(method, url, resp.status_code, resp.text)
        except Exception:
            pass
        return resp
    request._myf = True
    TestClient.request = request


def pytest_configure(config):
    _patch_flask()
    _patch_starlette()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    if call.when == "setup":
        _seen.clear()
    outcome = yield
    rep = outcome.get_result()
    if rep.failed and _seen:
        rep.sections.append(("server 5xx responses (body returned by the app)", "\n".join(_seen)))
    if call.when == "teardown":
        _seen.clear()


# --- Test bazlı sonuç dökümü: harness, son koşuda geçen testleri QA yeniden yazımına karşı korur ---
_outcomes: dict = {}


def pytest_runtest_logreport(report):
    nid = report.nodeid
    if report.when == "setup" and report.failed:
        _outcomes[nid] = "error"
    elif report.when == "call":
        _outcomes[nid] = "passed" if report.passed else ("skipped" if report.skipped else "failed")
    elif report.when == "teardown" and report.failed and _outcomes.get(nid) == "passed":
        _outcomes[nid] = "error"


def pytest_sessionfinish(session, exitstatus):
    import json
    import os
    path = os.environ.get("MYF_PYTEST_OUTCOMES")
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_outcomes, fh)
    except OSError:
        pass
