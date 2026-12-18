# Acme Store features

Each `## ` heading starts one feature. Inside a feature, a rule is a list item
that starts with a stable uppercase ID followed by `: `, for example
`- VENDOR-ADD-4: Clicking "Add Product" opens /vendor/products/new.` IDs must
be unique across this file. An optional `Tags: ...` line sets the feature tags.

## Login and accounts

Tags: auth, login

A vendor or administrator signs in at `/login`.

Flow:

1. Open `/login`.
2. Enter the email and password for the role being tested.
3. Click "Sign in".
4. Confirm the role lands on its own dashboard.

Expected outcomes:

- A vendor reaches `/vendor/dashboard`; an administrator reaches `/admin`.
- Invalid credentials show "Invalid email or password" and stay on `/login`.

Edge cases:

- Submitting with an empty password is blocked before any sign-in request.

Rules:

- AUTH-LOGIN-1: A valid vendor login lands on `/vendor/dashboard`, and a valid admin login lands on `/admin`.
- AUTH-LOGIN-2: An invalid password shows "Invalid email or password" and keeps the user on `/login`.
- AUTH-LOGIN-3: Submitting `/login` with an empty password is blocked by browser validation and sends no login request.

## Vendor adds a product

Tags: vendor, products

A signed-in vendor adds a product from the vendor dashboard.

Flow:

1. Open `/login` and sign in as the `vendor` account.
2. Confirm the URL is `/vendor/dashboard`.
3. Click "Add Product" and confirm the URL is `/vendor/products/new`.
4. Fill in the product name, SKU and price, then click "Create Product".
5. Confirm the new product appears in `/vendor/products`.

Expected outcomes:

- A valid product is created and listed on `/vendor/products`.
- The form keeps the vendor on `/vendor/products/new` when validation fails.

Edge cases:

- An empty product name is rejected and sends no request to `/vendor/products`.
- A price of zero or below is rejected with a validation message.

Rules:

- VENDOR-ADD-1: After a successful login, the vendor lands on `/vendor/dashboard`.
- VENDOR-ADD-2: A product with an empty name is rejected with a browser validation message and sends no request to `/vendor/products`.
- VENDOR-ADD-4: Clicking "Add Product" opens `/vendor/products/new`.
- VENDOR-ADD-5: A valid product with a name, SKU and positive price is created and appears in `/vendor/products`.
- VENDOR-ADD-6: A product price of zero or a negative number is rejected with a validation message.

## Admin reviews vendors

Tags: admin, vendors

An administrator views the vendor list and cannot alter product data.

Flow:

1. Open `/login` and sign in as the `admin` account.
2. Confirm the URL is `/admin`.
3. Open the "Vendors" list at `/admin/vendors`.

Expected outcomes:

- Each existing vendor is shown with its name.

Edge cases:

- A vendor account trying to open `/admin` is denied.

Rules:

- ADMIN-VENDOR-1: After a successful login, the admin lands on `/admin`.
- ADMIN-VENDOR-2: The admin can open `/admin/vendors` and see each vendor name.
- ADMIN-VENDOR-3: A vendor account trying to open `/admin` is denied and does not see the admin page.

## Checkout summary (payment disabled)

Tags: checkout, payments

The checkout page previews an order summary. Payment is disabled in this test
environment and must not be submitted.

Flow:

1. Add an item to the cart as a shopper.
2. Open `/checkout` and review the order summary.
3. Stop before any payment action is clicked.

Expected outcomes:

- The checkout page shows the item and total before payment.

Do not test:

- Do not submit a payment or place a real order.

Rules:

- CHECKOUT-PAY-1: The checkout page shows the order summary and total before any payment is attempted.
