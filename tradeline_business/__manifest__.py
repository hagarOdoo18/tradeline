{
    "name": "Tradeline Business",
    "version": "18.0.1.3.0",
    "license": "LGPL-3",
    "depends": ["tradeline_executive_pocket_dashboard", "legacy_invoice_archive"],
    "application": True,
    "auto_install": True,
    "data": ["menu.xml"],
    "assets": {"web.assets_backend": ["tradeline_business/static/src/*"]},
}
