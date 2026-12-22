"""The gate shows what Harness itself concluded beside the grade, and records counted runs in a
history table that holds codes, scores and ratios only (#379)."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import gate  # noqa: E402

# What a real run keeps beside its scores, and the history must never repeat: the request's text
# and the absolute paths of the machine it ran on.
REQUEST = "Archive documents in bulk for the ACME tenant"
PRIVATE = "/home/dev/secret-project"

COLUMNS = [
    "Date",
    "Version",
    "Task",
    "Role",
    "Outcome",
    "Gate",
    "Direct scores",
    "Harness scores",
    "Tokens",
    "Time",
    "Harness status",
    "Review",
    "Rounds",
    "Notes",
    "Run",
]
LEAN = {"acceptance": True, "cause": 7, "delivered_suite": True, "slop": 1.0357}
BLOATED = {"acceptance": True, "cause": 7, "delivered_suite": True, "slop": 1.6429}
REGRESSION = {"acceptance": True, "wire": 5, "lock_scope": 0}


def receipt(status="approved", review="APPROVE", rounds=1, notes=()):
    """A Harness result as the harness arm keeps it, with the text and paths a real one carries."""
    return dict(
        task="t20261215-105656-c797f7",
        status=status,
        review=review,
        rounds=rounds,
        files=["app/web.py"],
        tests=dict(command=f"{PRIVATE}/.venv/bin/python -m pytest -q", exit=0, passed=True),
        root_cause=f"CAUSE: {REQUEST}",
        open_findings=[dict(kind="cause", text=f"{REQUEST} is not handled in {PRIVATE}/app.py")],
        notes=[
            dict(
                code=code,
                kind="advisory",
                detail=f"{REQUEST} ({PRIVATE}/app/web.py:15)",
                remedy="x",
            )
            for code in notes
        ],
    )


def write_run(
    out,
    task,
    direct,
    harness,
    *,
    receipts=None,
    tokens=1.0,
    seconds=1.0,
    date="2026-12-15",
    version="0.5.14",
    contaminated=None,
    **task_keys,
):
    """A finished run folder as `gate.py run` leaves it, then reported."""
    for arm, score, used, took in (
        ("direct", direct, 1000, 10.0),
        ("harness", harness, 1000 * tokens, 10.0 * seconds),
    ):
        (out / arm).mkdir(parents=True, exist_ok=True)
        record = dict(arm=arm, workspace=f"{PRIVATE}/gate-arm-{arm}", tokens=used, seconds=took)
        record["quality"] = dict(score=score)
        if arm == "harness" and receipts is not None:
            record["harness_results"] = receipts
        if arm == "harness" and contaminated:
            record["contaminated"] = contaminated
        (out / arm / "arm.json").write_text(json.dumps(record))
    setup = dict(
        task=dict(task_keys, name=task, python=f"{PRIVATE}/.venv/bin/python"),
        spec=REQUEST,
        direct=[f"{PRIVATE}/bin/claude", "-p"],
        harness=[f"{PRIVATE}/bin/claude", "-p", "--plugin-dir", f"{PRIVATE}/plugin"],
        plugin=f"{PRIVATE}/plugins/myharness",
    )
    setup |= {k: v for k, v in (("date", date), ("version", version)) if v}
    (out / "setup.json").write_text(json.dumps(setup))
    return gate.report(out)


def cells(line):
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]


def table(history):
    """The history's rows, each as {column: cell}; the header must be the documented one."""
    head, rule, *rows = [
        cells(line) for line in history.read_text("utf-8").splitlines() if line[:1] == "|"
    ]
    assert head == COLUMNS and set(rule) == {"---"}
    return [dict(zip(COLUMNS, row, strict=True)) for row in rows]


def row(*values):
    return dict(zip(COLUMNS, values, strict=True))


@pytest.fixture
def history(tmp_path, monkeypatch):
    path = tmp_path / "HISTORY.md"
    monkeypatch.setattr(gate, "HISTORY", path)
    return path


