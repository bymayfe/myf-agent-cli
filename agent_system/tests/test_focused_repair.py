import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for d in ("core", "engines", "agents", "llm", "storage"):
    p = str(ROOT / d)
    if p not in sys.path:
        sys.path.insert(0, p)

from focused_repair import (failing_test_ids, failure_section, focused_repair, parse_reply,  # noqa: E402
                            replace_function, split_test_id)

ERR = """____________________ TestC.test_evict ____________________
    def test_evict(self):
>       assert 1 == 2
E       assert 1 == 2
tests/test_c.py:5: AssertionError
______________________ test_other ______________________
E   boom
=========================== short test summary info ============================
FAILED tests/test_c.py::TestC::test_evict - assert 1 == 2
FAILED tests/test_c.py::test_other[1] - boom
FAILED tests/test_c.py::test_other[2] - boom
"""


def test_ids_and_sections():
    assert failing_test_ids(ERR) == ["tests/test_c.py::TestC::test_evict", "tests/test_c.py::test_other[1]",
                                     "tests/test_c.py::test_other[2]"]
    assert split_test_id("tests/test_c.py::TestC::test_evict") == ("tests/test_c.py", "TestC.test_evict")
    assert split_test_id("tests/t.py::test_other[1]") == ("tests/t.py", "test_other")
    sec = failure_section(ERR, "test_evict")
    assert "assert 1 == 2" in sec and "boom" not in sec


def test_replace_function_keeps_class_indent_and_rejects_wrong_name():
    src = "class C:\n    def a(self):\n        return 1\n\n    def b(self):\n        return 2\n"
    out = replace_function(src, "C.a", "def a(self):\n    return 10\n")
    assert out == "class C:\n    def a(self):\n        return 10\n\n    def b(self):\n        return 2\n"
    assert replace_function(src, "C.a", "def z(self):\n    return 1\n") is None
    assert replace_function(src, "C.a", "def a(self):\n  return (\n") is None


def test_parse_reply():
    v, f = parse_reply("VERDICT: **TEST**\nREASON: x\n```python\n# FILE: tests/t.py\ndef test_a():\n    assert 1\n```")
    assert v == "TEST" and f.startswith("def test_a")
    assert parse_reply("no verdict") == (None, None)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _allow(monkeypatch):
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)


def _project(tmp_path, code, test):
    (tmp_path / "tests").mkdir()
    (tmp_path / "calc.py").write_text(code)
    (tmp_path / "tests" / "test_calc.py").write_text(test)
    return str(tmp_path)


TEST_SRC = ("from calc import add, sub\n\ndef test_add():\n    assert add(2, 3) == 5\n\n"
            "def test_sub():\n    assert sub(5, 3) == 2\n\ndef test_sub_neg():\n    assert sub(1, 3) == 2\n")


def _run(project):
    from test_runner import run_code_verification_tests
    return run_code_verification_tests(project)


def test_wrong_test_is_fixed_and_wrong_code_kept_out(tmp_path):
    proj = _project(tmp_path, "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n", TEST_SRC)
    base = _run(proj)
    assert base.get("error") and base["passed"] == 2
    calls = []

    def llm(system, user, temp):
        calls.append(user)
        # İlk deneme geçen testi bozan bir kod değişikliği: geri alınmalı; ikinci deneme testi düzeltir.
        if len(calls) == 1:
            return "VERDICT: CODE\nREASON: r\n```python\ndef sub(a, b):\n    return 2 if a < b else 0\n```"
        return "VERDICT: TEST\nREASON: r\n```python\ndef test_sub_neg():\n    assert sub(1, 3) == -2\n```"

    res = focused_repair(proj, "add ve sub yaz; sub(a, b) = a - b", base["error"], _run, llm,
                         counts={"passed": base["passed"], "failed": base["failed"], "errors": base["errors"]},
                         log=lambda m: None)
    assert res["fixed"] == ["tests/test_calc.py::test_sub_neg"]
    assert not res["result"].get("error")
    assert "return a - b" in (tmp_path / "calc.py").read_text()      # gerileme yapan değişiklik geri alındı
    assert "== -2" in (tmp_path / "tests/test_calc.py").read_text()
    assert "USER REQUEST" in calls[0] and "def sub(a, b)" in calls[0]


def test_wrong_code_is_fixed_and_vacuous_test_refused(tmp_path):
    proj = _project(tmp_path, "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return b - a\n",
                    TEST_SRC.replace("== 2\n", "== -2\n", 1).replace("sub(1, 3) == 2", "sub(1, 3) == -2"))
    (tmp_path / "tests/test_calc.py").write_text(TEST_SRC.replace("sub(1, 3) == 2", "sub(1, 3) == -2"))
    base = _run(proj)
    assert base.get("error")
    replies = iter([
        "VERDICT: TEST\n```python\ndef test_sub():\n    assert True\n```",           # boş test: reddedilir
        "VERDICT: CODE\n```python\ndef sub(a, b):\n    return a - b\n```",
    ])
    res = focused_repair(proj, "sub(a, b) = a - b", base["error"], _run, lambda s, u, t: next(replies),
                         counts={"passed": base["passed"], "failed": base["failed"], "errors": base["errors"]},
                         log=lambda m: None)
    assert len(res["fixed"]) == 2 and not res["result"].get("error")
    assert "return a - b" in (tmp_path / "calc.py").read_text()


