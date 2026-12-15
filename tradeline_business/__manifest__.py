{
    "name": "Tradeline Business",
    "version": "18.0.1.11.0",
    "license": "LGPL-3",
    "depends": ["web", "accounting_customization", "legacy_invoice_archive"],
    "application": True,
    "auto_install": False,
    "data": ["security/ir.model.access.csv", "menu.xml", "snapshot.xml"],
    "assets": {"web.assets_backend": ["tradeline_business/static/src/*"]},
}
