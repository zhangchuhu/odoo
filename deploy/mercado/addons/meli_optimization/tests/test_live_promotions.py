from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from ..domain.activity_ads import classify_promotions
from ..models.live_promotions import DISCOUNT, LivePromotions


class LivePromotionContract(TestCase):
    def setUp(self):
        self.shop = SimpleNamespace(site="MLM", marketplace_seller_id="7")
        self.operation = SimpleNamespace(
            offer=dict(price="24", start_date="2026-12-05", finish_date="2026-12-08"),
            receipt="offer-1",
        )
        audit = Mock()
        audit.sudo.return_value.browse.return_value = self.operation
        self.adapter = LivePromotions({"meli.optimization.activity.operation": audit})
        self.discount = dict(
            type=DISCOUNT,
            status="pending",
            currency_id="USD",
            price=24,
            start_date="2026-12-05T06:00:00Z",
            finish_date="2026-12-09T05:59:59Z",
            offer_id="offer-1",
        )

    def test_candidate_with_existing_offer_is_not_actionable(self):
        for kind, target in [("DEAL", "P-MLM1"), (DISCOUNT, DISCOUNT)]:
            with self.subTest(kind=kind):
                row = dict(
                    type=kind,
                    promotion_id=target,
                    source="item",
                    scope="item",
                    action_target=target,
                    status="candidate",
                    offer_id="offer-1",
                    actionable=True,
                )
                groups = classify_promotions([row])
                self.assertFalse(groups["eligible"])
                self.assertFalse(groups["unknown"][0]["actionable"])
                with (
                    patch.object(self.adapter, "_listing"),
                    patch.object(self.adapter, "_item_rows", return_value=[row]),
                    patch.object(self.adapter, "_request") as request,
                ):
                    self.assertFalse(self.adapter.candidate(self.shop, "MLM1", target))
                    request.assert_not_called()
                row.pop("offer_id")
                self.assertTrue(classify_promotions([row])["eligible"][0]["actionable"])

    def test_listing_price_submission(self):
        with patch.object(
            self.adapter, "_request", return_value=("ok", {"offer_id": "offer-1"})
        ) as request:
            self.assertEqual(
                self.adapter.submit(
                    self.shop, "MLM1", DISCOUNT, 1, self.operation.offer
                ),
                ("ok", "offer-1"),
            )
            self.assertEqual(
                request.call_args.kwargs["body"],
                dict(
                    deal_price=24,
                    promotion_type=DISCOUNT,
                    start_date="2026-12-05T00:00:00",
                    finish_date="2026-12-08T23:59:59",
                ),
            )
            self.adapter.submit(self.shop, "MLM1", "P-MLM1", 1, dict(price="24"))
            self.assertEqual(
                request.call_args.kwargs["body"],
                dict(deal_price=24, promotion_type="DEAL", promotion_id="P-MLM1"),
            )
            self.assertEqual(
                request.call_args.args[1:],
                ("/marketplace/seller-promotions/items/MLM1", [("user_id", "7")]),
            )

    def test_verified_discount_terms(self):
        with (
            patch.object(self.adapter, "_listing", return_value={"currency_id": "USD"}),
            patch.object(self.adapter, "_item_rows") as rows,
        ):
            for changes, expected in [
                ({}, "confirmed"),
                ({"status": "programmed"}, "confirmed"),
                ({"offer_id": "unrelated"}, "unknown"),
                ({"price": 25}, "unknown"),
                ({"currency_id": "MXN"}, "unknown"),
                ({"start_date": "2026-12-06T06:00:00Z"}, "unknown"),
                ({"finish_date": None}, "unknown"),
                ({"seller_id": "elsewhere"}, "unknown"),
            ]:
                with self.subTest(changes=changes):
                    rows.return_value = [dict(self.discount, **changes)]
                    self.assertEqual(
                        self.adapter.readback(self.shop, "MLM1", DISCOUNT, 1), expected
                    )
            rows.return_value = [self.discount, self.discount]
            self.assertEqual(
                self.adapter.readback(self.shop, "MLM1", DISCOUNT, 1), "unknown"
            )

    def test_verified_deal_currency(self):
        with (
            patch.object(self.adapter, "_listing", return_value={"currency_id": "USD"}),
            patch.object(
                self.adapter,
                "_item_rows",
                return_value=[dict(type="DEAL", promotion_id="p", status="started")],
            ),
            patch.object(self.adapter, "_detail") as detail,
        ):
            for currency, expected in [
                ("USD", "confirmed"),
                ("MXN", "unknown"),
                (None, "unknown"),
            ]:
                detail.return_value = dict(currency_id=currency, price=24)
                self.assertEqual(
                    self.adapter.readback(self.shop, "MLM1", "p", 1), expected
                )
