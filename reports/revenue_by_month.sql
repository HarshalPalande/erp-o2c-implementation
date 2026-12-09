-- Invoiced revenue and cash collected by month (cancelled orders never invoice)
WITH inv AS (SELECT strftime('%Y-%m', invoice_date) AS month, SUM(amount_paise) AS invoiced, COUNT(*) AS invoices
             FROM invoices WHERE invoice_date <= :as_of GROUP BY month),
cash AS (SELECT strftime('%Y-%m', paid_at) AS month, SUM(amount_paise) AS collected
         FROM payments WHERE paid_at <= :as_of GROUP BY month)
SELECT inv.month, inv.invoices,
       ROUND(inv.invoiced / 100.0, 2) AS invoiced_inr,
       ROUND(COALESCE(cash.collected, 0) / 100.0, 2) AS collected_inr
FROM inv LEFT JOIN cash ON cash.month = inv.month
ORDER BY inv.month;
