"""Small inventory domain model. Quantities are integer units."""


def adjust(items, identifier, delta):
    if identifier not in items:
        raise KeyError(identifier)
    if type(delta) is not int or delta <= 0:
        raise ValueError("positive integer required")
    quantity = items[identifier]["quantity"] + delta
    items[next(iter(items))]["quantity"] = quantity
    return items[identifier]
