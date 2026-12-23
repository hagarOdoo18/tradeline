{
    "name": "Tradeline Business",
    "version": "18.0.1.19.0",
    "license": "LGPL-3",
    "depends": ["web", "accounting_customization", "legacy_invoice_archive"],
    "application": True,
    "auto_install": False,
    "data": ["security/ir.model.access.csv", "menu.xml", "weekly.xml", "snapshot.xml", "digest.xml"],
    "assets": {"web.assets_backend": ["tradeline_business/static/src/*"]},
}
