"""infra/server/deploy.sh (plan item 0.4), run in a throwaway checkout with
fake docker and curl that record what they were asked to do."""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "infra" / "server" / "deploy.sh"
SERVICES = ["api", "web", "job-worker", "ingestion-scheduler", "platform-maintenance"]

FAKE_DOCKER = r"""#!/bin/bash
# Records every call; answers like the server's docker would.
echo "docker $* PROCINTEL_COMMIT=${PROCINTEL_COMMIT:-}" >> "$FAKE/calls"
if [ "$1" = compose ] && [ "$2" = exec ]; then
  shift 3  # compose exec -T
  service=$1; shift
  if [ "$service" = ingestion-scheduler ]; then
    [ -f "$FAKE/nightly" ] && { cat "$FAKE/nightly"; exit 0; }
    exit 1
  fi
  if [ "$service" = postgres ]; then
    args="$*"
    case "$args" in
      *"SELECT filename FROM schema_migrations"*) cat "$FAKE/applied"; exit 0 ;;
      *"SELECT service, commit FROM service_versions"*) cat "$FAKE/rows"; exit 0 ;;
      *" -1"*) cat >> "$FAKE/migration_input"; exit 0 ;;
    esac
  fi
  exit 0
fi
if [ "$1" = compose ] && [ "$2" = build ] && [ -f "$FAKE/build_fails" ]; then
  echo "npm ERR! build failed"; exit 1
fi
exit 0
"""