def record(*runs, tasks, more=()):
    return gate.main(["summary", *map(str, runs), "--tasks", tasks, "--record", *more])


def test_the_report_and_the_summary_row_show_what_harness_itself_concluded(tmp_path):
    out = tmp_path / "run"
    kept = receipt(
        "needs_attention",
        "REQUEST_CHANGES",
        2,
        notes=["rounds_exhausted", "review_unverified", "review_unverified"],
    )
    v = write_run(out, "stale-cache", LEAN, BLOATED, receipts=[kept])
    own = dict(
        status="needs_attention",
        verdict="REQUEST_CHANGES",
        rounds=2,
        notes=["review_unverified", "rounds_exhausted"],  # each code once
    )
    # the grade and Harness's own conclusion, side by side
    assert (v["outcome"], v["harness_result"]) == ("worse", own)
    reported = (out / "gate.json").read_text()
    assert json.loads(reported)["harness_result"] == own
    summary_row = gate.summary([out], ["stale-cache"])["tasks"]["stale-cache"]
    assert (summary_row["outcome"], summary_row["harness_result"]) == ("worse", own)
    # codes and counts only: nothing of the request, of a finding or of the machine's paths
    assert REQUEST not in reported and PRIVATE not in reported

    # an approval beside a better grade reads the same way
    won = tmp_path / "won"
    v = write_run(won, "stale-cache", BLOATED, LEAN, receipts=[receipt()])
    approved = dict(status="approved", verdict="APPROVE", rounds=1, notes=[])
    assert (v["outcome"], v["harness_result"]) == ("better", approved)
    # several runs of a task: each run's own result, in the order of the runs
    both = gate.summary([out, won], ["stale-cache"], aggregate=True)["tasks"]["stale-cache"]
    assert both["harness_results"] == [own, approved]


def test_a_stopped_arm_names_its_stop_and_the_last_task_it_ran_counts(tmp_path):
    stopped = dict(
        task="t20261215-110000-aaaaaa",
        status="stopped",
        round=1,
        stop=dict(
            code="writer_failed", kind="safety", detail=f"{PRIVATE}/writer-1.log", remedy="x"
        ),
        notes=[dict(code="no_test_command", kind="advisory", detail=REQUEST, remedy="x")],
    )
    v = write_run(tmp_path / "run", "stale-cache", LEAN, None, receipts=[receipt(), stopped])
    assert v["harness_result"] == dict(
        status="stopped", verdict=None, rounds=1, notes=["no_test_command", "writer_failed"]
    )
    assert REQUEST not in json.dumps(v) and PRIVATE not in json.dumps(v)


@pytest.mark.parametrize("receipts", [None, []])
def test_an_arm_that_kept_no_harness_result_gets_nulls_not_an_error(tmp_path, receipts):
    out = tmp_path / "run"
    v = write_run(out, "stale-cache", BLOATED, LEAN, receipts=receipts)
    nothing = dict(status=None, verdict=None, rounds=None, notes=None)
    assert (v["outcome"], v["gate"], v["harness_result"]) == ("better", "PASS", nothing)
    assert json.loads((out / "gate.json").read_text())["harness_result"] == nothing
    result = gate.summary([out], ["stale-cache"])
    assert result["gate"] == "PASS" and result["tasks"]["stale-cache"]["harness_result"] == nothing


def test_a_receipt_that_names_only_a_status_keeps_it_and_leaves_the_rest_empty(tmp_path):
    v = write_run(tmp_path / "run", "t", BLOATED, LEAN, receipts=[{"status": "approved"}])
    assert v["harness_result"] == dict(status="approved", verdict=None, rounds=None, notes=[])


