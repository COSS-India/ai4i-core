import pytest

from app.tools.python_exec import run_python


@pytest.mark.asyncio
async def test_prints_result():
    out = await run_python("print(sum([1, 2, 3]))")
    assert "exit_code=0" in out
    assert "6" in out


@pytest.mark.asyncio
async def test_error_is_returned_not_raised():
    out = await run_python("1/0")
    assert "ZeroDivisionError" in out


@pytest.mark.asyncio
async def test_timeout(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "python_tool_timeout_seconds", 1)
    out = await run_python("while True: pass")
    assert "exit_code=0" not in out
