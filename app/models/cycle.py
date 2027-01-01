"""Update 225: the weekly trading cycle (buy paddy -> mill -> sell -> buy again), Financial > Trading Cycle.

Everything comes from what AOI already records; nothing new is typed on the floor:
- paddy bought: buying orders (AOITS_ORDBUYSELL, BY) of a paddy SKU, counted on the day they were received (Prepared
  or Closed, from AOILOG_ORDBUYSELL);
- paddy milled from the mill's own stock: own-stock paddy (AOILOG_ONHAND, SUB_2 empty) leaving stock by anything but a
  sale (Rice Mill / Produce / other);
- sold: selling orders (SL) of the mill's own goods, counted on the day they were Closed. Take-home bran / broken rice
  of milling orders (REF_ORD_TYPE ML) are milling service, not trading, and are left out;
- costs: the paddy behind what was sold at the average buying cost of that variety (weighted over every purchase up to
  the end of the week), the milling cost per kg of own paddy milled (electricity + labour + other, the same per-kg
  cost as the profit check on Pricing Maintenance) and transport expenses of the week (Account, category TRANSPORT).
  The paddy + milling cost of rice, broken rice, bran and husk is shared by their selling value (yields of Milling
  Production x selling prices), the usual way to cost joint products.
- own capital added (cash put into the cycle) is entered on the page (AOITS_CYCLECAP); it is capital, not income.

Settings per branch (AOIMS_CYCLE): weekly paddy target (t), profit target per tonne, first day of the week, start day.
"""
from datetime import date, datetime, time, timedelta

from .base import col, NO_ID, ValidationError, audit_new, clean_text, round_half_up, to_number
from . import variety as var
from ..timeutil import local_tz, now_utc, to_local, today_local

SET, CAP, SENT = "AOIMS_CYCLE", "AOITS_CYCLECAP", "AOITS_CYCLESENT"
DEFAULTS = {"TARGET_T": 5.0, "PROFIT_T": 3000.0, "WEEK_START": 0, "START_DATE": None, "LINE_WEEKLY": True}
WEEKS_SHOWN = 12
AMBER = 0.7                                   # 70 % of the target: amber, below: red
BS, BS_LOG, INV_LOG, ACC = "AOITS_ORDBUYSELL", "AOILOG_ORDBUYSELL", "AOILOG_ONHAND", "AOITS_ACCOUNT"


# ---------- settings and capital ----------
def settings(branch_id):
    doc = col(SET).find_one({"BRANCH_ID": branch_id}, NO_ID) or {}
    out = dict(DEFAULTS)
    out.update({k: doc[k] for k in DEFAULTS if doc.get(k) is not None})
    return out


def save_settings(branch_id, form, ope_user):
    try:
        target = to_number(form.get("TARGET_T"), DEFAULTS["TARGET_T"])
        profit = to_number(form.get("PROFIT_T"), DEFAULTS["PROFIT_T"])
        start_day = int(form.get("WEEK_START") or 0)
    except ValueError:
        raise ValidationError("errNumber")
    if not (0 < target <= 10000) or not (0 <= profit <= 1000000) or not (0 <= start_day <= 6):
        raise ValidationError("cyErrSettings")
    start = (form.get("START_DATE") or "").strip() or None
    if start:
        try:
            date.fromisoformat(start)
        except ValueError:
            raise ValidationError("errDate")
    values = {"TARGET_T": round_half_up(target, 3), "PROFIT_T": round_half_up(profit, 2), "WEEK_START": start_day,
              "START_DATE": start, "LINE_WEEKLY": form.get("LINE_WEEKLY") == "1"}
    values.update(audit_new(ope_user))
    col(SET).update_one({"BRANCH_ID": branch_id}, {"$set": values}, upsert=True)


