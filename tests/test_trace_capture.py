import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"LANGSMITH_API_KEY": ""}, "LANGSMITH_API_KEY is required"),
        ({"DATABASE_URL": "postgresql+psycopg://local@postgres/shramii"}, "database ending in _test"),
        ({"LLM_PROVIDER": "offline"}, "configured cloud model"),
    ],
)
def test_trace_capture_refuses_unsafe_or_incomplete_configuration(tmp_path, overrides, message):
    env = {
        **os.environ,
        "LANGSMITH_API_KEY": "fixture-token",
        "DATABASE_URL": "postgresql+psycopg://local@postgres/shramii_traces_test",
        "LLM_PROVIDER": "gemini",
        **overrides,
    }
    output = tmp_path / "traces.json"
    result = subprocess.run(
        [sys.executable, "-m", "scripts.capture_langsmith_traces", "--output", str(output)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert message in result.stderr
    assert not output.exists()
