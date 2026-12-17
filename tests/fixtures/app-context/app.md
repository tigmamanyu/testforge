# Acme Store

Acme Store is a small online shop used for local testing. It has a storefront
for shoppers and a vendor area where a vendor can manage their products. An
admin area lets an administrator review vendors and products.

## Roles

- **vendor**: signs in on `/login` and lands on `/vendor/dashboard`. From the
  dashboard a vendor can open the Add Product form at `/vendor/products/new`
  and submit a new product.
- **admin**: signs in on `/login` and lands on `/admin/dashboard`.

## Base URL and start page

- Base URL: `http://localhost:5173`
- Start page: `/login`

## Test accounts

- `vendor` - use the `{{VENDOR_USERNAME}}` and `{{VENDOR_PASSWORD}}`
  placeholders. This account owns the sample products.
- `admin` - use the `{{ADMIN_USERNAME}}` and `{{ADMIN_PASSWORD}}` placeholders.

Credentials are never written in these documents; they live in `.env` as
`SECRET_*` entries.

## Hard constraints

- Never trigger a real payment or place a real order.
- Never delete a product or an account that existed before the test run.
- Only navigate to hosts allowed by `config.yaml`.
- An added product must use a name starting with `Test product` so it is easy
  to recognise afterwards.
