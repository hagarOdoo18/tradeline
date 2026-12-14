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
        const lines = order.lines || [];
        return lines.some((line) => {
            const product = line.get_product ? line.get_product() : false;
            return Boolean(product && product.survey_triggers);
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
