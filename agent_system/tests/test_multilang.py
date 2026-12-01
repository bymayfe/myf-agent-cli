"""Go / JS test koşucuları: test başına sayım, hata raporu, dispatcher yedekleri."""
import json
import os
import shutil
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ("core", "engines", "agents", "llm", "storage", ""):
    _p = os.path.join(_ROOT, _d)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_runner  # noqa: E402
from test_runner import parse_go_test_json, parse_js_test_counts, js_failure_report  # noqa: E402


@pytest.fixture
def allow_all(monkeypatch):
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)


def _ev(**kw):
    return json.dumps(kw)


def test_go_json_counts_leaf_tests_and_skips_parents():
    out = "\n".join([
        _ev(Action="pass", Package="calc", Test="TestAdd"),
        _ev(Action="output", Package="calc", Test="TestSub/x", Output="    calc_test.go:10: got 4 want 2\n"),
        _ev(Action="fail", Package="calc", Test="TestSub/x"),
        _ev(Action="pass", Package="calc", Test="TestSub/y"),
        _ev(Action="fail", Package="calc", Test="TestSub"),
        _ev(Action="fail", Package="calc"),
    ])
    r = parse_go_test_json(out)
    assert (r["passed"], r["failed"], r["errors"]) == (2, 1, 0)
    assert "calc_test.go:10: got 4 want 2" in r["report"]
    assert r["file"] == "calc_test.go"


def test_go_json_build_failure_is_an_error():
    out = "\n".join([
        _ev(ImportPath="calc [calc.test]", Action="build-output", Output="./calc_test.go:14:34: undefined: Mul\n"),
        _ev(ImportPath="calc [calc.test]", Action="build-fail"),
        _ev(Action="fail", Package="calc", FailedBuild="calc [calc.test]"),
    ])
    r = parse_go_test_json(out)
    assert (r["passed"], r["failed"], r["errors"]) == (0, 0, 1)
    assert "undefined: Mul" in r["report"]


def test_js_counts_node_jest_vitest_mocha():
    assert parse_js_test_counts("ℹ tests 4\nℹ pass 3\nℹ fail 1\n") == {"passed": 3, "failed": 1}
    assert parse_js_test_counts("# tests 2\n# pass 2\n# fail 0\n") == {"passed": 2, "failed": 0}
    assert parse_js_test_counts("Tests:       1 failed, 3 passed, 4 total\n") == {"passed": 3, "failed": 1}
    assert parse_js_test_counts(" Test Files  1 failed (1)\n      Tests  2 failed | 5 passed (7)\n") == \
        {"passed": 5, "failed": 2}
    assert parse_js_test_counts("\n  3 passing (5ms)\n  1 failing\n") == {"passed": 3, "failed": 1}
    assert parse_js_test_counts("Error: Cannot find module 'x'") is None


def test_js_failure_report_drops_internal_frames(tmp_path):
    text = ("ℹ pass 1\n✖ failing tests:\n\ntest at test/a.test.js:5:1\n✖ sub\n  AssertionError: 4 !== 2\n"
            f"      at TestContext.<anonymous> ({tmp_path.resolve()}/test/a.test.js:5:28)\n"
            "      at Test.run (node:internal/test_runner/test:1402:25)\nnpm notice run node --test\n")
    rep = js_failure_report(text, tmp_path)
    assert "AssertionError: 4 !== 2" in rep and "(test/a.test.js:5:28)" in rep
    assert "node:internal" not in rep and "npm notice" not in rep


def test_go_test_path_is_a_test():
    from brain import is_test_path
    assert is_test_path("calc_test.go") and is_test_path("pkg/store_test.go")
    assert not is_test_path("calc.go")


