"""Dile özel kısa kurallar: rol şablonlarındaki Python varsayımlarını (pytest, tests/, requirements.txt)
Go / Node / TypeScript projelerinde geçersiz kılar. Üç mod da (pipeline, subagent, sohbet) kullanır."""
from __future__ import annotations

from pathlib import Path

_TEXT_KEYS = [
    ("typescript", ("typescript", ".tsx", " ts ", "next.js", "nextjs", "deno")),
    ("javascript", ("javascript", "node.js", "nodejs", "node ile", "express", "commonjs", "npm ", ".js ")),
    ("go", ("golang", " go ", "go ile", "go.mod", "go test")),
    ("python", ("python", "pytest", "flask", "django", "fastapi")),
]


def detect_language(text: str) -> str:
    """Metinden dil tahmini; eşleşme yoksa 'python'."""
    low = f" {(text or '').lower()} "
    hits = {lang: min((low.find(k) for k in keys if k in low), default=-1) for lang, keys in _TEXT_KEYS}
    found = {k: v for k, v in hits.items() if v >= 0}
    if not found:
        return "python"
    return min(found, key=found.get)   # metinde ilk geçen dil


_STACK_RULES: dict[str, str] = {
    "go": (
        "This is a Go project. Never write Python files, requirements.txt, conftest.py or a tests/ folder.\n"
        "- go.mod and the .go files sit directly in the project root: no subdirectory named after the module, "
        "only one go.mod (module name from the request, e.g. `module hesap` + `go 1.22`). Never write go.sum.\n"
        "- Code in .go files; one package per directory; `package main` only for the executable.\n"
        "- Tests are *_test.go files in the SAME directory and SAME package as the code they test "
        "(e.g. hesap_test.go next to hesap.go), using only the `testing` package: table-driven, t.Errorf/t.Fatalf.\n"
        "- Standard library only unless the request names a module. Import every package you use; "
        "remove every import you do not use (unused imports do not compile).\n"
        "- File header line: `// FILE: path` (e.g. `// FILE: hesap_test.go`). Tests run with `go test ./...`."
    ),
    "javascript": (
        "This is a Node.js project. Never write Python files, requirements.txt or conftest.py.\n"
        "- package.json at the root with \"scripts\": {\"test\": \"node --test\"}; no dependencies unless the request names them.\n"
        "- CommonJS (require / module.exports) unless the request says ESM.\n"
        "- Tests in test/*.test.js: `const { test, describe } = require('node:test')` + `node:assert/strict`; every check "
        "inside a test(...) call (no hand-written runner, no process.exit, no Jest/Mocha globals). "
        "Close every server/timer a test opens so the run ends.\n"
        "- File header line: `// FILE: path` (e.g. `// FILE: test/app.test.js`). Tests run with `npm test`."
    ),
    "typescript": (
        "This is a TypeScript/Node project. Never write Python files, requirements.txt or conftest.py.\n"
        "- Keep the test runner already declared in package.json; for a plain library use \"test\": \"node --test\" "
        "with tests in test/*.test.ts (Node runs .ts by stripping types: no enums/namespaces, import with the .ts extension).\n"
        "- File header line: `// FILE: path`."
    ),
}


def project_language(output_dir: str, text: str = "") -> str:
    """Önce diskteki işaretler (go.mod/.go, package.json), yoksa metinden tahmin."""
    root = Path(output_dir) if output_dir else None
    if root and root.is_dir():
        if (root / "go.mod").exists() or any(root.glob("*.go")):
            return "go"
        if (root / "tsconfig.json").exists():
            return "typescript"
        if (root / "package.json").exists():
            return "javascript"
        if any(root.glob("*.py")) or (root / "requirements.txt").exists():
            return "python"
    return detect_language(text)


def stack_rules(language: str) -> str:
    """Python dışı diller için rol şablonlarını geçersiz kılan kısa dil kuralları ('' = Python)."""
    return _STACK_RULES.get(language, "")
