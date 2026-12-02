"""CODEOWNERS 的名單要完整（D190（九））：決定「綠」怎麼算的檔，新增了沒列進去就紅。"""
import fnmatch
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def owned(path: str, patterns: list[str]) -> bool:
    for p in patterns:
        if p.endswith("/") and path.startswith(p.lstrip("/")):
            return True
        if p.startswith("/") and fnmatch.fnmatch(path, p[1:]):
            return True
        if not p.startswith("/") and fnmatch.fnmatch(path.rsplit("/", 1)[-1], p):
            return True
    return False


def test_every_check_and_its_baseline_needs_william():
    patterns = [ln.split()[0] for ln in (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith("#")]
    tools = [p.relative_to(ROOT).as_posix() for g in ("check_*.py", "review*.py", "claude_review.py", "*_allow.json",
                                                      "copies.json", "coverage-baseline.json")
             for p in (ROOT / "tools").glob(g)]
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    guards = sorted(set(re.findall(r"`(tests/test_\w+\.py)", agents)))
    missing = [f for f in tools + guards + [".github/workflows/審查.yml", "pyproject.toml", "tests/conftest.py",
                                                     ".gitattributes", "modules/甲/.gitattributes"]
               if not owned(f, patterns)]
    assert not missing, f"這些檔決定「綠」怎麼算，要加進 .github/CODEOWNERS：{missing}"
    assert not owned("tests/test_scan.py", patterns)  # 一般測試不用等 William