def test_a_report_written_before_reports_carried_the_result_is_read_from_the_kept_arm(tmp_path):
    out = tmp_path / "run"
    v = write_run(
        out, "stale-cache", BLOATED, LEAN, receipts=[receipt(notes=["review_unverified"])]
    )
    own = dict(status="approved", verdict="APPROVE", rounds=1, notes=["review_unverified"])
    older = {k: value for k, value in v.items() if k != "harness_result"}
    (out / "gate.json").write_text(json.dumps(older))  # as an older kept run's report is
    assert gate.summary([out], ["stale-cache"])["tasks"]["stale-cache"]["harness_result"] == own
    # a report that carries it needs no arm record
    (out / "gate.json").write_text(json.dumps(v))
    (out / "harness/arm.json").unlink()
    assert gate.summary([out], ["stale-cache"])["tasks"]["stale-cache"]["harness_result"] == own
    # neither: nulls, and the run still counts
    (out / "gate.json").write_text(json.dumps(older))
    summary_row = gate.summary([out], ["stale-cache"])["tasks"]["stale-cache"]
    assert summary_row["outcome"] == "better"
    assert summary_row["harness_result"] == dict(status=None, verdict=None, rounds=None, notes=None)


def release(runs):
    """One release run: a counted run per task, and the runs that must never be recorded."""
    runs.mkdir()
    write_run(
        runs / "v9-stale-cache",
        "stale-cache",
        BLOATED,
        LEAN,
        receipts=[receipt(notes=["review_unverified"])],
        tokens=0.7,
        seconds=1.43,
    )
    # a regression task is decided by acceptance alone, whatever else its grader scores
    write_run(
        runs / "v9-inventory",
        "inventory",
        dict(REGRESSION, slop=1.3),
        dict(REGRESSION, slop=1.9),
        role="regression",
        receipts=[receipt()],
        tokens=0.65,
        seconds=0.9,
    )
    attribution = {"acceptance": True, "no_follow_up": 3, "consistency": 5, "slop": 1.0769}
    write_run(
        runs / "v9-attribution",
        "attribution",
        attribution,
        dict(attribution, slop=1.011),
        decides=["no_follow_up"],
        receipts=[receipt("needs_attention", "REQUEST_CHANGES", 2, ["rounds_exhausted"])],
        tokens=1.05,
        seconds=1.59,
    )
    # an older arm that kept no Harness result still has a row
    risk = {"acceptance": True, "risk": 4, "slop": 1.7249}
    write_run(runs / "v9-reuse-layer", "reuse-layer", risk, dict(risk, risk=3), tokens=2.5)
    counted = [runs / f"v9-{t}" for t in ("stale-cache", "inventory", "attribution", "reuse-layer")]

    hit = dict(file="s.jsonl", line=1, needle=".claude/projects", call=f"cat {PRIVATE}/x.jsonl")
    write_run(runs / "v9-double-process", "double-process", BLOATED, LEAN, contaminated=[hit])
    pilot = runs / "pilot-double-process"
    (pilot / "direct").mkdir(parents=True)
    (pilot / "direct/arm.json").write_text(json.dumps(dict(tokens=1000, seconds=10.0)))
    (pilot / "setup.json").write_text(
        json.dumps(dict(task=dict(name="double-process"), pilot=True, date="2026-12-15"))
    )
    gate.report(pilot)
    legacy = runs / "legacy-feature"
    diagnostic = dict(write_run(legacy, "feature", BLOATED, LEAN), gate="DIAGNOSTIC (would PASS)")
    (legacy / "gate.json").write_text(json.dumps(diagnostic))
    incomplete = runs / "incomplete"  # the gate was stopped before its harness arm ended
    (incomplete / "direct").mkdir(parents=True)
    (incomplete / "direct/arm.json").write_text(json.dumps(dict(tokens=1000, seconds=10.0)))
    gate.report(incomplete)
    unreported = runs / "unreported"
    unreported.mkdir()
    return counted, [runs / "v9-double-process", pilot, legacy, incomplete, unreported]


