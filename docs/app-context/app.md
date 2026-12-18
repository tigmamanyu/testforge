# Acme Store

Acme Store is a small demonstration online shop used for local and staging
testing. Shoppers browse a storefront, vendors manage their own products, and
administrators review vendors and products. The app is a client-side web
application; no real orders are fulfilled.

## Roles

- **vendor**: signs in on `/login` and works from `/vendor/dashboard`, where
  they can open the Add Product form at `/vendor/products/new`.
- **admin**: signs in on `/login` and reviews vendors and products from `/admin`.

## Base URL and start page

- Base URL: `http://localhost:5173` (configured in `config.yaml`)
- Start page: `/login`

## App structure

- `/login` - shared sign-in page for vendors and administrators.
- `/vendor/dashboard` - vendor home page.
- `/vendor/products/new` - form for adding a product (name, SKU, price).
- `/vendor/products` - list of the vendor's products after creation.
- `/admin` - administrator dashboard; `/admin/vendors` lists vendors.

## Test accounts

Use the account names below. The real credentials live only in `.env` as
`SECRET_*` values and are referenced by placeholders in these documents and in
`config.yaml`.

- `vendor`: username `{{VENDOR_USERNAME}}`, password `{{VENDOR_PASSWORD}}`.
  This account owns the sample products and can add new products.
- `admin`: username `{{ADMIN_USERNAME}}`, password `{{ADMIN_PASSWORD}}`.
  This account can view the vendor and product lists but cannot edit products.

## Hard constraints

- Never trigger a real payment or place a real order.
- Never delete shared data, including existing products, vendors or accounts.
- Only navigate to hosts allowed by `config.yaml`.
- Give any product created by a test a name starting with `Test product` so it
  can be recognised and cleaned up safely.
