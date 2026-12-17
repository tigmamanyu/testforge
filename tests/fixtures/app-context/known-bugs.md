# Known bugs and quirks

## Flaky areas

- The product list on `/vendor/products` can take a second to refresh after a
  new product is created; wait for the product name to appear instead of
  asserting immediately.
- The admin vendor search box occasionally loses focus after a page refresh.

## Do not test

- Do not test the real checkout payment step. It is disabled in the test
  environment and must never be triggered.
- Do not test password reset emails; no mail service runs locally.