def add_capital(branch_id, form, ope_user):
    try:
        amount = to_number(form.get("CAP_AMOUNT"))
    except ValueError:
        raise ValidationError("errNumber")
    if amount is None or amount == 0 or abs(amount) > 100000000:
        raise ValidationError("cyErrAmount")
    text = (form.get("CAP_DATE") or "").strip()
    try:
        day = date.fromisoformat(text) if text else today_local()
    except ValueError:
        raise ValidationError("errDate")
    from .counter import Counter
    doc = {"CAP_ID": "CAP%05d" % Counter.next("CYCLECAP"), "BRANCH_ID": branch_id, "CAP_DATE": day.isoformat(),
           "CAP_AMOUNT": round_half_up(amount, 2), "CAP_NOTE": clean_text(form.get("CAP_NOTE"), 100) or None}
    doc.update(audit_new(ope_user))
    col(CAP).insert_one(dict(doc))
    return doc


def delete_capital(branch_id, cap_id):
    col(CAP).delete_one({"BRANCH_ID": branch_id, "CAP_ID": cap_id})


def capital(branch_id):
    return sorted(col(CAP).find({"BRANCH_ID": branch_id}, NO_ID), key=lambda c: (c["CAP_DATE"], c["CAP_ID"]))


# ---------- weeks ----------
def week_start(day, start_day=0):
    return day - timedelta(days=(day.weekday() - start_day) % 7)


def _aware(t):
    from datetime import timezone
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def _local_day(t):
    return to_local(_aware(t)).date()


def _is_paddy(mat):
    return var.kind_of(mat) == var.PADDY


# ---------- the raw events ----------
def _status_days(branch_id, ord_type, statuses):
    """{ORD_ID: first local day the order reached one of `statuses`} from the order log."""
    out = {}
    for e in col(BS_LOG).find({"BRANCH_ID": branch_id, "ORD_TYPE": ord_type, "ORD_STATUS": {"$in": list(statuses)}}, NO_ID):
        day = _local_day(e["LOG_DATE"])
        if e["ORD_ID"] not in out or day < out[e["ORD_ID"]]:
            out[e["ORD_ID"]] = day
    return out


def _lines(order):
    from .buysell_order import BuySellOrder
    return BuySellOrder.items_of(order)


def purchases(branch_id):
    """[(day, mat, kg, amount)] of paddy received by buying orders."""
    days = _status_days(branch_id, "BY", ("P", "U", "C"))
    out = []
    for o in col(BS).find({"BRANCH_ID": branch_id, "ORD_TYPE": "BY", "ORD_STATUS": {"$in": ["P", "U", "C"]}}, NO_ID):
        day = days.get(o["ORD_ID"]) or _local_day(o["REGIST_DATE"])
        for line in _lines(o):
            if _is_paddy(line["MAT_CODE"]) and (line.get("ORD_QTY") or 0) > 0:
                out.append((day, line["MAT_CODE"], float(line["ORD_QTY"]), float(line.get("ORD_AMOUNT") or 0)))
    return out


def sales(branch_id):
    """[(day, mat, kg, amount)] of the mill's own goods sold (selling orders Closed, not milling take-home)."""
    days = _status_days(branch_id, "SL", ("C",))
    out = []
    for o in col(BS).find({"BRANCH_ID": branch_id, "ORD_TYPE": "SL", "ORD_STATUS": "C"}, NO_ID):
        if o.get("REF_ORD_TYPE") == "ML":
            continue
        day = days.get(o["ORD_ID"]) or _local_day(o["LAST_UPDATE"])
        for line in _lines(o):
            if (line.get("ORD_QTY") or 0) > 0:
                out.append((day, line["MAT_CODE"], float(line["ORD_QTY"]), float(line.get("ORD_AMOUNT") or 0)))
    return out


def milled(branch_id):
    """[(day, mat, kg)] of own-stock paddy that left stock for milling (anything but a sale)."""
    out = []
    for e in col(INV_LOG).find({"BRANCH_ID": branch_id, "OPE_TYPE": {"$in": ["O", "AD"]}}, NO_ID):
        if e.get("SUB_2") or not _is_paddy(e.get("MAT_CODE")) or e.get("MOVE_TYPE") == "Selling" or e.get("REF_ORD_TYPE") == "SL":
            continue
        out.append((_local_day(e["LOG_DATE"]), e["MAT_CODE"], float(e.get("INV_QTY") or 0)))
    return out