EVERY = "attribution,double-process,inventory,reuse-layer,stale-cache"
RELEASE_ROWS = [
    row(
        "2026-12-15",
        "0.5.14",
        "attribution",
        "compare",
        "equal",
        "FAIL",
        "acceptance pass, no_follow_up 3, slop 1.0769",
        "acceptance pass, no_follow_up 3, slop 1.011",
        "1.05×",
        "1.59×",
        "needs_attention",
        "REQUEST_CHANGES",
        "2",
        "rounds_exhausted",
        "v9-attribution",
    ),
    row(
        "2026-12-15",
        "0.5.14",
        "inventory",
        "regression",
        "equal",
        "PASS",
        "acceptance pass",
        "acceptance pass",
        "0.65×",
        "0.90×",
        "approved",
        "APPROVE",
        "1",
        "-",
        "v9-inventory",
    ),
    row(
        "2026-12-15",
        "0.5.14",
        "reuse-layer",
        "compare",
        "worse",
        "FAIL",
        "acceptance pass, risk 4, slop 1.7249",
        "acceptance pass, risk 3, slop 1.7249",
        "2.50×",
        "1.00×",
        "-",
        "-",
        "-",
        "-",
        "v9-reuse-layer",
    ),
    row(
        "2026-12-15",
        "0.5.14",
        "stale-cache",
        "compare",
        "better",
        "PASS",
        "acceptance pass, cause 7, slop 1.6429",
        "acceptance pass, cause 7, slop 1.0357",
        "0.70×",
        "1.43×",
        "approved",
        "APPROVE",
        "1",
        "review_unverified",
        "v9-stale-cache",
    ),
]


def test_record_writes_one_row_per_counted_run_and_never_an_uncounted_one(tmp_path, history):
    counted, uncounted = release(tmp_path / "runs")
    record(*uncounted, tasks=EVERY)
    assert not history.exists(), "nothing counted, nothing written"
    # a failing summary is recorded like a passing one: the history keeps every counted run
    assert record(*counted, *uncounted, tasks=EVERY) == 1
    assert table(history) == RELEASE_ROWS
    # how to read it comes before the table: single runs, and results apart from cost and timing
    head = " ".join(history.read_text("utf-8").split("\n|", 1)[0].split())
    assert "One run per arm is the owner's decision, so a row is one result" in head
    assert "Functional results are in separate columns from cost and timing" in head


def test_recording_a_run_again_replaces_its_row_and_rows_stay_sorted(tmp_path, history):
    counted, uncounted = release(tmp_path / "runs")
    record(*counted, *uncounted, tasks=EVERY)
    first = history.read_text("utf-8")
    assert record(*counted, *uncounted, tasks=EVERY) == 1
    assert history.read_text("utf-8") == first, "the same runs twice add nothing"
    # recorded one at a time, in another order, the table is the same
    history.unlink()
    for run in reversed(counted):
        record(run, tasks=EVERY)
    assert history.read_text("utf-8") == first

    # a run reported again (here: graded again) keeps one row, with its new result
    write_run(
        tmp_path / "runs/v9-reuse-layer",
        "reuse-layer",
        {"acceptance": True, "risk": 4, "slop": 1.7249},
        {"acceptance": True, "risk": 4, "slop": 1.3545},
        receipts=[receipt(rounds=2)],
        tokens=0.44,
        seconds=1.05,
    )
    record(tmp_path / "runs/v9-reuse-layer", tasks=EVERY)
    rows = table(history)
    assert [r["Task"] for r in rows] == ["attribution", "inventory", "reuse-layer", "stale-cache"]
    assert rows[2] == row(
        "2026-12-15",
        "0.5.14",
        "reuse-layer",
        "compare",
        "better",
        "PASS",
        "acceptance pass, risk 4, slop 1.7249",
        "acceptance pass, risk 4, slop 1.3545",
        "0.44×",
        "1.05×",
        "approved",
        "APPROVE",
        "2",
        "-",
        "v9-reuse-layer",
    )

    # an earlier release recorded later goes first: by date, then task
    earlier = tmp_path / "earlier"
    for task in ("stale-cache", "attribution"):
        write_run(earlier / f"v8-{task}", task, BLOATED, LEAN, date="2026-12-09", version="0.3.0")
    assert record(earlier / "v8-stale-cache", earlier / "v8-attribution", tasks=EVERY) == 1
    assert [(r["Date"], r["Version"], r["Task"]) for r in table(history)] == [
        ("2026-12-09", "0.3.0", "attribution"),
        ("2026-12-09", "0.3.0", "stale-cache"),
        ("2026-12-15", "0.5.14", "attribution"),
        ("2026-12-15", "0.5.14", "inventory"),
        ("2026-12-15", "0.5.14", "reuse-layer"),
        ("2026-12-15", "0.5.14", "stale-cache"),
    ]


