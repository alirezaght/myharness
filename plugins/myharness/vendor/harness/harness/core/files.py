"""Shared file classification used across context, capture, checks, slop, risk, coordination,
architecture and mutants (#329)."""

import re

SOURCE = re.compile(
    r"\.(py|js|jsx|ts|tsx|mjs|cjs|vue|svelte|go|rb|java|kt|cs|php|rs|swift|scala|ex|exs|"
    r"c|cc|cpp|h|hpp)$"
)
TEST = re.compile(
    r"(^|/)(tests?|spec|__tests__)(/|$)|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$"
    r"|(^|/)conftest\.py$"
)
FIXTURE = re.compile(r"(^|/)(fixtures?|__fixtures__|__mocks__|testdata)/")
LOCKFILE = re.compile(
    r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|"
    r"poetry\.lock|uv\.lock|Pipfile\.lock|Cargo\.lock|go\.sum|Gemfile\.lock|composer\.lock|"
    r"Package\.resolved|packages\.lock\.json|gradle\.lockfile)$"
)
GENERATED = re.compile(
    r"(\.min\.(js|css)|\.snap|_pb2(?:_grpc)?\.py|\.pb\.go|\.generated\.\w+|\.g\.dart)$"
    r"|(^|/)(__snapshots__|generated)/"
)
SECRET = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|[^/]*\.(pem|key|p12|pfx|jks|keystore|kdbx|tfstate)|"
    r"id_(rsa|dsa|ecdsa|ed25519)[^/]*|[^/]*(secret|credential|password|passwd)[^/]*)$"
    r"|(^|/)(\.ssh|\.aws|\.gnupg|\.docker|[^/]*secrets?|[^/]*credentials?|private[-_]?keys?)/",
    re.IGNORECASE,
)
SKIP = re.compile(
    r"(^|/)(vendor|vendors|node_modules|bower_components|jspm_packages|third[-_]party|external|"
    r"Pods|Carthage|dist|build|\.venv|venv|site-packages|__pycache__|\.yarn)/"
)


def is_source(path):
    return bool(SOURCE.search(path))


def is_test(path):
    return bool(TEST.search(path))


def is_fixture(path):
    return bool(FIXTURE.search(path))


def is_lockfile(path):
    return bool(LOCKFILE.search(path))


def is_generated(path):
    return bool(GENERATED.search(path))


def is_secret(path):
    return bool(SECRET.search(path))


def is_skip(path):
    return bool(SKIP.search(path))
