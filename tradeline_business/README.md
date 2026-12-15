# Tradeline Business

Install `tradeline_business` on Odoo 18. Open Tradeline Business as the Administrator account (base.user_admin) with invoice, contact, product, sales rep and archive read access. Record rules stay in force. Refresh after corrections to customer records.

## Open and return to a report

Choose This month, 3 months (current month plus two previous months), or Since 2025. Refresh applies custom dates and fetches a new report. Monthly chart comparisons use two complete calendar months and require a positive prior month. Amber points are partial months. The mobile month picker opens matching invoices.

Selecting an industry shows its products. Back restores the previous filters and position. The Administrator’s default company report is prepared every ten minutes with the Administrator’s own access. Opening the dashboard and selecting Since 2025 can use this private report for up to fifteen minutes. The timestamp and saved view label indicate when it was prepared. A scope mismatch, manual review or expired snapshot forces a live read. Refresh and custom dates always query invoices. A live report can be reused for five minutes within its own tab. Returning checks administrator access and company and branch scope. Opening a contact skips reuse so that edits appear on return. Use Refresh for newer invoices.

## Compare rankings

All rankings opens the sales rep, industry and company tables together. The same filters apply to all three. Each table has independent ranking controls. Expand the summaries eight entries at a time or open a full table. Select a sales amount to see matching documents, or a company count to see the accounts. Remove a selection chip or use Reset to return to the complete scope.

## Review an industry

The default Companies view uses invoice customer type. The 2025 value comes from `source_partner_type`. Odoo stores `company_type` as a related field on the billing contact, so it can change. Explicit individual documents are excluded from business sales even if their parent is a company. A missing type falls back to the commercial customer. Possible businesses shows excluded documents with company signals. Type conflicts pause exclusive buying recommendations.

Rankings use the latest applicable Administrator decision or the local bilingual classifier. It checks whole names against a local directory of public sources, then activity terms, brands and broad descriptions. The 2025 review accepted 99 sourced names and held 59 for manual review. A held name stays unclassified even when an alias suggests an industry. Multiple conflicting directory matches stay open for research. Public sources are linked in the company evidence and exported as text in Excel and CSV. A public brand reference describes the business and does not prove the invoice belongs to it. No customer data is sent to an AI provider. Unknown or conflicting evidence remains open for research. Odoo industry comes exclusively from active contact tags. The legacy Industry field is ignored. Match includes normalized synonyms. Missing in Odoo applies even when Tradeline also needs research. Classification and comparison filters can overlap.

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

Select a comparison to expand the evidence. Invoices opens matching documents. Original opens the full Odoo record. Products and ranking totals can represent a subset of the invoice lines.

Correct Tradeline records an Administrator decision for the commercial customer in this operating company. Save for Tradeline only leaves the Odoo customer unchanged. A later industry tag change appears as a discrepancy and the local decision continues to drive rankings. A customer rename invalidates that decision. Choose Unclassified to manually classify companies. Saving removes them from the queue. Unlinked archive accounts support local decisions scoped to the original archive customer key. They cannot update an Odoo contact.

Update Odoo tags previews removals and additions. It preserves unrelated and equivalent tags and asks before creating a new tag. History records reviewer, time, previous Odoo value and chosen sector. These changes apply across report periods. Invoices and archive rows stay unchanged.

## December 2026 account review

For Tradeline business accounts, the backend matches the customer key and normalized
billing name against a server-side review file. A changed name or different ID falls
back to ordinary classification. Existing administrator decisions take priority.
Both proposed and tentative industries count toward sales and industry reach.
Tentative accounts keep an amber review label. Recognized contact tags are compared
against the Tradeline industry without consulting the legacy Industry field. Conflicting tags
are flagged. A sole recognized tag can supply a low-confidence industry for an
otherwise unknown company without conflicting hints or customer types. This is
labelled Tag only and never counted as independent agreement.
The Unclassified queue remains separate. These are snapshot counts for the 14 December
export. Live counts can change with invoice scope, customer changes and reviews.
No contact is updated by loading the report.