def test_text_and_another_table_after_the_history_table_stay_as_they_are(tmp_path, history):
    """The pilots of new tasks sit under the table in their own table (#404); recording must not
    read them as rows of its own or move them."""
    counted, uncounted = release(tmp_path / "runs")
    record(*counted, *uncounted, tasks=EVERY)
    pilots = (
        "\n## Pilots\n\n| Date | Task | Scores |\n| --- | --- | --- |\n"
        "| 2026-12-22 | some-task | acceptance pass |\n\nA note after the pilots.\n"
    )
    history.write_text(history.read_text("utf-8") + pilots, "utf-8")
    above = history.read_text("utf-8").split("\n## Pilots")[0]
    assert record(*counted, tasks=EVERY) == 1, "recording again still works"
    text = history.read_text("utf-8")
    assert text.split("\n## Pilots")[0] == above, "the same run again changes nothing"
    assert text.endswith(pilots), "what follows the table is untouched"
    earlier = tmp_path / "earlier"
    write_run(
        earlier / "v8-stale-cache", "stale-cache", BLOATED, LEAN, date="2026-12-09", version="0.3.0"
    )
    assert record(earlier / "v8-stale-cache", tasks=EVERY) == 1
    text = history.read_text("utf-8")
    assert "0.3.0" in text.split("\n## Pilots")[0], "a new run joins the table"
    assert text.endswith(pilots)


def test_a_run_is_its_date_version_task_and_folder_name(tmp_path, history):
    # a folder name used again (another day, another version) or another folder for the same task
    # is another run: its row is added, and no earlier row is lost
    runs = (
        ("first/v9-stale-cache", "2026-12-15", "0.5.14"),
        ("next-day/v9-stale-cache", "2026-12-16", "0.5.14"),
        ("next-version/v9-stale-cache", "2026-12-15", "0.5.15"),
        ("first/v9b-stale-cache", "2026-12-15", "0.5.14"),
    )
    for folder, date, version in runs:
        write_run(tmp_path / folder, "stale-cache", BLOATED, LEAN, date=date, version=version)
        assert record(tmp_path / folder, tasks="stale-cache") == 0
    assert [(r["Date"], r["Version"], r["Task"], r["Run"]) for r in table(history)] == [
        ("2026-12-15", "0.5.14", "stale-cache", "v9-stale-cache"),
        ("2026-12-15", "0.5.14", "stale-cache", "v9b-stale-cache"),
        ("2026-12-15", "0.5.15", "stale-cache", "v9-stale-cache"),
        ("2026-12-16", "0.5.14", "stale-cache", "v9-stale-cache"),
    ]


def test_the_history_holds_no_absolute_path_and_nothing_of_the_request(
    tmp_path, history, monkeypatch
):
    counted, uncounted = release(tmp_path / "runs")
    assert all(run.is_absolute() for run in counted)
    record(*counted, *uncounted, tasks=EVERY)
    text = history.read_text("utf-8")
    assert table(history) == RELEASE_ROWS
    # only the folder's name is written, whatever path named the run
    assert str(tmp_path) not in text and str(tmp_path.resolve()) not in text
    assert str(Path.home()) not in text and PRIVATE not in text and REQUEST not in text
    assert not re.search(r"(?<![\w.~-])/[\w.~-]", text), "no absolute path anywhere in the file"
    for recorded in table(history):
        assert not any("/" in cell or "\\" in cell for cell in recorded.values()), recorded
    # the same runs named by relative paths are the same rows
    monkeypatch.chdir(tmp_path)
    record(*(run.relative_to(tmp_path) for run in counted), tasks=EVERY)
    assert history.read_text("utf-8") == text
    monkeypatch.chdir(counted[0])
    record(".", tasks=EVERY)
    assert history.read_text("utf-8") == text


