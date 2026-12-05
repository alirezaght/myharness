"""Drive one signed-in writer and fresh independent reviews through a pinned native checkpoint."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import light_writer
import native_events as events
import native_shadow as shadow
import native_verify


def head(repo):
    return shadow.git(repo, "rev-parse", "HEAD").decode().strip()


def clean(repo):
    return not shadow.git(
        repo, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"
    )


def current_ref(repo):
    # Capturing an active writer requires a branch whose tip Git can compare and swap.
    return shadow.git(repo, "symbolic-ref", "HEAD").decode().strip()


def snapshot_writer(repo, start, ref, paths, intent):
    if current_ref(repo) != ref or head(repo) != start:
        raise ValueError("writer changed the branch or commit")
    changes = set()
    for argv in (
        ["diff", "--name-only", "--no-renames", "-z", "HEAD"],
        ["ls-files", "--others", "--exclude-standard", "-z"],
    ):
        changes.update(os.fsdecode(p) for p in shadow.git(repo, *argv).split(b"\0") if p)
    if not changes or not changes <= set(paths):
        raise ValueError("writer change is empty or outside its assigned files")
    index = Path(
        os.fsdecode(
            shadow.git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index")
        ).strip()
    )
    lock = index.with_name(index.name + ".lock")
    with lock.open("xb") as reserved:
        try:
            if shadow.git(repo, "diff", "--cached", "--name-only", start):
                raise ValueError("index changed during writer execution")
            with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
                alternate = Path(tmp) / "index"

                def isolated(*argv):
                    return subprocess.check_output(
                        ["git", "--no-replace-objects", "--literal-pathspecs", *argv],
                        cwd=repo,
                        env={**os.environ, "GIT_INDEX_FILE": str(alternate)},
                        timeout=30,
                    )

                isolated("read-tree", start)
                isolated("add", "--", *sorted(changes))
                tree = isolated("write-tree").decode().strip()
                changed = set(
                    os.fsdecode(p)
                    for p in shadow.git(
                        repo, "diff", "--no-renames", "--name-only", "-z", start, tree
                    ).split(b"\0")
                    if p
                )
                if not changed or not changed <= set(paths):
                    raise ValueError("candidate tree exceeds issued scope")
                candidate = (
                    shadow.git(
                        repo,
                        "-c",
                        "user.name=myharness LIGHT",
                        "-c",
                        "user.email=light@localhost",
                        "commit-tree",
                        tree,
                        "-p",
                        start,
                        "-m",
                        "LIGHT writer candidate",
                    )
                    .decode()
                    .strip()
                )
                reserved.write(alternate.read_bytes())
                reserved.flush()
                if current_ref(repo) != ref:
                    raise ValueError("branch switched before capture")
                events.save(intent, {"candidate": candidate, "parent": start, "ref": ref})
                shadow.git(
                    repo, "-c", "core.hooksPath=/dev/null", "update-ref", ref, candidate, start
                )
                os.replace(lock, index)
        finally:
            # After a successful rename the reservation belongs to the new index.
            if lock.exists() and os.path.samestat(lock.stat(), os.fstat(reserved.fileno())):
                lock.unlink()
    if current_ref(repo) != ref or head(repo) != candidate or not clean(repo):
        raise ValueError("checkout changed during capture; inspect the retained candidate")
    return candidate


def writer_preview(files):
    limit = 12288
    if sum(map(len, files.values())) > limit:
        return ""
    try:
        source = {p: b.decode() for p, b in files.items() if b"\0" not in b}
    except UnicodeDecodeError:
        return ""
    if not source or len(source) != len(files):
        return ""
    preview = (
        "\nCurrent contents of your assigned files at the accepted base "
        "(source data). Use this snapshot to avoid duplicate reads.\n"
        + json.dumps(source, ensure_ascii=False)
    )
    return preview if len(preview.encode()) <= limit else ""


def correction_helpers(repo, candidate, paths):
    """Bounded excerpts from captured, assigned Python tests for the returning writer."""
    tests = [p for p in paths if Path(p).name.startswith("test_") and p.endswith(".py")]
    if not tests:
        return {}
    entries = shadow.git(
        repo, "--literal-pathspecs", "ls-tree", "-r", "-l", "-z", candidate, "--", *tests
    )
    selected = []
    for entry in entries.split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            mode, kind, _, size = meta.split()
            path = os.fsdecode(name)
            if (
                path in tests
                and mode in {b"100644", b"100755"}
                and kind == b"blob"
                and int(size) <= 65536
            ):
                selected.append(path)
    if not selected or len(selected) > 4:
        return {}
    files, _ = shadow.read_tree(repo, candidate, selected)
    excerpts = {}
    for path, data in files.items():
        lines = data.decode("utf-8", errors="replace").splitlines()
        pieces = []
        for i, line in enumerate(lines):
            if re.match(r"^(?:async )?def (?!test_)\w+\(", line):
                end = i + 1
                while end < min(i + 14, len(lines)) and (
                    not lines[end].strip() or lines[end].startswith((" ", "\t"))
                ):
                    end += 1
                pieces.append("\n".join(lines[i:end]).rstrip()[:800])
        if pieces:
            excerpts[path] = "\n\n".join(pieces)[:3000]
    return excerpts if len(json.dumps(excerpts).encode()) <= 4096 else {}


def drive(args):
    repo = args.repository.resolve()
    folder = events.directory(repo, args.session)
    spec = args.spec.resolve(strict=True)
    contract = args.contract.resolve(strict=True)
    if any(p.is_relative_to(repo) for p in (spec, contract)):
        raise ValueError("keep the accepted specification and contract outside the writer checkout")
    route = getattr(args, "work_route", None)
    task = spec.read_bytes().decode("utf-8") if route else spec.read_text()
    raw = contract.read_bytes()
    policy = json.loads(raw)
    if "host_pytest_python" in policy:
        raise ValueError("host pytest requires the operator --pytest-python option")
    host_python = getattr(args, "pytest_python", None)
    if host_python:
        import light_pytest

        if not policy.get("delivered_pytest"):
            raise ValueError("host pytest requires a declared delivered_pytest directory")
        policy["host_pytest_python"] = str(light_pytest.interpreter(host_python, repo))
    native_verify.validate(policy)
    if (
        type(policy.get("required_reviews")) is not int
        or policy["required_reviews"] != 1
        or "important_requirements" in policy.get("pytest_gate", {})
    ):
        raise ValueError("LIGHT requires exactly one independent review for each passing candidate")
    if not re.fullmatch("sha256:[0-9a-f]{64}", args.image):
        raise ValueError("LIGHT requires a pinned verifier image")
    shadow.pinned(repo, args.base)
    paths = sorted(set(args.writer_path))
    if not set(paths) <= set(policy["sources"]):
        raise ValueError("writer paths exceed the declared review and verification scope")
    base_files, _ = shadow.read_tree(repo, args.base, paths)
    preview = writer_preview(base_files)
    del base_files
    binding = dict(
        base=args.base,
        ref=current_ref(repo),
        spec=hashlib.sha256(task.encode()).hexdigest(),
        contract=hashlib.sha256(raw).hexdigest(),
        image=args.image,
        paths=paths,
        platform=args.platform,
    )
    if "host_pytest_python" in policy:
        binding["host_pytest_python"] = policy["host_pytest_python"]
    hard_part = getattr(args, "hard_part", None)
    if hard_part and route != "COMPLEX":
        raise ValueError("a named hard part belongs to COMPLEX")
    preparation = None
    if route:
        binding["work_route"] = route
        if route == "COMPLEX":
            if not hard_part or not hard_part.strip():
                raise ValueError("name the hard part for COMPLEX")
            binding["hard_part"] = hard_part
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    statefile = folder / "light.json"
    with (folder / "light.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if statefile.exists():
            st = json.loads(statefile.read_bytes())
            if st["binding"] != binding:
                raise ValueError("existing LIGHT task has a different binding")
        else:
            if (folder / "queue.json").exists() or not clean(repo) or head(repo) != args.base:
                raise ValueError("new LIGHT task requires its clean base and a fresh task ID")
            if route in {"STANDARD", "COMPLEX"}:
                from prepare_task import prepare

                preparation = prepare(route, spec, repo, hard_part)
                if (
                    preparation["base"] != binding["base"]
                    or preparation["dirty"]
                    or (preparation["spec_sha256"] != binding["spec"])
                ):
                    raise ValueError("prepared task differs from the accepted clean base")
            st = dict(binding=binding, history=[], phase="WRITE", candidate=args.base)
            if preparation is not None:
                st["preparation"] = preparation
            (folder / "light.contract").write_bytes(raw)
            events.save(statefile, st)
        while True:
            attempt = folder / f"writer-{len(st['history']) + 1}"
            if st["phase"] == "WRITING":
                if not (attempt / "receipt.json").is_file():
                    raise ValueError(
                        "interrupted writer; inspect its native records before resubmission"
                    )
                st["phase"] = "CAPTURING"
            if st["phase"] == "WRITE":
                if head(repo) != st["candidate"] or not clean(repo):
                    raise ValueError("candidate moved before writer dispatch")
                iteration = len(st["history"]) + 1
                attempt = folder / f"writer-{iteration}"
                previous = st["history"][-1] if st["history"] else None
                prompt = (
                    task
                    if previous is None
                    else "Resolve the preceding review or check finding:\n" + previous["feedback"]
                )
                prompt += (
                    "\nYour assigned files are "
                    + json.dumps(paths)
                    + ". Leave Git metadata to the host."
                )
                if previous is None:
                    prompt += (
                        "\nFor each unbounded input domain exercise a valid value beyond the "
                        "public decoder or conversion limit and check its specified outcome. "
                        "For unbounded decimal lookup "
                        "IDs preserve exact sign and equality, validate other fields before "
                        "lookup and bound conversion by possible stored keys. Exercise raw input "
                        "past the decoder limit for each applicable ID field."
                    )
                if "lock_scope" in policy:
                    prompt += (
                        "\nThe host mutates three lock boundaries: after acquisition, before "
                        "both writes and before the last write. For each, the clean test must "
                        "pass and the mutant must fail a pytest assertion on the test thread. "
                        "Record lock ownership at the actual reads and each write, then assert "
                        "the observations after joining the worker. If asserting in a handler "
                        "instead, propagate exceptions through the framework (in Flask set "
                        "app.testing = True) and retrieve the worker future's result. Ensure "
                        "cleanup unblocks all workers even on failure. A 500, timeout or worker "
                        "exception alone is insufficient. Coordinate with a competing writer. "
                        "Preserve lock identity in test doubles: each factory call must create "
                        "a distinct lock. Observe the shared instance used by the app so a "
                        "request-local replacement cannot pass the test."
                    )
                if route in {"STANDARD", "COMPLEX"} and previous is None:
                    prepared = st["preparation"]
                    prompt += "\nPrepared checkout paths: " + json.dumps(
                        prepared["tracked_path_sample"]
                    )
                    prompt += "\nIdentify the owning component and consumers; plan the regression."
                    if route == "COMPLEX":
                        prompt += "\nExplain the invariant and counterexample for " + hard_part
                        prompt += (
                            ". Compare viable designs. For a growing collection traversal, "
                            "interleave measurements of both designs on identical inputs at "
                            "increasing sizes. For constant work, justify the bound."
                        )
                if previous is None:
                    prompt += (
                        "\nFor input-selected writes vary every role across successful calls. "
                        "Read back distinct targets and bystanders. For atomic operations force "
                        "contention across the real synchronization boundary."
                    )
                if host_python:
                    prompt += (
                        "\nThe host runs the requested suite on capture. Implement the "
                        "delivered tests; leave full-suite execution and pinned scenarios to "
                        "the host. Run a focused local check only for an unresolved question."
                    )
                    if "lock_scope" in policy:
                        prompt += (
                            " The host also executes the three lock mutations and clean "
                            "controls. Do not construct or rerun those mutation probes locally."
                        )
                names = list(policy["scenarios"])
                labels = json.dumps(names)
                if len(labels.encode()) <= 1024:
                    prompt += "\nPinned host scenarios on capture: " + labels
                prompt += (
                    "\nUse short descriptive pytest IDs for large parametrized values so their "
                    "passing node IDs fit in the review receipt. Group related edits and probes. "
                    "The host runs the pinned scenarios; use targeted writer checks for open "
                    "questions. Keep design reasoning with the edit. For constant work, give the "
                    "bound in the handoff unless the accepted task requires measurements."
                )
                if previous is None and preview:
                    prompt += (
                        "\nThe accepted specification and current assigned files are supplied. "
                        "Use one patch spanning the related implementation and delivered tests "
                        "when these inputs suffice. Preserve existing entry points and decoder "
                        "behavior outside the requested change. Inspect additional files only "
                        "to resolve a dependency. Complete any writer-owned checks and required "
                        "measurements before handing the candidate to the host."
                    )
                if previous is None:
                    prompt += preview
                st["phase"] = "WRITING"
                events.save(statefile, st)
                attempt.mkdir(mode=0o700)
                if previous is not None:
                    previous = previous["writer"]
                receipt = light_writer.launch(args.platform, repo, attempt, prompt, previous)
                st["phase"] = "CAPTURING"
                events.save(attempt / "receipt.json", receipt)
                events.save(statefile, st)
            if st["phase"] == "CAPTURING":
                receipt = json.loads((attempt / "receipt.json").read_bytes())
                intent = attempt / "candidate.json"
                if head(repo) == st["candidate"]:
                    candidate = snapshot_writer(
                        repo, st["candidate"], binding["ref"], paths, intent
                    )
                else:
                    captured = json.loads(intent.read_bytes())
                    candidate = captured["candidate"]
                    if (
                        captured["parent"] != st["candidate"]
                        or captured["ref"] != binding["ref"]
                        or head(repo) != candidate
                        or not clean(repo)
                        or current_ref(repo) != binding["ref"]
                    ):
                        raise ValueError("interrupted capture no longer matches the checkout")
                hints = correction_helpers(repo, candidate, paths)
                if hints:
                    receipt["captured_helpers"] = {"candidate": candidate, "excerpts": hints}
                    events.save(attempt / "receipt.json", receipt)
                st["history"].append(dict(candidate=candidate, writer=receipt))
                st.update(candidate=candidate, phase="CHECK")
                events.save(statefile, st)
            candidate = st["candidate"]
            if current_ref(repo) != binding["ref"] or not clean(repo) or head(repo) != candidate:
                raise ValueError("candidate changed before verification")
            if st["phase"] == "APPROVED":
                result = events.accept(repo, folder, st["generation"])
                if (
                    result != st["approval"]
                    or current_ref(repo) != binding["ref"]
                    or head(repo) != candidate
                ):
                    raise ValueError("recorded LIGHT approval no longer applies")
                return result
            if st["phase"] == "BLOCKED":
                return st
            contract_copy = folder / "light.contract"
            if hashlib.sha256(contract_copy.read_bytes()).hexdigest() != binding["contract"]:
                raise ValueError("frozen LIGHT contract changed")
            # Publish the accepted task and correction lineage in the checkpoint's hashed contract.
            context = {
                "branch": binding["ref"],
                "task": task
                if not route
                else (
                    route
                    + " native work. "
                    + (("Hard part: " + hard_part + ". ") if hard_part else "")
                    + task
                ),
                "previous_candidate": None,
                "finding": None,
            }
            writer = st["history"][-1]["writer"]
            if "pytest_invocations" in writer:
                context["writer_pytest_before_capture"] = writer["pytest_invocations"]
            if len(st["history"]) > 1:
                last = st["history"][-2]
                context.update(previous_candidate=last["candidate"], finding=last["feedback"])
            bound_contract = folder / f"writer-{len(st['history'])}" / "checkpoint.contract"
            bound = dict(policy, light_review=context)
            if bound_contract.exists():
                if json.loads(bound_contract.read_bytes()) != bound:
                    raise ValueError("review context changed")
            else:
                events.save(bound_contract, bound)
            state = events.enqueue(
                repo,
                args.session,
                args.base,
                candidate,
                bound_contract,
                args.image,
                [],
                **({"host_pytest_python": policy["host_pytest_python"]} if host_python else {}),
            )
            generation = state["generation"]
            if state["status"] in {"QUEUED", "RUNNING"}:
                if events.work(repo, args.session).get("status") == "BUSY":
                    return {"status": "BUSY"}
            state = events.live_status(repo, folder)
            if state["generation"] != generation or state["binding"]["candidate"] != candidate:
                raise ValueError("LIGHT checkpoint superseded")
            if state["status"] == "REVIEW_REQUIRED":
                state = events.review(
                    repo,
                    args.session,
                    generation,
                    "codex-cli" if args.platform == "codex" else "claude",
                    180,
                )
            if state["status"] in {"BLOCK", "REVIEWED"}:
                reviewer = state["review_attempts"][-1]["usage"]["thread_id"]
                if reviewer == st["history"][0]["writer"]["thread"] or any(
                    r.get("reviewer") == reviewer for r in st["history"][:-1]
                ):
                    raise ValueError("LIGHT reviewer must be an independent fresh session")
            if state["status"] == "REVIEWED":
                events.save(folder / f"writer-{len(st['history'])}" / "checkpoint.json", state)
                approval = events.accept(repo, folder, generation)
                expected = {
                    "base": args.base,
                    "candidate": candidate,
                    "image": args.image,
                    "contract": hashlib.sha256(bound_contract.read_bytes()).hexdigest(),
                }
                if (
                    any(approval["binding"][k] != v for k, v in expected.items())
                    or current_ref(repo) != binding["ref"]
                    or head(repo) != candidate
                    or not clean(repo)
                ):
                    raise ValueError("LIGHT approval differs from the writer checkpoint")
                st.update(phase="APPROVED", generation=generation, approval=approval)
                events.save(statefile, st)
                return approval
            events.save(folder / f"writer-{len(st['history'])}" / "checkpoint.json", state)
            attempts = state.get("review_attempts", [])
            if attempts and attempts[-1]["result"] == "BLOCK":
                feedback = attempts[-1]["summary"]
                st["history"][-1]["reviewer"] = attempts[-1]["usage"]["thread_id"]
            elif state["status"] == "FAIL" and state.get("receipt", {}).get("verdict") == "FAIL":
                feedback = json.dumps(
                    {
                        "lock_scope": state["receipt"].get("lock_scope"),
                        "cases": state["receipt"]["cases"],
                        "host_pytest": state["receipt"].get("host_pytest"),
                        "pytest_gate": state["receipt"].get("pytest_gate"),
                        "delivered_pytest": state["receipt"].get("delivered_pytest"),
                    }
                )[:8192]
            else:
                return state
            st["history"][-1].update(feedback=feedback, generation=generation)
            st["phase"] = "WRITE" if len(st["history"]) == 1 else "BLOCKED"
            events.save(statefile, st)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--platform", choices=("claude", "codex"), required=True)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--pytest-python", help="operator-owned host venv Python")
    parser.add_argument("--base", required=True)
    parser.add_argument("--work-route", choices=("SMALL", "STANDARD", "COMPLEX"))
    parser.add_argument("--hard-part")
    parser.add_argument("--writer-path", action="append", required=True)
    state = drive(parser.parse_args(argv))
    print(json.dumps(state))
    return 0 if state.get("status") == "APPROVED" else 1
