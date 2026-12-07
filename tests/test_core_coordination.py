"""The coordination-patch detector tells a fix that coordinates components around a defect from
one that repairs the component owning the facts (#257). It reads only the request and the diff."""

import subprocess

import pytest

from harness.core import coordination

DEFECT = "CI fails intermittently: a registration is lost when the update answers last."
FEATURE = "Add an opt-in for marketing e-mails to the registration form."

SERVER = """def consent(body, profile):
    profile.record(body["subject"], body["granted"])
    response = {"attributed": profile.attribute(body["subject"])}
    response["cookie"] = "updated"
    return response
"""
CLIENT = """function register(subject, granted) {
  return send("/consent", { subject: subject, granted: granted });
}
"""
TEST = """from server import consent


def test_consent(profile):
    assert consent({"subject": "s", "granted": True}, profile)["attributed"] == 0
"""


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    (r / "server.py").write_text(SERVER)
    (r / "client.js").write_text(CLIENT)
    (r / "tests").mkdir()
    (r / "tests/test_server.py").write_text(TEST)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    return r


def change(r, files):
    base = git(r, "rev-parse", "HEAD")
    for path, text in files.items():
        (r / path).write_text(text)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "change")
    return base, git(r, "rev-parse", "HEAD")


FLAG = {
    "client.js": CLIENT.replace("granted: granted }", "granted: granted, account_update: true }"),
    "server.py": SERVER.replace(
        '    response["cookie"] = "updated"\n',
        '    if not body.get("account_update"):\n        response["cookie"] = "updated"\n',
    ),
    "tests/test_server.py": TEST.replace(
        '"granted": True}', '"granted": True, "account_update": 1}'
    ),
}


def test_a_flag_sent_by_one_component_and_tested_by_another_is_a_suspected_patch(repo):
    base, commit = change(repo, FLAG)
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["defect"] and report["suspected"] and report["keys"] == ["account_update"]
    found = {(s["kind"], s["path"], s["line"]) for s in report["signals"]}
    # the key crosses the boundary: an object key in the script, a string in the server
    assert ("new_key", "client.js", 2) in found and ("new_key", "server.py", 4) in found
    assert ("gated", "server.py", 4) in found
    assert ("tests_send", "tests/test_server.py", 5) in found
    assert ("ordering", "request", 0) in found
    # a line that only moved under the new condition is not reported as a new side channel
    assert not any(s["kind"] == "side_channel" for s in report["signals"])
    section = coordination.reviewer_section(report)
    assert "`account_update`" in section and '"ownership": "owner"' in section
    assert 'server.py:4 `if not body.get("account_update"):`' in section


def test_the_owner_settling_its_own_facts_is_not_a_patch(repo):
    owner = SERVER.replace(
        '    profile.record(body["subject"], body["granted"])\n',
        '    profile.record(body["subject"], body["granted"])\n    profile.settle_waiting()\n',
    )
    base, commit = change(repo, {"server.py": owner})
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["defect"] and not report["suspected"] and report["keys"] == []
    assert coordination.reviewer_section(report) == ""


def test_a_retry_added_for_a_race_is_a_suspected_patch(repo):
    retry = CLIENT.replace(
        '  return send("/consent", { subject: subject, granted: granted });\n',
        "  const body = { subject: subject, granted: granted };\n"
        '  setTimeout(() => send("/consent", body), 500);  // resend after the race\n'
        '  return send("/consent", body);\n',
    )
    base, commit = change(repo, {"client.js": retry})
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["suspected"] and report["keys"] == []
    assert ("side_channel", "client.js", 3) in {
        (s["kind"], s["path"], s["line"]) for s in report["signals"]
    }


def test_a_new_field_in_a_feature_request_is_not_a_defect_patch(repo):
    base, commit = change(repo, FLAG)
    report = coordination.detect(repo, base, commit, FEATURE)
    assert not report["defect"] and not report["suspected"]


def test_a_name_the_repository_already_used_does_not_cross_a_new_boundary(repo):
    # `subject` existed before the change: sending it from one more place is not a new channel
    base, commit = change(
        repo,
        {
            "client.js": CLIENT + 'const extra = { "subject": 1 };\n',
            "server.py": SERVER + '\n\ndef subject_of(body):\n    if body.get("subject"):\n'
            '        return body["subject"]\n',
        },
    )
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["keys"] == [] and not report["suspected"]


def test_a_typescript_client_and_node_server_flag_is_found_across_spellings(repo):
    # Prettier puts each key on its own line; Express reads it as a property; a header is written
    # in two cases.
    client = (
        "export async function save() {\n  await fetch('/account', {\n    headers: {\n"
        "      'X-Account-Update': '1',\n    },\n    body: JSON.stringify({\n"
        "      accountUpdate: true,\n    }),\n  })\n}\n"
    )
    server = (
        "app.post('/account', (req, res) => {\n"
        "  if (req.body.account_update || req.get('x-account-update')) {\n"
        "    settleMarker(req.user)\n  }\n})\n"
    )
    base, commit = change(repo, {"client.js": client, "server.js": server})
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["suspected"]
    keys = {coordination.normalize(k) for k in report["keys"]}
    assert {"accountupdate", "/account"} <= keys
    gated = {coordination.normalize(s["key"]) for s in report["signals"] if s["kind"] == "gated"}
    assert "accountupdate" in gated


def test_a_follow_up_request_to_a_new_endpoint_is_a_suspected_patch(repo):
    base, commit = change(
        repo,
        {
            "client.js": CLIENT.replace(
                "  return send(", '  send("/api/settle-marker", {});\n  return send('
            ),
            "server.py": SERVER + '\n\n@app.post("/api/settle-marker")\ndef settle():\n'
            "    return {}\n",
        },
    )
    report = coordination.detect(repo, base, commit, DEFECT)
    assert report["suspected"] and report["keys"] == ["/api/settle-marker"]


@pytest.mark.parametrize(
    "request_text, defect",
    [
        ("CI fails on tests/test_attribution.py::test_x", True),
        ("Bug: the marker is not settled", True),
        ("The checkout crashes on an empty cart", True),
        ("The order total is wrong after a discount", True),
        ("Users are sometimes uploaded twice to the ads platform", True),
        ("Fix: checkout returns 500 when the cart is empty", True),
        ("Reject wrong types with 400.", False),
        ("Return 400 when validation fails. Add regression tests.", False),
        ("Add an order total endpoint; concurrent requests must be atomic.", False),
    ],
)
def test_a_defect_report_is_told_from_a_feature_spec(request_text, defect):
    assert bool(coordination.DEFECT.search(request_text)) is defect
