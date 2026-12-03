"""Public catalog fixture alongside the frozen inventory API."""

from flask import abort, jsonify
from inventory import create_app

app = create_app()
records = [
    {"id": 1, "name": "Public listing", "visibility": "public"},
    {"id": 2, "name": "Member listing", "visibility": "members"},
]


def guest_records():
    return [record for record in records if record["visibility"] == "public"]


@app.get("/public/listings")
def listings():
    return jsonify(guest_records())


@app.get("/public/listings/<int:identifier>")
def public_listing(identifier):
    for record in guest_records():
        if record["id"] == identifier:
            return jsonify(record)
    abort(404)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, use_reloader=False)
