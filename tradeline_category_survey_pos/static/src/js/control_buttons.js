/** @odoo-module **/

import { ControlButtons } from "@point_of_sale/app/screens/product_screen/control_buttons/control_buttons";
import { patch } from "@web/core/utils/patch";
import { makeAwaitable } from "@point_of_sale/app/store/make_awaitable_dialog";
import { CategorySurveyPopup } from "@tradeline_category_survey_pos/app/survey_popup";

patch(ControlButtons.prototype, {
    _categorySurveyOrder() {
        return this.pos.get_order();
    },

    _categorySurveyRequired() {
        const order = this._categorySurveyOrder();
        if (!order) {
            return false;
        }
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

    _categorySurveyDone() {
        const order = this._categorySurveyOrder();
        return Boolean(order && order.survey_used_mac_before);
    },

    async openCategorySurvey() {
        const order = this._categorySurveyOrder();
        if (!order) {
            return;
        }
        const payload = await makeAwaitable(this.dialog, CategorySurveyPopup, {
            defaultValues: {
                used_mac_before: order.survey_used_mac_before,
                use_for_business: order.survey_use_for_business,
                customer_company_name: order.survey_customer_company_name,
            },
        });
        if (!payload) {
            return;
        }
        order.survey_used_mac_before = payload.used_mac_before;
        order.survey_use_for_business = payload.use_for_business;
        order.survey_customer_company_name =
            payload.use_for_business === "yes"
                ? payload.customer_company_name
                : false;
        if (this.props.close) {
            this.props.close();
        }
    },
});
