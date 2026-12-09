-- AR ageing: open invoice balances bucketed by days past due, as of :as_of
WITH paid AS (SELECT invoice_id, SUM(amount_paise) AS paid FROM payments GROUP BY invoice_id),
open_inv AS (
    SELECT i.invoice_no, c.code AS customer, i.due_date,
           i.amount_paise - COALESCE(p.paid, 0) AS balance,
           CAST(julianday(:as_of) - julianday(i.due_date) AS INTEGER) AS days_past_due
    FROM invoices i
    JOIN sales_orders o ON o.id = i.order_id
    JOIN customers c ON c.id = o.customer_id
    LEFT JOIN paid p ON p.invoice_id = i.id
    WHERE o.status IN ('invoiced', 'partially_paid') AND i.amount_paise - COALESCE(p.paid, 0) > 0
)
SELECT CASE WHEN days_past_due <= 0 THEN '1. Current'
            WHEN days_past_due <= 30 THEN '2. 1-30'
            WHEN days_past_due <= 60 THEN '3. 31-60'
            WHEN days_past_due <= 90 THEN '4. 61-90'
            ELSE '5. 90+' END AS bucket,
       COUNT(*) AS invoices,
       ROUND(SUM(balance) / 100.0, 2) AS balance_inr
FROM open_inv
GROUP BY bucket
ORDER BY bucket;
