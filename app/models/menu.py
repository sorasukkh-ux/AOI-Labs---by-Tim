"""AOIMS_MENU: the screens of the system, grouped for the home screen."""
from .base import col, NO_ID

GROUPS = [("SV", "groupService"), ("IV", "groupInventory"), ("FN", "groupFinancial"), ("AT", "groupAutomation"), ("HR", "groupHR"), ("AD", "groupAdmin")]
SUBGROUP_LABELS = {"MILL": "subAdminMilling", "USER": "subAdminUser", "CUST": "subAdminCustomer"}
# Translation key of each screen name (MENU_NAME is used when a menu has no key here).
LABEL_KEYS = {
    "SV_SERVICE": "tabService", "SV_PRICE": "tabCurrentServices", "SV_MILLSTATUS": "tabUpdateStatus",
    "SV_BSSTATUS": "tabUpdateBuySellStatus", "SV_TMS": "tabTms", "AD_MILLANALYSIS": "tabMillAnalysis", "AD_LINEMSG": "tabLineMsg", "AD_PRINTER": "tabPrinter",
    "IV_LIST": "tabInventoryList", "IV_HISTORY": "tabInventoryHistory", "IV_DASHBOARD": "tabInventoryDashboard",
    "FN_PRICING": "tabPricing", "FN_MARGIN": "tabMargin", "FN_ACCOUNT": "tabAccount", "FN_MARKETING": "tabMarketing", "FN_INVEST": "tabInvest", "FN_CYCLE": "tabCycle",
    "AD_MILLPROD": "tabMillingProduction", "AD_MILLTIME": "tabMillingTime", "AD_USER": "tabUser", "AD_ROLE": "tabRole",
    "AD_CUSTOMER": "tabCustomer", "HR_EMP": "tabHrEmp", "HR_ATTEND": "tabHrAttend", "HR_PAY": "tabHrPay", "HR_LEAVE": "tabHrLeave",
    "AT_AI": "tabAi", "AT_HARDWARE": "tabHardware", "AT_ELECTRIC": "tabElectric", "AT_MACHINE": "tabMachineUsage", "AT_SCADA": "tabScada",
}
ICONS = {
    "SV_SERVICE": "\U0001F9FE", "SV_PRICE": "\U0001F4FA", "SV_MILLSTATUS": "\U0001F504",
    "SV_BSSTATUS": "\U0001F6D2", "SV_TMS": "\U0001F69A", "AD_MILLANALYSIS": "\U0001F4CA", "AD_LINEMSG": "\U0001F4AC", "AD_PRINTER": "\U0001F5A8\uFE0F", "IV_LIST": "\U0001F4E6", "IV_HISTORY": "\U0001F4DC",
    "IV_DASHBOARD": "\U0001F4C8", "FN_PRICING": "\U0001F3F7", "FN_MARGIN": "\U0001F4D0", "FN_ACCOUNT": "\U0001F4D2",
    "FN_MARKETING": "\U0001F4E3", "FN_INVEST": "\U0001F4B0", "FN_CYCLE": "\U0001F504", "AD_MILLPROD": "\U0001F3ED", "AD_MILLTIME": "⏱", "AD_USER": "\U0001F465",
    "AD_ROLE": "\U0001F510", "AD_CUSTOMER": "\U0001F464",
    "HR_EMP": "\U0001F477", "HR_ATTEND": "\U0001F5D3\uFE0F", "HR_PAY": "\U0001F4B5", "HR_LEAVE": "\U0001F3D6\uFE0F",
    "AT_AI": "\U0001F916", "AT_HARDWARE": "\U0001F39B\uFE0F", "AT_ELECTRIC": "⚡", "AT_MACHINE": "⚙\uFE0F", "AT_SCADA": "\U0001F5A5\uFE0F",
}


class Menu:
    COL = "AOIMS_MENU"

    @classmethod
    def all(cls):
        order = {code: index for index, (code, _key) in enumerate(GROUPS)}
        menus = list(col(cls.COL).find({}, NO_ID))
        menus.sort(key=lambda m: (order.get(m.get("MENU_GROUP"), 99), m.get("MENU_SEQ") or 0, m["MENU_CODE"]))
        return menus

    @classmethod
    def codes(cls):
        return [m["MENU_CODE"] for m in cls.all()]
