/** @odoo-module **/

import { PosStore } from "@point_of_sale/app/store/pos_store";
import { patch } from "@web/core/utils/patch";
import { makeAwaitable } from "@point_of_sale/app/store/make_awaitable_dialog";
import { CategorySurveyPopup } from "@tradeline_category_survey_pos/app/survey_popup";

patch(PosStore.prototype, {
    /**
     * Gate the transition to the payment screen: if the current order contains
     * a product that triggers the category survey and the survey has not been
     * answered yet, prompt the cashier first. The order only proceeds to the
     * payment screen once the questions are answered.
     */
    async pay() {
        const order = this.get_order();
        if (
            order &&
            this._categorySurveyRequired(order) &&
            !order.survey_used_mac_before
        ) {
            const payload = await makeAwaitable(
                this.env.services.dialog,
                CategorySurveyPopup,
                {}
            );
            if (!payload) {
                // Cashier cancelled: do not move to the payment screen.
                return;
            }
            order.survey_used_mac_before = payload.used_mac_before;
            order.survey_use_for_business = payload.use_for_business;
            order.survey_customer_company_name =
                payload.use_for_business === "yes"
                    ? payload.customer_company_name
                    : false;
        }
        return super.pay(...arguments);
    },

    _categorySurveyRequired(order) {
        const lines = order.lines || [];
        return lines.some((line) => {
            const product = line.get_product ? line.get_product() : false;
            return Boolean(product && product.survey_triggers);
        });
    },
});
