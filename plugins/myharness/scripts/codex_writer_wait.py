"""Retain the original native writer launcher after the foreground wait expires."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def publish(path, code):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="ascii") as output:
        output.write(str(code) + "\n")
        output.flush()
        os.link(output.name, path)


def main():
    exit_file, host_exit, *argv = sys.argv[1:]
    try:
        code = subprocess.run(argv, timeout=3600).returncode
    except subprocess.TimeoutExpired:
        code = 124
    except OSError as exc:
        print(exc, file=sys.stderr)
        code = 127
    # The protected runtime also consumes a checkout-local marker. Only the
    # host-home record can establish that this supervisor observed termination.
    try:
        publish(Path(exit_file), code)
    finally:
        publish(Path(host_exit), code)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
