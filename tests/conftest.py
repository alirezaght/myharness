import os

import pytest


@pytest.fixture(scope="session")
def plugin_host_storage(tmp_path_factory):
    return tmp_path_factory.mktemp("plugin-host-home").resolve()


@pytest.fixture
def plugin_host_home(monkeypatch, plugin_host_storage):
    """Keep host payloads and native sessions outside each disposable repository."""
    monkeypatch.setenv("HOME", str(plugin_host_storage))
    monkeypatch.delenv("CODEX_HOME", raising=False)


@pytest.fixture
def launched(tmp_path_factory):
    from al.tests.runtime_run_helpers import launched as isolated_launcher

    return isolated_launcher.__wrapped__(tmp_path_factory)


@pytest.fixture(scope="session", autouse=True)
def real_al_registry_guard():
    """Fail the session when a test writes run state into the real AL registry (#37)."""
    from al.tests.registry_guard import session_guard

    yield from session_guard()


@pytest.fixture(scope="session")
def global_alctl_shadow(tmp_path_factory):
    """PATH directories that hold the global `alctl`, mirrored without it (#37).

    The global launcher writes run pins into the real registry; a test reaches AL only
    through a launcher it bootstraps itself and puts on PATH."""
    from tests.al_launcher import path_without_global_alctl

    return path_without_global_alctl(tmp_path_factory.mktemp("path-without-alctl"))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, global_alctl_shadow):
    with pytest.MonkeyPatch.context() as fixture_patch:
        home = tmp_path / "home"
        fixture_patch.setenv("HARNESS_HOME", str(home))
        fixture_patch.delenv("HARNESS_DB", raising=False)
        # AL commands run in process unless a test opts into the resident AL service.
        fixture_patch.setenv("AL_SERVICE", "0")
        # No test may reach the global AL install or its registry (#37).
        fixture_patch.setenv(
            "AL_DISTRIBUTION_STATE", str(tmp_path / "al-distribution" / "registry")
        )
        # The release runner sets AL_RUNTIME_DIR for its own workers; a pinned run started by a
        # test refuses an alternate runtime directory, so it never inherits the runner's.
        fixture_patch.delenv("AL_RUNTIME_DIR", raising=False)
        fixture_patch.setenv("HARNESS_ALCTL", str(tmp_path / "no-global-alctl" / "alctl"))
        # A plugin session's wrapper variables (#177) never leak into tests that do not set them.
        for name in ("HARNESS_PLUGIN", "HARNESS_AL_PACKAGE", "HARNESS_AL_ROLES"):
            fixture_patch.delenv(name, raising=False)
        fixture_patch.setenv("PATH", global_alctl_shadow(os.environ.get("PATH", "")))
        from tests.native_provider_fixture import isolated_provider_environment

        env = isolated_provider_environment(dict(os.environ), tmp_path)
        fixture_patch.setenv("PATH", env["PATH"])
        yield home


@pytest.fixture(autouse=True)
def al_code_facts(tmp_path):
    """The knowledge graph's import edges are AL's code facts (#34): answer them from this
    checkout's AL analyser instead of an installed launcher. A test of the degraded graph
    replaces `harness.knowledge.al_facts.resolve` itself."""
    with pytest.MonkeyPatch.context() as fixture_patch:
        from tests.al_facts_support import source_facts

        fixture_patch.setattr(
            "harness.knowledge.al_facts.resolve",
            lambda repository, **_: source_facts(repository, tmp_path / "al-analysis-index"),
        )
        yield


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "state" / "state.db"


@pytest.fixture
def conn(db_path):
    from harness.db import connect

    connection = connect(db_path)
    yield connection
    connection.close()


@pytest.fixture
def controller(conn):
    from harness.controller import HarnessController

    return HarnessController(conn)


@pytest.fixture
def sample_repo(tmp_path):
    from tests.sample_repo import make_sample_repo

    return make_sample_repo(tmp_path / "sample")


@pytest.fixture
def expected_migration_names():
    """Independent canonical chain for #61 and its #62 summaries extension."""
    from harness.db import MIGRATIONS_DIR

    names = [
        "0001_tasks.sql",
        "0002_workspace.sql",
        "0003_interview.sql",
        "0004_design.sql",
        "0005_decision_changes.sql",
        "0006_spec_versions.sql",
        "0007_test_plan.sql",
        "0008_approvals.sql",
        "0009_diagram_versions.sql",
        "0010_comments.sql",
        "0011_executions.sql",
        "0012_delivery.sql",
        "0013_browser_validation.sql",
        "0014_execution_epochs.sql",
        "0015_knowledge.sql",
        "0016_knowledge_index.sql",
        "0017_workspace_proposals.sql",
        "0018_authoring.sql",
        "0019_investigation_sources.sql",
        "0020_planning_sessions.sql",
        "0021_reliability_observations.sql",
        "0022_reliability_timeline.sql",
        "0023_runtime_policy.sql",
        "0024_dependency_launch_fencing.sql",
        "0025_incident_catalog.sql",
        "0026_knowledge_semantic.sql",
    ]
    if (MIGRATIONS_DIR / "0027_knowledge_summaries.sql").is_file():
        names.append("0027_knowledge_summaries.sql")
    return names
