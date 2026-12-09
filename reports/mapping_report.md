# AI-assisted field mapping report

Deterministic offline model (name TF-IDF/difflib + value profiling). Review threshold 0.65. LLM hook: skipped (no key). Columns flagged for human review: **3** (still pending: 0, confirmed by reviewer: 3).

## legacy_customers.csv -> `customers` (entity confidence 0.85)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `CUST_NO` | `code` | 0.734 | 0.516 | 1.0 | code | auto | C001, C002, C003 |
| `CUSTOMER_NM` | `name` | 0.867 | 0.758 | 1.0 | text | auto | AURANGABAD MART 5, Aurangabad Agencies 20, Aurangabad Distributors 10 |
| `CR_LMT_INR` | `credit_limit` | 0.949 | 0.908 | 1.0 | money | auto | 1000000.00, 1500000.00, 300000.00 |

## legacy_order_lines.csv -> `order_lines` (entity confidence 0.771)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `SO_NUMBER` | `order_no` | 0.789 | 0.616 | 1.0 | code | auto | ORD-10001, ORD-10002, ORD-10003 |
| `ITEM_CD` | `sku` | 0.611 | 0.292 | 1.0 | code | reviewed | P-1001, P-1002, P-1003 |
| `QTY_ORD` | `qty` | 0.758 | 0.561 | 1.0 | int | auto | -3, 1, 10 |
| `UNIT_PRC` | `unit_price` | 0.926 | 0.865 | 1.0 | money | auto | 100.00, 1081.93, 1107.95 |

## legacy_orders.csv -> `orders` (entity confidence 0.83)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `SO_NUMBER` | `order_no` | 0.794 | 0.625 | 1.0 | code | auto | ORD-10001, ORD-10002, ORD-10003 |
| `CUST_NO` | `customer_code` | 0.771 | 0.584 | 1.0 | code | auto | C001, C002, C003 |
| `ORD_DT` | `order_date` | 1.0 | 1.0 | 1.0 | date | auto | 00-00-0000, 01-Nov-2026, 01/03/2025 |
| `ORD_STATUS` | `status` | 0.957 | 0.922 | 1.0 | status | auto | CANCELLED, Cancelled, INVOICED |
| `ORD_AMT` | `total` | 0.649 | 0.362 | 1.0 | money | reviewed | #VALUE!, --, 100352.90 |
| `PYMT_DT` | `paid_date` | 0.808 | 0.651 | 1.0 | date | auto | 2025-01-12, 2025-01-30, 2025-02-01 |

## legacy_products.csv -> `products` (entity confidence 0.7)

| Legacy column | Target field | Confidence | Name | Profile | Detected type | Status | Examples |
|---|---|---|---|---|---|---|---|
| `ITEM_CD` | `sku` | 0.601 | 0.275 | 1.0 | code | reviewed | P-1001, P-1002, P-1003 |
| `ITEM_DESC` | `name` | 0.709 | 0.471 | 1.0 | text | auto | Atta 10kg, Basmati Rice 25kg, Besan 30kg |
| `LIST_PRC` | `unit_price` | 0.788 | 0.615 | 1.0 | money | auto | 1081.93, 2206.12, 2634.04 |

