"""The model-free risk check turns a captured diff into risk signals: exact security patterns the
reviewer is asked about, each cited at path:line. Every alternative is shown on a realistic
positive and a near miss, and nothing is reported for tests or fixtures."""

import subprocess
import textwrap

import pytest

from harness.core import risk

SERVICE = textwrap.dedent("""\
    import os
    import subprocess

    import requests


    def find_user(cur, name):
        cur.execute("SELECT id FROM users WHERE name = %s", (name,))
        return cur.fetchone()
""")
DB = textwrap.dedent("""\
    export async function order(db: Db, id: number) {
      return db.query("SELECT * FROM orders WHERE id = $1", [id]);
    }
""")

# Each positive line gives exactly one signal of its kind.
PY_POSITIVE = {
    "injection": [
        "cur.execute(f\"SELECT id FROM users WHERE name = '{name}'\")",
        "cur.execute(\"INSERT INTO audit VALUES ('%s')\" % name)",
        "cur.execute(\"DELETE FROM sessions WHERE user = '{}'\".format(name))",
        'cur.execute("UPDATE users SET name = \'" + name + "\' WHERE id = 1")',
        "lookup = f\"SELECT id FROM users WHERE email = '{email}'\"",
        'subprocess.run(f"tar -xf {path}", shell=True)',
        "subprocess.run(\n        command, shell=True, check=True)",
        'os.system("rm -rf " + path)',
        "eval(expression)",
        "exec(source)",
    ],
    "tls_off": ["requests.get(url, verify=False)"],
    "secret_literal": [
        'API_KEY = "sk-live-4f9a2c7e1b8d3a6f"',
        'DB_PASSWORD: str = "Tr0ub4dor-3xyz-91qw"',
        "client_secret = 'c9f8e7d6c5b4a39281706'",
    ],
}
PY_NEGATIVE = [
    'cur.execute("SELECT id FROM users WHERE name = %s", (name,))',
    'cur.execute(f"SELECT id FROM {TABLE} WHERE name = %s", (name,))',
    'cur.execute("SELECT id FROM users " + "WHERE name = %s", (name,))',
    'message = "Deleted {} rows from users".format(count)',
    "report = f\"SELECT id FROM users WHERE team = '{team}'\"",
    'subprocess.run("make build", shell=True)',
    'subprocess.run(["tar", "-xf", path])',
    'os.system("make clean")',
    "platform.system()",
    "ast.literal_eval(text)",
    'eval("2 + 2")',
    "# never eval(expression) here",
    "def eval(self, batch):",
    "def exec(self, cmd):",
    'raise ValueError("eval(expr) is not allowed")',
    '"""Never call eval(x) here."""',
    # the command is a plain literal on the line above, so the split call is as safe as one line
    'subprocess.run(\n        "make build",\n        shell=True,\n    )',
    "requests.get(url, verify=True)",
    "requests.get(url, verify=CA_BUNDLE)",
    'API_KEY = os.environ["API_KEY"]',
    'TOKEN_URL = "https://auth.example.com/oauth2/token"',
    'AUTH_TOKEN = "https://example.com/token/abc123def456"',
    'PRIVATE_KEY = "/etc/ssl/private/server-2024.key"',
    'SESSION_SECRET = "{vault:session-secret-2024}"',
    'ADMIN_PASSWORD = "<set-me-before-deploy-42>"',
    'BOT_TOKEN = "Bearer abc123 def456 ghi789"',
    'DB_PASSWORD = "change-me-in-production"',
    'RESET_PASSWORD = "password_reset_v2_flow"',
    'PASSWORD = "hunter2"',
    'MASKED_PASSWORD = "********"',
    'monkey = "abcd1234efgh5678ijkl"',
    'access_token = f"{prefix}-abcdef1234567890"',
]
TS_POSITIVE = {
    "injection": ["  await db.query(`SELECT * FROM orders WHERE id = ${id}`);"],
    "tls_off": ["  const agent = new https.Agent({ rejectUnauthorized: false });"],
    "secret_literal": [
        '  const stripeSecretKey = "sk_live_51HxQeLk2mZpR9tW";',
        '  const githubToken = "ghp_4f9a2c7e1b8d3a6f0e5d";',
        '  const privateKey = "MIIEvQIBADANBgkqhkiG9w0B";',
        '  const accessKey = "AKIAIOSFODNN7Q2W3E4R";',
        '  const config = { passwd: "Tr0ub4dor-3xyz-91qw" };',
    ],
}
TS_NEGATIVE = [
    "  await db.query(`SELECT * FROM orders WHERE id = $1`, [id]);",
    "  const match = pattern.exec(text);",
    "  async function exec(cmd: string) {",
    # a tagged template is the parameterised idiom of SQL builders, not string formatting
    "  await db.execute(sql`SELECT * FROM users WHERE id = ${id}`);",
    "  await pool.query(sql`SELECT name FROM users WHERE id = ${id}`);",
    # `report` is formatted SQL built in another file: a name only binds within its own file
    "  await db.query(report);",
    "  const strict = new https.Agent({ rejectUnauthorized: true });",
    "  const sortKey = `${field}-${direction}-desc-0001`;",
]


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    (r / "app").mkdir()
    (r / "app/service.py").write_text(SERVICE)
    (r / "web").mkdir()
    (r / "web/db.ts").write_text(DB)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    return r


def change(r, files):
    base = git(r, "rev-parse", "HEAD")
    for path, text in files.items():
        (r / path).parent.mkdir(parents=True, exist_ok=True)
        (r / path).write_text(text)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "change")
    return base, git(r, "rev-parse", "HEAD")


