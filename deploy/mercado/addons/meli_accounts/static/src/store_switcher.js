import { Component, reactive, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";

export const storeSelectionService = {
    dependencies: ["orm"],
    async start(env, { orm }) {
        const manager = await user.hasGroup("meli_oerp.group_mercadolibre_manager");
        if (!manager && !(await user.checkAccessRight("meli.independent.store", "read"))) {
            return { enabled: false };
        }
        const companyId = user.activeCompany.id;
        const stores = await orm.searchRead("meli.independent.store", [["company_id", "=", companyId], ["state", "=", "connected"]], ["name"], { order: "id" });
        const oldKey = `meli.currentStore.${session.db}.${user.userId}`;
        const key = `${oldKey}.${companyId}`;
        let selection;
        try {
            selection = JSON.parse(browser.localStorage.getItem(key) ?? browser.localStorage.getItem(oldKey));
        } catch {
            selection = null;
        }
        const hasPreference = selection === "unassigned" || stores.some((store) => store.id === selection);
        if (!hasPreference) {
            selection = stores[0]?.id || "unassigned";
        }
        // Odoo restores the previous action dictionary from sessionStorage,
        // including its domain, even after a full page reload.
        const loadedKey = `${key}.loaded`;
        if (browser.sessionStorage.getItem(loadedKey) !== JSON.stringify(selection)) {
            browser.sessionStorage.removeItem("current_action");
            browser.sessionStorage.removeItem("current_state");
            browser.sessionStorage.setItem(loadedKey, JSON.stringify(selection));
        }
        user.updateContext({ meli_store_selection: selection });
        let handler;
        const service = reactive({
            enabled: manager, hasPreference,
            stores,
            selection,
            get label() {
                if (this.selection === "unassigned") return "待归属商品";
                const store = stores.find(s => s.id === this.selection);
                return store ? `#${store.id} · ${store.name}` : "请选择店铺";
            },
            registerWorkbenchSwitch(callback) {
                handler = callback;
                service.enabled = true;
                if (!service.hasPreference) service.selection = "choose";
                return () => {
                    if (handler === callback) {
                        handler = null;
                        service.enabled = manager;
                        if (!service.hasPreference) service.selection = selection;
                    }
                };
            },
            select(value) {
                if (value !== "unassigned" && !stores.some((store) => store.id === value)) {
                    return;
                }
                const commitSelection = () => {
                    user.updateContext({ meli_store_selection: value });
                    service.selection = value;
                    service.hasPreference = true;
                    try { browser.localStorage.setItem(key, JSON.stringify(value)); } catch {}
                    browser.sessionStorage.setItem(loadedKey, JSON.stringify(value));
                };
                if (handler) return handler(value, commitSelection);
                if (!manager) return;
                commitSelection();
                browser.sessionStorage.removeItem("current_action");
                browser.sessionStorage.removeItem("current_state");
                // Reload clears prior action domains, saved pagination and open product forms.
                browser.location.assign("/odoo/meli-store-products");
            },
        });
        return service;
    },
};
registry.category("services").add("meli_store_selection", storeSelectionService);

export class StoreSwitcher extends Component {
    static template = "meli_accounts.StoreSwitcher";
    static components = { Dropdown, DropdownItem };
    static props = {};
    setup() {
        this.store = useState(useService("meli_store_selection"));
    }
}
registry.category("systray").add("meli_accounts.StoreSwitcher", { Component: StoreSwitcher }, { sequence: 2 });
