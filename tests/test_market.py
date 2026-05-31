"""
Unit tests for the ``/market/mylistings`` parsers of ``MarketComponent``.

These parsers turn the raw Steam ``norender=1`` JSON into models and are pure
(``dict -> object``), so they are tested without any network or login. The
suite also guards two ``KeyError`` regressions that previously aborted the whole
``get_user_listings`` call:

* buy orders Steam returns without a ``description`` (``_parse_buy_orders``);
* item descriptions Steam returns without ``market_bucket_group_*``
  (``_create_item_descr``).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aiosteampy.client.app import App
from aiosteampy.client.components.market.market import MarketComponent
from aiosteampy.client.components.market.models import (
    BuyOrder,
    MarketListingStatus,
    UserMarketListing,
)
from aiosteampy.client.constants import Currency
from aiosteampy.client.econ import ItemDescription, MarketBucketGroup, create_ident_code
from aiosteampy.id import SteamID

# A single item identity reused across sections so ident codes line up.
APP_ID = 730
CLASS_ID = 11111
INSTANCE_ID = 22222
IDENT_CODE = create_ident_code(INSTANCE_ID, CLASS_ID, APP_ID)  # "730:11111:22222"

STEAM_ID = SteamID(76561198000000000)


# --- fixture builders --------------------------------------------------------


def make_description(*, app_id=APP_ID, class_id=CLASS_ID, instance_id=INSTANCE_ID, **overrides) -> dict:
    """A market item description dict, with every key ``_create_item_descr`` hard-reads."""
    data = {
        "appid": app_id,
        "classid": str(class_id),
        "instanceid": str(instance_id),
        "name": "AK-47 | Redline",
        "market_name": "AK-47 | Redline (Field-Tested)",
        "market_hash_name": "AK-47 | Redline (Field-Tested)",
        "type": "Classified Rifle",
        "icon_url": "iconhash",
        "commodity": 0,
        "tradable": 1,
        "marketable": 1,
    }
    data.update(overrides)
    return data


def make_asset(*, app_id=APP_ID, class_id=CLASS_ID, instance_id=INSTANCE_ID, asset_id="55555", context_id="2",
               **overrides) -> dict:
    """A listing ``asset`` sub-dict referencing the shared item identity."""
    data = {
        "appid": app_id,
        "classid": str(class_id),
        "instanceid": str(instance_id),
        "id": asset_id,
        "contextid": context_id,
        "amount": "1",
    }
    data.update(overrides)
    return data


def make_listing(*, listing_id="100200300", asset=None, status=MarketListingStatus.ACTIVE, **overrides) -> dict:
    """A single ``listings`` / ``listings_to_confirm`` entry."""
    data = {
        "listingid": listing_id,
        "time_created": 1700000000,
        "status": int(status),
        "active": 1,
        "asset": asset if asset is not None else make_asset(),
        "currencyid": 2001,  # Currency.USD (1) + 2000
        "price": 1000,
        "fee": 150,
        "converted_currencyid": 2001,
        "converted_price": 1000,
        "converted_fee": 150,
    }
    data.update(overrides)
    return data


def make_buy_order(*, order_id="900900", **overrides) -> dict:
    """A single ``buy_orders`` entry; includes a ``description`` by default."""
    data = {
        "buy_orderid": order_id,
        "price": 500,
        "quantity": 10,
        "quantity_remaining": 4,
        "description": make_description(),
    }
    data.update(overrides)
    return data


def make_mylistings(*, listings=None, listings_to_confirm=None, buy_orders=None, assets=None) -> dict:
    """A full ``/market/mylistings`` payload whose sections share the item identity."""
    if assets is None:
        assets = {str(APP_ID): {"2": {"55555": make_description()}}}
    if listings is None:
        listings = [make_listing()]
    if listings_to_confirm is None:
        listings_to_confirm = []
    if buy_orders is None:
        buy_orders = [make_buy_order()]
    return {
        "assets": assets,
        "listings": listings,
        "listings_to_confirm": listings_to_confirm,
        "buy_orders": buy_orders,
        "num_active_listings": len(listings),
    }


def build_descriptions_map(payload: dict) -> dict:
    """Run the real description parser to populate an ident-code -> ItemDescription map."""
    item_descriptions_map = {}
    MarketComponent._parse_descriptions_from_my_listings_or_market_history(payload, item_descriptions_map)
    return item_descriptions_map


@pytest.fixture
def descriptions_map() -> dict:
    """Map containing the shared item identity, for parsers that resolve descriptions."""
    return build_descriptions_map({"assets": {str(APP_ID): {"2": {"55555": make_description()}}}})


@pytest.fixture
def market_component() -> MarketComponent:
    """
    Minimal ``MarketComponent`` for instance-method parsers.

    ``_parse_my_listings`` only touches ``self._session.steam_id`` and the
    inherited ``_parse_asset_properties`` classmethod, so we bypass ``__init__``
    (which opens transport state) and set just the session.
    """
    component = object.__new__(MarketComponent)
    component._session = SimpleNamespace(steam_id=STEAM_ID)
    return component


# --- _create_item_descr ------------------------------------------------------


class TestCreateItemDescr:
    """Tests for ``EconMixin._create_item_descr``."""

    def test_parses_core_fields(self):
        """A complete description dict yields a fully populated ItemDescription."""
        descr = MarketComponent._create_item_descr(make_description())

        assert isinstance(descr, ItemDescription)
        assert descr.class_id == CLASS_ID
        assert descr.instance_id == INSTANCE_ID
        assert descr.app == App(APP_ID)
        assert descr.market_hash_name == "AK-47 | Redline (Field-Tested)"
        assert descr.icon_key == "iconhash"
        assert descr.id == IDENT_CODE

    def test_market_bucket_group_present(self):
        """Both bucket-group keys present -> a MarketBucketGroup is built."""
        descr = MarketComponent._create_item_descr(
            make_description(market_bucket_group_id="g1", market_bucket_group_name="Group One")
        )

        assert descr.market_bucket_group == MarketBucketGroup("g1", "Group One")

    def test_market_bucket_group_absent(self):
        """Bucket-group keys omitted (as Steam does) -> None, no KeyError (regression #141)."""
        descr = MarketComponent._create_item_descr(make_description())

        assert descr.market_bucket_group is None

    def test_instanceid_defaults_to_zero(self):
        """A missing ``instanceid`` defaults to 0 (search-style descriptions)."""
        data = make_description()
        del data["instanceid"]

        descr = MarketComponent._create_item_descr(data)

        assert descr.instance_id == 0

    def test_marketable_defaults_to_true(self):
        """A missing ``marketable`` defaults to True."""
        data = make_description()
        del data["marketable"]

        descr = MarketComponent._create_item_descr(data)

        assert descr.marketable is True


# --- _parse_descriptions_from_my_listings_or_market_history ------------------


class TestParseDescriptions:
    """Tests for ``MarketComponent._parse_descriptions_from_my_listings_or_market_history``."""

    def test_builds_map_from_assets(self):
        """Descriptions in ``assets`` are added to the map keyed by ident code."""
        item_descriptions_map = build_descriptions_map(
            {"assets": {str(APP_ID): {"2": {"55555": make_description()}}}}
        )

        assert set(item_descriptions_map) == {IDENT_CODE}
        assert isinstance(item_descriptions_map[IDENT_CODE], ItemDescription)

    def test_tolerates_null_assets(self):
        """``assets`` being null (Steam sends an empty list) does not crash.

        Steam merges the full description into each ``listings_to_confirm`` asset,
        which is where the description then comes from.
        """
        item_descriptions_map = build_descriptions_map(
            {"assets": None, "listings_to_confirm": [{"asset": make_description()}], "buy_orders": []}
        )

        assert IDENT_CODE in item_descriptions_map

    def test_skips_buy_order_without_description(self):
        """A buy order without a ``description`` is ignored (no map entry, no crash)."""
        order_without_descr = make_buy_order()
        del order_without_descr["description"]

        item_descriptions_map = build_descriptions_map({"assets": None, "buy_orders": [order_without_descr]})

        assert item_descriptions_map == {}

    def test_deduplicates_by_ident_code(self):
        """The same identity across sections collapses to a single map entry."""
        payload = {
            "assets": {str(APP_ID): {"2": {"55555": make_description()}}},
            "buy_orders": [make_buy_order()],
        }

        item_descriptions_map = build_descriptions_map(payload)

        assert list(item_descriptions_map) == [IDENT_CODE]


# --- _parse_buy_orders -------------------------------------------------------


class TestParseBuyOrders:
    """Tests for ``MarketComponent._parse_buy_orders``."""

    def test_parses_valid_order(self, descriptions_map):
        """A valid buy order is parsed with its fields and resolved description."""
        result = MarketComponent._parse_buy_orders([make_buy_order()], descriptions_map)

        assert len(result) == 1
        order = result[0]
        assert isinstance(order, BuyOrder)
        assert order.id == 900900
        assert order.price == 500
        assert order.quantity == 10
        assert order.quantity_remaining == 4
        assert order.item_description is descriptions_map[IDENT_CODE]

    def test_skips_order_with_missing_description_key(self, descriptions_map):
        """A buy order missing the ``description`` key is skipped (regression #142)."""
        broken = make_buy_order()
        del broken["description"]

        result = MarketComponent._parse_buy_orders([broken], descriptions_map)

        assert result == []

    def test_skips_order_with_none_description(self, descriptions_map):
        """A buy order whose ``description`` is null is skipped."""
        result = MarketComponent._parse_buy_orders([make_buy_order(description=None)], descriptions_map)

        assert result == []

    def test_mixed_orders_keep_only_valid(self, descriptions_map):
        """A mixed list yields only the parseable orders, in order."""
        broken = make_buy_order(order_id="111")
        del broken["description"]
        valid = make_buy_order(order_id="222")

        result = MarketComponent._parse_buy_orders([broken, valid], descriptions_map)

        assert [o.id for o in result] == [222]


# --- _parse_my_listings ------------------------------------------------------


class TestParseMyListings:
    """Tests for the instance method ``MarketComponent._parse_my_listings``."""

    def test_parses_listing_fields(self, market_component, descriptions_map):
        """A listing maps to a UserMarketListing with lister, status and timestamp."""
        result = market_component._parse_my_listings([make_listing()], descriptions_map)

        assert len(result) == 1
        listing = result[0]
        assert isinstance(listing, UserMarketListing)
        assert listing.id == 100200300
        assert listing.lister is STEAM_ID
        assert listing.created_at == datetime.fromtimestamp(1700000000, UTC)
        assert listing.status == MarketListingStatus.ACTIVE
        assert listing.active is True
        assert listing.item.market_id == 100200300
        assert listing.item.asset_id == 55555
        assert listing.item.description is descriptions_map[IDENT_CODE]

    def test_applies_currency_offset(self, market_component, descriptions_map):
        """Steam's ``currencyid`` is decoded by subtracting the 2000 offset."""
        result = market_component._parse_my_listings([make_listing()], descriptions_map)

        assert result[0].original.currency == Currency.USD
        assert result[0].original.price == 1000
        assert result[0].original.fee == 150

    def test_optional_fields_default(self, market_component, descriptions_map):
        """Omitted fee fields default to 0 and omitted unowned ids to None."""
        listing = make_listing()  # no steam_fee / publisher_fee / unowned_*

        result = market_component._parse_my_listings([listing], descriptions_map)

        assert result[0].original.steam_fee == 0
        assert result[0].original.publisher_fee == 0
        assert result[0].item.unowned_id is None
        assert result[0].item.unowned_context_id is None

    def test_parses_unowned_ids_when_present(self, market_component, descriptions_map):
        """When Steam includes unowned ids, they are parsed as ints."""
        asset = make_asset(unowned_id="42", unowned_contextid="2")

        result = market_component._parse_my_listings([make_listing(asset=asset)], descriptions_map)

        assert result[0].item.unowned_id == 42
        assert result[0].item.unowned_context_id == 2


# --- end-to-end (no network) -------------------------------------------------


class TestParseMyListingsEndToEnd:
    """The description map feeds the listing and buy-order parsers without gaps."""

    def test_full_payload_resolves_all_descriptions(self, market_component):
        """Building the map then parsing listings + buy orders resolves every lookup."""
        payload = make_mylistings(
            listings_to_confirm=[make_listing(listing_id="777", status=MarketListingStatus.NEED_CONFIRMATION)],
        )
        item_descriptions_map = build_descriptions_map(payload)

        active = market_component._parse_my_listings(payload["listings"], item_descriptions_map)
        to_confirm = market_component._parse_my_listings(payload["listings_to_confirm"], item_descriptions_map)
        buy_orders = MarketComponent._parse_buy_orders(payload["buy_orders"], item_descriptions_map)

        assert active[0].item.description is item_descriptions_map[IDENT_CODE]
        assert to_confirm[0].status == MarketListingStatus.NEED_CONFIRMATION
        assert buy_orders[0].item_description is item_descriptions_map[IDENT_CODE]
