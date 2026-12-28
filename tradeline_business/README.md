# Tradeline Business

Install `tradeline_business` on Odoo 18. Open Tradeline Business as the Administrator account (base.user_admin) with Invoice Analysis access including Untaxed Amount, plus invoice, contact, product, sales rep and archive read access. Record rules stay in force. Refresh after corrections to customer records.

## Match Reporting

Open **Reporting → Management → Invoice Analysis** for the same company and branches. Include Customer Invoice and Customer Credit Note with Invoice Status set to Open (posted). Set **Vendor** to the exact **ABM** contact and **Move → Customer Type** to **Company**. Match Invoice Date to the dashboard period. The default covers live invoices from 1 January 2026 through today. Choose a period containing 2025 only when you want additional archive history.

Compare **Untaxed Amount**, **Product Quantity** and **Count**. Count is the number of product lines, including credits. The dashboard also shows distinct invoice and credit counts. For a direct comparison, include suppliers and remove personal exclusions or narrower chart, search and table filters. Apple Reporting uses a separate set of allocations.

## Compare two periods

Select a comparison range and open **Side by side**. Choose Untaxed Amount, Product Quantity or Count for sorting, change bars and percentages. The tabs split records into those found in one period and those present in both. Select a row name to see its matching invoices and credits. Escape returns to the same results page. The CSV includes all three measures and all matching pages.

Search and comparison filters change the matching subtotal. Each sales share still uses its own full filtered dashboard total. A missing period counts as zero for the difference and stays blank in the export. Percent change is unavailable when the prior value is zero, negative or missing.

## Reconcile invoices in a meeting

Select the date range and apply it. Turn on **Exclude suppliers** to use supplier and reseller tags as a starting point. Open **Manage exclusions**. Choose **Excluded** to restore records, **Included** to remove them, or **Manual** to review decisions at the selected level. Partially counted rows appear on both sides.

Search companies by name, alias or tag. Choose **View invoices** and then **View lines**, or search invoices directly. **Set quantity** takes the absolute units to keep on one line and prorates untaxed sales. Credits keep their sign. Review other lines on that invoice separately. The preview shows the whole loaded period before table and chart filters. **Apply to dashboard** recalculates both periods, charts, rankings and Excel. Every included line must have vendor ABM.

Company decisions span dates and linked names. Invoice decisions override company decisions and line decisions override invoices. Include all and Exclude all replace narrower decisions, including those outside the current dates. Default removes one override. Undo last apply restores the previous set until you reload. Clear manual decisions resets all dates and leaves the supplier setting intact.

Applied choices stay in local browser storage by database, user, active companies and branch access. Original records, scheduled PDFs and other accounts stay unchanged. Use the same browser profile and company selection to resume. The report cannot identify downstream buyers automatically.

## Open and return to a report

Choose a calendar or Apple year, then a quarter or the whole year. Apple years end on the last Saturday in September. Q2 through Q4 each run 13 weeks and an extra week belongs to Q1. The year selector uses the ending year. Only complete historical periods from January 2025 are offered. Apple FY2025 starts before coverage, so only Q3 and Q4 are available. Open periods stop at today. More dates offers one to three months, Since 2025 and custom dates.

Compare with the last year, the previous period or your own dates. Edit From and To directly, then choose Apply. Refresh reloads an unchanged period. The prior date range and prior Untaxed Amount appear above the summary. Both periods use the same account and product filters. The comparison matches day and month rows by position relative to the start. Current rows show prior sales and percentage change when the prior amount was positive. Side by side includes accounts that appear in either period. Search in this window narrows the list, while Report total keeps the full filtered amount. Group by company, product family, product, category, rep, industry or branch, then sort by sales or absolute change. Invoices compare at the summary level. Missing archive coverage disables comparison.

Charts open by default. Drag across the sales trend to zoom, use the arrows to pan, or toggle the current and prior lines. Amber points mark partial periods. Choose a point to open invoices. The nearby month or day selector provides the same action on small screens. Legend checkboxes filter the rankings and both comparison periods. Filter families and Filter industries include categories beyond the leading entries.

Expand any chart for full-screen viewing and a live preview of dates within the loaded report. Close restores the starting dates and legend selections. Apply to dashboard retains the changes. The size and trend zoom controls affect display only.

