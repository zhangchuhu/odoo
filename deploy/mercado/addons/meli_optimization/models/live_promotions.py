"""Mercado Global Selling listing-price enrollment for an authorized local listing."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from zoneinfo import ZoneInfo

from odoo.addons.meli_platform_adapter import transport
from ..domain.activity_ads import candidate_without_offer, promotion_page
from ..domain.screening import SITE_ZONES

ROOT = "/marketplace/seller-promotions"
DISCOUNT = "PRICE_DISCOUNT"


def applicable(row):
    return row.get("type") in ("DEAL", DISCOUNT) and not any(
        k in row for k in ("variation_id", "variation_ids", "user_product_id")
    )


def target_of(row):
    return DISCOUNT if row["type"] == DISCOUNT else row.get("promotion_id")


class LivePromotions:
    def __init__(self, env):
        self.env = env

    def _request(self, shop, path, query=(), *, body=None, array=False):
        response = transport.send(
            "POST" if body is not None else "GET",
            path,
            token=shop._token(),
            query=query,
            extra_headers={"version": "v2"},
            body=json.dumps(body).encode() if body is not None else b"",
            content_type="application/json" if body is not None else None,
        )
        try:
            if not 200 <= response.status < 300:
                if body is not None and response.status in (400, 401, 403, 404, 422):
                    return "rejected", {}
                raise ValueError("平台查询或提交结果未确认")
            return "ok", response.peek_json_array() if array else response.json()
        finally:
            response.close()

    def _listing(self, shop, item):
        _, listing = self._request(shop, "/marketplace/items/" + item)
        if (
            listing.get("id") != item
            or listing.get("site_id") != shop.site
            or str(listing.get("seller_id")) != str(shop.marketplace_seller_id)
        ):
            raise ValueError("商品归属不匹配")
        return listing

    def _item_rows(self, shop, item):
        _, rows = self._request(
            shop,
            ROOT + "/items/" + item,
            [("user_id", shop.marketplace_seller_id)],
            array=True,
        )
        parsed, complete = promotion_page(rows, item_v2=True)
        if not complete:
            raise ValueError("活动资格清单不完整")
        return parsed

    def _one(self, rows, target, item, shop):
        matches = [
            r
            for r in rows
            if applicable(r)
            and target_of(r) == target
            and r.get("item_id", item) == item
            and r.get("site_id", shop.site) == shop.site
            and str(r.get("seller_id", shop.marketplace_seller_id))
            == str(shop.marketplace_seller_id)
        ]
        return matches[0] if len(matches) == 1 else {}

    def _detail(self, shop, item, target, status):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
            return {}
        _, page = self._request(
            shop,
            ROOT + "/promotions/" + target + "/items",
            [
                ("user_id", shop.marketplace_seller_id),
                ("promotion_type", "DEAL"),
                ("item_id", item),
                ("status", status),
            ],
        )
        paging = page.get("paging") or {}
        rows = page.get("results") or []
        if paging.get("total") == 1 and paging.get("offset") == 0 and len(rows) == 1:
            row = rows[0]
            if (
                row.get("id") == item
                and row.get("status") == status
                and row.get("site_id", shop.site) == shop.site
                and str(row.get("seller_id", shop.marketplace_seller_id))
                == str(shop.marketplace_seller_id)
                and not any(
                    k in row
                    for k in ("variation_id", "variation_ids", "user_product_id")
                )
            ):
                return row
        return {}

    def candidate(self, shop, item, target):
        listing = self._listing(shop, item)
        event = self._one(self._item_rows(shop, item), target, item, shop)
        if not event or (
            event["status"] == "candidate" and not candidate_without_offer(event)
        ):
            return {}
        _, model = self._request(
            shop, ROOT + "/users/" + str(shop.marketplace_seller_id) + "/pricing-model"
        )
        currency = listing.get("currency_id")
        cur = self.env["res.currency"].search([("name", "=", currency)], limit=1)
        if not cur or model.get("pricing_model") != "listing_price":
            return {}
        row = dict(
            id=target,
            site_id=shop.site,
            item_id=item,
            seller_id=shop.marketplace_seller_id,
            scope="item",
            pricing_model="listing_price",
            field="price",
            type=event["type"],
            status=(
                "eligible"
                if event["status"] == "candidate" and listing.get("status") == "active"
                else "joined"
                if event["status"] in ("pending", "started", "programmed")
                else "unknown"
            ),
            name=event.get("name"),
            stock=listing.get("available_quantity"),
            precision=cur.decimal_places,
            currency=currency,
            current_price=listing.get("price"),
            revision="item-v2",
        )
        if row["status"] != "eligible":
            return row
        if target == DISCOUNT:
            reference = Decimal(str(row["current_price"]))
            cent = Decimal(1).scaleb(-cur.decimal_places)
            row.update(
                reference_price=float(reference),
                minimum=str(
                    (reference * Decimal(".20")).quantize(cent, rounding=ROUND_CEILING)
                ),
                maximum=str(
                    (reference * Decimal(".95")).quantize(cent, rounding=ROUND_FLOOR)
                ),
                requires_dates=True,
            )
        else:
            detail = self._detail(shop, item, target, "candidate")
            _, campaign = self._request(
                shop,
                ROOT + "/promotions/" + target,
                [("user_id", shop.marketplace_seller_id), ("promotion_type", "DEAL")],
            )
            if (
                campaign.get("id") != target
                or campaign.get("type") != "DEAL"
                or detail.get("currency_id") != currency
                or not campaign.get("deadline_date")
            ):
                return {}
            deadline = datetime.fromisoformat(campaign["deadline_date"])
            if deadline.tzinfo is None:
                return {}
            row.update(
                minimum=detail.get("min_discounted_price"),
                maximum=detail.get("max_discounted_price"),
                suggestion=detail.get("suggested_discounted_price"),
                reference_price=detail.get("original_price"),
                deadline=deadline.astimezone(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            )
        return row

    def submit(self, shop, item, target, operation_id, offer):
        body = dict(
            deal_price=float(offer["price"]),
            promotion_type=DISCOUNT if target == DISCOUNT else "DEAL",
        )
        if target == DISCOUNT:
            body.update(
                start_date=offer["start_date"] + "T00:00:00",
                finish_date=offer["finish_date"] + "T23:59:59",
            )
        else:
            body["promotion_id"] = target
        status, result = self._request(
            shop,
            ROOT + "/items/" + item,
            [("user_id", shop.marketplace_seller_id)],
            body=body,
        )
        return status, result.get("offer_id")

    def readback(self, shop, item, target, operation_id):
        listing = self._listing(shop, item)
        row = self._one(self._item_rows(shop, item), target, item, shop)
        if row.get("status") not in ("started", "pending", "programmed"):
            return "unknown"
        operation = (
            self.env["meli.optimization.activity.operation"].sudo().browse(operation_id)
        )
        if target == DISCOUNT:
            detail = row
            for field in ("start_date", "finish_date"):
                if not detail.get(field):
                    return "unknown"
                actual = datetime.fromisoformat(detail[field])
                if actual.tzinfo:
                    actual = actual.astimezone(ZoneInfo(SITE_ZONES[shop.site]))
                if actual.date().isoformat() != operation.offer[field]:
                    return "unknown"
        else:
            detail = self._detail(shop, item, target, row["status"])
        if (
            operation.receipt
            and detail.get("offer_id")
            and detail["offer_id"] != operation.receipt
        ):
            return "unknown"
        if (
            detail.get("currency_id") == listing.get("currency_id")
            and listing.get("currency_id")
            and detail.get("price") is not None
            and Decimal(str(detail["price"])) == Decimal(operation.offer["price"])
        ):
            return "confirmed"
        return "unknown"
