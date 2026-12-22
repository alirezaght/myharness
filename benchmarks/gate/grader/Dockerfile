# The image the gate grades in: Python with the packages the seeds' hidden checks import.
# Build it once with:  docker build -t myharness-gate-grader:1 benchmarks/gate/grader
# Every task's `image` key names this tag. The container runs with no network, a read-only root and
# no capabilities (benchmarks/gate/oracle.py), so nothing is installed at grading time.
FROM python:3.13-slim
RUN pip install --no-cache-dir flask==3.1.3 pytest==9.1.1
