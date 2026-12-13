# Tradeline Business

Install `tradeline_business` on Odoo 18. Open Tradeline Business as the Administrator account (base.user_admin) with invoice, contact, product, sales rep and archive read access. Record rules stay in force. Refresh after corrections to customer records.

## Review an industry

Select a sector to rank families. Click an account count for the company list. Use Evidence for company flags, saved industry, name matches and the customer record. Name suggestions are read-only. A saved value may come from manual entry, an import or an automated update. The field does not identify the author.

The default population includes companies flagged on a linked commercial partner or in the selected archive history. Possible businesses include individuals with an industry or a matching business name. Choose Include possible to see both. Unlinked archive IDs stay separate. Industry is the current partner value applied to the entire period. Suggestions and conflicts use the English and Arabic vocabulary in industry.py. Ambiguous names without a saved industry remain unclassified.

## Build an outreach list

Choose Companies and select iPhone only or iPhone, no Mac. Click the leading rep for all reps associated with an account. Export CSV includes every matching row, including rows on other pages. Date range and access define the available history. Selecting a single rep, product or source never changes the underlying buying pattern. Check before outreach includes uncertain accounts. Confirm the customer identity and inspect other branches before relying on a missing sale.

## Reconciliation

- Archive covers calendar 2025, open and paid customer invoices and credits only. Operating company markers follow the customer intelligence module. Branch-limited users require exact source team names. Original foreign currency amounts are excluded. Unlinked accounts and affected customers are held for review.
- Current Odoo covers 2026 onward, posted invoices and credit notes. Signed untaxed totals and negated product-line balances are in company currency. Credits reverse quantities. Net quantity sums line units without unit conversion.
- Amounts open the matching documents. Lines shows raw family, category, inferred family, matching basis and net amount. Product filters restrict totals to matching lines. Header differences appear as unallocated amounts.
- Rep reach counts classified sectors on invoices, including suggestions. Credits affect revenue but do not add reach. Missing reps are unranked. Matching names and unique codes link reps between periods. Check code reuse before relying on cross-period attribution.

## Verification

Run the Odoo test tag `/tradeline_business` on an isolated database, and run `node tradeline_business/tests/rankings.mjs` with Node 24. Before release, reconcile a known 2025 branch and a current month with accounting, confirm archive branch labels and sign conventions, check device and accessory samples and time the full report on a representative data volume.

## Beta overview and exports

The overview combines a monthly net sales chart, a product mix pie and the five highest revenue industries. Click a month, sector or pie slice to drill down. The pie uses only positive family totals. Credits remain in the net sales totals and rankings. Net sales per invoice divides net sales after credits by the number of distinct invoices.

Opportunity shortcuts preserve search and scope filters. The group counts allow switching between groups, so they ignore the active buying pattern. Repeat iPhone buyers have more than one distinct iPhone invoice. iPad prospects have positive iPad quantity, no Mac purchase and no active iPhone balance. Verify first holds iPhone buyers with missing or unresolved history.

Export Excel downloads a snapshot of the selected results via an authenticated POST. The workbook includes the chosen ranking, invoice evidence, company recommendations, rep reach and four Excel charts when data allows. The overview compares the net sales figure with the sum of exported lines. The workbook reflects the loaded browser selection and is not a signed accounting statement. Buying patterns, iPhone quantities and order counts span the loaded period even when the visible ranking is filtered. Use a narrower date range for exports exceeding Excel row limits.

## Classification review

Open Companies and expand a warning, or select Needs review. Check the linked documents with View invoices and credits. Open an invoice number to inspect the original. Choose Review industry to select an active Odoo industry, then confirm the update. To clear a false alarm, verify the existing value. Verified by staff filters decisions for the current company. Name changes and different saved industry IDs invalidate the displayed verification. A possible individual still requires a separate company-type check.

Only the Administrator account with customer write access can confirm or change a saved industry. The customer industry is shared across reporting periods. The log captures reviewer, timestamp, previous value and selection. Historical invoices and archive rows remain unchanged. A customer or review change while the editor is open requires a refresh. Unlinked records must be linked before editing.
