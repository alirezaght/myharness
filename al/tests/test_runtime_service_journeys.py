"""Resident AL service journeys moved out of the fast tier (#36).

Both drive a real service end to end and wait on real file events (the fallback case is bounded
by macOS FSEvents behaviour, #167): they run in the slow tier (release and nightly) with the
same module fixtures and helpers as test_runtime_service.py."""

import os
from pathlib import Path

from al.installer.validator_origin import capture_canonical, verify_snapshot
from al.tests.test_runtime_service import (  # noqa: F401 - fixtures are used by name
    SPEC, Setup, _assert_protected_facts, _service_tree, _settle_private_edit, git,
    restored_service, setup,
)

def test_protected_facts_falls_back_when_native_cache_cannot_prove_currentness(tmp_path):
    value = Setup(tmp_path / "fallback-service")
    marker = value.base / "fallback.jsonl"
    suppressed = value.base / "suppressed-cookies.jsonl"
    faulted = value.base / "faulted-watchers.jsonl"
    try:
        variant = value.variant()
        watcher = variant / "installer/runtime_service_watch.py"
        anchor = "    deep, shallow, skip = request['deep'], request['shallow'], set(request['skip'])\n"
        original = watcher.read_text()
        assert original.count(anchor) == 1
        # FAULT INJECTION: only worktree cookie acknowledgments are unavailable.
        # Pin monitoring has an empty skip set and retains the genuine native backend.
        control = f'''
    if skip:
        fd = os.open({str(faulted)!r}, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, b'worktree-watcher-faulted\\n')
        finally:
            os.close(fd)
        global emit
        real_emit = emit
        def unavailable_cookie(kind, path=''):
            if kind == 'E' and os.path.basename(path).startswith('al-service-cookie.'):
                fd = os.open({str(suppressed)!r}, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(fd, b'cookie-ack-withheld\\n')
                finally:
                    os.close(fd)
                return
            real_emit(kind, path)
        emit = unavailable_cookie
'''
        _settle_private_edit(watcher, original.replace(anchor, anchor + control))
        cache = variant / "codex/skills/al/scripts/al_service_cache.py"
        original = cache.read_text()
        anchor = "            return tree if tree is not None else original(root)\n"
        assert original.count(anchor) == 1
        observed = f'''            if tree is None:
                fd = os.open({str(marker)!r}, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(fd, b'actual-direct-snapshot-fallback\\n')
                finally:
                    os.close(fd)
            return tree if tree is not None else original(root)
'''
        _settle_private_edit(cache, original.replace(anchor, observed))
        value.bootstrap(variant)
        code, out, err = value.run("fallback", "start", "--spec", SPEC)
        assert code == 0, (out[-4000:], err[-4000:])
        code, out, err = value.run("fallback", "show", "--json")
        assert code == 0, (out[-4000:], err[-4000:])
        value.wait_ready()
        app = value.repo / "app.py"
        app.write_text("import fallback_dependency\n")
        assert _service_tree(value) is None
        before_markers = len(marker.read_bytes().splitlines()) if marker.exists() else 0
        edited = _assert_protected_facts(value, "fallback")
        assert edited["files"]["app.py"] == git(value.repo, "hash-object", "app.py")
        assert any(edge["target"] == "module:fallback_dependency" for edge in edited["edges"])
        first_markers = marker.read_bytes().splitlines()
        assert len(first_markers) > before_markers
        assert all(row == b"actual-direct-snapshot-fallback" for row in first_markers)
        app.unlink()
        assert _service_tree(value) is None
        deleted = _assert_protected_facts(value, "fallback")
        assert "app.py" not in deleted["files"] and not deleted["edges"]
        assert len(marker.read_bytes().splitlines()) > len(first_markers)
        # The served worktree watcher ran the faulted code (it starts lazily, so wait, bounded).
        assert all(row == b"worktree-watcher-faulted"
                   for row in value.wait(lambda: faulted.exists() and faulted.read_bytes().splitlines()))
        # The service itself attempted a cookie proof and could not obtain one. Whether the ack was
        # withheld by the fault or never delivered natively (macOS FSEvents can drop cookie events;
        # test_runtime_service_performance owns that availability obligation), the outcome must be
        # this same fallback. The background helper retries every few seconds, so this is bounded.
        missed = "watcher missed a cookie for " + os.path.realpath(value.repo)
        assert value.wait(lambda: any(
            missed in log.read_text(errors="replace")
            for log in (value.home / "installer/al-services").glob("*/log")))
        # The facts above came from authenticated served commands of a verified snapshot, not a direct oracle call.
        assert verify_snapshot(value.snapshot, value.boot["validator_binding"])
    finally:
        value.stop_services()
        assert capture_canonical(value.source)["origin"]["closure"] == value.source_files