FAKE_CURL = r"""#!/bin/bash
url=${@: -1}
case "$url" in
  *:8000/*) commit=$(cat "$FAKE/api") ;;
  *:3000/*) commit=$(cat "$FAKE/web") ;;
esac
printf '{"status":"ok","commit":"%s"}' "$commit"
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture()
def checkout(tmp_path: Path):
    missing = [tool for tool in ("git", "flock") if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"not installed: {', '.join(missing)}")
    repo = tmp_path / "procintel"
    (repo / "infra" / "server").mkdir(parents=True)
    (repo / "infra" / "docker").mkdir(parents=True)
    (repo / "db" / "migrations").mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "infra" / "server" / "deploy.sh")
    (repo / "infra" / "docker" / ".env").write_text("POSTGRES_USER=owner\nPOSTGRES_DB=live\nPOSTGRES_PASSWORD=secret\n")
    (repo / "db" / "migrations" / "9_nine.sql").write_text("SELECT 9;\n")
    (repo / "db" / "migrations" / "10_ten.sql").write_text("CREATE TABLE ten (id int);\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "test")
    commit = _git(repo, "rev-parse", "--short=12", "HEAD")

    fake = tmp_path / "fake"
    fake.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        (fake / name).write_text(body)
        (fake / name).chmod(0o755)
    (fake / "calls").write_text("")
    (fake / "applied").write_text("9_nine.sql\n10_ten.sql\n")
    _all_run(fake, commit)
    return repo, fake, commit


def _all_run(fake: Path, commit: str, **other: str) -> None:
    versions = {service: other.get(service, commit) for service in SERVICES}
    (fake / "api").write_text(versions["api"])
    (fake / "web").write_text(versions["web"])
    (fake / "rows").write_text("".join(
        f"{service} {versions[service]}\n" for service in ("job-worker", "ingestion-scheduler", "platform-maintenance")))


def _deploy(repo: Path, fake: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ, "FAKE": str(fake), "DOCKER": str(fake / "docker"), "CURL": str(fake / "curl"),
        "DEPLOY_LOG_DIR": str(fake / "logs"), "DEPLOY_WAIT_SECONDS": "1", "DEPLOY_POLL_SECONDS": "0",
    }
    env.pop("PROCINTEL_COMMIT", None)
    return subprocess.run(["bash", str(repo / "infra" / "server" / "deploy.sh"), *args],
                          env=env, capture_output=True, text=True, timeout=60)


def _calls(fake: Path) -> list[str]:
    return (fake / "calls").read_text().splitlines()


def test_builds_and_recreates_every_service_from_the_checkouts_commit(checkout):
    repo, fake, commit = checkout
    result = _deploy(repo, fake)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(fake)
    builds = [call for call in calls if call.startswith("docker compose build")]
    assert builds == [f"docker compose build --progress plain {' '.join(SERVICES)} PROCINTEL_COMMIT={commit}"]
    assert any(call.startswith(f"docker compose up -d --no-deps {' '.join(SERVICES)}") for call in calls)
    for service in SERVICES:
        assert f"docker tag docker-{service}:latest docker-{service}:before-{commit} PROCINTEL_COMMIT=" in calls
    assert f"every service runs {commit}" in result.stdout
    assert f"docker-$s:before-{commit}" in result.stdout  # the rollback commands
    # The live database is the one in .env; the password is never shown.
    assert any("-U owner -d live" in call for call in calls)
    assert "secret" not in result.stdout + result.stderr + "\n".join(calls)


def test_a_checkout_with_local_changes_is_not_deployed(checkout):
    repo, fake, _ = checkout
    (repo / "db" / "migrations" / "9_nine.sql").write_text("SELECT 99;\n")
    result = _deploy(repo, fake)
    assert result.returncode == 1
    assert "local changes" in result.stdout
    assert not any("compose build" in call or "compose up" in call for call in _calls(fake))


def test_nothing_is_restarted_while_the_nightly_cycle_runs(checkout):
    repo, fake, _ = checkout
    (fake / "nightly").write_text("2026-12-31T00:30:02+00:00\n")
    result = _deploy(repo, fake)
    assert result.returncode == 1
    assert "nightly cycle is running (since 2026-12-31T00:30:02+00:00" in result.stdout
    assert not any("compose build" in call or "docker tag" in call for call in _calls(fake))


def test_pending_migrations_stop_the_deploy_unless_asked_to_apply_them(checkout):
    repo, fake, _ = checkout
    (fake / "applied").write_text("9_nine.sql\n")
    refused = _deploy(repo, fake)
    assert refused.returncode == 1
    assert "migrations not applied yet: 10_ten.sql" in refused.stdout
    assert not any("compose build" in call for call in _calls(fake))

    applied = _deploy(repo, fake, "--apply-migrations")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    statements = (fake / "migration_input").read_text()
    assert "SET lock_timeout = '30s';" in statements
    assert "CREATE TABLE ten (id int);" in statements
    assert "INSERT INTO schema_migrations(filename) VALUES ('10_ten.sql');" in statements
    assert "9_nine" not in statements
    assert any("compose build" in call for call in _calls(fake))


def test_a_service_left_on_other_code_fails_the_deploy_and_is_named(checkout):
    repo, fake, commit = checkout
    _all_run(fake, commit, **{"job-worker": "57e1462", "web": "unknown"})
    result = _deploy(repo, fake)
    assert result.returncode == 1
    assert f"not every service runs {commit}" in result.stdout
    assert "web=unknown" in result.stdout and "job-worker=57e1462" in result.stdout
    assert "api=" not in result.stdout.split("not every service")[1]


def test_a_failed_build_restarts_nothing(checkout):
    repo, fake, _ = checkout
    (fake / "build_fails").write_text("")
    result = _deploy(repo, fake)
    assert result.returncode == 1
    assert "build failed; nothing was restarted" in result.stdout
    assert "npm ERR! build failed" in result.stdout
    assert not any("compose up" in call for call in _calls(fake))


def test_check_only_confirms_and_changes_nothing(checkout):
    repo, fake, commit = checkout
    (repo / "db" / "migrations" / "9_nine.sql").write_text("SELECT 99;\n")  # a dirty checkout is fine here
    result = _deploy(repo, fake, "--check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"every service runs {commit}" in result.stdout
    assert not any("compose build" in call or "compose up" in call or "docker tag" in call
                   for call in _calls(fake))


def test_the_script_is_valid_bash():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    assert textwrap.dedent(SCRIPT.read_text()).startswith("#!/bin/bash")
