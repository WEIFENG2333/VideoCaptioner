"""Regression tests for declared package dependencies."""

import re
from pathlib import Path

import httpx

from videocaptioner.core.llm.request_logger import create_logging_http_client

try:
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]


def _declared_dependency_names() -> set[str]:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    names = set()
    for spec in deps:
        match = re.match(r"^\s*([A-Za-z0-9_.-]+)", spec)
        if match:
            names.add(match.group(1).lower())
    return names


def test_httpx_is_declared_direct_dependency() -> None:
    """request_logger.py imports httpx directly, so pyproject.toml must declare it."""
    assert "httpx" in _declared_dependency_names()


def test_create_logging_http_client_returns_httpx_client_with_hooks() -> None:
    client = create_logging_http_client()
    try:
        assert isinstance(client, httpx.Client)
        assert len(client.event_hooks["request"]) == 1
        assert len(client.event_hooks["response"]) == 1
    finally:
        client.close()
