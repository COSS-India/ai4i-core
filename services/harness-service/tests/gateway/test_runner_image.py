"""The Python tool runner's image (Dockerfile.runner): it copies every module
the runner imports and nothing else of harness, pins the versions harness pins,
and neither image's build context carries a local .env."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[2]
SERVICE_DIR = "services/harness-service/"


def _pins(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            pins[re.sub(r"\[.*\]", "", name).lower()] = version
    return pins


def _copied_sources() -> list[str]:
    """The service-relative sources of Dockerfile.runner's COPY instructions."""
    text = (SERVICE_ROOT / "Dockerfile.runner").read_text().replace("\\\n", " ")
    sources = []
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "COPY":
            for source in parts[1:-1]:
                assert source.startswith(SERVICE_DIR), source
                sources.append(source[len(SERVICE_DIR):])
    return sources


def _runner_modules() -> list[str]:
    """Service-relative files of the app modules a started runner has imported."""
    probe = (
        "import json, sys, app.python_runner.app as a; a.create_app(); "
        "print(json.dumps(sorted({m.__file__ for n, m in list(sys.modules.items()) "
        "if (n == 'app' or n.startswith('app.')) and getattr(m, '__file__', None)})))"
    )
    env = {"PATH": os.environ.get("PATH", ""), "ENVIRONMENT": "test", "PYTHON_RUNNER_TOKEN": "t" * 40}
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=SERVICE_ROOT, env=env, capture_output=True, text=True, timeout=120,
        check=True,
    )
    files = json.loads(result.stdout.strip().splitlines()[-1])
    return sorted(str(Path(f).resolve().relative_to(SERVICE_ROOT)) for f in files)


def test_the_runner_image_copies_every_module_the_runner_imports():
    sources = _copied_sources()
    missing = [
        f for f in _runner_modules()
        if not any(f == s or (s.endswith("/") and f.startswith(s)) for s in sources)
    ]
    assert missing == []


def test_the_runner_image_copies_no_other_harness_code():
    modules = set(_runner_modules())
    for source in _copied_sources():
        if source.endswith(".py") and source != "runner_main.py":
            assert source in modules, f"{source} is copied but the runner never imports it"


def test_the_runner_pins_the_versions_harness_pins():
    harness = _pins(SERVICE_ROOT / "requirements.txt")
    runner = _pins(SERVICE_ROOT / "requirements-runner.txt")
    assert {name: harness.get(name) for name in runner} == runner


def test_neither_build_context_carries_a_local_env_file():
    for name in ("Dockerfile.dockerignore", "Dockerfile.runner.dockerignore"):
        rules = [r.strip() for r in (SERVICE_ROOT / name).read_text().splitlines()]
        assert "**/.env" in rules and "**/.venv" in rules, name
        # A later "!" rule would bring them back.
        last_exclude = max(rules.index("**/.env"), rules.index("**/.venv"))
        assert not any(r.startswith("!") for r in rules[last_exclude:]), name