def transport(branch_id):
    return [(_local_day(e["ACC_DATE"]), float(e.get("ACC_AMOUNT") or 0))
            for e in col(ACC).find({"BRANCH_ID": branch_id, "ACC_TYPE": "EX", "ACC_CAT": "TRANSPORT"}, NO_ID)]


# ---------- unit costs ----------
def _avg_cost(buys, upto, variety=None):
    """Average buying cost THB/kg of paddy (of a variety, else all) bought up to the day `upto`."""
    kg = amount = 0.0
    for day, mat, q, a in buys:
        if day <= upto and (variety is None or var.variety_of(mat) == variety):
            kg += q
            amount += a
    if kg <= 0 and variety is not None:
        return _avg_cost(buys, upto)
    return amount / kg if kg > 0 else 0.0


def _mill_cost(branch_id):
    from . import profit
    try:
        return {v: float(profit.evaluate(branch_id, v)["cost"] or 0) for v in var.VARIETIES}
    except Exception:                                        # noqa: BLE001 - no prices yet
        return {v: 0.0 for v in var.VARIETIES}


def _joint_share(branch_id, variety):
    """{kind: share of the paddy + milling cost per kg of that output}: cost of 1 kg of the output =
    (paddy cost + milling cost per kg paddy) x share[kind]."""
    from .mill_yield import MillYield
    from .price import Price
    ratios = MillYield.ratios(branch_id, variety)
    prices = {k: Price.sell_price(branch_id, var.code(variety, k)) for k in (var.RICE, var.BROKEN, var.BRAN, var.HUSK)}
    value = sum(ratios[k] * prices[k] for k in prices)
    if value <= 0:
        rice = ratios.get("rice") or 0
        return {var.RICE: (1.0 / rice) if rice else 0.0, var.BROKEN: 0.0, var.BRAN: 0.0, var.HUSK: 0.0}
    return {k: prices[k] / value for k in prices}


def _unit_cost(branch_id, mat, buys, upto, mill_cost, shares):
    kind, variety = var.kind_of(mat), var.variety_of(mat) or var.DEFAULT
    paddy = _avg_cost(buys, upto, variety)
    if kind == var.PADDY:
        return paddy
    share = shares.setdefault(variety, _joint_share(branch_id, variety)).get(kind, 0.0)
    return (paddy + mill_cost.get(variety, 0.0)) * share


# ---------- the report ----------
def _status(value, target):
    if not target:
        return "grey"
    return "green" if value >= target else ("amber" if value >= AMBER * target else "red")