Open Help to start the walkthrough. Question marks explain individual columns. Market share uses filtered net sales across all pages. How the dashboard works groups Odoo tags by their TradeLine industry and lists unmapped tags separately. For example, Computer services and Telecom both map to Technology. Supplier (B2B) affects supplier exclusion independently of industry.

Companies shows the TradeLine classification and original Odoo tags together. The Unclassified count includes only accounts with no assigned industry. Other review tabs can overlap. For merged accounts, expand the supplier indicator to see which billing record contributed the tag.

An archived business name or tax ID alone cannot qualify a live invoice. The 2025 archive keeps the original vendor values. For the source database `live_11nov_2024`, the former invoice line's `vendor_name` was a contact reference. The original vendor directory identifies 158445 as ABM and 173540 as ABM Egypt. Only ABM qualifies. Other numeric vendor codes remain excluded and the dashboard flags them. A linked product outside the user's company access cannot supply product details. The report can still use the archived invoice line itself.

Selecting an industry shows its companies. Back restores the previous filters and position. The Administrator’s default company report is prepared every ten minutes with the Administrator’s own access. Opening the live invoice period can use this private report for up to fifteen minutes. The dashboard checks the Invoice Analysis rows before reusing it. The timestamp and saved view label indicate when it was prepared. A scope mismatch, manual review or expired snapshot forces a live read. Refresh and custom dates always query invoices. A live report can be reused for five minutes within its own tab. Returning checks administrator access, company and branch scope, and the live lines in both periods. Opening a contact skips reuse so that edits appear on return. Use Refresh for newer invoices.

## Compare rankings

All rankings opens the sales rep, industry and company tables together. The same filters apply to all three. Each table has independent ranking controls. Expand the summaries eight entries at a time or open a full table. Select a sales amount to see matching documents, or a company count to see the accounts. Remove a selection chip or use Reset to return to the complete scope.

Untaxed Amount includes signed customer invoices and credits before tax. Market share is each row’s net sales divided by all filtered net sales across pages. A nonpositive denominator shows a dash. Credits can make individual shares negative or above 100%. Select Products for family totals and expandable product rows. Group by family, category, industry, sales rep or branch. Sort by last sale, sales, quantity, name or another visible metric. Advanced sets a secondary sort and the subtotal order. Last sale ignores credit dates.

Exclude suppliers applies to dashboard totals, charts, drill-downs, comparisons and spreadsheet exports. Active supplier and reseller tags, including Supplier (B2B), Suppliers and descendants, flag the entire tax identity. The report also checks matching commercial contacts in the accessible company directory even when they have no invoices in the selected dates. The scheduled PDF always uses the full business scope including suppliers.

## Review an industry

The invoice Customer Type determines business eligibility. Tags, tax IDs, prior reviews and name evidence help group and classify eligible accounts. Industry comparisons use active commercial contact tags. A tag alone never counts as independent agreement.

The dashboard combines accounts within the operating company by normalized tax ID. Egyptian identifiers tolerate EG prefixes, Arabic digits, punctuation and spacing. Blank, repeated-digit and personal national IDs do not merge. The current commercial VAT takes priority, with the archived tax ID as fallback. Conflicting IDs on one account prevent automatic grouping. Open a combined company to select the individual record for corrections. A verified decision takes precedence. Conflicting automatic industries stay unclassified. The report never merges or renames source contacts.

Rankings use the latest applicable Administrator decision or the local bilingual classifier. It checks whole names against a local directory of public sources, then activity terms, brands and broad descriptions. The 2025 review accepted 99 sourced names and held 59 for manual review. A held name stays unclassified even when an alias suggests an industry. Multiple conflicting directory matches stay open for research. Public sources are linked in the company evidence and exported as text in Excel and CSV. A public brand reference describes the business and does not prove the invoice belongs to it. No customer data is sent to an AI provider. Unknown or conflicting evidence remains open for research. Odoo industry comes exclusively from active contact tags. The legacy Industry field is ignored. Match includes normalized synonyms. Missing in Odoo applies even when Tradeline also needs research. Classification and comparison filters can overlap.

## Build an outreach list

Choose Companies and select iPhone only or iPhone, no Mac. Click the leading rep for all reps associated with an account. Export CSV includes every matching row, including rows on other pages. Date range and access define the available history. Selecting a single rep, product or source never changes the underlying buying pattern. Check before outreach includes uncertain accounts. Confirm the customer identity and inspect other branches before relying on a missing sale.

