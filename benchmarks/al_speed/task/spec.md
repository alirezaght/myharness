Build a small inventory web service in Python with Flask, in this repository.

Package and entry point: a package named `inventory` whose `inventory/__init__.py` exposes
`create_app()` returning a Flask app. Keep items in memory (a fresh, empty store per `create_app()`
call). Add the dependencies to `requirements.txt` and write tests with pytest.

JSON API:

- `POST /items` with a JSON object body `{"name", "quantity", "price"}` creates an item and returns
  201 with `{"id", "name", "quantity", "price"}`. Ids are positive integers assigned in order.
  - `name`: a string of 1 to 100 characters after trimming surrounding whitespace (store it trimmed).
  - `quantity`: a JSON integer from 1 to 1000 inclusive. Booleans are not integers. Floats (even
    `2.0`), strings and numbers outside the range are rejected.
  - `price`: a JSON number or a numeric string, from 0.01 to 100000 inclusive, with at most two
    decimal places. Booleans, non-numeric strings, NaN, infinities and values outside the range are
    rejected. Return it as a string with exactly two decimals, for example `"12.50"`.
- `GET /items` returns 200 with a JSON list of all items in id order.
- `GET /items/<id>` returns 200 with the item, or 404 with `{"error": ...}`.
- `PATCH /items/<id>/quantity` with `{"delta"}` adjusts the quantity and returns 200 with the item.
  - `delta`: a JSON integer from -1000 to 1000 inclusive; booleans, floats and strings are rejected.
  - If the resulting quantity would fall below 0 or rise above 1000, return 409 with
    `{"error": ...}` and leave the item unchanged.
  - An unknown id returns 404.

Every invalid request (a body that is not a JSON object, missing or extra fields, any value rule
above) returns 400 with `{"error": "<message>"}`. The service must never answer a client mistake
with a 500, however large or strange the submitted value is.

There is nothing else to decide: use these rules exactly, and make reasonable choices for anything
not stated without asking.