def report(branch_id, weeks=WEEKS_SHOWN, today=None):
    cfg = settings(branch_id)
    today = today or today_local()
    first_day = int(cfg["WEEK_START"])
    this_week = week_start(today, first_day)
    start = date.fromisoformat(cfg["START_DATE"]) if cfg.get("START_DATE") else None
    buys, sold, mills, trans = purchases(branch_id), sales(branch_id), milled(branch_id), transport(branch_id)
    caps = capital(branch_id)
    mill_cost, shares = _mill_cost(branch_id), {}
    # no start day set: the weeks begin with the first trading event (no empty weeks before it)
    first = min([d for d, *_x in buys + sold] + [d for d, _m, _q in mills] + [date.fromisoformat(c["CAP_DATE"]) for c in caps] + [today])
    rows = []
    year_weeks = (this_week - week_start(date(today.year, 1, 1), first_day)).days // 7 + 1
    for n in range(max(weeks, year_weeks) - 1, -1, -1):
        w0 = this_week - timedelta(days=7 * n)
        w1 = w0 + timedelta(days=6)
        if (start and w1 < start) or (not start and w1 < first):
            continue
        inside = lambda d: w0 <= d <= w1 and (not start or d >= start)
        b = [(d, m, q, a) for d, m, q, a in buys if inside(d)]
        s = [(d, m, q, a) for d, m, q, a in sold if inside(d)]
        ml = [(d, m, q) for d, m, q in mills if inside(d)]
        tr = sum(a for d, a in trans if inside(d))
        milled_kg = sum(q for _d, _m, q in ml)
        mill_cost_wk = sum(q * mill_cost.get(var.variety_of(m) or var.DEFAULT, 0.0) for _d, m, q in ml)
        by_kind = {k: {"kg": 0.0, "amount": 0.0} for k in (var.PADDY, var.RICE, var.BROKEN, var.BRAN, var.HUSK)}
        cogs = 0.0
        for d, m, q, a in s:
            k = var.kind_of(m) or var.RICE
            by_kind.setdefault(k, {"kg": 0.0, "amount": 0.0})
            by_kind[k]["kg"] += q
            by_kind[k]["amount"] += a
            unit = _unit_cost(branch_id, m, buys, w1, mill_cost, shares)
            # the milling cost of products is in their unit cost; own paddy milled this week is charged below instead
            if k != var.PADDY:
                variety = var.variety_of(m) or var.DEFAULT
                unit -= mill_cost.get(variety, 0.0) * shares[variety].get(k, 0.0)
            cogs += q * unit
        revenue = sum(a for _d, _m, _q, a in s)
        profit = revenue - cogs - mill_cost_wk - tr
        cap_added = sum(c["CAP_AMOUNT"] for c in caps if inside(date.fromisoformat(c["CAP_DATE"])))
        rows.append({
            "from": w0, "to": w1, "current": n == 0,
            "bought_t": round_half_up(sum(q for _d, _m, q, _a in b) / 1000.0, 3), "bought_thb": round_half_up(sum(a for *_x, a in b), 2),
            "milled_t": round_half_up(milled_kg / 1000.0, 3),
            "sold": {k: {"t": round_half_up(v["kg"] / 1000.0, 3), "thb": round_half_up(v["amount"], 2)} for k, v in by_kind.items()},
            "sold_t": round_half_up(sum(v["kg"] for v in by_kind.values()) / 1000.0, 3), "revenue": round_half_up(revenue, 2),
            "cogs": round_half_up(cogs, 2), "mill_cost": round_half_up(mill_cost_wk, 2), "transport": round_half_up(tr, 2),
            "profit": round_half_up(profit, 2),
            "profit_t": round_half_up(profit / (milled_kg / 1000.0), 0) if milled_kg > 0 else None,
            "capital": round_half_up(cap_added, 2),
            "status": _status(milled_kg / 1000.0, cfg["TARGET_T"]) if (milled_kg or b or s or n == 0) else "grey",
            "profit_status": _status(profit / (milled_kg / 1000.0), cfg["PROFIT_T"]) if milled_kg > 0 else "grey",
        })
    # working capital now: own stock at cost + cash that went round the cycle since its start
    stock = stock_value(branch_id, buys, today, mill_cost, shares)
    since = lambda d: not start or d >= start
    cash = (sum(c["CAP_AMOUNT"] for c in caps if since(date.fromisoformat(c["CAP_DATE"])))
            + sum(a for d, _m, _q, a in sold if since(d)) - sum(a for d, _m, _q, a in buys if since(d))
            - sum(q * mill_cost.get(var.variety_of(m) or var.DEFAULT, 0.0) for d, m, q in mills if since(d))
            - sum(a for d, a in trans if since(d)))
    year_rows = [r for r in rows if r["to"].year == today.year]
    rows_all, rows = rows, rows[-weeks:]
    done = [r for r in rows if not r["current"]]
    recent = done[-4:]
    avg_milled = sum(r["milled_t"] for r in recent) / len(recent) if recent else 0.0
    paddy_t = stock["paddy_kg"] / 1000.0
    return {
        "settings": cfg, "rows": rows, "stock": stock, "cash": round_half_up(cash, 2),
        "working_capital": round_half_up(stock["value"] + cash, 2),
        "capital_total": round_half_up(sum(c["CAP_AMOUNT"] for c in caps if since(date.fromisoformat(c["CAP_DATE"]))), 2),
        "cycle_days": round_half_up(paddy_t / avg_milled * 7, 1) if avg_milled > 0 else None,
        "year_profit": round_half_up(sum(r["profit"] for r in year_rows), 2),
        "year_t": round_half_up(sum(r["milled_t"] for r in year_rows), 3),
        "capital": caps,
    }


