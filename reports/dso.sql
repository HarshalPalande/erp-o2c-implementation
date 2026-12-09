-- Days Sales Outstanding (90-day window): open AR / invoiced revenue in window * 90
WITH paid AS (SELECT invoice_id, SUM(amount_paise) AS paid FROM payments WHERE paid_at <= :as_of GROUP BY invoice_id),
ar AS (SELECT COALESCE(SUM(i.amount_paise - COALESCE(p.paid, 0)), 0) AS open_ar
       FROM invoices i JOIN sales_orders o ON o.id = i.order_id LEFT JOIN paid p ON p.invoice_id = i.id
       WHERE o.status IN ('invoiced', 'partially_paid', 'paid') AND i.invoice_date <= :as_of),
rev AS (SELECT COALESCE(SUM(amount_paise), 0) AS revenue FROM invoices
        WHERE invoice_date > date(:as_of, '-90 days') AND invoice_date <= :as_of)
SELECT ROUND(ar.open_ar / 100.0, 2) AS open_ar_inr,
       ROUND(rev.revenue / 100.0, 2) AS revenue_90d_inr,
       ROUND(90.0 * ar.open_ar / NULLIF(rev.revenue, 0), 1) AS dso_days
FROM ar, rev;
