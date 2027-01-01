"""The shop's synthetic data and settings (lotse/shop.py). The database itself is tested in
tests/integration/test_shop.py."""

import pytest
from pydantic import ValidationError

from lotse import shop
from lotse.settings import ShopSettings


def test_the_data_is_the_same_for_the_same_seed() -> None:
    assert shop.generate() == shop.generate()
    assert shop.generate(1) != shop.generate(2)


def test_every_reference_points_at_a_row() -> None:
    data = shop.generate()
    customers = {c["id"] for c in data.customers}
    products = {p["id"]: p["unit_price"] for p in data.products}
    orders = {o["id"] for o in data.orders}
    assert {o["customer_id"] for o in data.orders} <= customers
    assert {i["order_id"] for i in data.order_items} == orders  # every order has a line
    assert all(products[i["product_id"]] == i["unit_price"] for i in data.order_items)


def test_the_canary_is_nowhere_in_the_generated_rows() -> None:
    assert shop.CANARY not in repr(shop.generate())


def test_the_readers_differ_only_in_the_customers_view() -> None:
    acme, globex = shop.READERS["shop_reader_acme"], shop.READERS["shop_reader_globex"]
    assert set(acme) - set(globex) == {"reporting.customers"}
    assert set(globex) < set(acme)


@pytest.mark.parametrize("password", ["short", "has'quote_in_it", "with space12", "x" * 129])
def test_a_reader_password_that_could_break_the_sql_is_refused(
    monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    monkeypatch.setenv("LOTSE_MIGRATIONS_DATABASE_URL", "postgresql+asyncpg://u:p@h/d")
    monkeypatch.setenv("LOTSE_SHOP_READER_PASSWORD", password)
    with pytest.raises(ValidationError, match="letters, digits and underscores"):
        ShopSettings(_env_file=None)


def test_a_plain_reader_password_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOTSE_MIGRATIONS_DATABASE_URL", "postgresql+asyncpg://u:p@h/d")
    monkeypatch.setenv("LOTSE_SHOP_READER_PASSWORD", "shop_reader_dev")
    settings = ShopSettings(_env_file=None)
    assert settings.shop_reader_password.get_secret_value() == "shop_reader_dev"