def stock_value(branch_id, buys=None, today=None, mill_cost=None, shares=None):
    """The mill's own stock (not kept for anyone) valued at cost."""
    from .inventory import Inventory
    buys = purchases(branch_id) if buys is None else buys
    today = today or today_local()
    mill_cost = _mill_cost(branch_id) if mill_cost is None else mill_cost
    shares = {} if shares is None else shares
    value = paddy_kg = goods_kg = 0.0
    for r in col(Inventory.COL).find({"BRANCH_ID": branch_id}, NO_ID):
        if r.get("SUB_2") or not (r.get("INV_QTY") or 0) > 0:
            continue
        q = float(r["INV_QTY"])
        if _is_paddy(r["MAT_CODE"]):
            paddy_kg += q
        else:
            goods_kg += q
        value += q * _unit_cost(branch_id, r["MAT_CODE"], buys, today, mill_cost, shares)
    return {"value": round_half_up(value, 2), "paddy_kg": round_half_up(paddy_kg, 1), "goods_kg": round_half_up(goods_kg, 1)}


# ---------- the Monday summary on LINE ----------
def summary_text(branch_id, today=None):
    from ..i18n import t_in
    rep = report(branch_id, weeks=2, today=today)
    done = [r for r in rep["rows"] if not r["current"]]
    if not done:
        return None
    r = done[-1]
    cfg = rep["settings"]
    mark = {"green": "🟢", "amber": "🟡", "red": "🔴", "grey": "⚪"}
    from .branch import Branch
    key = "branch" + str(branch_id or "").capitalize()
    label = t_in("th", key)
    if label == key:
        label = (Branch.get(branch_id) or {}).get("BRANCH_NAME") or branch_id
    return t_in("th", "cyLineSummary").format(
        branch=label, frm=r["from"].strftime("%d/%m"), to=r["to"].strftime("%d/%m"),
        bought="{:,.2f}".format(r["bought_t"]), milled="{:,.2f}".format(r["milled_t"]), target="{:,.1f}".format(cfg["TARGET_T"]),
        mark=mark[r["status"]], sold="{:,.2f}".format(r["sold_t"]), revenue="{:,.0f}".format(r["revenue"]),
        profit="{:,.0f}".format(r["profit"]), profit_t="-" if r["profit_t"] is None else "{:,.0f}".format(r["profit_t"]),
        profit_target="{:,.0f}".format(cfg["PROFIT_T"]), pmark=mark[r["profit_status"]],
        wc="{:,.0f}".format(rep["working_capital"]), days="-" if rep["cycle_days"] is None else "{:,.1f}".format(rep["cycle_days"]))


def recipients():
    """LINE of the active users who linked it and may see Trading Cycle."""
    from .role import RoleAuth
    return [u["LINE_USER_ID"] for u in col("AOIMS_USER").find({"USER_STATUS": "A", "LINE_USER_ID": {"$nin": [None, ""]}}, NO_ID)
            if u["ROLE_CODE"] == "ADMIN" or RoleAuth.can(u["ROLE_CODE"], "FN_CYCLE", "view")]


def weekly_due(branch_id, today=None, hour=8):
    """Monday (the first day of the week) from `hour`: once per week and branch."""
    from ..timeutil import now_local
    now = now_local()
    today = today or now.date()
    cfg = settings(branch_id)
    if not cfg["LINE_WEEKLY"] or today.weekday() != int(cfg["WEEK_START"]) or now.hour < hour:
        return False
    key = "%s-%s" % (branch_id, today.isoformat())
    if col(SENT).find_one({"KEY": key}, NO_ID):
        return False
    col(SENT).insert_one({"KEY": key, "SENT_DATE": now_utc()})
    return True


def send_weekly(branch_id, today=None):
    from . import notify
    text = summary_text(branch_id, today)
    if not text:
        return 0
    sent = 0
    for user in recipients():
        if notify._push(user, text) is not None:
            sent += 1
    return sent
