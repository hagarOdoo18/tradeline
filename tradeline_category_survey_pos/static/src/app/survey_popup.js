/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";

export class CategorySurveyPopup extends Component {
    static template = "tradeline_category_survey_pos.CategorySurveyPopup";
    static components = { Dialog };
    static props = {
        getPayload: Function,
        close: Function,
        title: { type: String, optional: true },
    };
    static defaultProps = {
        title: _t("Device Information"),
    };

    setup() {
        this.state = useState({
            used_mac_before: null,
            use_for_business: null,
            customer_company_name: "",
        });
    }

    get isBusiness() {
        return this.state.use_for_business === "yes";
    }

    get isValid() {
        if (!this.state.used_mac_before || !this.state.use_for_business) {
            return false;
        }
        if (this.isBusiness && !this.state.customer_company_name.trim()) {
            return false;
        }
        return true;
    }

    confirm() {
        if (!this.isValid) {
            return;
        }
        this.props.getPayload({
            used_mac_before: this.state.used_mac_before,
            use_for_business: this.state.use_for_business,
            customer_company_name: this.isBusiness
                ? this.state.customer_company_name.trim()
                : false,
        });
        this.props.close();
    }

    cancel() {
        this.props.close();
    }
}