def test_restore_snapshot_removes_added_go_and_js_files(tmp_path):
    import main
    (tmp_path / "a.go").write_text("package a\n")
    snap = main._snapshot_project(str(tmp_path))
    (tmp_path / "b.go").write_text("package a\n")
    (tmp_path / "c.js").write_text("x\n")
    (tmp_path / "NOTES.md").write_text("doc\n")
    main._restore_code_snapshot(str(tmp_path), snap)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["NOTES.md", "a.go"]


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_runner_counts_and_creates_go_mod(tmp_path, allow_all):
    (tmp_path / "calc.go").write_text("package calc\n\nfunc Add(a, b int) int { return a + b }\n"
                                      "func Sub(a, b int) int { return a + b }\n")
    (tmp_path / "calc_test.go").write_text(
        'package calc\n\nimport "testing"\n\n'
        'func TestAdd(t *testing.T) { if Add(1, 2) != 3 { t.Fatal("add") } }\n'
        'func TestSub(t *testing.T) { if got := Sub(3, 1); got != 2 { t.Errorf("Sub(3,1)=%d want 2", got) } }\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert (tmp_path / "go.mod").exists()
    assert r["language"] == "go"
    assert (r["passed"], r["failed"], r["errors"]) == (1, 1, 0)
    assert "Sub(3,1)=4 want 2" in r["error"] and r["file"] == "calc_test.go"


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_runner_compile_error(tmp_path, allow_all):
    (tmp_path / "go.mod").write_text("module m\n\ngo 1.22\n")
    (tmp_path / "m.go").write_text("package m\n\nfunc F() int { return y }\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error_type"] == "syntax" and r["errors"] == 1 and r["file"] == "m.go"
    assert "undefined: y" in r["error"]


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_node_runner_without_package_json_uses_node_test(tmp_path, allow_all):
    (tmp_path / "calc.js").write_text("module.exports = { add: (a, b) => a + b, sub: (a, b) => a + b };\n")
    (tmp_path / "calc.test.js").write_text(
        "const test = require('node:test'); const assert = require('node:assert');\n"
        "const { add, sub } = require('./calc');\n"
        "test('add', () => assert.strictEqual(add(1, 2), 3));\n"
        "test('sub', () => assert.strictEqual(sub(3, 1), 2));\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["language"] == "node"
    assert (r["passed"], r["failed"]) == (1, 1)
    assert "4 !== 2" in r["error"]


@pytest.mark.skipif(not shutil.which("npm"), reason="npm yok")
def test_node_runner_npm_test_without_dependencies(tmp_path, allow_all):
    (tmp_path / "package.json").write_text(json.dumps({"name": "x", "version": "1.0.0",
                                                         "scripts": {"test": "node --test"}}))
    (tmp_path / "a.test.js").write_text("require('node:test')('ok', () => {});\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] is None and r["passed"] == 1 and r["failed"] == 0


def test_go_mod_block_is_a_file():
    from code_parser import extract_code_blocks
    blocks = extract_code_blocks("```\n// FILE: go.mod\nmodule calc\n\ngo 1.22\n```")
    assert [b["filename"] for b in blocks] == ["go.mod"]


def test_go_and_js_failures_summarized_for_feedback():
    import main
    err = ("Go Test Hatasi:\n[Komut]: go test ./...\n[Terminal]:\ncalc_test.go:10: Sub(3,1)=4 want 2\n"
           "--- FAIL: TestSub (0.00s)\n=== 1 failed, 1 passed, 0 errors ===")
    assert "Sub(3,1)=4 want 2" in main.summarize_pytest_failures(err)
    assert main.parse_pytest_summary(err) == {"passed": 1, "failed": 1, "errors": 0}
    assert "T:TestSub" in main._failing_set(err)


def test_dependency_feedback_targets_language_manifest(tmp_path):
    import main
    (tmp_path / "package.json").write_text('{"name": "x"}')
    msg = main.build_dependency_feedback(str(tmp_path), "npm ERR! 404 Not Found - left-padz")
    assert "Rewrite ONLY package.json" in msg and "# FILE: package.json" in msg


def test_language_detection_from_text_and_disk(tmp_path):
    from stack_rules import detect_language, project_language
    assert detect_language("Go ile (sadece standart kütüphane) bir paket yaz") == "go"
    assert detect_language("Node.js ile (harici paket YOK) slug kütüphanesi") == "javascript"
    assert detect_language("Sadece Python standart kütüphanesiyle bir araç") == "python"
    assert detect_language("Bir alışveriş sepeti kütüphanesi yaz") == "python"
    (tmp_path / "go.mod").write_text("module x\n")
    assert project_language(str(tmp_path), "Python ile") == "go"


def test_stack_rules_reach_every_pipeline_role():
    from agents import build_agent_prompt, load_agents
    from stack_rules import stack_rules
    ctx = {"project_brief": "Go ile hesap paketi", "STACK_RULES": stack_rules("go")}
    for agent in load_agents():
        prompt = build_agent_prompt(agent, ctx, [])
        assert "LANGUAGE RULES" in prompt and "*_test.go" in prompt, agent.role_type
        assert prompt.rstrip().endswith("Tests run with `go test ./...`.")


def test_subagent_code_snapshot_includes_go_and_js(tmp_path):
    from subagent_engine import _project_code_snapshot
    (tmp_path / "calc.go").write_text("package calc\n")
    (tmp_path / "calc_test.go").write_text("package calc\n")
    (tmp_path / "app.js").write_text("module.exports = {}\n")
    snap = _project_code_snapshot(str(tmp_path))
    assert "calc.go" in snap and "app.js" in snap and "calc_test.go" not in snap
    assert "calc_test.go" in _project_code_snapshot(str(tmp_path), include_tests=True)


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_unused_and_missing_stdlib_imports_fixed(tmp_path, allow_all):
    (tmp_path / "go.mod").write_text("module calc\n\ngo 1.22\n")
    (tmp_path / "calc.go").write_text('package calc\n\nimport (\n\t"fmt"\n\t"strings"\n)\n\n'
                                      'func S(x int) string { return strconv.Itoa(x) + fmt.Sprint(1) }\n')
    (tmp_path / "calc_test.go").write_text('package calc\n\nimport "testing"\nimport "math"\n\n'
                                           'func TestS(t *testing.T) { if S(2) != strings.TrimSpace("21") { t.Fatal("x") } }\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] is None and r["passed"] == 1, r.get("error")
    assert sorted(r["autofixed"]) == ["calc.go", "calc_test.go"]
    assert '"strconv"' in (tmp_path / "calc.go").read_text() and '"strings"' not in (tmp_path / "calc.go").read_text()


def test_go_import_of_missing_local_package_dropped(tmp_path, allow_all):
    (tmp_path / "go.mod").write_text("module notlar\n\ngo 1.22\n")
    (tmp_path / "main.go").write_text('package main\n\nimport (\n\t"fmt"\n\n\t"notlar/server" // yorum\n)\n\n'
                                      'func main() { fmt.Println(Add(1, 2)) }\n')
    (tmp_path / "server.go").write_text('package main\n\nfunc Add(a, b int) int { return a + b }\n')
    (tmp_path / "server_test.go").write_text('package main\n\nimport "testing"\n\n'
                                             'func TestAdd(t *testing.T) { if Add(1, 2) != 3 { t.Fatal("x") } }\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] is None and r["passed"] == 1, r.get("error")
    assert "notlar/server" not in (tmp_path / "main.go").read_text()


def test_js_const_reassignment_becomes_let(tmp_path, allow_all):
    (tmp_path / "slug.js").write_text("function u(base, seen) {\n  const s = base;\n  let n = 1;\n"
                                      "  while (seen.has(s)) {\n    s = `${base}-${n}`;\n    n++;\n  }\n  return s;\n}\n"
                                      "module.exports = { u };\n")
    (tmp_path / "slug.test.js").write_text("const { test } = require('node:test');\nconst assert = require('node:assert/strict');\n"
                                           "const { u } = require('./slug');\n"
                                           "test('u', () => { assert.equal(u('a', new Set(['a'])), 'a-1'); });\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["passed"] == 1 and not r.get("failed"), r.get("error")
    assert r["autofixed"] == ["slug.js"] and "let s = base" in (tmp_path / "slug.js").read_text()


def test_js_tests_appended_after_describe_move_inside(tmp_path, allow_all):
    (tmp_path / "inv.js").write_text("class Inv { constructor() { this.n = 0; } add() { this.n++; } }\n"
                                     "module.exports = { Inv };\n")
    (tmp_path / "inv.test.js").write_text(
        "const { test, describe, beforeEach } = require('node:test');\nconst assert = require('node:assert/strict');\n"
        "const { Inv } = require('./inv');\n\ndescribe('Inv', () => {\n  let inv;\n  beforeEach(() => { inv = new Inv(); });\n"
        "  test('a', () => { inv.add(); assert.equal(inv.n, 1); });\n});\n\n"
        "    test('b', () => {\n      assert.equal(inv.n, 0);\n    });\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert (r["passed"], r.get("failed")) == (2, 0), r.get("error")
    assert r["autofixed"] == ["inv.test.js"]
    assert (tmp_path / "inv.test.js").read_text().rstrip().endswith("});")


def test_js_orphan_tests_left_alone_when_name_is_really_missing(tmp_path):
    f = tmp_path / "x.test.js"
    src = "describe('x', () => {\n  test('a', () => {});\n});\ntest('b', () => { foo(); });\n"
    f.write_text(src)
    err = f"ReferenceError: foo is not defined\n    at TestContext.<anonymous> ({f}:4:20)\n"
    assert test_runner.js_fix_orphan_tests(tmp_path, err) == [] and f.read_text() == src


def test_go_skip_pattern_names_each_panicked_test():
    assert test_runner.go_skip_pattern([("p", "TestA"), ("p", "TestB/y")]) == "^TestA$|^TestB$/^y$"
    assert test_runner.go_skip_pattern([]) == ""


def test_go_panic_skips_and_reruns_the_rest(tmp_path, allow_all):
    (tmp_path / "go.mod").write_text("module s\n\ngo 1.22\n")
    (tmp_path / "s.go").write_text("package s\n\nfunc At(a []int, i int) int { return a[i] }\n")
    (tmp_path / "s_test.go").write_text(
        'package s\n\nimport "testing"\n\n'
        'func TestA(t *testing.T) { At(nil, 3) }\n'
        'func TestB(t *testing.T) {\n\tfor _, n := range []string{"x", "y", "z"} {\n'
        '\t\tt.Run(n, func(t *testing.T) { if n == "y" { At(nil, 1) } })\n\t}\n}\n'
        'func TestC(t *testing.T) {}\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert (r["passed"], r["failed"], r["errors"]) == (3, 2, 0), r.get("error")
    assert "index out of range" in r["error"] and "TestB/y" in r["error"]


def test_go_adapter_find_and_replace_functions():
    import focused_repair_go as g
    src = ('package kv\n\ntype Store struct {\n\tm map[string]string\n}\n\n'
           'func (s *Store) Get(k string) (string, bool) {\n\tif k == "}" {\n\t\treturn "", false\n\t}\n'
           '\tv, ok := s.m[k]\n\treturn v, ok\n}\n\nfunc New() *Store { return &Store{m: map[string]string{}} }\n')
    loc = g.find_function(src, "Store.Get")
    assert loc and loc[2].startswith("func (s *Store) Get") and loc[2].rstrip().endswith("}")
    new = g.replace_function(src, "Store.Get", 'func (s *Store) Get(k string) (string, bool) {\n\treturn "x", true\n}\n')
    assert new and 'return "x", true' in new and "func New()" in new and 'k == "}"' not in new
    assert g.replace_function(src, "Store.Get", "func (s *Store) Get(k string) (string, bool) {\n\treturn \n") is None
    assert {"New", "Get"} <= g._called_names('s := New()\nv, _ := s.Get("a")\nif len(v) > 0 {}')
    assert g._asserts_something('if got != 2 { t.Errorf("x") }')
    assert g.parse_reply("VERDICT: CODE\n```go\nfunc New() *Store { return nil }\n```")[0] == "CODE"


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_outcomes_and_focused_repair_fixes_code(tmp_path, allow_all):
    import focused_repair
    (tmp_path / "go.mod").write_text("module calc\n\ngo 1.22\n")
    (tmp_path / "calc.go").write_text("package calc\n\nfunc Add(a, b int) int { return a + b }\n\n"
                                      "func Sub(a, b int) int {\n\treturn a + b\n}\n")
    (tmp_path / "calc_test.go").write_text(
        'package calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) { if Add(1, 2) != 3 { t.Fatal("add") } }\n\n'
        'func TestSub(t *testing.T) {\n\tif got := Sub(3, 1); got != 2 {\n\t\tt.Errorf("Sub(3,1)=%d want 2", got)\n\t}\n}\n')
    base = test_runner.run_code_verification_tests(str(tmp_path))
    outcomes = json.loads((tmp_path / ".myfcli" / "test_outcomes.json").read_text())
    assert outcomes == {"calc_test.go::TestAdd": "passed", "calc_test.go::TestSub": "failed"}
    reply = "TRACE: 3-1 is 2\nVERDICT: CODE\nREASON: adds\n```go\nfunc Sub(a, b int) int {\n\treturn a - b\n}\n```"
    out = focused_repair.focused_repair(str(tmp_path), "Sub returns a-b", base["error"],
                                        test_runner.run_code_verification_tests, lambda s, u, t: reply,
                                        counts={"passed": 1, "failed": 1, "errors": 0}, log=lambda m: None)
    assert out["fixed"] == ["calc_test.go::TestSub"] and out["changed"] == ["calc.go"]
    assert out["result"]["error"] is None


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_module_in_subdirectory_is_tested_there(tmp_path, allow_all):
    sub = tmp_path / "kv"
    sub.mkdir()
    (sub / "go.mod").write_text("module kv\n\ngo 1.22\n")
    (sub / "store.go").write_text("package kv\n\nfunc Two() int { return 3 }\n")
    (sub / "store_test.go").write_text('package kv\n\nimport "testing"\n\n'
                                       'func TestTwo(t *testing.T) { if Two() != 2 { t.Errorf("Two()=%d", Two()) } }\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert not (tmp_path / "go.mod").exists()
    assert (r["passed"], r["failed"]) == (0, 1) and r["file"] == "kv/store_test.go"
    outcomes = json.loads((tmp_path / ".myfcli" / "test_outcomes.json").read_text())
    assert outcomes == {"kv/store_test.go::TestTwo": "failed"}
    import focused_repair_go
    assert "Two()=3" in focused_repair_go.rerun_with_locals(str(tmp_path), "kv/store_test.go::TestTwo")


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_focused_repair_shows_compile_error_on_retry(tmp_path, allow_all):
    import focused_repair
    (tmp_path / "go.mod").write_text("module calc\n\ngo 1.22\n")
    (tmp_path / "calc.go").write_text("package calc\n\nfunc Add(a, b int) int { return a + b }\n\n"
                                      "func Sub(a, b int) int {\n\treturn a + b\n}\n")
    (tmp_path / "calc_test.go").write_text(
        'package calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) { if Add(1, 2) != 3 { t.Fatal("add") } }\n\n'
        'func TestSub(t *testing.T) {\n\tif got := Sub(3, 1); got != 2 {\n\t\tt.Errorf("got %d", got)\n\t}\n}\n')
    base = test_runner.run_code_verification_tests(str(tmp_path))
    prompts = []
    bad = "VERDICT: CODE\n```go\nfunc Sub(a, b int) int {\n\treturn a - c\n}\n```"
    good = "VERDICT: CODE\n```go\nfunc Sub(a, b int) int {\n\treturn a - b\n}\n```"
    replies = iter([bad, good])
    out = focused_repair.focused_repair(str(tmp_path), "Sub", base["error"], test_runner.run_code_verification_tests,
                                        lambda s, u, t: (prompts.append(u), next(replies))[1],
                                        counts={"passed": 1, "failed": 1, "errors": 0}, log=lambda m: None)
    assert "It did not compile" in prompts[1] and "undefined: c" in prompts[1]
    assert out["fixed"] == ["calc_test.go::TestSub"]


def test_go_parent_failing_with_passing_subtests_counts_as_failure():
    out = "\n".join([
        _ev(Action="output", Package="kv", Test="TestStore", Output="    store_test.go:23: expected 1\n"),
        _ev(Action="pass", Package="kv", Test="TestStore/a"),
        _ev(Action="pass", Package="kv", Test="TestStore/b"),
        _ev(Action="fail", Package="kv", Test="TestStore"),
    ])
    r = parse_go_test_json(out)
    assert (r["passed"], r["failed"]) == (2, 1) and "store_test.go:23" in r["report"]


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_mixed_package_clauses_unified_and_no_binary_left(tmp_path, allow_all):
    (tmp_path / "go.mod").write_text("module notlar\n\ngo 1.22\n")
    (tmp_path / "main.go").write_text('package main\n\nimport "fmt"\n\nfunc main() { fmt.Println(Hello()) }\n')
    (tmp_path / "server.go").write_text('package server\n\nfunc Hello() string { return "hi" }\n')
    (tmp_path / "server_test.go").write_text('package server\n\nimport "testing"\n\n'
                                             'func TestHello(t *testing.T) { if Hello() != "hi" { t.Fatal("x") } }\n')
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] is None and r["passed"] == 1, r.get("error")
    assert (tmp_path / "server.go").read_text().startswith("package main")
    assert not (tmp_path / "notlar").exists()


def _write(tmp_path, monkeypatch, rel, text, role="developer"):
    import brain
    from config import set_output_dir
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)
    set_output_dir(str(tmp_path))
    return brain.write_output_file(rel, text, agent_name="dev", agent_role=role)


@pytest.mark.skipif(not shutil.which("gofmt"), reason="gofmt yok")
def test_go_partial_block_merged_by_function_name(tmp_path, monkeypatch):
    orig = ('package kv\n\nimport "sync"\n\ntype Store struct {\n\tmu sync.Mutex\n\tm  map[string]string\n}\n\n'
            'func New() *Store { return &Store{m: map[string]string{}} }\n\n'
            'func (s *Store) Get(k string) string {\n\treturn ""\n}\n\nfunc (s *Store) Keys() []string { return nil }\n')
    (tmp_path / "store.go").write_text(orig)
    part = ('import "sort"\n\nfunc (s *Store) Keys() []string {\n\tout := []string{}\n\tfor k := range s.m {\n'
            '\t\tout = append(out, k)\n\t}\n\tsort.Strings(out)\n\treturn out\n}\n')
    assert _write(tmp_path, monkeypatch, "store.go", part)
    got = (tmp_path / "store.go").read_text()
    assert "func New()" in got and "func (s *Store) Get" in got and "sort.Strings(out)" in got
    assert '"sort"' in got and got.count("func (s *Store) Keys") == 1


@pytest.mark.skipif(not shutil.which("gofmt"), reason="gofmt yok")
def test_go_syntax_guard_keeps_working_file(tmp_path, monkeypatch):
    good = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi")\n}\n'
    (tmp_path / "main.go").write_text(good)
    broken = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi"\n\t// thinking...\n'
    assert not _write(tmp_path, monkeypatch, "main.go", broken)
    assert (tmp_path / "main.go").read_text() == good


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_js_syntax_guard_keeps_working_file(tmp_path, monkeypatch):
    good = "function add(a, b) { return a + b; }\nmodule.exports = { add };\n"
    (tmp_path / "calc.js").write_text(good)
    assert not _write(tmp_path, monkeypatch, "calc.js", "function add(a, b) { return a + \nmodule.exports = { add };\n")
    assert (tmp_path / "calc.js").read_text() == good


def test_js_adapter_finds_functions_methods_and_tests():
    import focused_repair_js as j
    src = ("const MAP = { a: 1 };\nfunction slug(t) {\n  if (t === '}') { return ''; }\n  return t.toLowerCase();\n}\n"
           "const twice = (x) => x * 2;\nclass Inv {\n  constructor() { this.items = {}; }\n"
           "  add(sku, n) {\n    this.items[sku] = n;\n  }\n}\nmodule.exports = { slug, twice, Inv };\n")
    names = [q for q, *_ in j._decls(src)]
    assert {"slug", "twice", "Inv.constructor", "Inv.add"} <= set(names)
    new = j.replace_function(src, "Inv.add", "add(sku, n) {\n  this.items[sku] = (this.items[sku] || 0) + n;\n}")
    assert new and "(this.items[sku] || 0) + n" in new and "  add(sku, n) {" in new and "function slug" in new
    assert j.replace_function(src, "slug", "function slug(t) {\n  return t.(\n}") is None
    tsrc = "const test = require('node:test');\ntest('a.b works', () => {\n  assert.strictEqual(1, 1);\n});\n"
    assert j.find_function(tsrc, "a․b works")[2].startswith("test('a.b works'")


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_js_outcomes_and_focused_repair_fixes_code(tmp_path, allow_all):
    import focused_repair
    (tmp_path / "package.json").write_text('{"name": "c", "scripts": {"test": "node --test"}}')
    (tmp_path / "calc.js").write_text("function add(a, b) {\n  return a + b;\n}\nfunction sub(a, b) {\n  return a + b;\n}\n"
                                      "module.exports = { add, sub };\n")
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "calc.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\nconst { add, sub } = require('../calc');\n"
        "test('add works', () => { assert.strictEqual(add(1, 2), 3); });\n"
        "test('sub works', () => { assert.strictEqual(sub(3, 1), 2); });\n")
    base = test_runner.run_code_verification_tests(str(tmp_path))
    outcomes = json.loads((tmp_path / ".myfcli" / "test_outcomes.json").read_text())
    assert outcomes == {"test/calc.test.js::add works": "passed", "test/calc.test.js::sub works": "failed"}
    reply = "VERDICT: CODE\n```javascript\nfunction sub(a, b) {\n  return a - b;\n}\n```"
    out = focused_repair.focused_repair(str(tmp_path), "sub returns a-b", base["error"],
                                        test_runner.run_code_verification_tests, lambda s, u, t: reply,
                                        counts={"passed": 1, "failed": 1, "errors": 0}, log=lambda m: None)
    assert out["fixed"] == ["test/calc.test.js::sub works"] and out["changed"] == ["calc.js"]


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_jest_leftovers_in_node_test_file_are_translated(tmp_path, monkeypatch):
    src = ("const { test, describe } = require('node:test');\nlet x;\ndescribe('s', () => {\n"
           "  beforeAll((done) => { setTimeout(() => { x = 1; done(); }, 5); });\n  afterAll(() => {});\n"
           "  test('t', () => { expect(x).toBe(1); expect([x]).toEqual([1]); });\n});\n")
    (tmp_path / "test").mkdir()
    assert _write(tmp_path, monkeypatch, "test/a.test.js", src, role="qa_tester")
    got = (tmp_path / "test" / "a.test.js").read_text()
    assert "before((t, done) =>" in got and "after(() =>" in got and "beforeAll" not in got
    assert "assert.strictEqual(x, 1)" in got and "assert.deepStrictEqual([x], [1])" in got
    assert "{ test, describe, before, after }" in got
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] is None and r["passed"] == 1, r.get("error")


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_node_suite_failing_before_any_test_is_an_error(tmp_path, allow_all):
    (tmp_path / "a.test.js").write_text("const { describe, test } = require('node:test');\n"
                                        "describe('s', () => { nope(); test('t', () => {}); });\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] and r["errors"] == 1 and r["passed"] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_focused_repair_both_verdict_edits_test_and_code_together(tmp_path, allow_all):
    import focused_repair
    (tmp_path / "package.json").write_text('{"name": "c", "scripts": {"test": "node --test"}}')
    (tmp_path / "s.js").write_text("function uniq(t, ex) {\n  let b = t;\n  let n = 2;\n  while (ex.has(b)) { b = t + '-' + n; n = n.next(); }\n"
                                   "  return b;\n}\nfunction ok() {\n  return 1;\n}\nmodule.exports = { uniq, ok };\n")
    (tmp_path / "s.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\nconst { uniq, ok } = require('./s');\n"
        "test('ok', () => { assert.strictEqual(ok(), 1); });\n"
        "test('dup gets suffix', () => {\n  assert.strictEqual(uniq('a', new Set(['a'])), 'a-1');\n});\n")
    base = test_runner.run_code_verification_tests(str(tmp_path))
    reply = ("VERDICT: BOTH\n```javascript\ntest('dup gets suffix', () => {\n  assert.strictEqual(uniq('a', new Set(['a'])), 'a-2');\n});\n"
             "function uniq(t, ex) {\n  let b = t;\n  let n = 2;\n  while (ex.has(b)) { b = t + '-' + n; n++; }\n  return b;\n}\n```")
    out = focused_repair.focused_repair(str(tmp_path), "suffix -2, -3", base["error"], test_runner.run_code_verification_tests,
                                        lambda s, u, t: reply, counts={"passed": 1, "failed": 1, "errors": 0}, log=lambda m: None)
    assert out["fixed"] == ["s.test.js::dup gets suffix"] and sorted(out["changed"]) == ["s.js", "s.test.js"]


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_focused_repair_keeps_fix_that_turns_crash_into_assertion(tmp_path, allow_all):
    import focused_repair
    (tmp_path / "package.json").write_text('{"name": "c", "scripts": {"test": "node --test"}}')
    (tmp_path / "s.js").write_text("function uniq(t, ex) {\n  let b = t;\n  let n = 2;\n  while (ex.has(b)) { b = t + '-' + n; n = n.next(); }\n"
                                   "  return b;\n}\nfunction ok() {\n  return 1;\n}\nmodule.exports = { uniq, ok };\n")
    (tmp_path / "s.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\nconst { uniq, ok } = require('./s');\n"
        "test('ok', () => { assert.strictEqual(ok(), 1); });\n"
        "test('dup gets suffix', () => {\n  assert.strictEqual(uniq('a', new Set(['a'])), 'a-1');\n});\n")
    base = test_runner.run_code_verification_tests(str(tmp_path))
    code = ("VERDICT: CODE\n```javascript\nfunction uniq(t, ex) {\n  let b = t;\n  let n = 2;\n"
            "  while (ex.has(b)) { b = t + '-' + n; n++; }\n  return b;\n}\n```")
    test_fix = ("VERDICT: TEST\n```javascript\ntest('dup gets suffix', () => {\n"
                "  assert.strictEqual(uniq('a', new Set(['a'])), 'a-2');\n});\n```")
    replies = iter([code, test_fix])
    out = focused_repair.focused_repair(str(tmp_path), "suffix -2, -3", base["error"], test_runner.run_code_verification_tests,
                                        lambda s, u, t: next(replies), counts={"passed": 1, "failed": 1, "errors": 0},
                                        log=lambda m: None)
    assert out["fixed"] == ["s.test.js::dup gets suffix"]
    assert "let b = t" in (tmp_path / "s.js").read_text()


def test_global_describe_without_runner_gets_node_test_import(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text('{"name": "c", "scripts": {"test": "node --test"}}')
    (tmp_path / "test").mkdir()
    src = "'use strict';\nconst assert = require('node:assert');\ndescribe('x', () => {\n  it('y', () => { assert.ok(true); });\n});\n"
    assert _write(tmp_path, monkeypatch, "test/a.test.js", src, role="qa_tester")
    got = (tmp_path / "test" / "a.test.js").read_text()
    assert "require('node:test')" in got and "describe" in got.split("require('node:test')")[0]
    (tmp_path / "package.json").write_text('{"name": "c", "devDependencies": {"jest": "^29"}, "scripts": {"test": "jest"}}')
    assert _write(tmp_path, monkeypatch, "test/b.test.js", src, role="qa_tester")
    assert "node:test" not in (tmp_path / "test" / "b.test.js").read_text()


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_file_level_js_failure_shows_script_output(tmp_path, allow_all):
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "app.test.js").write_text(
        "const assert = require('node:assert');\ntry { assert.strictEqual(200, 201); }\n"
        "catch (e) { console.error('Test failed:', e.message); process.exit(1); }\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["error"] and "200 !== 201" in r["error"]


@pytest.mark.skipif(not shutil.which("go"), reason="go yok")
def test_go_passing_tests_protected_from_qa_rewrite(tmp_path, monkeypatch, allow_all):
    (tmp_path / "go.mod").write_text("module calc\n\ngo 1.22\n")
    (tmp_path / "calc.go").write_text("package calc\n\nfunc Add(a, b int) int { return a + b }\n\nfunc Sub(a, b int) int { return a + b }\n")
    orig = ('package calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != 3 {\n\t\tt.Fatal("add")\n\t}\n}\n\n'
            'func TestSub(t *testing.T) {\n\tif Sub(3, 1) != 2 {\n\t\tt.Fatal("sub")\n\t}\n}\n')
    (tmp_path / "calc_test.go").write_text(orig)
    test_runner.run_code_verification_tests(str(tmp_path))
    new = ('package calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != 4 {\n\t\tt.Fatal("broken")\n\t}\n}\n\n'
           'func TestSub(t *testing.T) {\n\tif Sub(3, 1) != 4 {\n\t\tt.Fatal("sub")\n\t}\n}\n')
    assert _write(tmp_path, monkeypatch, "calc_test.go", new, role="qa_tester")
    got = (tmp_path / "calc_test.go").read_text()
    assert "Add(1, 2) != 3" in got and "Sub(3, 1) != 4" in got


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_js_passing_tests_protected_from_qa_rewrite(tmp_path, monkeypatch, allow_all):
    (tmp_path / "package.json").write_text('{"name": "c", "scripts": {"test": "node --test"}}')
    (tmp_path / "c.js").write_text("module.exports = { add: (a, b) => a + b, sub: (a, b) => a + b };\n")
    (tmp_path / "test").mkdir()
    head = "const { test } = require('node:test');\nconst assert = require('node:assert');\nconst { add, sub } = require('../c');\n"
    (tmp_path / "test" / "c.test.js").write_text(head + "test('add', () => {\n  assert.strictEqual(add(1, 2), 3);\n});\n"
                                                        "test('sub', () => {\n  assert.strictEqual(sub(3, 1), 2);\n});\n")
    test_runner.run_code_verification_tests(str(tmp_path))
    new = head + "test('add', () => {\n  assert.strictEqual(add(1, 2), 99);\n});\ntest('sub', () => {\n  assert.strictEqual(sub(3, 1), 4);\n});\n"
    assert _write(tmp_path, monkeypatch, "test/c.test.js", new, role="qa_tester")
    got = (tmp_path / "test" / "c.test.js").read_text()
    assert "add(1, 2), 3)" in got and "sub(3, 1), 4)" in got


def test_go_module_name_used_as_folder_goes_to_root(tmp_path, monkeypatch):
    (tmp_path / "go.mod").write_text("module kv\n\ngo 1.22\n")
    (tmp_path / "store.go").write_text("package kv\n\nfunc A() int { return 1 }\n")
    assert _write(tmp_path, monkeypatch, "kv/store.go", "package kv\n\nfunc A() int { return 2 }\n")
    assert not (tmp_path / "kv").exists() and "return 2" in (tmp_path / "store.go").read_text()
    (tmp_path / "api").mkdir()
    assert _write(tmp_path, monkeypatch, "api/h.go", "package api\n")
    assert (tmp_path / "api" / "h.go").exists()


def test_hint_for_requests_to_port_zero():
    from error_hints import get_hints
    assert any("server.address().port" in h for h in get_hints("Error: connect ECONNREFUSED 127.0.0.1:80\n"))
    assert not get_hints("Error: connect ECONNREFUSED 127.0.0.1:8080\n")
    assert any("server.close()" in h for h in get_hints("Error: connect ECONNREFUSED 127.0.0.1:37917\n"))


@pytest.mark.skipif(not shutil.which("node"), reason="node yok")
def test_js_hanging_test_fails_by_name_and_others_still_run(tmp_path, allow_all):
    (tmp_path / "package.json").write_text('{"name": "h", "scripts": {"test": "node --test"}}')
    (tmp_path / "h.test.js").write_text(
        "const { test } = require('node:test');\nconst assert = require('node:assert/strict');\n"
        "test('hangs', async () => { await new Promise(() => {}); });\n"
        "test('ok', () => { assert.equal(1, 1); });\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert (r["passed"], r["failed"]) == (1, 1), r.get("error")
    assert "timed out" in r["error"] and "hangs" in r["error"]


def test_pytest_flask_plugin_disabled_unless_project_asks(tmp_path):
    assert test_runner._foreign_pytest_plugin_flags(tmp_path) == ["-p", "no:flask"]
    (tmp_path / "requirements.txt").write_text("flask\npytest-flask\n")
    assert test_runner._foreign_pytest_plugin_flags(tmp_path) == []