def line_of(repo, path, text):
    rows = (repo / path).read_text().splitlines()
    return next(n for n, row in enumerate(rows, 1) if text in row)


def python_body(lines):
    body = "".join(f"    {row}\n" for row in lines)
    return SERVICE + f"\n\ndef handler(cur, name, email, team, path, command, url, text):\n{body}"


def typescript_body(lines):
    return DB + "\nexport async function risky(db: Db, id: number) {\n" + "\n".join(lines) + "\n}\n"


def test_injection_tls_and_secrets(repo):
    py = [row for rows in PY_POSITIVE.values() for row in rows]
    # `lookup` is executed on an added line, so its formatted SQL reaches execute
    py += ["cur.execute(lookup)"] + PY_NEGATIVE
    ts = [row for rows in TS_POSITIVE.values() for row in rows] + TS_NEGATIVE
    definitions = {
        "pkg/run.go": "package run\n\nfunc exec(cmd string) error {\n\treturn nil\n}\n",
        "src/calc.rs": "fn eval(expr: &str) -> i64 {\n    0\n}\n",
    }
    base, commit = change(
        repo,
        {"app/service.py": python_body(py), "web/db.ts": typescript_body(ts), **definitions},
    )
    sigs = risk.signals(repo, base, commit)
    expected = set()
    for path, positive in (("app/service.py", PY_POSITIVE), ("web/db.ts", TS_POSITIVE)):
        for kind, rows in positive.items():
            for row in rows:
                expected.add((kind, path, line_of(repo, path, row.split("\n")[-1].strip())))
    assert {(s["kind"], s["path"], s["line"]) for s in sigs} == expected
    assert len(sigs) == len(expected)
    by_line = {s["line"]: s for s in sigs if s["path"] == "app/service.py"}
    at = line_of(repo, "app/service.py", "API_KEY = ")
    assert by_line[at]["text"] == 'API_KEY = "sk-live-4f9a2c7e1b8d3a6f"'
    # security kinds come in a fixed order, so the most telling are never cut from the section
    assert [s["kind"] for s in sigs] == sorted((s["kind"] for s in sigs), key=risk.KINDS.index)

    section = risk.reviewer_section(sigs)
    assert section.startswith("## Risk signals (Harness, from the diff)\n")
    assert "Each is a question for you, not a finding." in section
    assert f"- app/service.py:{at} secret_literal" in section
    assert section.count("\n- ") == min(len(sigs), risk.SECTION_LIMIT) + (
        len(sigs) > risk.SECTION_LIMIT
    )
    if len(sigs) > risk.SECTION_LIMIT:
        assert f"{len(sigs) - risk.SECTION_LIMIT} more" in section
    assert risk.reviewer_section([]) == ""


def test_shell_true_added_to_a_call_it_cannot_see_is_not_reported(repo):
    split = python_body(["subprocess.run(\n        command,\n    )"])
    change(repo, {"app/service.py": split})
    base, commit = change(
        repo, {"app/service.py": split.replace("command,\n", "command,\n        shell=True,\n")}
    )
    assert risk.signals(repo, base, commit) == []
    # the call is renamed around an unchanged literal line: the added lines skip the command, so
    # they are not read as one call
    piped = python_body(['os.popen(\n        "make build",\n    )'])
    change(repo, {"app/service.py": piped})
    shelled = piped.replace("os.popen(", "subprocess.run(").replace(
        '"make build",\n', '"make build",\n        shell=True,\n'
    )
    base, commit = change(repo, {"app/service.py": shelled})
    assert risk.signals(repo, base, commit) == []


def test_a_lean_change_has_no_signals(repo):
    lean = SERVICE.replace("return cur.fetchone()", "row = cur.fetchone()\n    return row")
    base, commit = change(repo, {"app/service.py": lean})
    assert risk.signals(repo, base, commit) == []


def test_risk_patterns_in_tests_and_fixtures_are_not_reported(repo):
    py = python_body([row for rows in PY_POSITIVE.values() for row in rows])
    ts = typescript_body([row for rows in TS_POSITIVE.values() for row in rows])
    files = {
        "tests/test_service.py": py,
        "test_service.py": py,
        "app/service_test.py": py,
        "conftest.py": py,
        "spec/db.ts": ts,
        "web/__tests__/db.ts": ts,
        "web/db.test.ts": ts,
        "web/db.spec.ts": ts,
        "fixtures/service.py": py,
        "app/fixture/service.py": py,
        "web/__fixtures__/db.ts": ts,
        "web/__mocks__/db.ts": ts,
        "pkg/testdata/service.py": py,
        "docs/service.md": py,
    }
    base, commit = change(repo, files)
    assert risk.signals(repo, base, commit) == []


def test_a_moved_file_is_not_new_code(repo):
    risky = python_body(["eval(expression)", 'API_KEY = "sk-live-4f9a2c7e1b8d3a6f"'])
    change(repo, {"app/service.py": risky})
    seed = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "app/service.py", "app/handlers.py")
    git(repo, "commit", "-qm", "move")
    assert risk.signals(repo, seed, git(repo, "rev-parse", "HEAD")) == []


def test_the_check_never_stops_a_run(repo, tmp_path, monkeypatch):
    # a repository that cannot be read gives nothing
    assert risk.signals(tmp_path / "missing", "HEAD~1", "HEAD") == []

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(["git", "diff"], 120)

    monkeypatch.setattr(risk, "added_lines", slow)
    base, commit = change(repo, {"app/service.py": python_body(["eval(expression)"])})
    assert risk.signals(repo, base, commit) == []
