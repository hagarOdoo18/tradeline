{
    'name': 'Tradeline ETA \u2014 Regenerate & Resend',
    'version': '18.0.1.0.0',
    'summary': 'Keep credit-note unit prices from exceeding the original (DR315), and regenerate/resend a rejected ETA document.',
    'description': """
Adds a single invoice action, "Regenerate ETA JSON & resend", that clears the
cached ETA wire document (job payload, e_invoice_json/canonical, signature) of a
posted customer invoice or credit note and re-queues it, so it is rebuilt with
the current code (e.g. after an amountEGP precision change) and resubmitted.

It never touches a document that ETA has already accepted (a Valid/Submitted
receipt), so it cannot create a duplicate. Separate from tradeline_eta_reliability.
""",
    'author': 'Tradeline',
    'category': 'Accounting/Localizations/EDI',
    'depends': ['tradeline_eta_reliability'],
    'data': ['views/account_move.xml'],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
