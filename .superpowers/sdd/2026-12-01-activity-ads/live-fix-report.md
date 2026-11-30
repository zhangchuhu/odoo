# Item promotion array handling

The Global Selling v2 listing endpoint returns the associated promotions as a bare array. The existing BFF checks listing ownership and supplies the local seller ID and version header. The reader now accepts a valid array, including an empty one, and binds observations to the requested listing. Nonempty promotion IDs are preserved and conflicts fail validation. Seller pagination still requires explicit offset and total evidence. [Mercado Libre contract](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs/manage-promotions-gs)

Candidate rows retain unknown variation scope. Seller catalog entries do not confer eligibility. The regression covers the same promotion in both responses and verifies that a candidate zero price and a catalog price never become a listing offer price.

Verification passed for five domain tests, 77 Node tests and the isolated Odoo HTTP and Chrome suite. The Odoo log is /tmp/activity-array-odoo.log. Verification used local fixtures and a disposable database. Production acceptance is pending deployment.

Review follow-up restricted v2 completeness to bare arrays and rejected non-string, whitespace-padded, and conflicting promotion identifiers. An unexpected paginated item wrapper yields no trusted rows and an incomplete observation. Regression tests cover a wrapped empty result and a started offer with a boolean promotion ID. All seven domain tests, 77 Node tests, and 219 isolated Odoo HTTP and Chrome tests passed. The suite log is /tmp/activity-array-review-odoo.log.
