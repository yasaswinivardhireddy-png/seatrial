import subprocess

import pytest

pytest_plugins = "pytester"


@pytest.fixture(autouse=True)
def quiet_environment(monkeypatch):
    """Keeps the CI machine's own settings out of the tests."""
    for name in ("SEATRIAL_BUCKET", "SEATRIAL_SHA", "SEATRIAL_RUN", "SEATRIAL_STATE_VERSION", "SEATRIAL_SUITE"):
        monkeypatch.delenv(name, raising=False)
    for name in ("GITHUB_SHA", "GITHUB_REF_NAME", "GITHUB_HEAD_REF", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def git():
    def run(root, *args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", "-C", str(root), *identity, *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    return run
