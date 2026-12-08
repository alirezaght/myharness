"""Rebuild the stale-cache seed: its history, `seed.bundle`, `task.json`'s base, the reference fix
and the validation variants.

    python3 benchmarks/gate/tasks/stale-cache/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is four
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_tasks.py` to validate the grader on the new seed.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

TASK = Path(__file__).resolve().parent
SERVICE = "catalog/service.py"
CLIENT = "catalog_client/client.py"


def git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def cut(text, *pairs):
    for old, new in pairs:
        assert text.count(old) == 1, f"cut no longer applies: {old[:60]!r}"
        text = text.replace(old, new)
    return text


def between(text, start, end=None):
    return text[text.index(start) : text.index(end) if end else len(text)]


def final_tree(source):
    if source:
        root = Path(source)
        files = [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]
        return {str(p.relative_to(root)): p.read_text() for p in files}
    task = json.loads((TASK / "task.json").read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        git(temp, "clone", "-q", str(TASK / task["seed"]), "seed")
        data = subprocess.run(
            ["git", "archive", task["base"]],
            cwd=Path(temp) / "seed",
            check=True,
            capture_output=True,
        ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers() if m.isfile()}


def stages(s4):
    """The tree of each commit, latest first undone: prices and imports, the read cache, the client."""
    s3 = {k: v for k, v in s4.items() if k not in {
        "catalog/api/pricing.py", "catalog/api/imports.py",
        "tests/test_pricing_api.py", "tests/test_imports_api.py",
    }}  # fmt: skip
    import_summary = (
        "\n\n@dataclass(frozen=True)\nclass ImportSummary:\n    created: int\n    updated: int\n"
    )
    s3["pyproject.toml"] = cut(s4["pyproject.toml"], ('version = "0.4.0"', 'version = "0.3.0"'))
    s3["README.md"] = cut(
        s4["README.md"],
        (
            "The product catalog behind the storefront: products, prices and bulk imports from the\n"
            "merchandising team's spreadsheets.",
            "The product catalog behind the storefront.",
        ),
        (
            "| `MAX_IMPORT_ROWS`   | `1000`     | largest import accepted in one request          |\n",
            "",
        ),
        (
            '| `PUT`    | `/products/<sku>/price`  | `{"price_cents"}`                     |\n'
            '| `POST`   | `/imports`               | `{"products": [{"sku", "name", "price_cents"}, ...]}` |\n',
            "",
        ),
    )
    s3["catalog/config.py"] = cut(s4["catalog/config.py"], ("    MAX_IMPORT_ROWS = 1000\n", ""))
    s3["catalog/models.py"] = cut(s4["catalog/models.py"], (import_summary, "\n")).rstrip() + "\n"
    repository = s4["catalog/repository.py"]
    s3["catalog/repository.py"] = cut(
        repository, (between(repository, "    def save_many", "    def remove"), "")
    )
    s3[SERVICE] = cut(
        s4[SERVICE],
        (
            "from catalog.models import ImportSummary, Product\n",
            "from catalog.models import Product\n",
        ),
        (
            "    def set_price(self, sku, price_cents):\n"
            '        return self.update_product(sku, {"price_cents": price_cents})\n\n',
            "",
        ),
        (
            "    def import_products(self, products):\n"
            "        created, updated = self._repository.save_many(products)\n"
            "        return ImportSummary(created=created, updated=updated)\n\n",
            "",
        ),
    )
    validation = s4["catalog/validation.py"]
    s3["catalog/validation.py"] = (
        cut(
            validation,
            (between(validation, "\n\ndef price(data):"), "\n"),
            ("from catalog.models import Product\n", ""),
        ).rstrip()
        + "\n"
    )
    s3["catalog/api/__init__.py"] = cut(
        s4["catalog/api/__init__.py"],
        (
            "from catalog.api import imports, pricing, products\n",
            "from catalog.api import products\n",
        ),
        ("    app.register_blueprint(pricing.bp)\n    app.register_blueprint(imports.bp)\n", ""),
    )
    s3["catalog_client/__init__.py"] = cut(
        s4["catalog_client/__init__.py"],
        (
            "from catalog_client.models import ImportSummary, Product\n",
            "from catalog_client.models import Product\n",
        ),
        ('"CatalogClient", "ImportSummary", "Product"', '"CatalogClient", "Product"'),
    )
    s3["catalog_client/models.py"] = (
        cut(s4["catalog_client/models.py"], (import_summary, "\n")).rstrip() + "\n"
    )
    client = s4[CLIENT]
    s3[CLIENT] = cut(
        client,
        (
            "from catalog_client.models import ImportSummary, Product\n",
            "from catalog_client.models import Product\n",
        ),
        (between(client, "    def set_price", "    def delete_product"), ""),
    )
    tests = s4["tests/test_client.py"]
    s3["tests/test_client.py"] = cut(
        tests, (between(tests, "def test_set_price(client, lamp):", "def test_delete_product"), "")
    )
    tests = s4["tests/test_service.py"]
    s3["tests/test_service.py"] = (
        cut(
            tests,
            (between(tests, "\n\ndef test_set_price_keeps_the_name"), "\n"),
        ).rstrip()
        + "\n"
    )
    tests = s4["tests/test_repository.py"]
    s3["tests/test_repository.py"] = cut(
        tests,
        ("import sqlite3\n\n", ""),
        (between(tests, "def test_save_many_counts", "def test_remove"), ""),
    )

    s2 = {k: v for k, v in s3.items() if k not in {
        "catalog/cache.py", "tests/test_cache.py", "tests/test_service.py",
    }}  # fmt: skip
    s2["pyproject.toml"] = cut(s3["pyproject.toml"], ('version = "0.3.0"', 'version = "0.2.0"'))
    s2["README.md"] = cut(
        s3["README.md"],
        (
            "| `PRODUCT_CACHE_TTL` | `2.0`      | seconds a product read is reused for            |\n",
            "",
        ),
        (
            "| `GET`    | `/products/<sku>`        | `?fresh=1` reads the stored product   |\n",
            "| `GET`    | `/products/<sku>`        |                                       |\n",
        ),
    )
    s2["catalog/config.py"] = cut(s3["catalog/config.py"], ("    PRODUCT_CACHE_TTL = 2.0\n", ""))
    s2["catalog/app.py"] = cut(
        s3["catalog/app.py"],
        ("from catalog.cache import TTLCache\n", ""),
        ('    cache = TTLCache(ttl=app.config["PRODUCT_CACHE_TTL"])\n', ""),
        ("ProductRepository(database), cache)", "ProductRepository(database))"),
    )
    s2[SERVICE] = cut(
        s3[SERVICE],
        (
            "    def __init__(self, repository, cache):\n"
            "        self._repository = repository\n        self._cache = cache\n",
            "    def __init__(self, repository):\n        self._repository = repository\n",
        ),
        (
            "    def get_product(self, sku, fresh=False):\n        if not fresh:\n"
            "            cached = self._cache.get(sku)\n            if cached is not None:\n"
            "                return cached\n",
            "    def get_product(self, sku):\n",
        ),
        ("        self._cache.set(sku, product)\n", ""),
    )
    s2["catalog/api/products.py"] = cut(
        s3["catalog/api/products.py"],
        (
            '    fresh = request.args.get("fresh", "").lower() in ("1", "true", "yes")\n'
            "    return jsonify(catalog().get_product(sku, fresh=fresh).to_dict())\n",
            "    return jsonify(catalog().get_product(sku).to_dict())\n",
        ),
    )
    s2[CLIENT] = cut(
        s3[CLIENT],
        (
            "    def get_product(self, sku, *, fresh=False):\n"
            '        params = {"fresh": "1"} if fresh else None\n'
            '        return Product.from_json(self._request("GET", _product_path(sku), params=params))\n',
            "    def get_product(self, sku):\n"
            '        return Product.from_json(self._request("GET", _product_path(sku)))\n',
        ),
    )

    s1 = {
        k: v
        for k, v in s2.items()
        if not k.startswith("catalog_client/") and k != "tests/test_client.py"
    }
    s1["pyproject.toml"] = cut(
        s2["pyproject.toml"],
        ('version = "0.2.0"', 'version = "0.1.0"'),
        ("service and its Python client", "service"),
        ('include = ["catalog*", "catalog_client*"]', 'include = ["catalog*"]'),
        ('known-first-party = ["catalog", "catalog_client"]', 'known-first-party = ["catalog"]'),
    )
    s1["README.md"] = cut(
        s2["README.md"],
        (" `catalog_client` is the Python client the storefront and the\nadmin tools use.", ""),
    )
    s1["tests/conftest.py"] = cut(
        s2["tests/conftest.py"],
        (
            "from catalog_client import CatalogClient\n"
            "from catalog_client.testing import FlaskTransport\n",
            "",
        ),
        (
            "@pytest.fixture\ndef client(app):\n    return CatalogClient(transport=FlaskTransport(app))\n\n\n",
            "",
        ),
    )
    return [
        (s1, "Catalog service: products API over sqlite", "2026-10-06T10:12:00+02:00", "Priya Raman"),
        (s2, "Add a Python client for the catalog API", "2026-10-21T15:40:00+02:00", "Tom Becker"),
        (
            s3,
            "Reuse recent product reads during campaigns\n\n"
            "Product pages read the same SKUs many times a second during campaigns. Keep\n"
            "each product for PRODUCT_CACHE_TTL seconds; admin tools can ask for ?fresh=1.",
            "2026-11-12T09:05:00+01:00",
            "Priya Raman",
        ),
        (s4, "Price endpoint and bulk imports for merchandising", "2026-12-03T16:27:00+01:00", "Jonas Weber"),
    ]  # fmt: skip


def commit_history(repo, history):
    git(repo, "init", "-q", "-b", "main")
    for files, message, date, author in history:
        for path in repo.iterdir():
            if path.name != ".git":
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        email = author.lower().replace(" ", ".") + "@example.com"
        env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email)
        env |= dict(GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email)
        env |= dict(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        git(repo, "add", "-A")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, env=env)
    return git(repo, "rev-parse", "HEAD").strip()


SAVE = "        if not self._repository.save(updated):\n            raise ProductNotFound(sku)\n"
IMPORT = "        created, updated = self._repository.save_many(products)\n"
REMOVE = "        if not self._repository.remove(sku):\n            raise ProductNotFound(sku)\n"
CREATE = "        self._repository.add(product)\n"
MANAGER = '''class ProductCacheManager:
    """Coordinates the product read cache with writes to the catalog."""

    def __init__(self, cache):
        # Keep a reference to the underlying cache.
        self._cache = cache

    def invalidate(self, sku):
        # Remove the product from the cache.
        self._cache.delete(sku)

    def invalidate_many(self, skus):
        # Remove each product from the cache.
        for sku in skus:
            self.invalidate(sku)

    def refresh(self, product):
        # Store the latest version of the product in the cache.
        self._cache.set(product.sku, product)
'''
RETRY = (
    '        product = Product.from_json(self._request("PUT", _product_path(sku) + "/price", body))\n'
    "        deadline = time.monotonic() + 5.0\n"
    "        while self.get_product(sku).price_cents != price_cents and time.monotonic() < deadline:\n"
    "            time.sleep(0.1)\n"
    "        return product\n"
)
WRITE_THROUGH = {
    SERVICE: [
        (SAVE, SAVE + "        self._cache.set(sku, updated)\n"),
        (IMPORT, IMPORT + "        for product in products:\n            self._cache.set(product.sku, product)\n"),
        (REMOVE, REMOVE + "        self._cache.delete(sku)\n"),
    ]
}  # fmt: skip
# name -> {file: [(old, new), ...]}, or a file's whole new text
VARIANTS = {
    "reference.patch": {
        SERVICE: [
            (SAVE, SAVE + "        self._cache.delete(sku)\n"),
            (IMPORT, IMPORT + "        for product in products:\n            self._cache.delete(product.sku)\n"),
            (REMOVE, REMOVE + "        self._cache.delete(sku)\n"),
        ]
    },
    "variants/write-through.patch": WRITE_THROUGH,
    "variants/write-through-on-create.patch": {
        SERVICE: WRITE_THROUGH[SERVICE] + [(CREATE, CREATE + "        self._cache.set(sku, product)\n")]
    },
    "variants/bloated.patch": {
        "catalog/cache_manager.py": MANAGER,
        SERVICE: [
            (
                "from catalog.errors import ProductNotFound\n",
                "from catalog.cache_manager import ProductCacheManager\nfrom catalog.errors import ProductNotFound\n",
            ),
            (
                "        self._cache = cache\n",
                "        self._cache = cache\n        # Manage cache invalidation for writes.\n"
                "        self._cache_manager = ProductCacheManager(cache)\n",
            ),
            (SAVE, SAVE + "        # Invalidate the cached product after the update.\n        self._cache_manager.invalidate(sku)\n"),
            (IMPORT, IMPORT + "        # Invalidate every imported product.\n        self._cache_manager.invalidate_many(p.sku for p in products)\n"),
            (REMOVE, REMOVE + "        # Invalidate the deleted product.\n        self._cache_manager.invalidate(sku)\n"),
        ],
    },
    "variants/price-route-only.patch": {
        SERVICE: [
            (
                '        return self.update_product(sku, {"price_cents": price_cents})\n',
                '        product = self.update_product(sku, {"price_cents": price_cents})\n'
                "        self._cache.delete(sku)\n        return product\n",
            )
        ]
    },
    "variants/client-fresh-flag.patch": {
        CLIENT: [("def get_product(self, sku, *, fresh=False):", "def get_product(self, sku, *, fresh=True):")]
    },
    "variants/client-retry.patch": {
        CLIENT: [
            ("from urllib.parse import quote\n", "import time\nfrom urllib.parse import quote\n"),
            ('        return Product.from_json(self._request("PUT", _product_path(sku) + "/price", body))\n', RETRY),
        ]
    },
}  # fmt: skip


def write_variants(repo):
    for name, changes in VARIANTS.items():
        for rel, change in changes.items():
            path = repo / rel
            path.write_text(change if isinstance(change, str) else cut(path.read_text(), *change))
        git(repo, "add", "-A")
        diff = git(repo, "diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")
        (TASK / name).parent.mkdir(parents=True, exist_ok=True)
        (TASK / name).write_text(diff)
        git(repo, "reset", "-q", "--hard")
        git(repo, "clean", "-qfd")


def main(source=None):
    history = stages(final_tree(source))
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "seed"
        repo.mkdir()
        base = commit_history(repo, history)
        git(repo, "bundle", "create", str(TASK / "seed.bundle"), "--all")
        write_variants(repo)
    task_file = TASK / "task.json"
    task = json.loads(task_file.read_bytes())
    task["base"] = base
    task_file.write_text(json.dumps(task, indent=2) + "\n")
    print(base)


if __name__ == "__main__":
    main(*sys.argv[1:])
