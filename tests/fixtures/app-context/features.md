# Features

Product behaviour for Acme Store. Each `## ` section is one feature.

## Vendor adds a product

Tags: Vendor, Products, vendor

A signed-in vendor can add a product from the vendor dashboard.

Flow:

1. Open `/login` and sign in as the `vendor` account.
2. Confirm the URL is `/vendor/dashboard`.
3. Click "Add Product" and confirm `/vendor/products/new`.
4. Fill in product name, SKU and price, then click "Create Product".
5. Confirm the vendor is taken to `/vendor/products`.

Edge cases:

- A product with an empty required field is not submitted.
- A negative or zero price is rejected with a validation message.

Rules:

- VENDOR-ADD-1: After a successful login, the vendor lands on `/vendor/dashboard`.
- **VENDOR-ADD-4**: Clicking "Add Product" opens `/vendor/products/new`.
- VENDOR-ADD-7 — Submitting the form with a required field empty shows the browser validation message and sends no request to `/vendor/products`.
- VENDOR-ADD-8: A successfully created product appears in `/vendor/products`.

## Admin reviews vendors

Tags: Admin, Vendors

An administrator can see the list of vendors and open a vendor's details.

Flow:

1. Open `/login` and sign in as the `admin` account.
2. Confirm the URL is `/admin/dashboard`.
3. Open the "Vendors" list.

Edge cases:

- A non-admin account cannot open `/admin/dashboard`.

Rules:

- ADMIN-VENDOR-1: After a successful login, the admin lands on `/admin/dashboard`.
- ADMIN-VENDOR-2: The admin can open `/admin/vendors` and see each vendor name.
- ADMIN-VENDOR-3: A vendor account trying to open `/admin/dashboard` is denied.