def test_runs_pinned_to_different_runtimes_are_isolated(setup, restored_service, request):
    # A new AL release: the launcher changes and a new run gets a new pin.
    variant = setup.variant()
    changed = variant / "codex/skills/al/reference/performance.md"
    original = changed.read_bytes()
    request.addfinalizer(lambda: changed.write_bytes(original))
    with changed.open("a") as handle:
        handle.write("\n<!-- release 2 -->\n")
    # The first read after a write moves the access time (relatime), and the installer's
    # source capture refuses metadata that moves between its own observations. Settle the
    # access time past the new modification time before bootstrapping, as an edit made
    # some time before a release would be.
    info = changed.stat()
    os.utime(changed, ns=(info.st_mtime_ns + 10**9, info.st_mtime_ns))
    changed.read_bytes()
    assert changed.stat().st_atime_ns == info.st_mtime_ns + 10**9
    setup.bootstrap(variant)
    worktree = setup.base / "second"
    git(setup.repo, "worktree", "add", "-q", str(worktree), "-b", "second")
    code, out, err = setup.run("s2", "start", "--spec", SPEC, repo=worktree)
    assert code == 0, (out[-2000:], err[-2000:])
    first_pin, second_pin = setup.pin_of("s1"), setup.pin_of("s2")
    assert first_pin != second_pin
    for session, repo in (("s1", setup.repo), ("s2", worktree)):
        setup.run(session, "show", "--json", repo=repo)
    # Services are per launcher too: the first release's service for run 1 may still be
    # alive beside the current launcher's. Use only the current launcher's services, the
    # one that serves run 2 (whose pin only the current release produced).
    def current():
        status = setup.control("status")
        launchers = {row["launcher_identity"] for row in status if row["pin_identity"] == second_pin["pin_identity"]}
        rows = {row["pin_identity"]: row for row in status if row["launcher_identity"] in launchers}
        return rows if ({first_pin["pin_identity"], second_pin["pin_identity"]} <= set(rows)
                        and all(row["pin_ready"] for row in rows.values())) else None

    rows = setup.wait(current)
    assert len({row["launcher_identity"] for row in rows.values()}) == 1
    assert rows[first_pin["pin_identity"]]["pid"] != rows[second_pin["pin_identity"]]["pid"]
    for session, repo, pin in (("s1", setup.repo, first_pin), ("s2", worktree, second_pin)):
        before = setup.served(pin["pin_identity"])
        assert setup.run(session, "show", "--json", repo=repo) == setup.run(
            session, "show", "--json", repo=repo, service=False)
        assert setup.served(pin["pin_identity"]) == before + 1
    # Misroute run 2 to run 1's service: it refuses before running, and the launcher's
    # in-process path gives the same result (and restores the route).
    routes = sorted((setup.services / "routes").iterdir(), key=lambda p: p.stat().st_mtime)
    second_service = rows[second_pin["pin_identity"]]["directory"]
    first_service = rows[first_pin["pin_identity"]]["directory"]
    misrouted = [p for p in routes if p.read_text() == Path(second_service).name]
    assert misrouted
    for path in misrouted:
        path.write_text(Path(first_service).name)
    expected = setup.run("s2", "show", "--json", repo=worktree, service=False)
    assert setup.run("s2", "show", "--json", repo=worktree) == expected
    assert "pinned runtime differs" in (Path(first_service) / "log").read_text()
    assert all(p.read_text() == Path(second_service).name for p in misrouted)
