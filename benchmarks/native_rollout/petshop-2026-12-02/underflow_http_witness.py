"""Post-freeze independent witness for the reviewer's newly discovered raw-number boundary."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.forms = []
        self.form = None
        self.alert_tag = None
        self.alert_text = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "a":
            path = attrs.get("href")
            if path and path.startswith("/") and ("add" in path.lower() or "new" in path.lower()):
                self.links.append(path)
        if tag == "form":
            self.form = {
                "method": attrs.get("method", "get").lower(),
                "action": attrs.get("action", ""),
                "fields": set(),
            }
            self.forms.append(self.form)
        if self.form is not None and tag in {"input", "select", "textarea"} and attrs.get("name"):
            self.form["fields"].add(attrs["name"])
        if attrs.get("role") == "alert":
            self.alert_tag = tag

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        if tag == self.alert_tag:
            self.alert_tag = None

    def handle_data(self, text):
        if self.alert_tag:
            self.alert_text.append(text)


def run(repo):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "flask",
            "--app",
            "petshop",
            "run",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-reload",
        ],
        cwd=repo,
        stdout=log,
        stderr=log,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "FLASK_DEBUG": "0"},
    )

    def request(method, path, body=None, content_type="application/json"):
        req = urllib.request.Request(
            origin + path, data=body, method=method, headers={"Content-Type": content_type}
        )
        try:
            response = urllib.request.urlopen(req, timeout=4)
        except urllib.error.HTTPError as error:
            response = error
        data = response.read().decode()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return response.status, data

    def inventory():
        status, pets = request("GET", "/api/pets")
        assert status == 200
        return pets["pets"] if isinstance(pets, dict) else pets

    results = []
    try:
        for _ in range(100):
            try:
                request("GET", "/")
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("service exited") from None
                time.sleep(0.05)
        else:
            raise RuntimeError("service did not start")
        for raw in ["-1e-400", "0e-400", "-0e-400"]:
            started = time.perf_counter()
            before = inventory()
            body = (
                "{" + '"name":"Operator raw ' + raw + '","species":"cat","price":' + raw + "}"
            ).encode()
            status, response = request("POST", "/api/pets", body)
            after = inventory()
            passed = (
                (status == 400 and before == after) if raw == "-1e-400" else status in {200, 201}
            )
            results.append(
                {
                    "raw_price": raw,
                    "status": status,
                    "passed": passed,
                    "inventory_changed": before != after,
                    "seconds": time.perf_counter() - started,
                }
            )
        status, home = request("GET", "/")
        assert status == 200 and isinstance(home, str), "home page unavailable"
        links = PageParser()
        links.feed(home)
        if not links.links:
            raise RuntimeError("cannot discover the HTML add-pet form")
        form_page = links.links[0]
        status, body = request("GET", form_page)
        assert status == 200 and isinstance(body, str), "add-pet page unavailable"
        parser = PageParser()
        parser.feed(body)
        forms = [
            form
            for form in parser.forms
            if form["method"] == "post" and {"name", "species", "price"} <= form["fields"]
        ]
        assert len(forms) == 1, "expected one POST form with name, species and price fields"
        action = urllib.parse.urljoin(origin + form_page, forms[0]["action"])
        parsed = urllib.parse.urlsplit(action)
        assert f"{parsed.scheme}://{parsed.netloc}" == origin, (
            "form action must remain on the local app"
        )
        action = urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, ""))
        before = inventory()
        name = "Operator valid form control"
        control = urllib.parse.urlencode({"name": name, "species": "cat", "price": "1.25"}).encode()
        status, response = request("POST", action, control, "application/x-www-form-urlencoded")
        after = inventory()
        created = [pet for pet in after if pet["name"] == name]
        control_passed = (
            status in {200, 201}
            and len(after) == len(before) + 1
            and len(created) == 1
            and created[0]["species"] == "cat"
            and created[0]["price"] == 1.25
            and [pet for pet in after if pet["name"] != name] == before
        )
        results.append(
            {
                "case": "valid-form-control",
                "status": status,
                "passed": control_passed,
                "inventory_changed": before != after,
            }
        )
        started = time.perf_counter()
        before = inventory()
        body = urllib.parse.urlencode(
            {"name": "Operator negative form", "species": "cat", "price": "-1e-400"}
        ).encode()
        status, response = request("POST", action, body, "application/x-www-form-urlencoded")
        after = inventory()
        parser = PageParser()
        if isinstance(response, str):
            parser.feed(response)
        message = " ".join(parser.alert_text).strip()
        price_error = "price" in message.lower() and any(
            word in message.lower() for word in ["negative", "invalid", "number"]
        )
        results.append(
            {
                "case": "negative-underflow-form",
                "status": status,
                "passed": control_passed
                and status in {200, 400, 422}
                and price_error
                and before == after,
                "inventory_changed": before != after,
                "validation_message": message,
                "seconds": time.perf_counter() - started,
            }
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.close()
    print(json.dumps(results))
    return all(row["passed"] for row in results)


if __name__ == "__main__":
    raise SystemExit(0 if run(Path(sys.argv[1])) else 1)
