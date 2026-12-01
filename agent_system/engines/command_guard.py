"""command_guard.py — model yazımı komut ve kodu çalıştırmadan önce tehlikeli kalıp denetimi.

Model hiçbir komutu doğrudan çalıştıramaz; ama harness testleri koşarken modelin yazdığı kod ve
package.json script'leri (npm test, pretest...) kullanıcının yetkisiyle çalışır. Bu modül kök/ev dizinini
silme, yetki yükseltme, uzaktan betik çalıştırma gibi kalıpları yakalar; eşleşme varsa test koşulmaz ve
hata modele "güvenlik reddi" olarak döner. Kapsamlı bir kum havuzu değildir (bkz. settings `sandbox_tests`).
"""
import re
from pathlib import Path
from typing import Optional

_HOME = r"(?:~|\$HOME|\$\{HOME\}|/home/\w+|/root)"
_SHELL_RULES = [
    (re.compile(rf"\brm\s+(?:-\w+\s+)*-\w*[rRf]\w*(?:\s+-\w+)*\s+(?:['\"]?(?:/\*?|{_HOME}/?\*?|\.\.(?:/\S*)?|\*)['\"]?)(?:\s|$|;|&|\|)"),
     "rm -r/-f on the root, home or parent directory"),
    (re.compile(r"(?:^|[;&|(`$]\s*|\s)(?:sudo|doas|pkexec)\s"), "privilege escalation (sudo/doas/pkexec)"),
    (re.compile(r"(?:^|[;&|]\s*)su\s+(?:-|root)\b"), "privilege escalation (su)"),
    (re.compile(r"\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b"), "piping a downloaded script into a shell"),
    (re.compile(r"\bmkfs(?:\.\w+)?\b|\bdd\s+[^\n]*\bof=/dev/|>\s*/dev/sd[a-z]"), "writing to a disk device"),
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"), "fork bomb"),
    (re.compile(r"\bchmod\s+(?:-\w+\s+)*-R\s+\d{3,4}\s+/(?:\s|$)|\bchown\s+(?:-\w+\s+)*-R\s+\S+\s+/(?:\s|$)"),
     "recursive permission change on /"),
    (re.compile(r"\b(?:shutdown|reboot|poweroff|halt)\b(?:\s|$)"), "shutting down the machine"),
]
_CODE_RULES = [
    (re.compile(r"rmtree\(\s*(?:['\"](?:/|~)['\"]|[^)\n]*(?:expanduser\(|Path\.home\(\)|os\.environ\[['\"]HOME))"),
     "shutil.rmtree on the root or home directory"),
    (re.compile(r"os\.RemoveAll\(\s*(?:\"/\"|[^)\n]*os\.UserHomeDir\(\))|RemoveAll\(\s*home\b"),
     "os.RemoveAll on the root or home directory"),
    (re.compile(r"\b(?:rmSync|rmdirSync|rm)\(\s*(?:['\"]/['\"]|[^)\n]*os\.homedir\(\))"),
     "fs.rm on the root or home directory"),
]
_STR_RE = re.compile(r"""(?:"([^"\n]{3,300})"|'([^'\n]{3,300})'|`([^`\n]{3,300})`)""")
_CODE_SUFFIXES = {".py", ".go", ".js", ".mjs", ".cjs", ".ts", ".sh"}


def dangerous_command(cmd: str) -> Optional[str]:
    """Komut tehlikeli bir kalıp içeriyorsa nedenini döner."""
    for rx, why in _SHELL_RULES:
        if rx.search(cmd or ""):
            return why
    return None


def scan_package_scripts(scripts: dict) -> list:
    """package.json script'leri: [(script adı, neden)]."""
    out = []
    for name, cmd in (scripts or {}).items():
        why = dangerous_command(str(cmd))
        if why:
            out.append((f"package.json scripts.{name}", why))
    return out


def scan_project(root) -> list:
    """Proje kaynak dosyalarında tehlikeli çağrılar: [(dosya:satır, neden)]. Kabuk komutu içeren
    string sabitleri (os.system/subprocess/exec ile çalıştırılabilecek) de denetlenir."""
    root = Path(root)
    hits = []
    for f in sorted(root.rglob("*")):
        if f.suffix not in _CODE_SUFFIXES or not f.is_file():
            continue
        rel = f.relative_to(root)
        if any(p.startswith(".") or p in ("node_modules", "venv", "__pycache__", "vendor") for p in rel.parts):
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            why = next((w for rx, w in _CODE_RULES if rx.search(ln)), None)
            if not why:
                texts = [a or b or c for a, b, c in _STR_RE.findall(ln)] if f.suffix != ".sh" else [ln]
                why = next((w for t in texts for w in [dangerous_command(t)] if w), None)
            if why:
                hits.append((f"{rel.as_posix()}:{i}", why))
        if len(hits) >= 5:
            break
    return hits


def refusal(hits: list) -> str:
    lines = "\n".join(f"- {where}: {why}" for where, why in hits)
    return ("SECURITY REFUSAL: the harness did not run the tests because the project contains dangerous "
            f"commands:\n{lines}\nRemove them. Tests and scripts must only touch files inside the project or a "
            "temporary directory (tmp_path / os.MkdirTemp / fs.mkdtemp); never delete the root or home directory, "
            "never use sudo, never pipe downloads into a shell.")
