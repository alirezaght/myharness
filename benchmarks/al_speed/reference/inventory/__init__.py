"""Reference inventory implementation for the hidden acceptance tests and probe."""

from decimal import Decimal, InvalidOperation

from flask import Flask, jsonify, request

FIELDS = {"name", "quantity", "price"}
MIN_PRICE, MAX_PRICE = Decimal("0.01"), Decimal("100000")


class Invalid(ValueError):
    pass


def _integer(value, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise Invalid(f"{field} must be an integer from {low} to {high}")
    return value


def _price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise Invalid("price must be a number")
    try:
        amount = Decimal(value if isinstance(value, (int, str)) else repr(value))
    except (InvalidOperation, ValueError):
        raise Invalid("price must be a number") from None
    if not amount.is_finite() or not MIN_PRICE <= amount <= MAX_PRICE:
        raise Invalid("price must be from 0.01 to 100000")
    if amount.as_tuple().exponent < -2:
        raise Invalid("price has more than two decimals")
    return f"{amount:.2f}"


def _name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
        raise Invalid("name must be 1 to 100 characters")
    return value.strip()


def _body(fields):
    try:
        body = request.get_json(silent=True)
    except RecursionError:  # absurdly deep nesting is a client mistake, never a 500
        body = None
    if not isinstance(body, dict) or set(body) != fields:
        raise Invalid("body must be a JSON object with exactly: " + ", ".join(sorted(fields)))
    return body


def create_app():
    app = Flask(__name__)
    items = {}

    @app.errorhandler(Invalid)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @app.post("/items")
    def create():
        body = _body(FIELDS)
        item = {
            "id": len(items) + 1,
            "name": _name(body["name"]),
            "quantity": _integer(body["quantity"], 1, 1000, "quantity"),
            "price": _price(body["price"]),
        }
        items[item["id"]] = item
        return jsonify(item), 201

    @app.get("/items")
    def listing():
        return jsonify([items[key] for key in sorted(items)])

    @app.get("/items/<int:item_id>")
    def read(item_id):
        if item_id not in items:
            return jsonify(error="item not found"), 404
        return jsonify(items[item_id])

    @app.patch("/items/<int:item_id>/quantity")
    def adjust(item_id):
        if item_id not in items:
            return jsonify(error="item not found"), 404
        delta = _integer(_body({"delta"})["delta"], -1000, 1000, "delta")
        quantity = items[item_id]["quantity"] + delta
        if not 0 <= quantity <= 1000:
            return jsonify(error="quantity would leave 0..1000"), 409
        items[item_id]["quantity"] = quantity
        return jsonify(items[item_id])

    return app
