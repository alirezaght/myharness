"""Execute the agreed pytest invocation on the host against the published candidate files."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def interpreter(value, repo):
    path = Path(value)
    if not path.is_absolute() or path.name not in {"python", "python3"}:
        raise ValueError("host pytest requires an absolute prepared venv Python path")
    env = path.parent.parent.resolve(strict=True)
    binary = path.resolve(strict=True)
    runtime = binary.parent.parent
    repo = Path(repo).resolve()
    protected = (
        repo,
        Path.home().resolve(),
        Path.home() / ".codex",
        Path.home() / ".ssh",
        Path.home() / ".local/state",
    )
    if (
        any(
            root == Path("/") or any(item.is_relative_to(root) for item in protected)
            for root in (env, runtime)
        )
        or (env / "pyvenv.cfg").is_symlink()
        or path.parent.is_symlink()
        or runtime.is_relative_to(repo)
        or path.parent.name != "bin"
        or not (env / "pyvenv.cfg").is_file()
        or env.is_relative_to(repo)
        or binary.is_relative_to(repo)
    ):
        raise ValueError("host pytest requires an operator-owned venv outside the repository")
    return env / "bin" / path.name


def command(python, selection):
    # Reserve stdout for the completion record. Collection and candidate code run
    # only after the installed pytest module has loaded.
    bootstrap = """import os, sys, pytest
record = os.dup(1)
os.dup2(2, 1)
sys.path.insert(0, os.getcwd())
code = int(pytest.main(sys.argv[1:]))
os.write(record, f'pytest-complete {code}\\n'.encode())
sys.exit(code)
"""
    return [
        str(python),
        "-I",
        "-B",
        "-c",
        bootstrap,
        "-q",
        "-p",
        "no:cacheprovider",
        "--",
        selection,
    ]


def check_opt_in(spec, python):
    if ("host_pytest_python" in spec) != (python is not None) or spec.get(
        "host_pytest_python"
    ) != python:
        raise ValueError("host pytest requires explicit LIGHT operator opt-in")


def run(repo, candidate, frozen, python, selection):
    python = interpreter(python, repo)
    argv = command(python, selection)
    venv = python.parent.parent
    runtime = python.resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp).resolve()
        source = frozen.resolve()
        env = {
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "PYTHONNOUSERSITE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
        }
        if sys.platform == "darwin":
            profile = """(version 1)(deny default)(import "system.sb")
(allow process-exec)(allow sysctl-read)
(allow file-read-metadata)
(allow file-map-executable (subpath (param "ENV")) (subpath (param "RUNTIME")))
(allow file-read* (subpath "/System") (subpath "/usr") (subpath "/Library/Apple")
    (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
    (subpath (param "ENV")) (subpath (param "RUNTIME")) (subpath (param "SOURCE")))
(allow file-read* file-write* (subpath (param "SCRATCH")))"""
            prefix = [
                "/usr/bin/sandbox-exec",
                "-D",
                f"ENV={venv}",
                "-D",
                f"RUNTIME={runtime}",
                "-D",
                f"SOURCE={source}",
                "-D",
                f"SCRATCH={scratch}",
                "-p",
                profile,
            ]
        elif sys.platform.startswith("linux") and shutil.which("bwrap"):
            prefix = [
                "bwrap",
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
            ]
            for path in dict.fromkeys(
                [Path("/usr"), Path("/lib"), Path("/lib64"), venv, runtime, source]
            ):
                if path.exists():
                    prefix += ["--ro-bind", str(path), str(path)]
            prefix += ["--tmpfs", str(scratch), "--chdir", str(source), "--"]
        else:
            raise ValueError("host pytest requires sandbox-exec on macOS or bubblewrap on Linux")
        started = time.monotonic()
        with subprocess.Popen(
            [*prefix, *argv],
            cwd=source,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as proc:

            def drain(stream, tail):
                while block := stream.read(8192):
                    tail.extend(block)
                    del tail[:-2048]

            buffers = [bytearray(), bytearray()]
            readers = [
                threading.Thread(target=drain, args=(stream, tail), daemon=True)
                for stream, tail in zip((proc.stdout, proc.stderr), buffers, strict=True)
            ]
            for reader in readers:
                reader.start()
            try:
                code = proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise
            finally:
                # A child left behind by a test must not retain either pipe.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                for reader in readers:
                    reader.join(timeout=2)
            if buffers[0] != f"pytest-complete {code}\n".encode() or code not in (0, 1, 5):
                diagnostic = buffers[1].decode(errors="replace").strip()
                raise ValueError(
                    f"host pytest did not complete normally (exit {code}): {diagnostic}"
                )
        return dict(
            candidate=candidate,
            argv=argv,
            cwd=str(source),
            selection=selection,
            exit=code,
            seconds=time.monotonic() - started,
            verdict="PASS" if code == 0 else "FAIL",
        )
