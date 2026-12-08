"""Input-validation tests for the shop API (no database needed: bad input is
rejected before any query). Run: cd app/api && python -m pytest -q"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.pop("DATABASE_URL", None)
import app as shop  # noqa: E402


@pytest.fixture()
def client():
    return shop.app.test_client()


@pytest.mark.parametrize("body", [
    {},                                         # nothing
    {"product_id": 1, "quantity": "two"},       # non-numeric quantity (was a 500)
    {"product_id": "abc"},                      # non-numeric product (was a 500)
    {"product_id": 1, "quantity": 0},
    {"product_id": -3, "quantity": 1},
    {"product_id": None, "quantity": None},
])
def test_bad_order_input_is_400_not_500(client, body):
    r = client.post("/api/orders", json=body)
    assert r.status_code == 400


def test_health_answers_without_dependencies(client):
    assert client.get("/health").status_code == 200


def test_chaos_requires_token(client):
    assert client.post("/chaos/crash").status_code == 403
