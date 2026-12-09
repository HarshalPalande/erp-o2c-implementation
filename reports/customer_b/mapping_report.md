# AI-assisted field mapping report

Deterministic offline model (name TF-IDF/difflib + value profiling). Review threshold 0.65. LLM hook: skipped (no key). Columns flagged for human review: **7** (still pending: 0, confirmed by reviewer: 7).

## legacy_customers.csv -> `customers` (entity confidence 0.811)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `Party Code` | `code` | 0.691 | 0.437 | 1.0 | code | auto | C001, C002, C003 |
| `Party Name` | `name` | 0.794 | 0.626 | 1.0 | text | auto | AURANGABAD MART 5, Aurangabad Agencies 20, Aurangabad Distributors 10 |
| `Credit Limit (Rs)` | `credit_limit` | 0.949 | 0.908 | 1.0 | money | auto | 1000000.00, 1500000.00, 300000.00 |

## legacy_order_lines.csv -> `order_lines` (entity confidence 0.622)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `Doc No` | `order_no` | 0.637 | 0.339 | 1.0 | code | reviewed | ORD-10001, ORD-10002, ORD-10003 |
| `Material No` | `sku` | 0.56 | 0.201 | 1.0 | code | reviewed | P-1001, P-1002, P-1003 |
| `Order Qty` | `qty` | 0.724 | 0.498 | 1.0 | int | auto | -3, 1, 10 |
| `Rate` | `unit_price` | 0.567 | 0.213 | 1.0 | money | reviewed | 100.00, 1081.93, 1107.95 |

## legacy_orders.csv -> `orders` (entity confidence 0.702)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `Doc No` | `order_no` | 0.643 | 0.352 | 1.0 | code | reviewed | ORD-10001, ORD-10002, ORD-10003 |
| `Party Code` | `customer_code` | 0.595 | 0.263 | 1.0 | code | reviewed | C001, C002, C003 |
| `Doc Date` | `order_date` | 0.728 | 0.506 | 1.0 | date | auto | 00-00-0000, 01-Nov-2026, 01/03/2025 |
| `Doc Status` | `status` | 0.919 | 0.853 | 1.0 | status | auto | CANCELLED, Cancelled, INVOICED |
| `Net Value` | `total` | 0.658 | 0.377 | 1.0 | money | auto | #VALUE!, --, 100352.90 |
| `Receipt Date` | `paid_date` | 0.67 | 0.401 | 1.0 | date | auto | 2025-01-12, 2025-01-30, 2025-02-01 |

## legacy_products.csv -> `products` (entity confidence 0.582)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `Material No` | `sku` | 0.552 | 0.186 | 1.0 | code | reviewed | P-1001, P-1002, P-1003 |
| `Material Description` | `name` | 0.673 | 0.406 | 1.0 | text | auto | Atta 10kg, Basmati Rice 25kg, Besan 30kg |
| `Std Rate` | `unit_price` | 0.522 | 0.13 | 1.0 | money | reviewed | 1081.93, 2206.12, 2634.04 |

