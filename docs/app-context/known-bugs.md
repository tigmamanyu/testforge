# Known bugs and quirks

## Known bugs and flaky areas

- The product list on `/vendor/products` can take a second to refresh after a
  new product is created; wait for the product name to appear instead of
  asserting immediately.
- The admin vendor search box occasionally loses focus after a page refresh,
  which can hide the expected vendor rows.

## Do not test

- Do not submit real payments or place real orders; the payment step is
  disabled in this test environment and must never be triggered.
- Do not test password-reset emails; no mail service runs locally.
