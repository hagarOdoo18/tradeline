/** @odoo-module **/

import { PosStore } from "@point_of_sale/app/store/pos_store";
import { patch } from "@web/core/utils/patch";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";

patch(PosStore.prototype, {
    /**
     * Block the transition to the payment screen when the current order
     * contains a product that triggers the category survey and the survey has
     * not been answered yet. The survey itself is filled from the Actions menu
     * (see control_buttons.js); here we only enforce completion.
     */
    async pay() {
        const order = this.get_order();
        if (order && this._categorySurveyRequired(order) && !order.get_partner()) {
            this.env.services.dialog.add(AlertDialog, {
                title: _t("Customer required"),
                body: _t(
                    "This order contains products that require the Mac device " +
                        "survey. Please select a customer before proceeding to " +
                        "payment."
                ),
            });
            return;
        }
        if (
            order &&
            this._categorySurveyRequired(order) &&
            !order.survey_used_mac_before
        ) {
            this.env.services.dialog.add(AlertDialog, {
                title: _t("Survey required"),
                body: _t(
                    "This order contains products that require the Mac device " +
                        "survey. Please fill it from the Actions menu before " +
                        "proceeding to payment."
                ),
            });
            return;
        }
        return super.pay(...arguments);
    },

    _categorySurveyRequired(order) {
        const lines = order.get_orderlines ? order.get_orderlines() : (order.lines || []);
        return lines.some((line) => {
            const product = line.get_product ? line.get_product() : line.product_id;
            if (!product || !product.survey_triggers) {
                return false;
            }
            // Skip refund orders/lines: negative qty or a line that refunds
            // another order line must not trigger the survey.
            const qty = line.get_quantity ? line.get_quantity() : line.qty;
            if (Number(qty) <= 0 || line.refunded_orderline_id) {
                return false;
            }
            return true;
        });
    },
});