def test_a_run_made_before_the_gate_kept_its_date_and_version_needs_them_given(tmp_path, history):
    older = tmp_path / "v0.3.0-stale-cache"
    write_run(older, "stale-cache", BLOATED, LEAN, receipts=[receipt()], date=None, version=None)
    current = tmp_path / "v9-inventory"
    write_run(current, "inventory", REGRESSION, REGRESSION, role="regression")
    tasks = "inventory,stale-cache"
    # nothing is guessed, and nothing is written until every row can be: the run and what it
    # lacks are named
    lacks_both = r"'v0\.3\.0-stale-cache'.*give --date YYYY-MM-DD and --plugin-version X\.Y\.Z$"
    with pytest.raises(SystemExit, match=lacks_both):
        record(current, older, tasks=tasks)
    with pytest.raises(SystemExit, match=r"'v0\.3\.0-stale-cache'.*give --plugin-version X\.Y\.Z$"):
        record(current, older, tasks=tasks, more=["--date", "2026-12-09"])
    assert not history.exists()
    given = ["--date", "2026-12-09", "--plugin-version", "0.3.0"]
    assert record(current, older, tasks=tasks, more=given) == 0
    # what is given stands in only for a run that names none: a run's own record wins
    assert [(r["Date"], r["Version"], r["Run"]) for r in table(history)] == [
        ("2026-12-09", "0.3.0", "v0.3.0-stale-cache"),
        ("2026-12-15", "0.5.14", "v9-inventory"),
    ]
    with pytest.raises(SystemExit):  # a date that would not sort is refused by the parser
        record(older, tasks=tasks, more=["--date", "9 December", "--plugin-version", "0.3.0"])


def test_the_text_around_the_table_is_kept_and_a_damaged_row_is_named_not_dropped(
    tmp_path, history
):
    counted, _ = release(tmp_path / "runs")
    record(*counted[:2], tasks=EVERY)
    note, footnote = "Run 9 was made on the release branch.", "Raw results: ask the owner."
    text = history.read_text("utf-8").replace("\n| Date", f"\n{note}\n\n| Date", 1)
    history.write_text(text + f"\n{footnote}\n", "utf-8")
    record(*counted[2:], tasks=EVERY)
    assert table(history) == RELEASE_ROWS
    kept = history.read_text("utf-8")
    assert kept.index(note) < kept.index("| Date") < kept.index("| 2026") < kept.index(footnote)

    # a folder name with a `|` stays one cell, now and when the table is read back
    odd = tmp_path / "runs/v9|odd"
    write_run(odd, "odd", BLOATED, LEAN)
    record(odd, tasks=EVERY)
    record(odd, tasks=EVERY)
    assert [r["Run"] for r in table(history) if r["Task"] == "odd"] == ["v9\\|odd"]

    # a row someone cut short is reported, and the file is left as it was
    damaged = history.read_text("utf-8").replace(" | v9-inventory |", " |", 1)
    history.write_text(damaged, "utf-8")
    with pytest.raises(SystemExit, match="is not a row of the table"):
        record(counted[0], tasks=EVERY)
    assert history.read_text("utf-8") == damaged


def test_the_plugin_version_is_the_one_in_the_manifest_the_host_loads(tmp_path):
    assert gate.plugin_version(tmp_path) is None, "no manifest: no version, never an error"
    manifest = tmp_path / ".claude-plugin/plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps(dict(name="p", version="1.2.3")))
    assert gate.plugin_version(tmp_path) == "1.2.3"
    manifest.write_text("{not json")
    assert gate.plugin_version(tmp_path) is None