## Reconciliation

- Archive covers calendar 2025, open and paid customer invoices and credits with Source Partner Type set to company. Quantities use signed invoice units. Operating company markers follow the customer intelligence module. Branch-limited users require exact source team names. Original foreign currency amounts are excluded. Unlinked accounts and affected customers are held for review.
- Current Odoo uses the signed Untaxed Amount and Product Quantity directly from `account.invoice.report`. The latter uses the product unit of measure. Totals retain currency precision before display rounding.
- Every line requires ABM, including accessories and services. The archive checks the original vendor first, then the linked product when blank. Documents without matching lines contribute nothing. The full untaxed invoice amount is available for inspection only. Header differences never create sales.
- Lines show the original family, category, inferred family, matching basis and amount. The family breakdown uses the dashboard’s device classification. Product filters restrict totals to matching lines.
- Rep reach counts classified sectors on invoices, including suggestions. Credits affect revenue but do not add reach. Missing reps are unranked. Matching names and unique codes link reps between periods. Check code reuse before relying on cross-period attribution.

## Verification

Run the Odoo test tag `/tradeline_business` on an isolated database, and run `node tradeline_business/tests/rankings.mjs` with Node 24. Set ODOO_ROOT to the Odoo 18 checkout and run tests/periods.mjs and tests/navigation.cjs from this module with Node and jsdom 25. Before release, reconcile a known 2025 branch and a current month with accounting, confirm archive branch labels and sign conventions, check device and accessory samples and time the full report on a representative data volume.

## Beta overview and exports

The overview combines a monthly net sales chart, a product mix pie and the five highest revenue industries. Click a month, sector or pie slice to drill down. The pie uses only positive family totals. Credits remain in the net sales totals and rankings. Net sales per invoice divides net sales after credits by the number of distinct invoices.

Opportunity shortcuts preserve search and scope filters. The group counts allow switching between groups, so they ignore the active buying pattern. Repeat iPhone buyers have more than one distinct iPhone invoice. iPad prospects have positive iPad quantity, no Mac purchase and no active iPhone balance. Verify first holds iPhone buyers with missing or unresolved history.

Export Excel downloads a snapshot of the selected results via an authenticated POST. The workbook includes the chosen ranking, invoice evidence, company recommendations, rep reach and four Excel charts when data allows. The overview compares the Untaxed Amount with the sum of exported lines and shows Product Quantity and Count. The workbook reflects the loaded browser selection and is not a signed accounting statement. Buying patterns, iPhone quantities and order counts span the loaded period even when the visible ranking is filtered. Use a narrower date range for exports exceeding Excel row limits.

## Classification review

Select a comparison to expand the evidence. Invoices opens matching documents. Original opens the full Odoo record. Products and ranking totals can represent a subset of the invoice lines.

Correct Tradeline records an Administrator decision for the commercial customer in this operating company. Save for Tradeline only leaves the Odoo customer unchanged. A later industry tag change appears as a discrepancy and the local decision continues to drive rankings. A customer rename invalidates that decision. Choose Unclassified to manually classify companies. Saving removes them from the queue. Unlinked archive accounts support local decisions scoped to the original archive customer key. They cannot update an Odoo contact.

Update Odoo tags previews removals and additions. This action records a tag edit separately and preserves the independent Tradeline decision. It preserves unrelated and equivalent tags and asks before creating a new tag. History records reviewer, time, previous Odoo value and chosen sector. These changes apply across report periods. Invoices and archive rows stay unchanged.

## December 2026 account review

For Tradeline business accounts, the backend matches the customer key and normalized
billing name against a server-side review file. A changed name or different ID falls
back to ordinary classification. Existing administrator decisions take priority.
Both proposed and tentative industries count toward sales and industry reach.
Tentative accounts keep an amber review label. Recognized contact tags are compared
against the Tradeline industry without consulting the legacy Industry field. Conflicting tags
are flagged. A sole recognized tag can supply a low-confidence industry for an
otherwise unknown company without conflicting hints. This is
labelled Tag only and never counted as independent agreement.
The Unclassified queue remains separate. These are snapshot counts for the 14 December
export. Live counts can change with invoice scope, customer changes and reviews.
No contact is updated by loading the report.
