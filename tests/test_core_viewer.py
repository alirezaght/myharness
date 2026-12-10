"""`harness view`: the run's live view as a local page for a browser pane. What the page is
served, who may ask, and that the address `harness view` prints answers with the run's step list."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from harness.core import cli, viewer, widget
from harness.core.progress import Progress

ROOT = Path(__file__).resolve().parents[1]
TASK = "t20261208-110821-1761c2"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path


def start_run(root):
    folder = root / "repo/.git/myharness/tasks" / TASK
    folder.mkdir(parents=True)
    run = Progress(folder)
    cli.announce(TASK, folder)
    run.stage("writer, round 1", writer=True)
    return run


def get(url, host=None):
    request = Request(url, headers={"Host": host} if host else {})  # noqa: S310 - 127.0.0.1
    try:
        with urlopen(request, timeout=5) as answer:  # noqa: S310
            return answer.status, answer.read()
    except HTTPError as error:
        return error.code, error.read()


def test_the_page_is_the_widget_and_its_refresh_is_the_widgets_step_list(state):
    start_run(state)
    status, kind, page = viewer.respond("/tok/?task=" + TASK, "127.0.0.1:9", "tok", 9)
    assert (status, kind) == (200, "text/html; charset=utf-8")
    assert b'fetch("view?"' in page  # opened as a page it asks this server, not a host bridge
    status, kind, body = viewer.respond(f"/tok/view?task={TASK}&since=0", "localhost:9", "tok", 9)
    assert (status, kind) == (200, "application/json")
    shot = json.loads(body)
    assert shot["lines"][0] == widget.snapshot(TASK, 0)["lines"][0]
    assert (shot["task"], shot["waiting"]) == (TASK, False)
    assert shot["lines"][-1].startswith("  → writer, round 1 · ")
    # no task: the run in progress
    latest = json.loads(viewer.respond("/tok/view?since=0", "127.0.0.1:9", "tok", 9)[2])
    assert latest["task"] == TASK


def test_only_the_printed_address_asked_by_a_local_name_is_answered(state):
    start_run(state)
    ok = "127.0.0.1:9"
    assert viewer.respond("/other/view", ok, "tok", 9)[0] == 404  # not the random path
    assert viewer.respond("/view", ok, "tok", 9)[0] == 404
    assert viewer.respond("/tok/../../etc/passwd", ok, "tok", 9)[0] == 404
    assert viewer.respond("/tok/worker.log", ok, "tok", 9)[0] == 404  # no files, only the view
    # a page elsewhere whose name resolves to this machine (DNS rebinding) is refused
    for host in ("evil.example:9", "127.0.0.1:10", "", "127.0.0.1"):
        assert viewer.respond("/tok/view", host, "tok", 9)[0] == 403, host
    # a task id that is not one reads nothing
    bad = json.loads(viewer.respond("/tok/view?task=../../x", ok, "tok", 9)[2])
    assert bad["waiting"] is True and "not a task id" in bad["error"]


def test_harness_view_prints_an_address_that_shows_the_run_and_is_reused(state, capsys):
    start_run(state)
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    command = [sys.executable, "-m", "harness.core", "view", TASK]
    first = subprocess.run(command, capture_output=True, text=True, env=env, timeout=30)
    assert first.returncode == 0, first.stderr
    url = first.stdout.strip().removeprefix("live view: ")
    note = json.loads((state / "state/myharness/live/viewer.json").read_text())
    try:
        assert url.startswith("http://127.0.0.1:") and url.endswith("/?task=" + TASK)
        status, page = get(url)
        assert status == 200 and b"<title>Harness progress</title>" in page
        base = url.split("?")[0]
        status, body = get(f"{base}view?task={TASK}&since=0")
        assert status == 200 and json.loads(body)["task"] == TASK
        port = base.split(":")[2].split("/")[0]
        assert get(f"http://127.0.0.1:{port}/view")[0] == 404
        assert get(f"{base}view", host="evil.example")[0] == 403
        # a second `harness view` starts no second server
        again = subprocess.run(command[:-1], capture_output=True, text=True, env=env, timeout=30)
        assert again.stdout.strip() == "live view: " + base
        assert json.loads((state / "state/myharness/live/viewer.json").read_text()) == note
    finally:
        os.kill(note["pid"], signal.SIGTERM)

    wrong = subprocess.run([*command[:-1], "nope"], capture_output=True, text=True, env=env)
    assert wrong.returncode == 2 and "not a task id" in wrong.stderr


def test_the_server_ends_when_nobody_asks_and_takes_its_note_with_it(state):
    lines = []

    class Out:
        def write(self, text):
            lines.append(text)

        def flush(self):
            pass

    assert viewer.serve(out=Out(), idle=0.2) == 0
    assert "".join(lines).startswith("http://127.0.0.1:")
    assert not (state / "state/myharness/live/viewer.json").exists()
    assert viewer.running() is None
