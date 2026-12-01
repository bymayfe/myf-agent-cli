"""test_runner çevrimdışı yedek: pip ağa ulaşamazsa harness paketleri proje venv'ine .pth ile bağlanır."""
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import test_runner as tr


def _venv(tmp_path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / ".venv")], check=True)
    return str(tmp_path / ".venv" / "bin" / "python")


def test_network_failure_links_harness_site(tmp_path):
    py = _venv(tmp_path)
    assert subprocess.run([py, "-c", "import pytest"], capture_output=True).returncode != 0
    assert not tr._offline_importable(py, tmp_path, "ERROR: invalid requirement", ["pytest"])  # ağ hatası değil
    err = "ReadTimeoutError(\"HTTPSConnectionPool(host='pypi.org', port=443): Read timed out.\")"
    assert tr._offline_importable(py, tmp_path, err, ["pytest>=7"])
    assert subprocess.run([py, "-c", "import pytest"], capture_output=True).returncode == 0
    assert not tr._offline_importable(py, tmp_path, err, ["surely-not-a-real-pkg-xyz"])


def test_import_name_mapping():
    assert tr._import_name("PyYAML==6.0") == "yaml"
    assert tr._import_name("python-dotenv") == "dotenv"
    assert tr._import_name("Flask>=2") == "flask"
