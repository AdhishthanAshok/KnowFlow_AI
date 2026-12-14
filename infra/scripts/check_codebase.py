#!/usr/bin/env python3
"""Scan the entire codebase for import, missing-symbol, dependency, lint, and type errors."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import pathlib
import subprocess
import sys
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCAN_DIRS = ("apps", "tests", "evals")
IGNORE_DIRS = {
    ".venv",
    "__pycache__",
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "migrations",
}

# Map import top-level module names to PyPI package names in pyproject.toml / requirements.txt
IMPORT_TO_PACKAGE = {
    "argon2": "argon2-cffi",
    "botocore": "boto3",
    "docx": "python-docx",
    "dotenv": "python-dotenv",
    "jwt": "PyJWT",
    "multipart": "python-multipart",
    "pydantic_settings": "pydantic-settings",
    "pytest_asyncio": "pytest-asyncio",
    "starlette": "fastapi",
    "yaml": "PyYAML",
}


def iter_python_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for folder in SCAN_DIRS:
        base = ROOT / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            if any(part in IGNORE_DIRS for part in path.parts):
                continue
            files.append(path)
    return files


def check_missing_init_files(files: list[pathlib.Path]) -> list[str]:
    errors: list[str] = []
    dirs = {f.parent for f in files}
    for d in sorted(dirs):
        cur = d
        while cur != ROOT and cur.is_relative_to(ROOT):
            if not (cur / "__init__.py").exists():
                rel = cur.relative_to(ROOT).as_posix()
                errors.append(f"Missing __init__.py in package directory: {rel}")
            cur = cur.parent
    return sorted(set(errors))


def resolve_module_file(module_name: str) -> pathlib.Path | None:
    parts = module_name.split(".")
    candidate_py = ROOT.joinpath(*parts).with_suffix(".py")
    if candidate_py.is_file():
        return candidate_py
    candidate_init = ROOT.joinpath(*parts, "__init__.py")
    if candidate_init.is_file():
        return candidate_init
    return None


def get_defined_symbols(py_file: pathlib.Path, cache: dict[pathlib.Path, set[str]]) -> set[str]:
    if py_file in cache:
        return cache[py_file]
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            symbols.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                symbols.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                symbols.add(alias.asname or alias.name.split(".")[0])
    cache[py_file] = symbols
    return symbols


def _normalize_pkg(spec: str) -> str:
    for sep in ("[", ">=", "==", "<=", "!=", "~=", "<", ">"):
        spec = spec.split(sep)[0]
    return spec.strip().lower().replace("_", "-")


def load_pyproject_packages() -> set[str]:
    pyproject = ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = list(data.get("project", {}).get("dependencies", []))
    for group in data.get("project", {}).get("optional-dependencies", {}).values():
        deps.extend(group)
    return {_normalize_pkg(dep) for dep in deps if dep.strip()}


def load_requirements_packages() -> set[str] | None:
    req_file = ROOT / "requirements.txt"
    if not req_file.exists():
        return None
    pkgs: set[str] = set()
    for raw_line in req_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            pkgs.add(_normalize_pkg(line))
    return pkgs


def _collect_try_import_nodes(tree: ast.AST) -> set[int]:
    """Return node ids of Import/ImportFrom guarded by `except ImportError`."""
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        catches_import_error = any(
            isinstance(h.type, ast.Name) and h.type.id in {"ImportError", "ModuleNotFoundError"}
            for h in node.handlers
        )
        if not catches_import_error:
            continue
        for stmt in node.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    guarded.add(id(sub))
    return guarded


def check_imports_and_symbols(files: list[pathlib.Path]) -> tuple[list[str], set[str]]:
    errors: list[str] = []
    third_party: set[str] = set()
    symbol_cache: dict[pathlib.Path, set[str]] = {}
    stdlib = sys.stdlib_module_names

    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: SyntaxError: {exc.msg}")
            continue

        guarded = _collect_try_import_nodes(tree)
        for node in ast.walk(tree):
            is_optional = id(node) in guarded
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in SCAN_DIRS:
                        if resolve_module_file(alias.name) is None:
                            errors.append(f"{rel}:{node.lineno}: Cannot find module '{alias.name}'")
                    elif top not in stdlib and not is_optional:
                        third_party.add(top)
                        if importlib.util.find_spec(top) is None:
                            errors.append(
                                f"{rel}:{node.lineno}: Missing third-party module '{top}'"
                            )

            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                if top in SCAN_DIRS:
                    mod_file = resolve_module_file(node.module)
                    if mod_file is None:
                        errors.append(f"{rel}:{node.lineno}: Cannot find module '{node.module}'")
                        continue
                    defined = get_defined_symbols(mod_file, symbol_cache)
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        sub_file = resolve_module_file(f"{node.module}.{alias.name}")
                        if alias.name not in defined and sub_file is None:
                            errors.append(
                                f"{rel}:{node.lineno}: Could not import '{alias.name}' "
                                f"from '{node.module}'"
                            )
                elif top not in stdlib and not is_optional:
                    third_party.add(top)
                    if importlib.util.find_spec(top) is None:
                        errors.append(f"{rel}:{node.lineno}: Missing third-party module '{top}'")

    return errors, third_party


def check_requirements_sync(third_party: set[str]) -> list[str]:
    errors: list[str] = []
    pyproject_pkgs = load_pyproject_packages()
    req_pkgs = load_requirements_packages()

    if req_pkgs is None:
        errors.append("requirements.txt does not exist in project root")
        return errors

    missing_from_req = sorted(pyproject_pkgs - req_pkgs)
    for pkg in missing_from_req:
        errors.append(f"Package '{pkg}' in pyproject.toml is missing from requirements.txt")

    for mod in sorted(third_party):
        pkg_name = IMPORT_TO_PACKAGE.get(mod, mod).lower().replace("_", "-")
        if pkg_name not in pyproject_pkgs:
            errors.append(
                f"Third-party import '{mod}' (package '{pkg_name}') is missing from pyproject.toml"
            )
        if pkg_name not in req_pkgs:
            errors.append(
                f"Third-party import '{mod}' (package '{pkg_name}') "
                "is missing from requirements.txt"
            )
    return errors


def run_tool(cmd: list[str], label: str) -> int:
    print(f"\n=== Running {label} ===")
    proc = subprocess.run(cmd, cwd=ROOT)
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests", action="store_true", help="Also run pytest after static checks")
    args = parser.parse_args()

    files = iter_python_files()
    print(f"Scanning {len(files)} Python files in {', '.join(SCAN_DIRS)}...")

    init_errors = check_missing_init_files(files)
    import_errors, third_party = check_imports_and_symbols(files)
    req_errors = check_requirements_sync(third_party)

    all_errors = init_errors + import_errors + req_errors
    if all_errors:
        print("\n=== Static Import / Package Issues Found ===")
        for err in all_errors:
            print(f"  [ERROR] {err}")
    else:
        print(
            "  [OK] All package __init__.py, internal imports, symbols, "
            "and requirements.txt checks passed."
        )

    rc = 1 if all_errors else 0
    rc |= run_tool([sys.executable, "-m", "ruff", "check", "."], "ruff check .")
    rc |= run_tool([sys.executable, "-m", "mypy", "apps", "tests"], "mypy apps tests")
    if args.tests:
        rc |= run_tool([sys.executable, "-m", "pytest", "-q"], "pytest -q")

    if rc == 0:
        print("\nALL CHECKS PASSED (0 errors).")
    else:
        print("\nCHECKS FAILED. See errors above.")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