def test_skips_when_too_many_failures(tmp_path):
    err = "\n".join(f"FAILED tests/t.py::test_{i} - x" for i in range(30))
    assert focused_repair(str(tmp_path), "", err, _run, lambda *a: "", counts={"passed": 3})["fixed"] == []


def test_pick_representatives_groups_by_error():
    from focused_repair import pick_representatives
    secs, ids = [], []
    for i in range(6):
        msg = "E       ValueError: list.remove(x): x not in list" if i < 4 else f"E       assert {i} == 0"
        secs.append(f"_____ test_{i} _____\n    def test_{i}():\n{msg}\ntests/t.py:{i}: Error")
        ids.append(f"tests/t.py::test_{i}")
    err = "\n".join(secs) + "\n=========== short test summary info ===========\n"
    reps = pick_representatives(err, ids)
    assert reps[0] == "tests/t.py::test_0" and len(reps) == 2     # 4'lü grup önce; assert N == N tek grup


def test_shared_root_cause_fixed_once(tmp_path):
    code = "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return [a].remove(b)\n"
    test = "from calc import add, sub\n\ndef test_add():\n    assert add(1, 1) == 2\n\n" + "".join(
        f"def test_s{i}():\n    assert sub({i + 5}, {i}) == 5\n\n" for i in range(5))
    proj = _project(tmp_path, code, test)
    base = _run(proj)
    assert base["failed"] == 5
    calls = []

    def llm(system, user, temp):
        calls.append(user)
        return "VERDICT: CODE\n```python\ndef sub(a, b):\n    return a - b\n```"

    res = focused_repair(proj, "sub(a, b) = a - b", base["error"], _run, llm,
                         counts={"passed": base["passed"], "failed": base["failed"], "errors": base["errors"]},
                         log=lambda m: None)
    assert len(calls) == 1 and not res["result"].get("error")


def test_multi_function_code_fix(tmp_path):
    code = ("class C:\n    def __init__(self):\n        self.d = {}\n\n"
            "    def put(self, k, v):\n        self.d[k] = v\n        self.n += 1\n\n"
            "    def get(self, k):\n        return self.d[k]\n")
    test = ("from calc import C\n\ndef test_ok():\n    assert C().d == {}\n\n"
            "def test_put():\n    c = C()\n    c.put(1, 2)\n    assert c.get(1) == 2 and c.n == 1\n")
    proj = _project(tmp_path, code, test)
    base = _run(proj)
    reply = ("VERDICT: CODE\n```python\n    def __init__(self):\n        self.d = {}\n        self.n = 0\n\n"
             "    def put(self, k, v):\n        self.d[k] = v\n        self.n += 1\n```")
    res = focused_repair(proj, "C", base["error"], _run, lambda s, u, t: reply,
                         counts={"passed": base["passed"], "failed": base["failed"], "errors": base["errors"]},
                         log=lambda m: None)
    assert res["fixed"] and not res["result"].get("error")
    assert "self.n = 0" in (tmp_path / "calc.py").read_text()


def test_net_improvement_kept_without_target(tmp_path):
    code = "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a + b\n"
    test = ("from calc import add, sub\n\ndef test_z():\n    assert 1\n\ndef test_sub():\n    assert sub(3, 1) == 99\n\n"
            "def test_add():\n    assert add(1, 1) == 2\n\ndef test_add2():\n    assert add(2, 2) == 4\n")
    proj = _project(tmp_path, code, test)
    base = _run(proj)
    # temsilci test_sub; model add'i düzeltir: hedef geçmez ama 2 test kazanılır -> tutulur
    reply = "VERDICT: CODE\n```python\ndef add(a, b):\n    return a + b\n```"
    res = focused_repair(proj, "add", base["error"], _run, lambda s, u, t: reply,
                         counts={"passed": base["passed"], "failed": base["failed"], "errors": base["errors"]},
                         log=lambda m: None)
    assert res.get("improved") and res["result"]["passed"] >= 3
    assert "return a + b" in (tmp_path / "calc.py").read_text().split("def sub")[0]


def test_rerun_with_locals_shows_object_state(tmp_path):
    from focused_repair import rerun_with_locals
    proj = _project(tmp_path, "class C:\n    def __init__(self):\n        self.items = [('a', 9.5)]\n\n"
                    "    def drop(self, k):\n        self.items.remove((k, 1))\n",
                    "from calc import C\n\ndef test_drop():\n    C().drop('a')\n")
    out = rerun_with_locals(proj, "tests/test_calc.py::test_drop")
    assert "items=[('a', 9.5)]" in out and "ValueError" in out
