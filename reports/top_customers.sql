-- Top 10 customers by invoiced revenue, with open balance and credit utilisation
WITH paid AS (SELECT invoice_id, SUM(amount_paise) AS paid FROM payments GROUP BY invoice_id)
SELECT c.code, c.name,
       COUNT(i.id) AS invoices,
       ROUND(SUM(i.amount_paise) / 100.0, 2) AS revenue_inr,
       ROUND(SUM(CASE WHEN o.status IN ('invoiced', 'partially_paid') THEN i.amount_paise - COALESCE(p.paid, 0) ELSE 0 END) / 100.0, 2) AS open_balance_inr,
       ROUND(100.0 * SUM(CASE WHEN o.status IN ('invoiced', 'partially_paid') THEN i.amount_paise - COALESCE(p.paid, 0) ELSE 0 END)
             / NULLIF(c.credit_limit_paise, 0), 1) AS credit_used_pct
FROM customers c
JOIN sales_orders o ON o.customer_id = c.id
JOIN invoices i ON i.order_id = o.id
LEFT JOIN paid p ON p.invoice_id = i.id
WHERE i.invoice_date <= :as_of
GROUP BY c.id
ORDER BY revenue_inr DESC
LIMIT 10;
