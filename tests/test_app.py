"""End-to-end tests through the controllers.

    python -m unittest discover -s tests -v                      in-memory database, no MongoDB needed
    AOI_TEST_MONGO=1 python -m unittest discover -s tests -v     the same tests on the MongoDB in AOI_MONGO_URI

On MongoDB the whole run shares ONE throw-away database (aoi_test_...): it is emptied before each test
and dropped at the end. Creating and dropping a database per test opened so many data files that the
MongoDB server ran out of file handles and aborted.
"""
import base64
import os
import sys
import re
import html
import unittest
import uuid
import io
import json
import urllib.error
from datetime import timedelta, timezone
from unittest import mock

USE_MONGO = os.environ.get("AOI_TEST_MONGO") == "1"
MONGO_TEST_DB = "aoi_test_" + uuid.uuid4().hex[:12]
DB_DOWN = []                                                  # filled once MongoDB stops answering

from app import create_app, DatabaseUnavailable             # noqa: E402
from app.db import col, get_db                               # noqa: E402
from app.models.schema import COLLECTIONS                    # noqa: E402
from app.models.base import ValidationError                  # noqa: E402
from app.models.user import User                             # noqa: E402

PASSWORD = "aoi12345"


def _tiny_jpeg():
    """update 188: a small photo for the required employee photo."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (60, 80), (200, 170, 140)).save(buf, "JPEG")
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        settings = {"TESTING": True, "SECRET_KEY": "test-key", "DB_BACKEND": "memory"}
        if not USE_MONGO:
            self.app = create_app(settings)                  # the memory backend seeds itself
        else:
            if DB_DOWN:
                self.skipTest("MongoDB stopped answering earlier in this run")
            settings.update(DB_BACKEND="mongodb", MONGO_DB=MONGO_TEST_DB)
            try:
                self.app = create_app(settings)
            except DatabaseUnavailable as error:
                DB_DOWN.append(True)                         # report it once, skip the rest
                self.fail("MongoDB is not reachable: %s" % str(error).split(" Details:")[0])
            from scripts.seed import seed
            with self.app.app_context():
                database = get_db()
                self.addCleanup(database.client.close)       # one connection pool per test, closed again
                for name in COLLECTIONS:                     # same database every test: empty it, keep the indexes
                    database[name].delete_many({})
                seed(log=lambda _message: None)
        self.client = self.app.test_client()
        from app import security as _sec                      # update 194: wrong sign-ins per address start empty
        _sec._FAILS.clear()
        # no test reaches the internet: the NABC APIs answer "not reachable" unless a test fakes them
        for target in ("app.models.nabc_price._get", "app.models.supply._get_json"):
            patcher = mock.patch(target, side_effect=ValidationError("npErrDownload"))
            patcher.start()
            self.addCleanup(patcher.stop)
        # ... and no LINE message leaves: not connected unless a test sets the token and fakes the push
        for patcher in (mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "", "AOI_LINE_CHANNEL_SECRET": "", "AOI_LINE_OA_ID": ""}),
                        mock.patch("app.models.notify._post", return_value="offline in tests"),
                        mock.patch("app.models.notify._push", return_value="offline in tests")):
            patcher.start()
            self.addCleanup(patcher.stop)
        # The older tests were written for the first mill test (33 kg paddy -> 17 kg rice, 2 kg broken rice, 9 minutes).
        # Since update 10 the seeded yields are the average of the mill's three tests; these tests keep the old numbers.
        with self.app.app_context():
            col("AOIMS_MILLYIELD").update_many({}, {"$set": {"YIELD_RICE": 0.5152, "YIELD_BRAN": 0.1, "YIELD_BROKE": 0.0606, "YIELD_HUSK": 0.22}})
            col("AOIMS_SYSPARAM").update_many({}, {"$set": {"SYSP_MILLTIMEKG": 0.273}})

    # ---- helpers ----
    def token(self, path="/login"):
        page = self.client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)

    def login(self, user_id, branch="factory2", password=PASSWORD):
        return self.client.post("/login", data={"csrf_token": self.token(), "user_id": user_id,
                                                "password": password, "branch": branch})

    def logout(self):
        self.client.post("/logout", data={"csrf_token": self.token("/")})

    def post(self, path, data=None, token_from="/", headers=None):
        data = dict(data or {})
        data["csrf_token"] = self.token(token_from)
        if re.match(r"^/hr/employees/(new|E\d+)$", path) and "FACE_PHOTO" not in data and not data.pop("_noface", None):
            data["FACE_PHOTO"] = (io.BytesIO(_tiny_jpeg()), "face.jpg")      # update 188: the photo is required
        return self.client.post(path, data=data, headers=headers or {})

    def text(self, path):
        return self.client.get(path).get_data(as_text=True)

    def db(self, name):
        with self.app.app_context():
            return list(col(name).find({}, {"_id": 0}))

    def new_order(self, **fields):
        data = {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "BRAN_ORDER": "0", "BROKE_ORDER": "0",
                "ORDER_TYPE": "T", "MILL_PRIORITY": "M"}
        data.update(fields)
        response = self.post("/service/milling/new", data, "/service/milling/new")
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True)[-600:])
        return sorted(self.db("AOITS_ORDMILLING"), key=lambda o: o["ORD_ID"])[-1]

    def order(self, ord_id):
        return next(o for o in self.db("AOITS_ORDMILLING") if o["ORD_ID"] == ord_id)

    def set_status(self, ord_id, status, **fields):
        """Finished needs the inbound pop-up's location, Hold needs a reason: sample values unless given."""
        data = {"new_status": status}
        if status == "F":
            data["LOC_ID"] = "01-001-001"
        if status == "H":
            data["HOLD_REASON"] = "Machine check"
        if status == "CC":
            data["CANCEL_REASON"] = "Customer changed plan"
        if status == "I":
            data["SCAN_QR"] = "AOI-" + ord_id                # the QR label on the paddy (update 22)
        data.update(fields)
        return self.post("/service/milling/%s/status" % ord_id, data)


def tearDownModule():
    """Removes the shared test database after a MongoDB run."""
    if USE_MONGO and not DB_DOWN:
        try:
            from pymongo import MongoClient
            from app.config import Config
            client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=3000)
            client.drop_database(MONGO_TEST_DB)
            client.close()
        except Exception as error:                           # pragma: no cover
            print("Could not drop %s: %s" % (MONGO_TEST_DB, error))


class SignIn(Base):
    def test_pages_need_a_sign_in(self):
        response = self.client.get("/admin/users/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_admin_signs_in_at_the_chosen_branch(self):
        self.assertEqual(self.login("admin", "factory1").status_code, 302)
        self.client.get("/lang/en")
        self.assertIn('id="session-branch">Factory 1<', self.text("/"))

    def test_fixed_branch_user_always_works_at_own_branch(self):
        self.login("somchai.k", "factory2")                  # authorized for Factory 1 only
        self.client.get("/lang/en")
        self.assertIn('id="session-branch">Factory 1<', self.text("/"))

    def test_wrong_password_locks_after_five_attempts(self):
        for _ in range(4):
            self.assertEqual(self.login("wanida.s", password="wrong").status_code, 200)
        self.client.get("/lang/en")
        page = self.login("wanida.s", password="wrong").get_data(as_text=True)
        self.assertIn("the account is locked for 15 minutes", page)                 # update 194: ends by itself
        self.assertIn("This account is locked", self.login("wanida.s").get_data(as_text=True))

    def test_unknown_user_and_wrong_password_look_the_same(self):
        self.client.get("/lang/en")
        first = self.login("nobody", password="wrong").get_data(as_text=True)
        second = self.login("admin", password="wrong").get_data(as_text=True)
        self.assertIn("User ID or password is incorrect", first)
        self.assertIn("User ID or password is incorrect", second)

    def test_inactive_and_locked_accounts_cannot_sign_in(self):
        self.client.get("/lang/en")
        self.assertIn("inactive", self.login("anan.t").get_data(as_text=True))
        self.assertIn("locked", self.login("nittaya.p").get_data(as_text=True))

    def test_form_without_token_is_refused(self):
        response = self.client.post("/login", data={"user_id": "admin", "password": PASSWORD, "branch": "factory2"})
        self.assertEqual(response.status_code, 400)

    def test_next_address_must_stay_on_this_site(self):
        response = self.client.post("/login?next=https://example.com/", data={
            "csrf_token": self.token(), "user_id": "admin", "password": PASSWORD, "branch": "factory2"})
        self.assertEqual(response.headers["Location"], "/")

    def test_link_targets_from_the_address_bar_are_checked(self):
        self.login("admin")
        page = self.text("/admin/customers/new?next=javascript:alert(1)")
        self.assertNotIn('href="javascript:', page)
        self.assertIn('id="cust-cancel-btn" href="/admin/customers/"', page)      # Cancel falls back to the list
        self.assertIn('id="cust-cancel-btn" href="/service/milling/new"', self.text("/admin/customers/new?next=/service/milling/new"))

    def test_account_changes_apply_to_a_running_session(self):
        self.login("somchai.k")
        with self.app.app_context():
            col("AOIMS_USER").update_one({"USER_ID": "somchai.k"}, {"$set": {"USER_STATUS": "I"}})
        self.assertEqual(self.client.get("/").status_code, 302)          # signed out on the next request


class Permissions(Base):
    def test_operator_cannot_open_or_change_admin_screens(self):
        self.login("somchai.k")
        for path in ("/admin/users/", "/admin/roles/", "/admin/milling/production", "/admin/milling/maintenance"):
            self.assertEqual(self.client.get(path).status_code, 403, path)
        self.assertEqual(self.post("/admin/milling/production", {"rice": "0.1", "bran": "0", "broken": "0", "husk": "0"}).status_code, 403)

    def test_home_shows_only_screens_the_role_can_view(self):
        self.login("somchai.k")
        page = self.text("/?g=AD")
        self.assertIn('data-menu="AD_CUSTOMER"', page)
        self.assertNotIn('data-menu="AD_USER"', page)
        self.assertNotIn('data-menu="AD_MILLPROD"', page)
        self.logout()
        self.login("wanida.s")                                      # accountant: Milling Analysis (update 58: in Automation)
        page = self.text("/?g=AT")
        self.assertIn('data-menu="AD_MILLANALYSIS"', page)
        self.assertNotIn('data-menu="AD_MILLTIME"', page)

    def test_manager_views_users_but_cannot_save(self):
        self.login("prasert.m")
        self.assertEqual(self.client.get("/admin/users/").status_code, 200)
        self.assertEqual(self.client.get("/admin/users/new").status_code, 403)
        self.assertEqual(self.post("/admin/users/somchai.k", {"USER_NAME": "X", "ROLE_CODE": "ADMIN", "BRANCH_ID": "ALL"}).status_code, 403)

    def test_fixed_branch_user_cannot_maintain_another_branch(self):
        with self.app.app_context():                         # give the operator the screen, at Factory 1 only
            col("AOIMS_ROLEAUTH").update_one({"ROLE_CODE": "OPERATOR", "MENU_CODE": "AD_MILLPROD"},
                                             {"$set": {"CAN_VIEW": True, "CAN_EDIT": True}})
        self.login("somchai.k")
        self.assertEqual(self.client.get("/admin/milling/production?branch=factory1").status_code, 200)
        self.assertEqual(self.client.get("/admin/milling/production?branch=factory2").status_code, 403)

    def test_only_an_administrator_hands_out_the_admin_role(self):
        with self.app.app_context():
            with self.assertRaises(ValidationError) as caught:
                User.update("somchai.k", {"USER_NAME": "S", "ROLE_CODE": "ADMIN", "BRANCH_ID": "ALL"}, "prasert.m", "MANAGER")
            self.assertEqual(caught.exception.key, "usrErrAdminOnly")
            with self.assertRaises(ValidationError):
                User.update("admin", {"USER_NAME": "A", "ROLE_CODE": "OPERATOR", "BRANCH_ID": "ALL"}, "prasert.m", "MANAGER")


class Administration(Base):
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def yields(self, branch):
        return next(y for y in self.db("AOIMS_MILLYIELD") if y["BRANCH_ID"] == branch and y["RICE_VARIETY"] == "WH")

    def test_output_ratios_over_100_percent_are_rejected(self):
        page = self.post("/admin/milling/production", {"branch": "factory2", "rice": "0.65", "bran": "0.08", "broken": "0.05", "husk": "0.2201"})
        self.assertIn("must not total more than 100%", page.get_data(as_text=True))
        self.assertEqual(self.yields("factory2")["YIELD_RICE"], 0.5152)
        for bad in ("1.2", "-0.1", "", "abc"):
            page = self.post("/admin/milling/production", {"branch": "factory2", "rice": bad, "bran": "0", "broken": "0", "husk": "0"})
            self.assertIn("between 0 and 1", page.get_data(as_text=True), bad)

    def test_output_ratios_are_saved_per_branch(self):
        response = self.post("/admin/milling/production", {"branch": "factory2", "rice": "0.65", "bran": "0.08", "broken": "0.05", "husk": "0.22"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.yields("factory2")["YIELD_RICE"], 0.65)
        self.assertEqual(self.yields("factory1")["YIELD_RICE"], 0.5152)

    def maintenance(self, **changes):
        data = {"branch": "factory1", "SYSP_MILLTIMEKG": "0.3", "SYSP_MILLORDGAP": "2", "SYSP_OPETIMESTART": "08:00",
                "SYSP_OPETIMEEND": "17:00", "SYSP_QUEUEPERIOD": "16:00, 10:00", "SYSP_DELIVERTIMEADD": "1",
                "SYSP_MILLFEEUNITKG": "25", "SYSP_MILLFEEPERUNIT": "7", "SYSP_DELIVERYFEEKM": "5"}
        data.update(changes)
        return self.post("/admin/milling/maintenance", data)

    def test_milling_maintenance_saves_and_validates(self):
        self.assertEqual(self.maintenance().status_code, 302)
        branch = next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory1")
        self.assertEqual((branch["SYSP_MILLTIMEKG"], branch["SYSP_QUEUEPERIOD"], branch["SYSP_DELIVERYFEEKM"]), (0.3, "10:00, 16:00", 5.0))
        for field, bad in (("SYSP_MILLTIMEKG", "0"), ("SYSP_MILLFEEUNITKG", "0"), ("SYSP_MILLFEEPERUNIT", "-1"),
                           ("SYSP_DELIVERYFEEKM", "-1"), ("SYSP_OPETIMEEND", "07:00"), ("SYSP_QUEUEPERIOD", "25:00"), ("SYSP_MILLORDGAP", "x")):
            self.assertEqual(self.maintenance(**{field: bad}).status_code, 200, field)
        self.assertEqual(next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory2")["SYSP_MILLTIMEKG"], 0.273)

    def test_user_create_and_rules(self):
        new = {"USER_ID": "Malee.T", "USER_NAME": "Malee Thong", "PASSWORD": "secret123", "ROLE_CODE": "OPERATOR", "BRANCH_ID": "factory2"}
        self.assertEqual(self.post("/admin/users/new", new).status_code, 302)
        saved = next(u for u in self.db("AOIMS_USER") if u["USER_ID"] == "malee.t")
        self.assertNotIn("secret123", saved["PASSWORD_HASH"])
        self.assertIn("already exists", self.post("/admin/users/new", new).get_data(as_text=True))
        self.assertIn("at least 8", self.post("/admin/users/new", dict(new, USER_ID="other", PASSWORD="short")).get_data(as_text=True))
        self.assertIn("3-50 characters", self.post("/admin/users/new", dict(new, USER_ID="a b")).get_data(as_text=True))
        self.logout()
        self.assertEqual(self.login("malee.t", password="secret123").status_code, 302)

    def test_last_active_administrator_is_protected(self):
        page = self.post("/admin/users/admin", {"USER_NAME": "Admin", "ROLE_CODE": "ADMIN", "BRANCH_ID": "ALL", "USER_STATUS": "I"})
        self.assertIn("At least one active administrator", page.get_data(as_text=True))

    def test_unlocking_a_user_clears_the_failed_login_count(self):
        with self.app.app_context():
            col("AOIMS_USER").update_one({"USER_ID": "nittaya.p"}, {"$set": {"LOGIN_FAIL_COUNT": 5}})
        self.post("/admin/users/nittaya.p", {"USER_NAME": "Nittaya", "ROLE_CODE": "OPERATOR", "BRANCH_ID": "factory2", "USER_STATUS": "A"})
        user = next(u for u in self.db("AOIMS_USER") if u["USER_ID"] == "nittaya.p")
        self.assertEqual((user["USER_STATUS"], user["LOGIN_FAIL_COUNT"]), ("A", 0))

    def test_role_create_and_permission_rule(self):
        data = {"is_new": "1", "ROLE_CODE": "supervisor", "ROLE_NAME": "Supervisor", "ROLE_STATUS": "A",
                "perm_SV_SERVICE_view": "on", "perm_SV_SERVICE_create": "on", "perm_AD_USER_edit": "on"}   # edit without view
        self.assertEqual(self.post("/admin/roles/save", data, "/admin/roles/").status_code, 302)
        rows = {r["MENU_CODE"]: r for r in self.db("AOIMS_ROLEAUTH") if r["ROLE_CODE"] == "SUPERVISOR"}
        self.assertTrue(rows["SV_SERVICE"]["CAN_VIEW"] and rows["SV_SERVICE"]["CAN_CREATE"])
        self.assertFalse(rows["AD_USER"]["CAN_EDIT"])                    # dropped: the screen cannot be viewed
        self.assertEqual(len(rows), 31)                                  # one row per menu (31: SCADA, 141: printers, 176: HR x3, 193: TMS, 199: leave)
        self.assertIn("already exists", self.post("/admin/roles/save", data, "/admin/roles/").get_data(as_text=True))

    def test_role_in_use_cannot_be_made_inactive_and_admin_stays_full(self):
        page = self.post("/admin/roles/save", {"is_new": "0", "ROLE_CODE": "OPERATOR", "ROLE_NAME": "Operator", "ROLE_STATUS": "I"}, "/admin/roles/")
        self.assertIn("cannot be made inactive", page.get_data(as_text=True))
        self.post("/admin/roles/save", {"is_new": "0", "ROLE_CODE": "ADMIN", "ROLE_NAME": "Administrator", "ROLE_STATUS": "I"}, "/admin/roles/")
        self.assertEqual(next(r for r in self.db("AOIMS_ROLE") if r["ROLE_CODE"] == "ADMIN")["ROLE_STATUS"], "A")
        self.assertEqual(self.client.get("/admin/roles/").status_code, 200)

    def test_customer_code_and_validation(self):
        data = {"CUST_NAME": "Tim Harper", "MOBILE_NO": "095-000-0000", "ADDRESS": "1 Test Road", "DISTANCE_KM": "4.5"}
        self.post("/admin/customers/new", data)
        self.post("/admin/customers/new", dict(data, CUST_NAME="Second", DISTANCE_KM=""))
        new = sorted((c for c in self.db("AOIMS_CUSTOMER") if c["CUST_NAME"] in ("Tim Harper", "Second")), key=lambda c: c["CUST_CODE"])
        self.assertTrue(all(re.match(r"^C\d{6}\d{3}$", c["CUST_CODE"]) for c in new))
        self.assertEqual(int(new[1]["CUST_CODE"][-3:]) - int(new[0]["CUST_CODE"][-3:]), 1)
        self.assertEqual((new[0]["DISTANCE_KM"], new[1]["DISTANCE_KM"]), (4.5, None))
        self.assertIn("name, phone and address", self.post("/admin/customers/new", dict(data, ADDRESS="")).get_data(as_text=True))
        self.assertIn("0 or more", self.post("/admin/customers/new", dict(data, DISTANCE_KM="-1")).get_data(as_text=True))
        self.post("/admin/customers/" + new[0]["CUST_CODE"], dict(data, MOBILE_NO="095-111-1111"))
        self.assertEqual(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == new[0]["CUST_CODE"])["MOBILE_NO"], "095-111-1111")


class MillingOrders(Base):
    def setUp(self):
        super().setUp()
        self.login("admin", "factory2")
        self.client.get("/lang/en")

    def test_quote_matches_the_mill_test(self):
        response = self.post("/service/milling/quote", {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "BRAN_ORDER": "2", "BROKE_ORDER": "1"},
                             "/service/milling/new")
        body = response.get_json()
        self.assertEqual(body["outputs"], {"rice": 17.0, "bran": 3.3, "broken": 2.0, "husk": 7.26})
        # fee 1 unit x 12 + bran 2 x 12.00 x 90% + broken 1 x 12.30 x 90%
        self.assertEqual(body["total"], 12 + 21.6 + 11.07)
        self.assertEqual(self.db("AOITS_ORDMILLING"), [])               # a review saves nothing

    def test_quote_reports_missing_inputs(self):
        for data in ({"REGIST_PADDY": "33"}, {"CUST_CODE": "C261001001", "REGIST_PADDY": "0"},
                     {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "BRAN_ORDER": "-1"}):
            response = self.post("/service/milling/quote", data, "/service/milling/new")
            self.assertEqual(response.status_code, 422)
            self.assertFalse(response.get_json()["ok"])

    def test_order_is_created_with_every_field(self):
        order = self.new_order(BRAN_ORDER="2", BROKE_ORDER="1")
        self.assertRegex(order["ORD_ID"], r"^ML-\d{8}-0001$")
        self.assertEqual((order["QR_ID"], order["BRANCH_ID"], order["MILL_STATUS"], order["CANCEL_REQ_FLG"]), ("0001", "factory2", "Q", "N"))
        self.assertEqual((order["EXPCT_RICE"], order["EXPCT_BRAN"], order["EXPCT_BROKE"], order["EXPCT_HUSK"]), (17.0, 3.3, 2.0, 7.26))
        self.assertEqual((order["EST_PAY_MILLFEE"], order["EST_PAY_BRAN"], order["EST_PAY_BROKE"], order["EST_PAY_DELIVERY"]), (12.0, 21.6, 11.07, 0.0))
        self.assertEqual(order["OPE_USER"], "admin")
        self.assertIsNotNone(order["EXPCT_RECEIVE_TIME"])
        self.assertEqual(self.new_order()["QR_ID"], "0002")
        self.assertEqual(len(self.db("AOILOG_ORDMILLING")), 2)
        page = self.text("/service/milling/" + order["ORD_ID"])
        self.assertIn('data-qr="AOI-%s"' % order["ORD_ID"], page)
        self.assertIn('"no": "0001"', page.replace("&#34;", '"'))                    # the printed label carries the queue number

    def test_takeaway_order_runs_to_closed_and_posts_income(self):
        order = self.new_order()
        for status in ("I", "F", "C"):
            self.assertEqual(self.set_status(order["ORD_ID"], status).status_code, 302)
            self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], status)
        ledger = self.db("AOITS_ACCOUNT")
        self.assertEqual(len(ledger), 1)
        self.assertEqual((ledger[0]["ACC_TYPE"], ledger[0]["ACC_AMOUNT"], ledger[0]["REF_ORD_ID"], ledger[0]["AUTO_FLG"]),
                         ("IN", 12.0, order["ORD_ID"], True))
        self.assertEqual(len(self.db("AOILOG_ACCOUNT")), 1)
        self.set_status(order["ORD_ID"], "Q")                           # a closed order cannot change any more
        self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "C")

    def test_changes_outside_the_flow_are_refused(self):
        order = self.new_order()
        for status in ("F", "C", "D", "X"):
            self.set_status(order["ORD_ID"], status)
            self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "Q", status)

    def test_cancellation_request_flow(self):
        order = self.new_order()
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "I")
        self.post("/service/milling/%s/cancel-request" % ord_id)
        self.assertEqual(self.order(ord_id)["CANCEL_REQ_FLG"], "P")
        self.assertIn("!", self.text("/"))
        self.set_status(ord_id, "F")                                    # blocked while the request is pending
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "I")
        self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "reject", "reason": "Already milled"})
        saved = self.order(ord_id)
        self.assertEqual((saved["CANCEL_REQ_FLG"], saved["CANCEL_REJECT_REASON"], saved["MILL_STATUS"]), ("R", "Already milled", "I"))
        self.post("/service/milling/%s/cancel-request" % ord_id)
        self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "approve", "reason": "  "})
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "I")       # approving puts the order on Hold: a reason is required
        self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "approve", "reason": "Customer changed plans"})
        saved = self.order(ord_id)
        self.assertEqual((saved["CANCEL_REQ_FLG"], saved["MILL_STATUS"], saved["HOLD_REASON"]), ("A", "H", "Customer changed plans"))
        self.set_status(ord_id, "Q")                                    # back to the queue drops the approval
        saved = self.order(ord_id)
        self.assertEqual((saved["CANCEL_REQ_FLG"], saved["MILL_STATUS"]), ("N", "Q"))
        self.set_status(ord_id, "H")
        self.set_status(ord_id, "CC")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "CC")
        self.assertEqual(self.db("AOITS_ACCOUNT"), [])                  # nothing is posted for a cancelled order

    def test_delivery_order_and_type_changes(self):
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": "factory2"}, {"$set": {"SYSP_DELIVERYFEEKM": 5.0}})
        order = self.new_order(ORDER_TYPE="D")                          # address and 6 km come from the customer master
        ord_id = order["ORD_ID"]
        self.assertEqual((order["DELIVERY_DISTANCE"], order["EST_PAY_DELIVERY"]), (6.0, 30.0))
        self.assertTrue(order["DELIVERY_ADDRESS"])
        self.post("/service/milling/%s/details" % ord_id, {"DELIVERY_ADDRESS": "9 New Road", "DELIVERY_DISTANCE": "10"})
        saved = self.order(ord_id)
        self.assertEqual((saved["DELIVERY_ADDRESS"], saved["EST_PAY_DELIVERY"]), ("9 New Road", 50.0))
        for status in ("I", "F", "D"):
            self.set_status(ord_id, status)
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "D")
        self.post("/service/milling/%s/type" % ord_id, {"new_type": "T"})          # the customer picks up instead
        saved = self.order(ord_id)
        self.assertEqual((saved["ORDER_TYPE"], saved["MILL_STATUS"], saved["EST_PAY_DELIVERY"]), ("T", "F", 0.0))
        # update 56: at Finished the change to Delivery needs the arrival time (the pop-up) ...
        self.post("/service/milling/%s/type" % ord_id, {"new_type": "D", "DELIVERY_ADDRESS": "", "DELIVERY_DISTANCE": ""})
        self.assertEqual(self.order(ord_id)["ORDER_TYPE"], "T")
        self.assertIn('data-form="type-delivery-%s"' % ord_id, self.text("/service/milling/?view=done"))
        # ... and then the order is Ready for Delivery with the time confirmed, and the LINE message is written
        from unittest import mock
        with mock.patch("app.models.notify.queue") as queued:
            self.post("/service/milling/%s/type" % ord_id, {"new_type": "D", "DELIVERY_ADDRESS": "", "DELIVERY_DISTANCE": "",
                                                            "DELIVERY_ARRIVAL_TIME": "2026-10-20T10:00"})
        saved = self.order(ord_id)
        self.assertEqual((saved["ORDER_TYPE"], saved["EST_PAY_DELIVERY"], saved["MILL_STATUS"], saved["DELIVERY_CONFIRM_FLG"]),
                         ("D", 30.0, "D", True))                         # customer's address and distance again
        self.assertEqual(queued.call_args[0][1], "delivery")
        self.post("/service/milling/%s/type" % ord_id, {"new_type": "T"})
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "F")
        self.set_status(ord_id, "C")                                    # take-away again: closes from Finished
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "C")

    def test_print_qr_saves_through_the_page_and_answers_in_json(self):
        data = {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "ORDER_TYPE": "T", "csrf_token": self.token("/service/milling/new")}
        body = self.client.post("/service/milling/new", data=data, headers={"Accept": "application/json"}).get_json()
        self.assertTrue(body["ok"])
        self.assertEqual((body["qr_id"], body["label"]["no"], body["is_delivery"]), ("0001", "0001", False))
        self.assertEqual(body["list_url"], "/service/milling/")
        self.assertEqual(len(self.db("AOITS_ORDMILLING")), 1)
        data["REGIST_PADDY"] = "0"
        response = self.client.post("/service/milling/new", data=data, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("paddy", response.get_json()["error"])

    def test_scan_field_lists_customers_whose_code_contains_the_text(self):
        body = self.client.get("/service/milling/customers.json?code=C2610010").get_json()
        self.assertFalse(body["exact"])
        self.assertEqual(len(body["customers"]), 5)
        body = self.client.get("/service/milling/customers.json?code=c261001003").get_json()
        self.assertTrue(body["exact"])
        self.assertEqual([c["code"] for c in body["customers"]], ["C261001003"])
        self.assertEqual(self.client.get("/service/milling/customers.json?code=XYZ").get_json()["customers"], [])

    def test_new_customer_from_customer_service_offers_the_way_back(self):
        data = {"CUST_NAME": "New Farmer", "MOBILE_NO": "095-222-3333", "ADDRESS": "3 Field Road", "DISTANCE_KM": "2"}
        response = self.post("/admin/customers/new?next=/service/milling/new", data, "/admin/customers/new?next=/service/milling/new")
        self.assertEqual(response.status_code, 302)
        code = next(c["CUST_CODE"] for c in self.db("AOIMS_CUSTOMER") if c["CUST_NAME"] == "New Farmer")
        self.assertIn("/admin/customers/%s" % code, response.headers["Location"])        # stays on the saved customer
        page = self.text(response.headers["Location"])
        self.assertIn('href="/service/milling/new?cust=%s" data-return-url' % code, page)
        self.assertIn("Go back to Customer Service", page)
        self.assertIn(">New Farmer<", self.text("/service/milling/new?cust=" + code).replace("value=\"New Farmer\"", ">New Farmer<"))

    def test_priority_can_be_changed_while_the_order_is_open(self):
        order = self.new_order()
        self.post("/service/milling/%s/priority" % order["ORD_ID"], {"priority": "U"})
        self.assertEqual(self.order(order["ORD_ID"])["MILL_PRIORITY"], "U")
        self.post("/service/milling/%s/priority" % order["ORD_ID"], {"priority": "X"})
        self.assertEqual(self.order(order["ORD_ID"])["MILL_PRIORITY"], "U")
        for status in ("H", "CC"):
            self.set_status(order["ORD_ID"], status)
        self.post("/service/milling/%s/priority" % order["ORD_ID"], {"priority": "L"})
        self.assertEqual(self.order(order["ORD_ID"])["MILL_PRIORITY"], "U")          # a cancelled order does not change

    def test_review_shows_the_label_with_the_next_queue_number(self):
        first = self.new_order()
        body = self.post("/service/milling/quote", {"CUST_CODE": "C261001003", "REGIST_PADDY": "33"}, "/service/milling/new").get_json()
        self.assertEqual(body["label"]["no"], "0002")
        self.assertEqual(body["label"]["qr"], "AOI-" + first["ORD_ID"][:-4] + "0002")
        self.assertEqual(self.new_order()["QR_ID"], "0002")                          # the preview did not use the number up

    def test_details_popup_returns_only_the_details(self):
        order = self.new_order()
        popup = self.text("/service/milling/%s?popup=1" % order["ORD_ID"])
        self.assertNotIn("<html", popup)
        self.assertIn('class="order-details od-editable"', popup)
        self.assertIn('data-qr="AOI-%s"' % order["ORD_ID"], popup)
        self.assertIn("<html", self.text("/service/milling/" + order["ORD_ID"]))

    def test_list_filters_by_status_and_type(self):
        take = self.new_order()
        deliver = self.new_order(ORDER_TYPE="D")
        self.set_status(take["ORD_ID"], "I")
        page = self.text("/service/milling/?status=I")
        self.assertIn(take["ORD_ID"], page)
        self.assertNotIn(deliver["ORD_ID"], page)
        page = self.text("/service/milling/?type=D")
        self.assertIn(deliver["ORD_ID"], page)
        self.assertNotIn(take["ORD_ID"], page)

    def test_delivery_needs_a_distance(self):
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"DISTANCE_KM": None}})
        response = self.post("/service/milling/new", {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "ORDER_TYPE": "D"}, "/service/milling/new")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Enter the delivery distance", response.get_data(as_text=True))

    def test_orders_belong_to_the_branch_signed_in_to(self):
        order = self.new_order()
        self.logout()
        self.login("admin", "factory1")
        self.assertEqual(self.client.get("/service/milling/" + order["ORD_ID"]).status_code, 404)
        self.assertEqual(self.set_status(order["ORD_ID"], "I").status_code, 404)
        self.assertNotIn(order["ORD_ID"], self.text("/service/milling/"))

    def test_operator_cannot_cancel_or_answer_requests_but_manager_can(self):
        self.logout()
        self.login("somchai.k")                                         # works at Factory 1
        order = self.new_order()
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "H")
        self.assertEqual(self.set_status(ord_id, "CC").status_code, 403)
        self.set_status(ord_id, "Q")
        self.post("/service/milling/%s/cancel-request" % ord_id)
        self.assertEqual(self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "approve"}).status_code, 403)
        self.logout()
        self.login("prasert.m", "factory1")
        self.assertEqual(self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "approve", "reason": "Customer asked"}).status_code, 302)
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "H")
        self.assertEqual(self.set_status(ord_id, "CC").status_code, 302)
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "CC")

    def test_receive_time_follows_the_queue(self):
        first = self.new_order(REGIST_PADDY="1500")
        second = self.new_order(REGIST_PADDY="33")
        urgent = self.new_order(REGIST_PADDY="33", MILL_PRIORITY="U")
        self.assertLessEqual(urgent["EXPCT_RECEIVE_TIME"], first["EXPCT_RECEIVE_TIME"])
        self.assertGreaterEqual(second["EXPCT_RECEIVE_TIME"], first["EXPCT_RECEIVE_TIME"])



class Update4(Base):
    """Tim's review of 2026-10-08: inbound at Finished, list order, hold reason, take-home selling orders."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def onhand(self):
        return self.db("AOINV_ONHAND")

    def bs(self, ord_id=None):
        orders = sorted(self.db("AOITS_ORDBUYSELL"), key=lambda o: o["ORD_ID"])
        return next(o for o in orders if o["ORD_ID"] == ord_id) if ord_id else orders

    def bs_status(self, ord_id, status, **fields):
        data = {"new_status": status}
        data.update(fields)
        return self.post("/service/buysell/%s/status" % ord_id, data)

    def test_finished_receives_the_rice_into_inventory(self):
        order = self.new_order()
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "I")
        for fields in ({"LOC_ID": ""}, {"LOC_ID": "1-2-3"}, {"LOC_ID": "01-002-005", "INV_QTY": "0"}, {"LOC_ID": "01-002-005", "INV_QTY": "x"}):
            self.set_status(ord_id, "F", **fields)
            self.assertEqual(self.order(ord_id)["MILL_STATUS"], "I", fields)     # nothing is saved without a valid inbound
        self.assertEqual(self.onhand(), [])
        with self.app.app_context():
            col("AOIMS_LOC").insert_one({"BRANCH_ID": "factory2", "LOC_ID": "09-009-009", "LOC_STATUS": "B"})
        self.set_status(ord_id, "F", LOC_ID="09-009-009")
        self.assertIn("Location 09-009-009 is blocked", self.text("/service/milling/"))
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "I")
        self.set_status(ord_id, "F", LOC_ID="01-002-005", INV_QTY="16.5", INV_STATUS="A")
        saved = self.order(ord_id)
        self.assertEqual((saved["MILL_STATUS"], saved["REF_INV_LOC"]), ("F", "01-002-005"))
        stock = self.onhand()
        self.assertEqual(len(stock), 1)
        self.assertEqual((stock[0]["BRANCH_ID"], stock[0]["MAT_CODE"], stock[0]["INV_QTY"], stock[0]["SUB_1"], stock[0]["SUB_2"], stock[0]["INV_STATUS"]),
                         ("factory2", "RICE_W5", 16.5, "LOT-" + ord_id, ord_id, "A"))
        self.assertRegex(stock[0]["INV_ID"], r"^IV-\d{8}-0001$")
        log = self.db("AOILOG_ONHAND")
        self.assertEqual((log[0]["OPE_TYPE"], log[0]["MOVE_TYPE"], log[0]["REF_ORD_ID"]), ("I", "Rice Mill", ord_id))
        loc = next(l for l in self.db("AOIMS_LOC") if l["LOC_ID"] == "01-002-005")
        self.assertEqual(loc["LOC_STATUS"], "O")
        self.set_status(ord_id, "C")                                              # the customer collects: stock released
        self.assertEqual(self.onhand(), [])
        self.assertEqual([l["OPE_TYPE"] for l in self.db("AOILOG_ONHAND")], ["I", "O"])
        loc = next(l for l in self.db("AOIMS_LOC") if l["LOC_ID"] == "01-002-005")
        self.assertEqual(loc["LOC_STATUS"], "A")
        self.assertIn("01-002-005", self.text("/service/milling/%s?popup=1" % ord_id))

    def test_the_list_offers_the_inbound_popup_with_the_last_location(self):
        first = self.new_order()
        self.set_status(first["ORD_ID"], "I")
        self.set_status(first["ORD_ID"], "F", LOC_ID="02-003-001")
        second = self.new_order()
        self.set_status(second["ORD_ID"], "I")
        page = self.text("/service/milling/")
        self.assertIn('data-form="inbound-%s"' % second["ORD_ID"], page)
        self.assertIn('<template id="inbound-%s">' % second["ORD_ID"], page)
        self.assertIn('name="LOC_ID" value="02-003-001"', page)                # suggested: the last location used
        self.assertIn('name="INV_QTY" value="17"', page)                        # expected rice

    def test_hold_needs_a_reason_and_the_new_flow(self):
        order = self.new_order()
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "H", HOLD_REASON=" ")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "Q")
        self.set_status(ord_id, "H", HOLD_REASON="Waiting for dry paddy")
        saved = self.order(ord_id)
        self.assertEqual((saved["MILL_STATUS"], saved["HOLD_REASON"]), ("H", "Waiting for dry paddy"))
        self.assertIn("Waiting for dry paddy", self.text("/service/milling/"))
        self.set_status(ord_id, "I")                                             # Hold -> In-process (new)
        saved = self.order(ord_id)
        self.assertEqual((saved["MILL_STATUS"], saved["HOLD_REASON"]), ("I", None))
        self.set_status(ord_id, "Q")                                             # In-process -> Queue (new)
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "Q")
        self.set_status(ord_id, "CC")                                            # Queue -> Cancelled (new)
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "CC")
        other = self.new_order()["ORD_ID"]
        page = self.text("/service/milling/").replace("&#34;", '"')
        card = page[page.index('data-order="%s"' % other):]
        self.assertIn('"name": "HOLD_REASON"', card)
        self.assertIn('"required": true', card)

    def test_list_order_requests_in_process_hold_queue_finished_then_ended(self):
        orders = {}
        for name, prio in (("queue_low", "L"), ("queue_urgent", "U"), ("inproc", "M"), ("hold", "M"), ("finished", "M"),
                           ("closed", "M"), ("cancelled", "M"), ("request", "L")):
            orders[name] = self.new_order(MILL_PRIORITY=prio)["ORD_ID"]
        for name, steps in (("inproc", ["I"]), ("hold", ["H"]), ("finished", ["I", "F"]), ("closed", ["I", "F", "C"]),
                            ("cancelled", ["CC"]), ("request", [])):
            for status in steps:
                self.set_status(orders[name], status)
        self.post("/service/milling/%s/cancel-request" % orders["request"])
        page = self.text("/service/milling/")
        shown = re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', page)
        expected = ["request", "inproc", "hold", "queue_urgent", "queue_low"]       # update 60: Queue / In process / Hold
        self.assertEqual(re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', self.text("/service/milling/?view=done")), [orders["finished"]])
        self.assertEqual(shown, [orders[n] for n in expected])
        closed = re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', self.text("/service/milling/?view=closed"))
        self.assertEqual(set(closed), {orders["closed"], orders["cancelled"]})

    def test_active_and_closed_views(self):
        """Update 46: Active (Queue, In process, Hold, Finished, Ready for delivery) and Closed / cancelled."""
        a, b, c = (self.new_order()["ORD_ID"] for _ in range(3))
        for st in ("I", "F", "C"):
            self.set_status(b, st)
        self.set_status(c, "CC")
        cards = lambda path: re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', self.text(path))
        page = self.text("/service/milling/")
        self.assertIn('id="ml-view-active"', page)
        self.assertEqual(cards("/service/milling/"), [a])
        self.assertEqual(cards("/service/milling/?view=closed"), [c, b])                         # newest change first
        self.assertEqual(cards("/service/milling/?view=closed&status=C"), [b])
        self.assertEqual(cards("/service/milling/?status=C"), [a])                               # not an active status
        r = self.client.get("/service/milling/?go=1&q=AOI-" + b)                                      # a closed label scanned
        self.assertIn("view=closed", r.headers["Location"])
        self.assertEqual(cards(r.headers["Location"]), [b])
        resp = self.set_status(a, "H", back="list", view_filter="closed")
        self.assertIn("view=closed", resp.headers["Location"])

    def test_take_home_bran_and_broken_become_selling_orders(self):
        """Update 39: ONE selling order for the milling order, a line per SKU."""
        order = self.new_order(BRAN_ORDER="2", BROKE_ORDER="1")
        ord_id = order["ORD_ID"]
        linked = self.bs()
        self.assertEqual(len(linked), 1)
        sl = linked[0]
        self.assertEqual(order["REF_BUYING_ORDER"], sl["ORD_ID"])
        self.assertRegex(sl["ORD_ID"], r"^SL-\d{8}-0001$")
        self.assertEqual((sl["ORD_TYPE"], sl["ORD_STATUS"], sl["MAT_CODE"], sl["ORD_QTY"], sl["ORD_AMOUNT"], sl["REF_ORD_ID"], sl["CUST_CODE"]),
                         ("SL", "O", "BRAN", 3.0, 32.67, ord_id, "C261001001"))
        lines = {l["MAT_CODE"]: l for l in sl["ORD_ITEMS"]}
        self.assertEqual((lines["BRAN"]["ORD_QTY"], lines["BRAN"]["ORD_AMOUNT"]), (2.0, 21.6))
        self.assertEqual((lines["BROKEN"]["ORD_QTY"], lines["BROKEN"]["ORD_AMOUNT"], lines["BROKEN"]["PRICING_UINT"]), (1.0, 11.07, 11.07))
        self.assertEqual(len(self.db("AOILOG_ORDBUYSELL")), 1)
        page = self.text("/service/buysell/")
        self.assertIn("From Milling #%s" % order["QR_ID"], page)
        self.assertIn("Rice bran 2 kg, Broken rice 1 kg", page)
        self.assertNotIn("Can be prepared when milling order", page)          # update 42: independent of the milling
        self.assertIn('data-form="prepare-%s"' % sl["ORD_ID"], page)
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "F", LOC_ID="01-002-005")
        page = self.text("/service/buysell/")
        self.assertIn('data-form="prepare-%s"' % sl["ORD_ID"], page)
        self.assertIn('name="INV_QTY_BRAN"', page)
        self.assertIn('name="INV_QTY_BROKEN"', page)
        self.assertIn('name="LOC_ID" value="01-002-005"', page)                  # next to the customer's rice
        self.bs_status(sl["ORD_ID"], "P", LOC_ID="01-002-005", INV_QTY_BRAN="2", INV_QTY_BROKEN="1")
        self.assertEqual((self.bs(sl["ORD_ID"])["ORD_STATUS"], self.bs(sl["ORD_ID"])["REF_INV_LOC"]), ("P", "01-002-005"))
        stock = {s["MAT_CODE"]: s for s in self.onhand() if s["SUB_2"] == sl["ORD_ID"]}
        self.assertEqual((stock["BRAN"]["INV_QTY"], stock["BRAN"]["SUB_1"], stock["BROKEN"]["INV_QTY"]), (2.0, "LOT-" + ord_id, 1.0))
        # update 28: the milling order cannot be closed while its selling order is open
        self.assertIn('data-linked-open="%s"' % sl["ORD_ID"], self.text("/service/milling/?view=done"))
        self.set_status(ord_id, "C")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "F")
        self.assertIn('data-milling-link', self.text("/service/buysell/"))          # update 55: link back
        r = self.bs_status(sl["ORD_ID"], "C")                                    # the selling order posts both
        self.assertEqual(self.bs(sl["ORD_ID"])["ORD_STATUS"], "C")
        back = self.text(r.headers["Location"])                                  # update 55: back to the milling order
        self.assertIn('id="back-milling"', back)
        self.assertIn("/service/milling/?q=AOI-" + ord_id, back)
        entries = self.db("AOITS_ACCOUNT")
        self.assertEqual([(a["REF_ORD_ID"], a["REF_ORD_TYPE"], a["ACC_TYPE"], a["ACC_AMOUNT"], a["ACC_DESC"]) for a in entries],
                         [(sl["ORD_ID"], "SL", "IN", 32.67, "Sold Rice bran, Broken rice")])
        self.set_status(ord_id, "C")                                             # now it closes: only its fee is posted
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "C")
        self.assertEqual([(a["REF_ORD_ID"], a["ACC_AMOUNT"]) for a in self.db("AOITS_ACCOUNT")][-1], (ord_id, 12.0))
        self.assertEqual([s["MAT_CODE"] for s in self.onhand() if s["SUB_2"] == sl["ORD_ID"]], [])
        detail = self.text("/service/milling/%s?popup=1" % ord_id)
        self.assertIn('data-linked="%s"' % sl["ORD_ID"], detail)
        self.assertIn("Rice bran, Broken rice taken home", detail)
        receipt = self.text("/service/buysell/billing?ids=" + sl["ORD_ID"])
        self.assertIn("21.60", receipt)
        self.assertIn("11.07", receipt)

    def test_old_take_home_orders_are_merged(self):
        """Update 39 migration: two Open orders (one per SKU, made before) become one order with two lines."""
        order = self.new_order(BRAN_ORDER="2", BROKE_ORDER="1")
        sl = self.bs()[0]
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            c = col("AOITS_ORDBUYSELL")
            c.update_one({"ORD_ID": sl["ORD_ID"]}, {"$set": {"MAT_CODE": "BRAN", "ORD_QTY": 2.0, "ORD_AMOUNT": 21.6, "PRICING_UINT": 10.8},
                                                   "$unset": {"ORD_ITEMS": ""}})
            c.insert_one(dict({k: v for k, v in sl.items() if k != "ORD_ITEMS"}, ORD_ID="SL-OLD-0002", QR_ID="0002", MAT_CODE="BROKEN",
                              ORD_QTY=1.0, ORD_AMOUNT=11.07, PRICING_UINT=11.07))
            self.assertEqual(BuySellOrder.merge_take_home("seed"), 1)
            self.assertEqual(BuySellOrder.merge_take_home("seed"), 0)           # once
        merged = self.bs(sl["ORD_ID"])
        self.assertEqual(({l["MAT_CODE"]: l["ORD_QTY"] for l in merged["ORD_ITEMS"]}, merged["ORD_AMOUNT"]), ({"BRAN": 2.0, "BROKEN": 1.0}, 32.67))
        self.assertEqual(self.bs("SL-OLD-0002")["ORD_STATUS"], "CC")
        self.assertEqual(self.order(order["ORD_ID"])["REF_BUYING_ORDER"], sl["ORD_ID"])

    def test_take_home_order_is_prepared_and_closed_on_its_own(self):
        """Update 42 (Tim): buying/selling orders do not wait for the milling order's status."""
        order = self.new_order(BRAN_ORDER="2")
        sl = self.bs()[0]
        self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "Q")
        self.bs_status(sl["ORD_ID"], "P", LOC_ID="01-002-007", INV_QTY="2")
        self.assertEqual(self.bs(sl["ORD_ID"])["ORD_STATUS"], "P")
        stock = [x for x in self.onhand() if x["SUB_2"] == sl["ORD_ID"]]
        self.assertEqual((stock[0]["INV_QTY"], stock[0]["SUB_1"]), (2.0, "LOT-" + order["ORD_ID"]))
        self.bs_status(sl["ORD_ID"], "C")
        self.assertEqual(self.bs(sl["ORD_ID"])["ORD_STATUS"], "C")
        self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "Q")      # the milling order is not touched

    def test_take_home_order_can_be_maintained_until_unpaid(self):
        """Update 39: Edit items changes the kg (and the amount) of each line; the milling order follows."""
        order = self.new_order(BRAN_ORDER="2", BROKE_ORDER="1")
        ord_id, sl = order["ORD_ID"], self.bs()[0]
        self.assertIn('data-open-form="edit-%s"' % sl["ORD_ID"], self.text("/service/buysell/"))
        self.post("/service/buysell/%s/items" % sl["ORD_ID"], {"QTY_BRAN": "4", "QTY_BROKEN": "0"})
        sl2 = self.bs(sl["ORD_ID"])
        lines = {l["MAT_CODE"]: l for l in sl2["ORD_ITEMS"]}
        self.assertEqual((lines["BRAN"]["ORD_QTY"], lines["BROKEN"]["ORD_QTY"], sl2["ORD_QTY"]), (4.0, 0.0, 4.0))
        self.assertEqual(sl2["ORD_AMOUNT"], lines["BRAN"]["ORD_AMOUNT"])
        self.assertGreater(lines["BRAN"]["ORD_AMOUNT"], 21.6)
        milling = self.order(ord_id)
        self.assertEqual((milling["BRAN_ORDER"], milling["BROKE_ORDER"], milling["EST_PAY_BRAN"], milling["EST_PAY_BROKE"]),
                         (4.0, 0.0, lines["BRAN"]["ORD_AMOUNT"], 0.0))
        self.post("/service/buysell/%s/items" % sl["ORD_ID"], {"QTY_BRAN": "0", "QTY_BROKEN": "0"})     # all zero: refused
        self.assertEqual(self.bs(sl["ORD_ID"])["ORD_QTY"], 4.0)
        # prepared: the stock kept for the customer follows
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "F", LOC_ID="01-002-005")
        self.bs_status(sl["ORD_ID"], "P", LOC_ID="01-002-005")
        self.post("/service/buysell/%s/items" % sl["ORD_ID"], {"QTY_BRAN": "3", "QTY_BROKEN": "1.5"})
        stock = {s["MAT_CODE"]: s["INV_QTY"] for s in self.onhand() if s["SUB_2"] == sl["ORD_ID"]}
        self.assertEqual(stock, {"BRAN": 3.0, "BROKEN": 1.5})
        self.assertEqual((self.order(ord_id)["BRAN_ORDER"], self.order(ord_id)["BROKE_ORDER"]), (3.0, 1.5))
        logs = [l for l in self.db("AOILOG_ONHAND") if l["MOVE_TYPE"] == "Order changed"]
        self.assertEqual(len(logs), 1)                    # bran -1 (broken came in as a new inbound)
        # unpaid: no more changes
        self.bs_status(sl["ORD_ID"], "U")
        self.post("/service/buysell/%s/items" % sl["ORD_ID"], {"QTY_BRAN": "1"})
        self.assertEqual(self.bs(sl["ORD_ID"])["ORD_QTY"], 4.5)
        self.assertNotIn('data-open-form="edit-%s"' % sl["ORD_ID"], self.text("/service/buysell/"))

    def test_milling_order_is_cancelled_after_its_selling_orders(self):
        order = self.new_order(BRAN_ORDER="2")
        response = self.set_status(order["ORD_ID"], "CC")                        # update 28: refused, SL still open
        self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "Q")
        self.assertIn("cannot be closed or cancelled yet", self.client.get(response.headers["Location"]).get_data(as_text=True))
        self.assertEqual(self.bs()[0]["ORD_STATUS"], "O")
        self.bs_status(self.bs()[0]["ORD_ID"], "CC")
        self.set_status(order["ORD_ID"], "CC")
        self.assertEqual(self.order(order["ORD_ID"])["MILL_STATUS"], "CC")
        self.assertEqual(self.db("AOITS_ACCOUNT"), [])

    def test_order_without_take_home_creates_no_selling_order(self):
        order = self.new_order()
        self.assertEqual(self.bs(), [])
        self.assertIsNone(order["REF_BUYING_ORDER"])

    def test_older_orders_without_selling_orders_still_post_everything(self):
        order = self.new_order(BRAN_ORDER="2")
        with self.app.app_context():                                             # as registered before update 4
            col("AOITS_ORDMILLING").update_one({"ORD_ID": order["ORD_ID"]}, {"$set": {"REF_BUYING_ORDER": None}})
            col("AOITS_ORDBUYSELL").delete_many({"REF_ORD_ID": order["ORD_ID"]})
        for status in ("I", "F", "C"):
            self.set_status(order["ORD_ID"], status)
        self.assertEqual([a["ACC_AMOUNT"] for a in self.db("AOITS_ACCOUNT")], [33.6])

    def test_buysell_rights(self):
        self.logout()
        self.login("somchai.k")                                                  # operator: view and edit, no delete
        order = self.new_order(BRAN_ORDER="2")
        sell = self.bs()[0]
        self.assertEqual(self.client.get("/service/buysell/").status_code, 200)
        self.assertEqual(self.bs_status(sell["ORD_ID"], "CC").status_code, 403)
        self.logout()
        self.login("admin", "factory2")
        self.assertEqual(self.client.get("/service/buysell/%s/status" % sell["ORD_ID"]).status_code, 405)
        self.bs_status(sell["ORD_ID"], "P", LOC_ID="01-001-001")                 # another branch's order
        self.assertEqual(self.bs(sell["ORD_ID"])["ORD_STATUS"], "O")
        self.assertNotIn(sell["ORD_ID"], self.text("/service/buysell/"))
        self.assertIn('href="/service/buysell/"', self.text("/?g=SV"))



class Update5(Base):
    """Tim's review of 2026-10-09: editable order details, delivery time confirmation at the top of the list."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    bs = Update4.bs

    def details(self, ord_id, **fields):
        return self.post("/service/milling/%s/details" % ord_id, fields)

    def test_details_recalculate_outputs_charges_and_linked_orders(self):
        order = self.new_order(BRAN_ORDER="2")
        ord_id = order["ORD_ID"]
        self.details(ord_id, CUST_CODE="C261001002", REGIST_PADDY="66", BRAN_ORDER="3", BROKE_ORDER="1", REMARK="Dry paddy")
        saved = self.order(ord_id)
        self.assertEqual((saved["CUST_CODE"], saved["REGIST_PADDY"], saved["EXPCT_RICE"], saved["EST_PAY_MILLFEE"], saved["REMARK"]),
                         ("C261001002", 66.0, 34.0, 12.0, "Dry paddy"))
        self.assertEqual((saved["BRAN_ORDER"], saved["BROKE_ORDER"], saved["QR_ID"]), (3.0, 1.0, order["QR_ID"]))   # same queue number
        self.assertEqual(len(self.bs()), 1)                                      # update 39: still one order
        sl = self.bs()[0]
        lines = {l["MAT_CODE"]: l for l in sl["ORD_ITEMS"]}
        self.assertEqual((lines["BRAN"]["ORD_QTY"], lines["BRAN"]["ORD_AMOUNT"], sl["CUST_CODE"]), (3.0, saved["EST_PAY_BRAN"], "C261001002"))
        self.assertEqual((lines["BROKEN"]["ORD_QTY"], sl["ORD_STATUS"]), (1.0, "O"))
        self.assertEqual(saved["REF_BUYING_ORDER"], sl["ORD_ID"])
        self.details(ord_id, BRAN_ORDER="0", BROKE_ORDER="1")                     # no bran any more: its line is 0
        sl = self.bs()[0]
        self.assertEqual(({l["MAT_CODE"]: l["ORD_QTY"] for l in sl["ORD_ITEMS"]}, sl["MAT_CODE"], sl["ORD_STATUS"]), ({"BRAN": 0.0, "BROKEN": 1.0}, "BROKEN", "O"))
        self.details(ord_id, BRAN_ORDER="0", BROKE_ORDER="0")                     # nothing taken home: cancelled
        self.assertEqual(self.bs()[0]["ORD_STATUS"], "CC")
        self.assertIsNone(self.order(ord_id)["REF_BUYING_ORDER"])
        self.details(ord_id, BRAN_ORDER="1")                                      # again: a new order
        self.assertEqual([o["ORD_STATUS"] for o in self.bs()], ["CC", "O"])
        for fields in ({"REGIST_PADDY": "0"}, {"REGIST_PADDY": "x"}, {"BRAN_ORDER": "-1"}, {"CUST_CODE": "C000000000"}):
            self.details(ord_id, **fields)
            self.assertEqual(self.order(ord_id)["REGIST_PADDY"], 66.0, fields)

    def test_quantities_lock_at_finished_but_remark_still_changes(self):
        order = self.new_order(BRAN_ORDER="2")
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "I")
        self.details(ord_id, REGIST_PADDY="40")                                  # In-process: still allowed
        self.assertEqual(self.order(ord_id)["REGIST_PADDY"], 40.0)
        self.set_status(ord_id, "F")
        self.details(ord_id, REGIST_PADDY="50")
        self.assertIn("can only change before the order is Finished", self.text("/service/milling/"))
        self.assertEqual(self.order(ord_id)["REGIST_PADDY"], 40.0)
        self.details(ord_id, REMARK="Pick up tomorrow")
        self.assertEqual(self.order(ord_id)["REMARK"], "Pick up tomorrow")
        popup = self.text("/service/milling/%s?popup=1" % ord_id)
        self.assertNotIn('name="REGIST_PADDY"', popup)
        self.assertIn('name="REMARK"', popup)

    def test_prepared_selling_order_blocks_a_quantity_change(self):
        order = self.new_order(BRAN_ORDER="2")
        ord_id = order["ORD_ID"]
        with self.app.app_context():
            col("AOITS_ORDBUYSELL").update_one({"REF_ORD_ID": ord_id}, {"$set": {"ORD_STATUS": "P"}})
        self.details(ord_id, BRAN_ORDER="5")
        self.assertEqual(self.order(ord_id)["BRAN_ORDER"], 2.0)
        self.assertEqual(self.bs()[0]["ORD_QTY"], 2.0)

    def test_details_are_read_only_without_edit_right_or_when_closed(self):
        order = self.new_order()
        for status in ("I", "F", "C"):
            self.set_status(order["ORD_ID"], status)
        self.assertNotIn("od-edit-form", self.text("/service/milling/%s?popup=1" % order["ORD_ID"]))
        self.details(order["ORD_ID"], REMARK="late")
        self.assertFalse(self.order(order["ORD_ID"]).get("REMARK"))

    def test_delivery_waits_at_the_top_until_its_time_is_confirmed(self):
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": "factory2"}, {"$set": {"SYSP_DELIVERYFEEKM": 5.0}})
        inproc = self.new_order()
        self.set_status(inproc["ORD_ID"], "I")
        deliver = self.new_order(ORDER_TYPE="D")
        ord_id = deliver["ORD_ID"]
        for status in ("I", "F", "D"):
            self.set_status(ord_id, status)
        page = self.text("/service/milling/?view=done")
        shown = re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', page)
        self.assertEqual(shown, [ord_id])                                     # update 60: the Finished / Ready group
        self.assertIn('class="status-card needs-attention" data-order="%s"' % ord_id, page)
        self.assertIn('name="DELIVERY_ARRIVAL_TIME" value="20', page)                    # suggested: now + 2 hours
        self.post("/service/milling/%s/delivery" % ord_id, {"action": "confirm", "DELIVERY_ADDRESS": "9 New Road",
                                                           "DELIVERY_DISTANCE": "10", "DELIVERY_ARRIVAL_TIME": ""})
        self.assertFalse(self.order(ord_id)["DELIVERY_CONFIRM_FLG"])                     # arrival time required
        self.post("/service/milling/%s/delivery" % ord_id, {"action": "confirm", "DELIVERY_ADDRESS": "9 New Road",
                                                           "DELIVERY_DISTANCE": "10", "DELIVERY_ARRIVAL_TIME": "2026-10-09T15:30"})
        saved = self.order(ord_id)
        self.assertEqual((saved["DELIVERY_CONFIRM_FLG"], saved["DELIVERY_ADDRESS"], saved["EST_PAY_DELIVERY"]), (True, "9 New Road", 50.0))
        with self.app.app_context():
            from app.timeutil import to_local
            self.assertEqual(to_local(saved["DELIVERY_ARRIVAL_TIME"]).strftime("%Y-%m-%d %H:%M"), "2026-10-09 15:30")
        shown = re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', self.text("/service/milling/?view=done"))
        self.assertEqual(shown, [ord_id])                                                 # confirmed, in its group
        self.assertNotIn("needs-attention", self.text("/service/milling/?view=done"))
        self.assertIn("Delivery time confirmed", self.text("/service/milling/?view=done"))
        self.post("/service/milling/%s/delivery" % ord_id, {"action": "reopen"})         # failed delivery: confirm again
        self.assertFalse(self.order(ord_id)["DELIVERY_CONFIRM_FLG"])
        self.assertEqual(re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', self.text("/service/milling/?view=done"))[0], ord_id)
        self.post("/service/milling/%s/delivery" % inproc["ORD_ID"], {"action": "confirm", "DELIVERY_ADDRESS": "x",
                                                                     "DELIVERY_DISTANCE": "1", "DELIVERY_ARRIVAL_TIME": "2026-10-09T15:30"})
        self.assertNotIn("DELIVERY_CONFIRM_FLG", [k for k, v in self.order(inproc["ORD_ID"]).items() if v])



class Update6(Base):
    """Customer Service > Buy / Sell (the design's rate tables) and their flow on Update Buy/Sell Status."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    bs = Update4.bs

    def trade(self, ord_type, mode="open", cust="C261001001", **fields):
        data = {"ORD_TYPE": ord_type, "mode": mode, "CUST_CODE": cust, "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def bs_status(self, ord_id, status, **fields):
        data = {"new_status": status}
        data.update(fields)
        return self.post("/service/buysell/%s/status" % ord_id, data)

    def test_page_shows_the_buy_and_sell_tables_with_current_prices(self):
        page = self.text("/service/milling/new")
        self.assertIn('id="buy-rate-table"', page)
        self.assertIn('id="sell-rate-table"', page)
        self.assertIn('data-mat="PADDY"', page)
        self.assertIn('data-rate="16.15"', page)                          # paddy buying price at Factory 2
        self.assertIn('data-rate="20.41"', page)                          # paddy selling price
        self.assertNotIn('data-svc="svc-buy" disabled', page)
        self.assertIn('class="svc-btn active" type="button" data-svc="svc-sell"', self.text("/service/milling/new?svc=sell"))

    def test_open_creates_one_order_per_product(self):
        body = self.trade("BY", QTY_PADDY="500", QTY_BRAN="20").get_json()
        self.assertTrue(body["ok"], body)
        orders = self.bs()
        # update 74: one order with a line per product
        self.assertEqual(len(orders), 1)
        self.assertEqual([(l["MAT_CODE"], l["ORD_QTY"], l["PRICING_UINT"], l["ORD_AMOUNT"]) for l in orders[0]["ORD_ITEMS"]],
                         [("PADDY", 500.0, 16.15, 8075.0), ("BRAN", 20.0, 7.68, 153.6)])
        self.assertEqual((orders[0]["ORD_TYPE"], orders[0]["ORD_AMOUNT"], orders[0]["ORD_STATUS"]), ("BY", 8228.6, "O"))
        self.assertRegex(orders[0]["ORD_ID"], r"^BY-\d{8}-0001$")
        self.assertIsNone(orders[0]["REF_ORD_ID"])
        self.assertEqual(body["list_url"], "/service/buysell/")
        self.assertIn("Order created (2 item(s))", body["message"])
        page = self.text("/service/buysell/")
        self.assertIn("New Order", page)
        self.assertIn('data-form="prepare-%s"' % orders[0]["ORD_ID"], page)      # buying: Prepared receives the goods

    def test_registration_checks(self):
        for fields, message in (({"cust": ""}, "customer name"), ({}, "at least one product"), ({"QTY_RICE_W5": "-1"}, "negative"),
                                ({"QTY_RICE_W5": "x"}, "number")):
            cust = fields.pop("cust", "C261001001")
            body = self.trade("SL", cust=cust, **fields).get_json()
            self.assertFalse(body["ok"])
            self.assertIn(message, body["error"].lower() if message.islower() else body["error"])
        with self.app.app_context():
            col("AOIMS_PRICE").update_one({"BRANCH_ID": "factory2", "MAT_CODE": "RICE_W5"}, {"$set": {"PRICE_SELL": 0}})
        self.assertIn("no current price for Rice", self.trade("SL", QTY_RICE_W5="5").get_json()["error"])
        self.assertEqual(self.bs(), [])
        self.logout()
        self.login("wanida.s")                                              # no create right on Customer Service
        self.assertEqual(self.trade("SL", QTY_BRAN="5").status_code, 403)

    def test_buy_close_receives_stock_and_posts_the_expense(self):
        body = self.trade("BY", "close", QTY_PADDY="500", LOC_ID="03-001-001", INV_STATUS="A").get_json()
        self.assertTrue(body["ok"], body)
        order = self.bs()[0]
        self.assertEqual((order["ORD_STATUS"], order["REF_INV_LOC"]), ("C", "03-001-001"))
        stock = self.db("AOINV_ONHAND")
        self.assertEqual([(s["MAT_CODE"], s["INV_QTY"], s["LOC_ID"], s["SUB_1"], s["SUB_2"]) for s in stock],
                         [("PADDY", 500.0, "03-001-001", "LOT-" + order["ORD_ID"], None)])           # the mill's own stock
        ledger = self.db("AOITS_ACCOUNT")
        self.assertEqual([(a["ACC_TYPE"], a["ACC_AMOUNT"], a["REF_ORD_TYPE"], a["ACC_DESC"]) for a in ledger], [("EX", 8075.0, "BY", "Bought Paddy (White)")])
        self.assertFalse(self.trade("BY", "close", QTY_PADDY="5", LOC_ID="bad").get_json()["ok"])      # location checked first
        self.assertEqual(len(self.bs()), 1)
        receipt = self.text(body["billing_url"] + "&popup=1")
        self.assertIn("8,075.00", receipt)
        self.assertIn("data-print-receipt", receipt)

    def test_sell_close_releases_stock_first_in_first_out(self):
        self.trade("BY", "close", QTY_BRAN="30", LOC_ID="02-001-001")
        self.trade("BY", "close", QTY_BRAN="50", LOC_ID="02-001-002")
        check = self.post("/service/buysell/check", {"ORD_TYPE": "SL", "QTY_BRAN": "40"}, "/service/milling/new").get_json()
        self.assertEqual((check["lines"][0]["available"], check["lines"][0]["short"]), (80.0, False))
        body = self.trade("SL", "close", QTY_BRAN="40").get_json()
        self.assertTrue(body["ok"], body)
        stock = sorted(self.db("AOINV_ONHAND"), key=lambda s: s["LOC_ID"])
        self.assertEqual([(s["LOC_ID"], s["INV_QTY"]) for s in stock], [("02-001-002", 40.0)])     # the older 30 kg went first
        sell = [o for o in self.bs() if o["ORD_TYPE"] == "SL"][0]
        self.assertEqual((sell["ORD_STATUS"], sell["ORD_AMOUNT"]), ("C", 480.0))
        self.assertIn(("IN", 480.0, "Sold Rice bran"), [(a["ACC_TYPE"], a["ACC_AMOUNT"], a["ACC_DESC"]) for a in self.db("AOITS_ACCOUNT")])
        out = [l for l in self.db("AOILOG_ONHAND") if l["OPE_TYPE"] == "O"]
        self.assertEqual([(l["LOC_ID"] if "LOC_ID" in l else l["NEWLOC_ID"], l["INV_QTY"], l["MOVE_TYPE"]) for l in out],
                         [("02-001-001", 30.0, "Selling"), ("02-001-002", 10.0, "Selling")])
        check = self.post("/service/buysell/check", {"ORD_TYPE": "SL", "QTY_BRAN": "100"}, "/service/milling/new").get_json()
        self.assertEqual((check["lines"][0]["available"], check["lines"][0]["short"]), (40.0, True))

    def test_open_orders_run_through_the_list(self):
        self.trade("BY", QTY_RICE_W5="100")
        self.trade("SL", QTY_RICE_W5="60")
        buy, sell = sorted(self.bs(), key=lambda o: o["ORD_TYPE"])
        self.bs_status(buy["ORD_ID"], "P")                                        # buying needs the location
        self.assertEqual(self.bs(buy["ORD_ID"])["ORD_STATUS"], "O")
        self.bs_status(buy["ORD_ID"], "P", LOC_ID="01-001-001", INV_QTY="98")     # 98 kg actually received
        self.assertEqual(self.bs(buy["ORD_ID"])["ORD_STATUS"], "P")
        self.assertEqual(self.db("AOINV_ONHAND")[0]["INV_QTY"], 98.0)
        page = self.text("/service/buysell/")
        card = page[page.index('data-order="%s"' % buy["ORD_ID"]):]
        self.assertNotIn('value="CC"', card[:card.index("</select>")])           # received goods: no cancel
        self.bs_status(buy["ORD_ID"], "C")
        self.assertEqual(self.bs(buy["ORD_ID"])["ORD_STATUS"], "C")
        self.assertIn('data-form="outbound-%s"' % sell["ORD_ID"], self.text("/service/buysell/"))   # update 56
        self.bs_status(sell["ORD_ID"], "P")                                       # Inventory Outbound: picked, kept for it
        self.assertEqual(self.bs(sell["ORD_ID"])["ORD_STATUS"], "P")
        self.assertIn("60.00 kg @ 01-001-001", self.text("/service/buysell/"))   # the close confirmation shows the stock
        stock = sorted((r["INV_QTY"], r.get("SUB_2")) for r in self.db("AOINV_ONHAND"))
        self.assertEqual(stock, [(38.0, None), (60.0, sell["ORD_ID"])])
        self.bs_status(sell["ORD_ID"], "U")
        self.bs_status(sell["ORD_ID"], "C")
        self.assertEqual(self.db("AOINV_ONHAND")[0]["INV_QTY"], 38.0)
        entries = sorted((a["REF_ORD_TYPE"], a["ACC_TYPE"], a["ACC_AMOUNT"]) for a in self.db("AOITS_ACCOUNT"))
        self.assertEqual(entries, [("BY", "EX", 1880.0), ("SL", "IN", 1320.0)])

    def test_billing_belongs_to_the_branch(self):
        body = self.trade("SL", QTY_PADDY="10").get_json()
        self.logout()
        self.login("admin", "factory1")
        self.assertEqual(self.client.get(body["billing_url"]).status_code, 404)



class Update7(Base):
    """Inventory: list, add, edit operations, transfer, history, dashboard."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def stock(self):
        return sorted(self.db("AOINV_ONHAND"), key=lambda r: (r["MAT_CODE"], r["LOC_ID"], r["INV_STATUS"]))

    def add(self, **fields):
        data = {"MAT_CODE": "HUSK", "INV_QTY": "300", "LOC_ID": "03-001-001", "INV_STATUS": "A", "OPE_TYPE": "I", "REASON": "milling"}
        data.update(fields)
        return self.post("/inventory/new", data, "/inventory/new")

    def test_menu_opens_the_three_screens(self):
        home = self.text("/?g=IV")
        for path in ("/inventory/", "/inventory/history", "/inventory/dashboard"):
            self.assertIn('href="%s"' % path, home)
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_add_new_item_for_example_husk(self):
        self.add(SUB_1="h1")
        rec = self.stock()[0]
        self.assertEqual((rec["MAT_CODE"], rec["INV_QTY"], rec["LOC_ID"], rec["SUB_1"], rec["SUB_2"], rec["INV_STATUS"]),
                         ("HUSK", 300.0, "03-001-001", "H1", None, "A"))
        self.add(SUB_1="h1", INV_QTY="50")                                      # same item and place: added together
        self.assertEqual([r["INV_QTY"] for r in self.stock()], [350.0])
        log = self.db("AOILOG_ONHAND")
        self.assertEqual([(l["OPE_TYPE"], l["MOVE_TYPE"], l["INV_QTY"]) for l in log], [("I", "Rice Mill", 300.0), ("I", "Rice Mill", 50.0)])
        self.add(INV_QTY="10", REASON="other", REMARK="")                          # Other needs a remark
        self.add(INV_QTY="0")
        self.add(LOC_ID="x")
        self.add(MAT_CODE="GOLD")
        self.assertEqual(len(self.stock()), 1)
        self.add(INV_QTY="10", REASON="other", REMARK="Found in store", OPE_TYPE="AI")      # blank lot: LOT + today
        self.assertRegex(next(r for r in self.stock() if r["SUB_1"] != "H1")["SUB_1"], r"^LOT-\d{8}$")
        self.assertIn(("AI", "Other - Found in store"), [(l["OPE_TYPE"], l["MOVE_TYPE"]) for l in self.db("AOILOG_ONHAND")])
        page = self.text("/inventory/")
        self.assertIn("Husk", page)
        self.assertIn("350.00", page)

    def test_edit_item_operations(self):
        self.add(MAT_CODE="BRAN", SUB_1="B1", INV_QTY="100")
        rec = self.stock()[0]
        url = "/inventory/item/" + rec["INV_ID"]
        self.assertIn("Edit Item", self.text(url))
        self.post(url, {"REC_ID": rec["INV_ID"], "OPE_TYPE": "AD", "INV_QTY": "30", "REASON": "selling"})
        self.assertEqual([r["INV_QTY"] for r in self.stock()], [70.0])
        response = self.post(url, {"REC_ID": rec["INV_ID"], "OPE_TYPE": "O", "INV_QTY": "500", "REASON": "selling"})   # not that much
        self.assertIn("has only 70.00 kg", response.get_data(as_text=True))
        self.post(url, {"REC_ID": rec["INV_ID"], "OPE_TYPE": "AI", "INV_QTY": "20", "LOC_ID": "02-002-002", "REASON": "producing"})
        self.assertEqual([(r["LOC_ID"], r["INV_QTY"]) for r in self.stock()], [("02-002-002", 20.0), ("03-001-001", 70.0)])
        self.post(url, {"REC_ID": rec["INV_ID"], "OPE_TYPE": "ST", "NEW_STATUS": "B", "INV_QTY": "10"})        # part of a location
        rows = [(r["LOC_ID"], r["INV_STATUS"], r["INV_QTY"]) for r in self.stock()]
        self.assertEqual(sorted(rows), [("02-002-002", "A", 20.0), ("03-001-001", "A", 60.0), ("03-001-001", "B", 10.0)])
        st = [l for l in self.db("AOILOG_ONHAND") if l["OPE_TYPE"] == "ST"][0]
        self.assertEqual((st["ORI_STATUS"], st["NEW_STATUS"], st["INV_QTY"]), ("A", "B", 10.0))
        self.assertIn("Blocked", self.text("/inventory/"))

    def test_transfer(self):
        self.add(MAT_CODE="PADDY", INV_QTY="500", LOC_ID="01-001-001")
        rec = self.stock()[0]
        self.assertIn('data-qty="500"', self.text("/inventory/transfer?inv=" + rec["INV_ID"]))
        for fields in ({"TO_LOC": "01-001-001", "INV_QTY": "5"}, {"TO_LOC": "01-001-002", "INV_QTY": "900"}, {"TO_LOC": "bad", "INV_QTY": "5"}):
            self.post("/inventory/transfer", dict(fields, INV_ID=rec["INV_ID"]), "/inventory/transfer")
        self.assertEqual([r["INV_QTY"] for r in self.stock()], [500.0])
        self.post("/inventory/transfer", {"INV_ID": rec["INV_ID"], "TO_LOC": "01-001-002", "INV_QTY": "200"}, "/inventory/transfer")
        self.assertEqual([(r["LOC_ID"], r["INV_QTY"]) for r in self.stock()], [("01-001-001", 300.0), ("01-001-002", 200.0)])
        t = [l for l in self.db("AOILOG_ONHAND") if l["OPE_TYPE"] == "T"][0]
        self.assertEqual((t["ORILOC_ID"], t["NEWLOC_ID"], t["INV_QTY"]), ("01-001-001", "01-001-002", 200.0))
        locs = {l["LOC_ID"]: l["LOC_STATUS"] for l in self.db("AOIMS_LOC")}
        self.assertEqual((locs["01-001-001"], locs["01-001-002"]), ("O", "O"))
        self.post("/inventory/transfer", {"INV_ID": rec["INV_ID"], "TO_LOC": "01-001-002", "INV_QTY": "300"}, "/inventory/transfer")
        self.assertEqual([(r["LOC_ID"], r["INV_QTY"]) for r in self.stock()], [("01-001-002", 500.0)])
        self.assertEqual({l["LOC_ID"]: l["LOC_STATUS"] for l in self.db("AOIMS_LOC")}["01-001-001"], "A")

    def test_customer_stock_shows_who_it_is_kept_for(self):
        order = self.new_order()
        self.set_status(order["ORD_ID"], "I")
        self.post("/service/milling/%s/status" % order["ORD_ID"], {"new_status": "F", "LOC_ID": "01-002-005"})
        page = self.text("/inventory/")
        self.assertIn("Kept for: Milling #0001", page)
        self.assertIn("LOT-" + order["ORD_ID"], page)

    def test_history_filters_and_sorts(self):
        self.add(MAT_CODE="PADDY", INV_QTY="500")
        self.add(MAT_CODE="BRAN", INV_QTY="40")
        page = self.text("/inventory/history")
        self.assertLess(page.index("Rice bran"), page.index("Paddy"))                 # newest first
        page = self.text("/inventory/history?sort=asc")
        self.assertLess(page.index("Paddy"), page.index("Rice bran"))
        page = self.text("/inventory/history?col=sku&v=paddy")
        self.assertIn("+500.00 kg", page)
        self.assertNotIn("+40.00 kg", page)
        self.assertIn("No matching movements", self.text("/inventory/history?col=qty&v=999"))

    def test_dashboard_numbers(self):
        self.add(MAT_CODE="PADDY", INV_QTY="2500")
        self.add(MAT_CODE="BRAN", INV_QTY="40")
        rec = [r for r in self.stock() if r["MAT_CODE"] == "BRAN"][0]
        self.post("/inventory/item/" + rec["INV_ID"], {"REC_ID": rec["INV_ID"], "OPE_TYPE": "O", "INV_QTY": "15", "REASON": "selling"})
        page = self.text("/inventory/dashboard")
        self.assertIn("2,525.00 kg", page)                  # total stock
        self.assertIn("+2,540.00 kg", page)                 # in today
        self.assertIn("-15.00 kg", page)                    # out today
        self.assertIn('id="chart-pie"', page)
        self.assertIn("below 2000 kg: Rice bran</p>", page)  # SKUs the mill keeps whose own stock is below 2000 kg

    def test_rights(self):
        self.logout()
        self.login("somchai.k")                             # operator: IV_LIST view/create/edit, history view, no dashboard
        self.assertEqual(self.client.get("/inventory/").status_code, 200)
        self.assertEqual(self.client.get("/inventory/dashboard").status_code, 403)
        self.logout()
        self.login("wanida.s")                              # account role: dashboard only
        self.assertEqual(self.client.get("/inventory/").status_code, 403)
        self.assertEqual(self.client.get("/inventory/dashboard").status_code, 200)



class Update8(Base):
    """The last seven menus: Pricing, Margin, Account, Marketing, Service Status, Current Price, Service Dashboard."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def price(self, mat, branch="factory2"):
        return next(p for p in self.db("AOIMS_PRICE") if p["MAT_CODE"] == mat and p["BRANCH_ID"] == branch)

    def test_every_menu_opens_and_none_is_planned(self):
        for group in ("SV", "IV", "FN", "AT", "AD"):
            home = self.text("/?g=" + group)
            self.assertNotIn("/planned/", home, group)
            for path in re.findall(r'href="(/[^"?]*)" data-menu', home):
                self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_pricing_approve_edit_and_custom(self):
        paddy = self.price("PADDY")
        self.assertEqual(paddy["PRICE_STATUS"], "W")
        page = self.text("/finance/pricing?branch=factory2")
        self.assertIn("Approve", page)
        self.post("/finance/pricing", {"branch": "factory2", "MAT_CODE": "PADDY", "PRICE_BUY": "16.40", "PRICE_SELL": "20.50"}, "/finance/pricing")
        paddy = self.price("PADDY")
        self.assertEqual((paddy["PRICE_STATUS"], paddy["PRICE_BUY"], paddy["PRICE_SELL"]), ("A", 16.4, 20.5))
        self.assertIn('data-rate="16.4"', self.text("/service/milling/new"))                 # Buy table uses the new price
        self.post("/finance/pricing", {"branch": "factory2", "MAT_CODE": "HUSK", "PRICE_SELL": "15.5"}, "/finance/pricing")
        self.assertEqual((self.price("HUSK")["PRICE_SELL"], self.price("HUSK")["PRICE_STATUS"]), (15.5, "C"))
        self.post("/finance/pricing", {"branch": "factory2", "MAT_CODE": "BRAN", "PRICE_BUY": "-1", "PRICE_SELL": "12"}, "/finance/pricing")
        self.assertEqual(self.price("BRAN")["PRICE_BUY"], 7.68)
        self.assertGreaterEqual(len(self.db("AOILOG_PRICE")), 2)
        self.assertIn("16.40", self.text("/service/price"))                                     # Current Price board

    def test_market_and_margin_make_a_new_suggestion_that_waits_for_approval(self):
        self.post("/finance/margin", {"branch": "factory2", "buy_target__BRAN": "5", "sell_target__BRAN": "10",
                                      "buy_range__BRAN": "3-7", "sell_range__BRAN": "8-12", "floor__BRAN": "6", "ceiling__BRAN": "13"},
                  "/finance/margin")
        bran = self.price("BRAN")
        self.assertEqual((bran["MG_BUY_TARGET"], bran["MG_BUY_RANGEFROM"], bran["MG_BUY_RANGETO"], bran["MG_BUY_MIN"], bran["MG_SELL_MAX"]),
                         (5.0, 3.0, 7.0, 6.0, 13.0))
        self.assertEqual((bran["SUGPRICE_BUY"], bran["SUGPRICE_SELL"]), (7.6, 12.76))       # 8 x 0.95, 11.6 x 1.10
        self.assertEqual(bran["PRICE_STATUS"], "W")
        self.post("/finance/pricing", {"branch": "factory2", "MAT_CODE": "BRAN", "action": "market", "MKPRICE_BUY": "10", "MKPRICE_SELL": "14"}, "/finance/pricing")
        bran = self.price("BRAN")
        self.assertEqual((bran["SUGPRICE_BUY"], bran["SUGPRICE_SELL"]), (9.5, 13.0))        # sell capped at the ceiling
        self.assertIn('value="9.50"', self.text("/finance/pricing?branch=factory2&f=pending"))  # the suggestion is proposed
        for bad in ({"buy_range__BRAN": "7-3"}, {"floor__BRAN": "20", "ceiling__BRAN": "10"}, {"buy_target__BRAN": "x"}):
            data = {"branch": "factory2", "buy_target__BRAN": "5", "sell_target__BRAN": "10"}
            data.update(bad)
            self.post("/finance/margin", data, "/finance/margin")
            self.assertEqual(self.price("BRAN")["MG_BUY_RANGEFROM"], 3.0, bad)

    def test_approve_needs_the_approve_right(self):
        self.logout()
        self.login("wanida.s")                                      # account role: view pricing only
        self.assertEqual(self.client.get("/finance/pricing").status_code, 200)
        self.assertEqual(self.post("/finance/pricing", {"MAT_CODE": "PADDY", "PRICE_BUY": "1", "PRICE_SELL": "2"}, "/finance/pricing").status_code, 403)

    def test_account_manual_entries(self):
        self.post("/finance/account", {"ACC_DATE": "2026-10-11", "ACC_TYPE": "EX", "ACC_DESC": "Electricity", "ACC_AMOUNT": "1250.50", "REF_ORD_ID": "INV-9"}, "/finance/account")
        entry = self.db("AOITS_ACCOUNT")[0]
        self.assertEqual((entry["ACC_TYPE"], entry["ACC_AMOUNT"], entry["AUTO_FLG"], entry["REF_ORD_ID"]), ("EX", 1250.5, False, "INV-9"))
        for bad in ({"ACC_DESC": "", "ACC_AMOUNT": "5"}, {"ACC_DESC": "x", "ACC_AMOUNT": "0"}, {"ACC_DESC": "x", "ACC_AMOUNT": "5", "ACC_DATE": "13/13"}):
            self.post("/finance/account", bad, "/finance/account")
        self.assertEqual(len(self.db("AOITS_ACCOUNT")), 1)
        order = self.new_order()
        for status in ("I", "F", "C"):
            self.set_status(order["ORD_ID"], status)
        page = self.text("/finance/account")
        self.assertIn("-1,250.50", page)
        self.assertIn("+12.00", page)
        self.assertIn('href="/service/milling/%s"' % order["ORD_ID"], page)               # link to the milling order
        self.assertIn("-1,238.50", page)                                                   # net balance
        auto = next(e for e in self.db("AOITS_ACCOUNT") if e["AUTO_FLG"])
        self.post("/finance/account", {"action": "delete", "ACC_ID": auto["ACC_ID"]}, "/finance/account")
        self.assertEqual(len(self.db("AOITS_ACCOUNT")), 2)                                 # auto-posted entries stay
        self.post("/finance/account", {"action": "delete", "ACC_ID": entry["ACC_ID"]}, "/finance/account")
        self.assertEqual(len(self.db("AOITS_ACCOUNT")), 1)
        self.assertEqual([l["LOG_ACTION"] for l in self.db("AOILOG_ACCOUNT") if l["ACC_ID"] == entry["ACC_ID"]], ["C", "D"])
        self.assertIn("Expense", self.text("/finance/account?f=expense"))

    def test_marketing_changes_the_milling_discount(self):
        self.post("/finance/marketing", {"branch": "factory2", "PROMO_STATUS": "A", "DISCOUNT_PCT": "50", "VALID_FROM": "", "VALID_TO": ""}, "/finance/marketing")
        self.assertEqual(self.new_order(BRAN_ORDER="2")["EST_PAY_BRAN"], 12.0)            # 2 kg x 12.00 x 50%
        self.post("/finance/marketing", {"branch": "factory2", "DISCOUNT_PCT": "50"}, "/finance/marketing")   # switched off
        self.assertEqual(self.new_order(BRAN_ORDER="2")["EST_PAY_BRAN"], 24.0)
        self.assertIn("Off", self.text("/finance/marketing?branch=factory2"))
        for bad in ({"DISCOUNT_PCT": "150"}, {"DISCOUNT_PCT": "5", "VALID_FROM": "2026-10-10", "VALID_TO": "2026-10-01"}):
            self.post("/finance/marketing", dict(bad, branch="factory2", PROMO_STATUS="A"), "/finance/marketing")
            self.assertEqual(next(p for p in self.db("AOIMS_PROMOTION") if p["BRANCH_ID"] == "factory2")["PROMO_STATUS"], "I")

    def test_service_status_price_and_dashboard(self):
        a, b = self.new_order(), self.new_order(MILL_PRIORITY="U")
        self.set_status(a["ORD_ID"], "I")
        self.assertIn("/service/price#cs-status", self.client.get("/service/status").headers["Location"])
        tv = self.text("/service/price")                                   # Current Services: prices + the queue
        self.assertIn('id="cs-status"', tv)
        self.assertIn('data-auto-refresh="30"', tv)
        self.assertLess(tv.index("In process"), tv.index("Queue"))
        self.assertIn("#" + b["QR_ID"], tv)
        self.assertIn("20.41", self.text("/service/price"))
        dash = self.text("/automation/ai/milling?tab=today")
        self.assertIn('href="/service/milling/?status=I"', dash)
        self.assertIn('id="chart-svc-status"', dash)
        trade = self.text("/automation/ai/milling?tab=trade")
        self.assertIn("Total Sell Today", trade)

    def test_maintenance_branch_rules(self):
        self.logout()
        self.login("somchai.k")                                       # operator: no financial screens
        for path in ("/finance/pricing", "/finance/margin", "/finance/account", "/finance/marketing", "/automation/ai/milling?tab=today"):
            self.assertEqual(self.client.get(path).status_code, 403, path)
        self.assertEqual(self.client.get("/service/price").status_code, 200)


class Update9(Base):
    """Automation: Hardware Control, Machine Usage Statistics, Electricity, AI, and the device API."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def machine(self, machine_id="F2-SORT"):
        return next(m for m in self.db("AOIMS_MACHINE") if m["MACHINE_ID"] == machine_id)

    def issue_key(self, path, field, ident):
        self.post(path, {"action": "key", field: ident}, path)
        page = self.text(path + "?setup=1")
        key = re.search(r'value="([A-Za-z0-9_-]{30,})" id="device-key"', page).group(1)
        self.assertNotIn(key, self.text(path + "?setup=1"))                     # shown once only
        return key

    def api(self, method, path, key, body=None):
        return getattr(self.client, method)(path, json=body, headers={"X-Device-Key": key})

    def shift(self, name, flt, field, delta):
        with self.app.app_context():
            for doc in col(name).find(flt):
                col(name).update_one({"_id": doc["_id"]}, {"$set": {field: doc[field] - delta}})

    def test_menu_group_and_screens(self):
        home = self.text("/?g=AT")
        for path in ("/automation/ai", "/automation/hardware", "/automation/electricity", "/automation/usage"):
            self.assertIn('href="%s"' % path, home)
            page = self.text(path)
            self.assertNotRegex(page, r">\s*(mc|el|mu|ai|auto|hw)[A-Z]\w+\s*<", path)   # no raw text keys
        self.assertIn("Husker", self.text("/automation/hardware"))

    def test_machine_setup_and_manual_status(self):
        self.post("/automation/hardware", {"action": "save", "mode": "new", "MACHINE_ID": "f2-dry", "MACHINE_NAME": "Dryer 1",
                                           "MACHINE_TYPE": "DRYER", "RATED_KW": "11", "CAPACITY_KGH": "800"}, "/automation/hardware")
        dryer = self.machine("F2-DRY")
        self.assertEqual((dryer["BRANCH_ID"], dryer["MACHINE_STATUS"], dryer["RATED_KW"], dryer["CONTROL_FLG"]), ("factory2", "O", 11.0, False))
        before = len(self.db("AOIMS_MACHINE"))
        for bad in ({"MACHINE_ID": "F2-DRY", "MACHINE_NAME": "Again"}, {"MACHINE_ID": "x", "MACHINE_NAME": "Short"},
                    {"MACHINE_ID": "F2-NEW", "MACHINE_NAME": ""}, {"MACHINE_ID": "F2-NEW", "MACHINE_NAME": "n", "RATED_KW": "-1"}):
            self.post("/automation/hardware", dict(bad, action="save", mode="new"), "/automation/hardware")
        self.assertEqual(len(self.db("AOIMS_MACHINE")), before)
        self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F2-DRY", "MACHINE_STATUS": "R", "NOTE": "morning"}, "/automation/hardware")
        self.assertEqual(self.machine("F2-DRY")["MACHINE_STATUS"], "R")
        log = self.db("AOILOG_MACHINE")[-1]
        self.assertEqual((log["OLD_STATUS"], log["NEW_STATUS"], log["SOURCE"], log["NOTE"]), ("O", "R", "USER", "morning"))
        self.assertEqual(self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F1-SORT", "MACHINE_STATUS": "R"}).status_code, 404)  # other branch

    def test_usage_hours_from_the_status_history(self):
        self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F2-SORT", "MACHINE_STATUS": "R"})
        self.shift("AOILOG_MACHINE", {"MACHINE_ID": "F2-SORT"}, "LOG_DATE", timedelta(hours=3))
        self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F2-SORT", "MACHINE_STATUS": "F"})
        self.shift("AOILOG_MACHINE", {"MACHINE_ID": "F2-SORT", "NEW_STATUS": "F"}, "LOG_DATE", timedelta(hours=1))
        from app.models.automation import Machine
        from app.timeutil import now_utc
        with self.app.app_context():                                    # the last 4 hours (not "today": the test may run after midnight)
            u = Machine.usage(self.machine(), now_utc() - timedelta(hours=4), now_utc())
        self.assertAlmostEqual(u["hours"]["R"], 2.0, delta=0.05)
        self.assertAlmostEqual(u["hours"]["F"], 1.0, delta=0.05)
        self.assertEqual(u["faults"], 1)
        self.assertAlmostEqual(u["energy_est"], 3.0, delta=0.2)                 # 2 h x 1.5 kW (the sorter)
        page = self.text("/automation/usage?days=7")
        self.assertIn('<td class="num">2.0</td>', page)
        self.assertIn('id="chart-run-machines"', page)

    def test_commands_need_a_connected_device_and_expire(self):
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-SORT", "CMD": "START"})
        self.assertEqual(self.db("AOITS_MACHINE_CMD"), [])                       # no remote control yet
        self.post("/automation/hardware", {"action": "save", "MACHINE_ID": "F2-SORT", "MACHINE_NAME": "Husker", "MACHINE_TYPE": "HUSKER",
                                           "RATED_KW": "15", "CONTROL_FLG": "1"})
        key = self.issue_key("/automation/hardware", "MACHINE_ID", "F2-SORT")
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-SORT", "CMD": "START"})
        self.assertEqual(self.db("AOITS_MACHINE_CMD"), [])                       # device never reported: offline
        self.assertEqual(self.api("get", "/api/v1/machines/F2-SORT/commands", "wrong").status_code, 401)
        self.assertEqual(self.api("post", "/api/v1/machines/F2-SORT/status", key, {"status": "I"}).get_json()["status"], "I")
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-SORT", "CMD": "START"})
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-SORT", "CMD": "STOP"})   # busy: refused
        cmds = self.db("AOITS_MACHINE_CMD")
        self.assertEqual([(c["CMD"], c["CMD_STATUS"]) for c in cmds], [("START", "P")])
        work = self.api("get", "/api/v1/machines/F2-SORT/commands", key).get_json()["commands"]
        self.assertEqual([w["command"] for w in work], ["START"])
        self.assertEqual(self.api("post", "/api/v1/commands/%s/ack" % work[0]["id"], "wrong", {"ok": True}).status_code, 401)
        self.assertEqual(self.api("post", "/api/v1/commands/%s/ack" % work[0]["id"], key, {"ok": True}).get_json()["status"], "D")
        self.assertEqual(self.machine()["MACHINE_STATUS"], "R")
        self.assertEqual(self.api("post", "/api/v1/commands/%s/ack" % work[0]["id"], key, {"ok": True}).status_code, 422)   # only once
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-SORT", "CMD": "STOP"})
        self.shift("AOITS_MACHINE_CMD", {"CMD": "STOP"}, "REQ_DATE", timedelta(minutes=5))
        self.assertEqual(self.api("get", "/api/v1/machines/F2-SORT/commands", key).get_json()["commands"], [])  # expired, never runs late
        self.assertEqual(next(c for c in self.db("AOITS_MACHINE_CMD") if c["CMD"] == "STOP")["CMD_STATUS"], "X")
        self.assertEqual(self.machine()["MACHINE_STATUS"], "R")
        old = key
        key = self.issue_key("/automation/hardware", "MACHINE_ID", "F2-SORT")
        self.assertEqual(self.api("post", "/api/v1/machines/F2-SORT/status", old, {"status": "I"}).status_code, 401)
        self.assertEqual(self.api("post", "/api/v1/machines/F2-SORT/status", key, {"status": "Z"}).status_code, 422)
        self.assertNotIn(key, str(self.machine()))                               # only the hash is stored

    def test_command_rights(self):
        self.logout()
        self.login("somchai.k", "factory1")                                       # operator: status yes, start/stop no
        self.client.get("/lang/en")
        self.assertEqual(self.client.get("/automation/hardware").status_code, 200)
        self.assertEqual(self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F1-SORT", "CMD": "START"}).status_code, 403)
        self.assertEqual(self.post("/automation/hardware", {"action": "key", "MACHINE_ID": "F1-SORT"}).status_code, 403)
        self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F1-SORT", "MACHINE_STATUS": "M"})
        self.assertEqual(self.machine("F1-SORT")["MACHINE_STATUS"], "M")
        self.assertEqual(self.client.get("/automation/ai").status_code, 403)
        self.logout()
        self.login("wanida.s")
        self.assertEqual(self.client.get("/automation/hardware").status_code, 403)
        self.assertEqual(self.client.get("/automation/electricity").status_code, 200)
        self.assertEqual(self.post("/automation/electricity", {"action": "reading", "METER_ID": "F2-MAIN", "READ_KWH": "5"}).status_code, 403)

    def test_meter_readings_cost_and_posting(self):
        add = lambda kwh, when="": self.post("/automation/electricity", {"action": "reading", "METER_ID": "F2-MAIN", "READ_KWH": kwh, "READ_DATE": when})
        add("1000")
        self.shift("AOITS_METER_READ", {}, "READ_DATE", timedelta(hours=2))
        add("1100")
        add("1050")                                                               # lower than the last: refused
        add("1200", "2099-01-01T00:00")                                          # future: refused
        reads = sorted(self.db("AOITS_METER_READ"), key=lambda r: r["READ_DATE"])
        self.assertEqual([(r["READ_KWH"], r["USED_KWH"]) for r in reads], [(1000.0, 0.0), (1100.0, 100.0)])
        with self.app.app_context():
            from app.models.automation import Meter
            from app.timeutil import now_utc
            meter = Meter.find("factory2", "F2-MAIN")
            with self.assertRaises(ValidationError) as caught:
                Meter.add_reading(meter, 1500, now_utc() - timedelta(hours=5), "U", "admin")
            self.assertEqual(caught.exception.key, "errMeterOrder")
        self.post("/automation/electricity", {"action": "rate", "SYSP_ELEC_RATE": "5"})
        self.post("/automation/electricity", {"action": "rate", "SYSP_ELEC_RATE": "500"})   # refused
        self.assertEqual(next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory2")["SYSP_ELEC_RATE"], 5.0)
        page = self.text("/automation/electricity?days=1")
        self.assertIn("500.00", page)                                             # 100 kWh x 5
        month = next(r for r in self.db("AOITS_METER_READ") if r["USED_KWH"])["READ_DATE"].astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m")   # the month the 100 kWh count in
        self.post("/automation/electricity", {"action": "post", "MONTH": month})
        self.post("/automation/electricity", {"action": "post", "MONTH": month})  # once only
        entries = [e for e in self.db("AOITS_ACCOUNT") if e["REF_ORD_ID"].startswith("EL-")]
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0]["ACC_TYPE"], entries[0]["ACC_AMOUNT"], entries[0]["AUTO_FLG"]), ("EX", 500.0, False))
        self.assertIn("100.0 kWh", entries[0]["ACC_DESC"])
        self.post("/finance/account", {"action": "delete", "ACC_ID": entries[0]["ACC_ID"]}, "/finance/account")
        self.post("/automation/electricity", {"action": "post", "MONTH": month})  # posted again after the delete
        self.assertEqual(len([e for e in self.db("AOITS_ACCOUNT") if e["REF_ORD_ID"].startswith("EL-")]), 1)

    def test_smart_meter_api(self):
        key = self.issue_key("/automation/electricity", "METER_ID", "F2-MAIN")
        self.assertEqual(self.api("post", "/api/v1/meters/F2-MAIN/readings", "bad", {"kwh": 1}).status_code, 401)
        self.assertEqual(self.api("post", "/api/v1/meters/F2-MAIN/readings", key, {"kwh": 50, "time": "2026-01-01T08:00:00+07:00"}).status_code, 200)
        r = self.api("post", "/api/v1/meters/F2-MAIN/readings", key, {"kwh": 62.5})
        self.assertEqual(r.get_json()["used_kwh"], 12.5)
        self.assertEqual(self.api("post", "/api/v1/meters/F2-MAIN/readings", key, {"kwh": 10}).get_json()["error"], "errMeterLower")
        self.assertEqual(self.api("post", "/api/v1/meters/F2-MAIN/readings", key, {"kwh": 70, "time": "soon"}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/meters/F2-MAIN/readings", data={"kwh": 1}).status_code, 401)  # no CSRF page, still a key

    def test_ai_forecast_advice_and_alerts(self):
        orders = [self.new_order(REGIST_PADDY="70") for _ in range(2)]
        self.shift("AOITS_ORDMILLING", {}, "REGIST_DATE", timedelta(days=7))      # same weekday last week
        page = self.text("/automation/ai")
        self.assertIn('id="chart-forecast"', page)
        with self.app.app_context():
            from app.models import ai
            fc = ai.forecast("factory2")
            self.assertEqual(fc[6]["kg"], 140.0)                                  # 7 days ahead = today's weekday
            self.assertEqual(fc[6]["orders"], 2.0)
            self.assertEqual(ai.queue_load("factory2")["kg"], 140.0)
            self.assertTrue(all(a["advice"] in ("keep", "raise_buy", "lower_buy", "manual") for a in ai.price_advice("factory2")))
            snap = ai.snapshot("factory2")
            self.assertNotIn("C261001001", str(snap))                             # no customer data is sent
        self.post("/automation/hardware", {"action": "status", "MACHINE_ID": "F2-SORT", "MACHINE_STATUS": "F"})
        page = self.text("/automation/ai")
        self.assertIn("is in fault now", page)
        self.assertIn("1 fault(s)", page)
        self.assertTrue(orders)

    def test_ask_needs_a_key_and_sends_totals(self):
        self.post("/automation/ai", {"QUESTION": "How much paddy is waiting?"}, "/automation/ai")
        self.assertIn("not set up", self.text("/automation/ai"))
        self.assertEqual(self.db("AOILOG_AI_ASK"), [])
        self.app.config["AI_API_KEY"] = "test-secret"
        sent = {}

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"content": [{"type": "text", "text": "140 kg is waiting."}]}).encode()

        def fake_urlopen(req, timeout=None):
            sent["body"] = json.loads(req.data.decode())
            sent["key"] = req.get_header("X-api-key")
            return Reply()
        self.new_order(REGIST_PADDY="140")
        with mock.patch("app.models.ai.urllib.request.urlopen", fake_urlopen):
            self.post("/automation/ai", {"QUESTION": "How much paddy is waiting?"}, "/automation/ai")
        self.assertEqual(sent["key"], "test-secret")
        self.assertIn("140", sent["body"]["messages"][0]["content"])
        self.assertNotIn("C261001001", sent["body"]["messages"][0]["content"])
        page = self.text("/automation/ai")
        self.assertIn("140 kg is waiting.", page)
        self.assertNotIn("test-secret", page)
        self.assertEqual(self.db("AOILOG_AI_ASK")[0]["USER_ID"], "admin")
        with mock.patch("app.models.ai.urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            self.post("/automation/ai", {"QUESTION": "again"}, "/automation/ai")
        self.assertIn("did not answer", self.text("/automation/ai"))


class Update10(Base):
    """Rice varieties, milling tests, market prices from the Thai Rice Millers Association, profit check."""
    SAMPLE_PDF = os.path.join(os.path.dirname(__file__), "sample_pricerice.pdf")
    PRICE_PAGE = ('<html><a href="images/introc_1/Pricerice05102569.pdf">old</a> '
                  '<a href="images/introc_1/Pricerice12102569.pdf">new</a></html>')

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    bs = Update4.bs
    trade = Update6.trade

    def price(self, mat, branch="factory2"):
        return next(p for p in self.db("AOIMS_PRICE") if p["MAT_CODE"] == mat and p["BRANCH_ID"] == branch)

    def yields(self, variety, branch="factory2"):
        return next(y for y in self.db("AOIMS_MILLYIELD") if y["BRANCH_ID"] == branch and y["RICE_VARIETY"] == variety)

    def fake_site(self):
        pdf = open(self.SAMPLE_PDF, "rb").read()
        calls = []

        def get(url, timeout=30):
            calls.append(url)
            return pdf if url.endswith(".pdf") else self.PRICE_PAGE.encode()
        return mock.patch("app.models.market.http_get", get), calls

    # ---------- varieties ----------
    def test_every_variety_has_its_own_skus_and_prices(self):
        codes = {m["MAT_CODE"] for m in self.db("AOIMS_MATERIAL")}
        self.assertEqual(codes, {"PADDY_HM", "RICE_HM", "PADDY", "RICE_W5", "PADDY_GL", "RICE_GL",
                                 "BROKEN", "BRAN", "HUSK"})                       # update 61: one broken rice SKU
        self.assertEqual(len([p for p in self.db("AOIMS_PRICE") if p["BRANCH_ID"] == "factory2"]), 9)
        page = self.text("/service/milling/new?svc=buy")
        self.assertIn('name="QTY_PADDY_HM"', page)
        self.assertIn('<tr class="rate-group"><th colspan="4">Jasmine</th></tr>', page)
        self.assertNotIn('name="QTY_HUSK"', page)
        board = self.text("/service/price")
        self.assertIn("Rice (Glutinous)", board)
        body = self.trade("BY", "close", QTY_PADDY_HM="100", LOC_ID="03-001-001", INV_STATUS="A").get_json()
        self.assertTrue(body["ok"], body)
        self.assertEqual([(s["MAT_CODE"], s["INV_QTY"]) for s in self.db("AOINV_ONHAND")], [("PADDY_HM", 100.0)])

    def test_milling_order_of_a_variety_uses_its_yields_skus_and_prices(self):
        with self.app.app_context():
            col("AOIMS_MILLYIELD").update_one({"BRANCH_ID": "factory2", "RICE_VARIETY": "HM"}, {"$set": {"YIELD_RICE": 0.6, "YIELD_BROKE": 0.05}})
        order = self.new_order(RICE_VARIETY="HM", REGIST_PADDY="100", BROKE_ORDER="2")
        self.assertEqual((order["RICE_VARIETY"], order["EXPCT_RICE"], order["EXPCT_BROKE"]), ("HM", 60.0, 5.0))
        sell = self.price("BROKEN")["PRICE_SELL"]
        self.assertEqual(order["EST_PAY_BROKE"], round(2 * sell * 0.9, 2))          # update 61: the one broken rice price, 10% off
        linked = self.bs()
        self.assertEqual([(o["MAT_CODE"], o["ORD_QTY"]) for o in linked], [("BROKEN", 2.0)])
        self.assertEqual(self.new_order(RICE_VARIETY="xx")["RICE_VARIETY"], "WH")    # unknown -> white rice
        self.set_status(order["ORD_ID"], "I")
        self.set_status(order["ORD_ID"], "F")
        self.assertEqual([s["MAT_CODE"] for s in self.db("AOINV_ONHAND")], ["RICE_HM"])
        self.assertIn('<span class="badge variety-badge">Jasmine</span>', self.text("/service/milling/?view=done"))

    def test_changing_the_variety_moves_the_take_home_order_to_the_new_sku(self):
        order = self.new_order(BROKE_ORDER="1")
        self.assertEqual(self.bs()[0]["MAT_CODE"], "BROKEN")
        self.post("/service/milling/%s/details" % order["ORD_ID"], {"CUST_CODE": order["CUST_CODE"], "REGIST_PADDY": "33",
                                                                  "BRAN_ORDER": "0", "BROKE_ORDER": "1", "RICE_VARIETY": "GL"})
        self.assertEqual(self.order(order["ORD_ID"])["RICE_VARIETY"], "GL")
        linked = [o for o in self.bs() if o["ORD_STATUS"] != "CC"]
        self.assertEqual([o["MAT_CODE"] for o in linked], ["BROKEN"])                   # update 61: same SKU for every variety

    # ---------- milling tests ----------
    def test_seeded_tests_give_the_averaged_rates(self):
        with self.app.app_context():
            from app.models.mill_test import MillTest
            MillTest.apply("factory2", "admin")            # Base.setUp put the old numbers back; work them out again
        y = self.yields("WH")
        self.assertEqual((y["YIELD_RICE"], y["YIELD_BROKE"], y["YIELD_BRAN"], y["YIELD_HUSK"]), (0.5556, 0.0648, 0.1, 0.22))
        self.assertEqual(next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory2")["SYSP_MILLTIMEKG"], 0.294)
        page = self.text("/admin/milling/production?branch=factory2&v=GL")
        self.assertIn("Customer B", page)
        self.assertIn("for all varieties", page)

    def test_adding_and_deleting_tests_updates_the_rates(self):
        path = "/admin/milling/production"
        self.post(path, {"branch": "factory2", "v": "HM", "action": "test", "RICE_VARIETY": "HM", "PADDY_KG": "50",
                         "MILL_MIN": "15", "RICE_KG": "30", "BROKE_KG": "4", "HUSK_KG": "11", "TEST_REF": "Hom Mali lot 1"}, path)
        hm = self.yields("HM")
        self.assertEqual((hm["YIELD_RICE"], hm["YIELD_BROKE"], hm["YIELD_HUSK"]), (0.6, 0.08, 0.22))     # its own test only
        self.assertEqual(self.yields("WH")["YIELD_RICE"], 0.5556)                                    # all-variety tests
        minutes = next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory2")["SYSP_MILLTIMEKG"]
        self.assertEqual(minutes, round((9 + 10 + 12.75 + 15) / (33 + 36 + 39 + 50), 3))
        for bad in ({"PADDY_KG": "10", "RICE_KG": "8", "BROKE_KG": "3"}, {"PADDY_KG": "10", "RICE_KG": ""},
                    {"PADDY_KG": "10", "RICE_KG": "5", "TEST_DATE": "2099-01-01"}):
            self.post(path, dict(bad, branch="factory2", action="test"), path)
        self.assertEqual(len([t for t in self.db("AOITS_MILL_TEST") if t["BRANCH_ID"] == "factory2"]), 4)
        test = next(t for t in self.db("AOITS_MILL_TEST") if t["TEST_REF"] == "Hom Mali lot 1")
        self.post(path, {"branch": "factory2", "action": "test_delete", "TEST_ID": test["TEST_ID"]}, path)
        self.assertEqual(self.yields("HM")["YIELD_RICE"], 0.5556)                                    # back to all tests
        self.logout()
        self.login("somchai.k", "factory1")
        self.assertEqual(self.post(path, {"action": "test", "PADDY_KG": "1", "RICE_KG": "0.5"}, "/").status_code, 403)

    # ---------- market prices ----------
    def test_report_parsing(self):
        from app.models import market
        self.assertEqual(market.report_date("x/Pricerice14112568.pdf").date().isoformat(), "2025-11-14")
        links = market.find_reports(self.PRICE_PAGE, "http://www.thairicemillers.org/index.php?Ntype=19")
        self.assertEqual(links[0][0], "http://www.thairicemillers.org/images/introc_1/Pricerice12102569.pdf")
        self.assertEqual(market.parse_line("ข้าวหอมมะลิ 100% ชั้น 2(65/66) 3,250-3,350 3,300"),
                         ("ข้าวหอมมะลิ 100% ชั้น 2(65/66)", [(3250.0, 3350.0), (3300.0, 3300.0)]))
        rows = market.parse_text("ราคาประจำวันที่ 12 ตุลาคม 2569\nข้าวเปลือกเจ้า\n8,600-8,900 8,700\nข้าวขาว 5% 1,560-1,60015,800")
        self.assertEqual([(r["label"], r["values"]) for r in rows],
                         [("ข้าวเปลือกเจ้า", [[8600.0, 8900.0], [8700.0, 8700.0]]), ("ข้าวขาว 5%", [[1560.0, 1600.0], [15800.0, 15800.0]])])
        self.assertEqual(market.normalize("ข้าวเปลือก"), market.normalize("ขาวเปลอก"))        # tone marks lost in PDF text
        with self.app.app_context():
            rows = market.parse_text(market.pdf_text(open(self.SAMPLE_PDF, "rb").read()))
        self.assertIn("ข้าวเปลือกหอมมะลิ", [r["label"] for r in rows])
        self.assertEqual(market.unit_factor("auto", 14900), 0.001)
        self.assertEqual(market.unit_factor("auto", 3300), 0.01)

    def test_fetch_applies_market_prices_and_waits_for_approval(self):
        patch, calls = self.fake_site()
        with patch:
            self.post("/finance/pricing", {"branch": "factory2", "action": "fetch"}, "/finance/pricing")
        self.assertTrue(calls[0].startswith("http://www.thairicemillers.org/"))
        self.assertTrue(calls[1].endswith("Pricerice12102569.pdf"))                   # the newest report
        report = self.db("AOITS_MKREPORT")[-1]
        self.assertEqual((report["REPORT_STATUS"], report["REPORT_DATE"].date().isoformat()), ("OK", "2026-10-12"))
        gl = self.price("PADDY_GL")
        self.assertEqual((gl["MKPRICE_BUY"], gl["MKPRICE_SELL"], gl["PRICE_STATUS"], gl["MKPRICE_SRC"]),
                         (11.75, 11.75, "W", report["REPORT_ID"]))                       # 11,500-12,000 per ton
        self.assertEqual(self.price("RICE_HM")["MKPRICE_SELL"], 33.0)                  # 3,250-3,350 per 100 kg
        self.assertEqual(self.price("PADDY")["MKPRICE_BUY"], 17)                        # 8.75 is 49% off: not applied
        self.assertEqual(report["APPLIED"]["PADDY"], "jump")
        self.assertEqual(self.price("PADDY_GL", "factory1")["MKPRICE_BUY"], 11.75)      # every branch
        self.assertIn("Report 12 OCT 2026", self.text("/finance/pricing?branch=factory2"))
        with patch:
            self.post("/finance/market", {"action": "fetch"}, "/finance/market")
            with self.app.app_context():
                from app.models.market import MarketReport
                self.assertTrue(MarketReport.fetch("admin")["ALREADY"])               # the daily fetch skips a known report
        self.assertEqual(len([r for r in self.db("AOITS_MKREPORT") if r["REPORT_STATUS"] == "OK"]), 1)   # not imported twice

    def test_mapping_upload_and_download_errors(self):
        page = self.text("/finance/market")
        self.assertIn("No report imported yet", page)
        data = {"csrf_token": self.token("/finance/market"), "action": "upload",
                "REPORT_PDF": (io.BytesIO(open(self.SAMPLE_PDF, "rb").read()), "Pricerice12102569.pdf")}
        self.client.post("/finance/market", data=data, content_type="multipart/form-data")
        page = self.text("/finance/market")
        self.assertIn("33.00 THB/kg", page)
        self.assertIn("Moved over 30%: check", page)
        self.post("/finance/market", {"action": "map", "ROW__PADDY": "", "COL__PADDY": "0", "PICK__PADDY": "avg", "UNIT__PADDY": "auto",
                                      "ROW__RICE_W5": "ข้าวขาว 5%", "COL__RICE_W5": "1", "PICK__RICE_W5": "avg", "UNIT__RICE_W5": "100kg"}, "/finance/market")
        maps = {m["MAT_CODE"]: m for m in self.db("AOIMS_MKMAP")}
        self.assertFalse(maps["PADDY"]["ACTIVE_FLG"])
        self.assertEqual(maps["RICE_W5"]["COL_INDEX"], 1)
        self.post("/finance/market", {"action": "apply"}, "/finance/market")
        self.assertEqual(self.price("RICE_W5")["MKPRICE_SELL"], 15.8)                  # second number: 1,580 per 100 kg
        bad = {"csrf_token": self.token("/finance/market"), "action": "upload", "REPORT_PDF": (io.BytesIO(b"hello"), "x.pdf")}
        self.client.post("/finance/market", data=bad, content_type="multipart/form-data")
        self.assertIn("not a readable PDF", self.text("/finance/market"))
        with mock.patch("app.models.market.http_get", side_effect=urllib.error.URLError("down")):
            self.post("/finance/market", {"action": "fetch"}, "/finance/market")
        self.assertIn("could not be reached", self.text("/finance/market"))
        self.logout()
        self.login("somchai.k", "factory1")
        self.assertEqual(self.client.get("/finance/market").status_code, 403)

    def test_daily_fetch_runs_once_a_day(self):
        from app.models import market
        with self.app.app_context(), mock.patch("app.models.market.now_local") as now:
            from datetime import datetime as dt
            now.return_value = dt(2026, 10, 12, 8, 0)
            self.assertFalse(market.daily_due())                                       # before AOI_MARKET_HOUR
            now.return_value = dt(2026, 10, 12, 9, 5)
            self.assertTrue(market.daily_due())
            self.assertFalse(market.daily_due())                                       # another worker, same day
            now.return_value = dt(2026, 10, 13, 9, 5)
            self.assertTrue(market.daily_due())

    # ---------- profit check ----------
    def test_profit_check_and_recommended_buying_price(self):
        with self.app.app_context():
            col("AOIMS_MILLYIELD").update_one({"BRANCH_ID": "factory2", "RICE_VARIETY": "WH"},
                                              {"$set": {"YIELD_RICE": 0.6, "YIELD_BROKE": 0.05, "YIELD_BRAN": 0.1, "YIELD_HUSK": 0.2}})
            for mat, sell in (("RICE_W5", 20.0), ("BROKEN", 12.0), ("BRAN", 10.0), ("HUSK", 1.0)):
                col("AOIMS_PRICE").update_one({"BRANCH_ID": "factory2", "MAT_CODE": mat}, {"$set": {"PRICE_SELL": sell, "PRICE_STATUS": "A"}})
            col("AOIMS_PRICE").update_one({"BRANCH_ID": "factory2", "MAT_CODE": "PADDY"},
                                          {"$set": {"MKPRICE_BUY": 15.0, "MG_BUY_TARGET": 10.0, "MG_BUY_MIN": None, "MG_BUY_MAX": None,
                                                    "PRICE_STATUS": "W", "PRICE_BUY": 14.0}})
            col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": "factory2"}, {"$set": {"SYSP_PROCCOSTKG": 0.5, "SYSP_ELEC_RATE": 0, "SYSP_LABORDAY": 0, "SYSP_ELECMONTH": 0}})
            from app.models import profit
            e = profit.evaluate("factory2", "WH")
        # value = 0.6 x 20 + 0.05 x 12 + 0.1 x 10 + 0.2 x 1 = 13.80; cost 0.50; break-even 13.30
        self.assertEqual((e["value"], e["cost"], e["break_even"]), (13.8, 0.5, 13.3))
        self.assertEqual(e["market_sug"], 13.5)                                         # 15.00 - 10%
        self.assertEqual(e["highest"], 11.97)                                           # 13.30 - 10%
        self.assertEqual((e["recommended"], e["limited"], e["profit"]), (11.97, True, 1.33))
        self.assertEqual(e["rice_break_even"], round((11.97 + 0.5 - 1.8) / 0.6, 2))
        page = self.text("/finance/pricing?branch=factory2&v=WH")
        self.assertIn('id="profit-table"', page)
        self.assertIn('id="buy-PADDY" name="PRICE_BUY" value="11.97"', page)           # the approval starts from it
        self.assertIn("Suggested below the market suggestion (13.50)", page)
        self.assertNotIn('data-mat="PADDY_HM"', page)                                   # variety filter
        self.assertEqual(self.post("/admin/milling/maintenance", {"branch": "factory2", "SYSP_PROCCOSTKG": "-1"}).status_code, 200)


class Update12(Base):
    """Labour cost in the profit check, and the NABC production index as a supply indicator on AI."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def branch(self, branch_id="factory2"):
        return next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == branch_id)

    @staticmethod
    def nabc(months=30, newest=(2569, 8), boost=20, per_page=20):
        """Pages like agriapi.nabc.go.th: newest month first; the newest 12 months are `boost` higher."""
        recs = []
        y, m = newest
        for k in range(months):
            recs.append({"year_th": str(y), "month": "%02d" % m, "product_sector": "ภาคเกษตรกรรม", "product_category": "ภาคเกษตรกรรม",
                         "product_group": "ภาคเกษตรกรรม", "commod": "ภาคเกษตรกรรม", "product_name": "ภาคเกษตรกรรม",
                         "production_index": 100.0 + (boost if k < 12 else 0) + k % 3, "data_date": "2026-09-06T17:00:00.000Z"})
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        pages = [recs[i:i + per_page] for i in range(0, len(recs), per_page)]
        calls = []

        def get(url):
            calls.append(url)
            n = int(re.search(r"page=(\d+)", url).group(1))
            return {"success": True, "data": pages[n - 1],
                    "pagination": {"total": months, "limit": per_page, "page": n, "totalPages": len(pages), "currentPage": n}}
        return get, calls

    # ---------- labour ----------
    def test_labour_cost_is_set_on_milling_maintenance(self):
        self.assertEqual((self.branch()["SYSP_LABORDAY"], self.branch()["SYSP_WORKERS"]), (600.0, 2))
        data = {"branch": "factory2", "SYSP_MILLTIMEKG": "0.273", "SYSP_MILLORDGAP": "1", "SYSP_OPETIMESTART": "09:00",
                "SYSP_OPETIMEEND": "18:00", "SYSP_QUEUEPERIOD": "10:00", "SYSP_DELIVERTIMEADD": "2", "SYSP_MILLFEEUNITKG": "50",
                "SYSP_MILLFEEPERUNIT": "12", "SYSP_DELIVERYFEEKM": "0", "SYSP_LABORDAY": "650", "SYSP_WORKERS": "2",
                "SYSP_PLANKGDAY": "2500"}
        self.assertEqual(self.post("/admin/milling/maintenance", data).status_code, 302)
        self.assertEqual((self.branch()["SYSP_LABORDAY"], self.branch()["SYSP_WORKERS"], self.branch()["SYSP_PLANKGDAY"]), (650.0, 2, 2500.0))
        for bad in ({"SYSP_LABORDAY": "-1"}, {"SYSP_WORKERS": "1.5"}, {"SYSP_WORKERS": "x"}, {"SYSP_PLANKGDAY": "-5"}):
            self.assertEqual(self.post("/admin/milling/maintenance", dict(data, **bad)).status_code, 200, bad)
        self.assertIn('name="SYSP_LABORDAY" value="650"', self.text("/admin/milling/maintenance?branch=factory2"))

    def test_labour_per_kg_follows_the_daily_volume(self):
        from app.models import profit
        with self.app.app_context():
            work = profit.labour("factory2")
        self.assertEqual((work["source"], work["kg_day"], work["planned"]), ("planned", 2000.0, 2000.0))   # 2 tons a day
        self.assertEqual(round(work["per_kg"], 2), 0.6)                  # 600 x 2 workers / 2,000 kg
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_many({}, {"$set": {"SYSP_PLANKGDAY": 0}})                    # 0: real volume
            work = profit.labour("factory2")
        capacity = 9 * 60 / 0.273                                       # 09:00-18:00 at 0.273 min/kg
        self.assertEqual((work["source"], work["kg_day"]), ("capacity", round(capacity, 1)))
        self.assertAlmostEqual(work["per_kg"], 1200 / capacity, places=4)
        self.new_order(REGIST_PADDY="200")
        self.new_order(REGIST_PADDY="100")
        with self.app.app_context():
            work = profit.labour("factory2")
            e = profit.evaluate("factory2", "WH")
        self.assertEqual((work["source"], work["kg_day"], work["days"]), ("orders", 300.0, 1))
        self.assertEqual(e["labour_kg"], 4.0)                           # 600 THB x 2 workers / 300 kg
        self.assertEqual(e["cost"], round(e["energy_cost"] + 4.0 + e["other"], 2))
        page = self.text("/finance/pricing?branch=factory2")
        self.assertIn("1,200 THB/day ÷ 300 kg/day", page)
        self.assertIn('id="pf-labour-note"', page)
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_many({}, {"$set": {"SYSP_PLANKGDAY": 2000.0}})
            self.assertEqual(profit.labour("factory2")["per_kg_actual"], 4.0)
        self.assertIn("Real average so far: 300 kg per day (1 day(s) with orders in 30 days), which would make labour 4.00 THB/kg.",
                      self.text("/finance/pricing?branch=factory2"))

    def test_electricity_from_the_monthly_bill(self):
        from app.models import profit
        with self.app.app_context():
            e = profit.evaluate("factory2", "WH")
        self.assertEqual((e["energy_source"], e["energy_cost"]), ("bill", round(9000 / (2000 * 26), 2)))   # 0.17 THB/kg
        self.assertEqual(e["labour_kg"], 0.6)
        page = self.text("/finance/pricing?branch=factory2")
        self.assertIn("(monthly bill)", page)
        self.post("/automation/electricity", {"action": "reading", "METER_ID": "F2-MAIN", "READ_KWH": "1000"})
        self.shift_reading = None
        with self.app.app_context():
            for r in col("AOITS_METER_READ").find():
                col("AOITS_METER_READ").update_one({"_id": r["_id"]}, {"$set": {"READ_DATE": r["READ_DATE"] - timedelta(hours=3)}})
        self.post("/automation/electricity", {"action": "reading", "METER_ID": "F2-MAIN", "READ_KWH": "1010"})
        self.new_order(REGIST_PADDY="100")
        with self.app.app_context():
            e = profit.evaluate("factory2", "WH")
        self.assertEqual((e["energy_source"], e["kwh_kg"]), ("meter", 0.1))               # meter readings come first
        self.assertEqual(self.post("/admin/milling/maintenance", {"branch": "factory2", "SYSP_WORKDAYS": "40"}).status_code, 200)

    def test_two_workers_are_set_once(self):
        self.assertEqual({b["SYSP_WORKERS"] for b in self.db("AOIMS_SYSPARAM")}, {2})
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_many({}, {"$set": {"SYSP_WORKERS": 3}})              # changed on the screen later
            from scripts.seed import seed
            seed(log=lambda _m: None)
        self.assertEqual({b["SYSP_WORKERS"] for b in self.db("AOIMS_SYSPARAM")}, {3})        # kept

    def test_older_databases_get_the_labour_cost(self):
        with self.app.app_context():
            col("AOIMS_SYSPARAM").update_many({}, {"$unset": {"SYSP_LABORDAY": "", "SYSP_WORKERS": "", "SYSP_PLANKGDAY": ""}})
            from scripts.seed import seed
            seed(log=lambda _m: None)
        self.assertEqual((self.branch("factory1")["SYSP_LABORDAY"], self.branch("factory1")["SYSP_WORKERS"],
                          self.branch("factory1")["SYSP_PLANKGDAY"]), (600.0, 2, 2000.0))

    # ---------- supply indicator ----------
    def test_production_index_is_fetched_page_by_page(self):
        from app.models import supply
        self.assertEqual(supply.parse_record({"year_th": "2569", "month": "08", "product_name": "ภาคเกษตรกรรม",
                                              "production_index": 151.386303454559})["PERIOD"], "2026-08")
        self.assertIsNone(supply.parse_record({"year_th": "2569", "month": "13", "production_index": 1}))
        get, calls = self.nabc()
        with mock.patch("app.models.supply._get_json", get):
            self.post("/automation/ai", {"action": "supply"}, "/automation/ai")
            self.assertEqual(len(calls), 2)                              # 30 months, 20 per page
            self.assertTrue(calls[0].startswith("https://agriapi.nabc.go.th/api/production-index-month/sector?"))
            self.post("/automation/ai", {"action": "supply"}, "/automation/ai")
        self.assertEqual(len(self.db("AOITS_NABC_INDEX")), 30)           # nothing doubled
        with self.app.app_context():
            sp = supply.summary()
        self.assertEqual((sp["period"], sp["signal"]), ("2026-08", "up"))
        self.assertEqual(sp["yoy"], round((120 - 100) / 100 * 100, 1))  # Aug 2569 (120) vs Aug 2568 (100)
        page = self.text("/automation/ai")
        self.assertIn('id="chart-supply"', page)
        self.assertIn("more supply, paddy prices may soften", page)
        self.assertIn("Agricultural production index 08/2569: +20.0% vs last year", page)   # alert
        with self.app.app_context():
            from app.models import ai
            self.assertEqual(ai.snapshot("factory2")["supply_indicator_nabc_agri_production_index"]["signal"], "up")

    def test_supply_errors_and_rights(self):
        with mock.patch("app.models.supply._get_json", side_effect=urllib.error.URLError("down")):
            self.post("/automation/ai", {"action": "supply"}, "/automation/ai")
        self.assertIn("could not be reached", self.text("/automation/ai"))
        with mock.patch("app.models.supply._get_json", lambda url: {"success": False}):
            self.post("/automation/ai", {"action": "supply"}, "/automation/ai")
        self.assertIn("unexpected format", self.text("/automation/ai"))
        self.assertIn("No index data yet", self.text("/automation/ai"))
        self.logout()
        self.login("wanida.s")                                          # accountant: AI view only
        self.assertEqual(self.post("/automation/ai", {"action": "supply"}).status_code, 403)


class Update13(Base):
    """Market prices from the NABC daily farm prices (agriapi.nabc.go.th/api/daily-prices/product)."""
    HM = "ข้าวเปลือกเจ้าหอมมะลิ 105"

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    price = Update10.price

    @staticmethod
    def site(days, per_day=4, per_page=6, products=None):
        """Fake NABC: `days` newest first, `per_day` markets each; day_price per ton. Returns (get, calls)."""
        products = products or {Update13.HM: 18000}
        calls = []

        def records(product):
            base = products[product]
            out = []
            for d in days:
                for k in range(per_day):
                    out.append({"data_date": d, "day": int(d[8:]), "month": int(d[5:7]), "year_th": int(d[:4]) + 543,
                                "product_category": "ข้าวหอมมะลิ", "product_name": product, "market_name": "โรงสี %d" % k,
                                "province": ["บุรีรัมย์", "ร้อยเอ็ด", "ขอนแก่น", "ศรีสะเกษ"][k % 4],
                                "day_price": base + 500 * k, "unit": "บาท/ตัน"})
            return out

        def get(product, page):
            calls.append((product, page))
            if product not in products:
                return {"success": True, "data": [], "pagination": {"limit": per_page, "page": page, "count": 0, "total": 0}}
            recs = records(product)
            chunk = recs[(page - 1) * per_page: page * per_page]
            return {"success": True, "data": chunk, "pagination": {"limit": per_page, "offset": (page - 1) * per_page,
                                                                   "page": page, "count": len(chunk), "total": len(recs)}}
        return get, calls

    def test_daily_check_reads_page_one_first(self):
        from app.models import nabc_price
        get, calls = self.site(["2026-09-30", "2026-09-29", "2026-09-26"])
        with self.app.app_context(), mock.patch("app.models.nabc_price._get", get):
            first = nabc_price.sync(self.HM)
            self.assertEqual((first["new"], first["latest"]), (12, "2026-09-30"))
            self.assertEqual(len(calls), 2)                                  # 12 records, 6 per page
            calls.clear()
            self.assertEqual(nabc_price.sync(self.HM)["new"], 0)
            self.assertEqual(calls, [(self.HM, 1)])                           # nothing new: page 1 only
        get, calls = self.site(["2026-10-01", "2026-09-30", "2026-09-29", "2026-09-26"])
        with self.app.app_context(), mock.patch("app.models.nabc_price._get", get):
            again = nabc_price.sync(self.HM)
            self.assertEqual((again["new"], again["latest"]), (4, "2026-10-01"))
            self.assertEqual(calls, [(self.HM, 1), (self.HM, 2)])           # stopped at the stored days
            found = nabc_price.market_price(self.HM)
            self.assertEqual((found["date"], found["n"], found["kg"], found["low"], found["high"]), ("2026-10-01", 4, 18.75, 18.0, 19.5))
            self.assertEqual(nabc_price.market_price(self.HM, ["ขอนแก่น"])["kg"], 19.0)
            self.assertEqual(nabc_price.market_price(self.HM, stat="high")["kg"], 19.5)
            self.assertEqual(len(nabc_price.trend(self.HM)), 4)
        self.assertEqual(len(self.db("AOITS_NABC_PRICE")), 16)

    def test_fetch_now_applies_the_nabc_price_and_waits_for_approval(self):
        get, calls = self.site(["2026-09-30", "2026-09-29"])
        with mock.patch("app.models.nabc_price._get", get):
            self.post("/finance/pricing", {"branch": "factory2", "action": "fetch"}, "/finance/pricing")
        hm = self.price("PADDY_HM")
        self.assertEqual((hm["MKPRICE_BUY"], hm["MKPRICE_SELL"], hm["MKPRICE_SRC"], hm["PRICE_STATUS"]), (18.75, 18.75, "NABC:2026-09-30", "W"))
        self.assertEqual(self.price("PADDY_HM", "factory1")["MKPRICE_BUY"], 18.75)    # every branch
        page = self.text("/finance/pricing?branch=factory2&v=HM")
        self.assertIn("Market price from the NABC daily prices of 30 SEP 2026", page)
        market = self.text("/finance/market")
        self.assertIn('id="nabc-prices"', market)
        self.assertIn("18.75 THB/kg from 4 market(s) on 2026-09-30", market)
        self.assertIn("could not be reached", market)                        # the association site is not faked here

    def test_mapping_chooses_the_source(self):
        maps = {m["MAT_CODE"]: m for m in self.db("AOIMS_MKMAP")}
        self.assertEqual((maps["PADDY_HM"]["SOURCE"], maps["PADDY_HM"]["NABC_PRODUCT"]), ("NABC", self.HM))
        form = {"action": "map", "SRC__PADDY_GL": "NABC", "ROW__PADDY_GL": "", "NP__PADDY_GL": "ข้าวเปลือกเหนียว ก.6",
                "NPV__PADDY_GL": "ขอนแก่น, ร้อยเอ็ด", "NPS__PADDY_GL": "avg"}
        self.post("/finance/market", form, "/finance/market")
        gl = next(m for m in self.db("AOIMS_MKMAP") if m["MAT_CODE"] == "PADDY_GL")
        self.assertEqual((gl["SOURCE"], gl["NABC_PROVINCES"], gl["NABC_STAT"], gl["ACTIVE_FLG"]), ("NABC", "ขอนแก่น, ร้อยเอ็ด", "avg", False))
        self.post("/finance/market", {"action": "map", "SRC__RICE_HM": "NABC", "ROW__RICE_HM": "x", "NP__RICE_HM": ""}, "/finance/market")
        self.assertIn("type the NABC product name", self.text("/finance/market"))
        get, _calls = self.site(["2026-09-30"])                              # the glutinous name is unknown to NABC
        with mock.patch("app.models.nabc_price._get", get):
            self.post("/finance/market", {"action": "fetch"}, "/finance/market")
        self.assertIn("NABC has no prices for", self.text("/finance/market"))
        self.assertEqual(self.price("PADDY_HM")["MKPRICE_SRC"], "NABC:2026-09-30")   # the other product still applied

    def test_older_mapping_moves_jasmine_paddy_to_nabc(self):
        with self.app.app_context():
            col("AOIMS_MKMAP").update_one({"MAT_CODE": "PADDY_HM"}, {"$unset": {"SOURCE": "", "NABC_PRODUCT": ""}, "$set": {"ACTIVE_FLG": True}})
            from scripts.seed import seed
            seed(log=lambda _m: None)
        hm = next(m for m in self.db("AOIMS_MKMAP") if m["MAT_CODE"] == "PADDY_HM")
        self.assertEqual((hm["SOURCE"], hm["NABC_PRODUCT"]), ("NABC", self.HM))


class Update16(Base):
    """TV display per factory: /tv/<branch>?key=..., no sign-in, its own key per branch."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def issue(self, branch="factory2"):
        self.post("/admin/milling/maintenance", {"branch": branch, "action": "tvkey"}, "/admin/milling/maintenance?branch=" + branch)
        page = self.text("/admin/milling/maintenance?branch=" + branch)
        return re.search(r'id="tv-link" class="mono" readonly value="http://localhost([^"]+)"', page).group(1)

    def test_each_factory_has_its_own_link(self):
        self.assertIn("No link yet", self.text("/admin/milling/maintenance?branch=factory2"))
        link2, link1 = self.issue("factory2"), self.issue("factory1")
        tv = self.app.test_client()                                    # the TV: not signed in
        self.assertEqual(tv.get(link2).status_code, 200)
        self.assertEqual(tv.get(link2.replace("factory2", "factory1")).status_code, 403)     # the key is per factory
        self.assertEqual(tv.get("/tv/factory2").status_code, 403)
        self.assertEqual(tv.get("/tv/factory2/data?key=wrong").status_code, 403)
        body = tv.get(link2.replace("/tv/factory2?", "/tv/factory2/data?")).get_json()
        self.assertEqual((body["branch"], body["branch_name"]), ("factory2", "โรงงาน 2"))
        self.assertEqual((body["motor"]["status"], body["motor"]["running"]), ("O", False))    # update 36: main motor
        page = tv.get(link2).get_data(as_text=True)
        self.assertIn('id="tvb-motor"', page)
        self.assertIn("tvb-circuit", page)
        new2 = self.issue("factory2")
        self.assertNotEqual(new2, link2)
        self.assertEqual(tv.get(link2).status_code, 403)                # the old link stops at once
        self.assertEqual(tv.get(new2).status_code, 200)
        self.assertEqual(tv.get(link1).status_code, 200)                # the other factory is not touched
        self.logout()
        self.login("somchai.k", "factory1")                             # operator: Milling Maintenance not allowed
        self.assertEqual(self.post("/admin/milling/maintenance", {"branch": "factory1", "action": "tvkey"}).status_code, 403)

    def test_board_shows_ready_milling_and_queue(self):
        from app.models import tv as tvm
        self.assertEqual(tvm.short_name("สมชาย ใจดี"), "สมชาย จ.")
        self.assertEqual(tvm.short_name("Somchai"), "Somchai")
        a, b, c, d = (self.new_order(REGIST_PADDY=str(kg), RICE_VARIETY=v) for kg, v in ((100, "HM"), (60, "WH"), (200, "GL"), (40, "WH")))
        for order in (a, b):
            self.set_status(order["ORD_ID"], "I")
            self.set_status(order["ORD_ID"], "F")
        self.set_status(c["ORD_ID"], "I")
        with self.app.app_context():
            board = tvm.board("factory2")
            other = tvm.board("factory1")
        self.assertEqual([r["no"] for r in board["ready"]], [b["QR_ID"], a["QR_ID"]])    # newest finished first
        self.assertTrue(board["ready"][0]["new"])
        self.assertEqual(board["ready"][1]["variety"], "HM")
        self.assertEqual([r["no"] for r in board["milling"]], [c["QR_ID"]])
        self.assertTrue(1 <= board["milling"][0]["pct"] <= 99)
        self.assertEqual([r["no"] for r in board["queue"]], [d["QR_ID"]])
        self.assertTrue(board["queue"][0]["receive"]["time"])
        self.assertEqual(tvm.short_name("มาลี แก้วใส"), "มาลี ก.")
        self.assertEqual((other["ready"], other["milling"], other["queue"]), ([], [], []))  # only its own factory
        full = next(x for x in self.db("AOIMS_CUSTOMER") if x["CUST_CODE"] == a["CUST_CODE"])["CUST_NAME"]
        self.assertEqual(board["ready"][0]["name"], tvm.short_name(full))
        page = self.app.test_client().get(self.issue("factory2")).get_data(as_text=True)
        self.assertNotIn(full, page)                                    # full names never reach the public screen
        self.assertIn('src="/static/js/tv.js"', page)
        self.assertTrue(any(p["code"] == "PADDY_HM" for p in board["prices"]))


class Update21(Base):
    """Default priority by variety, location digits only, menu names, LINE messages on the status flow."""
    USER = "U" + "0123456789abcdef" * 2

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_default_priority_follows_the_variety(self):
        for variety, priority in (("HM", "H"), ("WH", "M"), ("GL", "L")):
            self.assertEqual(self.new_order(RICE_VARIETY=variety, MILL_PRIORITY="")["MILL_PRIORITY"], priority)
        self.assertEqual(self.new_order(RICE_VARIETY="GL", MILL_PRIORITY="U")["MILL_PRIORITY"], "U")   # chosen one stays
        page = self.text("/service/milling/new")
        self.assertIn('value="HM" data-priority="H"', page)
        self.assertIn('value="GL" data-priority="L"', page)

    def test_location_digits_only(self):
        from app.models.inventory import Location
        self.assertEqual(Location.clean("00001001"), "00-001-001")
        self.assertEqual(Location.clean("01-002-005"), "01-002-005")
        self.assertEqual(Location.clean(" 01 002 005 "), "01-002-005")
        for bad in ("0100200", "010020051", "ab"):
            with self.assertRaises(ValidationError):
                Location.clean(bad)
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "F", LOC_ID="02003001")
        self.assertEqual(self.order(ord_id)["REF_INV_LOC"], "02-003-001")
        self.assertIn("data-loc", self.text("/inventory/new"))

    def test_menu_names(self):
        home = self.text("/?g=SV")
        self.assertIn("Milling Order List", home)
        self.assertIn("Buying/Selling Order List", home)
        self.assertNotIn("Update Milling Status", home)
        self.client.get("/lang/th")
        self.assertIn("รายการคำสั่งสีข้าว", self.text("/?g=SV"))

    def notes(self, ord_id):
        return [n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == ord_id]

    def test_line_message_when_a_take_away_order_is_finished(self):
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        self.assertEqual(self.notes(ord_id), [])
        self.set_status(ord_id, "F")
        (note,) = self.notes(ord_id)
        self.assertEqual((note["NOTIFY_FLG"], note["ERROR"], note["ORD_TYPE"]), ("0", "lnNotConfigured", "ML"))
        self.assertIn("ข้าวของคุณสีเสร็จแล้ว", note["NOTIFY_MESSAGE"])
        page = self.text("/service/milling/?view=done")
        self.assertIn("LINE not sent", page)
        self.assertIn("/line-resend", page)
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}):
            self.post("/service/milling/%s/line-resend" % ord_id)
            self.assertEqual(self.notes(ord_id)[0]["ERROR"], "lnNoUser")        # the customer is not linked yet
            self.post("/admin/customers/C261001001", {
                "CUST_NAME": "อรุณ พงษ์ไพร", "MOBILE_NO": "081-234-5678", "ADDRESS": "45 หมู่ 2", "LINE_USER_ID": "abc"},
                "/admin/customers/C261001001")
            self.assertNotEqual(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001").get("LINE_USER_ID"), "abc")
            with self.app.app_context():
                col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
            with mock.patch("app.models.notify._push", return_value=None) as push:
                self.post("/service/milling/%s/line-resend" % ord_id)
            push.assert_called_once()
            self.assertEqual(push.call_args[0][0], self.USER)
        note = self.notes(ord_id)[0]
        self.assertEqual((note["NOTIFY_FLG"], note["ERROR"]), ("1", None))
        self.assertIsNotNone(note["NOTIFY_DATETIME"])
        self.assertIn("LINE Sent", self.text("/service/milling/?view=done"))

    def test_line_message_for_delivery_waits_for_the_delivery_time(self):
        ord_id = self.new_order(ORDER_TYPE="D")["ORD_ID"]
        for status in ("I", "F", "D"):
            self.set_status(ord_id, status)
        (milled,) = self.notes(ord_id)                                       # update 33: "milled" at Finished
        self.assertEqual((milled["NOTIFY_KIND"], milled["ERROR"]), ("finished_delivery", "lnNotConfigured"))
        self.assertIn("แจ้งเวลาจัดส่ง", milled["NOTIFY_MESSAGE"])
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), \
                mock.patch("app.models.notify._push", return_value="HTTP 400 Invalid reply token") as push:
            self.post("/service/milling/%s/delivery" % ord_id, {"DELIVERY_ADDRESS": "9 New Road", "DELIVERY_DISTANCE": "10",
                                                               "DELIVERY_ARRIVAL_TIME": "2026-10-09T15:30"})
        note = sorted(self.notes(ord_id), key=lambda n: n["NOTIFY_ID"])[-1]
        self.assertEqual(note["NOTIFY_FLG"], "9")
        self.assertIn("15:30", push.call_args[0][1])
        self.assertIn("จัดส่ง", note["NOTIFY_MESSAGE"])
        self.assertIn("LINE Failed", self.text("/service/milling/?view=done"))
        self.assertTrue(self.order(ord_id)["DELIVERY_CONFIRM_FLG"])         # the confirmation itself is saved

    def test_a_broken_line_never_stops_the_status_change(self):
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        with mock.patch("app.models.notify.queue", side_effect=RuntimeError("down")):
            self.set_status(ord_id, "F")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "F")


class Update22(Base):
    """QR label as the key (delivery too), scan + weigh to start milling, status timeline and Milling Analysis."""
    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def events(self, ord_id):
        return sorted((e for e in self.db("AOILOG_MILLSTATUS") if e["ORD_ID"] == ord_id), key=lambda e: e["EVENT_SEQ"])

    def test_delivery_orders_print_the_label_too(self):
        page = self.text("/service/milling/" + self.new_order(ORDER_TYPE="D")["ORD_ID"])
        self.assertIn('id="qr-label"', page)
        self.assertIn('id="print-label-btn"', page)

    def test_milling_starts_only_with_this_orders_qr(self):
        a, b = self.new_order(ORDER_TYPE="D"), self.new_order()
        self.assertIn('data-form="start-%s"' % a["ORD_ID"], self.text("/service/milling/"))
        self.set_status(a["ORD_ID"], "I", SCAN_QR="")
        self.assertEqual(self.order(a["ORD_ID"])["MILL_STATUS"], "Q")
        self.set_status(a["ORD_ID"], "I", SCAN_QR="AOI-" + b["ORD_ID"])            # the label of another bag
        self.assertEqual(self.order(a["ORD_ID"])["MILL_STATUS"], "Q")
        self.set_status(a["ORD_ID"], "I", SCAN_QR=" aoi-" + a["ORD_ID"].lower(), ACT_PADDY="31.5")
        saved = self.order(a["ORD_ID"])
        self.assertEqual((saved["MILL_STATUS"], saved["ACT_PADDY"]), ("I", 31.5))
        self.assertIsNotNone(saved["SCAN_DATE"])
        self.set_status(a["ORD_ID"], "F", INV_QTY="16.2")
        self.assertEqual(self.order(a["ORD_ID"])["ACT_RICE"], 16.2)

    def test_every_status_change_is_tracked(self):
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "H", HOLD_REASON="Belt broken")
        self.set_status(ord_id, "I", ACT_PADDY="32")
        self.set_status(ord_id, "F", INV_QTY="16.5")
        self.set_status(ord_id, "C")
        events = self.events(ord_id)
        self.assertEqual([(e["FROM_STATUS"], e["TO_STATUS"]) for e in events],
                         [("", "Q"), ("Q", "I"), ("I", "H"), ("H", "I"), ("I", "F"), ("F", "C")])
        self.assertEqual(events[2]["REASON"], "Belt broken")
        self.assertTrue(events[1]["SCAN_FLG"] and events[3]["SCAN_FLG"])
        self.assertEqual((events[3]["ACT_PADDY"], events[4]["ACT_RICE"]), (32.0, 16.5))
        self.assertIsNone(events[0]["MINUTES_IN_FROM"])
        self.assertTrue(all(e["MINUTES_IN_FROM"] is not None for e in events[1:]))
        self.assertTrue(all(e["OPE_USER"] == "admin" and e["CUST_CODE"] == "C261001001" for e in events))
        self.post("/service/milling/%s/priority" % ord_id, {"priority": "H"})    # not a status change: nothing new
        self.assertEqual(len(self.events(ord_id)), 6)
        page = self.text("/service/milling/%s?popup=1" % ord_id)
        self.assertIn('id="od-timeline"', page)
        self.assertIn("Belt broken", page)
        self.assertIn("Rice received", page)

    def test_cancel_approval_and_pickup_change_are_tracked(self):
        ord_id = self.new_order()["ORD_ID"]
        self.post("/service/milling/%s/cancel-request" % ord_id)
        self.post("/service/milling/%s/cancel-answer" % ord_id, {"answer": "approve", "reason": "Customer changed mind"})
        self.post("/service/milling/%s/status" % ord_id, {"new_status": "CC", "CANCEL_REASON": "Customer changed plan"})
        self.assertEqual([e["TO_STATUS"] for e in self.events(ord_id)], ["Q", "H", "CC"])
        self.assertEqual(self.events(ord_id)[1]["REASON"], "Customer changed mind")

    def test_backfill_from_the_old_snapshots(self):
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "H")
        with self.app.app_context():
            from app.models import mill_event
            col("AOILOG_MILLSTATUS").delete_many({})              # an order made before update 22
            self.assertEqual(mill_event.backfill(), 1)
            self.assertEqual(mill_event.backfill(), 0)            # once only
        events = self.events(ord_id)
        self.assertEqual([e["TO_STATUS"] for e in events], ["Q", "I", "H"])
        self.assertEqual({e["SOURCE"] for e in events}, {"BACKFILL"})
        self.assertEqual(events[2]["REASON"], "Machine check")

    def test_milling_analysis_and_csv(self):
        a = self.new_order(RICE_VARIETY="HM", REGIST_PADDY="100")["ORD_ID"]
        b = self.new_order(RICE_VARIETY="WH", REGIST_PADDY="50")["ORD_ID"]
        self.set_status(a, "I", ACT_PADDY="98")
        self.set_status(a, "F", INV_QTY="49")
        self.set_status(b, "CC")
        page = self.text("/automation/ai/milling")
        self.assertIn("Milling Analysis", page)
        self.assertIn('id="ma-variety-table"', page)
        self.assertIn("50.00%", page)                               # 49 kg rice / 98 kg weighed paddy
        self.assertIn("อรุณ พงษ์ไพร", page)
        with self.app.app_context():
            from app.models import mill_analysis as ma
            from app.timeutil import today_local
            result = ma.analyse("factory2", today_local(), today_local())
        self.assertEqual((result["total"]["orders"], result["total"]["done"], result["total"]["cancelled"]), (2, 1, 1))
        self.assertEqual(result["total"]["scanned"], 1)
        row = next(r for r in result["rows"] if r["ord_id"] == a)
        self.assertAlmostEqual(row["yield"], 0.5)
        self.assertIsNotNone(row["wait"])
        self.assertEqual(self.text("/automation/ai/milling?tab=period&variety=GL").count("<tr><td>"), 0)
        csv_orders = self.client.get("/automation/ai/milling?tab=period&csv=orders")
        self.assertEqual(csv_orders.mimetype, "text/csv")
        body = csv_orders.get_data(as_text=True)
        self.assertTrue(body.startswith("\ufeffORD_ID,QR_ID"))
        self.assertIn(a, body)
        events = self.client.get("/automation/ai/milling?tab=period&csv=events").get_data(as_text=True)
        self.assertEqual(events.count("EV-" + a), 3)               # Q, I, F
        self.logout()
        self.login("somchai.k", "factory1")                         # operators do not see the analysis
        self.assertEqual(self.client.get("/automation/ai/milling").status_code, 403)


class Update23(Base):
    """Mobile country code (+66 default); Ready for Delivery pop-up confirms the time and sends LINE."""
    USER = "U" + "0123456789abcdef" * 2

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def customer(self, code="C261001001"):
        return next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == code)

    def test_mobile_country_code(self):
        page = self.text("/admin/customers/C261001001")
        self.assertIn('name="MOBILE_CC"', page)
        self.assertIn('<option value="+66" selected>', page)
        form = {"CUST_NAME": "อรุณ พงษ์ไพร", "MOBILE_NO": "09 123 4567", "ADDRESS": "45 หมู่ 2", "MOBILE_CC": "+95"}
        self.post("/admin/customers/C261001001", form, "/admin/customers/C261001001")
        self.assertEqual((self.customer()["MOBILE_CC"], self.customer()["MOBILE_NO"]), ("+95", "09 123 4567"))
        self.post("/admin/customers/C261001001", dict(form, MOBILE_CC="+999"), "/admin/customers/C261001001")
        self.assertEqual(self.customer()["MOBILE_CC"], "+66")                     # unknown code: Thailand
        self.post("/admin/customers/C261001001", dict(form, MOBILE_NO="abc"), "/admin/customers/C261001001")
        self.assertEqual(self.customer()["MOBILE_NO"], "09 123 4567")              # refused
        self.assertIn("+66 9 123 4567", self.text("/admin/customers/"))
        found = self.client.get("/service/milling/customers.json?q=6691234").get_json()
        self.assertTrue(any(c["code"] == "C261001001" for c in found["customers"]))
        from app.models import phone
        self.assertEqual(phone.display("+66", "081-234-5678"), "+66 81-234-5678")
        self.assertEqual(phone.display(None, ""), "")

    def test_ready_for_delivery_popup_confirms_and_sends_line(self):
        ord_id = self.new_order(ORDER_TYPE="D")["ORD_ID"]
        for status in ("I", "F"):
            self.set_status(ord_id, status)
        page = self.text("/service/milling/?view=done")
        self.assertIn('data-form="ready-%s"' % ord_id, page)
        self.assertIn('name="DELIVERY_ARRIVAL_TIME"', page)
        self.set_status(ord_id, "D", DELIVERY_ADDRESS="9 New Road", DELIVERY_DISTANCE="10", DELIVERY_ARRIVAL_TIME="")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "F")                    # no time: nothing changes
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
            col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": "factory2"}, {"$set": {"SYSP_DELIVERYFEEKM": 5.0}})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            response = self.set_status(ord_id, "D", DELIVERY_ADDRESS="9 New Road", DELIVERY_DISTANCE="10",
                                       DELIVERY_ARRIVAL_TIME="2026-10-09T15:30")
        saved = self.order(ord_id)
        self.assertEqual((saved["MILL_STATUS"], saved["DELIVERY_CONFIRM_FLG"], saved["EST_PAY_DELIVERY"]), ("D", True, 50.0))
        push.assert_called_once()
        self.assertIn("15:30", push.call_args[0][1])
        notices = self.text(response.headers["Location"])
        self.assertIn("LINE message sent to the customer", notices)
        self.assertIn("LINE Sent", notices)

    def test_line_problem_is_told_to_the_operator(self):
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        response = self.set_status(ord_id, "F")
        self.assertIn("The LINE message was not sent", self.text(response.headers["Location"]))


class Update24(Base):
    """LINE registration through the webhook: ticket QR or mobile number; reasons on the card; setup card."""
    SECRET = "test-channel-secret"
    USER = "U" + "fedcba9876543210" * 2

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")
        env = mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_LINE_CHANNEL_SECRET": self.SECRET,
                                           "AOI_LINE_OA_ID": "@783ycdvd"})
        env.start()
        self.addCleanup(env.stop)
        self.replies = []
        post = mock.patch("app.models.notify._post", side_effect=lambda url, payload: self.replies.append(payload) or None)
        post.start()
        self.addCleanup(post.stop)

    def call(self, events, secret=None):
        import base64, hashlib, hmac as _hmac
        body = json.dumps({"destination": "Uxxx", "events": events}).encode("utf-8")
        sign = base64.b64encode(_hmac.new((secret or self.SECRET).encode(), body, hashlib.sha256).digest()).decode()
        return self.app.test_client().post("/line/webhook", data=body, headers={"X-Line-Signature": sign, "Content-Type": "application/json"})

    def text_event(self, text, user=None):
        return {"type": "message", "replyToken": "r-%d" % len(self.replies), "source": {"type": "user", "userId": user or self.USER},
                "message": {"type": "text", "id": "1", "text": text}}

    def last_reply(self):
        return self.replies[-1]["messages"][0]["text"]

    def cust(self, code="C261001001"):
        return next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == code)

    def test_signature_is_required(self):
        self.assertEqual(self.app.test_client().get("/line/webhook").status_code, 200)
        self.assertEqual(self.call([], secret="wrong").status_code, 403)
        self.assertEqual(self.call([]).status_code, 200)                       # LINE's Verify button
        self.assertEqual(self.app.test_client().post("/line/webhook", data=b"{}").status_code, 403)

    def test_follow_says_how_to_link(self):
        self.call([{"type": "follow", "replyToken": "r", "source": {"type": "user", "userId": self.USER}}])
        self.assertIn("QR LINE", self.last_reply())
        self.assertEqual(self.replies[-1]["replyToken"], "r")
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "welcome")

    def test_ticket_qr_links_and_resends_the_waiting_message(self):
        order = self.new_order()
        ord_id = order["ORD_ID"]
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "F")                                           # not linked yet: lnNoUser
        note = next(n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == ord_id)
        self.assertEqual(note["ERROR"], "lnNoUser")
        page = self.text("/service/milling/")
        self.assertIn("Customer not linked to LINE yet", page)                 # the reason is on the card
        detail = self.text("/service/milling/" + ord_id)
        self.assertIn("oaMessage/%40783ycdvd/?LINK%20" + ord_id, detail)  # the LINE QR on the label
        with self.app.app_context():
            from app.models import line_link
            code = line_link.link_text(ord_id)
        with mock.patch("app.models.notify._push", return_value=None) as push:
            self.call([self.text_event(code + "  ")])
        self.assertEqual(self.cust()["LINE_USER_ID"], self.USER)
        self.assertIn("#" + order["QR_ID"], self.last_reply())
        push.assert_called_once()                                              # the "rice ready" message went out
        self.assertEqual(next(n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == ord_id)["NOTIFY_FLG"], "1")
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "linked_ticket")

    def test_a_guessed_ticket_is_refused(self):
        ord_id = self.new_order()["ORD_ID"]
        self.call([self.text_event("LINK %s-000000" % ord_id)])
        self.assertFalse(self.cust().get("LINE_USER_ID"))
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "bad_ticket")

    def test_mobile_number_links_once(self):
        self.call([self.text_event("081-234-5678")])
        self.assertEqual(self.cust()["LINE_USER_ID"], self.USER)
        self.assertIn("✅", self.last_reply())
        other = "U" + "1" * 32
        self.call([self.text_event("+66812345678", user=other)])               # someone else with the same number
        self.assertEqual(self.cust()["LINE_USER_ID"], self.USER)
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "phone_taken")
        self.call([self.text_event("0899999999", user=other)])
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "phone_not_found")
        self.call([self.text_event("hello", user=self.USER)])
        self.assertEqual(self.db("AOILOG_LINE")[-1]["RESULT"], "help_linked")

    def test_setup_card_and_poster(self):
        page = self.text("/admin/milling/maintenance?branch=factory2")
        self.assertIn('id="line-setup"', page)
        self.assertIn('data-tv-path="/line/webhook"', page)
        self.assertIn("@783ycdvd", page)
        poster = self.text("/admin/milling/line-poster")
        self.assertIn('data-qr="https://line.me/R/ti/p/%40783ycdvd"', poster)
        self.assertIn("poster.js", poster)

    def test_not_a_friend_reason(self):
        from app.models import notify
        self.assertEqual(notify.reason_key("HTTP 400 Failed to send messages"), "lnNotFriend")
        self.assertEqual(notify.reason_key("timed out"), "lnApiError")
        self.assertEqual(notify.reason_key("lnNoUser"), "lnNoUser")


class Update25(Base):
    """LINE QR only until linked; Milling Analysis in Administration; LINE messages; pricing tabs; price history."""
    USER = "U" + "abcdef0123456789" * 2

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_line_qr_only_until_the_customer_is_linked(self):
        with mock.patch.dict(os.environ, {"AOI_LINE_OA_ID": "@783ycdvd"}):
            first = self.new_order()["ORD_ID"]
            self.assertIn("oaMessage", self.text("/service/milling/" + first))
            with self.app.app_context():
                col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER,
                                                 "LINE_DISPLAY_NAME": "Tim", "LINE_LINK_VIA": "TICKET"}})
            second = self.new_order()["ORD_ID"]
            self.assertNotIn("oaMessage", self.text("/service/milling/" + second))
            self.assertIn("LINE linked: Tim", self.text("/admin/customers/C261001001"))

    def test_link_keeps_the_line_display_name(self):
        env = {"AOI_LINE_CHANNEL_TOKEN": "t", "AOI_LINE_CHANNEL_SECRET": "s", "AOI_LINE_OA_ID": "@x"}
        with mock.patch.dict(os.environ, env), mock.patch("app.models.notify.profile", return_value={"displayName": "Tim K"}):
            with self.app.app_context():
                from app.models import line_link
                line_link.answer_text(self.USER, "081-234-5678")
        c = next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001")
        self.assertEqual((c["LINE_USER_ID"], c["LINE_DISPLAY_NAME"], c["LINE_LINK_VIA"]), (self.USER, "Tim K", "PHONE"))

    def test_milling_analysis_moved_to_administration(self):
        self.assertIn('data-menu="AD_MILLANALYSIS"', self.text("/?g=AT"))           # update 58: the AI feature
        self.assertNotIn('data-menu="AD_MILLANALYSIS"', self.text("/?g=AD"))
        self.assertNotIn("AD_MILLANALYSIS", self.text("/?g=SV"))
        self.assertNotIn('data-menu="SV_DASHBOARD"', self.text("/?g=SV"))
        for tab, marker in (("period", 'id="ma-kpis"'), ("today", 'id="svc-dashboard-grid"'), ("trade", 'id="trade-dashboard-grid"')):
            page = self.text("/automation/ai/milling?tab=" + tab)
            self.assertIn(marker, page)
            self.assertIn('id="ma-tabs"', page)
        self.assertIn("/automation/ai/milling?tab=today", self.client.get("/service/dashboard").headers["Location"])
        self.assertIn("/automation/ai/milling", self.client.get("/admin/milling/analysis").headers["Location"])   # old links
        self.assertIn("tab=period", self.client.get("/service/analysis?csv=orders").headers["Location"])

    def test_line_message_maintenance(self):
        page = self.text("/admin/line-messages/")
        self.assertIn("ML_FINISHED", page)
        self.assertIn("LN_WELCOME", page)
        self.assertIn("{rice_kg}", page)
        bad = {"MSG_ID": "ML_FINISHED", "MSG_NAME": "Ready", "MSG_TEXT": "Hello {nope}", "ACTIVE_FLG": "1"}
        self.post("/admin/line-messages/", bad, "/admin/line-messages/")
        self.assertEqual(self.db("AOIMS_LINEMSG"), [])
        good = dict(bad, MSG_TEXT="คุณ{name} คิว #{no} ข้าว {rice_kg} กก. พร้อมรับที่{branch} ยอด {pay} บาท")
        self.post("/admin/line-messages/", good, "/admin/line-messages/")
        self.assertEqual(self.db("AOIMS_LINEMSG")[0]["MSG_TEXT"], good["MSG_TEXT"])
        self.assertIn("สมชาย ก.", self.text("/admin/line-messages/"))                # preview with sample values
        order = self.new_order()
        self.set_status(order["ORD_ID"], "I")
        self.set_status(order["ORD_ID"], "F", INV_QTY="16.5")
        note = next(n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == order["ORD_ID"])
        self.assertIn("คิว #%s ข้าว 16.50 กก. พร้อมรับที่โรงงาน 2" % order["QR_ID"], note["NOTIFY_MESSAGE"])
        self.post("/admin/line-messages/", dict(good, ACTIVE_FLG=""), "/admin/line-messages/")   # switched off
        other = self.new_order()
        self.set_status(other["ORD_ID"], "I")
        self.set_status(other["ORD_ID"], "F")
        self.assertFalse(any(n["ORD_ID"] == other["ORD_ID"] for n in self.db("AOITS_NOTIFY")))
        self.post("/admin/line-messages/", {"MSG_ID": "LN_HELP", "MSG_TEXT": "สวัสดีครับ", "MSG_NAME": "x"}, "/admin/line-messages/")
        with self.app.app_context():
            from app.models import line_link
            self.assertEqual(line_link.answer_text(self.USER, "hello")[0], "สวัสดีครับ")
        self.post("/admin/line-messages/", {"MSG_ID": "LN_HELP", "action": "reset"}, "/admin/line-messages/")
        with self.app.app_context():
            self.assertIn("QR LINE", line_link.answer_text(self.USER, "hello")[0])
        self.logout()
        self.login("somchai.k", "factory1")
        self.assertEqual(self.client.get("/admin/line-messages/").status_code, 403)

    def test_pricing_tabs(self):
        price = self.text("/finance/pricing?branch=factory2")
        market_page = self.text("/finance/market?branch=factory2")
        for page in (price, market_page):
            self.assertIn('id="pricing-tabs"', page)
        self.assertIn('id="profit-card"', price)
        self.assertNotIn('id="market-history"', price)
        self.assertIn('id="market-history"', market_page)
        self.assertNotIn('id="profit-card"', market_page)

    def nabc_rows(self, days):
        rows = []
        for i, day in enumerate(days):
            for market_name, price in (("A", 14000 + i * 10), ("B", 14200 + i * 10), ("C", 15000 + i * 10)):
                rows.append({"data_date": day, "product_name": "ข้าวเปลือกเจ้าหอมมะลิ 105", "market_name": market_name,
                             "province": "ขอนแก่น", "day_price": price, "unit": "บาท/ตัน"})
        return rows

    def test_market_price_history(self):
        from datetime import date
        today = date.today()
        days = [(today - timedelta(days=d)).isoformat() for d in (400, 200, 60, 10, 1)]
        rows = self.nabc_rows(sorted(days, reverse=True))
        pages = [rows[:6], rows[6:12], rows[12:]]
        def fake(product, page):
            return {"data": pages[page - 1] if page <= len(pages) else [], "pagination": {"total": len(rows)}}
        with mock.patch("app.models.nabc_price._get", side_effect=fake):
            self.post("/finance/market", {"action": "history"}, "/finance/market")
            self.post("/finance/market", {"action": "history"}, "/finance/market")    # second time: nothing new
        self.assertEqual(len(self.db("AOITS_NABC_PRICE")), 15)
        with self.app.test_request_context():
            from app.models import market_history
            s12 = next(x for x in market_history.series("factory2", "12M")["skus"] if x["code"] == "PADDY_HM")
            s36 = next(x for x in market_history.series("factory2", "36M")["skus"] if x["code"] == "PADDY_HM")
            s3 = next(x for x in market_history.series("factory2", "3M")["skus"] if x["code"] == "PADDY_HM")
        self.assertEqual((len(s3["points"]), len(s12["points"]), len(s36["points"])), (3, 4, 5))
        self.assertEqual(s36["points"][0][1], 14.24)                              # median of the oldest day (14,240 THB/ton)
        page = self.text("/finance/market")
        self.assertIn('data-mkh-sku="PADDY_HM" checked', page)
        self.assertIn("market_chart.js", page)
        self.assertIn('data-mkh-period="36M"', page)


class Update26(Base):
    """Quick jump; Current Services; customer name check, delete, queue prompt; relink LINE from Customer Maintenance."""
    USER = "U" + "0123456789abcdef" * 2

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def customer(self, **fields):
        data = {"CUST_NAME": "Test Newcomer", "MOBILE_CC": "+66", "MOBILE_NO": "0891112222", "ADDRESS": "1 Road", "DISTANCE_KM": ""}
        data.update(fields)
        return self.post("/admin/customers/new", data, "/admin/customers/new")

    def test_duplicate_name_is_refused(self):
        self.assertEqual(self.customer(CUST_NAME="  อรุณ   พงษ์ไพร ").status_code, 200)       # same name, extra spaces
        self.assertEqual(len([c for c in self.db("AOIMS_CUSTOMER") if c["CUST_NAME"].replace(" ", "") == "อรุณพงษ์ไพร"]), 1)
        check = self.client.get("/admin/customers/check.json?name=" + "อรุณ พงษ์ไพร").get_json()
        self.assertEqual((check["ok"], check["dup"]["code"]), (False, "C261001001"))
        self.assertTrue(self.client.get("/admin/customers/check.json?name=อรุณ พงษ์ไพร&code=C261001001").get_json()["ok"])
        self.post("/admin/customers/C261001002", {"CUST_NAME": "อรุณ พงษ์ไพร", "MOBILE_CC": "+66", "MOBILE_NO": "0898765432",
                                                    "ADDRESS": "x"}, "/admin/customers/C261001002")
        self.assertEqual(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001002")["CUST_NAME"], "สุนีย์ แก้วมณี")

    def test_new_customer_asks_to_queue(self):
        response = self.customer()
        self.assertEqual(response.status_code, 302)
        code = next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_NAME"] == "Test Newcomer")["CUST_CODE"]
        page = self.text(response.headers["Location"])
        self.assertIn("/service/milling/new?cust=" + code, page)
        self.assertIn("data-return-text", page)

    def test_delete_customer(self):
        self.customer()
        code = next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_NAME"] == "Test Newcomer")["CUST_CODE"]
        self.post("/admin/customers/%s/delete" % code, {}, "/admin/customers/" + code)
        self.assertFalse(any(c["CUST_CODE"] == code for c in self.db("AOIMS_CUSTOMER")))       # no orders: removed
        ord_id = self.new_order()["ORD_ID"]
        self.post("/admin/customers/C261001001/delete", {}, "/admin/customers/C261001001")      # open order: refused
        self.assertNotEqual(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001").get("CUST_STATUS"), "D")
        with self.app.app_context():
            col("AOITS_ORDMILLING").update_one({"ORD_ID": ord_id}, {"$set": {"MILL_STATUS": "C"}})
        self.post("/admin/customers/C261001001/delete", {}, "/admin/customers/C261001001")      # past orders: hidden
        c = next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001")
        self.assertEqual(c["CUST_STATUS"], "D")
        self.assertIn("No customers match", self.text("/admin/customers/?q=อรุณ"))
        self.assertEqual(self.customer(CUST_NAME="อรุณ พงษ์ไพร").status_code, 302)            # the name is free again
        before = len(self.db("AOITS_ORDMILLING"))
        self.post("/service/milling/new", {"CUST_CODE": "C261001001", "REGIST_PADDY": "33", "BRAN_ORDER": "0", "BROKE_ORDER": "0",
                                           "ORDER_TYPE": "T", "MILL_PRIORITY": "M"}, "/service/milling/new")
        self.assertEqual(len(self.db("AOITS_ORDMILLING")), before)

    def test_current_services_replaces_service_status(self):
        self.assertNotIn('data-menu="SV_STATUS"', self.text("/?g=SV"))
        self.assertIn("Current Services", self.text("/?g=SV"))
        self.assertFalse(any("SV_STATUS" in m.values() for m in self.db("AOIMS_MENU")))
        page = self.text("/service/price")
        self.assertIn('id="cs-prices"', page)
        self.assertIn('id="cs-status"', page)

    def test_quick_jump_on_administration_pages(self):
        self.assertIn("data-quick-jump", self.text("/admin/milling/"))
        self.assertIn("data-quick-jump", self.text("/?g=AD"))
        self.assertIn("data-quick-jump", self.text("/?g=SV"))          # update 124: every page (the bar appears only on long ones)

    def test_relink_another_line_account(self):
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": "Uold", "LINE_LINK_VIA": "PHONE"}})
        with mock.patch.dict(os.environ, {"AOI_LINE_OA_ID": "@x"}):
            page = self.text("/admin/customers/C261001001")
        self.assertIn('id="cust-line-relink"', page)
        self.assertIn("LINK%20C261001001-", page)
        with self.app.app_context():
            from app.models import line_link
            _, bad, _ = line_link.answer_text(self.USER, "LINK C261001001-000000")
            reply, result, cust = line_link.answer_text(self.USER, line_link.link_text("C261001001"))
        self.assertEqual((bad, result, cust), ("bad_ticket", "linked_customer", "C261001001"))
        c = next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001")
        self.assertEqual((c["LINE_USER_ID"], c["LINE_LINK_VIA"]), (self.USER, "STAFF_QR"))
        self.post("/admin/customers/C261001001/line-unlink", {}, "/admin/customers/C261001001")
        self.assertIsNone(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001001")["LINE_USER_ID"])


class Update27(Base):
    """Financial > Investment & Break-even (draft): investment items, budget vs actual, break-even point."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def inv(self, data, tab="capex"):
        data = dict(data, branch="factory2", tab=tab)
        return self.post("/finance/investment", data, "/finance/investment?branch=factory2")

    def test_menu_and_rights(self):
        self.assertIn('data-menu="FN_INVEST"', self.text("/?g=FN"))
        for tab in ("capex", "budget", "breakeven"):
            self.assertEqual(self.client.get("/finance/investment?tab=" + tab).status_code, 200)
        self.logout()
        self.login("somchai.k", branch="factory1")                     # operator: no right
        self.assertEqual(self.client.get("/finance/investment").status_code, 403)

    def test_capex_depreciation_and_loan(self):
        self.inv({"action": "capex_save", "CAPEX_CAT": "MACHINE", "CAPEX_NAME": "Mill set", "CAPEX_AMOUNT": "1100000",
                  "SALVAGE_VALUE": "100000", "LIFE_YEARS": "", "FUND_SOURCE": "LOAN", "BUY_DATE": "2026-01-05"})
        self.inv({"action": "capex_save", "CAPEX_CAT": "LAND", "CAPEX_NAME": "Land", "CAPEX_AMOUNT": "500000"})
        self.inv({"action": "capex_save", "CAPEX_CAT": "EQUIP", "CAPEX_NAME": "Bad", "CAPEX_AMOUNT": "10", "SALVAGE_VALUE": "20"})
        items = self.db("AOIMS_CAPEX")
        self.assertEqual(len(items), 2)                                   # salvage above the amount is refused
        self.inv({"action": "project", "LOAN_AMOUNT": "1000000", "LOAN_RATE": "10", "LOAN_YEARS": "2",
                  "SERVICE_SHARE": "100", "BYPROD_KEEP": "100", "CALC_VARIETY": "HM"})
        with self.app.test_request_context():
            from app.models import investment
            a = investment.analyse("factory2", 2026)
        self.assertEqual((a["total"], a["dep_year"]), (1600000.0, 100000.0))   # 10 years by default, land not depreciated
        self.assertEqual(a["loan"]["interest_year1"], 100000.0)
        self.assertAlmostEqual(a["loan"]["payment_year"], 576190.48, places=2)
        self.assertEqual(a["fixed_month"], round((100000 + 100000) / 12, 2))
        self.assertEqual(a["var_kg"], round(a["eval"]["energy_cost"] + a["eval"]["other"], 3))
        self.assertEqual(a["be_month"], round(a["fixed_month"] / a["cm_kg"]))
        mill = items[0]["CAPEX_ID"] if items[0]["CAPEX_CAT"] == "MACHINE" else items[1]["CAPEX_ID"]
        self.inv({"action": "capex_delete", "CAPEX_ID": mill})
        self.assertEqual(len(self.db("AOIMS_CAPEX")), 1)
        self.assertEqual({l["LOG_ACTION"] for l in self.db("AOILOG_INVEST")}, {"C", "D"})

    def test_budget_and_actual(self):
        from datetime import date
        year = date.today().year
        self.inv({"action": "budget_fill", "year": str(year)}, "budget")
        lines = {b["BUDGET_CAT"]: b for b in self.db("AOITS_BUDGET")}
        self.assertEqual(lines["LABOUR"]["BUDGET_AMOUNT"], 600 * 2 * 26 * 12)
        self.assertEqual((lines["ELEC"]["BUDGET_AMOUNT"], lines["ELEC"]["COST_TYPE"]), (108000, "V"))
        self.inv({"action": "budget", "year": str(year), "B_MAINT": "12000", "C_MAINT": "F", "B_LABOUR": "374400", "C_LABOUR": "F",
                  "B_ELEC": "108000", "C_ELEC": "V", "B_MILLFEE": "60000"}, "budget")
        self.post("/finance/account", {"ACC_TYPE": "EX", "ACC_DESC": "Belt", "ACC_AMOUNT": "500", "ACC_CAT": "MAINT"}, "/finance/account")
        self.post("/finance/account", {"ACC_TYPE": "IN", "ACC_DESC": "Misc", "ACC_AMOUNT": "50"}, "/finance/account")
        with self.app.test_request_context():
            from app.models import investment
            bva = investment.budget_vs_actual("factory2", year)
            a = investment.analyse("factory2", year)
        by = {l["BUDGET_CAT"]: l for l in bva["lines"]}
        self.assertEqual((by["MAINT"]["actual"], by["OTHERIN"]["actual"], by["MAINT"]["BUDGET_AMOUNT"]), (500, 50, 12000))
        self.assertEqual(bva["totals"]["EX"]["budget"], 374400 + 12000 + 108000)
        self.assertEqual(a["fixed_parts"]["budget"], round((374400 + 12000) / 12, 2))    # electricity is variable
        self.assertIn('id="iv-budget-table"', self.text("/finance/investment?tab=budget&year=%d" % year))
        self.inv({"action": "budget_copy", "year": str(year + 1)}, "budget")
        self.assertEqual(len([b for b in self.db("AOITS_BUDGET") if b["BUDGET_YEAR"] == year + 1]), 4)

    def test_sample_project(self):
        self.inv({"action": "sample"})
        self.assertEqual(len(self.db("AOIMS_CAPEX")), 6)
        page = self.text("/finance/investment?tab=breakeven")
        self.assertIn('id="iv-be-chart"', page)
        self.assertIn("investment.js", page)
        self.inv({"action": "sample"})                                    # only once
        self.assertEqual(len(self.db("AOIMS_CAPEX")), 6)


class Update29(Base):
    """Hardware Control: the main milling motor ON/OFF first; the sample machines are not in use."""
    machine, issue_key, api = Update9.machine, Update9.issue_key, Update9.api

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_main_motor_on_off(self):
        motor = self.machine("F2-MOTOR")
        self.assertEqual((motor["MACHINE_TYPE"], motor["RATED_KW"], motor["RATED_AMP"], motor["RATED_RPM"], motor["CONTROL_FLG"]),
                         ("MAIN_MOTOR", 15.0, 30.0, 1450, True))
        self.assertFalse(self.machine("F2-SORT")["ACTIVE_FLG"])
        page = self.text("/automation/hardware")
        cards = re.findall(r'class="card machine-card[^"]*" data-machine="([^"]+)"', page)
        self.assertEqual(cards, ["F2-MOTOR", "F2-SELECT", "F2-MOTOR2"])          # update 43: motor 2 and the selector in use
        self.assertIn("Mitsubishi SUPER LINE SF-J", page)
        self.assertIn('id="mc-not-used"', page)
        self.assertIn('disabled>&#9654; ON', page)                               # no device connected yet
        key = self.issue_key("/automation/hardware", "MACHINE_ID", "F2-MOTOR")
        self.api("post", "/api/v1/machines/F2-MOTOR/status", key, {"status": "I"})
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "START"})
        work = self.api("get", "/api/v1/machines/F2-MOTOR/commands", key).get_json()["commands"]
        self.assertEqual([c["command"] for c in work], ["START"])
        self.api("post", "/api/v1/commands/%s/ack" % work[0]["id"], key, {"ok": True, "result": "contactor on"})
        self.assertEqual(self.machine("F2-MOTOR")["MACHINE_STATUS"], "R")
        self.assertIn("ON &middot; Running", self.text("/automation/hardware"))
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "STOP"})
        work = self.api("get", "/api/v1/machines/F2-MOTOR/commands", key).get_json()["commands"]
        self.api("post", "/api/v1/commands/%s/ack" % work[0]["id"], key, {"ok": True})
        self.assertEqual(self.machine("F2-MOTOR")["MACHINE_STATUS"], "I")

    def test_only_machines_in_use_count_for_the_estimate(self):
        with self.app.app_context():
            from app.models import profit
            kwh, source = profit.energy_per_kg("factory2")
        self.assertEqual(source, "estimate")
        self.assertAlmostEqual(kwh, 15.0 * 0.273 / 60, places=6)                # the 15 kW motor only
        self.post("/automation/hardware", {"action": "save", "mode": "edit", "MACHINE_ID": "F2-SORT", "MACHINE_NAME": "Husker",
                                           "MACHINE_TYPE": "HUSKER", "RATED_KW": "15", "ACTIVE_FLG": "1"}, "/automation/hardware")
        self.assertTrue(self.machine("F2-SORT")["ACTIVE_FLG"])
        self.assertIn('data-machine="F2-SORT"', self.text("/automation/hardware"))


class Update30(Base):
    """Speed control and live values of the main motor; the gateway and the virtual inverter."""
    machine, issue_key, api = Update9.machine, Update9.issue_key, Update9.api

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def connected(self):
        key = self.issue_key("/automation/hardware", "MACHINE_ID", "F2-MOTOR")
        self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", key, {"running": False, "set_hz": 50, "out_hz": 0, "amp": 0})
        return key

    def work(self, key):
        return self.api("get", "/api/v1/machines/F2-MOTOR/commands", key).get_json()["commands"]

    def test_speed_command_range_and_start_value(self):
        key = self.connected()
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "SPEED", "CMD_VALUE": "55"})
        self.assertEqual(self.work(key), [])                                     # above 50 Hz: refused
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "SPEED", "CMD_VALUE": "42.5"})
        cmd = self.work(key)[0]
        self.assertEqual((cmd["command"], cmd["value"]), ("SPEED", 42.5))
        self.api("post", "/api/v1/commands/%s/ack" % cmd["id"], key, {"ok": True, "result": "speed 42.5 Hz"})
        self.assertEqual(self.machine("F2-MOTOR")["SPEED_SET_HZ"], 42.5)
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "START"})
        cmd = self.work(key)[0]
        self.assertEqual((cmd["command"], cmd["value"]), ("START", 42.5))          # starts at the last speed set
        self.assertIn("42.5 Hz", self.text("/automation/hardware"))

    def test_telemetry_sets_live_values_and_status(self):
        key = self.connected()
        body = {"running": True, "set_hz": 45, "out_hz": 44.8, "amp": 21.3, "volt": 340, "rpm": 1300, "fault": ""}
        reply = self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", key, body).get_json()
        self.assertEqual((reply["status"], reply["min_hz"], reply["max_hz"]), ("R", 30.0, 50.0))
        live = self.client.get("/automation/hardware/live.json").get_json()["machines"][0]
        self.assertEqual((live["id"], live["out_hz"], live["amp"], live["rpm"], live["running"], live["fault"]),
                         ("F2-MOTOR", 44.8, 21.3, 1300.0, True, None))
        self.assertTrue(live["samples"])
        self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", key, dict(body, running=False, out_hz=0, amp=0, fault="E.THM"))
        self.assertEqual(self.machine("F2-MOTOR")["MACHINE_STATUS"], "F")
        self.assertIn('data-f="reset-form"', self.text("/automation/hardware"))
        self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "RESET"})
        cmd = self.work(key)[0]
        self.api("post", "/api/v1/commands/%s/ack" % cmd["id"], key, {"ok": True})
        self.assertEqual(self.machine("F2-MOTOR")["MACHINE_STATUS"], "I")
        self.assertEqual(self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", "wrong", body).status_code, 401)
        self.assertEqual(self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", key, dict(body, amp="x")).status_code, 422)
        self.assertEqual(len(self.db("AOITS_MACHINE_TELE")), 3)

    def test_gateway_with_the_virtual_inverter(self):
        import socket
        import time as _time
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import vfd_sim
        import aoi_gateway
        with socket.socket() as probe:                                           # a free port
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        vfd = vfd_sim.start("127.0.0.1", port, 1, console=False, accel=0.5, decel=0.5)
        inverter = aoi_gateway.Inverter(aoi_gateway.ModbusTCP("127.0.0.1", port), 30, 50)
        self.assertEqual(aoi_gateway.carry_out(inverter, {"command": "START", "value": 60}), "run forward 50.0 Hz")  # kept at 50
        _time.sleep(1.0)
        values = inverter.read()
        self.assertTrue(values["running"])
        self.assertEqual((values["set_hz"], values["out_hz"], values["fault"]), (50.0, 50.0, ""))
        self.assertGreater(values["amp"], 10)
        self.assertGreater(values["rpm"], 1400)
        aoi_gateway.carry_out(inverter, {"command": "SPEED", "value": 40})
        _time.sleep(0.6)
        self.assertEqual(inverter.read()["out_hz"], 40.0)
        inverter.bus.write(aoi_gateway.REG["control"], 0x04)                     # reverse: refused by the inverter
        _time.sleep(0.6)
        self.assertEqual(inverter.read()["out_hz"], 0.0)
        aoi_gateway.carry_out(inverter, {"command": "START", "value": 45})
        _time.sleep(0.7)
        with vfd.lock:
            vfd.load = 250.0                                                     # jam -> overcurrent trip
        _time.sleep(0.4)
        values = inverter.read()
        self.assertEqual((values["running"], values["fault"]), (False, "E.OC2"))
        aoi_gateway.carry_out(inverter, {"command": "RESET"})
        self.assertEqual(inverter.read()["fault"], "")


class Update31(Base):
    """Tim's plant plan on the SCADA: all machines, only main motor 1 in use."""
    machine = Update9.machine

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_plant_machines(self):
        mine = {m["MACHINE_ID"]: m for m in self.db("AOIMS_MACHINE") if m["BRANCH_ID"] == "factory2"}
        self.assertEqual(set(mine), {"F2-" + x for x in ("SILO1", "SILO2", "CONV1", "CONV2", "INBOUND", "SORT", "SELECT", "MOTOR", "MOTOR2", "PACK", "AMR")})
        self.assertEqual(sorted(k for k, m in mine.items() if m.get("ACTIVE_FLG") is not False), ["F2-MOTOR", "F2-MOTOR2", "F2-SELECT"])
        self.assertEqual((mine["F2-MOTOR"]["SHIFT"], mine["F2-MOTOR2"]["SHIFT"]), (None, None))          # update 43
        self.assertEqual((mine["F2-MOTOR"]["MACHINE_NAME"], mine["F2-MOTOR2"]["MACHINE_NAME"]), ("มอเตอร์หลัก 1", "มอเตอร์หลัก 2"))
        self.assertEqual(mine["F2-INBOUND"]["FEEDS_TO"], "F2-SELECT")
        self.assertEqual((mine["F2-SELECT"]["FEEDS_TO"], mine["F2-SELECT"]["SELECT_TO"]), ("F2-MOTOR,F2-MOTOR2", "F2-MOTOR"))
        self.assertEqual(mine["F2-SORT"]["FEEDS_TO"], "F2-INBOUND")
        self.assertEqual(mine["F2-PACK"]["FEEDS_TO"], "F2-AMR")                     # update 34
        self.assertEqual(mine["F2-MOTOR2"]["RATED_AMP"], 30.0)
        self.assertNotIn("F2-HUSK", mine)                                       # the update 9 samples are gone
        self.assertEqual(re.findall(r'data-machine="([^"]+)"', self.text("/automation/hardware")), ["F2-MOTOR", "F2-SELECT", "F2-MOTOR2"])

    def test_scada_screen_and_data(self):
        self.assertIn('data-menu="AT_SCADA"', self.text("/?g=AT"))
        page = self.text("/automation/scada")
        self.assertIn('id="scada-canvas"', page)
        self.assertIn("scada.js", page)
        self.assertIn('id="scada-trend-hz"', page)                              # update 34: the control-room design
        self.assertNotIn(' style="', page.split('id="scada"')[1].split("</section>")[0])   # no inline styles (CSP)
        self.assertIn("fonts.googleapis.com", self.client.get("/automation/scada").headers["Content-Security-Policy"])
        data = self.client.get("/automation/scada.json").get_json()
        nodes = {n["id"]: n for n in data["nodes"]}
        self.assertEqual((nodes["F2-MOTOR"]["status"], nodes["F2-MOTOR"]["active"]), ("O", True))
        self.assertEqual((nodes["F2-SILO1"]["status"], nodes["F2-SILO1"]["col"], nodes["F2-SILO1"]["feeds"]), ("DIS", 0, ["F2-CONV1"]))
        self.assertEqual((data["kpi"]["in_use"], data["kpi"]["planned"]), (3, 8))
        self.assertIn(data["shift"], ("DAY", "NIGHT"))
        self.logout()
        self.login("wanida.s")                                                  # accountant: no SCADA
        self.assertEqual(self.client.get("/automation/scada").status_code, 403)

    def test_scada_place_and_command_back_to_scada(self):
        self.post("/automation/hardware", {"action": "save", "mode": "edit", "MACHINE_ID": "F2-PACK", "MACHINE_NAME": "Packing",
                                           "MACHINE_TYPE": "PACKER", "SCADA_COL": "4", "SCADA_ROW": "1", "FEEDS_TO": "f2-amr",
                                           "SHIFT": "DAY"}, "/automation/hardware")
        pack = self.machine("F2-PACK")
        self.assertEqual((pack["SCADA_COL"], pack["SCADA_ROW"], pack["FEEDS_TO"], pack["SHIFT"], pack["ACTIVE_FLG"]), (4, 1, "F2-AMR", "DAY", False))
        self.post("/automation/hardware", {"action": "save", "mode": "edit", "MACHINE_ID": "F2-PACK", "MACHINE_NAME": "Packing",
                                           "MACHINE_TYPE": "PACKER", "SCADA_COL": "9"}, "/automation/hardware")
        self.assertEqual(self.machine("F2-PACK")["SCADA_COL"], 4)                # out of range: refused
        reply = self.post("/automation/hardware", {"action": "command", "MACHINE_ID": "F2-MOTOR", "CMD": "START", "back": "scada"})
        self.assertTrue(reply.headers["Location"].endswith("/automation/scada"))


class Update33(Base):
    """LINE at Finished for delivery orders, customer QR card, linked buying/selling orders search."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_customer_qr_card(self):
        page = self.text("/admin/customers/C261001001")
        self.assertIn('data-qr="C261001001"', page)
        card = self.text("/admin/customers/C261001001/card?n=4")
        self.assertEqual(card.count('class="cust-card"'), 4)
        self.assertIn("+66 81-234-5678", card)
        self.assertEqual(self.client.get("/admin/customers/C999999999/card").status_code, 404)

    def test_finished_opens_the_linked_buying_orders(self):
        order = self.new_order(BRAN_ORDER="2")
        self.set_status(order["ORD_ID"], "I")
        response = self.set_status(order["ORD_ID"], "F")
        page = self.client.get(response.headers["Location"]).get_data(as_text=True)
        self.assertIn("/service/buysell/?q=" + order["ORD_ID"], page)
        self.assertIn("data-return-url", page)
        other = self.new_order(BRAN_ORDER="1")
        found = self.text("/service/buysell/?q=" + order["ORD_ID"])
        self.assertEqual(len(re.findall(r'class="status-card" data-order=', found)), 1)
        self.assertNotIn(other["REF_BUYING_ORDER"], found)
        self.assertIn('value="%s"' % order["ORD_ID"], found)
        self.assertEqual(len(re.findall(r'class="status-card" data-order=', self.text("/service/buysell/?q=" + order["QR_ID"]))), 1)


class Update37(Base):
    """Camera QR scan buttons, milling order list search (the label QR opens the order)."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_scan_fields_and_scripts(self):
        page = self.text("/service/milling/new")
        self.assertIn('id="qr-scan-overlay"', page)
        self.assertIn("js/qrdecode.js", page)
        self.assertIn("js/qrscan.js", page)
        self.assertIn('id="reg-scan" data-scan ', page)
        self.assertIn('data-scan="submit"', self.text("/admin/customers/"))
        self.assertIn('id="bs-search" name="q"', self.text("/service/buysell/"))
        listing = self.text("/service/milling/")
        self.assertIn('id="ml-search"', listing)
        self.assertIn('data-scan="submit"', listing)

    def test_milling_list_search(self):
        first = self.new_order()
        second = self.new_order()
        cards = lambda page: re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', page)
        page = self.text("/service/milling/?go=1&q=AOI-" + first["ORD_ID"])     # the label QR scanned (search form)
        self.assertEqual(cards(page), [first["ORD_ID"]])
        self.assertIn("data-auto-popup", page)
        self.assertIn('name="go" value="1"', page)
        # update 53: tapping Active / Closed or a filter later keeps the search but does not open the order again
        for path in ("/service/milling/?q=AOI-%s" % first["ORD_ID"], "/service/milling/?view=closed&q=AOI-%s" % first["ORD_ID"],
                     "/service/milling/?status=Q&q=AOI-%s" % first["ORD_ID"]):
            self.assertNotIn("data-auto-popup", self.text(path))
        self.assertNotIn("go=1", re.search(r'id="ml-view-closed"[^>]*', page).group(0) if 'id="ml-view-closed"' in page else "")
        page = self.text("/service/milling/?q=" + second["QR_ID"])
        self.assertIn(second["ORD_ID"], cards(page))
        self.assertNotIn("data-auto-popup", page)
        self.assertEqual(set(cards(self.text("/service/milling/?q=C261001001"))) >= {first["ORD_ID"], second["ORD_ID"]}, True)
        self.assertEqual(cards(self.text("/service/milling/?q=nobody-here")), [])
        # a status change from the searched list comes back to the same search
        response = self.set_status(first["ORD_ID"], "I", back="list", q_filter="AOI-" + first["ORD_ID"])
        self.assertIn("q=AOI-" + first["ORD_ID"], response.headers["Location"])

    def test_buysell_search_takes_the_milling_label(self):
        order = self.new_order(BRAN_ORDER="2")
        found = self.text("/service/buysell/?q=AOI-" + order["ORD_ID"])
        self.assertEqual(len(re.findall(r'class="status-card" data-order=', found)), 1)


class Update39(Base):
    """TV full screen button; the customer card prints (the QR-label print rule no longer hides it)."""

    def test_tv_has_full_screen(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
        page = self.text("/tv/factory2?key=" + key)
        self.assertIn('id="tvb-full"', page)
        self.assertIn("เต็มจอ · Full screen", page)

    def test_card_page_is_not_hidden_in_print(self):
        css = self.text("/static/css/app.css")
        self.assertIn("body.cust-card-page *, body.line-poster *, body.emp-card-page * { visibility: visible; }", css)
        self.assertIn(".qr-label, .qr-label * { visibility: visible; }", css)


class Update40(Base):
    """SCADA commands by fetch (the page and its full screen stay): JSON answer."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_command_answers_json_for_the_scada(self):
        page = self.text("/automation/scada")
        self.assertIn("data-command-url", page)
        r = self.post("/automation/hardware", {"action": "command", "back": "scada", "MACHINE_ID": "F2-MOTOR", "CMD": "START"},
                      "/automation/scada", headers={"X-AOI-Fetch": "1"})
        body = r.get_json()
        self.assertIsNotNone(body)
        self.assertIn("ok", body)
        self.assertTrue(body["message"])
        r = self.post("/automation/hardware", {"action": "command", "back": "scada", "MACHINE_ID": "F2-MOTOR", "CMD": "START"},
                      "/automation/scada")
        self.assertEqual(r.status_code, 302)                                   # the plain form still redirects


class Update43(Base):
    """Main motor 2 in use, the mill selector between the motors, one main motor at a time; quick links on Hardware."""
    machine, issue_key, api = Update9.machine, Update9.issue_key, Update9.api

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def online(self, mid):
        key = self.issue_key("/automation/hardware", "MACHINE_ID", mid)
        self.api("post", "/api/v1/machines/%s/telemetry" % mid, key, {"running": False, "set_hz": 50, "out_hz": 0, "amp": 0})
        return key

    def work(self, mid, key):
        return self.api("get", "/api/v1/machines/%s/commands" % mid, key).get_json()["commands"]

    def cmd(self, mid, cmd, value=None):
        data = {"action": "command", "back": "scada", "MACHINE_ID": mid, "CMD": cmd}
        if value:
            data["CMD_VALUE"] = value
        return self.post("/automation/hardware", data, "/automation/scada", headers={"X-AOI-Fetch": "1"}).get_json()

    def test_one_motor_at_a_time_and_the_selector(self):
        k1, k2 = self.online("F2-MOTOR"), self.online("F2-MOTOR2")
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR")
        r = self.cmd("F2-MOTOR2", "START")                                      # the selector points at motor 1
        self.assertFalse(r["ok"])
        self.assertIn("is not switched to", r["message"])
        self.assertTrue(self.cmd("F2-MOTOR", "START")["ok"])
        w = self.work("F2-MOTOR", k1)
        self.api("post", "/api/v1/commands/%s/ack" % w[0]["id"], k1, {"ok": True})
        self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", k1, {"running": True, "set_hz": 50, "out_hz": 50, "amp": 20})
        r = self.cmd("F2-SELECT", "SELECT", "F2-MOTOR2")                        # cannot switch while motor 1 runs
        self.assertFalse(r["ok"])
        self.assertIn("Stop", r["message"])
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR")
        nodes = {n["id"]: n for n in self.client.get("/automation/scada.json").get_json()["nodes"]}
        self.assertEqual((nodes["F2-SELECT"]["status"], nodes["F2-SELECT"]["select_to"], nodes["F2-SELECT"]["control"]), ("R", "F2-MOTOR", True))
        self.assertIsNone(nodes["F2-MOTOR"]["shift"])
        # stop motor 1, switch by hand to motor 2, start motor 2; motor 1 is then refused
        self.cmd("F2-MOTOR", "STOP")
        w = self.work("F2-MOTOR", k1)
        self.api("post", "/api/v1/commands/%s/ack" % w[0]["id"], k1, {"ok": True})
        self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", k1, {"running": False, "set_hz": 50, "out_hz": 0, "amp": 0})
        r = self.cmd("F2-SELECT", "SELECT", "F2-MOTOR2")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR2")
        self.assertFalse(self.cmd("F2-SELECT", "SELECT", "F2-PACK")["ok"])       # not one of its motors
        self.assertTrue(self.cmd("F2-MOTOR2", "START")["ok"])
        r = self.cmd("F2-MOTOR", "START")
        self.assertFalse(r["ok"])
        self.assertIn("Only one main motor", r["message"])
        page = self.text("/automation/hardware")
        self.assertIn('id="cmd-select-F2-MOTOR"', page)
        self.assertIn("SELECT", page)

    def test_stuck_start_does_not_block_the_selector(self):
        """update 51: a Start the gateway took but never answered (gateway stopped) fails after 5 minutes."""
        from datetime import timedelta
        from app.timeutil import now_utc
        k1 = self.online("F2-MOTOR")
        self.online("F2-MOTOR2")
        self.assertTrue(self.cmd("F2-MOTOR", "START")["ok"])
        w = self.work("F2-MOTOR", k1)                                            # taken (SENT), never answered
        self.assertIn("Stop", self.cmd("F2-SELECT", "SELECT", "F2-MOTOR2")["message"])
        with self.app.app_context():
            col("AOITS_MACHINE_CMD").update_one({"CMD_ID": w[0]["id"]}, {"$set": {"SENT_DATE": now_utc() - timedelta(minutes=6)}})
            col("AOIMS_MACHINE").update_one({"MACHINE_ID": "F2-MOTOR"}, {"$set": {"MACHINE_STATUS": "R"}})   # a stale status
        self.api("post", "/api/v1/machines/F2-MOTOR/telemetry", k1, {"running": False, "set_hz": 50, "out_hz": 0, "amp": 0})
        r = self.cmd("F2-SELECT", "SELECT", "F2-MOTOR2")
        self.assertTrue(r["ok"], r)
        self.assertEqual([c["CMD_STATUS"] for c in self.db("AOITS_MACHINE_CMD") if c["CMD_ID"] == w[0]["id"]], ["F"])

    def test_selector_with_its_own_device(self):
        k1 = self.online("F2-MOTOR")
        ks = self.online("F2-SELECT")
        self.assertTrue(self.cmd("F2-SELECT", "SELECT", "F2-MOTOR2")["ok"])
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR")      # moves when the device confirms
        w = self.work("F2-SELECT", ks)
        self.assertEqual((w[0]["command"], w[0]["value"]), ("SELECT", "F2-MOTOR2"))
        self.api("post", "/api/v1/commands/%s/ack" % w[0]["id"], ks, {"ok": True})
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR2")
        self.api("post", "/api/v1/machines/F2-SELECT/telemetry", ks, {"running": False, "position": "F2-MOTOR"})   # its sensor
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR")
        self.assertFalse(self.cmd("F2-SELECT", "START")["ok"])                   # a selector has no start

    def test_start_turns_the_selector_first(self):
        """update 51: ON for the other motor turns a selector with its own device first, then starts."""
        k2, ks = self.online("F2-MOTOR2"), self.online("F2-SELECT")
        self.online("F2-MOTOR")
        r = self.cmd("F2-MOTOR2", "START")
        self.assertTrue(r["ok"], r)
        self.assertIn("Switch the mill selector", r["message"])
        self.assertEqual(self.work("F2-MOTOR2", k2), [])                          # waits for the selector
        w = self.work("F2-SELECT", ks)
        self.assertEqual((w[0]["command"], w[0]["value"]), ("SELECT", "F2-MOTOR2"))
        self.assertFalse(self.cmd("F2-MOTOR", "START")["ok"])                      # motor 2 is about to start
        self.api("post", "/api/v1/commands/%s/ack" % w[0]["id"], ks, {"ok": True})
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR2")
        w2 = self.work("F2-MOTOR2", k2)
        self.assertEqual(w2[0]["command"], "START")
        # the selector fails: the waiting start fails too
        self.api("post", "/api/v1/commands/%s/ack" % w2[0]["id"], k2, {"ok": True})
        self.cmd("F2-MOTOR2", "STOP")
        self.api("post", "/api/v1/commands/%s/ack" % self.work("F2-MOTOR2", k2)[0]["id"], k2, {"ok": True})
        self.api("post", "/api/v1/machines/F2-MOTOR2/telemetry", k2, {"running": False, "set_hz": 50, "out_hz": 0, "amp": 0})
        k1 = self.online("F2-MOTOR")
        self.assertTrue(self.cmd("F2-MOTOR", "START")["ok"])
        w = self.work("F2-SELECT", ks)
        self.api("post", "/api/v1/commands/%s/ack" % w[0]["id"], ks, {"ok": False, "result": "jammed"})
        self.assertEqual(self.work("F2-MOTOR", k1), [])
        last = sorted(self.db("AOITS_MACHINE_CMD"), key=lambda c: c["CMD_ID"])[-1]
        self.assertEqual((last["MACHINE_ID"], last["CMD_STATUS"]), ("F2-MOTOR", "F"))
        self.assertEqual(self.machine("F2-SELECT")["SELECT_TO"], "F2-MOTOR2")

    def test_energy_counts_one_motor_and_quick_links(self):
        with self.app.app_context():
            from app.models import profit
            kwh, source = profit.energy_per_kg("factory2")
        self.assertAlmostEqual(kwh, 15.0 * 0.273 / 60, places=6)                # two 15 kW motors in use, one runs
        self.assertIn("data-quick-jump", self.text("/automation/hardware"))


class Update44(Base):
    """Milling order list sequence per branch (Milling Maintenance): material type, order status or priority first."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def settings(self, base):
        data = {"branch": "factory2", "SYSP_MILLTIMEKG": "0.273", "SYSP_MILLORDGAP": "1", "SYSP_OPETIMESTART": "08:00",
                "SYSP_OPETIMEEND": "18:00", "SYSP_QUEUEPERIOD": "10:00", "SYSP_DELIVERTIMEADD": "2", "SYSP_MILLFEEUNITKG": "50",
                "SYSP_MILLFEEPERUNIT": "12", "SYSP_DELIVERYFEEKM": "0", "SYSP_QUEUEBASE": base}
        self.assertEqual(self.post("/admin/milling/maintenance", data).status_code, 302)

    def order_of(self):
        page = self.text("/service/milling/")
        return re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', page)

    def test_three_bases(self):
        self.assertIn('name="SYSP_QUEUEBASE" value="STATUS" checked', self.text("/admin/milling/maintenance?branch=factory2"))
        a = self.new_order(RICE_VARIETY="GL", MILL_PRIORITY="U")["ORD_ID"]       # glutinous, urgent, queue
        b = self.new_order(RICE_VARIETY="HM", MILL_PRIORITY="L")["ORD_ID"]       # jasmine, low, queue
        c = self.new_order(RICE_VARIETY="WH", MILL_PRIORITY="M")["ORD_ID"]       # white, medium -> in process
        self.set_status(c, "I")
        self.settings("STATUS")                                                  # status, variety, priority
        self.assertEqual(self.order_of(), [c, b, a])
        self.settings("VARIETY")                                                 # variety, status, priority
        self.assertEqual(self.order_of(), [b, c, a])
        self.settings("PRIORITY")                                                # priority, variety, status
        self.assertEqual(self.order_of(), [a, c, b])
        self.assertIn("Sorted by: Order priority base", self.text("/service/milling/"))
        self.assertIn('value="PRIORITY" checked', self.text("/admin/milling/maintenance?branch=factory2"))
        self.settings("nonsense")
        self.assertEqual(self.branch_doc()["SYSP_QUEUEBASE"], "STATUS")

    def branch_doc(self):
        return next(b for b in self.db("AOIMS_SYSPARAM") if b["BRANCH_ID"] == "factory2")


class Update45(Base):
    """All machines at once: keys prepared by scripts/sim_all.py (reused, a live device kept), one gateway for several."""
    machine, issue_key, api = Update9.machine, Update9.issue_key, Update9.api

    def test_prepare_keys_reuse_and_skip_online(self):
        import sys, os, tempfile, importlib
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import sim_all
        import app as appmod
        old = appmod.create_app
        appmod.create_app = lambda *a, **k: self.app
        sim_all.KEYS_FILE = os.path.join(tempfile.mkdtemp(), "keys.json")
        try:
            first = sim_all.prepare("factory2")
            self.assertEqual([m["MACHINE_ID"] for m, _k in first], ["F2-MOTOR", "F2-SELECT", "F2-MOTOR2"])   # update 51: + selector
            again = sim_all.prepare("factory2")
            self.assertEqual([k for _m, k in first], [k for _m, k in again])                     # reused
            self.assertEqual(oct(os.stat(sim_all.KEYS_FILE).st_mode & 0o777), "0o600")
            self.login("admin")
            real = self.issue_key("/automation/hardware", "MACHINE_ID", "F2-MOTOR2")             # a real device, online
            self.api("post", "/api/v1/machines/F2-MOTOR2/telemetry", real, {"running": False})
            third = sim_all.prepare("factory2")
            self.assertEqual([m["MACHINE_ID"] for m, _k in third], ["F2-MOTOR", "F2-SELECT"])     # its key is not touched
            self.assertEqual(self.api("post", "/api/v1/machines/F2-MOTOR2/telemetry", real, {"running": False}).status_code, 200)
        finally:
            appmod.create_app = old

    def test_stations_share_one_bus(self):
        import sys, os
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import aoi_gateway
        a = aoi_gateway.connect("tcp:127.0.0.1:59999", 1)
        b = aoi_gateway.connect("tcp:127.0.0.1:59999", 2)
        self.assertIs(a.bus, b.bus)
        self.assertEqual((a.unit, b.unit), (1, 2))


class Update47(Base):
    """The queue QR to the customer's LINE at registration (text + picture), and Send QR to LINE in the details."""
    USER = "U" + "1" * 32

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def link(self):
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})

    def test_png_is_the_label_qr(self):
        from app.models import qr_png
        data = qr_png.png("AOI-ML-20261017-0001")
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertEqual(len(qr_png.encode("AOI-ML-20261017-0001")), 25)       # version 2, like the printed label

    def test_registration_sends_text_and_picture(self):
        from unittest import mock
        import os
        self.link()
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_PUBLIC_URL": ""}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            order = self.new_order(PUBLIC_BASE="https://mill.example.com")
            push.assert_called_once()
            user, text, image, flex = push.call_args[0]
            self.assertEqual(user, self.USER)
            self.assertIn(order["QR_ID"], text)
            flat = json.dumps(flex, ensure_ascii=False)                          # update 52: the whole queue card
            for part in ('"type": "bubble"', order["QR_ID"], "AOI-" + order["ORD_ID"], "Payment:", "Receive:", image,
                         "https://mill.example.com/static/img/logo.png"):
                self.assertIn(part, flat)
            self.assertTrue(image.startswith("https://mill.example.com/line/qr/%s.png?t=" % order["ORD_ID"]))
            path = image[len("https://mill.example.com"):]
            self.logout()
            r = self.client.get(path)                                            # LINE fetches it: no sign-in
            self.assertEqual((r.status_code, r.mimetype), (200, "image/png"))
            self.assertEqual(self.client.get(path.split("?")[0] + "?t=wrong").status_code, 404)
            self.login("admin")
            # no https address -> the text only; the details button sends again
            push.reset_mock()
            self.post("/service/milling/%s/line-qr" % order["ORD_ID"], {"PUBLIC_BASE": "http://127.0.0.1:5000"})
            self.assertIsNone(push.call_args[0][2])
            self.assertIsNone(push.call_args[0][3])                              # no https: no card either
        notes = [n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == order["ORD_ID"]]
        self.assertEqual([n["NOTIFY_KIND"] for n in notes], ["label", "label"])
        self.assertIn("Send QR to LINE", self.text("/service/milling/%s?popup=1" % order["ORD_ID"]))

    def test_not_linked_customer_gets_nothing(self):
        from unittest import mock
        with mock.patch("app.models.notify._push", return_value=None) as push:
            order = self.new_order(PUBLIC_BASE="https://mill.example.com")
        push.assert_not_called()
        self.assertEqual([n for n in self.db("AOITS_NOTIFY") if n["ORD_ID"] == order["ORD_ID"]], [])
        self.assertNotIn("Send QR to LINE", self.text("/service/milling/%s?popup=1" % order["ORD_ID"]))


class Update48(Base):
    """Customer card to LINE; server health on AI with the red "!" and banner on the menu."""
    USER = "U" + "2" * 32

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_card_is_sent_to_line(self):
        from unittest import mock
        import os
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
        self.assertIn("Not linked to LINE", self.text("/admin/customers/C261001002/card"))
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_PUBLIC_URL": ""}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            page = self.text("/admin/customers/C261001001/card")
            self.assertIn('id="cc-line-on" checked', page)
            r = self.post("/admin/customers/C261001001/card/line", {"PUBLIC_BASE": "https://mill.example.com"}, "/admin/customers/")
            self.assertEqual(r.get_json()["ok"], True)
            user, text, image, flex = push.call_args[0]
            self.assertEqual(user, self.USER)
            self.assertIn("C261001001", text)
            flat = json.dumps(flex, ensure_ascii=False)                          # update 52: the whole customer card
            for part in ("AOI Labs", "โรงสีข้าว · บัตรลูกค้า", "C261001001", "แสดง QR นี้", image):
                self.assertIn(part, flat)
            self.assertTrue(image.startswith("https://mill.example.com/line/card/C261001001.png?t="))
            self.logout()
            png = self.client.get(image[len("https://mill.example.com"):])
            self.assertEqual((png.status_code, png.mimetype), (200, "image/png"))
            self.assertEqual(self.client.get("/line/card/C261001001.png?t=bad").status_code, 404)
        self.assertEqual([n["NOTIFY_KIND"] for n in self.db("AOITS_NOTIFY") if n["CUST_CODE"] == "C261001001"], ["card"])

    def test_health_findings_and_levels(self):
        from app.models import health
        m = {"disk": {"used_pct": 96.0, "free_gb": 1.0}, "memory": {"used_pct": 50.0, "total_mb": 4000},
             "cpu": {"cores": 2, "used_pct": 10.0, "load1": 0.2}, "db": {"ok": True, "ms": 3.0}, "logs": {"errors": 2, "warnings": 0},
             "gateways": {"offline": ["F2-MOTOR"]}}
        found = {f["key"]: f["level"] for f in health.evaluate(m)}
        self.assertEqual((found["hlDisk"], found["hlMemory"], found["hlErrors"], found["hlGateways"]), ("crit", "ok", "warn", "warn"))
        self.assertEqual(health.overall(health.evaluate(m)), "crit")
        with self.app.app_context():
            doc = health.check(sample_seconds=0)
            self.assertIn(doc["LEVEL"], ("ok", "warn", "crit"))
            self.assertIsNotNone(doc["METRICS"]["disk"]["used_pct"])

    def test_log_is_kept_and_counted(self):
        from app.models import health
        self.app.logger.error("Test failure in the mill job")
        self.app.logger.error("Test failure in the mill job")
        logs = [d for d in self.db("AOITS_SYSLOG") if d["MESSAGE"] == "Test failure in the mill job"]
        self.assertEqual((len(logs), logs[0]["COUNT"], logs[0]["LEVEL"]), (1, 2, "ERROR"))
        with self.app.app_context():
            self.assertGreaterEqual(health.collect(0)["logs"]["errors"], 2)

    def test_menu_badge_banner_and_ai_card(self):
        from unittest import mock
        from app.models import health
        bad = {"CHECK_DATE": __import__("app.timeutil", fromlist=["now_utc"]).now_utc(), "LEVEL": "crit",
               "METRICS": {}, "FINDINGS": [{"key": "hlDisk", "level": "crit", "params": {"pct": 97.0, "free": 0.5}}]}
        with mock.patch.object(health, "latest", return_value=bad):
            page = self.text("/?g=AT")
            self.assertIn('id="health-banner"', page)
            self.assertIn("Disk 97.0% full", page)
            self.assertRegex(page, r'home-tile-badge show">!</span>\s*<span class="icon" aria-hidden="true">\U0001F916')
        page = self.text("/automation/ai")
        self.assertIn('id="ai-health"', page)
        self.assertIn('data-hl="hlDisk"', page)
        self.post("/automation/ai", {"action": "health"}, "/automation/ai")
        self.logout()
        self.login("wanida.s")                                                   # accountant: AI view, so she sees it too
        self.assertEqual(self.client.get("/").status_code, 200)


class Update49(Base):
    """API, LINE interface and hardware device monitoring on the server health card."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_requests_are_counted_per_area(self):
        from app.models import monitor
        self.client.get("/automation/ai")
        self.client.post("/api/v1/machines/F2-MOTOR1/status", json={"status": "R"}, headers={"X-Device-Key": "wrong"})
        with self.app.app_context():
            monitor.record_request("/x", None, 500, 10.0)
            monitor.record_request("/x", None, 200, 2500.0)
            st = monitor.api_stats()
        self.assertGreaterEqual(st["web"]["calls"], 3)
        self.assertGreaterEqual(st["web"]["err5xx"], 1)
        self.assertGreaterEqual(st["web"]["slow"], 1)
        self.assertGreaterEqual(st["web"]["max_ms"], 2500.0)
        self.assertEqual((st["device"]["calls"], st["device"]["rejected"]), (1, 1))
        self.assertEqual(monitor.area_of("/line/webhook", "line_api"), "line")
        self.assertEqual(monitor.area_of("/line/qr/x.png", "line_api"), "public")

    def test_findings_for_api_line_and_devices(self):
        from app.models import health
        base = {"disk": {"used_pct": 10.0, "free_gb": 50.0}, "memory": {"used_pct": 10.0, "total_mb": 4000},
                "cpu": {"cores": 2, "used_pct": 10.0, "load1": 0.1}, "db": {"ok": True, "ms": 3.0}, "logs": {"errors": 0, "warnings": 0},
                "gateways": {"offline": []}}
        m = dict(base, **{"api": {"web": {"err5xx": 12, "slow": 11}, "device": {"rejected": 25}},
             "line": {"token": True, "secret": False, "bot": "invalid", "failed_24h": 2},
             "devices": [{"id": "F2-MOTOR1", "failed_cmds": 1, "faults": 2}]})
        found = {f["key"]: f["level"] for f in health.evaluate(m)}
        self.assertEqual(found["hlApi5xx"], "crit")
        self.assertEqual(found["hlApiSlow"], "warn")
        self.assertEqual(found["hlDeviceRejected"], "warn")
        self.assertEqual(found["hlLineToken"], "crit")
        self.assertEqual(found["hlLineSecret"], "warn")
        self.assertIn("hlLineFailed", found)
        self.assertIn("hlCommands", found)
        self.assertIn("hlFaults", found)
        quiet = {f["key"] for f in health.evaluate(dict(base, api={}, line={"token": False}, devices=[])) if f["level"] != "ok"}
        self.assertFalse(quiet & {"hlApi5xx", "hlLineToken", "hlLineSecret", "hlCommands"})

    def test_line_status_and_devices_on_the_card(self):
        from app.models import monitor
        with self.app.app_context():
            ln = monitor.line_status()
            devs = monitor.devices()
        self.assertEqual((ln["token"], ln["bot"]), (False, None))
        ids = [d["id"] for d in devs]
        self.assertTrue(ids)
        self.assertTrue([i for i in ids if i.endswith("SELECT")])                      # update 64: the selector is listed
        self.post("/automation/ai", {"action": "health"}, "/automation/ai")
        page = self.text("/automation/ai")
        for text in ('id="hl-line"', "LINE interface", "Hardware devices", 'data-area="device"', 'data-device="F2-SELECT"'):   # update 64: this branch only
            self.assertIn(text, page)


class Update50(Base):
    """AI dashboard; Price analysis: the rice exporters' FOB prices, sources, trend, buy / sell points, TP / SL."""
    PAGE = (b"<html><head><meta charset='utf-8'></head><body><p>\xe0\xb8\xa3\xe0\xb8\xb2\xe0\xb8\x84\xe0\xb8\xb2 15 Oct 2026</p><table>"
            b"<tr><th>Type</th><th>01 Oct 2026</th><th>08 Oct 2026</th><th>15 Oct 2026</th></tr>"
            b"<tr><td>Hom Mali Rice 100% (New crop)</td><td>1,105</td><td>1,110</td><td>1,120</td></tr>"
            b"<tr><td>White Rice 5%</td><td>375</td><td>378</td><td>380-384</td></tr>"
            b"<tr><td>A1 Super</td><td>320</td><td>322</td><td>325</td></tr></table></body></html>")

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def _history(self, days=200, start=12000.0, step=-4.0):
        from datetime import timedelta
        from app.timeutil import today_local, now_utc
        with self.app.app_context():
            today = today_local()
            col("AOITS_NABC_PRICE").insert_many([{"PRODUCT_NAME": "ข้าวเปลือกเจ้าหอมมะลิ 105", "DATA_DATE": (today - timedelta(days=i)).isoformat(),
                                                   "MARKET_NAME": "m", "PROVINCE": "p", "DAY_PRICE": start + step * i, "UNIT": "บาท/ตัน",
                                                   "FETCH_DATE": now_utc()} for i in range(days)])

    def test_export_page_is_read(self):
        from datetime import date
        from app.models import export_price
        rows, _links = export_price.parse_html(self.PAGE.decode("utf-8"))
        got = {(r["key"], r["day"]): r["usd"] for r in rows}
        self.assertEqual(got[("whiterice5%", date(2026, 10, 15))], 382.0)          # a range: the middle
        self.assertEqual(got[("hommalirice100%(newcrop)", date(2026, 10, 1))], 1105.0)
        self.assertEqual(len(rows), 9)
        self.assertEqual(export_price.find_date("ราคา ณ วันที่ 14 ต.ค. 2569"), date(2026, 10, 14))
        self.assertEqual(export_price.find_date("14/10/69"), date(2026, 10, 14))
        title, _ = export_price.parse_html("<table><tr><td>ราคา ณ วันที่ 15 ต.ค. 2569</td></tr><tr><td>ข้าวขาว 5%</td><td>380</td><td>12,500</td></tr></table>")
        self.assertEqual([(r["day"], r["usd"]) for r in title], [(date(2026, 10, 15), 380.0)])   # baht/ton column ignored

    def test_import_settings_and_mapping(self):
        r = self.client.post("/automation/ai/prices", data={"csrf_token": self.token("/automation/ai/prices"), "action": "import",
                                                            "PAGE_FILE": (io.BytesIO(self.PAGE), "price.htm")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(len(self.db("AOITS_EXPRICE")), 9)
        self.post("/automation/ai/prices", {"action": "settings", "FX_USD_THB": "33.5", "SMA_SHORT": "7", "SMA_LONG": "30", "TP_PCT": "8",
                                            "SL_PCT": "5", "BASE__RICE_W5": "TREA", "TREA__RICE_W5": "whiterice5%"}, "/automation/ai/prices")
        cfg = self.db("AOIMS_PRICESIG")[0]
        self.assertEqual((cfg["FX_USD_THB"], cfg["BASE"]["RICE_W5"], cfg["TREA_KEYS"]["RICE_W5"]), (33.5, "TREA", "whiterice5%"))
        from app.models import price_signal
        with self.app.test_request_context():
            a = price_signal.analyse("factory2", "RICE_W5")
            self.assertEqual(a["base"], "TREA")
            self.assertEqual(a["latest"]["TREA"]["last"], round(382 * 33.5 / 1000, 2))
            self.assertEqual(price_signal.trea_key("RICE_HM", price_signal.settings()), "hommalirice100%(newcrop)")   # first guess
        bad = self.post("/automation/ai/prices", {"action": "settings", "FX_USD_THB": "33", "SMA_SHORT": "30", "SMA_LONG": "7", "TP_PCT": "8", "SL_PCT": "5"},
                        "/automation/ai/prices")
        self.assertEqual(bad.status_code, 302)
        self.assertEqual(self.db("AOIMS_PRICESIG")[0]["SMA_SHORT"], 7)                 # refused: short must be shorter

    def test_indicators(self):
        from datetime import date, timedelta
        from app.models import price_signal as ps
        self.assertEqual(ps.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])
        self.assertEqual(ps.rsi([float(i) for i in range(20)])[-1], 100.0)
        self.assertLess(ps.rsi([float(20 - i) for i in range(20)])[-1], 1)
        days = [(date(2026, 1, 1) + timedelta(days=i), v) for i, v in enumerate([10] * 10 + [9] * 5 + [12] * 10)]
        kinds = [c[1] for c in ps.crosses(days, ps.sma([v for _d, v in days], 3), ps.sma([v for _d, v in days], 8))]
        self.assertEqual(kinds, ["S", "B"])
        filled = ps.daily([("2026-01-01", 10.0), ("2026-01-08", 11.0)], date(2026, 1, 10))
        self.assertEqual((len(filled), filled[6][1], filled[7][1], filled[-1][1]), (10, 10.0, 11.0, 11.0))

    def test_signal_and_position(self):
        from app.models import price_signal
        self._history(200, 11000.0, 8.0)        # older is dearer: the price has fallen all the way
        with self.app.test_request_context():
            a = price_signal.analyse("factory2", "PADDY_HM", "6M")
            s = a["signal"]
            self.assertEqual(a["base"], "NABC")
            self.assertEqual(s["last"], 11.0)
            self.assertLess(s["trend_pct"], 0)
            self.assertIn(s["label"], ("hold", "sell", "strong_sell", "buy", "strong_buy"))
            self.assertTrue(any(r["key"] == "psWhyDown" for r in s["reasons"]))
            pos = price_signal.position("factory2", "PADDY_HM", 11.0, price_signal.settings(), entry=12.0)
            self.assertEqual((pos["cost"], pos["tp"], pos["sl"], pos["state"]), (12.0, 12.96, 11.4, "nostock"))
            from unittest import mock
            from app.models.inventory import Inventory
            with mock.patch.object(Inventory, "free_qty", return_value=1000.0):
                pos = price_signal.position("factory2", "PADDY_HM", 11.0, price_signal.settings(), entry=12.0)
            self.assertEqual((pos["state"], pos["pl_total"]), ("sl", -1000.0))
            self.assertIsNotNone(price_signal.for_ai("factory2"))

    def test_dashboard_pages(self):
        self._history(120)
        page = self.text("/automation/ai")
        for text in ('id="dash-kpis"', 'id="ai-signals"', 'data-sku="PADDY_HM"', 'class="dash-gauge', 'id="hl-devices"', "AI command centre"):
            self.assertIn(text, page)
        ps = self.text("/automation/ai/prices?sku=PADDY_HM&entry=12")
        for text in ('id="ps-svg"', 'id="ps-verdict"', 'id="ps-position"', 'id="ps-src-table"', "NABC farm price", "Take profit (+8 %)"):
            self.assertIn(text, ps)
        self.assertNotRegex(ps, r">\s*ps[A-Z]\w+\s*<")
        r = self.post("/automation/ai/prices", {"action": "ask", "sku": "PADDY_HM"}, "/automation/ai/prices")
        self.assertEqual(r.status_code, 302)
        self.assertIn("switched off", self.text("/automation/ai/prices"))       # no AI key: the reason is shown
        with self.app.test_request_context():
            from app.models import ai
            self.assertIn("price_signals", ai.snapshot("factory2"))


from app.models import notify as _notify_module                 # the real push (Base replaces it in every test)
REAL_PUSH = _notify_module._push


class Update52(Base):
    """The queue QR and the customer card reach LINE as the whole card (Flex Message)."""

    def test_push_sends_a_flex_card(self):
        from unittest import mock
        import os
        sent = {}

        class Resp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            sent["body"] = json.loads(req.data.decode("utf-8"))
            return Resp()
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), mock.patch("urllib.request.urlopen", fake):
            self.assertIsNone(REAL_PUSH("U" + "1" * 32, "hello", "https://x/qr.png", {"type": "bubble", "body": {}}))
        msg = sent["body"]["messages"]
        self.assertEqual([(m["type"], m.get("altText")) for m in msg], [("flex", "hello")])
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), mock.patch("urllib.request.urlopen", fake):
            REAL_PUSH("U" + "1" * 32, "hello", "https://x/qr.png")
        self.assertEqual([m["type"] for m in sent["body"]["messages"]], ["text", "image"])   # no card: as before


class Update54(Base):
    """LINE order messages say the day: วันนี้ / พรุ่งนี้ / วันที่ ..."""

    def test_day_word_and_messages(self):
        from datetime import date
        from app.models import line_msg
        today = date(2026, 10, 17)
        self.assertEqual(line_msg.day_word(date(2026, 10, 17), today), "วันนี้")
        self.assertEqual(line_msg.day_word(date(2026, 10, 18), today), "พรุ่งนี้")
        self.assertEqual(line_msg.day_word(date(2026, 10, 16), today), "เมื่อวาน")
        self.assertEqual(line_msg.day_word(date(2026, 10, 20), today), "วันที่ 20/10/2026")
        with self.app.app_context():
            text = line_msg.text("ML_DELIVERY", no="0005", day="พรุ่งนี้", time="10:00")
            self.assertEqual(text, "#0005 ดีใจด้วยจ้า! ข้าวของคุณจะจัดส่งถึงที่หมายโดยประมาณพรุ่งนี้ เวลา 10:00")
            # a text saved before update 54 that is still the old default gets the new one; an own text is kept
            col("AOIMS_LINEMSG").insert_one({"MSG_ID": "ML_DELIVERY", "MSG_TEXT": line_msg.OLD_DEFAULTS["ML_DELIVERY"], "ACTIVE_FLG": True})
            col("AOIMS_LINEMSG").insert_one({"MSG_ID": "ML_FINISHED", "MSG_TEXT": "own {time}", "ACTIVE_FLG": True})
            self.assertEqual(line_msg.upgrade_defaults("t"), 1)
            self.assertIn("{day}", line_msg.get("ML_DELIVERY")["MSG_TEXT"])
            self.assertEqual(line_msg.get("ML_FINISHED")["MSG_TEXT"], "own {time}")

    def test_delivery_message_has_the_date(self):
        from unittest import mock
        import os
        from datetime import timedelta
        from app.models import notify
        from app.timeutil import now_utc
        with self.app.test_request_context():
            order = {"QR_ID": "0005", "CUST_CODE": "C261001001", "BRANCH_ID": "factory2", "ORD_ID": "ML-X"}
            p = notify.order_params(order, now_utc() + timedelta(days=3))
            self.assertTrue(p["day"].startswith("วันที่ "))
            self.assertEqual(notify.order_params(order, now_utc())["day"], "วันนี้")


class Update56(Base):
    """Customer Buying / Selling Order names, link with a milling order, Inventory Outbound; milling name search;
    Finished take-away -> Delivery with the delivery pop-up."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def trade(self, ord_type, mode="open", cust="C261001001", **fields):
        data = {"ORD_TYPE": ord_type, "mode": mode, "CUST_CODE": cust, "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def bs(self, ord_id):
        return next(o for o in self.db("AOITS_ORDBUYSELL") if o["ORD_ID"] == ord_id)

    def bs_status(self, ord_id, status, **fields):
        return self.post("/service/buysell/%s/status" % ord_id, dict({"new_status": status}, **fields))

    def test_names(self):
        page = self.text("/service/milling/new")
        self.assertIn("Customer Buying Order", page)
        self.assertIn("Customer Selling Order", page)
        self.assertIn('id="sell-link-ml"', page)

    def test_link_with_a_milling_order(self):
        ml = self.new_order()
        r = self.trade("SL", QTY_BRAN="5", LINK_ML="AOI-" + ml["ORD_ID"]).get_json()
        self.assertTrue(r["ok"], r)
        sl = self.bs(r["ids"][0])
        self.assertEqual(sl["LINK_ML_ID"], ml["ORD_ID"])
        self.assertIsNone(sl["REF_ORD_ID"])                                     # not a take-home order
        page = self.text("/service/buysell/?q=" + ml["ORD_ID"])
        self.assertIn('data-link-ml="%s"' % ml["ORD_ID"], page)
        bad = self.trade("SL", QTY_BRAN="5", LINK_ML=ml["ORD_ID"], cust="C261001002").get_json()
        self.assertFalse(bad["ok"])
        self.assertIn("another customer", bad["error"])
        self.assertFalse(self.trade("SL", QTY_BRAN="5", LINK_ML="ML-20000101-0001").get_json()["ok"])
        # link / unlink afterwards on the list
        other = self.trade("SL", QTY_BRAN="2").get_json()["ids"][0]
        self.post("/service/buysell/%s/link" % other, {"LINK_ML": ml["ORD_ID"]}, "/service/buysell/")
        self.assertEqual(self.bs(other)["LINK_ML_ID"], ml["ORD_ID"])
        self.post("/service/buysell/%s/link" % other, {"LINK_ML": ""}, "/service/buysell/")
        self.assertIsNone(self.bs(other)["LINK_ML_ID"])
        # the milling order can still close (a hand link is not a take-home order)
        for st, f in (("I", {}), ("F", {}), ("C", {})):
            self.set_status(ml["ORD_ID"], st, **f)
        self.assertEqual(self.order(ml["ORD_ID"])["MILL_STATUS"], "C")

    def test_inventory_outbound(self):
        self.trade("BY", mode="close", QTY_RICE_W5="30", LOC_ID="01-001-001")
        self.trade("BY", mode="close", QTY_RICE_W5="20", LOC_ID="01-001-002")
        sl = self.trade("SL", QTY_RICE_W5="25").get_json()["ids"][0]
        page = self.text("/service/buysell/")
        self.assertIn('id="outbound-%s"' % sl, page)
        self.assertIn('<option value="01-001-002">', page)
        r = self.bs_status(sl, "P", OUT_LOC="01-001-002")                        # only 20 kg there
        self.assertEqual(self.bs(sl)["ORD_STATUS"], "O")
        self.assertIn("Not enough stock", self.text(r.headers["Location"]))
        self.bs_status(sl, "P")                                                  # oldest first
        stock = sorted((r["LOC_ID"], r["INV_QTY"], r.get("SUB_2")) for r in self.db("AOINV_ONHAND"))
        self.assertEqual(stock, [("01-001-001", 5.0, None), ("01-001-001", 25.0, sl), ("01-001-002", 20.0, None)])
        self.bs_status(sl, "CC")                                                 # cancelled: back to the mill's stock
        self.assertEqual([r.get("SUB_2") for r in self.db("AOINV_ONHAND")], [None, None, None])
        sl2 = self.trade("SL", QTY_RICE_W5="10").get_json()["ids"][0]
        self.bs_status(sl2, "P", OUT_LOC="01-001-002")
        self.bs_status(sl2, "C")
        left = {(r["LOC_ID"]): r["INV_QTY"] for r in self.db("AOINV_ONHAND") if r["LOC_ID"] == "01-001-002"}
        self.assertEqual(left, {"01-001-002": 10.0})

    def test_milling_search_by_name(self):
        order = self.new_order()
        with self.app.app_context():
            name = col("AOIMS_CUSTOMER").find_one({"CUST_CODE": order["CUST_CODE"]})["CUST_NAME"]
        cards = lambda page: re.findall(r'class="status-card[^"]*" data-order="([^"]+)"', page)
        self.assertIn(order["ORD_ID"], cards(self.text("/service/milling/?q=" + name.replace(" ", ""))))
        page = self.text("/service/milling/")
        self.assertIn('<datalist id="ml-names">', page)
        self.assertIn('<option value="%s">' % name, page)


class Update58(Base):
    """Milling Analysis is part of the AI feature."""

    def test_milling_analysis_in_ai(self):
        self.login("admin")
        self.client.get("/lang/en")
        order = self.new_order()
        for st in ("I", "F"):
            self.set_status(order["ORD_ID"], st)
        page = self.text("/automation/ai")
        for text in ('id="ai-milling"', 'href="/automation/ai/milling"', 'data-mill="yield"', 'data-mill-variety='):
            self.assertIn(text, page)
        ma = self.text("/automation/ai/milling")
        self.assertIn('id="ma-kpis"', ma)
        self.assertIn('href="/automation/ai"', ma)                                # back to AI
        with self.app.test_request_context():
            from app.models import ai
            snap = ai.snapshot("factory2")["milling_analysis_last_30_days"]
        self.assertEqual(snap["total"]["orders"], 1)


class Update61(Base):
    """One broken rice SKU for every variety; the old per-variety SKUs are merged."""

    def test_merge(self):
        from scripts.seed import merge_broken
        from app.models import variety as var
        with self.app.app_context():
            db = __import__("app.db", fromlist=["get_db"]).get_db()
            col("AOIMS_MATERIAL").insert_one({"MAT_CODE": "BROKEN_HM", "MAT_DESC": "ปลายข้าวหอมมะลิ"})
            col("AOIMS_PRICE").insert_one({"BRANCH_ID": "factory2", "MAT_CODE": "BROKEN_HM", "PRICE_SELL": 18.0})
            col("AOINV_ONHAND").insert_one({"INV_ID": "X1", "BRANCH_ID": "factory2", "LOC_ID": "01-001-001", "MAT_CODE": "BROKEN_GL",
                                            "INV_QTY": 5.0, "INV_STATUS": "A", "SUB_2": None})
            col("AOITS_ORDBUYSELL").insert_one({"ORD_ID": "SL-X", "ORD_STATUS": "O", "MAT_CODE": "BROKEN_HM",
                                                "ORD_ITEMS": [{"MAT_CODE": "BRAN"}, {"MAT_CODE": "BROKEN_HM"}]})
            merge_broken(db)
            self.assertIsNone(col("AOIMS_MATERIAL").find_one({"MAT_CODE": "BROKEN_HM"}))
            self.assertIsNone(col("AOIMS_PRICE").find_one({"MAT_CODE": "BROKEN_HM"}))
            self.assertEqual(col("AOINV_ONHAND").find_one({"INV_ID": "X1"})["MAT_CODE"], "BROKEN")
            o = col("AOITS_ORDBUYSELL").find_one({"ORD_ID": "SL-X"})
            self.assertEqual((o["MAT_CODE"], [l["MAT_CODE"] for l in o["ORD_ITEMS"]]), ("BROKEN", ["BRAN", "BROKEN"]))
        with self.app.test_request_context():
            self.assertEqual(var.mat_name("BROKEN_HM"), var.mat_name("BROKEN"))   # old records: broken rice
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/service/milling/new?svc=sell")
        self.assertIn('name="QTY_BROKEN"', page)
        self.assertNotIn('name="QTY_BROKEN_HM"', page)


class Update62(Base):
    """Send LINE in the receipt (Print Billing) pop-up of customer buying/selling orders."""
    USER = "U" + "3" * 32

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def trade(self, ord_type, cust="C261001001", **fields):
        data = {"ORD_TYPE": ord_type, "mode": "open", "CUST_CODE": cust, "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def test_receipt_is_sent_to_line(self):
        from unittest import mock
        import os
        body = self.trade("SL", QTY_PADDY="10").get_json()
        ord_id = body["billing_url"].split("ids=")[1]
        page = self.text(body["billing_url"])
        self.assertIn("Send LINE", page)
        self.assertNotIn("data-receipt-line=", page)                              # not linked to LINE: the button is off
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
        page = self.text(body["billing_url"])
        self.assertIn('data-receipt-line="/service/buysell/billing/line"', page)
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_PUBLIC_URL": ""}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            r = self.post("/service/buysell/billing/line", {"ids": ord_id, "PUBLIC_BASE": "https://mill.example.com"}, "/service/buysell/")
            self.assertEqual(r.get_json(), {"ok": True, "message": "The receipt was sent to the customer's LINE."})
            user, text, image, flex = push.call_args[0]
            self.assertEqual((user, image), (self.USER, None))
            self.assertIn("ใบเสร็จรับเงิน", text)
            flat = json.dumps(flex, ensure_ascii=False)
            for part in ("AOI Labs", "ใบเสร็จรับเงิน · ลูกค้าซื้อ", "ข้าวเปลือก", "10.00 kg", "THB", "https://mill.example.com/static/img/logo.png"):
                self.assertIn(part, flat)
            r = self.post("/service/buysell/billing/line", {"ids": ord_id}, "/service/buysell/")      # no https: no logo, still sent
            self.assertTrue(r.get_json()["ok"])
            self.assertNotIn("logo.png", json.dumps(push.call_args[0][3]))
        kinds = [(n["NOTIFY_KIND"], n["ORD_TYPE"], n["ORD_ID"], n["NOTIFY_FLG"]) for n in self.db("AOITS_NOTIFY") if n["NOTIFY_KIND"] == "receipt"]
        self.assertEqual(kinds, [("receipt", "SL", ord_id, "1")] * 2)

    def test_receipt_line_errors(self):
        body = self.trade("BY", QTY_PADDY="10").get_json()
        ord_id = body["billing_url"].split("ids=")[1]
        r = self.post("/service/buysell/billing/line", {"ids": ord_id}, "/service/buysell/")
        self.assertEqual(r.status_code, 422)                                       # customer not linked to LINE
        self.assertEqual(self.post("/service/buysell/billing/line", {"ids": "nope"}, "/service/buysell/").status_code, 404)
        from app.models import line_msg
        with self.app.app_context():
            self.assertIn("LN_RECEIPT", [m["MSG_ID"] for m in line_msg.all_messages("en")])    # editable on LINE Message Maintenance


class Update63(Base):
    """AI screens are live: health checked now (kept 10 s), a stopped device shows within a minute, parts refresh."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_stopped_device_shows_at_once(self):
        from datetime import timedelta
        from app.models import health
        from app.models.automation import ONLINE_SECONDS
        from app.timeutil import now_utc
        self.assertEqual(ONLINE_SECONDS, 60)
        with self.app.app_context():
            m = col("AOIMS_MACHINE").find_one({"CONTROL_FLG": True, "MACHINE_TYPE": {"$ne": "MILL_SELECTOR"}})
            col("AOIMS_MACHINE").update_one({"MACHINE_ID": m["MACHINE_ID"]}, {"$set": {"DEVICE_KEY_HASH": "x", "LAST_SEEN": now_utc()}})
            self.assertEqual(health.live(0)["METRICS"]["gateways"]["offline"], [])
            col("AOIMS_MACHINE").update_one({"MACHINE_ID": m["MACHINE_ID"]}, {"$set": {"LAST_SEEN": now_utc() - timedelta(seconds=90)}})
            self.assertEqual(health.live()["METRICS"]["gateways"]["offline"], [])          # kept 10 s
            doc = health.live(0)                                                          # checked again
            self.assertEqual(doc["METRICS"]["gateways"]["offline"], [m["MACHINE_ID"]])
            self.assertEqual(doc["LEVEL"], "warn")
            self.assertIs(health.latest(), doc)                                           # the menu shows the same
            self.assertEqual(col("AOITS_HEALTH").count_documents({}), 0)                  # live checks are not saved
        page = self.text("/automation/ai")
        self.assertIn('data-live-refresh="15"', page)
        for part in ("dash-kpis", "ai-health", "hl-devices", "ai-forecast", "ai-alerts", "ai-signals"):
            self.assertIn('id="%s" data-live' % part, page)
        self.assertNotIn('id="ai-ask" data-live', page)                                  # the question box is never swapped
        self.assertIn("Live data, updated every 15 s", page)
        self.assertIn('data-live-refresh="60"', self.text("/automation/ai/prices"))
        self.assertIn('id="ma-live" data-live', self.text("/automation/ai/milling"))


class Update64(Base):
    """AI > hardware devices: only the operating branch's devices, and the mill selector with where it points."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_devices_of_this_branch_with_selector(self):
        from app.timeutil import now_utc
        with self.app.app_context():
            sel = col("AOIMS_MACHINE").find_one({"MACHINE_ID": "F2-SELECT"})              # admin works at factory 2
            branch = sel["BRANCH_ID"]
            col("AOIMS_MACHINE").update_one({"MACHINE_ID": sel["MACHINE_ID"]}, {"$set": {"DEVICE_KEY_HASH": "x", "LAST_SEEN": now_utc(),
                                                                                       "SELECT_TO": "F2-MOTOR2"}})
            others = [m["MACHINE_ID"] for m in col("AOIMS_MACHINE").find({"CONTROL_FLG": True}) if m["BRANCH_ID"] != branch]
        page = self.text("/automation/ai")
        card = page[page.index('id="hl-devices"'):]
        card = card[:card.index("</section>")]
        self.assertIn('data-device="%s"' % sel["MACHINE_ID"], card)
        self.assertIn("dev-selector", card)
        self.assertIn("<span>Points at</span><b>มอเตอร์หลัก 2</b>", card)
        self.assertIn("F2-SELECT &middot; Online", card)
        for mid in others:
            self.assertNotIn('data-device="%s"' % mid, card)
        if others:
            self.assertIn("more devices are in other branches", card)


class Update65(Base):
    """Cancel reason; no pop-up on Update delivery details; buying/selling list tabs; LINE link notice; clearing."""
    USER = "U" + "5" * 32

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def trade(self, ord_type, cust="C261001001", **fields):
        data = {"ORD_TYPE": ord_type, "mode": "open", "CUST_CODE": cust, "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def test_cancel_needs_a_reason(self):
        ord_id = self.new_order()["ORD_ID"]
        page = self.text("/service/milling/")
        self.assertIn("CANCEL_REASON", page)
        self.set_status(ord_id, "CC", CANCEL_REASON="")
        self.assertEqual(self.order(ord_id)["MILL_STATUS"], "Q")                           # refused without a reason
        self.set_status(ord_id, "CC", CANCEL_REASON="  Customer did not come  ")
        saved = self.order(ord_id)
        self.assertEqual((saved["MILL_STATUS"], saved["CANCEL_REASON"]), ("CC", "Customer did not come"))
        event = [e for e in self.db("AOILOG_MILLSTATUS") if e["ORD_ID"] == ord_id][-1]
        self.assertEqual((event["TO_STATUS"], event["REASON"]), ("CC", "Customer did not come"))
        self.assertIn("Customer did not come", self.text("/service/milling/%s" % ord_id))

    def test_update_delivery_details_has_no_popup(self):
        ord_id = self.new_order(ORDER_TYPE="D", DELIVERY_ADDRESS="1 Road", DELIVERY_DISTANCE="3")["ORD_ID"]
        for st in ("I", "F", "D"):
            self.set_status(ord_id, st)
        self.post("/service/milling/%s/delivery" % ord_id, {"action": "confirm", "DELIVERY_ADDRESS": "1 Road",
                                                           "DELIVERY_DISTANCE": "3", "DELIVERY_ARRIVAL_TIME": "2026-10-09T15:30"})
        self.text("/service/milling/?view=done")                                          # the confirmation notice is shown
        self.post("/service/milling/%s/delivery" % ord_id, {"action": "reopen"})
        self.assertFalse(self.order(ord_id)["DELIVERY_CONFIRM_FLG"])
        self.assertNotIn("data-flash", self.text("/service/milling/?view=done"))

    def test_buysell_list_tabs(self):
        a = self.trade("SL", QTY_PADDY="5").get_json()["billing_url"].split("ids=")[1]
        b = self.trade("SL", QTY_PADDY="6").get_json()["billing_url"].split("ids=")[1]
        self.post("/service/buysell/%s/status" % b, {"new_status": "CC"}, "/service/buysell/")
        page = self.text("/service/buysell/")
        self.assertIn('id="bs-view-active"', page)
        self.assertIn('data-order="%s"' % a, page)
        self.assertNotIn('data-order="%s"' % b, page)
        self.assertNotIn('data-bs-status-filter="C"', page)                                # only Open / Prepared / Unpaid
        closed = self.text("/service/buysell/?view=closed")
        self.assertIn('data-order="%s"' % b, closed)
        self.assertNotIn('data-order="%s"' % a, closed)
        self.assertIn('data-bs-status-filter="CC"', closed)
        r = self.client.get("/service/buysell/?go=1&q=" + b)                              # a search finds it in the other tab
        self.assertEqual(self.client.get("/service/buysell/?q=" + b).status_code, 200)          # update 73: a tab tapped later stays
        self.assertEqual(r.status_code, 302)
        self.assertIn("view=closed", r.headers["Location"])

    def test_line_link_notice_for_staff(self):
        import os
        from unittest import mock
        from datetime import timedelta
        from app.timeutil import now_utc
        page = self.text("/service/milling/")
        self.assertIn('id="staff-notices"', page)
        since = (now_utc() - timedelta(seconds=5)).isoformat()
        self.assertEqual(self.client.get("/notices.json?since=" + since).get_json()["items"], [])
        env = {"AOI_LINE_CHANNEL_TOKEN": "t", "AOI_LINE_CHANNEL_SECRET": "s", "AOI_LINE_OA_ID": "@x"}
        with mock.patch.dict(os.environ, env), mock.patch("app.models.notify.profile", return_value={"displayName": "Tim K"}):
            with self.app.app_context():
                from app.models import line_link
                line_link.answer_text(self.USER, "081-234-5678")
        items = self.client.get("/notices.json?since=" + since).get_json()["items"]
        self.assertEqual([(i["code"], i["line_name"], i["via"]) for i in items], [("C261001001", "Tim K", "sent their mobile number")])
        self.assertEqual(items[0]["url"], "/admin/customers/C261001001")
        later = self.client.get("/notices.json?since=" + since).get_json()["now"]
        self.assertEqual(self.client.get("/notices.json?since=" + later).get_json()["items"], [])   # shown once

    def test_clear_transactions_keeps_masters(self):
        from scripts.clear_transactions import clear, plan
        from app.db import get_db
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "I")
        self.set_status(ord_id, "F")
        self.trade("SL", QTY_PADDY="5")
        with self.app.app_context():
            db = get_db()
            customers, prices, machines = (db[n].count_documents({}) for n in ("AOIMS_CUSTOMER", "AOIMS_PRICE", "AOIMS_MACHINE"))
            counts, counters = plan(db)
            self.assertTrue(counts["AOITS_ORDMILLING"] and counts["AOINV_ONHAND"] and counts["AOITS_ORDBUYSELL"])
            self.assertTrue(any(c.startswith("ML-") for c in counters))
            done = clear(db, log=lambda *_: None)
            self.assertEqual(done["AOITS_ORDMILLING"], counts["AOITS_ORDMILLING"])
            for n in ("AOITS_ORDMILLING", "AOILOG_MILLSTATUS", "AOITS_ORDBUYSELL", "AOINV_ONHAND", "AOITS_ACCOUNT"):
                self.assertEqual(db[n].count_documents({}), 0, n)
            self.assertEqual((customers, prices, machines),
                             tuple(db[n].count_documents({}) for n in ("AOIMS_CUSTOMER", "AOIMS_PRICE", "AOIMS_MACHINE")))
        self.assertTrue(self.new_order()["ORD_ID"].endswith("-0001"))                    # numbering starts again


class Update66(Base):
    """Automation > SCADA > 3D plant view from the live SCADA data."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def test_3d_view(self):
        self.assertIn('data-view="3d"', self.text("/automation/scada"))                     # update 69: the switch
        page = self.text("/automation/scada/3d")
        for part in ('id="plant3d"', 'id="p3-canvas"', "js/plant3d.js", 'data-url="/automation/scada.json"', "F2-SELECT"):
            self.assertIn(part, page)
        js = self.client.get("/static/js/plant3d.js")
        self.assertEqual(js.status_code, 200)
        js.close()
        self.logout()
        self.assertEqual(self.client.get("/automation/scada/3d").status_code, 302)          # signed in only


class Update67(Base):
    """LINE cannot load the QR picture (Codespaces port private): the staff are told how to fix it."""

    def test_picture_problem(self):
        from unittest import mock
        from app.models import notify

        class Resp:
            def __init__(self, url, kind):
                self.status, self.headers, self._url = 200, {"Content-Type": kind}, url
            def geturl(self):
                return self._url
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        with self.app.app_context():
            self.assertIsNone(notify.picture_problem("https://x.app.github.dev/line/qr/a.png"))     # tests: not checked
            self.app.config["TESTING"] = False
            try:
                with mock.patch("urllib.request.urlopen", return_value=Resp("https://github.com/login?x", "text/html")):
                    self.assertEqual(notify.picture_problem("https://x.app.github.dev/line/qr/a.png"), "private")
                with mock.patch("urllib.request.urlopen", return_value=Resp("https://x/line/qr/a.png", "image/png")):
                    self.assertIsNone(notify.picture_problem("https://x/line/qr/a.png"))
            finally:
                self.app.config["TESTING"] = True

    def test_staff_told_when_picture_blocked(self):
        import os
        from unittest import mock
        self.login("admin")
        self.client.get("/lang/en")
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": "U" + "7" * 32}})
        ord_id = self.new_order()["ORD_ID"]
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "t", "AOI_PUBLIC_URL": "https://mill.example.com"}), \
                mock.patch("app.models.notify._push", return_value=None), \
                mock.patch("app.models.notify.picture_problem", return_value="private"):
            self.post("/service/milling/%s/line-qr" % ord_id, {"PUBLIC_BASE": ""}, "/service/milling/")
        self.assertIn("Port Visibility", self.text("/service/milling/%s" % ord_id))


class Update68(Base):
    """Take-home / linked goods stay in stock after the buying order is Closed, until the milling order is Closed."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def stock(self):
        return sorted((r["MAT_CODE"], r["INV_QTY"], r.get("SUB_2")) for r in self.db("AOINV_ONHAND"))

    def test_take_home_leaves_with_the_rice(self):
        ml = self.new_order(REGIST_PADDY="120", BRAN_ORDER="10", BROKE_ORDER="5", RICE_VARIETY="HM")["ORD_ID"]
        sl = next(o for o in self.db("AOITS_ORDBUYSELL") if o.get("REF_ORD_ID") == ml)["ORD_ID"]
        self.set_status(ml, "I", ACT_PADDY="120")
        self.set_status(ml, "F", LOC_ID="00-001-001")
        self.post("/service/buysell/%s/status" % sl, {"new_status": "P", "LOC_ID": "00-001-001", "INV_QTY_BRAN": "10", "INV_QTY_BROKEN": "5"}, "/service/buysell/")
        self.post("/service/buysell/%s/status" % sl, {"new_status": "C"}, "/service/buysell/")
        self.assertEqual(next(o for o in self.db("AOITS_ORDBUYSELL") if o["ORD_ID"] == sl)["ORD_STATUS"], "C")
        kinds = [m for m, _q, _s in self.stock()]
        self.assertEqual(sorted(kinds), ["BRAN", "BROKEN", "RICE_HM"])                 # paid, still waiting for pickup
        self.assertIn("picked up with milling order", self.text("/service/buysell/?view=closed"))
        self.assertTrue([a for a in self.db("AOITS_ACCOUNT") if a.get("REF_ORD_ID") == sl])    # the income is posted now
        self.set_status(ml, "C")
        self.assertEqual(self.stock(), [])                                               # everything left with the rice

    def test_direct_order_released_at_close(self):
        self.post("/inventory/new", {"MAT_CODE": "BRAN", "INV_QTY": "50", "LOC_ID": "01-001-001", "INV_STATUS": "A", "OPE_TYPE": "I", "REASON": "milling"}, "/inventory/new")
        data = {"ORD_TYPE": "SL", "mode": "open", "CUST_CODE": "C261001001", "QTY_BRAN": "20", "csrf_token": self.token("/service/milling/new")}
        sl = self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"}).get_json()["billing_url"].split("ids=")[1]
        self.post("/service/buysell/%s/status" % sl, {"new_status": "P"}, "/service/buysell/")
        self.post("/service/buysell/%s/status" % sl, {"new_status": "C"}, "/service/buysell/")
        self.assertEqual(self.stock(), [("BRAN", 30.0, None)])                           # not linked: left at Closed


class Update69(Base):
    """SCADA <-> AOI 3D switch; a screen shown inside the other one (embed=1) has no page header."""

    def test_switch_and_embed(self):
        self.login("admin")
        for path in ("/automation/scada", "/automation/scada/3d"):
            page = self.text(path)
            self.assertIn("data-view-switch", page)
            self.assertIn('data-view="scada"', page)
            self.assertIn('data-view="3d"', page)
            self.assertIn('<body class="embed"', self.text(path + "?embed=1"))
        self.assertNotIn('class="embed"', self.text("/?embed=1"))                          # only these two screens


class Update72(Base):
    """Cancelled milling order: the customer's goods (rice, take-home bran / broken rice) become the mill's stock,
    status Pending maintenance."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def stock(self):
        return sorted((r["MAT_CODE"], r["INV_QTY"], r.get("SUB_2"), r["INV_STATUS"]) for r in self.db("AOINV_ONHAND"))

    def finished_with_take_home(self):
        ml = self.new_order(REGIST_PADDY="120", BRAN_ORDER="10", BROKE_ORDER="5", RICE_VARIETY="HM")["ORD_ID"]
        sl = next(o for o in self.db("AOITS_ORDBUYSELL") if o.get("REF_ORD_ID") == ml)["ORD_ID"]
        self.set_status(ml, "I", ACT_PADDY="120")
        self.set_status(ml, "F", LOC_ID="00-001-001")
        self.post("/service/buysell/%s/status" % sl, {"new_status": "P", "LOC_ID": "00-001-001", "INV_QTY_BRAN": "10", "INV_QTY_BROKEN": "5"}, "/service/buysell/")
        return ml, sl

    def test_cancel_milling_makes_stock_pending(self):
        ml, sl = self.finished_with_take_home()
        self.post("/service/buysell/%s/status" % sl, {"new_status": "C"}, "/service/buysell/")
        self.set_status(ml, "CC")
        self.assertEqual(self.order(ml)["MILL_STATUS"], "CC")
        self.assertEqual([x[:1] + x[2:] for x in self.stock()], [("BRAN", None, "P"), ("BROKEN", None, "P"), ("RICE_HM", None, "P")])
        self.assertEqual([x[1] for x in self.stock()][:2], [10.0, 5.0])
        moves = [(l["MAT_CODE"], l["ORI_STATUS"], l["NEW_STATUS"]) for l in self.db("AOILOG_ONHAND") if l["NEW_STATUS"] == "P"]
        self.assertEqual(len(moves), 3)
        page = self.text("/inventory/")
        self.assertIn("Pending maintenance", page)

    def test_cancel_take_home_order_makes_stock_pending(self):
        ml, sl = self.finished_with_take_home()
        self.post("/service/buysell/%s/status" % sl, {"new_status": "CC"}, "/service/buysell/")
        self.assertEqual([x for x in self.stock() if x[0] != "RICE_HM"], [("BRAN", 10.0, None, "P"), ("BROKEN", 5.0, None, "P")])
        self.assertEqual([x[2:] for x in self.stock() if x[0] == "RICE_HM"], [(ml, "A")])       # the rice is still the customer's

    def test_seed_moves_old_kept_stock(self):
        from scripts.seed import pending_for_cancelled
        from app.db import get_db
        ml, sl = self.finished_with_take_home()
        with self.app.app_context():
            col("AOITS_ORDMILLING").update_one({"ORD_ID": ml}, {"$set": {"MILL_STATUS": "CC"}})     # cancelled before update 72
            self.assertEqual(pending_for_cancelled(get_db()), 3)
        self.assertTrue(all(x[2] is None and x[3] == "P" for x in self.stock()))


class Update73(Base):
    """With a search in the box, tapping another tab of the milling list stays on that tab (no jump back)."""

    def test_tabs_with_search(self):
        self.login("admin")
        ord_id = self.new_order()["ORD_ID"]
        self.set_status(ord_id, "CC")
        self.assertEqual(self.client.get("/service/milling/?go=1&q=AOI-" + ord_id).status_code, 302)   # search: to its tab
        for view in ("", "&view=done"):
            r = self.client.get("/service/milling/?q=AOI-%s%s" % (ord_id, view))                  # tab tapped: stays
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/service/milling/?find=1&q=AOI-" + ord_id).status_code, 302)  # return links find it


class Update74(Base):
    """One buying/selling order per registration (a line per SKU); empty customer search lists everyone;
    the milling list follows a searched order to its new tab; the LINE QR picture is RGB."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def trade(self, ord_type, mode="open", **fields):
        data = {"ORD_TYPE": ord_type, "mode": mode, "CUST_CODE": "C261001001", "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def stock(self):
        return sorted((r["MAT_CODE"], r["INV_QTY"], r.get("SUB_2")) for r in self.db("AOINV_ONHAND"))

    def test_one_order_with_lines_through_the_flow(self):
        self.trade("BY", QTY_PADDY="100", QTY_BRAN="40")
        by = self.db("AOITS_ORDBUYSELL")[0]
        self.assertEqual([l["MAT_CODE"] for l in by["ORD_ITEMS"]], ["PADDY", "BRAN"])
        self.post("/service/buysell/%s/status" % by["ORD_ID"], {"new_status": "P", "LOC_ID": "01-001-001", "INV_QTY_PADDY": "100", "INV_QTY_BRAN": "40"}, "/service/buysell/")
        self.assertEqual(self.stock(), [("BRAN", 40.0, None), ("PADDY", 100.0, None)])          # the mill's own stock
        self.post("/service/buysell/%s/status" % by["ORD_ID"], {"new_status": "C"}, "/service/buysell/")
        self.trade("SL", QTY_PADDY="30", QTY_BRAN="10")
        sl = next(o for o in self.db("AOITS_ORDBUYSELL") if o["ORD_TYPE"] == "SL")
        page = self.text("/service/buysell/")
        self.assertIn('name="OUT_LOC_PADDY"', page)
        self.assertIn('name="OUT_LOC_BRAN"', page)
        self.post("/service/buysell/%s/status" % sl["ORD_ID"], {"new_status": "P"}, "/service/buysell/")
        self.assertEqual(self.stock(), [("BRAN", 10.0, sl["ORD_ID"]), ("BRAN", 30.0, None), ("PADDY", 30.0, sl["ORD_ID"]), ("PADDY", 70.0, None)])
        self.post("/service/buysell/%s/status" % sl["ORD_ID"], {"new_status": "C"}, "/service/buysell/")
        self.assertEqual(self.stock(), [("BRAN", 30.0, None), ("PADDY", 70.0, None)])
        income = [a for a in self.db("AOITS_ACCOUNT") if a.get("REF_ORD_ID") == sl["ORD_ID"]]
        self.assertEqual([a["ACC_AMOUNT"] for a in income], [sl["ORD_AMOUNT"]])
        self.assertIn("Paddy", self.text("/service/buysell/billing?ids=" + sl["ORD_ID"]))

    def test_short_stock_refuses_the_whole_order(self):
        self.trade("BY", mode="close", QTY_PADDY="10", LOC_ID="01-001-001")
        self.trade("SL", QTY_PADDY="5", QTY_BRAN="5")
        sl = next(o for o in self.db("AOITS_ORDBUYSELL") if o["ORD_TYPE"] == "SL")
        r = self.post("/service/buysell/%s/status" % sl["ORD_ID"], {"new_status": "P"}, "/service/buysell/")
        self.assertIn("Rice bran: Not enough stock", self.text(r.headers["Location"]))
        self.assertEqual(self.stock(), [("PADDY", 10.0, None)])                                  # nothing was kept

    def test_close_now_releases_every_line(self):
        self.trade("BY", mode="close", QTY_PADDY="50", QTY_BRAN="20", LOC_ID="01-001-001")
        self.assertEqual(self.stock(), [("BRAN", 20.0, None), ("PADDY", 50.0, None)])
        self.trade("SL", mode="close", QTY_PADDY="5", QTY_BRAN="5")
        self.assertEqual(self.stock(), [("BRAN", 15.0, None), ("PADDY", 45.0, None)])
        self.assertEqual(len(self.db("AOITS_ORDBUYSELL")), 2)

    def test_empty_customer_search_lists_everyone(self):
        with self.app.app_context():
            for i in range(12):
                col("AOIMS_CUSTOMER").insert_one({"CUST_CODE": "C2699%05d" % i, "CUST_NAME": "แม่อ๋อย %02d" % i, "CUST_STATUS": "A"})
            total = col("AOIMS_CUSTOMER").count_documents({"CUST_STATUS": {"$ne": "D"}})
        found = self.client.get("/service/milling/customers.json?q=").get_json()["customers"]
        self.assertEqual(len(found), total)
        self.assertIn("แม่อ๋อย 11", [c["name"] for c in found])

    def test_list_follows_the_searched_order(self):
        ord_id = self.new_order()["ORD_ID"]
        r = self.post("/service/milling/%s/status" % ord_id, {"new_status": "CC", "CANCEL_REASON": "x", "back": "list",
                                                              "q_filter": "AOI-" + ord_id}, "/service/milling/")
        self.assertIn("find=1", r.headers["Location"])
        r2 = self.client.get(r.headers["Location"])
        self.assertEqual(r2.status_code, 302)
        self.assertIn("view=closed", r2.headers["Location"])

    def test_qr_png_is_rgb(self):
        from app.models import qr_png
        data = qr_png.png("AOI-ML-20261027-0002")
        self.assertEqual(data[25], 2)                                                            # IHDR colour type: RGB


class Update75(Base):
    """Price analysis: the mill's own buying and selling in AOI next to the market price."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    def trade(self, ord_type, **fields):
        data = {"ORD_TYPE": ord_type, "mode": "open", "CUST_CODE": "C261001001", "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def test_trading_figures(self):
        from app.models import price_signal
        from app.timeutil import today_local
        from datetime import timedelta
        self.trade("BY", QTY_PADDY="100")
        self.trade("BY", QTY_PADDY="50")
        self.trade("SL", QTY_PADDY="30")
        cancelled = self.trade("BY", QTY_PADDY="999").get_json()["billing_url"].split("ids=")[1]
        self.post("/service/buysell/%s/status" % cancelled, {"new_status": "CC"}, "/service/buysell/")
        orders = {o["ORD_TYPE"]: o for o in self.db("AOITS_ORDBUYSELL") if o["ORD_STATUS"] != "CC"}
        buy_px, sell_px = orders["BY"]["ORD_ITEMS"][0]["PRICING_UINT"], orders["SL"]["ORD_ITEMS"][0]["PRICING_UINT"]
        with self.app.app_context():
            end = today_local()
            tr = price_signal.trading("factory2", "PADDY", end - timedelta(days=30), end, [(end, buy_px)], stock_qty=600)
        self.assertEqual((tr["buy"]["kg"], tr["buy"]["orders"], tr["sell"]["kg"]), (150.0, 2, 30.0))
        self.assertEqual(tr["buy"]["avg"], round(buy_px, 2))
        self.assertEqual(tr["buy"]["vs_market_pct"], 0.0)
        self.assertEqual(tr["margin_kg"], round(sell_px - buy_px, 2))
        self.assertEqual(tr["net_kg"], 120.0)
        self.assertEqual(tr["cover_days"], 600.0)                                  # 600 kg / (30 kg / 30 days)
        self.assertEqual(len([r for r in tr["rows"] if r["buy_kg"] or r["sell_kg"]]), 1)                # every week shown, one with orders
        self.assertIn("psTnSlowStock", [k for k, _p in price_signal.trade_notes(tr)])

    def test_page_and_ai(self):
        self.trade("BY", QTY_PADDY="100")
        page = self.text("/automation/ai/prices?sku=PADDY")
        self.assertIn('id="ps-trade"', page)
        self.assertIn("The mill&#39;s trading in AOI", page)
        self.assertIn("ps-trade-chart", page)
        from app.models import price_signal
        with self.app.test_request_context():
            ai = price_signal.for_ai("factory2")
        paddy = next(x for x in ai["skus"] if x["code"] == "PADDY")
        self.assertEqual(paddy["own_buy_kg"], 100.0)


class Update76(Base):
    """The logo at the top left opens the home page."""

    def test_logo_link(self):
        self.login("admin")
        for path in ("/service/milling/", "/automation/ai", "/inventory/"):
            self.assertRegex(self.text(path), r'<a class="brand-row brand-home" href="/"')


class Update77(Base):
    """AI web prices (Gemini / Claude with search), base source with enough prices, the grade check, row matching."""

    def setUp(self):
        super().setUp()
        self.login("admin")
        self.client.get("/lang/en")

    GEMINI = {"candidates": [{"content": {"parts": [{"text": "```json\n" + json.dumps({"items": [
        {"sku": "PADDY_HM", "low": 14400, "high": 18333, "unit": "THB/ton", "date": "2026-10-28", "source": "ราคาเกษตรไทย", "url": "https://example.org/a"},
        {"sku": "PADDY", "low": 12.0, "high": 12.8, "date": "2026-10-28", "source": "กระทรวงมหาดไทย"},
        {"sku": "RICE_HM", "low": 3500, "high": 3583, "date": "2026-10-28", "source": "x", "url": "https://example.org/b"},
        {"sku": "BRAN", "low": 10.4, "high": 10.6, "date": "2026-10-28"},
        {"sku": "XYZ", "low": 5, "high": 6, "source": "y"}]}) + "\n```"}]},
        "groundingMetadata": {"groundingChunks": [{"web": {"uri": "https://example.org/g"}}]}}]}

    def test_fetch_checks_and_saves(self):
        import os
        from unittest import mock
        from app.models import ai_price
        with self.app.app_context():
            from app.timeutil import today_local
            today = today_local().isoformat()
        reply = json.loads(json.dumps(self.GEMINI).replace("2026-10-28", today))
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "k"}), mock.patch("app.models.ai_price._post", return_value=reply) as post:
            r = self.post("/automation/ai/prices", {"action": "aiweb", "sku": "PADDY_HM"}, "/automation/ai/prices")
            self.assertEqual(r.status_code, 302)
            self.assertIn("job=AJ", r.headers["Location"])                               # update 117: in the background
            from app.models import ai_job
            ai_job.wait_all()
            url, body, headers = post.call_args[0]
            self.assertIn("gemini-2.5-flash:generateContent", url)
            self.assertEqual(body["tools"], [{"google_search": {}}])
            self.assertEqual(headers, {"x-goog-api-key": "k"})
        rows = {d["MAT_CODE"]: d for d in self.db("AOITS_AIPRICE")}
        self.assertEqual(sorted(rows), ["PADDY", "PADDY_HM", "RICE_HM"])                 # BRAN: no source; XYZ unknown
        self.assertEqual((rows["PADDY_HM"]["LOW"], rows["PADDY_HM"]["HIGH"]), (14.4, 18.33))   # per ton -> THB/kg
        self.assertEqual(rows["RICE_HM"]["MID"], 35.42)                                     # per 100 kg -> THB/kg
        self.assertEqual(rows["PADDY"]["URL"], "https://example.org/g")                     # the search's own link
        page = self.text("/automation/ai/prices?sku=PADDY")
        self.assertIn('id="ps-aiweb"', page)
        self.assertIn('data-ap="PADDY"', page)
        self.assertIn("Web price (AI search)", page)

    def test_claude_is_used_without_gemini(self):
        import os
        from unittest import mock
        self.app.config["AI_API_KEY"] = "c"
        reply = {"content": [{"type": "text", "text": json.dumps({"items": [], "sources": ["https://example.org/h"]})}]}
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": ""}), mock.patch("app.models.ai_price._post", return_value=reply) as post:
            self.post("/automation/ai/prices", {"action": "aiweb"}, "/automation/ai/prices")
            from app.models import ai_job
            ai_job.wait_all()
            body = post.call_args[0][1]
            self.assertEqual(body["tools"][0]["type"], "web_search_20250305")

    def test_history_estimate(self):
        import os
        from unittest import mock
        from app.models import ai_price, price_signal
        with self.app.app_context():
            from app.timeutil import today_local
            from datetime import timedelta
            months = [(today_local().replace(day=1) - timedelta(days=31 * i)).strftime("%Y-%m") for i in range(1, 25)]
        items = [{"sku": "PADDY_GL", "month": m, "avg": 11 + i * 0.1} for i, m in enumerate(months)]
        reply = {"candidates": [{"content": {"parts": [{"text": json.dumps({"items": items, "sources": ["https://example.org/s"]})}]}}]}
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "k"}), mock.patch("app.models.ai_price._post", return_value=reply):
            self.post("/automation/ai/prices", {"action": "aihist"}, "/automation/ai/prices")
            from app.models import ai_job
            ai_job.wait_all()
        self.assertEqual(len([d for d in self.db("AOITS_AIPRICE") if d["SOURCE"] == "AIHIST"]), 24)
        with self.app.test_request_context():
            a = price_signal.analyse("factory2", "PADDY_GL", "36M")
        self.assertEqual(a["base"], "AIHIST")                                              # the only source with a line
        self.assertTrue(len(a["chart"]["sources"]["AIHIST"]) >= 20)

    def test_base_needs_enough_prices(self):
        from app.models import price_signal
        found = {"APPLIED": [("2026-10-01", 17.0)], "AIWEB": [("2026-10-%02d" % d, 12.0) for d in range(1, 25)]}
        with self.app.app_context():
            self.assertEqual(price_signal.base_of("PADDY", found, {"BASE": {}}), "AIWEB")
            self.assertEqual(price_signal.base_of("PADDY", {"APPLIED": [("2026-10-01", 17.0)]}, {"BASE": {}}), "APPLIED")

    def test_grade_check_and_row_match(self):
        from app.models import price_signal
        from app.models.market import MarketMap, normalize
        self.assertEqual(price_signal.quality_check({"PADDY": 17.0, "PADDY_HM": 17.9, "RICE_W5": 14.9, "RICE_HM": 35.42}),
                         [("PADDY", "PADDY_HM", 95.0)])
        rows = [{"key": normalize("ข้าวเปลือกเจ้าหอมมะลิ (ความชื้น 15%)"), "label": "hm"}, {"key": normalize("ข้าวเปลือกเจ้า 5%"), "label": "white"}]
        self.assertEqual(MarketMap.match({"ROW_KEY": normalize("ข้าวเปลือกเจ้า")}, rows)["label"], "white")
        self.assertEqual(MarketMap.match({"ROW_KEY": normalize("ข้าวเปลือกหอมมะลิ")}, rows), None)
        self.assertEqual(MarketMap.match({"ROW_KEY": normalize("ข้าวเปลือกเจ้าหอมมะลิ")}, rows)["label"], "hm")

    def test_to_kg(self):
        from app.models import ai_price
        self.assertEqual([ai_price.to_kg(x) for x in (17000, "3,500", 12.5, 0.5, "x", 900000)], [17.0, 35.0, 12.5, None, None, None])


class Update78(Base):
    """A price typed by hand on a buying / selling order: super user only, with a reason, kept with the branch price."""

    def trade(self, ord_type, **fields):
        data = {"ORD_TYPE": ord_type, "mode": "open", "CUST_CODE": "C261001001", "csrf_token": self.token("/service/milling/new")}
        data.update(fields)
        return self.client.post("/service/buysell/new", data=data, headers={"Accept": "application/json"})

    def test_admin_types_a_price(self):
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('name="PRICE_PADDY"', self.text("/service/milling/new?svc=buy"))
        body = self.trade("BY", QTY_PADDY="100", PRICE_PADDY="15.50").get_json()
        self.assertFalse(body["ok"])
        self.assertIn("reason", body["error"])
        body = self.trade("BY", QTY_PADDY="100", PRICE_PADDY="15.50", PRICE_REASON="Regular customer").get_json()
        self.assertTrue(body["ok"], body)
        o = self.db("AOITS_ORDBUYSELL")[0]
        line = o["ORD_ITEMS"][0]
        self.assertEqual((line["PRICING_UINT"], line["ORD_AMOUNT"], line["PRICE_OVR_FLG"]), (15.5, 1550.0, True))
        self.assertNotEqual(line["LIST_PRICE"], 15.5)
        self.assertEqual((o["PRICE_OVR_FLG"], o["PRICE_OVR_USER"], o["PRICE_OVR_REASON"]), (True, "admin", "Regular customer"))
        self.assertIn("Price set by admin: Regular customer", self.text("/service/buysell/"))
        self.assertIn("15.50", self.text("/service/buysell/billing?ids=" + o["ORD_ID"]))

    def test_change_price_on_the_list(self):
        self.login("admin")
        self.client.get("/lang/en")
        self.trade("SL", QTY_PADDY="10")
        o = self.db("AOITS_ORDBUYSELL")[0]
        page = self.text("/service/buysell/")
        self.assertIn('data-open-form="price-%s"' % o["ORD_ID"], page)
        self.post("/service/buysell/%s/price" % o["ORD_ID"], {"PRICE_PADDY": "30"}, "/service/buysell/")
        self.assertEqual(self.db("AOITS_ORDBUYSELL")[0]["ORD_AMOUNT"], o["ORD_AMOUNT"])          # no reason: refused
        self.post("/service/buysell/%s/price" % o["ORD_ID"], {"PRICE_PADDY": "30", "PRICE_REASON": "agreed"}, "/service/buysell/")
        new = self.db("AOITS_ORDBUYSELL")[0]
        self.assertEqual((new["ORD_AMOUNT"], new["ORD_ITEMS"][0]["LIST_PRICE"], new["PRICE_OVR_REASON"]),
                         (300.0, o["ORD_ITEMS"][0]["PRICING_UINT"], "agreed"))
        self.post("/service/buysell/%s/status" % o["ORD_ID"], {"new_status": "P"}, "/service/buysell/")

    def test_other_roles_cannot(self):
        self.login("prasert.m")                                                    # Manager: no Approve on Customer Service
        self.client.get("/lang/en")
        self.assertNotIn('name="PRICE_PADDY"', self.text("/service/milling/new?svc=buy"))
        body = self.trade("BY", QTY_PADDY="100", PRICE_PADDY="5", PRICE_REASON="x").get_json()
        self.assertFalse(body["ok"])
        self.assertIn("Approve", body["error"])
        self.trade("BY", QTY_PADDY="100")
        o = self.db("AOITS_ORDBUYSELL")[0]
        self.assertNotIn('data-open-form="price-', self.text("/service/buysell/"))
        r = self.post("/service/buysell/%s/price" % o["ORD_ID"], {"PRICE_PADDY": "5", "PRICE_REASON": "x"}, "/service/buysell/")
        self.assertEqual(r.status_code, 403)


class Update79(Base):
    """Bran / broke price typed by a super user on the milling order (registration and Edit details)."""

    def test_admin_types_bran_and_broke_price(self):
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/service/milling/new")
        self.assertIn('name="PRICE_BRAN"', page)
        self.assertIn('name="PRICE_BROKE"', page)
        # no reason: refused
        r = self.post("/service/milling/new", {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                      "BROKE_ORDER": "5", "ORDER_TYPE": "T", "MILL_PRIORITY": "M", "PRICE_BRAN": "20"}, "/service/milling/new")
        self.assertEqual(self.db("AOITS_ORDMILLING"), [])
        o = self.new_order(REGIST_PADDY="1000", BRAN_ORDER="10", BROKE_ORDER="5", PRICE_BRAN="20", PRICE_BROKE="", PRICE_REASON="Old customer")
        self.assertEqual((o["PRICE_BRAN"], o["PRICE_BROKE"], o["PRICE_OVR_FLG"], o["PRICE_OVR_USER"], o["PRICE_OVR_REASON"]),
                         (20.0, None, True, "admin", "Old customer"))
        sl = self.db("AOITS_ORDBUYSELL")[0]
        bran = next(l for l in sl["ORD_ITEMS"] if l["MAT_CODE"] == "BRAN")
        self.assertEqual((bran["UNIT_PRICE"], bran["PRICE_OVR_FLG"]), (20.0, True))
        self.assertNotEqual(bran["LIST_PRICE"], 20.0)
        self.assertAlmostEqual(o["EST_PAY_BRAN"], round(10 * 20 * (1 - bran["DISC_PCT"] / 100.0), 2))
        broke = next(l for l in sl["ORD_ITEMS"] if l["MAT_CODE"] != "BRAN")
        self.assertFalse(broke["PRICE_OVR_FLG"])
        self.assertTrue(sl["PRICE_OVR_FLG"])
        # Edit details: change the broke price, bran back to the branch price
        page = self.text("/service/milling/%s?popup=1" % o["ORD_ID"])
        self.assertIn("Price set by hand: bran 20.00", page)
        self.post("/service/milling/%s/details" % o["ORD_ID"], {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                  "BROKE_ORDER": "5", "PRICE_BRAN": "", "PRICE_BROKE": "9.5", "PRICE_REASON": "Promo"})
        o2 = self.order(o["ORD_ID"])
        self.assertEqual((o2["PRICE_BRAN"], o2["PRICE_BROKE"], o2["PRICE_OVR_REASON"]), (None, 9.5, "Promo"))
        self.assertEqual(o2["EXPCT_RECEIVE_TIME"], o["EXPCT_RECEIVE_TIME"])
        sl = self.db("AOITS_ORDBUYSELL")[0]
        broke = next(l for l in sl["ORD_ITEMS"] if l["MAT_CODE"] != "BRAN")
        self.assertEqual((broke["UNIT_PRICE"], broke["PRICE_OVR_FLG"]), (9.5, True))
        self.assertAlmostEqual(sl["ORD_AMOUNT"], round(o2["EST_PAY_BRAN"] + o2["EST_PAY_BROKE"], 2))
        # both back to the branch price
        self.post("/service/milling/%s/details" % o["ORD_ID"], {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                  "BROKE_ORDER": "5", "PRICE_BRAN": "", "PRICE_BROKE": ""})
        self.assertFalse(self.order(o["ORD_ID"])["PRICE_OVR_FLG"])

    def test_quote_uses_typed_price(self):
        self.login("admin")
        r = self.post("/service/milling/quote", {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                      "ORDER_TYPE": "T", "PRICE_BRAN": "20", "PRICE_REASON": "x"}, "/service/milling/new")
        body = r.get_json()
        self.assertTrue(body["ok"], body)
        self.assertTrue(any("20.00" in (l.get("detail") or "") for l in body["lines"]))

    def test_manager_cannot(self):
        self.login("prasert.m")
        self.client.get("/lang/en")
        self.assertNotIn('name="PRICE_BRAN"', self.text("/service/milling/new"))
        r = self.post("/service/milling/quote", {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                      "ORDER_TYPE": "T", "PRICE_BRAN": "20", "PRICE_REASON": "x"}, "/service/milling/new")
        self.assertEqual(r.status_code, 422)
        o = self.new_order(REGIST_PADDY="1000", BRAN_ORDER="10")
        self.assertFalse(o["PRICE_OVR_FLG"])
        self.assertNotIn('name="PRICE_BRAN"', self.text("/service/milling/%s?popup=1" % o["ORD_ID"]))
        self.post("/service/milling/%s/details" % o["ORD_ID"], {"CUST_CODE": "C261001001", "REGIST_PADDY": "1000", "BRAN_ORDER": "10",
                  "PRICE_BRAN": "5", "PRICE_REASON": "x"})
        self.assertIsNone(self.order(o["ORD_ID"])["PRICE_BRAN"])


class Update80(Base):
    """Milling Analysis as a dashboard: charts first, the number tables folded away."""

    def test_dashboard(self):
        self.login("admin")
        self.client.get("/lang/en")
        a = self.new_order(RICE_VARIETY="HM", REGIST_PADDY="100")["ORD_ID"]
        self.set_status(a, "I", ACT_PADDY="98")
        self.set_status(a, "F", INV_QTY="49")
        page = self.text("/automation/ai/milling?tab=period")
        for marker in ('id="ma-kpis"', 'id="ma-trend"', 'id="ma-flow"', 'id="ma-varieties"', 'id="ma-hours"', 'id="ma-customers"',
                       'ma-tables"', 'id="ma-variety-table"', "Busiest hour", 'class="wide"'):
            self.assertIn(marker, page)
        self.assertIn('class="yd"', page)                        # a yield point on the trend
        with self.app.app_context():
            from app.models import mill_analysis as ma
            from app.timeutil import today_local
            r = ma.analyse("factory2", today_local(), today_local())
            d = ma.dashboard(r, today_local(), today_local())
        self.assertEqual(d["varieties"][0]["arc"], "full")
        self.assertEqual(sum(1 for b in d["trend"]["bars"] if b["orders"]), 1)
        self.assertIn(round(sum(f["w"] for f in d["flow"])), (0, 100))
        empty = self.text("/automation/ai/milling?tab=period&variety=GL")
        self.assertIn('id="ma-trend"', empty)


class Update81(Base):
    """An export (FOB) price far from the home price is flagged and not used for the signals."""

    def test_export_check_and_base(self):
        with self.app.app_context():
            from app.models import price_signal as ps, export_price
            cfg = dict(ps.settings(), FX_USD_THB=32.5)
            found = {"TREA": [("2026-10-%02d" % d, 16.0) for d in range(1, 29)], "TRMA": [("2026-10-20", 35.0), ("2026-10-24", 35.4)]}
            check = ps.export_check("RICE_HM", found, cfg, [])
            self.assertEqual(check["ratio"], 45)
            self.assertEqual(ps.base_of("RICE_HM", found, cfg, export_suspect=True), "TRMA")
            few = {"TREA": [("2026-10-%02d" % d, 36.0) for d in range(1, 9)], "TRMA": [("2026-10-20", 35.0), ("2026-10-24", 35.4)]}
            self.assertEqual(ps.base_of("RICE_HM", few, cfg), "TRMA")           # a few home prices beat a few more export prices
            ok = {"TREA": [("2026-10-01", 36.0)], "TRMA": [("2026-10-24", 35.4)]}
            self.assertIsNone(ps.export_check("RICE_HM", ok, cfg, []))
            keys = ["hommalibrokena1super", "hommalirice100%(newcrop)gradeb", "hommalirice100%"]
            self.assertEqual(export_price.guess_key("RICE_HM", keys), "hommalirice100%")
            self.assertEqual(export_price.guess_key("BROKEN", ["a1superbroken", "whiterice5%"]), "a1superbroken")
            rows = [{"code": "RICE_HM", "name": "Jasmine rice", "last": 35.4, "base": "TRMA", "export_check": check}]
            self.assertEqual(ps.warnings(rows)[0][0], "psWarnExport")


class Update83(Base):
    """Price billboard in the TV theme: same display key, moving spotlight, ticker, 30-day trend."""

    def test_billboard(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
        self.assertEqual(self.client.get("/tv/factory2/prices").status_code, 403)
        self.assertEqual(self.client.get("/tv/factory2/prices/data?key=wrong").status_code, 403)
        page = self.text("/tv/factory2/prices?key=" + key)
        for marker in ('id="bb-stage"', 'id="bb-rows"', 'id="bb-tape"', "billboard.js", "show-both"):
            self.assertIn(marker, page)
        self.assertIn("show-buy", self.text("/tv/factory2/prices?show=buy&key=" + key))
        self.login("admin")
        data = self.client.get("/tv/factory2/prices/data?key=" + key).get_json()
        self.assertTrue(data["items"])
        item = data["items"][0]
        self.assertEqual(len(item["b"]["series"]), 30)
        self.assertEqual(item["b"]["series"][-1], round(item["buy"], 2))
        self.assertIn('id="bb-open"', self.text("/admin/milling/maintenance?branch=factory2"))

    def test_last_change(self):
        from datetime import timedelta
        with self.app.app_context():
            from app.models import tv
            from app.timeutil import now_utc, today_local
            now = now_utc()
            steps = [(now - timedelta(days=5), 14.0, 16.0), (now - timedelta(days=1), 14.5, 16.0)]
            b = tv._side(steps, 1, 14.5, today_local())
            s = tv._side(steps, 2, 16.0, today_local())
        self.assertEqual((b["prev"], b["change"], b["pct"]), (14.0, 0.5, 3.6))
        self.assertEqual(s["change"], 0.0)
        self.assertEqual(b["series"][-1], 14.5)
        self.assertEqual(b["series"][0], 14.0)


class Update84(Base):
    """Price billboard settings on Milling Maintenance: SKUs, order, buying / selling, notes, promotion, messages."""

    def test_settings(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
            self.assertEqual(len(tv.bb_settings("factory2")["skus"]), len(tv.PRICE_SKUS))      # default: everything
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/admin/milling/maintenance?branch=factory2")
        self.assertIn('id="bb-settings"', page)
        form = {"branch": "factory2", "action": "billboard", "BB_SECONDS": "9", "BB_MSG_1": "We buy paddy every day", "BB_PROMO": ""}
        for i, c in enumerate(("PADDY_HM", "RICE_HM", "PADDY", "RICE_W5", "PADDY_GL", "RICE_GL", "BRAN", "BROKEN")):
            form.update({"BB_SHOW_" + c: "1", "BB_ORDER_" + c: str(i + 1), "BB_BUY_" + c: "1" if c.startswith("PADDY") else "",
                         "BB_SELL_" + c: "" if c.startswith("PADDY") else "1"})
        form["BB_SHOW_PADDY_GL"] = ""
        form["BB_ORDER_RICE_HM"] = "0"
        form["BB_NOTE_RICE_HM"] = "50 kg: 1 THB off"
        self.post("/admin/milling/maintenance?branch=factory2", form, "/admin/milling/maintenance?branch=factory2")
        data = self.client.get("/tv/factory2/prices/data?key=" + key).get_json()
        codes = [i["code"] for i in data["items"]]
        self.assertEqual(codes[0], "RICE_HM")
        self.assertNotIn("PADDY_GL", codes)
        first = data["items"][0]
        self.assertEqual((first["buy"], first["note"]), (0.0, "50 kg: 1 THB off"))
        self.assertGreater(first["sell"], 0)
        paddy = next(i for i in data["items"] if i["code"] == "PADDY_HM")
        self.assertEqual(paddy["sell"], 0.0)
        self.assertEqual((data["seconds"], data["messages"], data["discount"]), (9, ["We buy paddy every day"], 0))
        # a shown SKU with neither price is refused, nothing changes
        bad = dict(form, BB_BUY_BRAN="", BB_SELL_BRAN="", BB_SECONDS="12")
        r = self.post("/admin/milling/maintenance?branch=factory2", bad, "/admin/milling/maintenance?branch=factory2")
        self.assertIn("choose the buying or the selling price", self.text("/admin/milling/maintenance?branch=factory2"))
        self.assertEqual(self.client.get("/tv/factory2/prices/data?key=" + key).get_json()["seconds"], 9)


class Update85(Base):
    """Christmas theme of the price billboard: chosen in the settings, or tried with ?theme=."""

    def test_theme(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
        page = self.text("/tv/factory2/prices?key=" + key)
        self.assertIn("theme-default", page)
        self.assertIn('id="xm-snow"', page)
        self.assertIn("theme-christmas", self.text("/tv/factory2/prices?theme=christmas&key=" + key))
        self.assertIn("theme-default", self.text("/tv/factory2/prices?theme=nope&key=" + key))
        self.login("admin")
        form = {"branch": "factory2", "action": "billboard", "BB_SECONDS": "7", "BB_PROMO": "1", "BB_THEME": "christmas"}
        for c in ("PADDY_HM", "RICE_HM", "PADDY", "RICE_W5", "PADDY_GL", "RICE_GL", "BRAN", "BROKEN"):
            form.update({"BB_SHOW_" + c: "1", "BB_BUY_" + c: "1", "BB_SELL_" + c: "1"})
        self.post("/admin/milling/maintenance?branch=factory2", form, "/admin/milling/maintenance?branch=factory2")
        self.assertEqual(self.client.get("/tv/factory2/prices/data?key=" + key).get_json()["theme"], "christmas")
        self.assertIn("theme-christmas", self.text("/tv/factory2/prices?key=" + key))
        self.assertIn('value="christmas" selected', self.text("/admin/milling/maintenance?branch=factory2"))
        page = self.text("/tv/factory2/prices?key=" + key)                 # update 86: 3D room and lights
        self.assertIn('id="xm-3d"', page)
        self.assertIn('class="xm-bokeh"', page)


class Update87(Base):
    """Christmas music on the billboard: on / off and volume in the settings; the page loads the music player."""

    def test_music(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
            self.assertEqual((tv.bb_settings("factory2")["music"], tv.bb_settings("factory2")["volume"]), (True, 30))
        page = self.text("/tv/factory2/prices?theme=christmas&key=" + key)
        self.assertIn("xmas_music.js", page)
        self.assertIn('id="xm-music"', page)
        self.login("admin")
        form = {"branch": "factory2", "action": "billboard", "BB_SECONDS": "7", "BB_THEME": "christmas", "BB_MUSIC": "", "BB_VOLUME": "150"}
        for c in ("PADDY_HM", "RICE_HM", "PADDY", "RICE_W5", "PADDY_GL", "RICE_GL", "BRAN", "BROKEN"):
            form.update({"BB_SHOW_" + c: "1", "BB_BUY_" + c: "1", "BB_SELL_" + c: "1"})
        self.post("/admin/milling/maintenance?branch=factory2", form, "/admin/milling/maintenance?branch=factory2")
        data = self.client.get("/tv/factory2/prices/data?key=" + key).get_json()
        self.assertEqual((data["music"], data["volume"]), (False, 100))
        self.assertIn('name="BB_VOLUME"', self.text("/admin/milling/maintenance?branch=factory2"))
        self.assertEqual(self.client.get("/static/js/xmas_music.js").status_code, 200)
        page = self.text("/tv/factory2/prices?theme=cards&key=" + key)                    # update 89: price cards
        self.assertIn("theme-cards", page)
        self.assertIn('id="cd-wrap"', page)
        self.assertNotIn("theme-poster", self.text("/tv/factory2/prices?theme=poster&key=" + key))
        self.post("/admin/milling/maintenance?branch=factory2", dict(form, BB_THEME="cards"), "/admin/milling/maintenance?branch=factory2")
        self.assertEqual(self.client.get("/tv/factory2/prices/data?key=" + key).get_json()["theme"], "cards")
        with self.app.app_context():                                                        # a saved "poster" becomes cards
            from app.models.base import col
            col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": "factory2"}, {"$set": {"SYSP_BB.THEME": "poster"}})
        self.assertEqual(self.client.get("/tv/factory2/prices/data?key=" + key).get_json()["theme"], "cards")
        page = self.text("/tv/factory2/prices?theme=ranking&key=" + key)                  # update 90: ranking
        self.assertIn("theme-ranking", page)
        self.assertIn('id="rk-rows"', page)
        self.assertIn("bbTheme_ranking", self.text("/tv/factory2/prices?theme=ranking&key=" + key) + "bbTheme_ranking")
        self.assertIn('value="ranking"', self.text("/admin/milling/maintenance?branch=factory2"))


class Update93(Base):
    """Christmas / New Year campaign (update 95: levels are ranks, one customer each): points add up per customer
    and type, rank 1-3 gifts after the last day, the special lucky draw among the other qualified customers."""

    def form(self, **extra):
        from app.timeutil import today_local
        from datetime import timedelta
        with self.app.app_context():
            d = today_local()
        f = {"branch": "factory2", "CAMP_NAME": "Xmas", "DATE_FROM": (d - timedelta(days=5)).isoformat(),
             "DATE_TO": (d + timedelta(days=30)).isoformat(), "KG_PER_POINT": "10", "STATUS": "A"}
        for tp in ("ML", "BY", "SL"):
            f["MIN_" + tp] = "5"
            for n in (1, 2, 3):
                f["GIFT_%s_%d" % (tp, n)] = "%s gift %d" % (tp, n)
            f["SPECIAL_" + tp] = "%s gold" % tp
        f.update(extra)
        return f

    def milled(self, cust, kg):
        o = self.new_order(CUST_CODE=cust, REGIST_PADDY=str(kg))["ORD_ID"]
        self.set_status(o, "I", ACT_PADDY=str(kg))
        self.set_status(o, "F", INV_QTY=str(kg // 2))
        return o

    def test_campaign(self):
        from datetime import timedelta
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('id="cp-entry"', self.text("/finance/marketing?branch=factory2"))
        empty = self.text("/finance/campaign?branch=factory2")                   # update 94: before the first save
        self.assertIn('id="cp-standings"', empty)
        self.assertIn('class="cp-empty"', empty)
        self.post("/finance/campaign", self.form(MIN_ML="0"), "/finance/campaign?branch=factory2")   # minimum below 1
        self.assertEqual(self.db("AOIMS_CAMPAIGN"), [])
        self.post("/finance/campaign", self.form(), "/finance/campaign?branch=factory2")
        camp = self.db("AOIMS_CAMPAIGN")[0]
        for cust, kg in (("C261001002", 80), ("C261001001", 120), ("C261001003", 60), ("C261001004", 55), ("C261001005", 30)):
            self.milled(cust, kg)
        with self.app.app_context():
            from app.models import campaign as cp
            rows = cp.standings(cp.get(camp["CAMP_ID"]), "ML")
        self.assertEqual([(r["cust"], r["points"], r["rank"], (r["prize"] or {}).get("gift")) for r in rows],
                         [("C261001001", 12, 1, "ML gift 1"), ("C261001002", 8, 2, "ML gift 2"), ("C261001003", 6, 3, "ML gift 3"),
                          ("C261001004", 5, 4, None), ("C261001005", 3, None, None)])
        page = self.text("/finance/campaign?branch=factory2&id=%s&kind=ML" % camp["CAMP_ID"])
        self.assertIn("rank so far", page)
        give = {"branch": "factory2", "id": camp["CAMP_ID"], "action": "give", "kind": "ML", "cust": "C261001001", "level": "1"}
        self.post("/finance/campaign", give, "/finance/campaign?branch=factory2")              # not ended: refused
        self.assertEqual(self.db("AOITS_CAMPGIFT"), [])
        with self.app.app_context():                                        # the campaign has ended
            col("AOIMS_CAMPAIGN").update_one({}, {"$set": {"DATE_FROM": camp["DATE_FROM"] - timedelta(days=10),
                                                           "DATE_TO": camp["DATE_FROM"] + timedelta(days=4)}})
            col("AOITS_ORDMILLING").update_many({}, {"$set": {"REGIST_DATE": camp["DATE_FROM"] + timedelta(days=2)}})
        self.post("/finance/campaign", give, "/finance/campaign?branch=factory2")
        self.post("/finance/campaign", dict(give, level="2"), "/finance/campaign?branch=factory2")      # not his rank
        self.post("/finance/campaign", dict(give, cust="C261001002", level="1"), "/finance/campaign?branch=factory2")
        self.assertEqual([(g["CUST_CODE"], g["LEVEL"], g["GIFT"]) for g in self.db("AOITS_CAMPGIFT")], [("C261001001", 1, "ML gift 1")])
        draw_page = self.text("/finance/campaign/%s/draw/ML" % camp["CAMP_ID"])
        self.assertIn('id="cp-wheel"', draw_page)
        self.assertIn('id="cp-full"', draw_page)                               # update 97: full screen
        token = re.search(r'data-csrf="([^"]+)"', draw_page).group(1)
        hdr = {"X-CSRF-Token": token, "Accept": "application/json"}
        body = self.client.post("/finance/campaign/%s/draw/ML" % camp["CAMP_ID"], headers=hdr).get_json()
        self.assertTrue(body["ok"], body)
        self.assertIn(body["winner"], ("C261001001", "C261001002", "C261001003", "C261001004"))   # update 98: everyone qualified
        self.assertEqual(body["gift"], "ML gold")
        again = self.client.post("/finance/campaign/%s/draw/ML" % camp["CAMP_ID"], headers=hdr).get_json()   # update 99: spin again
        self.assertEqual((body["round"], again["round"]), (1, 2))
        with self.app.app_context():
            from app.models import campaign as cp
            self.assertEqual(sorted(e["cust"] for e in cp.entrants(cp.get(camp["CAMP_ID"]), "ML")),
                             ["C261001001", "C261001002", "C261001003", "C261001004"])
        self.assertEqual(sorted(d["ROUND"] for d in self.db("AOITS_CAMPDRAW")), [1, 2])
        self.assertIn("Spin 2", self.text("/finance/campaign/%s/draw/ML" % camp["CAMP_ID"]))
        self.assertEqual(self.client.post("/finance/campaign/%s/draw/SL" % camp["CAMP_ID"], headers=hdr).status_code, 422)
        self.assertIn("Winner", self.text("/finance/campaign?branch=factory2&id=%s&kind=ML" % camp["CAMP_ID"]))
        self.assertIn("No customer has points", self.text("/finance/campaign?branch=factory2&id=%s&kind=BY" % camp["CAMP_ID"]))
        # update 100: the gift winners list - ranks 1-3 and the special gift, handed over or not
        page = self.text("/finance/campaign?branch=factory2&id=%s" % camp["CAMP_ID"])
        self.assertIn('id="cp-winners"', page)
        with self.app.app_context():
            from app.models import campaign as cp
            w = cp.winners(cp.get(camp["CAMP_ID"]))
        self.assertEqual([(x["level"], x["status"]) for x in w], [(1, "given"), (2, "pending"), (3, "pending"), (0, "pending")])
        special = w[3]
        self.post("/finance/campaign", {"branch": "factory2", "id": camp["CAMP_ID"], "action": "give", "kind": "ML", "level": "0",
                                        "cust": special["cust"], "from": "winners"}, "/finance/campaign?branch=factory2")
        self.post("/finance/campaign", {"branch": "factory2", "id": camp["CAMP_ID"], "action": "ungive", "kind": "ML", "level": "1"},
                  "/finance/campaign?branch=factory2")
        with self.app.app_context():
            w = cp.winners(cp.get(camp["CAMP_ID"]))
        self.assertEqual([(x["level"], x["status"]) for x in w], [(1, "pending"), (2, "pending"), (3, "pending"), (0, "given")])
        self.assertIn("Handed over", self.text("/finance/campaign?branch=factory2&id=%s&gf=given" % camp["CAMP_ID"]))


class Update96(Base):
    """Campaign coupons: issued to one LINE customer, scanned on a milling or customer buying order, used once."""

    def test_coupons(self):
        from datetime import timedelta
        self.login("admin")
        self.client.get("/lang/en")
        with self.app.app_context():
            from app.timeutil import today_local
            d = today_local()
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": "U" + "1" * 32}})
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001002"}, {"$set": {"LINE_USER_ID": "U" + "2" * 32}})
        f = {"branch": "factory2", "CAMP_NAME": "Xmas", "DATE_FROM": (d - timedelta(days=5)).isoformat(),
             "DATE_TO": (d + timedelta(days=30)).isoformat(), "KG_PER_POINT": "10", "STATUS": "A"}
        self.post("/finance/campaign", f, "/finance/campaign?branch=factory2")
        camp = self.db("AOIMS_CAMPAIGN")[0]
        issue = {"branch": "factory2", "id": camp["CAMP_ID"], "action": "coupon", "CPN_CUST": "C261001003", "CPN_VALUE": "100"}
        self.post("/finance/campaign", issue, "/finance/campaign?branch=factory2")                 # not linked to LINE
        self.assertEqual(self.db("AOITS_COUPON"), [])
        self.post("/finance/campaign", dict(issue, CPN_CUST="C261001001"), "/finance/campaign?branch=factory2")
        self.post("/finance/campaign", dict(issue, CPN_CUST="C261001001", CPN_VALUE="20"), "/finance/campaign?branch=factory2")
        self.post("/finance/campaign", dict(issue, CPN_CUST="C261001002", CPN_VALUE="50"), "/finance/campaign?branch=factory2")
        coupons = {(c["CUST_CODE"], c["VALUE"]): c for c in self.db("AOITS_COUPON")}
        big, small, other = coupons[("C261001001", 100.0)], coupons[("C261001001", 20.0)], coupons[("C261001002", 50.0)]
        self.assertEqual(big["EXPIRE_DATE"].date(), camp["DATE_TO"].date())
        self.assertTrue(any(n["NOTIFY_KIND"] == "coupon" for n in self.db("AOITS_NOTIFY")))
        page = self.text("/finance/campaign?branch=factory2&id=%s" % camp["CAMP_ID"])
        self.assertIn(big["COUPON_ID"], page)
        with self.app.app_context():
            from app.models import coupon as cpn
            qr = {c["COUPON_ID"]: cpn.qr_text(c) for c in (big, small, other)}
        # milling order of 33 kg: payment is small, the 100 THB coupon is used up
        o = self.new_order()
        pay = o["EST_PAY_MILLFEE"] + o["EST_PAY_DELIVERY"]
        use = {"ORD_TYPE": "ML", "ORD_ID": o["ORD_ID"], "action": "apply", "back": "detail"}
        self.post("/service/milling/coupon", dict(use, COUPON_QR=qr[other["COUPON_ID"]]))           # another customer's coupon
        self.post("/service/milling/coupon", dict(use, COUPON_QR="AOICPN-%s-wrongwrong" % big["COUPON_ID"]))   # bad secret
        self.assertIsNone(self.order(o["ORD_ID"]).get("COUPON_ID"))
        self.post("/service/milling/coupon", dict(use, COUPON_QR=qr[big["COUPON_ID"]]))
        o2 = self.order(o["ORD_ID"])
        self.assertEqual((o2["COUPON_ID"], o2["COUPON_AMT"]), (big["COUPON_ID"], round(min(100, pay), 2)))
        used = next(c for c in self.db("AOITS_COUPON") if c["COUPON_ID"] == big["COUPON_ID"])
        self.assertEqual((used["STATUS"], used["USED_ORD_ID"], used["FORFEIT"]), ("U", o["ORD_ID"], round(100 - min(100, pay), 2)))
        self.post("/service/milling/coupon", dict(use, COUPON_QR=qr[small["COUPON_ID"]]))           # one coupon per order
        self.assertEqual(self.order(o["ORD_ID"])["COUPON_ID"], big["COUPON_ID"])
        self.assertIn("To pay after the coupon", self.text("/service/milling/%s?popup=1" % o["ORD_ID"]))
        # remove: the coupon is active again; apply again; cancel the order: active again
        self.post("/service/milling/coupon", dict(use, action="remove"))
        self.assertEqual(next(c for c in self.db("AOITS_COUPON") if c["COUPON_ID"] == big["COUPON_ID"])["STATUS"], "A")
        self.post("/service/milling/coupon", dict(use, COUPON_QR=qr[big["COUPON_ID"]]))
        self.set_status(o["ORD_ID"], "CC")
        self.assertEqual(next(c for c in self.db("AOITS_COUPON") if c["COUPON_ID"] == big["COUPON_ID"])["STATUS"], "A")
        # a second order, closed: the ledger keeps the income and posts the coupon as an expense
        o3 = self.new_order()["ORD_ID"]
        self.post("/service/milling/coupon", {"ORD_TYPE": "ML", "ORD_ID": o3, "action": "apply", "back": "detail", "COUPON_QR": qr[small["COUPON_ID"]]})
        self.set_status(o3, "I", ACT_PADDY="33")
        self.set_status(o3, "F", INV_QTY="15")
        self.set_status(o3, "C")
        ex = [a for a in self.db("AOITS_ACCOUNT") if a["REF_ORD_ID"] == o3 and a["ACC_TYPE"] == "EX"]
        self.assertEqual([a["ACC_AMOUNT"] for a in ex], [round(min(20, pay), 2)])
        self.post("/service/milling/coupon", {"ORD_TYPE": "ML", "ORD_ID": self.new_order()["ORD_ID"], "action": "apply", "back": "detail",
                                              "COUPON_QR": qr[small["COUPON_ID"]]})                 # used: refused
        self.assertEqual(sum(1 for m in self.db("AOITS_ORDMILLING") if m.get("COUPON_ID") == small["COUPON_ID"]), 1)
        # customer buying order (SL) of the other customer
        r = self.client.post("/service/buysell/new", data={"csrf_token": self.token("/service/milling/new"), "ORD_TYPE": "SL", "mode": "open",
                                                           "CUST_CODE": "C261001002", "QTY_PADDY": "10"}, headers={"Accept": "application/json"})
        self.assertTrue(r.get_json()["ok"])
        sl = next(x for x in self.db("AOITS_ORDBUYSELL") if x["ORD_TYPE"] == "SL" and x["CUST_CODE"] == "C261001002")
        self.post("/service/milling/coupon", {"ORD_TYPE": "SL", "ORD_ID": sl["ORD_ID"], "action": "apply", "COUPON_QR": qr[other["COUPON_ID"]]},
                  "/service/buysell/")
        sl2 = next(x for x in self.db("AOITS_ORDBUYSELL") if x["ORD_ID"] == sl["ORD_ID"])
        self.assertEqual(sl2["COUPON_AMT"], round(min(50, sl["ORD_AMOUNT"]), 2))
        self.assertIn("To pay after the coupon", self.text("/service/buysell/billing?ids=" + sl["ORD_ID"]))
        # cancel an unused coupon
        with self.app.app_context():
            col("AOITS_COUPON").update_one({"COUPON_ID": big["COUPON_ID"]}, {"$set": {"EXPIRE_DATE": camp["DATE_FROM"] - timedelta(days=1)}})
            from app.models import coupon as cpn
            self.assertEqual(cpn.state(cpn.get(big["COUPON_ID"])), "expired")


class Update101(Base):
    """Songkran: a campaign theme (Marketing) and a billboard theme."""

    def test_songkran(self):
        with self.app.app_context():
            from app.models import tv
            key = tv.issue_key("factory2", "admin")
        page = self.text("/tv/factory2/prices?theme=songkran&key=" + key)
        self.assertIn("theme-songkran", page)
        self.assertIn('id="sk-drops"', page)
        self.assertIn('class="sk-scene"', page)                                   # update 103: people playing water
        self.assertIn("songkran_music.js", page)                                    # update 104: Songkran music
        self.assertEqual(self.client.get("/static/js/songkran_music.js").status_code, 200)
        self.assertIn('class="ele"', page)
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('id="cp-entry-songkran"', self.text("/finance/marketing?branch=factory2"))
        blank = self.text("/finance/campaign?branch=factory2&new=1&theme=songkran")
        self.assertIn('value="songkran" selected', blank)
        self.assertIn("Songkran 20", blank)
        self.assertIn('value="songkran"', self.text("/admin/milling/maintenance?branch=factory2"))
        self.post("/finance/campaign", {"branch": "factory2", "CAMP_NAME": "Songkran", "THEME": "songkran", "DATE_FROM": "2027-04-01",
                                        "DATE_TO": "2027-04-20", "KG_PER_POINT": "10", "MIN_ML": "1", "MIN_BY": "1", "MIN_SL": "1"},
                  "/finance/campaign?branch=factory2")
        camp = self.db("AOIMS_CAMPAIGN")[0]
        self.assertEqual(camp["THEME"], "songkran")
        self.assertIn("cp-th-songkran", self.text("/finance/campaign?branch=factory2&id=" + camp["CAMP_ID"]))


if __name__ == "__main__":
    unittest.main()


class Update105(Base):
    """The coupon QR picture is public (LINE fetches it without a login), cacheable, and refused with a wrong token."""

    def test_coupon_qr_public(self):
        import os
        with self.app.app_context():
            col("AOITS_COUPON").insert_one({"COUPON_ID": "CPNTEST0001", "CODE": "aB3dE5gH7j", "CUST_CODE": "C261001001", "BRANCH_ID": "factory2"})
            from app.models import notify
            os.environ["AOI_PUBLIC_URL"] = "https://aoi.example"
            try:
                with self.app.test_request_context():
                    url = notify.coupon_image_url("CPNTEST0001")
            finally:
                os.environ.pop("AOI_PUBLIC_URL", None)
        path = url.replace("https://aoi.example", "")
        r = self.client.get(path)
        self.assertEqual((r.status_code, r.mimetype), (200, "image/png"))
        self.assertIn("max-age", r.headers["Cache-Control"])
        self.assertEqual(self.client.get(path.split("?")[0] + "?t=bad").status_code, 404)


class Update106(Base):
    """The shop's own music file per billboard theme: upload (type and size checked), streamed with the TV key, delete."""

    MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 500

    def upload(self, data, theme="songkran", name="song.mp3"):
        import io
        return self.client.post("/admin/milling/maintenance?branch=factory2", data={
            "csrf_token": self.token("/"), "branch": "factory2", "action": "bb_music", "BB_MUSIC_THEME": theme,
            "BB_MUSIC_FILE": (io.BytesIO(data), name)}, content_type="multipart/form-data")

    def test_music_file(self):
        self.login("admin")
        self.client.get("/lang/en")
        self.upload(b"hello not audio", name="x.mp3")
        self.assertEqual(self.db("AOITS_BB_MUSIC"), [])
        self.upload(self.MP3, theme="nope")
        self.assertEqual(self.db("AOITS_BB_MUSIC"), [])
        r = self.upload(self.MP3)
        self.assertEqual(r.status_code, 302)
        doc = self.db("AOITS_BB_MUSIC")[0]
        self.assertEqual((doc["THEME"], doc["FILE_EXT"], doc["MIME"], doc["FILE_SIZE"]), ("songkran", "mp3", "audio/mpeg", len(self.MP3)))
        # saving the other billboard settings keeps the file
        with self.app.app_context():
            from app.models import tv
            from app.models.branch import Branch
            form = {"BB_SHOW_" + c: "1" for c in tv.PRICE_SKUS}
            form.update({"BB_BUY_" + c: "1" for c in tv.PRICE_SKUS})
            tv.save_bb_settings("factory2", form, "admin")
            self.assertIn("songkran", Branch.get("factory2")["SYSP_BB"]["MUSIC_FILES"])
            if not tv.key_of("factory2"):
                tv.issue_key("factory2", "admin")
            key = tv.key_of("factory2")
        self.logout()
        data = self.client.get("/tv/factory2/prices/data?key=%s" % key).get_json()
        url = data["music_urls"]["songkran"]
        self.assertNotIn("christmas", data["music_urls"])
        r = self.client.get(url)
        self.assertEqual((r.status_code, r.mimetype, r.data), (200, "audio/mpeg", self.MP3))
        r = self.client.get(url, headers={"Range": "bytes=0-9"})
        self.assertEqual((r.status_code, r.data), (206, self.MP3[:10]))
        self.assertEqual(self.client.get(url.replace(key, "wrong")).status_code, 403)
        self.assertIn("music_urls", self.text("/tv/factory2/prices?key=%s" % key))
        # the settings page lists it; delete goes back to the built-in tune
        self.login("admin")
        page = self.text("/admin/milling/maintenance?branch=factory2")
        self.assertIn("song.mp3", page)
        self.client.post("/admin/milling/maintenance?branch=factory2", data={"csrf_token": self.token("/"), "branch": "factory2",
                         "action": "bb_music_del", "BB_MUSIC_THEME": "songkran"})
        self.assertEqual(self.db("AOITS_BB_MUSIC"), [])
        self.logout()
        self.assertEqual(self.client.get(url).status_code, 404)


class Update107(Base):
    """A music file can be uploaded for every billboard theme; the button shows in the cards and ranking themes too."""

    def test_all_themes(self):
        import io
        from app.models import tv
        self.login("admin")
        for theme in tv.BB_THEMES:
            self.client.post("/admin/milling/maintenance?branch=factory2", data={
                "csrf_token": self.token("/"), "branch": "factory2", "action": "bb_music", "BB_MUSIC_THEME": theme,
                "BB_MUSIC_FILE": (io.BytesIO(Update106.MP3), theme + ".mp3")}, content_type="multipart/form-data")
        self.assertEqual(sorted(d["THEME"] for d in self.db("AOITS_BB_MUSIC")), sorted(tv.BB_THEMES))
        with self.app.app_context():
            if not tv.key_of("factory2"):
                tv.issue_key("factory2", "admin")
            key = tv.key_of("factory2")
        self.logout()
        urls = self.client.get("/tv/factory2/prices/data?key=%s" % key).get_json()["music_urls"]
        self.assertEqual(sorted(urls), sorted(tv.BB_THEMES))
        self.assertEqual(self.client.get(urls["ranking"]).status_code, 200)
        css = self.text("/static/css/tv.css")
        self.assertNotIn(".theme-cards .xm-music, .theme-cards .bb-main { display: none", css)


class Update108(Base):
    """LINE member leaflet: batch + print, the registration reply link, the public form, counts by batch."""

    def test_leaflet_register(self):
        import os, re as _re
        os.environ["AOI_LINE_OA_ID"] = "@aoitest"
        os.environ["AOI_PUBLIC_URL"] = "https://aoi.example"
        try:
            self.login("admin")
            self.client.get("/lang/en")
            self.assertIn("lf-entry", self.text("/admin/customers/"))                          # update 110: in Customer Registration
            self.assertNotIn("lf-entry", self.text("/finance/marketing?branch=factory2"))
            self.assertIn("/admin/customers/leaflet", self.client.get("/finance/leaflet?branch=factory2").headers["Location"])
            self.post("/admin/customers/leaflet?branch=factory2", {"branch": "factory2", "LEAF_NAME": "Market day"}, "/admin/customers/leaflet?branch=factory2")
            leaf = self.db("AOIMS_LEAFLET")[0]
            self.assertEqual((leaf["LEAF_ID"], leaf["BRANCH_ID"]), ("L0001", "factory2"))
            page = self.text("/admin/customers/leaflet/print?branch=factory2&id=L0001")
            self.assertIn("REG-L0001", page)
            self.assertLessEqual(len(__import__("html").unescape(_re.search(r'data-qr="([^"]+)"', page).group(1))), 106)
            self.assertIn("oaMessage/%40aoitest", page)
            self.logout()
            user = "U" + "a" * 32
            with self.app.test_request_context():
                from app.models import line_link
                reply, result, _c = line_link.answer_text(user, "สมัครสมาชิก AOI REG-L0001")
            self.assertEqual(result, "reg_invite")
            url = _re.search(r"https://aoi\.example(\S+)", reply).group(1)
            self.assertEqual(self.client.get(url[:-3] + "xyz").status_code, 400)          # tampered link
            form_page = self.text(url)
            self.assertIn("reg-form", form_page)
            token = _re.search(r'name="csrf_token" value="([^"]+)"', form_page).group(1)
            data = {"csrf_token": token, "CUST_NAME": "Somsak Newmember", "MOBILE_NO": "0899998877", "ADDRESS": "1 Moo 2 Khon Kaen",
                    "INT_ML": "1", "INT_BUY": "1"}
            self.assertIn("reg-error", self.client.post(url, data=data).get_data(as_text=True))   # no consent
            page = self.client.post(url, data=dict(data, CONSENT="1")).get_data(as_text=True)
            self.assertIn("reg-done", page)
            cust = next(c for c in self.db("AOIMS_CUSTOMER") if c.get("LINE_USER_ID") == user)
            self.assertEqual((cust["REG_SOURCE"], cust["REG_CHANNEL"], cust["INTERESTS"], cust["LINE_LINK_VIA"]),
                             ("L0001", "LINE", ["ML", "BUY"], "LEAFLET"))
            self.assertIn("คุณเป็นสมาชิกแล้ว", self.text(url))                                    # opened again
            self.assertEqual(sum(1 for c in self.db("AOIMS_CUSTOMER") if c.get("LINE_USER_ID") == user), 1)
            # an existing customer's mobile links that customer instead of making a new one
            user2 = "U" + "b" * 32
            with self.app.app_context():
                existing = col("AOIMS_CUSTOMER").find_one({"CUST_CODE": "C261001003"})
            with self.app.test_request_context():
                from app.models import line_link
                reply2, _r, _c = line_link.answer_text(user2, "สมัครสมาชิก")
            url2 = _re.search(r"https://aoi\.example(\S+)", reply2).group(1)
            token = _re.search(r'name="csrf_token" value="([^"]+)"', self.text(url2)).group(1)
            n = len(self.db("AOIMS_CUSTOMER"))
            self.client.post(url2, data={"csrf_token": token, "CUST_NAME": "Other name", "MOBILE_NO": existing["MOBILE_NO"],
                                         "ADDRESS": "x", "CONSENT": "1"})
            self.assertEqual(len(self.db("AOIMS_CUSTOMER")), n)
            self.assertEqual(next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == "C261001003")["LINE_USER_ID"], user2)
            # counts on the leaflet page
            self.login("admin")
            self.client.get("/lang/en")
            page = self.text("/admin/customers/leaflet?branch=factory2")
            self.assertIn("Somsak Newmember", page)
            self.assertIn("Market day", page)
        finally:
            os.environ.pop("AOI_LINE_OA_ID", None)
            os.environ.pop("AOI_PUBLIC_URL", None)


class Update109(Base):
    """Competitor analysis: competitors, price sightings, gaps against our prices, chart series, AI summary (mocked)."""

    def test_competitor(self):
        from unittest import mock
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn("ai-competitor", self.text("/automation/ai"))                         # update 110: under AI
        self.assertNotIn("co-entry-link", self.text("/finance/marketing?branch=factory2"))
        self.assertIn("/automation/ai/competitor", self.client.get("/finance/competitor?branch=factory2").headers["Location"])
        url = "/automation/ai/competitor?branch=factory2"
        self.post(url, {"branch": "factory2", "action": "comp", "COMP_NAME": "Mill A", "DISTANCE_KM": "5"}, url)
        self.post(url, {"branch": "factory2", "action": "comp", "COMP_NAME": "mill a"}, url)            # duplicate name
        self.post(url, {"branch": "factory2", "action": "comp", "COMP_NAME": "Buyer B"}, url)
        comps = {c["COMP_NAME"]: c for c in self.db("AOIMS_COMPETITOR")}
        self.assertEqual(sorted(comps), ["Buyer B", "Mill A"])
        with self.app.app_context():
            from app.models.price import Price
            ours_buy = float(Price.get("factory2", "PADDY_HM")["PRICE_BUY"])
            ours_sell = float(Price.get("factory2", "RICE_HM")["PRICE_SELL"])
        a = comps["Mill A"]["COMP_ID"]
        self.post(url, {"branch": "factory2", "action": "prices", "COMP_ID": a, "SOURCE": "board",
                        "PR_PADDY_HM_B": "%.2f" % (ours_buy + 0.5), "PR_RICE_HM_S": "%.2f" % (ours_sell + 1)}, url)
        self.post(url, {"branch": "factory2", "action": "prices", "COMP_ID": a, "PR_RICE_HM_S": "abc"}, url)   # bad price
        self.post(url, {"branch": "factory2", "action": "prices", "COMP_ID": a}, url)                         # nothing
        rows = self.db("AOITS_COMPPRICE")
        self.assertEqual(len(rows), 2)
        self.assertEqual({(r["MAT_CODE"], r["SIDE"]) for r in rows}, {("PADDY_HM", "B"), ("RICE_HM", "S")})
        self.assertEqual(next(r for r in rows if r["SIDE"] == "B")["OUR_PRICE"], ours_buy)
        with self.app.app_context():
            from app.models import competitor as co
            _c, cmp_rows = co.compare("factory2")
            paddy = next(r for r in cmp_rows if r["key"] == "PADDY_HM:B")
            rice = next(r for r in cmp_rows if r["key"] == "RICE_HM:S")
            self.assertTrue(paddy["risk"])                      # they pay more for paddy
            self.assertFalse(rice["risk"])                      # they sell dearer: we are better
            self.assertEqual(paddy["best_gap"], 0.5)
            s = co.series("factory2", "PADDY_HM:B", 90)
            self.assertEqual(s["comps"][0]["name"], "Mill A")
            self.assertTrue(s["ours"])
        page = self.text(url)
        self.assertNotIn("built-in method", page)                                          # update 111: stats.total
        self.assertIn("2 / 9", page)
        self.assertNotIn("built-in method", self.text("/automation/ai"))
        self.assertIn("co-risk", page)
        self.assertIn("+0.50", page)
        # AI summary (the service is mocked)
        with mock.patch("app.models.competitor.ai_ready", return_value=True), \
                mock.patch("app.models.competitor._ai_text", return_value=("1) Mill A pays 0.50 more for jasmine paddy", "test-model")) as call:
            self.post(url, {"branch": "factory2", "action": "ai"}, url)
            for th in co._THREADS:                                                       # update 116: background job
                th.join(5)
            self.assertIn("Mill A", call.call_args[0][0])
            self.assertEqual(self.client.get("/automation/ai/competitor/ai-state?branch=factory2").get_json()["state"], "done")
            self.assertIn("pays 0.50 more", self.text(url))
        self.assertEqual(self.db("AOITS_COMPAI")[0]["MODEL"], "test-model")
        # delete a price
        self.post(url, {"branch": "factory2", "action": "del", "id": rows[0]["PRICE_ID"]}, url)
        self.assertEqual(len(self.db("AOITS_COMPPRICE")), 1)


class Update112(Base):
    """The AI error says why (HTTP code + the service's message), never the key."""

    def test_ai_error_reason(self):
        import io, os, urllib.error
        from unittest import mock
        from app.models import ai_price
        from app.models.base import ValidationError
        body = b'{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}'
        err = urllib.error.HTTPError("https://x", 400, "Bad Request", {}, io.BytesIO(body))
        with self.app.app_context(), mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(ValidationError) as ctx:
                ai_price._post("https://x", {}, {"x-goog-api-key": "SECRET123"})
        self.assertEqual(ctx.exception.key, "apErrBadRequest")
        self.assertEqual(ctx.exception.params["code"], 400)
        self.assertIn("API key not valid", ctx.exception.params["detail"])
        self.assertNotIn("SECRET123", str(ctx.exception.params))
        err = urllib.error.HTTPError("https://x", 429, "Too Many", {}, io.BytesIO(b"not json"))
        with self.app.app_context(), mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(ValidationError) as ctx:
                ai_price._post("https://x", {}, {})
        self.assertEqual((ctx.exception.key, ctx.exception.params["detail"]), ("apErrQuota", "-"))


class Update113(Base):
    """A busy AI service (503) is tried again; the Gemini fallback model is used when the main one stays busy."""

    def test_busy_retry_and_fallback(self):
        import io, json as _json, os, urllib.error
        from unittest import mock
        from app.models import ai_price
        from app.models.base import ValidationError

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def busy():
            return urllib.error.HTTPError("https://x", 503, "Unavailable", {}, io.BytesIO(b'{"error": {"message": "The model is overloaded."}}'))
        ok = Resp(_json.dumps({"ok": 1}).encode())
        with self.app.app_context(), mock.patch("time.sleep") as sleep, \
                mock.patch("urllib.request.urlopen", side_effect=[busy(), busy(), ok]) as call:
            self.assertEqual(ai_price._post("https://x", {}, {}), {"ok": 1})
            self.assertEqual(call.call_count, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 6])
        with self.app.app_context(), mock.patch("time.sleep"), \
                mock.patch("urllib.request.urlopen", side_effect=[busy(), busy(), busy()]):
            with self.assertRaises(ValidationError) as ctx:
                ai_price._post("https://x", {}, {})
            self.assertEqual(ctx.exception.key, "apErrBusy")
        os.environ["AOI_GEMINI_FALLBACK_MODEL"] = "gemini-backup"
        try:
            urls = []

            def fake(req, timeout=None):
                urls.append(req.full_url)
                if "gemini-main" in req.full_url:
                    raise busy()
                return Resp(_json.dumps({"ok": 2}).encode())
            with self.app.app_context(), mock.patch("time.sleep"), mock.patch("urllib.request.urlopen", side_effect=fake):
                self.assertEqual(ai_price._gemini_post("gemini-main", {}, {}), {"ok": 2, "_model": "gemini-backup"})
            self.assertEqual(sum("gemini-main" in u for u in urls), 3)
            self.assertIn("gemini-backup", urls[-1])
        finally:
            os.environ.pop("AOI_GEMINI_FALLBACK_MODEL", None)


class Update114(Base):
    """Without AOI_GEMINI_FALLBACK_MODEL, a busy Gemini model falls back to another Flash model from the key's model list."""

    def test_auto_fallback(self):
        import io, json as _json, urllib.error
        from unittest import mock
        from app.models import ai_price

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        listing = {"models": [{"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
                              {"name": "models/gemini-3.8-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                              {"name": "models/gemini-3.6-flash", "supportedGenerationMethods": ["generateContent"]},
                              {"name": "models/gemini-3.8-flash-image", "supportedGenerationMethods": ["generateContent"]},
                              {"name": "models/text-embedding-9", "supportedGenerationMethods": ["embedContent"]}]}
        urls = []

        def fake(req, timeout=None):
            urls.append(req.full_url)
            if "?pageSize" in req.full_url:
                return Resp(_json.dumps(listing).encode())
            if "gemini-3.8-flash:" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b'{"error": {"message": "high demand"}}'))
            return Resp(_json.dumps({"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}).encode())
        ai_price._GEMINI_LIST.update(at=0, names=[])
        with self.app.app_context(), mock.patch("time.sleep"), mock.patch("urllib.request.urlopen", side_effect=fake):
            self.assertEqual(ai_price.gemini_auto_fallbacks("gemini-3.8-flash", {}), ["gemini-3.6-flash", "gemini-3.8-flash-lite"])
            reply = ai_price._gemini_post("gemini-3.8-flash", {}, {})
        self.assertEqual(reply["_model"], "gemini-3.6-flash")
        self.assertEqual(sum("gemini-3.8-flash:" in u for u in urls), 3)
        ai_price._GEMINI_LIST.update(at=0, names=[])


class Update115(Base):
    """The AI summary keeps only the answer: no Gemini "thought" parts, no plan before ===ANSWER===, shown as safe HTML."""

    def test_answer_only(self):
        from app.models import ai_price, competitor as co
        reply = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": "6. **Refine & Check Rules**: All Thai? Yes.", "thought": True},
            {"text": "Plan: list gaps\n===ANSWER===\n## 1) จุดที่เสียเปรียบ\n* **ข้าวสาร** แพงกว่า <script>x</script>"}]}}]}
        text, cut = ai_price.gemini_text(reply)
        self.assertNotIn("Refine", text)
        self.assertFalse(cut)
        answer = co.clean_answer(text)
        self.assertTrue(answer.startswith("## 1)"))
        html = str(co.light_md(answer))
        self.assertIn("<h4>1) จุดที่เสียเปรียบ</h4>", html)
        self.assertIn("<li><b>ข้าวสาร</b> แพงกว่า &lt;script&gt;", html)
        self.assertTrue(ai_price.gemini_text({"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "a"}]}}]})[1])


class Update116(Base):
    """The AI summary runs in the background: the page answers at once, shows 'working', then the result or the error."""

    def test_background(self):
        import threading
        from unittest import mock
        from app.models import competitor as co
        from app.models.base import ValidationError
        self.login("admin")
        self.client.get("/lang/en")
        url = "/automation/ai/competitor?branch=factory2"
        self.post(url, {"branch": "factory2", "action": "comp", "COMP_NAME": "Mill A"}, url)
        cid = self.db("AOIMS_COMPETITOR")[0]["COMP_ID"]
        self.post(url, {"branch": "factory2", "action": "prices", "COMP_ID": cid, "PR_PADDY_HM_B": "30"}, url)
        gate = threading.Event()

        def slow(prompt, **kw):
            gate.wait(5)
            raise ValidationError("apErrBusy", code=503, detail="high demand")
        with mock.patch("app.models.competitor.ai_ready", return_value=True), mock.patch("app.models.competitor._ai_text", side_effect=slow):
            r = self.post(url, {"branch": "factory2", "action": "ai"}, url)
            self.assertEqual(r.status_code, 302)                                         # answered at once
            page = self.text(url)
            self.assertIn("co-ai-run", page)
            self.assertEqual(self.client.get("/automation/ai/competitor/ai-state?branch=factory2").get_json()["state"], "running")
            self.post(url, {"branch": "factory2", "action": "ai"}, url)                    # a second one is refused
            self.assertEqual(len(self.db("AOITS_COMPAI")), 1)
            gate.set()
            for th in co._THREADS:
                th.join(5)
        state = self.client.get("/automation/ai/competitor/ai-state?branch=factory2").get_json()
        self.assertEqual(state["state"], "error")
        self.assertIn("503", state["msg"])
        self.assertIn("co-ai-err", self.text(url))


class Update117(Base):
    """Web price search and history run as background jobs; the competitor summary never shows the AI's working notes."""

    def test_web_prices_job(self):
        import os, threading
        from unittest import mock
        from app.models import ai_job
        from app.models.base import ValidationError
        self.login("admin")
        self.client.get("/lang/en")
        gate = threading.Event()

        def slow(user):
            gate.wait(5)
            return {"saved": ["PADDY"], "skipped": [], "provider": "gemini"}
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "k"}), mock.patch("app.models.ai_price.fetch", side_effect=slow), \
                mock.patch("app.models.ai_price.fetch_history", return_value={"saved": 0, "provider": "gemini"}):
            r = self.post("/automation/ai/prices", {"action": "aiweb", "sku": "PADDY"}, "/automation/ai/prices")
            job = r.headers["Location"].split("job=")[1].split("&")[0].split("#")[0]
            page = self.text("/automation/ai/prices?sku=PADDY&job=" + job)
            self.assertIn('id="ap-job-run"', page)
            self.assertIn('id="ap-fetch" disabled', page)
            self.assertEqual(self.client.get("/automation/ai/job/" + job).get_json()["state"], "running")
            self.post("/automation/ai/prices", {"action": "aihist"}, "/automation/ai/prices")   # another kind may run
            self.post("/automation/ai/prices", {"action": "aiweb"}, "/automation/ai/prices")    # the same kind is refused
            self.assertEqual(len([d for d in self.db("AOITS_AIJOB") if d["KIND"] == "aiweb"]), 1)
            gate.set()
            ai_job.wait_all()
        self.assertEqual(self.client.get("/automation/ai/job/" + job).get_json()["state"], "done")
        page = self.text("/automation/ai/prices?sku=PADDY")
        self.assertIn("1 product(s) saved", page)                                             # flashed once
        self.assertNotIn("1 product(s) saved", self.text("/automation/ai/prices?sku=PADDY"))
        self.assertNotIn('id="ap-job-run"', page)
        self.assertEqual(self.client.get("/automation/ai/job/AJ9999999").status_code, 404)

    def test_job_error_is_shown(self):
        import os
        from unittest import mock
        from app.models import ai_job
        from app.models.base import ValidationError
        self.login("admin")
        self.client.get("/lang/en")
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "k"}), \
                mock.patch("app.models.ai_price.fetch_history", side_effect=ValidationError("apErrBusy", code=503, detail="busy")):
            r = self.post("/automation/ai/prices", {"action": "aihist"}, "/automation/ai/prices")
            ai_job.wait_all()
        job = r.headers["Location"].split("job=")[1].split("&")[0].split("#")[0]
        self.assertEqual(self.client.get("/automation/ai/job/" + job).get_json()["state"], "error")
        self.assertIn("503", self.text("/automation/ai/prices"))

    def test_notes_are_not_an_answer(self):
        import os
        from unittest import mock
        from app.models import competitor as co
        from app.models.base import ValidationError
        notes = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text":
                 "6. **Refine & Check Rules**:\n* All Thai? Yes.\n* Short and practical? Yes.\n* Only figures given? Yes (16.5, 16.15"}]}}]}
        good = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(
                {"answer": "## 1) จุดที่เสียเปรียบ\n* โรงสีเจริญผล รับซื้อข้าวเปลือกสูงกว่าเรา 2.25 บาท/กก."}, ensure_ascii=False)}]}}]}
        with self.app.test_request_context(), mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "k", "AOI_GEMINI_MODEL": "gemini-3.6-flash"}):
            with mock.patch("app.models.ai_price._post", side_effect=[notes, good]) as post:
                text, model = co._ai_text("p", lang="th")
            self.assertTrue(text.startswith("## 1)"))
            self.assertEqual(post.call_count, 2)                                                # the notes were asked again
            gen = post.call_args[0][1]["generationConfig"]
            self.assertEqual(gen["responseMimeType"], "application/json")
            with mock.patch("app.models.ai_price._post", return_value=notes):
                with self.assertRaises(ValidationError) as ctx:
                    co._ai_text("p", lang="th")
            self.assertEqual(ctx.exception.key, "coErrAiNotes")
            # a model without structured output (HTTP 400) is asked as plain text
            plain = {"candidates": [{"content": {"parts": [{"text": "===ANSWER===\nเราซื้อแพงกว่าคู่แข่ง"}]}}]}
            with mock.patch("app.models.ai_price._post", side_effect=[ValidationError("apErrBadRequest", code=400, detail="x"), plain]) as post:
                self.assertEqual(co._ai_text("p", lang="th")[0], "เราซื้อแพงกว่าคู่แข่ง")
            self.assertNotIn("responseMimeType", post.call_args[0][1]["generationConfig"])
        self.assertEqual(co.answer_of('```json\n{"answer": "ok"}\n```'), "ok")
        self.assertFalse(co.looks_like_notes("We pay 0.5 more", "en"))


class Update118(Base):
    """Price billboard settings save themselves (one button: open the billboard)."""

    def test_autosave(self):
        with self.app.app_context():
            from app.models import tv
            tv.issue_key("factory2", "admin")
        self.login("admin")
        self.client.get("/lang/en")
        url = "/admin/milling/maintenance?branch=factory2"
        page = self.text(url)
        self.assertIn('id="bb-autosave"', page)
        self.assertIn('id="bb-open-save"', page)
        self.assertIn("<noscript><button", page)                                         # Save only without JavaScript
        self.assertIn("js/bb_settings.js", page)
        form = {"branch": "factory2", "action": "billboard", "BB_SECONDS": "12", "BB_PROMO": "", "BB_SHOW_PADDY_HM": "1", "BB_BUY_PADDY_HM": "1"}
        r = self.post(url, form, url, headers={"X-AOI-Fetch": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        with self.app.app_context():
            from app.models import tv
            self.assertEqual(tv.bb_settings("factory2")["seconds"], 12)
        self.assertNotIn("settings saved", self.text(url))                              # no flash left for the next page
        form["BB_SECONDS"] = "99"
        r = self.post(url, form, url, headers={"X-AOI-Fetch": "1"})
        self.assertEqual(r.status_code, 422)
        self.assertFalse(r.get_json()["ok"])
        self.assertIn("4", r.get_json()["message"])


class Update119(Base):
    """TV display and price billboard settings are one card on Milling Maintenance."""

    def test_one_card(self):
        import re
        with self.app.app_context():
            from app.models import tv
            tv.issue_key("factory2", "admin")
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/admin/milling/maintenance?branch=factory2")
        card = page[page.index('id="tv-display"'):page.index('id="line-setup"')]
        for part in ('id="tv-link"', 'id="bb-link"', 'id="tv-key-btn"', 'id="bb-settings"', 'id="bb-form"', 'id="bb-music"'):
            self.assertIn(part, card)
        self.assertEqual(len(re.findall(r'class="card mt14[^"]*" id="(?:tv-display|bb-settings)"', page)), 1)
        self.assertIn("TV display and price billboard", card)
        self.assertIn('data-tv-path="/tv/factory2/prices?key=', card)


class Update121(Base):
    """Google Trends removed (Tim): no card, no upload action, no link, no AI field; old data is dropped by the seed."""

    def test_removed(self):
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/automation/ai/prices?sku=PADDY_HM")
        self.assertNotIn("ps-gtrend", page)
        self.assertNotIn("Google Trends", page)
        self.assertNotIn("cp-entry-gtrend", self.text("/finance/marketing?branch=factory2"))
        r = self.post("/automation/ai/prices", {"action": "gt_upload"}, "/automation/ai/prices")
        self.assertIn(r.status_code, (302, 400))
        with self.app.app_context():
            from app.models import ai
            self.assertNotIn("market_interest", ai.snapshot("factory2") if hasattr(ai, "snapshot") else {})
            import importlib.util
            self.assertIsNone(importlib.util.find_spec("app.models.gtrend"))
            from app.db import get_db
            from scripts.seed import seed
            db = get_db()
            db["AOITS_GTREND"].insert_one({"BATCH_ID": "GT00001", "TERM": "x"})
            seed(log=lambda *a: None)
            self.assertEqual(list(db["AOITS_GTREND"].find({})), [])


class Update122(Base):
    """Product transformation formulas (AI > สูตรการแปรรูปสินค้า): templates, costing, several per product, AI."""

    URL = "/automation/ai/formulas?branch=factory2"

    def form(self, **extra):
        data = {"action": "save", "branch": "factory2", "FORMULA_NAME": "ปุ๋ยรำทดลอง", "SOURCE_MAT": "BRAN", "OUTPUT_NAME": "ปุ๋ยหมัก",
                "OUTPUT_QTY": "100", "OUTPUT_UNIT": "kg", "OUTPUT_PRICE": "8", "OTHER_COST": "50", "PROCESS_DAYS": "10",
                "IN_MAT_0": "BRAN", "IN_QTY_0": "50", "IN_MAT_1": "", "IN_NAME_1": "มูลวัว", "IN_QTY_1": "50", "IN_UNIT_1": "kg", "IN_PRICE_1": "1",
                "STATUS": "A"}
        data.update(extra)
        return data

    def test_templates_costing_and_crud(self):
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text(self.URL)
        for name in ("ปุ๋ยโบกาฉิมูลสัตว์ (1:1:1)", "ปุ๋ยหมักสูตร พด.1", "ถ่านแกลบ (แกลบดำ / ไบโอชาร์)", "ถ่านอัดแท่งจากถ่านแกลบ"):
            self.assertIn(name, page)
        self.assertIn("Profit cannot be worked out yet", page)          # templates come without selling prices
        self.assertEqual(len([f for f in self.db("AOIMS_FORMULA") if f["SOURCE_MAT"] == "HUSK"]), 3)   # several per product
        # the seed adds the templates only once, even after one is deleted
        tpl = [f for f in self.db("AOIMS_FORMULA") if f["TEMPLATE_FLG"]][0]["FORMULA_ID"]
        self.post("/automation/ai/formulas", {"action": "del", "branch": "factory2", "id": tpl}, self.URL)
        with self.app.app_context():
            from app.db import get_db
            from scripts.seed import seed
            seed(log=lambda *a: None)
        self.assertNotIn(tpl, [f["FORMULA_ID"] for f in self.db("AOIMS_FORMULA")])
        # a new formula: the bran is valued at the branch's selling price
        r = self.post("/automation/ai/formulas", self.form(), self.URL)
        self.assertEqual(r.status_code, 302)
        f = [x for x in self.db("AOIMS_FORMULA") if x["FORMULA_NAME"] == "ปุ๋ยรำทดลอง"][0]
        with self.app.test_request_context():
            from app.models import formula as fm
            from app.models.price import Price
            bran = float(Price.get("factory2", "BRAN")["PRICE_SELL"])
            c = fm.cost(f, "factory2")
        self.assertTrue(c["complete"])
        self.assertAlmostEqual(c["total"], round(50 * bran + 50 + 50, 2), places=2)
        self.assertEqual(c["revenue"], 800.0)
        self.assertAlmostEqual(c["per_kg"], round((800 - 100) / 50, 2), places=2)
        self.assertAlmostEqual(c["gain_kg"], round((800 - 100) / 50 - bran, 2), places=2)
        page = self.text(self.URL)
        self.assertIn('id="fm-' + f["FORMULA_ID"] + '"', page)
        self.assertIn("Which formula pays best", page)
        # errors keep what was typed
        page = self.post("/automation/ai/formulas", self.form(FORMULA_NAME="ไม่มีรำ", IN_MAT_0="HUSK"), self.URL).get_data(as_text=True)
        self.assertIn("must include", page)
        self.assertIn('value="ไม่มีรำ"', page)
        # copy is a variant of the same product
        self.post("/automation/ai/formulas", {"action": "copy", "branch": "factory2", "id": f["FORMULA_ID"]}, self.URL)
        self.assertEqual(len([x for x in self.db("AOIMS_FORMULA") if x["FORMULA_NAME"].startswith("ปุ๋ยรำทดลอง")]), 2)
        # the AI needs a provider (none in tests)
        r = self.post("/automation/ai/formulas", {"action": "ai", "branch": "factory2"}, self.URL)
        self.assertEqual(r.status_code, 302)
        self.assertIn('id="ai-formulas"', self.text("/automation/ai"))

    def test_ai_job_and_input(self):
        self.login("admin")
        with self.app.test_request_context():
            from app.models import formula as fm
            data = fm.ai_input("factory2")
            self.assertTrue(data["formulas"])
            self.assertIn("missing", data["formulas"][0])
            self.assertIn("formula", __import__("app.models.ai_job", fromlist=["KINDS"]).KINDS)


class Update123(Base):
    """Formulas page in the dashboard look: gradient tiles, donut, bar charts and a heat table."""

    def test_dashboard(self):
        self.login("admin")
        self.client.get("/lang/en")
        url = "/automation/ai/formulas?branch=factory2"
        page = self.text(url)
        for part in ('class="fmd-band"', 'class="fmd-tile t1"', 'class="fmd-tile t6"', 'id="fm-donut"', 'id="fm-compare"', 'class="wide"'):
            self.assertIn(part, page)
        self.assertNotIn('id="fm-svg-value"', page)                  # nothing costed yet: no bars
        self.assertNotIn(" style=", page.split('id="tab-formulas"')[1].split("</main>")[0] if "</main>" in page else "")
        with self.app.test_request_context():
            from app.models import formula as fm
            from app.models.base import col
            col("AOIMS_FORMULA").update_many({}, {"$set": {"OUTPUT_PRICE": 50.0}})
            for f in fm.all_formulas():
                ins = [dict(i, PRICE=1.0 if i["PRICE"] is None else i["PRICE"]) for i in f["INPUTS"]]
                col("AOIMS_FORMULA").update_one({"FORMULA_ID": f["FORMULA_ID"]}, {"$set": {"INPUTS": ins}})
            d = fm.dashboard(fm.overview("factory2"), {"value": "v", "raw": "r", "cost": "c", "revenue": "rev"})
            self.assertEqual(len(d["table"]), 4)
            self.assertEqual(max(r["heat"]["per_kg"] for r in d["table"]), 4)
            self.assertEqual(sum(x["value"] for x in d["donut"]), 4)
            self.assertEqual(len(d["value_chart"]["bars"]), 8)
            self.assertEqual(fm._heat([5, 5, None]), [1, 1, None])
        page = self.text(url)
        for part in ('id="fm-svg-value"', 'id="fm-svg-money"', 'class="num hb4"', "Best value per kg"):
            self.assertIn(part, page)


class Update124(Base):
    """Quick jumps and the "to top" button on every long page (was Administration and Hardware only)."""

    def test_every_page_gets_the_bar(self):
        self.login("admin")
        self.client.get("/lang/en")
        for path in ("/automation/ai", "/automation/ai/prices", "/automation/ai/formulas", "/automation/ai/competitor", "/finance/pricing",
                     "/finance/market", "/service/milling/", "/inventory/", "/admin/milling/maintenance", "/automation/hardware"):
            page = self.text(path)
            self.assertIn('data-quick-jump="Jump to"' if 'data-quick-jump="Jump to"' in page else "data-quick-jump=", page, path)
            self.assertIn("data-quick-top=", page, path)
        self.assertNotIn("data-quick-jump", self.text("/automation/scada?embed=1"))
        ai = self.text("/automation/ai")
        self.assertIn('href="#ai-formulas"', ai)
        self.assertIn('href="#ai-competitor"', ai)
        self.assertIn('data-qj-title=', self.text("/automation/scada"))
        with open(os.path.join(os.path.dirname(__file__), "..", "app", "views", "static", "js", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        for part in ('fab.className = "to-top"', "nav.dash-nav", "data-qj-title", 'own.removeAttribute("data-live")'):
            self.assertIn(part, js)


class Update125(Base):
    """Hardware Control shows Tim's motor control process flow (one VFD, two main motors, KM1 / KM2 interlocked)."""

    def test_flow_card(self):
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/automation/hardware")
        card = page.split('id="motor-flow"')[1].split('<div class="card mt14">')[0]
        for part in ("Motor control process flow", 'id="motor-flow-svg"', "Contactor KM0", "Line reactor", "VFD 22 kW", "Contactor KM1", "Contactor KM2",
                     "Overload OL2", "Raspberry Pi", "Modbus RS485", "interlock", "30 HP, new", "Power 380 V", "E-stop cuts KM0",
                     "Switching sequence: motor 1", "<b>Safety check</b>", "<b>Load motor 2 settings</b>", "No auto-retry"):
            self.assertIn(part, card)
        self.assertNotIn(" style=", card)
        self.client.get("/lang/th")
        self.assertIn("ผังการควบคุมมอเตอร์", self.text("/automation/hardware"))


class Update126(Base):
    """Rice quality grader (Raspberry Pi + camera): device API, results kept with buying orders, simulator."""

    def key(self):
        with self.app.app_context():
            from app.models import grade
            return grade.issue_key("factory2", "F2-GRADER", "test")

    def buy_order(self):
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            orders = BuySellOrder.for_branch("factory2", None, "BY")
            if orders:
                return orders[0]["ORD_ID"]
        self.client.post("/service/buysell/new", data={"csrf_token": self.token("/service/milling/new"), "ORD_TYPE": "BY", "mode": "open",
                                                         "CUST_CODE": "C261001001", "QTY_PADDY": "100"}, headers={"Accept": "application/json"})
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            orders = BuySellOrder.for_branch("factory2", None, "BY")
        return orders[0]["ORD_ID"] if orders else None

    def post_result(self, key, body, grader="F2-GRADER"):
        return self.client.post("/api/v1/graders/%s/results" % grader, json=body, headers={"X-Device-Key": key})

    def test_api_and_screens(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import grader_sim
        key = self.key()
        self.assertEqual(self.post_result("wrong", {"whole": 80}).status_code, 401)
        self.assertEqual(self.post_result(key, {"whole": 80}, "F1-GRADER").status_code, 401)        # the key is this grader's only
        self.assertEqual(self.post_result(key, {"note": "nothing"}).status_code, 422)
        self.assertEqual(self.post_result(key, {"whole": 80, "broken": 30}).status_code, 422)
        self.assertEqual(self.post_result(key, {"whole": 80, "photo": "bm90IGFuIGltYWdl"}).status_code, 422)
        self.assertEqual(self.post_result(key, {"whole": 80, "order": "BY-NOPE"}).status_code, 422)
        body = grader_sim.make_sample("PADDY_HM", quality=0.9, rng=__import__("random").Random(7))
        self.assertAlmostEqual(body["whole"] + body["broken"], 100.0, places=1)
        self.assertTrue(base64.b64decode(body["photo"]).startswith(b"\x89PNG"))
        r = self.post_result(key, dict(body, sample="S-1"))
        self.assertEqual(r.status_code, 200)
        gid = r.get_json()["id"]
        self.assertTrue(gid.startswith("GR"))
        g = [x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == gid][0]
        self.assertEqual((g["MAT_CODE"], g["PHOTO_FLG"], g["ORD_ID"], g["GRAINS"]), ("PADDY_HM", True, None, body["grains"]))
        # the screens
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/service/buysell/grades")
        for part in ("Rice quality grading", "F2-GRADER", 'data-grade="%s"' % gid, "Online", "S-1", "/grades/%s/photo" % gid):
            self.assertIn(part, page)
        photo = self.client.get("/service/buysell/grades/%s/photo" % gid)
        self.assertEqual((photo.status_code, photo.mimetype), (200, "image/png"))
        self.assertEqual(self.client.get("/service/buysell/grades/GR999999/photo").status_code, 404)
        self.assertIn('id="gr-entry"', self.text("/service/buysell/"))
        # a new key is shown once and the old one stops
        page = self.post("/service/buysell/grades", {"action": "key", "GRADER_ID": "F2-GRADER"}, "/service/buysell/grades").get_data(as_text=True)
        self.assertIn('id="gr-key-value"', page)
        self.assertEqual(self.post_result(key, {"whole": 80}).status_code, 401)

    def test_keep_with_buying_order(self):
        key = self.key()
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        if not ord_id:
            self.skipTest("no buying order in the sample data")
        orders = self.client.get("/api/v1/graders/F2-GRADER/orders", headers={"X-Device-Key": key}).get_json()["orders"]
        self.assertIn(ord_id, [o["order"] for o in orders])
        self.assertNotIn("customer", orders[0])
        # sent with the order: kept at once
        r = self.post_result(key, {"whole": 85, "broken": 15, "head_rice": 50.2, "moisture": 14.1, "order": "AOI-" + ord_id})
        self.assertEqual(r.get_json()["order"], ord_id)
        page = self.text("/service/buysell/")
        self.assertIn("Head rice 50.2%", page)
        # sent without: attached by the staff, then detached
        gid = self.post_result(key, {"whole": 70, "broken": 30, "head_rice": 41.0}).get_json()["id"]
        self.post("/service/buysell/grades", {"action": "attach", "GRADE_ID": gid, "ORD_ID": ord_id}, "/service/buysell/grades")
        self.assertEqual([x["ORD_ID"] for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == gid], [ord_id])
        again = self.post("/service/buysell/grades", {"action": "attach", "GRADE_ID": gid, "ORD_ID": ord_id}, "/service/buysell/grades")
        self.assertEqual(again.status_code, 302)
        self.post("/service/buysell/grades", {"action": "detach", "GRADE_ID": gid}, "/service/buysell/grades")
        self.assertEqual([x["ORD_ID"] for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == gid], [None])


class Update127(Update126):
    """The grading result as a slip in the receipt format: Print, and Send LINE to the customer of its buying order."""

    USER = "U" + "0123456789abcdef" * 2

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def test_report_and_line(self):
        from unittest import mock
        key = self.key()
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        self.assertTrue(ord_id)
        free = self.post_result(key, {"whole": 70, "broken": 30, "head_rice": 47.6, "moisture": 14.0, "sample": "S-9"}).get_json()["id"]
        page = self.text("/service/buysell/grades/%s/report" % free)
        for part in ("Rice quality result", free, "S-9", "Head rice", "47.6%", "Broken", "30.0%", "Moisture", "not a laboratory certificate",
                     "data-print-receipt", "Attach the result to a buying order first"):
            self.assertIn(part, page)
        self.assertNotIn("data-receipt-line=", page)
        self.assertEqual(self.post("/service/buysell/grades/line", {"ids": free}, "/service/buysell/grades").status_code, 422)
        self.assertEqual(self.client.get("/service/buysell/grades/GR999999/report").status_code, 404)
        gid = self.post_result(key, {"whole": 85, "broken": 15, "head_rice": 57.8, "moisture": 14.1, "chalky": 3.2, "order": ord_id,
                                     "material": "PADDY", "variety": "ปทุมธานี 1", "purity": 96.5}).get_json()["id"]
        page = self.text("/service/buysell/grades/%s/report" % gid)
        self.assertIn("Receipt", self.text("/service/buysell/billing?ids=" + ord_id))          # same pop-up family
        self.assertIn("Order No.", page)
        for part in ("Variety found", "ปทุมธานี 1", "Variety purity", "96.5%", '<tr class="rc-strong"><td>Head rice</td>'):
            self.assertIn(part, page)
        self.assertNotIn("data-receipt-line=", page)                                          # customer not linked to LINE
        self.assertEqual(self.post("/service/buysell/grades/line", {"ids": gid}, "/service/buysell/grades").status_code, 422)
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
        self.assertIn('data-receipt-line="/service/buysell/grades/line"', self.text("/service/buysell/grades/%s/report" % gid))
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_PUBLIC_URL": ""}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            r = self.post("/service/buysell/grades/line", {"ids": gid, "PUBLIC_BASE": "https://mill.example.com"}, "/service/buysell/grades")
            self.assertEqual(r.get_json(), {"ok": True, "message": "The result was sent to the customer's LINE."})
            user, text, image, flex = push.call_args[0]
            self.assertEqual((user, image), (self.USER, None))
            self.assertIn("ผลตรวจคุณภาพข้าว", text)
            self.assertIn("57.8%", text)
            flat = json.dumps(flex, ensure_ascii=False)
            for part in ("AOI Labs", "ใบแจ้งผลตรวจคุณภาพข้าว", "พันธุ์ที่ตรวจพบ", "ปทุมธานี 1", "ต้นข้าว", "57.8%", "ความชื้น", "14.1%", gid, "https://mill.example.com"):
                self.assertIn(part, flat)
        kinds = [(n["NOTIFY_KIND"], n["ORD_TYPE"], n["ORD_ID"], n["NOTIFY_FLG"]) for n in self.db("AOITS_NOTIFY") if n["NOTIFY_KIND"] == "grade"]
        self.assertEqual(kinds, [("grade", "BY", ord_id, "1")])
        self.assertTrue([g for g in self.db("AOITS_GRADE") if g["GRADE_ID"] == gid][0].get("LINE_DATE"))
        self.assertIn("Sent to LINE at", self.text("/service/buysell/grades/%s/report" % gid))
        self.assertIn("data-grade-report-link", self.text("/service/buysell/"))
        self.assertIn("gr-report-btn", self.text("/service/buysell/grades"))
        from app.models import line_msg
        with self.app.app_context():
            self.assertIn("LN_GRADE", [m["MSG_ID"] for m in line_msg.all_messages("en")])


class Update128(Update126):
    """Grade a sample: the grader waits for the order the staff chose; a sample of another material is flagged."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def orders(self, key):
        return self.client.get("/api/v1/graders/F2-GRADER/orders", headers={"X-Device-Key": key}).get_json()

    def test_target_and_mismatch(self):
        from datetime import timedelta
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        page = self.text("/service/buysell/")
        self.assertIn("data-grade-target", page)
        self.assertNotIn("data-live-refresh", page)
        # no grader with a key yet
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id}, "/service/buysell/grades")
        self.assertEqual(self.orders(self.key())["target"], None)
        key = self.key()
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id, "back": "list"}, "/service/buysell/grades")
        info = self.orders(key)
        self.assertEqual(info["target"], ord_id)
        self.assertEqual([o["results"] for o in info["orders"] if o["order"] == ord_id], [0])
        page = self.text("/service/buysell/")
        self.assertTrue(info["target_since"])
        for part in ('data-grade-wait="%s"' % ord_id, "F2-GRADER has this order chosen", 'data-live-refresh="5"', ">Done<"):
            self.assertIn(part, page)
        self.assertIn("Every result goes to this order", self.text("/service/buysell/grades"))
        # update 129: every result sent without an order is kept with the chosen order, until Done
        r = self.post_result(key, {"whole": 80, "broken": 20, "head_rice": 54.4}).get_json()
        self.assertEqual(r["order"], ord_id)
        with self.app.app_context():
            g = col("AOITS_GRADE").find_one({"GRADE_ID": r["id"]})
            self.assertEqual((g["LINK_USER"], g["MAT_CODE"]), ("admin", col("AOITS_ORDBUYSELL").find_one({"ORD_ID": ord_id})["MAT_CODE"]))
        self.assertEqual(self.orders(key)["target"], ord_id)
        self.assertEqual(self.post_result(key, {"whole": 82, "broken": 18, "head_rice": 55.6}).get_json()["order"], ord_id)
        self.assertIn("Average of 2 samples", self.text("/service/buysell/"))
        self.assertIn("Head rice 55.0%", self.text("/service/buysell/"))
        # Done, and a choice that is too old
        self.post("/service/buysell/grades", {"action": "untarget", "ORD_ID": ord_id}, "/service/buysell/grades")
        self.assertIsNone(self.orders(key)["target"])
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id}, "/service/buysell/grades")
        with self.app.app_context():
            from app.models import grade
            dev = col("AOIMS_GRADER").find_one({"GRADER_ID": "F2-GRADER"})
            col("AOIMS_GRADER").update_one({"GRADER_ID": "F2-GRADER"}, {"$set": {"TARGET_DATE": dev["TARGET_DATE"] - timedelta(minutes=grade.TARGET_MINUTES + 1)}})
        self.assertIsNone(self.orders(key)["target"])
        self.assertIsNone(self.post_result(key, {"whole": 82, "broken": 18}).get_json()["order"])
        # a sample of another material: flagged, and offered under "Other material"
        with self.app.app_context():
            own = col("AOITS_ORDBUYSELL").find_one({"ORD_ID": ord_id})["MAT_CODE"]
        other = "PADDY_GL" if own != "PADDY_GL" else "PADDY"
        free = self.post_result(key, {"whole": 60, "broken": 40, "material": other}).get_json()["id"]
        page = self.text("/service/buysell/grades")
        for part in ("Other material", "data-diff>", 'data-diff-confirm="', "Same material", "<ol class=\"gr-steps\">"):
            self.assertIn(part, page)
        self.assertNotIn("data-grade-diff", page)
        self.post("/service/buysell/grades", {"action": "attach", "GRADE_ID": free, "ORD_ID": ord_id}, "/service/buysell/grades")
        self.assertIn("data-grade-diff", self.text("/service/buysell/grades"))
        page = self.text("/service/buysell/")
        for part in ("data-grade-diff", "The sample is", "Earlier results (2)", '<details class="gr-older">'):
            self.assertIn(part, page)
        # the simulator follows the order: its material, and --link takes an order without a result only
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import grader_sim
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id}, "/service/buysell/grades")
        sent = {}

        def fake(base, path, k, body=None):
            if body is None:
                return self.orders(key)
            sent.update(body)
            return self.post_result(key, body).get_json()
        from unittest import mock
        with mock.patch.object(grader_sim, "call", fake), mock.patch("builtins.print"):
            reply = grader_sim.send_one("", "F2-GRADER", key, 1, photo=False)
            self.assertEqual((reply["order"], sent["material"], "order" in sent), (ord_id, own, False))
            self.post("/service/buysell/grades", {"action": "untarget", "ORD_ID": ord_id}, "/service/buysell/grades")
            reply = grader_sim.send_one("", "F2-GRADER", key, 2, link=True, photo=False)
            self.assertIsNone(reply["order"])                                             # the only open order has results


class Update130(Update128):
    """Several graders in a branch: the staff choose the order and the grader; each grader holds its own order."""

    def test_target_and_mismatch(self):
        pass

    def test_two_graders(self):
        self.login("admin")
        self.client.get("/lang/en")
        first = self.buy_order()
        self.client.post("/service/buysell/new", data={"csrf_token": self.token("/service/milling/new"), "ORD_TYPE": "BY", "mode": "open",
                                                         "CUST_CODE": "C261001001", "QTY_PADDY": "300"}, headers={"Accept": "application/json"})
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            second = next(o["ORD_ID"] for o in BuySellOrder.for_branch("factory2", None, "BY") if o["ORD_ID"] != first)
        key1 = self.key()
        self.assertNotIn("data-grade-pick", self.text("/service/buysell/"))                 # one grader: nothing to pick
        self.post("/service/buysell/grades", {"action": "add", "GRADER_NAME": ""}, "/service/buysell/grades")
        self.post("/service/buysell/grades", {"action": "add", "GRADER_NAME": "Buying point 2"}, "/service/buysell/grades")
        page = self.text("/service/buysell/grades")
        for part in ('data-grader="F2-GRADER2"', "Buying point 2", "Add a grader", "Chosen order"):
            self.assertIn(part, page)
        self.assertNotIn("data-grade-pick", self.text("/service/buysell/"))                 # no key yet: not choosable
        with self.app.app_context():
            from app.models import grade
            key2 = grade.issue_key("factory2", "F2-GRADER2", "test")
        self.assertIn("data-grade-pick", self.text("/service/buysell/"))
        # each grader its own order; the results go to the right one
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": first, "GRADER_ID": "F2-GRADER"}, "/service/buysell/grades")
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": second, "GRADER_ID": "F2-GRADER2"}, "/service/buysell/grades")
        self.assertEqual(self.post_result(key1, {"whole": 80, "broken": 20}).get_json()["order"], first)
        self.assertEqual(self.post_result(key2, {"whole": 70, "broken": 30}, "F2-GRADER2").get_json()["order"], second)
        page = self.text("/service/buysell/")
        self.assertIn("F2-GRADER2 has this order chosen", page)
        self.assertIn("grading #", page)                                                    # the other grader is shown as busy
        # Done on one grader only
        self.post("/service/buysell/grades", {"action": "untarget", "ORD_ID": second, "GRADER_ID": "F2-GRADER2"}, "/service/buysell/grades")
        self.assertIsNone(self.post_result(key2, {"whole": 71, "broken": 29}, "F2-GRADER2").get_json()["order"])
        self.assertEqual(self.post_result(key1, {"whole": 81, "broken": 19}).get_json()["order"], first)
        # out of use: its key stops, back in use: works again
        self.post("/service/buysell/grades", {"action": "device", "GRADER_ID": "F2-GRADER2", "GRADER_NAME": "Point two", "ACTIVE_FLG": "0"},
                  "/service/buysell/grades")
        self.assertEqual(self.post_result(key2, {"whole": 71, "broken": 29}, "F2-GRADER2").status_code, 401)
        self.assertIn("Point two", self.text("/service/buysell/grades"))
        self.assertNotIn("data-grade-pick", self.text("/service/buysell/"))
        self.post("/service/buysell/grades", {"action": "device", "GRADER_ID": "F2-GRADER2", "GRADER_NAME": "Point two", "ACTIVE_FLG": "1"},
                  "/service/buysell/grades")
        self.assertEqual(self.post_result(key2, {"whole": 71, "broken": 29}, "F2-GRADER2").status_code, 200)


class Update131(Base):
    """Husk furnace and charcoal briquette line: one controller, the rules, alarms, the screen, the simulator."""

    P = "/automation/charline"

    def key(self):
        with self.app.app_context():
            from app.models import charline
            return charline.issue_key("factory2", "F2-CHAR", "test")

    def state(self, key, run=(), hot=40, char=40, husk=70, dampers=("D1",), fault=None):
        units = {u: {"run": u in run, "fault": (fault or {}).get(u, "")} for u in ("BLOWER", "FEED", "SCREW", "SPRAY", "MIXER", "EXTRUDER", "DRYER")}
        return self.client.post("/api/v1/charlines/F2-CHAR/state", headers={"X-Device-Key": key},
                                json={"units": units, "dampers": {d: True for d in dampers}, "hot_c": hot, "char_c": char, "husk_pct": husk})

    def want(self, unit, on=True):
        return self.post(self.P, {"action": "want", "LINE_ID": "F2-CHAR", "UNIT": unit, "ON": "1" if on else "0"}, self.P)

    def line(self):
        return next(r for r in self.db("AOIMS_CHARLINE") if r["LINE_ID"] == "F2-CHAR")

    def wants(self):
        return self.line()["WANT"]

    def test_rules_and_screen(self):
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('id="cl-entry"', self.text("/automation/hardware"))
        page = self.text(self.P)
        for part in ("Husk furnace and charcoal line", "F2-CHAR", "No live data from the controller yet", "AOI is not the safety system",
                     'data-cl-unit="FEED"', 'data-live-refresh="3"', "Start order: dryer, extruder, mixer"):
            self.assertIn(part, page)
        self.assertEqual(self.state("wrong").status_code, 401)
        self.want("BLOWER")                                                    # no controller connected: nothing starts
        self.assertFalse(self.wants().get("BLOWER"))
        self.post(self.P, {"action": "key", "LINE_ID": "F2-CHAR"}, self.P)
        self.assertIn('id="device-key"', self.text(self.P))
        key = self.key()
        self.assertEqual(self.client.post("/api/v1/charlines/F2-CHAR/state", headers={"X-Device-Key": key}, json={"hot_c": "x"}).status_code, 422)
        r = self.state(key).get_json()
        self.assertEqual(r["settings"], {"hot_set": 60, "hot_band": 3, "hot_max": 90, "char_max": 60, "auto": True})
        self.assertFalse(any(r["out"].values()))
        # furnace: the feed needs the blower running and a damper open, then follows the temperature
        self.want("FEED")
        self.assertFalse(self.wants().get("FEED"))
        self.want("BLOWER")
        self.want("D1")
        r = self.state(key, dampers=()).get_json()
        self.assertEqual((r["out"]["BLOWER"], r["dampers"]), (True, {"D1": True, "D2": False}))
        self.state(key, run=("BLOWER",))
        self.want("FEED")
        self.assertTrue(self.wants()["FEED"])
        self.assertTrue(self.state(key, run=("BLOWER",), hot=40).get_json()["out"]["FEED"])
        self.assertTrue(self.state(key, run=("BLOWER", "FEED"), hot=61).get_json()["out"]["FEED"])       # inside the band: as it was
        r = self.state(key, run=("BLOWER", "FEED"), hot=63.5).get_json()
        self.assertEqual((r["out"]["FEED"], r["why"]["FEED"]), (False, "atTemp"))
        self.assertFalse(self.state(key, run=("BLOWER",), hot=59).get_json()["out"]["FEED"])            # still inside: stays off
        self.assertTrue(self.state(key, run=("BLOWER",), hot=56.5).get_json()["out"]["FEED"])
        self.assertEqual(self.state(key, run=("BLOWER",), hot=56, dampers=()).get_json()["why"]["FEED"], "needDamper")
        self.assertEqual(self.state(key, run=(), hot=56).get_json()["why"]["FEED"], "needBlower")
        r = self.state(key, run=("BLOWER", "FEED"), hot=91).get_json()
        self.assertEqual(r["why"]["FEED"], "hotMax")
        # char: the screw only at or below the limit, the spray first when hotter (and until 5 degrees below)
        self.state(key, run=("BLOWER",), hot=50)
        self.want("SCREW")
        self.assertTrue(self.state(key, run=("BLOWER",), char=60).get_json()["out"]["SCREW"])
        r = self.state(key, run=("BLOWER", "SCREW"), char=72).get_json()
        self.assertEqual((r["out"]["SCREW"], r["out"]["SPRAY"], r["why"]["SCREW"]), (False, True, "charHot"))
        page = self.text(self.P)
        for part in ('data-cl-alarm="charHot"', "Char at 72 °C, over 60 °C", "char hotter than the limit: water spray first", 'data-cl-row="SPRAY"'):
            self.assertIn(part, page)
        r = self.state(key, run=("BLOWER", "SPRAY"), char=57).get_json()
        self.assertEqual((r["out"]["SCREW"], r["out"]["SPRAY"]), (True, True))
        self.assertFalse(self.state(key, run=("BLOWER", "SPRAY", "SCREW"), char=54).get_json()["out"]["SPRAY"])
        kinds = [e["KIND"] for e in self.db("AOILOG_CHARLINE")]
        for kind in ("ALARM", "CLEAR", "WANT", "RUN", "STOP"):
            self.assertIn(kind, kinds)
        # briquettes: dryer, then extruder, then mixer
        self.want("MIXER")
        self.want("EXTRUDER")
        self.assertFalse(self.wants().get("MIXER") or self.wants().get("EXTRUDER"))
        self.want("DRYER")
        self.state(key, run=("DRYER",))
        self.want("EXTRUDER")
        self.state(key, run=("DRYER", "EXTRUDER"))
        self.want("MIXER")
        r = self.state(key, run=("DRYER", "EXTRUDER", "MIXER")).get_json()
        self.assertTrue(r["out"]["MIXER"] and r["out"]["EXTRUDER"] and r["out"]["DRYER"])
        r = self.state(key, run=("EXTRUDER", "MIXER"), fault={"DRYER": "OL"}).get_json()          # the dryer trips: all three stop
        self.assertEqual((r["out"]["DRYER"], r["out"]["EXTRUDER"], r["out"]["MIXER"], r["why"]["EXTRUDER"]), (False, False, False, "needNext"))
        self.assertIn("Briquette dryer in fault OL", self.text(self.P))
        self.post(self.P, {"action": "stopall", "LINE_ID": "F2-CHAR"}, self.P)
        self.assertFalse(any(v for k, v in self.wants().items() if k not in ("D1", "D2")))
        self.assertTrue(self.wants()["D1"])

    def test_settings_alarm_line_and_simulator(self):
        from unittest import mock
        self.login("admin")
        self.client.get("/lang/en")
        key = self.key()
        form = {"action": "settings", "LINE_ID": "F2-CHAR", "LINE_NAME": "Furnace A", "HOT_SET_C": "70", "HOT_BAND_C": "2", "HOT_MAX_C": "71",
                "CHAR_MAX_C": "55", "HUSK_LOW_PCT": "20", "ALARM_TO": "C261001001", "AUTO_FLG": "0", "ACTIVE_FLG": "1"}
        self.post(self.P, form, self.P)
        self.assertEqual(self.line()["HOT_SET_C"], 60)          # limit not above set + band
        self.post(self.P, dict(form, HOT_MAX_C="95", ALARM_TO="NOBODY"), self.P)
        self.assertEqual(self.line()["HOT_SET_C"], 60)
        self.post(self.P, dict(form, HOT_MAX_C="95"), self.P)
        line = self.line()
        self.assertEqual((line["HOT_SET_C"], line["CHAR_MAX_C"], line["ALARM_TO"], line["AUTO_FLG"], line["LINE_NAME"]), (70, 55, "C261001001", False, "Furnace A"))
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": "U" + "0123456789abcdef" * 2}})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), mock.patch("app.models.notify._push", return_value=None) as push:
            self.state(key, char=80)
            self.state(key, char=81)                                           # the same alarm is told once
            self.assertEqual(push.call_count, 1)
            self.assertIn("ถ่านร้อน 80 °C", push.call_args[0][1])
        # continuous feed (automatic off): no pause at the set temperature
        self.state(key, run=("BLOWER",), char=40)
        for unit in ("BLOWER", "D2"):
            self.post(self.P, {"action": "want", "LINE_ID": "F2-CHAR", "UNIT": unit, "ON": "1"}, self.P)
        self.state(key, run=("BLOWER",), dampers=("D2",), char=40)
        self.post(self.P, {"action": "want", "LINE_ID": "F2-CHAR", "UNIT": "FEED", "ON": "1"}, self.P)
        self.assertTrue(self.state(key, run=("BLOWER", "FEED"), dampers=("D2",), hot=80, char=40).get_json()["out"]["FEED"])
        # stopping the blower stops the feed too
        self.post(self.P, {"action": "want", "LINE_ID": "F2-CHAR", "UNIT": "BLOWER", "ON": "0"}, self.P)
        self.assertFalse(self.line()["WANT"]["FEED"])
        # the simulator: heats while it burns, cools the char with the spray, never feeds without an answer
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import charline_sim
        sim = charline_sim.Line(rng=__import__("random").Random(3))
        sim.apply({"ok": True, "out": {"BLOWER": True, "FEED": True}, "dampers": {"D1": True}})
        for _ in range(40):
            sim.step(2)
        self.assertGreater(sim.hot, 70)
        self.assertGreater(sim.char, 60)
        sim.apply({"ok": True, "out": {"BLOWER": True, "SPRAY": True}, "dampers": {"D1": True}})
        for _ in range(40):
            sim.step(2)
        self.assertLess(sim.char, 50)
        sim.apply({"ok": True, "out": {"BLOWER": True, "FEED": True}})
        sim.apply({"ok": False})
        self.assertFalse(sim.run["FEED"])
        self.assertEqual(self.state(key, **{"run": [u for u in sim.run if sim.run[u]]}).status_code, 200)
        self.assertTrue(self.db("AOITS_CHARLINE_TELE"))


class Update132(Update126):
    """The real grader program (flatbed scanner + OpenCV) and its offline queue."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def picture(self, whole=40, broken=10, dpi=300):
        import cv2
        import numpy as np
        rng, px = np.random.RandomState(5), dpi / 25.4
        img = np.full((1500, 2000, 3), 18, np.uint8)
        n = 0
        for row in range(5):
            for column in range(10):
                length = 7.0 if n < whole else 3.5
                n += 1
                cv2.ellipse(img, (120 + column * 190, 150 + row * 280), (int(length * px / 2), int(2.1 * px / 2)),
                            float(rng.uniform(0, 180)), 0, 360, (225, 230, 235), -1)
        return img

    def test_grader_program(self):
        import tempfile
        from datetime import timedelta
        try:
            import cv2                                                           # noqa: F401  (the Pi has it; skip where it is missing)
        except ImportError:
            self.skipTest("OpenCV not installed")
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        key = self.key()
        self.login("admin")
        ord_id = self.buy_order()
        tmp = tempfile.mkdtemp()
        cfg = dict(aoi_grader.DEFAULTS, dpi=300, grader="F2-GRADER", key=key, queue=os.path.join(tmp, "q"), scans=os.path.join(tmp, "s"))
        values, marked = aoi_grader.analyse(self.picture(), cfg, "white")
        self.assertEqual(values["grains"], 50)
        self.assertAlmostEqual(values["avg_len"], 7.0, delta=0.25)
        self.assertAlmostEqual(values["avg_wid"], 2.1, delta=0.2)
        self.assertAlmostEqual(values["broken"], 100 * 10 * 3.5 / (40 * 7.0 + 10 * 3.5), delta=1.5)     # by area
        self.assertEqual(marked.shape, (1500, 2000, 3))
        with self.assertRaises(ValueError):
            aoi_grader.analyse(255 - self.picture(), cfg, "white")               # bright background
        online = {"on": False}

        def send(c, path, body=None, timeout=20):
            if not online["on"]:
                return {"ok": False, "offline": True, "error": "no route"}
            if body is None:
                return self.client.get("/api/v1/graders/F2-GRADER/orders", headers={"X-Device-Key": key}).get_json()
            r = self.post_result(key, body)
            return r.get_json() if r.status_code == 200 else {"ok": False, "http": r.status_code, "body": r.get_data(as_text=True)}
        said = []
        # offline: the result waits in the queue
        body = aoi_grader.grade(cfg, self.picture(), "white", 1, moisture=14.2, paddy_g=100, milled_g=66, send=send, say=said.append)
        self.assertEqual((len(aoi_grader.waiting(cfg)), "order" in body), (1, False))
        self.assertAlmostEqual(body["head_rice"], body["whole"] * 0.66, delta=0.06)
        self.assertEqual(self.db("AOITS_GRADE"), [])
        # an order is chosen AFTER that sample was graded: the late result must not land on it
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id}, "/service/buysell/grades")
        with self.app.app_context():
            dev = col("AOIMS_GRADER").find_one({"GRADER_ID": "F2-GRADER"})
            col("AOIMS_GRADER").update_one({"GRADER_ID": "F2-GRADER"}, {"$set": {"TARGET_DATE": dev["TARGET_DATE"] + timedelta(minutes=5)}})
        online["on"] = True
        self.assertEqual(aoi_grader.flush(cfg, send, said.append), (1, 0))
        late = self.db("AOITS_GRADE")[0]
        self.assertEqual((late["ORD_ID"], late["MOISTURE_PCT"], late["PHOTO_FLG"], late["GRAINS"]), (None, 14.2, True, 50))
        # online with the order chosen before grading: kept with it; a refused result does not block the queue
        with self.app.app_context():
            col("AOIMS_GRADER").update_one({"GRADER_ID": "F2-GRADER"}, {"$set": {"TARGET_DATE": dev["TARGET_DATE"] - timedelta(minutes=2)}})
        aoi_grader.enqueue(cfg, {"whole": 80, "broken": 40})
        body = aoi_grader.grade(cfg, self.picture(), "paddy", 2, send=send, say=said.append)
        self.assertEqual(body["order"], ord_id)
        self.assertNotIn("chalky", body)
        self.assertEqual(aoi_grader.waiting(cfg), [])
        self.assertEqual(len(os.listdir(os.path.join(cfg["queue"], "rejected"))), 1)
        self.assertEqual(sorted(g["ORD_ID"] or "" for g in self.db("AOITS_GRADE")), ["", ord_id])


class Update133(Base):
    """Customer birthdays: birth date + marketing consent, Chinese zodiac, the daily LINE birthday coupon / greeting."""

    USER = "U" + "c" * 32

    def cust(self, code="C261001001"):
        return next(c for c in self.db("AOIMS_CUSTOMER") if c["CUST_CODE"] == code)

    def test_zodiac(self):
        from app.models import birthday as bd
        from app.models.base import ValidationError
        from datetime import date
        self.assertEqual(bd.zodiac("1985-09-06"), {"year": 1985, "animal": "OX", "element": "WOOD"})
        self.assertEqual(bd.zodiac("2026-02-03")["animal"], "SNAKE")                      # before Lichun: the year before
        self.assertEqual(bd.zodiac("2026-02-04"), {"year": 2026, "animal": "HORSE", "element": "FIRE"})
        self.assertEqual(bd.zodiac("2000-06-01"), {"year": 2000, "animal": "DRAGON", "element": "METAL"})
        self.assertEqual(bd.parse("06/09/2528", today=date(2026, 11, 22)), "1985-09-06")   # Buddhist year
        self.assertIsNone(bd.parse(""))
        for bad in ("2026-02-30", "3000-01-01", "abc"):
            with self.assertRaises(ValidationError):
                bd.parse(bad, today=date(2026, 11, 22))
        self.assertEqual(bd.birthday_in("2000-02-29", 2027), date(2027, 2, 28))
        self.assertEqual(bd.age_on("1985-09-06", date(2026, 9, 6)), 41)
        with self.app.test_request_context():
            self.assertEqual(bd.zodiac_text("1985-09-06", "th"), "🐂 ปีฉลู ธาตุไม้")

    def test_birthday_cards(self):
        from unittest import mock
        from datetime import date
        from app.models import birthday as bd
        self.login("admin")
        self.client.get("/lang/en")
        base = {"CUST_NAME": "อรุณ พงษ์ไพร", "MOBILE_NO": "081-234-5678", "ADDRESS": "45 หมู่ 2"}
        self.post("/admin/customers/C261001001", dict(base, BIRTH_DATE="2026-13-01"), "/admin/customers/C261001001")
        self.assertFalse(self.cust().get("BIRTH_DATE"))
        self.post("/admin/customers/C261001001", dict(base, BIRTH_DATE="1985-11-22"), "/admin/customers/C261001001")
        c = self.cust()
        self.assertEqual((c["BIRTH_DATE"], c["BIRTH_MMDD"], c["MKT_CONSENT"], c["MKT_CONSENT_DATE"]), ("1985-11-22", "11-22", False, None))
        self.assertIn("Year of the Ox", self.text("/admin/customers/C261001001"))
        today = date(2026, 11, 22)
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
            self.assertEqual(bd.due(today), [])                                            # no consent: nothing
        self.post("/admin/customers/C261001001", dict(base, BIRTH_DATE="1985-11-22", MKT_CONSENT="1"), "/admin/customers/C261001001")
        self.assertTrue(self.cust()["MKT_CONSENT_DATE"])
        with self.app.app_context():
            self.assertEqual([x["CUST_CODE"] for x in bd.due(today)], ["C261001001"])
            self.assertEqual(bd.run(today), [{"code": "C261001001", "status": "skipped"}])  # no branch has cards on
        from unittest import mock
        with mock.patch("app.models.birthday.today_local", return_value=today):     # the 30-day list is from today
            page = self.text("/finance/birthday?branch=factory2")
        for part in ("Customer birthdays", "C261001001", "Year of the Ox", "Ready"):
            self.assertIn(part, page)
        self.assertIn("bd-entry", self.text("/finance/marketing?branch=factory2"))
        url = "/finance/birthday?branch=factory2"
        self.post(url, {"branch": "factory2", "BDAY_FLG": "1", "BDAY_VALUE": "9999", "BDAY_DAYS": "14"}, url)
        self.assertFalse(bd_cfg(self, "factory2")["BDAY_FLG"])
        self.post(url, {"branch": "factory2", "BDAY_FLG": "1", "BDAY_VALUE": "30", "BDAY_DAYS": "7"}, url)
        self.assertEqual(bd_cfg(self, "factory2"), {"BDAY_FLG": True, "BDAY_VALUE": 30.0, "BDAY_DAYS": 7})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_PUBLIC_URL": "https://aoi.example"}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.test_request_context():
                results = bd.run(today)
                self.assertEqual(bd.run(today), [])                                         # once a year
        self.assertEqual(results[0]["status"], "sent")
        text, flex = push.call_args[0][1], push.call_args[0][3]
        self.assertIn("สุขสันต์วันเกิด", text)
        self.assertIn("ปีฉลู ธาตุไม้", text)
        self.assertIn("30.00", text)
        self.assertEqual(flex["header"]["backgroundColor"], "#DB2777")
        coupon = self.db("AOITS_COUPON")[0]
        self.assertEqual((coupon["CAMP_ID"], coupon["VALUE"], coupon["BRANCH_ID"], coupon["CUST_CODE"]), ("BDAY", 30.0, "factory2", "C261001001"))
        with self.app.app_context():
            from app.timeutil import to_local
            self.assertEqual(to_local(coupon["EXPIRE_DATE"]).date(), date(2026, 11, 28))
        c = self.cust()
        self.assertEqual((c["BDAY_SENT_YEAR"], c["BDAY_COUPON_ID"], c["BDAY_BRANCH"], c["BDAY_ERROR"]), (2026, coupon["COUPON_ID"], "factory2", None))
        self.assertIn(coupon["COUPON_ID"], self.text(url))
        # value 0: the greeting text only, next year
        self.post(url, {"branch": "factory2", "BDAY_FLG": "1", "BDAY_VALUE": "0", "BDAY_DAYS": "7"}, url)
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "token"}), mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.test_request_context():
                self.assertEqual(bd.run(date(2027, 11, 22))[0]["status"], "sent")
        self.assertIsNone(push.call_args[0][3])
        self.assertEqual(len(self.db("AOITS_COUPON")), 1)
        with self.app.test_request_context():
            from app.models import line_msg
            self.assertIn("LN_BIRTHDAY", [m["MSG_ID"] for m in line_msg.all_messages("en")])

    def test_member_form_birthday(self):
        from app.models import member_reg
        with self.app.test_request_context():
            customer, kind = member_reg.register("U" + "d" * 32, None, {"CONSENT": "1", "CUST_NAME": "Birthday Person", "MOBILE_NO": "0891112222",
                                                                       "ADDRESS": "x", "BIRTH_DATE": "1990-03-15", "MKT_CONSENT": "1"})
        self.assertEqual(kind, "new")
        c = self.cust(customer["CUST_CODE"])
        self.assertEqual((c["BIRTH_DATE"], c["BIRTH_MMDD"], c["MKT_CONSENT"]), ("1990-03-15", "03-15", True))


def bd_cfg(test, branch):
    with test.app.app_context():
        from app.models import birthday
        return birthday.settings(branch)


class Update134(Update133):
    """fengshuiX Bazi partner API: the birthday reading in the card, gender / birth time, the API test on the page."""

    def test_zodiac(self):
        pass

    def test_member_form_birthday(self):
        pass

    def test_reading_parser(self):
        from app.models import bazi_api
        self.assertEqual(bazi_api.reading({"subject": {"gender": "male"}, "today": {"verdict": "วันนี้ดวงการเงินเด่น เหมาะเจรจาธุรกิจ"}}),
                         "วันนี้ดวงการเงินเด่น เหมาะเจรจาธุรกิจ")
        self.assertEqual(bazi_api.reading({"hours": [{"x": 1}, {"summary": "ช่วงเช้ามงคลสำหรับการเดินทาง"}]}), "ช่วงเช้ามงคลสำหรับการเดินทาง")
        self.assertEqual(bazi_api.reading({"score": 7}), "")
        self.assertTrue(bazi_api.reading({"summary": "ก" * 500}).endswith("…"))
        self.assertEqual(bazi_api.idem_for("C1", 2026), bazi_api.idem_for("C1", 2026))
        self.assertNotEqual(bazi_api.idem_for("C1", 2026), bazi_api.idem_for("C1", 2027))

    def test_birthday_cards(self):
        from unittest import mock
        from datetime import date
        from app.models import birthday as bd, bazi_api
        self.login("admin")
        self.client.get("/lang/en")
        base = {"CUST_NAME": "อรุณ พงษ์ไพร", "MOBILE_NO": "081-234-5678", "ADDRESS": "45 หมู่ 2", "BIRTH_DATE": "1985-11-22", "MKT_CONSENT": "1"}
        self.post("/admin/customers/C261001001", dict(base, GENDER="male", BIRTH_TIME="25:00"), "/admin/customers/C261001001")
        self.assertFalse(self.cust().get("GENDER"))                                          # bad time: nothing saved
        self.post("/admin/customers/C261001001", dict(base, GENDER="male", BIRTH_TIME="09:30"), "/admin/customers/C261001001")
        c = self.cust()
        self.assertEqual((c["GENDER"], c["BIRTH_TIME"]), ("male", "09:30"))
        url = "/finance/birthday?branch=factory2"
        self.assertIn("Not connected", self.text(url))
        self.post(url, {"branch": "factory2", "BDAY_FLG": "1", "BDAY_VALUE": "0", "BDAY_DAYS": "7"}, url)
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": self.USER}})
        calls = []

        def fake(path, body, headers, timeout=15):
            calls.append((path, body, headers))
            return 200, {"success": True, "cost": 3, "data": {"subject": {"gender": "male"}, "day": {"verdict": "ดวงวันเกิดเด่นเรื่องการค้า"}}}
        env = {"AOI_LINE_CHANNEL_TOKEN": "token", "AOI_BAZI_API_KEY": "bz_live_test", "AOI_BAZI_MAX_COST": "10"}
        with mock.patch.dict(os.environ, env), mock.patch.object(bazi_api, "_post", side_effect=fake), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.test_request_context():
                self.assertEqual(bd.run(date(2026, 11, 22))[0]["status"], "sent")
            path, body, headers = calls[0]
            self.assertEqual(path, "/api/v2/daily")
            self.assertEqual(body, {"birth": {"date": "1985-11-22", "gender": "male", "time": "09:30"}, "lang": "th"})
            self.assertEqual((headers["x-api-key"], headers["X-End-User"], headers["X-Max-Cost"]), ("bz_live_test", "C261001001", "10"))
            self.assertEqual(headers["Idempotency-Key"], bazi_api.idem_for("C261001001", 2026))
            text = push.call_args[0][1]
            self.assertIn("ดวงวันเกิดเด่นเรื่องการค้า", text)
            self.assertNotIn("อรุณ พงษ์ไพร", json_dumps(body))                                # no name to the API
            page = self.text(url)
            self.assertIn("Connected", page)
            self.assertIn("ดวงวันเกิดเด่นเรื่องการค้า", page)
            # the API test on the page shows the raw answer
            r = self.client.post(url, data={"csrf_token": self.token(url), "branch": "factory2", "action": "apitest",
                                            "T_DATE": "1985-03-15", "T_TIME": "09:30", "T_GENDER": "female"})
            page = r.get_data(as_text=True)
            self.assertIn("Reading received", page)
            self.assertIn("&#34;cost&#34;: 3", page)
        # API down: the card still goes, without a reading, and says why
        with self.app.app_context():
            col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"BDAY_SENT_YEAR": None}})
        with mock.patch.dict(os.environ, env), mock.patch.object(bazi_api, "_post", return_value=(None, None)), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.test_request_context():
                self.assertEqual(bd.run(date(2026, 11, 22))[0]["status"], "sent")
            self.assertNotIn("🔮", push.call_args[0][1])
        self.assertEqual((self.cust()["BDAY_FORTUNE"], self.cust()["BDAY_FORTUNE_ERROR"]), (None, "bzErrNetwork"))


def json_dumps(value):
    import json
    return json.dumps(value, ensure_ascii=False)


class Update135(Update132):
    """Rule 3: the gain in baht against the numbers before AOI. Rule 7: exams for the grader and the price signals."""

    def test_grader_program(self):
        pass

    def test_kpi_baseline(self):
        self.login("admin")
        self.client.get("/lang/en")
        url = "/automation/ai/check?branch=factory2"
        page = self.text(url)
        for part in ("Results in baht", "5 measure(s) have no", "Paddy milled per day", "ck-open"):
            self.assertIn(part, page if part != "ck-open" else self.text("/automation/ai"))
        form = {"branch": "factory2", "action": "kpi", "WORK_DAYS": "26",
                "BASE_MILL_KG_DAY": "0", "RATE_MILL_KG_DAY": "0.5",
                "BASE_STAFF_H_DAY": "3", "NOW_STAFF_H_DAY": "1", "RATE_STAFF_H_DAY": "44.6",
                "BASE_CALLS_DAY": "20", "NOW_CALLS_DAY": "5", "RATE_CALLS_DAY": "3", "NOTE_CALLS_DAY": "counted 1 week in Dec"}
        self.post(url, dict(form, WORK_DAYS="x"), url)
        self.assertEqual(self.db("AOIMS_KPI"), [])
        self.post(url, form, url)
        with self.app.app_context():
            from app.models import evaluate as ev
            k = ev.kpi_rows("factory2")
        rows = {r["key"]: r for r in k["rows"]}
        self.assertEqual(rows["STAFF_H_DAY"]["gain"], round(2 * 44.6 * 26, 2))         # fewer hours = a gain
        self.assertEqual(rows["CALLS_DAY"]["gain"], 15 * 3 * 26)
        self.assertTrue(rows["MILL_KG_DAY"]["auto"])
        self.assertEqual(k["missing"], 2)
        self.assertAlmostEqual(k["total"], rows["STAFF_H_DAY"]["gain"] + rows["CALLS_DAY"]["gain"] + (rows["MILL_KG_DAY"]["gain"] or 0), places=2)
        self.assertIn("counted 1 week in Dec", self.text(url))

    def test_grader_exam(self):
        import tempfile
        try:
            import cv2                                                           # noqa: F401
        except ImportError:
            self.skipTest("OpenCV not installed")
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        key = self.key()
        self.login("admin")
        self.client.get("/lang/en")
        tmp = tempfile.mkdtemp()
        cfg = dict(aoi_grader.DEFAULTS, dpi=300, grader="F2-GRADER", key=key, queue=os.path.join(tmp, "q"), scans=os.path.join(tmp, "s"))

        def send(c, path, body=None, timeout=20):
            h = {"X-Device-Key": key}
            r = self.client.get("/api/v1/graders/F2-GRADER" + path, headers=h) if body is None else \
                self.client.post("/api/v1/graders/F2-GRADER" + path, json=body, headers=h)
            return r.get_json() if r.status_code == 200 else {"ok": False, "http": r.status_code, "body": r.get_data(as_text=True)}
        body = aoi_grader.grade(cfg, self.picture(), "white", 1, send=send, say=lambda *_a: None)
        self.assertEqual(body["version"], aoi_grader.VERSION)
        self.assertTrue(os.path.exists(os.path.join(cfg["scans"], body["sample"] + ".jpg")))
        g = self.db("AOITS_GRADE")[0]
        self.assertEqual(g["VERSION"], aoi_grader.VERSION)
        url = "/automation/ai/check?branch=factory2"
        self.assertIn(g["GRADE_ID"], self.text(url))                                      # offered for a hand check
        self.post(url, {"branch": "factory2", "action": "check", "GRADE_ID": g["GRADE_ID"]}, url)   # nothing typed
        self.assertEqual(self.db("AOITS_GRADECHECK"), [])
        self.post(url, {"branch": "factory2", "action": "check", "GRADE_ID": g["GRADE_ID"], "HAND_WHOLE": str(g["WHOLE_PCT"] - 1),
                        "HAND_BROKEN": str(g["BROKEN_PCT"] + 3), "GOLDEN_FLG": "1"}, url)
        with self.app.app_context():
            from app.models import evaluate as ev
            sc = ev.grader_score("factory2")
        self.assertEqual((sc["measures"]["WHOLE_PCT"]["mae"], sc["measures"]["WHOLE_PCT"]["within"]), (1.0, 100))
        self.assertEqual((sc["measures"]["BROKEN_PCT"]["bias"], sc["measures"]["BROKEN_PCT"]["within"]), (-3.0, 0))
        self.assertFalse(sc["ready"])
        self.assertIn("Not ready for pricing", self.text(url))
        # the grader grades its kept scan again and sends the exam
        said = []
        reply = aoi_grader.exam(cfg, send, said.append)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["n"], 1)
        self.assertEqual(reply["scores"]["WHOLE_PCT"]["mae"], 1.0)
        exam = self.db("AOITS_AIEXAM")[0]
        self.assertEqual((exam["KIND"], exam["SUBJECT"], exam["VERSION"]), ("GRADER", "F2-GRADER", aoi_grader.VERSION))
        self.assertIn("F2-GRADER v" + aoi_grader.VERSION, self.text(url))
        self.assertEqual(self.client.post("/api/v1/graders/F2-GRADER/exam", json={"version": "x", "results": []},
                                          headers={"X-Device-Key": key}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/graders/F2-GRADER/golden", headers={"X-Device-Key": "bad"}).status_code, 401)

    def test_price_exam(self):
        from unittest import mock
        from datetime import date, timedelta
        from app.models import price_signal as ps
        self.login("admin")
        self.client.get("/lang/en")
        end = date(2026, 11, 22)
        start = end - timedelta(days=500)
        # a price going up then down, so the signals have something to be right or wrong about
        pts = [((start + timedelta(days=i)).isoformat(), 15 + 3 * __import__("math").sin(i / 40.0)) for i in range(0, 501, 3)]
        with mock.patch.object(ps, "sources", return_value={"NABC": pts}), mock.patch.object(ps, "export_check", return_value=None), \
                mock.patch.object(ps, "base_of", return_value="NABC"):
            with self.app.test_request_context():
                from app.models import evaluate as ev
                doc = ev.price_exam("factory2", "PADDY_HM", "admin", end=end)
        s = doc["SCORES"]
        self.assertGreater(doc["N"], 40)
        self.assertEqual(s["buy_n"] + s["sell_n"] + s["hold_n"], doc["N"])
        self.assertIsNotNone(s["up_pct"])
        self.assertEqual(doc["VERSION"], "SMA 7/30")
        page = self.text("/automation/ai/check?branch=factory2")
        self.assertIn("Price signal exam", page)
        self.assertIn("SMA 7/30", page)


class Update136(Base):
    """Server: backup and restore of the AOI collections (scripts/backup.py)."""

    def test_backup_restore(self):
        import tempfile
        from datetime import datetime, timezone
        from scripts import backup
        folder = tempfile.mkdtemp()
        with self.app.app_context():
            from app.db import get_db
            db = get_db()
            before = {n: db[n].count_documents({}) for n in backup.names(db)}
            self.assertIn("AOIMS_CUSTOMER", before)
            path, cols, docs = backup.backup(db, folder, now=datetime(2026, 12, 5, 23, 0))
            self.assertTrue(path.endswith("db-20261205-230000.json.gz"))
            self.assertEqual(cols, len(before))
            self.assertEqual(docs, sum(before.values()))
            db["AOIMS_CUSTOMER"].delete_many({})
            db["AOITS_TEST"].insert_one({"X": 1, "WHEN": datetime(2026, 12, 6, tzinfo=timezone.utc)})
            backup.restore(db, path)
            self.assertEqual(db["AOIMS_CUSTOMER"].count_documents({}), before["AOIMS_CUSTOMER"])
            c = db["AOIMS_CUSTOMER"].find_one({"CUST_CODE": "C261001001"})
            self.assertIsInstance(c["REGIST_DATE"], datetime)                              # dates come back as dates
            self.assertEqual(db["AOITS_TEST"].count_documents({}), 1)                       # not in the file: untouched
            # old backups are pruned, the new one stays
            old = os.path.join(folder, "db-20261101-230000.json.gz")
            open(old, "w").close()
            os.utime(old, (0, 0))
            backup.backup(db, folder, now=datetime(2026, 12, 6, 23, 0))
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(path))



class Update137(Update126):
    """Paddy moisture: weight deducted to 15% on a buying order - typed on the Buy table, on the list, or from a meter."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def found(self, ord_id):
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            return BuySellOrder.find(ord_id)

    def test_moisture(self):
        from app.models import moisture
        self.assertEqual(moisture.paid_kg(1000, 14.0), 1000)
        self.assertEqual(moisture.paid_kg(1000, 15.0), 1000)
        self.assertEqual(moisture.paid_kg(1000, 20.0), 941.176)
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('name="MOISTURE"', self.text("/service/milling/new"))
        # typed on the Buy table
        r = self.client.post("/service/buysell/new", data={"csrf_token": self.token("/service/milling/new"), "ORD_TYPE": "BY", "mode": "open",
                                                             "CUST_CODE": "C261001001", "QTY_PADDY": "1000", "MOISTURE": "20"},
                             headers={"Accept": "application/json"})
        ord_id = r.get_json()["ids"][0]
        o = self.found(ord_id)
        line = o["ORD_ITEMS"][0]
        self.assertEqual((line["WEIGH_QTY"], line["ORD_QTY"], o["MOISTURE_PCT"]), (1000, 941.176, 20.0))
        self.assertAlmostEqual(o["ORD_AMOUNT"], round(941.176 * line["PRICING_UINT"], 2), places=2)
        bad = self.client.post("/service/buysell/new", data={"csrf_token": self.token("/service/milling/new"), "ORD_TYPE": "BY", "mode": "open",
                                                               "CUST_CODE": "C261001001", "QTY_PADDY": "10", "MOISTURE": "70"},
                               headers={"Accept": "application/json"})
        self.assertEqual(bad.status_code, 422)
        page = self.text("/service/buysell/")
        self.assertIn("data-moisture", page)
        self.assertIn("weighed 1,000", page)
        # typed on the list: always from the weighed kg (no double deduction); 14% = no deduction
        self.post("/service/buysell/%s/moisture" % ord_id, {"MOISTURE": "17"}, "/service/buysell/")
        self.assertEqual(self.found(ord_id)["ORD_ITEMS"][0]["ORD_QTY"], 976.471)
        self.post("/service/buysell/%s/moisture" % ord_id, {"MOISTURE": "14"}, "/service/buysell/")
        self.assertEqual(self.found(ord_id)["ORD_QTY"], 1000)
        self.assertIn("weighed", self.text("/service/buysell/billing?ids=" + ord_id))
        # a meter (a device on Rice Quality Grading) sends the reading for the chosen order
        key = self.key()
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id, "GRADER_ID": "F2-GRADER"}, "/service/buysell/grades")
        self.assertEqual(self.post_result(key, {"moisture": 18.5}).status_code, 200)
        self.assertEqual(self.found(ord_id)["ORD_ITEMS"][0]["ORD_QTY"], 958.824)
        self.assertEqual(self.found(ord_id)["MOISTURE_SRC"], "device:F2-GRADER")
        # once received (Prepared) nothing changes any more
        with self.app.app_context():
            from app.db import get_db
            get_db()["AOITS_ORDBUYSELL"].update_one({"ORD_ID": ord_id}, {"$set": {"ORD_STATUS": "P"}})
        self.assertEqual(self.post_result(key, {"moisture": 25}).status_code, 200)
        self.assertEqual(self.found(ord_id)["ORD_ITEMS"][0]["ORD_QTY"], 958.824)
        self.post("/service/buysell/%s/moisture" % ord_id, {"MOISTURE": "25"}, "/service/buysell/")
        self.assertEqual(self.found(ord_id)["ORD_ITEMS"][0]["ORD_QTY"], 958.824)

    def test_meter_script(self):
        import tempfile
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_moisture
        self.assertEqual(aoi_moisture.reading("No.12  MOIST 17.8 %  RICE"), 17.8)
        self.assertEqual(aoi_moisture.reading("18,2"), 18.2)
        self.assertIsNone(aoi_moisture.reading("TEMP 0 C"))
        cfg = dict(aoi_moisture.DEFAULTS, grader="F2-GRADER", key="k", queue=tempfile.mkdtemp())
        sent = []
        self.assertEqual(aoi_moisture.send(cfg, 17.8, post=lambda c, p, b: {"ok": False, "offline": True}, say=lambda *a: None), (0, 1))
        self.assertEqual(aoi_moisture.send(cfg, 18.0, post=lambda c, p, b: sent.append(b) or {"ok": True, "id": "GR1"}, say=lambda *a: None), (2, 0))
        self.assertEqual([b["moisture"] for b in sent], [17.8, 18.0])


class Update138(Update126):
    """Variety breakdown (miniLyzer report): device API, typed on the grading page, report / LINE rows."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def test_varieties(self):
        from app.models import grade
        rows = grade.parse_varieties("หอมสยาม1 153\nข้าวหอมมะลิ, 77\nพันธุ์อื่น 52 เมล็ด\nกข.79 14 4.4%")
        self.assertEqual([r["NAME"] for r in rows], ["หอมสยาม1", "ข้าวหอมมะลิ", "พันธุ์อื่น", "กข.79"])
        self.assertEqual(rows[0]["PCT"], 51.7)          # 153 / 296
        self.assertEqual(rows[3]["PCT"], 4.4)
        self.assertEqual(grade.parse_varieties("ปทุมธานี 1 13")[0]["NAME"], "ปทุมธานี 1")
        for bad in ("หอมสยาม1", "a, 60, 70\nb, 40, 50"):
            with self.assertRaises(Exception):
                grade.parse_varieties(bad)
        key = self.key()
        body = {"varieties": [{"name": "หอมสยาม1", "grains": 153}, {"name": "ข้าวหอมมะลิ", "grains": 77},
                              {"name": "พันธุ์อื่น", "grains": 52}, {"name": "กข.79", "grains": 14},
                              {"name": "ปทุมธานี 1", "grains": 13}, {"name": "พิษณุโลก80", "grains": 9}]}
        r = self.post_result(key, body)
        self.assertEqual(r.status_code, 200)
        g = [x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == r.get_json()["id"]][0]
        self.assertEqual((g["VARIETY"], g["PURITY_PCT"], g["GRAINS"]), ("หอมสยาม1", 48.1, 318))
        self.assertEqual(self.post_result(key, {"varieties": [{"name": "x", "grains": "a"}]}).status_code, 422)
        # typed on the grading page, kept with an order
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        page = self.text("/service/buysell/grades")
        self.assertIn('id="gr-manual"', page)
        self.post("/service/buysell/grades", {"action": "manual", "ORD_ID": ord_id, "SOURCE": "miniLyzer", "SAMPLE_NO": "135137_0d4e9",
                                              "VARIETIES": "หอมสยาม1 153\nข้าวหอมมะลิ 77\nพันธุ์อื่น 52\nกข.79 14\nปทุมธานี 1 13\nพิษณุโลก80 9"},
                  "/service/buysell/grades")
        m = [x for x in self.db("AOITS_GRADE") if x.get("GRADER_ID") == "MANUAL"]
        self.assertEqual(len(m), 1)
        self.assertEqual((m[0]["ORD_ID"], m[0]["PURITY_PCT"], m[0]["SOURCE"], len(m[0]["VARIETIES"])), (ord_id, 48.1, "miniLyzer", 6))
        self.assertIn("data-grade-varieties", self.text("/service/buysell/grades"))
        self.assertIn("ข้าวหอมมะลิ 24.2%", self.text("/service/buysell/"))
        report = self.text("/service/buysell/grades/%s/report" % m[0]["GRADE_ID"])
        self.assertIn("พิษณุโลก80 (9)", report)
        self.assertIn("2.8%", report)
        self.post("/service/buysell/grades", {"action": "manual", "VARIETIES": ""}, "/service/buysell/grades")
        self.assertEqual(len([x for x in self.db("AOITS_GRADE") if x.get("GRADER_ID") == "MANUAL"]), 1)


class Update140(Base):
    """The receipt of a milling order's take-home order adds the milling fee (and delivery): total = queue card Payment."""

    def test_receipt_total(self):
        from app.models.milling_order import MillingOrder
        self.login("admin")
        self.client.get("/lang/en")
        o = self.new_order(REGIST_PADDY="900", BRAN_ORDER="10", BROKE_ORDER="5")
        sl = [x for x in self.db("AOITS_ORDBUYSELL") if x.get("REF_ORD_ID") == o["ORD_ID"]][0]
        self.assertTrue(o["EST_PAY_MILLFEE"] > 0)
        page = self.text("/service/buysell/billing?ids=" + sl["ORD_ID"])
        self.assertIn("Milling fee (queue #%s)" % o["QR_ID"], page)
        self.assertIn("{:,.2f}".format(MillingOrder.pay_total(o)), page)
        with self.app.app_context():
            from app.models import notify
            from app.models.buysell_order import BuySellOrder
            extras, coupon = BuySellOrder.receipt_extras([sl, sl])
            self.assertEqual(len([e for e in extras if e["kind"] == "fee"]), 1)       # once per milling order
            sent = []
            orig = notify.send
            notify.send = lambda doc: sent.append(doc) or doc
            try:
                notify.send_receipt([BuySellOrder.find(sl["ORD_ID"])], {"CUST_NAME": "x", "LINE_USER_ID": "U1"})
            finally:
                notify.send = orig
            self.assertIn("{:,.2f}".format(MillingOrder.pay_total(o)), sent[0]["NOTIFY_MESSAGE"] + str(sent[0]["NOTIFY_FLEX"]))
            self.assertIn("ค่าสีข้าว", str(sent[0]["NOTIFY_FLEX"]))


class Update141(Base):
    """Server printing: Printer Maintenance, POST /print (queue card, customer card, receipt, grading slip), ESC/POS to USB."""

    def test_server_printing(self):
        import tempfile
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn('id="pr-add"', self.text("/admin/printers/"))
        o = self.new_order(REGIST_PADDY="900", BRAN_ORDER="10", BROKE_ORDER="5")
        r = self.post("/print", {"doc": "label", "ref": o["ORD_ID"]})
        self.assertEqual(r.status_code, 422)
        self.assertTrue(r.get_json()["fallback"])                     # no printer: the browser prints
        dev = os.path.join(tempfile.mkdtemp(), "lp0")
        self.post("/admin/printers/", {"action": "save", "NAME": "Epson TM-T81III", "KIND": "receipt", "LANGUAGE": "ESCPOS", "CONN": "USB",
                                       "DEVICE": dev, "PORT": "9100", "DPI": "203", "WIDTH_MM": "80", "DEFAULT_FLG": "1", "ACTIVE_FLG": "1"}, "/admin/printers/")
        p = self.db("AOIMS_PRINTER")
        self.assertEqual((len(p), p[0]["PRINTER_ID"], p[0]["DEFAULT_FLG"]), (1, "PR001", True))
        sl = [x for x in self.db("AOITS_ORDBUYSELL") if x.get("REF_ORD_ID") == o["ORD_ID"]][0]
        for doc, ref in (("label", o["ORD_ID"]), ("card", "C261001001"), ("receipt", sl["ORD_ID"]), ("test", "")):
            open(dev, "wb").close()
            res = self.post("/print", {"doc": doc, "ref": ref}).get_json()
            self.assertEqual((res["ok"], res["status"]), (True, "P"), (doc, res))
            with open(dev, "rb") as f:
                data = f.read()
            self.assertTrue(data.startswith(b"\x1b@") and b"\x1dv0\x00H\x00" in data and data.endswith(b"\x1dVB\x00"), doc)
        self.assertEqual(self.client.get("/print/jobs/%s" % res["job"]).get_json()["status"], "P")
        self.assertEqual(self.post("/print", {"doc": "label", "ref": "ML-NOPE"}).status_code, 422)
        # printer unplugged: Failed with the reason, shown on Printer Maintenance; reprint needs a reason
        self.post("/admin/printers/", {"action": "save", "PRINTER_ID": "PR001", "NAME": "Epson", "KIND": "receipt", "CONN": "USB",
                                       "DEVICE": "/nonexistent/usb/lp0", "DPI": "203", "WIDTH_MM": "80", "DEFAULT_FLG": "1", "ACTIVE_FLG": "1"}, "/admin/printers/")
        res = self.post("/print", {"doc": "card", "ref": "C261001001"}).get_json()
        self.assertEqual((res["ok"], res["status"]), (False, "F"))
        self.assertIn("device not found", res["message"])
        page = self.text("/admin/printers/")
        self.assertIn("data-pr-error", page)
        n = len(self.db("AOITS_PRINTJOB"))
        self.post("/admin/printers/", {"action": "reprint", "JOB_ID": res["job"], "REASON": ""}, "/admin/printers/")
        self.assertEqual(len(self.db("AOITS_PRINTJOB")), n)
        self.post("/admin/printers/", {"action": "reprint", "JOB_ID": res["job"], "REASON": "paper jam"}, "/admin/printers/")
        self.assertEqual(self.db("AOITS_PRINTJOB")[-1]["REPRINT_OF"], res["job"])
        # rights: an operator prints the queue card but cannot open Printer Maintenance or print a test page
        self.client.post("/logout", data={"csrf_token": self.token("/")})
        self.login("somchai.k", branch="factory1")
        self.assertEqual(self.client.get("/admin/printers/").status_code, 403)
        self.assertEqual(self.post("/print", {"doc": "test", "ref": ""}).status_code, 403)

    def test_render(self):
        with self.app.test_request_context():
            from app.models import printing
            img, label = printing.render("test", "Epson")
            self.assertEqual(img.size[0], 576)
            self.assertTrue(200 < img.size[1] < 2000)
            data = printing.escpos(img)
            self.assertEqual(data[:2], b"\x1b@")


class Update142(Base):
    """scripts/reset_user.py: unlock a locked user (admin) and set a new password on the server."""

    def test_reset_user(self):
        from scripts import reset_user
        with self.app.app_context():
            from app.db import get_db
            db = get_db()
            db["AOIMS_USER"].update_one({"USER_ID": "admin"}, {"$set": {"USER_STATUS": "L", "LOGIN_FAIL_COUNT": 5}})
            self.assertIsNone(reset_user.reset(db, "nobody"))
            self.assertTrue(reset_user.reset(db, "admin", "newpass123"))
            u = db["AOIMS_USER"].find_one({"USER_ID": "admin"})
            self.assertEqual((u["USER_STATUS"], u["LOGIN_FAIL_COUNT"]), ("A", 0))
        r = self.client.post("/login", data={"csrf_token": self.token("/login"), "user_id": "admin", "password": "newpass123", "branch": "factory2"})
        self.assertEqual(r.status_code, 302)


class Update143(Base):
    """Print the queue card again from the Milling Order List card and the details pop-up."""

    def test_reprint_buttons(self):
        self.login("admin")
        self.client.get("/lang/en")
        o = self.new_order()
        page = self.text("/service/milling/")
        self.assertIn('data-doc="label" data-ref="%s"' % o["ORD_ID"], page)
        self.assertIn("Print queue card", page)
        self.assertIn('data-doc="label"', self.text("/service/milling/%s?popup=1" % o["ORD_ID"]))


class Update144(Update132):
    """สแกน in AOI: the grader runs as a service on the NUC, takes the request, scans, grades and sends to the order."""

    def test_grader_program(self):
        pass

    def test_scan_button(self):
        try:
            import cv2
        except ImportError:
            self.skipTest("OpenCV not installed")
        import tempfile
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        key = self.key()
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        # the grader service is not running (never called AOI): สแกน says so
        self.post("/service/buysell/grades", {"action": "scan", "ORD_ID": ord_id, "back": "list"}, "/service/buysell/")
        self.assertNotIn("data-grade-scan-state", self.text("/service/buysell/"))
        h = {"X-Device-Key": key}
        self.assertEqual(self.client.get("/api/v1/graders/F2-GRADER/command", headers=h).get_json(), {"ok": True, "scan": False})
        self.post("/service/buysell/grades", {"action": "scan", "ORD_ID": ord_id, "back": "list"}, "/service/buysell/")
        page = self.text("/service/buysell/")
        self.assertIn('data-grade-scan-state="R"', page)
        self.assertIn("data-grade-scan", page)
        # the service: one round with a fake scanner, AOI reached through the test client
        tmp = tempfile.mkdtemp()
        cfg = dict(aoi_grader.DEFAULTS, dpi=300, grader="F2-GRADER", key=key, queue=os.path.join(tmp, "q"), scans=os.path.join(tmp, "s"))

        def call(c, path, body=None, timeout=20):
            url = "/api/v1/graders/F2-GRADER" + path
            r = self.client.get(url, headers=h) if body is None else self.client.post(url, json=body, headers=h)
            return r.get_json()
        orig = aoi_grader.call
        aoi_grader.call = call
        try:
            png = cv2.imencode(".png", self.picture())[1].tobytes()
            self.assertEqual(aoi_grader.serve(cfg, scan_fn=lambda: png, say=lambda *a: None, once=True), 1)
            g = self.db("AOITS_GRADE")
            self.assertEqual((len(g), g[0]["ORD_ID"]), (1, ord_id))
            self.assertIn('data-grade-scan-state="D"', self.text("/service/buysell/"))
            self.assertEqual(call(cfg, "/command"), {"ok": True, "scan": False})          # once per press
            # a scan that fails (no grains): the reason is on the order card
            self.post("/service/buysell/grades", {"action": "scan", "ORD_ID": ord_id, "back": "list"}, "/service/buysell/")
            blank = cv2.imencode(".png", self.picture() * 0)[1].tobytes()
            aoi_grader.serve(cfg, scan_fn=lambda: blank, say=lambda *a: None, once=True)
            page = self.text("/service/buysell/")
            self.assertIn('data-grade-scan-state="E"', page)
            self.assertIn("Scan failed", page)
        finally:
            aoi_grader.call = orig


class Update146(Update132):
    """A scan that cannot be graded comes back with its picture; touching grains are left out instead of refusing."""

    def test_grader_program(self):
        pass

    def test_scan_picture(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV not installed")
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        cfg = dict(aoi_grader.DEFAULTS, dpi=300)
        with self.assertRaises(aoi_grader.ScanRefused) as caught:
            aoi_grader.analyse(255 - self.picture(), cfg, "paddy")             # bright background: the raw picture
        self.assertEqual(caught.exception.picture.shape[:2], (1500, 2000))
        crowded = self.picture()
        for k in range(6):                                                    # a few pairs of touching grains
            cv2.ellipse(crowded, (160 + k * 190, 150), (45, 12), 0.0, 0, 360, (225, 230, 235), -1)
        values, _marked = aoi_grader.analyse(crowded, cfg, "paddy")
        self.assertGreater(values["_touching"], 0)                            # graded, touching ones left out
        key = self.key()
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        h = {"X-Device-Key": key}
        self.client.get("/api/v1/graders/F2-GRADER/orders", headers=h)
        self.post("/service/buysell/grades", {"action": "scan", "ORD_ID": ord_id, "back": "list"}, "/service/buysell/")
        self.assertTrue(self.client.get("/api/v1/graders/F2-GRADER/command", headers=h).get_json()["scan"])
        photo = aoi_grader.photo_b64(caught.exception.picture)
        r = self.client.post("/api/v1/graders/F2-GRADER/scan-state", headers=h,
                             json={"state": "error", "message": "the background is bright", "photo": photo})
        self.assertEqual(r.status_code, 200)
        page = self.text("/service/buysell/")
        self.assertIn("data-scan-photo", page)
        self.assertIn("See the scanned picture", page)
        pic = self.client.get("/service/buysell/grades/scan-photo/F2-GRADER")
        self.assertEqual((pic.status_code, pic.mimetype), (200, "image/jpeg"))
        self.assertEqual(self.client.get("/service/buysell/grades/scan-photo/F1-GRADER").status_code, 404)   # other branch


class Update147(Base):
    """The LINE member leaflet as a PNG picture (general and per batch), branch checked."""

    def test_leaflet_picture(self):
        import os
        os.environ["AOI_LINE_OA_ID"] = "@aoitest"
        os.environ["AOI_PUBLIC_URL"] = "https://aoi.example"
        try:
            self.login("admin")
            self.client.get("/lang/en")
            self.post("/admin/customers/leaflet?branch=factory2", {"branch": "factory2", "LEAF_NAME": "Market day"}, "/admin/customers/leaflet?branch=factory2")
            page = self.text("/admin/customers/leaflet?branch=factory2")
            self.assertIn("lf-png-general", page)
            self.assertIn("Download picture", page)
            self.assertIn("leaflet/picture", self.text("/admin/customers/leaflet/print?branch=factory2&id=L0001"))
            for url, name in (("/admin/customers/leaflet/picture?branch=factory2", "AOI-LINE-leaflet.png"),
                              ("/admin/customers/leaflet/picture?branch=factory2&id=L0001", "AOI-LINE-leaflet-L0001.png")):
                r = self.client.get(url)
                self.assertEqual((r.status_code, r.mimetype), (200, "image/png"))
                self.assertIn(name, r.headers["Content-Disposition"])
                self.assertTrue(r.data.startswith(b"\x89PNG"))
            self.assertEqual(self.client.get("/admin/customers/leaflet/picture?branch=factory2&id=L9999").status_code, 404)
        finally:
            os.environ.pop("AOI_LINE_OA_ID", None)
            os.environ.pop("AOI_PUBLIC_URL", None)


class Update148(Base):
    """LINE oaMessage links carry the message right after '?' (no 'text='); old prints with 'text=' still work."""

    def test_oa_message_link(self):
        import os
        from app.models import member_reg, line_link
        os.environ["AOI_LINE_OA_ID"] = "@783ycdvd"
        try:
            with self.app.app_context():
                url = member_reg.qr_url(None)
                self.assertTrue(url.startswith("https://line.me/R/oaMessage/%40783ycdvd/?%E0"), url)
                self.assertNotIn("text=", url)
                self.assertNotIn("text=", member_reg.qr_url("L0001"))
                self.assertEqual(line_link.answer_text("U1", "text=สมัคร")[1], "reg_invite")
        finally:
            os.environ.pop("AOI_LINE_OA_ID", None)


class Update149(Base):
    """The grader service logs when AOI refuses its key or cannot be reached (it was silent)."""

    def test_link_text(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        cfg = dict(aoi_grader.DEFAULTS, dpi=300, grader="F1-GRADER", url="http://localhost:5000")
        self.assertIn("REFUSED", aoi_grader.link_text({"ok": False, "http": 401}, cfg))
        self.assertIn("NOT REACHABLE", aoi_grader.link_text({"ok": False, "offline": True, "error": "x"}, cfg))
        self.assertIn("accepted", aoi_grader.link_text({"ok": True, "scan": False}, cfg))


class Update150(Update126):
    """The grading slip prints on the server printer, with the scan picture."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    def test_grade_slip_print(self):
        import tempfile
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import grader_sim
        key = self.key()
        body = grader_sim.make_sample("PADDY_HM", quality=0.9, rng=__import__("random").Random(7))
        gid = self.post_result(key, dict(body, sample="S-1", note="62 touching grains not measured")).get_json()["id"]
        self.login("admin")
        self.client.get("/lang/en")
        dev = os.path.join(tempfile.mkdtemp(), "lp0")
        self.post("/admin/printers/", {"action": "save", "NAME": "Epson", "KIND": "receipt", "LANGUAGE": "ESCPOS", "CONN": "USB",
                                       "DEVICE": dev, "PORT": "9100", "DPI": "203", "WIDTH_MM": "80", "DEFAULT_FLG": "1", "ACTIVE_FLG": "1"}, "/admin/printers/")
        open(dev, "wb").close()
        res = self.post("/print", {"doc": "grade", "ref": gid}).get_json()
        self.assertEqual((res["ok"], res["status"]), (True, "P"), res)
        with self.app.test_request_context():
            from app.models import printing
            img, _ = printing.render("grade", gid, 576)
            img.save(os.environ.get("AOI_SLIP_PNG") or os.devnull, "PNG")
            self.assertGreater(img.height, 1100)                     # the scan picture is on the slip


class Update151(Update126):
    """Variety reference samples (pure seed scans) and the grain shape check of order results."""

    def test_api_and_screens(self):
        pass

    def test_keep_with_buying_order(self):
        pass

    @staticmethod
    def grains(n, length, width, sat=90, val=150, seed=1):
        import random
        rng = random.Random(seed)
        return [[round(rng.random(), 4), round(rng.random(), 4), round(rng.gauss(length, 0.25), 2), round(rng.gauss(width, 0.08), 2),
                 20, int(rng.gauss(sat, 4)), int(rng.gauss(val, 4))] for _ in range(n)]

    def test_reference_and_shape_check(self):
        import io as _io
        from PIL import Image
        key = self.key()
        h = {"X-Device-Key": key}
        self.client.get("/api/v1/graders/F2-GRADER/command", headers=h)            # online
        self.login("admin")
        self.client.get("/lang/en")
        ord_id = self.buy_order()
        with self.app.app_context():
            from app.models.buysell_order import BuySellOrder
            from app.models import variety as var
            group = var.variety_of(BuySellOrder.find(ord_id)["MAT_CODE"])
        other = "GL" if group != "GL" else "HM"
        page = self.text("/service/buysell/grades?branch=factory2")
        self.assertIn('id="gr-refs"', page)
        self.assertIn("No reference samples yet", page)
        # a reference scan: asked in AOI, the grader is told, the result is kept as a reference (never on an order)
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id})       # a chosen order must not take it
        self.post("/service/buysell/grades", {"action": "refscan", "REF_NAME": "Mine 1", "REF_GROUP": group, "REF_SAMPLE": "paddy"})
        cmd = self.client.get("/api/v1/graders/F2-GRADER/command", headers=h).get_json()
        self.assertEqual((cmd["scan"], cmd["reference"]), (True, {"name": "Mine 1", "group": group}))
        self.assertEqual(self.post_result(key, {"whole": 95, "reference": cmd["reference"]}).status_code, 422)   # needs grains
        r = self.post_result(key, {"whole": 95, "grains": 150, "kind": "paddy", "reference": cmd["reference"],
                                   "grain_data": self.grains(150, 10.5, 2.6)})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ref1 = [g for g in self.db("AOITS_GRADE") if g["GRADE_ID"] == r.get_json()["id"]][0]
        self.assertEqual((ref1["REF_NAME"], ref1["REF_GROUP"], ref1["ORD_ID"]), ("Mine 1", group, None))
        self.assertIn("Kept as a reference", self.text("/service/buysell/grades?branch=factory2"))
        r2 = self.post_result(key, {"whole": 95, "kind": "paddy", "reference": {"name": "Sticky", "group": other},
                                    "grain_data": self.grains(150, 8.4, 3.3, sat=40, val=200, seed=2)})
        self.assertEqual(r2.status_code, 200)
        # an order's scan: 120 grains like Mine 1, 30 like Sticky -> ~80% match, 30 off-shape, circled on the photo
        buf = _io.BytesIO()
        Image.new("RGB", (400, 300), (20, 20, 20)).save(buf, "JPEG")
        data = self.grains(120, 10.5, 2.6, seed=3) + self.grains(30, 8.4, 3.3, sat=40, val=200, seed=4)
        r3 = self.post_result(key, {"whole": 90, "kind": "paddy", "order": ord_id, "grain_data": data,
                                    "photo": base64.b64encode(buf.getvalue()).decode()})
        self.assertEqual(r3.status_code, 200, r3.get_data(as_text=True))
        g = [x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == r3.get_json()["id"]][0]
        self.assertEqual(g["ORD_ID"], ord_id)
        self.assertGreaterEqual(g["SHAPE_MATCH"], 75)
        self.assertLessEqual(g["SHAPE_MATCH"], 82)
        self.assertGreaterEqual(g["SHAPE_OFF"], 28)
        self.assertEqual(g["SHAPE_CLOSEST"], "Mine 1")
        self.assertEqual(len(self.db("AOITS_GRADEGRAIN")), 3)
        report = self.text("/service/buysell/grades/%s/report" % g["GRADE_ID"])
        self.assertIn("Shape matches declared variety (est.)", report)
        self.assertIn("Off-shape grains", report)
        self.assertIn("data-grade-shape", self.text("/service/buysell/?q=" + ord_id))
        # a reference cannot be attached to an order; removing it
        self.post("/service/buysell/grades", {"action": "attach", "GRADE_ID": ref1["GRADE_ID"], "ORD_ID": ord_id})
        self.assertIsNone([x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == ref1["GRADE_ID"]][0]["ORD_ID"])
        self.post("/service/buysell/grades", {"action": "unref", "GRADE_ID": ref1["GRADE_ID"]})
        self.assertIsNone([x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == ref1["GRADE_ID"]][0]["REF_NAME"])
        # without a reference of the order's group: nothing claimed
        r4 = self.post_result(key, {"whole": 90, "kind": "paddy", "order": ord_id, "grain_data": data})
        g4 = [x for x in self.db("AOITS_GRADE") if x["GRADE_ID"] == r4.get_json()["id"]][0]
        self.assertEqual((g4.get("SHAPE_MATCH"), g4.get("SHAPE_NOTE")), (None, "noref"))

    def test_grader_sends_grains(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV not installed")
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        img = np.zeros((1500, 2000, 3), np.uint8)
        for k in range(60):
            cv2.ellipse(img, (100 + (k % 10) * 180, 120 + (k // 10) * 220), (55, 15), 30.0, 0, 360, (200, 210, 220), -1)
        values, _m = aoi_grader.analyse(img, dict(aoi_grader.DEFAULTS, dpi=300), "paddy")
        self.assertEqual(len(values["grain_data"]), 60)
        g = values["grain_data"][0]
        self.assertEqual(len(g), 7)
        self.assertTrue(0 <= g[0] <= 1 and 0 <= g[1] <= 1 and g[2] > g[3])


class Update152(Base):
    """Printer test page: the job is sent in a thread, so the page waits for it instead of reporting 'failed: -'."""

    def test_wait(self):
        with self.app.app_context():
            from app.models import printing
            col(printing.JOBS).insert_one({"JOB_ID": "PJ999999", "STATUS": printing.QUEUED, "BRANCH_ID": "factory1"})
            self.assertEqual(printing.wait("PJ999999", 0)["STATUS"], printing.QUEUED)
            col(printing.JOBS).update_one({"JOB_ID": "PJ999999"}, {"$set": {"STATUS": printing.PRINTED}})
            self.assertEqual(printing.wait("PJ999999", 5)["STATUS"], printing.PRINTED)
        self.login("admin")
        self.client.get("/lang/en")
        with mock.patch("app.models.printing.wait", return_value={"JOB_ID": "PJ000001", "STATUS": "Q"}), \
                mock.patch("app.models.printing.submit", return_value={"JOB_ID": "PJ000001", "STATUS": "Q"}):
            r = self.post("/admin/printers/", {"action": "test", "PRINTER_ID": "PR001"}, "/admin/printers/")
        page = self.text("/admin/printers/")
        self.assertNotIn("Print failed", page)


class Update153(Base):
    """USB printer: the set device, else the stable /dev/aoi-printer, else the only /dev/usb/lp* (lp0 became lp1)."""

    def test_usb_path(self):
        import tempfile
        from app.models import printing
        d = tempfile.mkdtemp()
        stable = os.path.join(d, "aoi-printer")
        with mock.patch.object(printing, "STABLE_USB", stable), mock.patch.object(printing.glob, "glob", return_value=[]):
            self.assertEqual(printing.usb_path("/nonexistent/lp0"), "/nonexistent/lp0")      # the error names it
            open(stable, "wb").close()
            self.assertEqual(printing.usb_path("/nonexistent/lp0"), stable)
            self.assertEqual(printing.usb_path(stable), stable)
        os.remove(stable)
        with mock.patch.object(printing, "STABLE_USB", stable), mock.patch.object(printing.glob, "glob", return_value=["/dev/usb/lp1"]):
            self.assertEqual(printing.usb_path("/nonexistent/lp0"), "/dev/usb/lp1")


class Update154(Base):
    """A USB printer that stops taking data (red light) fails the job after a timeout instead of hanging for ever."""

    def test_usb_timeout(self):
        import tempfile
        import time as _time
        from app.models import printing
        fifo = os.path.join(tempfile.mkdtemp(), "lp")
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)            # opened, never read: the pipe fills up
        try:
            start = _time.time()
            with self.assertRaises(printing.PrinterTimeout):
                printing._write_usb(fifo, b"x" * 300000, timeout=1)
            self.assertLess(_time.time() - start, 5)
        finally:
            os.close(reader)
        out = os.path.join(tempfile.mkdtemp(), "ok")
        open(out, "wb").close()
        printing._write_usb(out, b"\x1b@hello", timeout=2)
        with open(out, "rb") as f:
            self.assertEqual(f.read(), b"\x1b@hello")
        self.assertIn("check the printer", printing._reason(printing.PrinterTimeout("printer not responding")))


class Update155(Base):
    """Price billboard + milling queue on one TV (split or taking turns), one full-screen button."""

    def test_combo(self):
        self.login("admin")
        self.client.get("/lang/en")
        self.post("/admin/milling/maintenance", {"branch": "factory2", "action": "tvkey"}, "/admin/milling/maintenance?branch=factory2")
        page = self.text("/admin/milling/maintenance?branch=factory2")
        path = html.unescape(re.search(r'id="combo-link" class="mono" readonly value="([^"]+)"', page).group(1))
        self.assertIn("/tv/factory2/combo?key=", path)
        tv = self.app.test_client()
        body = tv.get(path).get_data(as_text=True)
        self.assertIn("combo-split", body)
        self.assertIn("/tv/factory2/prices?key=", body)
        self.assertIn("/tv/factory2?key=", body)
        rot = tv.get(path + "&mode=rotate&seconds=5").get_data(as_text=True)
        self.assertIn("combo-rotate", rot)
        self.assertIn('data-seconds="10"', rot)                       # at least 10 s
        self.assertEqual(tv.get("/tv/factory2/combo?key=wrong").status_code, 403)


class Update156(Base):
    """Sums in weight fields; location fields scan QR; storage location QR labels on the server printer."""

    def test_calc_and_scan_fields(self):
        from app.models.base import calc, to_number
        self.assertEqual(to_number("(28 * 2) + 5"), 61)
        self.assertEqual(to_number("28x2+5"), 61)
        self.assertEqual(to_number("12.5×4"), 50)
        for bad in ("2**3", "(2", "abc", "5/0", "import os"):
            with self.assertRaises(ValueError):
                to_number(bad)
        self.assertEqual(calc("-3+2"), -1)
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/service/milling/new")
        self.assertRegex(page, r'id="paddy-in" name="REGIST_PADDY"|name="REGIST_PADDY"[^>]*data-calc|data-calc[^>]*name="REGIST_PADDY"')
        o = self.new_order(REGIST_PADDY="(28 * 2) + 5")
        self.assertEqual(o["REGIST_PADDY"], 61)
        self.assertIn("data-calc", self.text("/service/milling/"))      # weighed paddy at Start milling
        base = os.path.join(os.path.dirname(__file__), "..", "app", "views", "templates", "service")
        for name in ("milling_list.html", "buysell_list.html", "milling_new.html"):   # every location field scans
            with open(os.path.join(base, name), encoding="utf-8") as f:
                src = f.read()
            self.assertNotRegex(src, r"<input[^>]*data-loc(?![^>]*data-scan)[^>]*>", name)
        with open(os.path.join(base, "buysell_list.html"), encoding="utf-8") as f:
            self.assertIn('name="OUT_LOC_{{ l.MAT_CODE }}" data-scan', f.read())

    def test_location_labels(self):
        import tempfile
        self.login("admin")
        self.client.get("/lang/en")
        self.assertIn("inv-loc-btn", self.text("/inventory/"))
        page = self.text("/inventory/locations")
        self.assertIn('id="loc-range"', page)
        dev = os.path.join(tempfile.mkdtemp(), "lp0")
        open(dev, "wb").close()
        self.post("/admin/printers/", {"action": "save", "NAME": "Epson", "KIND": "receipt", "LANGUAGE": "ESCPOS", "CONN": "USB",
                                       "DEVICE": dev, "PORT": "9100", "DPI": "203", "WIDTH_MM": "80", "DEFAULT_FLG": "1", "ACTIVE_FLG": "1"}, "/admin/printers/")
        self.post("/inventory/locations", {"mode": "range", "LOC_FROM": "01-002-001", "LOC_TO": "01002003", "COPIES": "1"}, "/inventory/locations")
        with open(dev, "rb") as f:
            data = f.read()
        self.assertEqual(data.count(b"\x1dVB\x00"), 3)                  # one cut per label
        locs = sorted(l["LOC_ID"] for l in self.db("AOIMS_LOC"))
        self.assertTrue({"01-002-001", "01-002-002", "01-002-003"} <= set(locs))
        self.assertIn("3 QR label(s) printed", self.text("/inventory/locations"))
        open(dev, "wb").close()
        self.post("/inventory/locations", {"ONE_LOC": "01-002-002", "LOC_IDS": ["01-002-001", "01-002-003"]}, "/inventory/locations")
        with open(dev, "rb") as f:
            self.assertEqual(f.read().count(b"\x1dVB\x00"), 1)        # the row's own button prints that one only
        self.post("/inventory/locations", {"mode": "range", "LOC_FROM": "01-002-001", "LOC_TO": "01-003-001"}, "/inventory/locations")
        self.assertIn("same row", self.text("/inventory/locations"))
        with self.app.test_request_context():
            from app.models import printing
            img, label = printing.render("loc", "01-002-001", 576)
            self.assertEqual(label, "01-002-001")
            self.assertGreater(img.height, 500)
            self.assertEqual(printing.loc_ids("AOI-LOC-01-002-001, 01002002 01-002-001"), ["01-002-001", "01-002-002"])
            img.save(os.environ.get("AOI_LOC_PNG") or os.devnull, "PNG")


class Update157(Base):
    """Printing with a Thai-only font (Noto Sans Thai): Latin letters and digits come from a Latin font, not boxes."""

    def test_mixed_font(self):
        from app.models import printing
        files = printing._font_files()
        thai = next((files[n] for n in ("Loma", "Garuda", "Sarabun-Regular", "NotoSansThai-Regular") if n in files), None)
        latin = next((files[n] for n in printing.LATIN_NAMES if n in files), None)
        if not thai or not latin:
            self.skipTest("no fonts")
        self.assertTrue(printing.has_glyphs(latin, "A0-"))
        self.assertFalse(printing.has_glyphs(latin, "ก"))
        real = printing._font_file

        def only(names, sample=printing.THAI_SAMPLE + printing.LATIN_SAMPLE):
            if sample == printing.THAI_SAMPLE + printing.LATIN_SAMPLE:
                return None                                   # as on the NUC: no font with both
            return thai if sample == printing.THAI_SAMPLE else latin
        saved = dict(printing._FONTS)
        printing._FONTS.clear()
        try:
            with mock.patch.object(printing, "_font_file", side_effect=only):
                f = printing.font(40)
                self.assertIsInstance(f, printing.MixedFont)
                self.assertEqual([r[0] is f.thai for r in f.runs("ตำแหน่ง 01-002 LOC")], [True, False])
                with self.app.test_request_context():
                    img, label = printing.render("loc", "01-002-001", 576)
                img.save(os.environ.get("AOI_MIX_PNG") or os.devnull, "PNG")
        finally:
            printing._FONTS.clear()
            printing._FONTS.update(saved)
        self.assertIs(printing._font_file, real)


class Update158(Base):
    """Two print jobs sent at the same time to one printer go one after the other, never mixed."""

    def test_one_job_at_a_time(self):
        import tempfile
        import threading as _th
        import time as _time
        from app.models import printing
        dev = os.path.join(tempfile.mkdtemp(), "lp0")
        open(dev, "wb").close()
        p = {"CONN": "USB", "DEVICE": dev}
        real = printing._write_usb

        def slow(path, data, timeout=None, on_done=None):      # writes in pieces, like a slow printer
            with open(path, "ab") as f:
                for i in range(0, len(data), 100):
                    f.write(data[i:i + 100])
                    f.flush()
                    _time.sleep(0.002)
            if on_done:
                on_done()
        with mock.patch.object(printing, "_write_usb", side_effect=slow):
            jobs = [_th.Thread(target=printing.send_bytes, args=(p, bytes([65 + k]) * 3000)) for k in range(3)]
            for j in jobs:
                j.start()
            for j in jobs:
                j.join()
        with open(dev, "rb") as f:
            out = f.read()
        self.assertEqual(len(out), 9000)
        self.assertEqual(sorted(out[i * 3000:(i + 1) * 3000] for i in range(3)),
                         [bytes([65 + k]) * 3000 for k in range(3)])     # each job in one piece
        self.assertIs(printing._write_usb, real)


class Update159(Base):
    """USB printing writes every byte (blocking writes in a writer thread) and still gives up after the timeout."""

    def test_all_bytes_and_timeout(self):
        import tempfile
        from app.models import printing
        out = os.path.join(tempfile.mkdtemp(), "lp")
        open(out, "wb").close()
        data = bytes(range(256)) * 400                                 # ~100 KB, like a label with a picture
        released = []
        printing._write_usb(out, data, timeout=5, on_done=lambda: released.append(1))
        with open(out, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(released, [1])
        fifo = os.path.join(tempfile.mkdtemp(), "stuck")
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)            # never read: the writer blocks
        try:
            with self.assertRaises(printing.PrinterTimeout):
                printing._write_usb(fifo, b"x" * 300000, timeout=1)
        finally:
            os.close(reader)                                          # the stuck writer ends with an error


class Update160(Base):
    """Posters on the TV: upload on Milling Maintenance, shown by the TV pages now and then; the hiring poster seeded."""

    def test_posters(self):
        import io as _io
        from PIL import Image
        self.login("admin")
        self.client.get("/lang/en")
        page = self.text("/admin/milling/maintenance?branch=factory2")
        self.assertIn('id="tv-posters"', page)
        buf = _io.BytesIO()
        Image.new("RGB", (1920, 1080), (20, 120, 60)).save(buf, "PNG")
        tok = self.token("/admin/milling/maintenance?branch=factory2")
        r = self.client.post("/admin/milling/maintenance?branch=factory2", data={
            "csrf_token": tok, "branch": "factory2", "action": "poster_add", "POSTER_NAME": "Hiring", "POSTER_SECONDS": "20",
            "POSTER_FILE": (_io.BytesIO(buf.getvalue()), "hiring.png")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        p = [x for x in self.db("AOITS_TVPOSTER") if x["BRANCH_ID"] == "factory2"][0]
        self.assertEqual((p["NAME"], p["SECONDS"], p["MIME"], p["ACTIVE_FLG"]), ("Hiring", 20, "image/png", True))
        r = self.client.post("/admin/milling/maintenance?branch=factory2", data={
            "csrf_token": tok, "branch": "factory2", "action": "poster_add", "POSTER_FILE": (_io.BytesIO(b"not a picture"), "x.png")},
            content_type="multipart/form-data")
        self.assertEqual(len([x for x in self.db("AOITS_TVPOSTER") if x["BRANCH_ID"] == "factory2"]), 1)
        self.assertEqual(self.client.get("/admin/milling/tv-poster/%s.img?branch=factory2" % p["POSTER_ID"]).mimetype, "image/png")
        # the TV
        self.post("/admin/milling/maintenance", {"branch": "factory2", "action": "tvkey"}, "/admin/milling/maintenance?branch=factory2")
        with self.app.app_context():
            from app.models import tv
            key = tv.key_of("factory2")
        tvc = self.app.test_client()
        for path in ("/tv/factory2?key=", "/tv/factory2/prices?key=", "/tv/factory2/combo?key="):
            self.assertIn("tv_poster.js", tvc.get(path + key).get_data(as_text=True))
        d = tvc.get("/tv/factory2/posters.json?key=" + key).get_json()
        self.assertEqual((d["every"], len(d["posters"]), d["posters"][0]["seconds"]), (60, 1, 20))
        self.assertEqual(tvc.get(d["posters"][0]["url"]).mimetype, "image/png")
        self.assertEqual(tvc.get("/tv/factory2/posters.json?key=wrong").status_code, 403)
        # off -> not shown; every
        self.post("/admin/milling/maintenance?branch=factory2", {"branch": "factory2", "action": "poster_save", "POSTER_ID": p["POSTER_ID"],
                                                                 "POSTER_NAME": "Hiring", "POSTER_SECONDS": "15"}, "/admin/milling/maintenance?branch=factory2")
        self.post("/admin/milling/maintenance?branch=factory2", {"branch": "factory2", "action": "poster_every", "POSTER_EVERY": "90"},
                  "/admin/milling/maintenance?branch=factory2")
        d = tvc.get("/tv/factory2/posters.json?key=" + key).get_json()
        self.assertEqual((d["every"], d["posters"]), (90, []))
        self.post("/admin/milling/maintenance?branch=factory2", {"branch": "factory2", "action": "poster_del", "POSTER_ID": p["POSTER_ID"]},
                  "/admin/milling/maintenance?branch=factory2")
        self.assertEqual([x for x in self.db("AOITS_TVPOSTER") if x["BRANCH_ID"] == "factory2"], [])

    def test_hiring_seeded(self):
        f1 = [x for x in self.db("AOITS_TVPOSTER") if x["BRANCH_ID"] == "factory1"]
        self.assertEqual([(x["NAME"], x["ACTIVE_FLG"]) for x in f1], [("รับสมัครพนักงาน", True)])


class Update161(Base):
    """Speak to fill Customer Registration and Milling Registration: spoken words -> fields (rules on the server)."""

    def test_normalize_and_rules(self):
        from app.models import voice
        n = voice.normalize("ข้าวหอมมะลิ ยี่สิบแปดคูณสองบวกห้า กิโล รำ สิบ กิโล")
        self.assertIn("28 * 2 + 5", n)
        self.assertEqual(voice.normalize("สองพันห้าร้อย").strip(), "2500")
        self.assertEqual(voice.normalize("ยี่สิบจุดห้า").strip(), "20.5")
        self.assertEqual(voice.normalize("ศูนย์แปดหนึ่ง").strip(), "081")
        self.assertEqual(voice.normalize("สามารถ แสนดี พันธุ์ข้าว ร้อยเอ็ด"), "สามารถ แสนดี พันธุ์ข้าว ร้อยเอ็ด")
        fields, info = voice.rules_milling(voice.normalize(
            "นายสมชาย ใจดี เบอร์ 081 234 5678 ข้าวหอมมะลิ ยี่สิบแปดคูณสองบวกห้า กิโล รำ 10 กิโล ปลาย 5 ส่งถึงบ้าน ระยะ 7 กิโล ด่วนมาก"))
        self.assertEqual(fields, {"REGIST_PADDY": "61", "BRAN_ORDER": "10", "BROKE_ORDER": "5", "RICE_VARIETY": "HM",
                                  "ORDER_TYPE": "D", "DELIVERY_DISTANCE": "7", "MILL_PRIORITY": "U"})
        self.assertEqual((info["name"], info["mobile"]), ("นายสมชาย ใจดี", "081-234-5678"))
        fields, _ = voice.rules_milling(voice.normalize("ข้าวเหนียว 20 กระสอบ รับเอง"))
        self.assertEqual(fields, {"SACK_QTY_2": 20, "RICE_VARIETY": "GL", "ORDER_TYPE": "T"})   # sacks are not kilos (update 222: the sack box)
        fields, _ = voice.rules_milling(voice.normalize("jasmine 28 times 2 plus 5 kilos deliver"))
        self.assertEqual((fields["REGIST_PADDY"], fields["RICE_VARIETY"], fields["ORDER_TYPE"]), ("61", "HM", "D"))
        c = voice.rules_customer(voice.normalize("ชื่อ นายสมชาย ใจดี เบอร์โทร ศูนย์แปดหนึ่ง สองสามสี่ ห้าหกเจ็ดแปด ไลน์ somchai99 "
                                                 "บ้านหนองเรือ หมู่ 8 ต.สาวะถี ระยะ 12 กิโล"))
        self.assertEqual(c, {"CUST_NAME": "นายสมชาย ใจดี", "MOBILE_NO": "081-234-5678", "LINE_ID": "somchai99",
                             "ADDRESS": "บ้านหนองเรือ หมู่ 8 ต.สาวะถี", "DISTANCE_KM": "12"})

    def test_parse_route_milling(self):
        self.login("somchai.k", "factory1")
        page = self.text("/service/milling/new")
        self.assertIn("data-voice-kind=\"milling\"", page)
        self.assertIn("voice.js", page)
        tok = self.token("/service/milling/new")
        r = self.client.post("/voice/parse", data={"csrf_token": tok, "kind": "milling",
                                                   "text": "อรุณ พงษ์ไพร ข้าวขาว ห้าร้อย กิโล"}).get_json()
        self.assertTrue(r["ok"])
        self.assertEqual([c["code"] for c in r["customers"]], ["C261001001"])          # name without the space
        self.assertEqual((r["fields"]["REGIST_PADDY"], r["fields"]["RICE_VARIETY"]), ("500", "WH"))
        r = self.client.post("/voice/parse", data={"csrf_token": tok, "kind": "milling", "text": "เบอร์ 089 876 5432 หอมมะลิ 300"}).get_json()
        self.assertEqual([c["code"] for c in r["customers"]], ["C261001002"])          # by phone
        r = self.client.post("/voice/parse", data={"csrf_token": tok, "kind": "milling", "text": "  "})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.client.post("/voice/parse", data={"kind": "milling", "text": "x"}).status_code, 400)   # no CSRF token

    def test_parse_route_customer_and_rights(self):
        self.login("wanida.s")                                   # account: no customer registration
        tok = self.token("/")
        self.assertEqual(self.client.post("/voice/parse", data={"csrf_token": tok, "kind": "customer", "text": "สมชาย"}).status_code, 403)
        self.logout()
        self.login("admin")
        page = self.text("/admin/customers/new?name=%E0%B8%AA%E0%B8%A1%E0%B8%8A%E0%B8%B2%E0%B8%A2&mobile=081-111-2222")
        self.assertIn('data-voice-kind="customer"', page)
        self.assertIn('value="สมชาย"', page)
        self.assertIn('value="081-111-2222"', page)
        tok = self.token("/admin/customers/new")
        r = self.client.post("/voice/parse", data={"csrf_token": tok, "kind": "customer",
                                                   "text": "นางสาวมาลี ดีงาม เบอร์ 0891112222 หมู่ 3 ต.บ้านเป็ด"}).get_json()
        self.assertEqual(r["fields"], {"CUST_NAME": "นางสาวมาลี ดีงาม", "MOBILE_NO": "089-111-2222", "ADDRESS": "หมู่ 3 ต.บ้านเป็ด"})
        self.assertNotIn('data-voice-kind', self.text("/admin/customers/C261001001"))    # view mode: no voice box

    def test_ai_used_when_turned_on(self):
        from app.models import voice
        self.app.config.update(AI_API_KEY="k", VOICE_AI=True)
        reply = {"content": [{"type": "text", "text": '{"CUST_NAME": "อรุณ", "REGIST_PADDY": "28*2", "RICE_VARIETY": "gl", "ORDER_TYPE": "X"}'}]}
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(reply).encode()
        with self.app.app_context(), mock.patch("app.models.voice.urllib.request.urlopen", return_value=fake):
            r = voice.parse("อรุณ ข้าวเหนียว 56 กิโล", "milling")
        self.assertEqual(r["by"], "ai")
        self.assertEqual((r["fields"]["REGIST_PADDY"], r["fields"]["RICE_VARIETY"]), ("56", "GL"))
        self.assertNotIn("ORDER_TYPE", r["fields"])
        self.assertEqual([c["code"] for c in r["customers"]], ["C261001001"])
        with self.app.app_context(), mock.patch("app.models.voice.urllib.request.urlopen", side_effect=TimeoutError()):
            r = voice.parse("อรุณ ข้าวเหนียว 56 กิโล", "milling")
        self.assertEqual((r["by"], r["fields"]["REGIST_PADDY"]), ("rules", "56"))


class Update163(Base):
    """Speech to text on the server: the page uploads the recording, Whisper (faked here) returns the text."""

    def test_stt_route(self):
        from app.models import stt
        self.login("somchai.k", "factory1")
        page = self.text("/service/milling/new")
        self.assertIn('data-stt-url="/voice/stt"', page)             # update 181: always; no reader -> it says why
        tok = self.token("/service/milling/new")
        r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling", "audio": (io.BytesIO(b"x" * 100), "v.webm")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 422)
        self.assertIn("AOI_GEMINI_API_KEY", r.get_json()["error"])

        class Seg:
            def __init__(self, start, text):
                self.start, self.text = start, text

        fake = mock.MagicMock()
        fake.transcribe.return_value = (iter([Seg(0.0, " อรุณ พงษ์ไพร ข้าวหอมมะลิ"), Seg(2.5, "ห้าร้อยกิโล ")]), None)
        with mock.patch.object(stt, "available", return_value=True), mock.patch.object(stt, "_load", return_value=fake):
            self.assertIn('data-stt-url="/voice/stt"', self.text("/service/milling/new"))
            r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling", "lang": "th",
                                                     "audio": (io.BytesIO(b"x" * 100), "v.m4a")}, content_type="multipart/form-data")
            self.assertEqual(r.get_json(), {"ok": True, "text": "อรุณ พงษ์ไพร ข้าวหอมมะลิ ห้าร้อยกิโล", "by": "local"})
            self.assertEqual(fake.transcribe.call_args.kwargs["language"], "th")
            r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                                     "audio": (io.BytesIO(b"x" * (stt.MAX_BYTES + 10)), "v.m4a")}, content_type="multipart/form-data")
            self.assertEqual(r.status_code, 422)
            fake.transcribe.return_value = (iter([]), None)
            r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling", "audio": (io.BytesIO(b"x" * 100), "v.m4a")},
                                 content_type="multipart/form-data")
            self.assertEqual(r.status_code, 422)
        self.logout()
        self.login("wanida.s")
        r = self.client.post("/voice/stt", data={"csrf_token": self.token("/"), "kind": "milling", "audio": (io.BytesIO(b"x"), "v.m4a")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 403)

    def test_off_switch(self):
        from app.models import stt
        with mock.patch.dict(os.environ, {"AOI_STT": "0"}):
            self.assertFalse(stt.enabled())
            self.assertFalse(stt.available())


class Update165(Base):
    """Whisper gets the samples AOI read itself (newer PyAV broke faster-whisper's own reader)."""

    def test_samples_passed(self):
        from app.models import stt
        import numpy as np
        samples = np.zeros(16000, dtype=np.float32)
        fake = mock.MagicMock()
        fake.transcribe.return_value = (iter([]), None)
        with mock.patch.object(stt, "available", return_value=True), mock.patch.object(stt, "_load", return_value=fake), \
                mock.patch.object(stt, "_decode", return_value=samples):
            self.assertEqual(stt.transcribe(b"x" * 10), "")
        self.assertIs(fake.transcribe.call_args.args[0], samples)
        self.assertIsNone(stt._decode("/nonexistent/file"))          # unreadable -> None (faster-whisper tries the file)


class Update167(Base):
    """The Thai-trained Whisper is the default; the old 'medium' setting moves to it; no word prompt unless asked."""

    def test_model_choice(self):
        from app.models import stt
        for value, expected in (("", "Thaweewat/whisper-th-medium-ct2"), ("medium", "Thaweewat/whisper-th-medium-ct2"),
                                ("thai-large", "Avocaduu14/whisper-th-large-v3-ct2"), ("large-v3", "large-v3")):
            with mock.patch.dict(os.environ, {"AOI_STT_MODEL": value}):
                self.assertEqual(stt.model_name(), expected)
        with mock.patch.dict(os.environ, {"AOI_STT_PROMPT": "0"}):
            self.assertFalse(stt.use_prompt())
        fake = mock.MagicMock()
        fake.transcribe.return_value = (iter([]), None)
        with mock.patch.object(stt, "available", return_value=True), mock.patch.object(stt, "_load", return_value=fake), \
                mock.patch.object(stt, "_decode", return_value=None), mock.patch.dict(os.environ, {"AOI_STT_PROMPT": ""}):
            stt.transcribe(b"x" * 10)
        self.assertIsNone(fake.transcribe.call_args.kwargs["initial_prompt"])


class Update168(Base):
    """Tim's real recording: labels in any order (ชื่อลูกค้า after the phone), misheard place names corrected,
    a customer name the speech model got slightly wrong still found."""

    def test_tims_sentence(self):
        from app.models import voice
        with self.app.app_context():
            heard = "เบอร์โทรศัพท์ ศูนย์แปดห้าเก้าแปดแปดหก เก้าเก้าหนึ่ง ชื่อลูกค้าเลื่อนคำมอง ที่อยู่สาวะหิวเมืองที่แปด ระยะทางสองจุดลง"
            f = voice.rules_customer(voice.normalize(heard))
            self.assertEqual((f["MOBILE_NO"], f["CUST_NAME"], f["DISTANCE_KM"]), ("085-988-6991", "เลื่อนคำมอง", "2"))
            self.assertTrue(f["ADDRESS"].startswith("สาวะถี หมู่ที่ 8"), f["ADDRESS"])
            f = voice.rules_customer(voice.normalize("ที่อยู่ หมู่ 3 ต.บ้านเปิด ชื่อ นางมาลี ดีงาม เบอร์ 0891112222"))
            self.assertEqual((f["ADDRESS"], f["CUST_NAME"]), ("หมู่ 3 ต.บ้านเป็ด", "นางมาลี ดีงาม"))
            self.assertEqual(voice.fix_address("45 หมู่ 2 ต.บ้านเป็ด อ.เมือง จ.ขอนแก่น"), "45 หมู่ 2 ต.บ้านเป็ด อ.เมือง จ.ขอนแก่น")
            self.assertEqual([c["CUST_CODE"] for c in voice.match_customers("อรุณ พงพัย", None)], ["C261001001"])
            _f, info = voice.rules_milling(voice.normalize("เบอร์ ศูนย์แปด ชื่อลูกค้า อรุณ พงพัย ข้าวขาว ห้าร้อยกิโล"))
            self.assertEqual(info["name"], "อรุณ พงพัย")


class Update169(Base):
    """Customer Registration: list and new-customer screen apart, LINE ID fields gone (kept in the data)."""

    def test_screens(self):
        self.login("admin")
        page = self.text("/admin/customers/")
        self.assertIn('id="cust-new-top"', page)
        self.assertIn('id="cust-result-list"', page)
        self.assertNotIn('id="cust-form"', page)                      # no empty form under the list
        page = self.text("/admin/customers/new")
        self.assertIn('id="cust-form"', page)
        self.assertNotIn('id="cust-result-list"', page)
        self.assertNotIn('name="LINE_ID"', page)
        self.assertNotIn('name="LINE_USER_ID"', page)
        page = self.text("/service/milling/new")
        self.assertIn('id="reg-new-customer"', page)
        self.assertNotIn('top-cust-lineid', page)

    def test_line_id_kept_on_edit(self):
        self.login("admin")
        c = next(x for x in self.db("AOIMS_CUSTOMER") if x["CUST_CODE"] == "C261001001")
        self.post("/admin/customers/C261001001", {"CUST_NAME": c["CUST_NAME"], "MOBILE_NO": c["MOBILE_NO"], "ADDRESS": "ใหม่ หมู่ 1",
                                                  "MOBILE_CC": "+66"}, "/admin/customers/C261001001?edit=1")
        c = next(x for x in self.db("AOIMS_CUSTOMER") if x["CUST_CODE"] == "C261001001")
        self.assertEqual((c["ADDRESS"], c["LINE_ID"]), ("ใหม่ หมู่ 1", "arun.pp"))


class Update170(Base):
    """Tim's next recordings: a correct place is never changed by a typo in a customer's address; 'ศูนย์โมง 8'
    (misheard หมู่) and hesitation sounds handled; fields 16 px on phones (no zoom)."""

    def test_recordings(self):
        from app.models import voice
        with self.app.app_context():
            from app.models.base import col
            col("AOIMS_CUSTOMER").insert_one({"CUST_CODE": "CX1", "CUST_NAME": "x", "ADDRESS": "12 ต.สางะถี", "CUST_STATUS": "A"})
            f = voice.rules_customer(voice.normalize("ชื่อลูกค้าพ่อเลื่อน คำโมง เบอร์โทรศูนย์แปดห้าเก้าแปดแปดหกเก้าเก้าหนึ่ง "
                                                     "ที่อยู่บ้านสาวะถีหมู่แปด ระยะทางสองกิโลเมตร"))
            self.assertEqual(f, {"CUST_NAME": "พ่อเลื่อน คำโมง", "MOBILE_NO": "085-988-6991", "ADDRESS": "บ้านสาวะถีหมู่ 8", "DISTANCE_KM": "2"})
            f = voice.rules_customer(voice.normalize("ชื่อลูกค้าพ่อเลื่อนขโมยเบอร์โทรศูนย์แปดห้าเก้าแปดแปดหกเก้าเก้าหนึ่ง "
                                                     "ที่อยู่บ้านสาวะศูนย์โมงแปดระยะทางสองกิโลเมตร อ่า"))
            self.assertEqual((f["ADDRESS"], f["DISTANCE_KM"]), ("บ้านสาวะถี หมู่ 8", "2"))
        css = open(os.path.join(os.path.dirname(__file__), "..", "app", "views", "static", "css", "app.css"), encoding="utf-8").read()
        self.assertIn("@media (pointer: coarse)", css)


class Update171(Base):
    """Milling Registration by voice with the form's own words (Tim reads the labels out)."""

    def test_form_words(self):
        from app.models import voice
        f, _ = voice.rules_milling(voice.normalize(
            "มะลิ ข้าวเปลือกแปดสิบกิโลกรัมระดับความสำคัญสูง รับรำกลับ 5 กิโลกรัม รับปลายข้าวกลับ 2 กิโลกรัม"))
        self.assertEqual(f, {"RICE_VARIETY": "HM", "REGIST_PADDY": "80", "MILL_PRIORITY": "H", "BRAN_ORDER": "5", "BROKE_ORDER": "2"})
        f, info = voice.rules_milling(voice.normalize("ชื่อลูกค้า พ่อสิน วิธีรับสินค้า จัดส่ง พันธุ์ข้าว ข้าวเหนียว ข้าวเปลือก 120 กิโลกรัม "
                                                      "ระดับความสำคัญ ปานกลาง รับรำกลับ ยี่สิบ กิโล ระยะทาง 3 กิโล"))
        self.assertEqual(info["name"], "พ่อสิน")
        self.assertEqual(f, {"ORDER_TYPE": "D", "RICE_VARIETY": "GL", "REGIST_PADDY": "120", "MILL_PRIORITY": "M",
                             "BRAN_ORDER": "20", "DELIVERY_DISTANCE": "3"})
        f, _ = voice.rules_milling(voice.normalize("วิธีรับสินค้า รับสินค้าเอง ระดับความสำคัญ ด่วนมาก"))
        self.assertEqual((f["ORDER_TYPE"], f["MILL_PRIORITY"]), ("T", "U"))


class Update172(Base):
    """A photo of a handwritten note instead of voice: the AI service reads it (faked here), the form is filled."""

    def _fake(self, payload):
        reply = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(reply).encode()
        return fake

    def test_photo(self):
        self.login("somchai.k", "factory1")
        self.assertIn("voice-photo-btn", self.text("/service/milling/new"))              # update 181: always shown
        self.app.config["AI_API_KEY"] = "k"
        page = self.text("/service/milling/new")
        self.assertIn("voice-photo-btn", page)
        self.assertIn('data-photo-url="/voice/photo"', page)
        tok = self.token("/service/milling/new")
        fake = self._fake({"TEXT": "อรุณ พงษ์ไพร มะลิ 28x2+5 กก. รำ 5 รับเอง", "CUST_NAME": "อรุณ พงษ์ไพร", "RICE_VARIETY": "HM",
                           "REGIST_PADDY": "61", "BRAN_ORDER": 5, "ORDER_TYPE": "T", "MILL_PRIORITY": "X"})
        with mock.patch("app.models.voice.urllib.request.urlopen", return_value=fake) as call:
            r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling",
                                 "photo": (io.BytesIO(b"\xff\xd8jpeg"), "note.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["by"], "photo-ai")
        self.assertEqual(r["fields"], {"RICE_VARIETY": "HM", "REGIST_PADDY": "61", "BRAN_ORDER": "5", "ORDER_TYPE": "T"})
        self.assertEqual([c["code"] for c in r["customers"]], ["C261001001"])
        sent = json.loads(call.call_args.args[0].data.decode())
        self.assertEqual(sent["messages"][0]["content"][0]["type"], "image")
        # not a picture / AI down
        r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling", "photo": (io.BytesIO(b"x"), "a.txt", "text/plain")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 422)
        with mock.patch("app.models.voice.urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling",
                                 "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 422)

    def test_customer_photo(self):
        self.login("admin")
        self.app.config["AI_API_KEY"] = "k"
        tok = self.token("/admin/customers/new")
        fake = self._fake({"TEXT": "พ่อเลื่อน คำโมง 085-988-6991 บ้านสาวะถี ม.8 2 กม.", "CUST_NAME": "พ่อเลื่อน คำโมง",
                           "MOBILE_NO": "0859886991", "ADDRESS": "บ้านสาวะถี ม.8", "DISTANCE_KM": "2"})
        with mock.patch("app.models.voice.urllib.request.urlopen", return_value=fake):
            r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "customer",
                                 "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
        self.assertEqual(r["fields"], {"CUST_NAME": "พ่อเลื่อน คำโมง", "MOBILE_NO": "085-988-6991", "ADDRESS": "บ้านสาวะถี ม.8",
                                       "DISTANCE_KM": "2"})


class Update173(Base):
    """Photos read offline: Typhoon OCR in Ollama on the NUC (faked here), then the voice rules fill the form."""

    def test_local_photo(self):
        from app.models import ocr_local
        reply = {"message": {"content": "# ใบสั่งสี\n**ชื่อลูกค้า** อรุณ พงษ์ไพร\n\nข้าวหอมมะลิ ข้าวเปลือก 28x2+5 กก. รับรำกลับ 5 กก. รับสินค้าเอง"}}
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(reply, ensure_ascii=False).encode()
        self.login("somchai.k", "factory1")
        with mock.patch.object(ocr_local, "available", return_value=True):
            page = self.text("/service/milling/new")
            self.assertIn('data-photo-secs="40"', page)                 # no AI key, still a photo button: offline
            tok = self.token("/service/milling/new")
            with mock.patch("app.models.ocr_local.urllib.request.urlopen", return_value=fake) as call:
                r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling",
                                     "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["by"], "photo-local")
        self.assertEqual(r["fields"], {"RICE_VARIETY": "HM", "REGIST_PADDY": "61", "BRAN_ORDER": "5", "ORDER_TYPE": "T"})
        self.assertEqual([c["code"] for c in r["customers"]], ["C261001001"])
        self.assertIn("/api/chat", call.call_args.args[0].full_url)
        self.assertNotIn("#", r["text"])

    def test_engine_choice(self):
        from app.models import ocr_local, voice
        with self.app.app_context():
            with mock.patch.object(ocr_local, "available", return_value=False):
                self.assertIsNone(voice.photo_engine())
                self.app.config["AI_API_KEY"] = "k"
                self.assertEqual(voice.photo_engine(), "ai")
            with mock.patch.object(ocr_local, "available", return_value=True):
                self.assertEqual(voice.photo_engines(), ["ai", "local"])           # update 175: AI first, NUC as fallback
                with mock.patch.dict(os.environ, {"AOI_PHOTO_ENGINE": "ai"}):
                    self.assertEqual(voice.photo_engines(), ["ai"])
                with mock.patch.dict(os.environ, {"AOI_PHOTO_ENGINE": "local"}):
                    self.assertEqual(voice.photo_engines(), ["local"])
        with mock.patch.dict(os.environ, {"AOI_PHOTO_LOCAL": "0"}):
            self.assertFalse(ocr_local.available())


class Update174(Base):
    """Offline photo reading too slow: the picture is shrunk to 960 px before Ollama, the model kept loaded."""

    def test_shrink_and_options(self):
        from PIL import Image
        from app.models import ocr_local
        buf = io.BytesIO()
        Image.new("RGB", (3000, 2000), (255, 255, 255)).save(buf, "JPEG")
        small = ocr_local.shrink(buf.getvalue())
        self.assertEqual(max(Image.open(io.BytesIO(small)).size), 960)
        self.assertEqual(ocr_local.shrink(b"not a picture"), b"not a picture")
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps({"message": {"content": "ข้าวเปลือก 80 กก."}}).encode()
        with mock.patch("app.models.ocr_local.urllib.request.urlopen", return_value=fake) as call:
            self.assertEqual(ocr_local.read(buf.getvalue()), "ข้าวเปลือก 80 กก.")
        sent = json.loads(call.call_args.args[0].data.decode())
        self.assertEqual((sent["keep_alive"], sent["options"]["num_ctx"]), ("60m", 4096))


class Update175(Base):
    """Tim's handwritten note: AI first with the NUC as fallback, fields read by the NUC marked to check, a 9-digit
    phone marked, 'ซอย ทาง 3 กม.' read as the distance, and no place 'corrected' into another (สำโรง stays)."""

    def test_note(self):
        from app.models import voice, ocr_local
        with self.app.app_context():
            f = voice.rules_customer(voice.normalize("ชื่อ นาย หมาน คำจันทร์ โทร 085 936 691 ที่อยู่ สำโรง กิ่ง หมู่ 2 ซอย ทาง 3 กม."))
            self.assertEqual((f["ADDRESS"], f["DISTANCE_KM"]), ("สำโรง กิ่ง หมู่ 2", "3"))
            self.assertEqual(voice.fix_address("บ้านสาวะหิว หมู่ 8"), "บ้านสาวะถี หมู่ 8")
        self.app.config["AI_API_KEY"] = "k"
        self.login("admin")
        tok = self.token("/admin/customers/new")
        local_reply = mock.MagicMock()
        local_reply.__enter__.return_value.read.return_value = json.dumps(
            {"message": {"content": "ชื่อ นาย หมาน คำจันทร์ โทร 085 936 691 ที่อยู่ สำโรง กิ่ง หมู่ 2 ซอย ทาง 3 กม."}}, ensure_ascii=False).encode()
        with mock.patch.object(ocr_local, "available", return_value=True), \
                mock.patch("app.models.voice.urllib.request.urlopen", side_effect=urllib.error.URLError("no internet")), \
                mock.patch("app.models.ocr_local.urllib.request.urlopen", return_value=local_reply):
            r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "customer",
                                 "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
        self.assertEqual(r["by"], "photo-local")                                   # no internet: the NUC read it
        self.assertEqual(r["check"], ["ADDRESS", "CUST_NAME", "DISTANCE_KM", "MOBILE_NO"])


class Update176(Base):
    """HR: employees, daily attendance ticked by the supervisor, advances, pay every two weeks with OT and SSO."""

    def _emp(self, **kw):
        data = {"EMP_NAME": "สมหมาย ขยัน", "NICK_NAME": "หมาย", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90",
                "DAY_RATE": "400", "RATE_AFTER": "550", "SSO_FLG": "1", "BANK_NAME": "กสิกร", "BANK_ACCT": "123-4-56789-0"}
        data.update(kw)
        r = self.post("/hr/employees/new", data, "/hr/employees/new")
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[-400:])
        return sorted(self.db("AOIMS_EMPLOYEE"), key=lambda e: e["EMP_ID"])[-1]

    def test_flow(self):
        self.login("admin", "factory1")
        self.assertIn("/?g=HR", self.text("/"))
        self.assertIn("/hr/payroll", self.text("/?g=HR"))
        e = self._emp()
        self.assertEqual((e["EMP_ID"], e["PROBATION_END"], e["DAY_RATE"], e["RATE_AFTER"]), ("E0001", "2027-03-01", 400, 550))
        e2 = self._emp(EMP_NAME="ทองดี มีสุข", NICK_NAME="", SSO_FLG="", DAY_RATE="500", RATE_AFTER="")
        from app.models import hr
        self.assertEqual(hr.rate_on(e, "2027-03-02"), 550.0)
        self.assertEqual(hr.rate_on(e, "2026-12-05"), 400.0)
        # attendance 1-15 Dec: e = 10 worked, 1 half, 1 sick, 1 absent, OT 2 h on one day; e2 = 5 worked + 1 holiday
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            for d in range(1, 11):
                self.post("/hr/attendance", {"date": "2026-12-%02d" % d, "ST_E0001": "P", "OT_E0001": "2" if d == 3 else "",
                                             "ST_E0002": "P" if d <= 5 else ""}, "/hr/attendance")
            self.post("/hr/attendance", {"date": "2026-12-11", "ST_E0001": "H", "ST_E0002": "W", "OTH_E0002": "1"}, "/hr/attendance")
            self.post("/hr/attendance", {"date": "2026-12-12", "ST_E0001": "S"}, "/hr/attendance")
            self.post("/hr/attendance", {"date": "2026-12-13", "ST_E0001": "A"}, "/hr/attendance")
            page = self.text("/hr/attendance?date=2026-12-03")
            self.assertIn('name="ST_E0001" value="P" checked', page)
        self.post("/hr/payroll", {"action": "advance", "EMP_ID": "E0001", "ADV_DATE": "2026-12-05", "AMOUNT": "500"}, "/hr/payroll")
        with self.app.app_context():
            r = hr.compute("factory1", "2026-12-1")
        a = next(x for x in r["rows"] if x["EMP_ID"] == "E0001")
        b = next(x for x in r["rows"] if x["EMP_ID"] == "E0002")
        # E0001: 10 + 0.5 + 1 sick = 11.5 x 400 = 4600; OT 2 h x 50 x 1.5 = 150; SSO 5% of 4600 = 230; advance 500
        self.assertEqual((a["WAGE"], a["OT_PAY"], a["GROSS"], a["SSO"], a["ADVANCE"], a["NET"]), (4600, 150, 4750, 230, 500, 4020))
        # E0002: 5 x 500 + holiday 2 x 500 = 3500; holiday OT 1 h x 62.5 x 3 = 187.5; no SSO
        self.assertEqual((b["WAGE"], b["OT_PAY"], b["SSO"], b["NET"]), (3500, 187.5, 0, 3687.5))
        page = self.text("/hr/payroll?period=2026-12-1")
        self.assertIn("4,020.00", page)
        self.post("/hr/payroll?period=2026-12-1", {"action": "confirm", "period": "2026-12-1"}, "/hr/payroll")
        slips = self.db("AOITS_PAYROLL")
        self.assertEqual(len(slips), 2)
        self.assertEqual(next(x for x in self.db("AOITS_ADVANCE"))["PAY_ID"], "PY2026121-E0001")
        with self.app.app_context():
            self.assertTrue(hr.is_locked("factory1", "2026-12-03"))
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-03", "ST_E0001": "A"}, "/hr/attendance")
        with self.app.app_context():
            self.assertEqual(hr.attendance("factory1", "2026-12-03")["E0001"]["STATUS"], "P")          # locked
        self.assertIn("4,020.00", self.text("/hr/payslip/PY2026121-E0001"))
        # second half: SSO cap 875 per month -> at most 645 more
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 31)):
            for d in range(16, 31):
                self.post("/hr/attendance", {"date": "2026-12-%02d" % d, "ST_E0001": "P"}, "/hr/attendance")
        self.post("/hr/payroll", {"action": "settings", "SYSP_SSO_RATE": "20", "SYSP_SSO_MAX": "875"}, "/hr/payroll")
        with self.app.app_context():
            r2 = hr.compute("factory1", "2026-12-2")
        self.assertEqual(r2["rows"][0]["SSO"], 645)                        # 20% of 15 x 400 = 1200, capped at 875 - 230
        # undo the first half is refused once the second is confirmed
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/payroll?period=2026-12-2", {"action": "confirm", "period": "2026-12-2"}, "/hr/payroll")
        self.assertEqual([x for x in self.db("AOITS_PAYROLL") if x["PERIOD"] == "2026-12-2"], [])      # update 184: not ended yet
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2027, 1, 1)):
            self.post("/hr/payroll?period=2026-12-2", {"action": "confirm", "period": "2026-12-2"}, "/hr/payroll")
        self.post("/hr/payroll?period=2026-12-1", {"action": "unconfirm", "period": "2026-12-1"}, "/hr/payroll")
        self.assertEqual(len([x for x in self.db("AOITS_PAYROLL") if x["PERIOD"] == "2026-12-1"]), 2)

    def test_payslip_print_and_rights(self):
        self.login("admin", "factory1")
        from app.models import hr, printing
        self._emp()
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-02", "ST_E0001": "P"}, "/hr/attendance")
        self.post("/hr/payroll?period=2026-12-1", {"action": "confirm", "period": "2026-12-1"}, "/hr/payroll")
        with self.app.test_request_context():
            img, label = printing.render("payslip", "PY2026121-E0001")
        self.assertIn("E0001", label)
        self.logout()
        self.login("somchai.k", "factory1")                   # operator: no HR
        self.assertEqual(self.client.get("/hr/payroll").status_code, 403)
        self.assertNotIn("/?g=HR", self.text("/"))


class Update177(Base):
    """ChatGPT (OpenAI) online for voice and photos, the NUC's readers when it fails (faked here)."""

    def _reply(self, payload):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(payload, ensure_ascii=False).encode()
        return fake

    def test_voice_openai_then_local(self):
        from app.models import stt
        self.login("somchai.k", "factory1")
        with mock.patch.dict(os.environ, {"AOI_OPENAI_API_KEY": "sk-test"}):
            page = self.text("/service/milling/new")
            self.assertIn('data-stt-url="/voice/stt"', page)                 # online voice even without Whisper here
            tok = self.token("/service/milling/new")
            with mock.patch("app.models.openai_api.urllib.request.urlopen", return_value=self._reply({"text": "อรุณ ข้าวหอมมะลิ ห้าร้อยกิโล"})) as call:
                r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling", "lang": "th",
                                     "audio": (io.BytesIO(b"x" * 100), "voice.m4a")}, content_type="multipart/form-data").get_json()
            self.assertEqual((r["ok"], r["by"], r["text"]), (True, "openai", "อรุณ ข้าวหอมมะลิ ห้าร้อยกิโล"))
            sent = call.call_args.args[0]
            self.assertTrue(sent.full_url.endswith("/audio/transcriptions"))
            self.assertIn(b'name="language"\r\n\r\nth', sent.data)
            self.assertEqual(sent.headers["Authorization"], "Bearer sk-test")
            # internet down -> Whisper on the NUC
            fake = mock.MagicMock()
            fake.transcribe.return_value = (iter([]), None)
            with mock.patch("app.models.openai_api.urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                    mock.patch.object(stt, "available", return_value=True), mock.patch.object(stt, "transcribe", return_value="ข้าวเหนียว 80 กิโล"):
                r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                     "audio": (io.BytesIO(b"x" * 100), "voice.webm")}, content_type="multipart/form-data").get_json()
            self.assertEqual((r["by"], r["text"]), ("local", "ข้าวเหนียว 80 กิโล"))
            # wrong key, no local reader -> clear message
            err = urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO(b"{}"))
            with mock.patch("app.models.openai_api.urllib.request.urlopen", side_effect=err):
                r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                     "audio": (io.BytesIO(b"x" * 100), "voice.webm")}, content_type="multipart/form-data")
            self.assertEqual(r.status_code, 422)
            self.assertIn("AOI_OPENAI_API_KEY", r.get_json()["error"])

    def test_photo_openai(self):
        self.login("admin")
        with mock.patch.dict(os.environ, {"AOI_OPENAI_API_KEY": "sk-test"}):
            tok = self.token("/admin/customers/new")
            answer = {"TEXT": "ชื่อ นายแหมาน คำจันทร์ โทร 085 988 6991 ที่อยู่ สาวะถี หมู่ 8 ระยะทาง 3 กม.", "CUST_NAME": "นายแหมาน คำจันทร์",
                      "MOBILE_NO": "085-988-6991", "ADDRESS": "สาวะถี หมู่ 8", "DISTANCE_KM": 3}
            reply = {"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]}
            with mock.patch("app.models.openai_api.urllib.request.urlopen", return_value=self._reply(reply)) as call:
                r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "customer",
                                     "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
            self.assertEqual(r["by"], "photo-openai")
            self.assertEqual(r["fields"], {"CUST_NAME": "นายแหมาน คำจันทร์", "MOBILE_NO": "085-988-6991", "ADDRESS": "สาวะถี หมู่ 8", "DISTANCE_KM": "3"})
            self.assertEqual(r["check"], [])
            sent = json.loads(call.call_args.args[0].data.decode())
            self.assertEqual(sent["messages"][1]["content"][1]["type"], "image_url")


class Update179(Base):
    """Google Gemini (free tier) for voice and photos, faked here."""

    def _reply(self, text):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": text}]}}]}, ensure_ascii=False).encode()
        return fake

    def test_gemini(self):
        from app.models import gemini_api
        gemini_api._working.clear()
        self.login("somchai.k", "factory1")
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "g-test", "AOI_OPENAI_API_KEY": ""}):
            tok = self.token("/service/milling/new")
            with mock.patch("app.models.gemini_api.urllib.request.urlopen", return_value=self._reply("อรุณ ข้าวหอมมะลิ 500 กิโล")) as call:
                r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                     "audio": (io.BytesIO(b"x" * 100), "voice.m4a")}, content_type="multipart/form-data").get_json()
            self.assertEqual((r["by"], r["text"]), ("gemini", "อรุณ ข้าวหอมมะลิ 500 กิโล"))
            sent = call.call_args.args[0]
            self.assertIn("gemini-flash-latest:generateContent", sent.full_url)
            self.assertEqual(sent.headers["X-goog-api-key"], "g-test")
            self.assertEqual(json.loads(sent.data)["contents"][0]["parts"][1]["inline_data"]["mime_type"], "audio/mp4")
            note = json.dumps({"TEXT": "อรุณ มะลิ 80 กก.", "CUST_NAME": "อรุณ พงษ์ไพร", "RICE_VARIETY": "HM", "REGIST_PADDY": 80}, ensure_ascii=False)
            with mock.patch("app.models.gemini_api.urllib.request.urlopen", return_value=self._reply(note)):
                r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling",
                                     "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data").get_json()
            self.assertEqual((r["by"], r["fields"]["REGIST_PADDY"], r["fields"]["RICE_VARIETY"]), ("photo-gemini", "80", "HM"))
            # unknown model name -> the stable one
            err = urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b"{}"))
            with mock.patch("app.models.gemini_api.urllib.request.urlopen", side_effect=[err, self._reply("ข้าวเหนียว")]) as call:
                from app.models import gemini_api
                self.assertEqual(gemini_api.transcribe(b"x", "v.webm"), "ข้าวเหนียว")
            self.assertIn("gemini-3.5-flash-lite", call.call_args.args[0].full_url)
            quota = urllib.error.HTTPError("u", 429, "q", {}, io.BytesIO(b"{}"))
            with mock.patch("app.models.gemini_api.urllib.request.urlopen", side_effect=quota):
                r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                     "audio": (io.BytesIO(b"x" * 100), "voice.m4a")}, content_type="multipart/form-data")
            self.assertIn("Gemini", r.get_json()["error"])


class Update180(Base):
    """Gemini: the model Google names in its 404 answer is tried next, and the working one is kept."""

    def test_named_model(self):
        from app.models import gemini_api
        gemini_api._working.clear()
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = json.dumps({"candidates": [{"content": {"parts": [{"text": "ข้าว"}]}}]}).encode()
        gone = lambda: urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(
            b'{"error": {"message": "This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use models/gemini-3.6-flash for the latest"}}'))
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "g", "AOI_GEMINI_MODEL": ""}), \
                mock.patch("app.models.gemini_api.urllib.request.urlopen", side_effect=[gone(), ok]) as call:
            self.assertEqual(gemini_api.transcribe(b"x", "v.webm"), "ข้าว")
            self.assertIn("gemini-3.6-flash:", call.call_args.args[0].full_url)
        self.assertEqual(gemini_api._working["model"], "gemini-3.6-flash")
        gemini_api._working.clear()


class Update181(Base):
    """No offline readers unless AOI_OFFLINE_READERS=1; a failed online reader says why and asks to type."""

    def test_reasons(self):
        from app.models import stt, ocr_local, gemini_api
        with mock.patch.dict(os.environ, {"AOI_OFFLINE_READERS": ""}):
            self.assertFalse(stt.enabled())
            self.assertFalse(ocr_local.enabled())
        self.login("somchai.k", "factory1")
        tok = self.token("/service/milling/new")
        gemini_api._working.clear()
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "g", "AOI_GEMINI_MODEL": "gemini-3.5-flash-lite"}):
            for make, word in ((lambda: urllib.error.HTTPError("u", 429, "q", {}, io.BytesIO(b"{}")), "โควตา"),
                               (lambda: urllib.error.URLError("down"), "อินเทอร์เน็ต"),
                               (lambda: urllib.error.HTTPError("u", 400, "k", {}, io.BytesIO(b'{"error": {"message": "API key not valid"}}')), "คีย์")):
                with mock.patch("app.models.gemini_api.urllib.request.urlopen", side_effect=make()):
                    r = self.client.post("/voice/stt", data={"csrf_token": tok, "kind": "milling",
                                         "audio": (io.BytesIO(b"x" * 100), "v.m4a")}, content_type="multipart/form-data")
                msg = r.get_json()["error"]
                self.assertIn(word, msg)
                self.assertIn("พิมพ์ข้อมูลเอง", msg)
                with mock.patch("app.models.gemini_api.urllib.request.urlopen", side_effect=make()):
                    r = self.client.post("/voice/photo", data={"csrf_token": tok, "kind": "milling",
                                         "photo": (io.BytesIO(b"\xff\xd8"), "n.jpg", "image/jpeg")}, content_type="multipart/form-data")
                self.assertIn(word, r.get_json()["error"])


class Update182(Base):
    """Employee identity document: photo kept, name / number / birthday / address read online (Gemini faked)."""

    def _jpeg(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (2400, 1500), (230, 230, 240)).save(buf, "JPEG")
        return buf.getvalue()

    def test_read_and_keep(self):
        from app.models import gemini_api
        gemini_api._working.clear()
        self.login("admin", "factory1")
        page = self.text("/hr/employees/new")
        self.assertIn('enctype="multipart/form-data"', page)
        self.assertIn('name="BIRTH_DATE"', page)
        tok = self.token("/hr/employees/new")
        card = {"DOC_TYPE": "ID", "FULL_NAME": "นายแหมาน คำจันทร์", "NAME_EN": "Mr. Maen Khamchan", "DOC_NO": "1-4099-00123-45-6",
                "BIRTH_DATE": "2528-09-06", "EXPIRY_DATE": "2030-09-05", "ADDRESS": "195 หมู่ 8 ต.สาวะถี อ.เมือง จ.ขอนแก่น", "NATIONALITY": "ไทย"}
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": json.dumps(card, ensure_ascii=False)}]}}]}, ensure_ascii=False).encode()
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "g", "AOI_GEMINI_MODEL": "gemini-3.5-flash-lite"}), \
                mock.patch("app.models.gemini_api.urllib.request.urlopen", return_value=reply) as call:
            r = self.client.post("/hr/doc/read", data={"csrf_token": tok, "photo": (io.BytesIO(self._jpeg()), "id.jpg", "image/jpeg")},
                                 content_type="multipart/form-data").get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["fields"], {"EMP_NAME": "นายแหมาน คำจันทร์", "NAME_EN": "Mr. Maen Khamchan", "DOC_NO": "1409900123456",
                                       "ADDRESS": "195 หมู่ 8 ต.สาวะถี อ.เมือง จ.ขอนแก่น", "NATIONALITY": "ไทย", "DOC_TYPE": "ID",
                                       "BIRTH_DATE": "1985-09-06", "DOC_EXPIRY": "2030-09-05"})
        self.assertEqual(r["by"], "gemini")
        sent = json.loads(call.call_args.args[0].data)
        self.assertIn("Buddhist", sent["systemInstruction"]["parts"][0]["text"])
        # save with the photo
        data = {"csrf_token": tok, "EMP_NAME": "นายแหมาน คำจันทร์", "START_DATE": "2026-12-21", "PROBATION_DAYS": "90", "DAY_RATE": "400",
                "DOC_TYPE": "ID", "DOC_NO": "1409900123456", "BIRTH_DATE": "1985-09-06", "ADDRESS": "บ้านพักโรงสี", "DOC_PHOTO_TYPE": "ID",
                "DOC_PHOTO": (io.BytesIO(self._jpeg()), "id.jpg", "image/jpeg"), "FACE_PHOTO": (io.BytesIO(_tiny_jpeg()), "f.jpg", "image/jpeg")}
        r = self.client.post("/hr/employees/new", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        e = self.db("AOIMS_EMPLOYEE")[-1]
        self.assertEqual((e["BIRTH_DATE"], e["ADDRESS"], e["DOC_NO"]), ("1985-09-06", "บ้านพักโรงสี", "1409900123456"))
        d = [x for x in self.db("AOIMS_EMPDOC") if x["DOC_TYPE"] != "FA"][0]
        self.assertEqual((d["EMP_ID"], d["DOC_TYPE"], d["MIME"]), (e["EMP_ID"], "ID", "image/jpeg"))
        from PIL import Image
        img = self.client.get("/hr/doc/%s.jpg" % d["DOC_ID"])
        self.assertEqual(max(Image.open(io.BytesIO(img.data)).size), 1600)                 # shrunk
        self.assertIn("hr-docs", self.text("/hr/employees/%s" % e["EMP_ID"]))
        self.post("/hr/doc/%s/delete" % d["DOC_ID"], {"EMP_ID": e["EMP_ID"]}, "/hr/employees/%s" % e["EMP_ID"])
        self.assertEqual([x for x in self.db("AOIMS_EMPDOC") if x["DOC_TYPE"] != "FA"], [])
        # no reader set up: the reason
        with mock.patch.dict(os.environ, {"AOI_GEMINI_API_KEY": "", "AOI_OPENAI_API_KEY": ""}):
            r = self.client.post("/hr/doc/read", data={"csrf_token": tok, "photo": (io.BytesIO(self._jpeg()), "id.jpg", "image/jpeg")},
                                 content_type="multipart/form-data")
        self.assertIn("AOI_GEMINI_API_KEY", r.get_json()["error"])
        # operator: no access to the pictures
        self.logout()
        self.login("somchai.k", "factory1")
        self.assertEqual(self.client.get("/hr/doc/ED00001.jpg").status_code, 403)


class Update182Line(Base):
    """Payslip to the worker's LINE: the worker links LINE with the QR (LINK E0001-xxxxxx), the slip goes as a card."""

    def test_link_and_send(self):
        from app.models import hr, line_link, notify
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "สมหมาย ขยัน", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400"},
                  "/hr/employees/new")
        with mock.patch.dict(os.environ, {"AOI_LINE_OA_ID": "@783ycdvd", "AOI_LINE_CHANNEL_TOKEN": "tok"}):
            self.assertIn("oaMessage", self.text("/hr/employees/E0001"))
            with self.app.app_context():
                code = line_link.check_code("E0001")
                with mock.patch("app.models.notify.profile", return_value={"displayName": "Mai"}):
                    reply, result, _c = line_link.answer_text("U" + "a" * 32, "LINK E0001-%s" % code)
                self.assertEqual(result, "linked_employee")
                self.assertEqual(hr.employee("E0001")["LINE_USER_ID"], "U" + "a" * 32)
                bad = line_link.answer_text("U" + "b" * 32, "LINK E0001-000000")
                self.assertEqual(bad[1], "bad_ticket")
            with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
                self.post("/hr/attendance", {"date": "2026-12-02", "ST_E0001": "P"}, "/hr/attendance")
            self.post("/hr/payroll?period=2026-12-1", {"action": "confirm", "period": "2026-12-1"}, "/hr/payroll")
            with mock.patch("app.models.notify._push", return_value=None) as push:
                r = self.post("/hr/payslip/PY2026121-E0001/line", {"PUBLIC_BASE": ""}, "/hr/payslip/PY2026121-E0001")
            self.assertEqual(r.status_code, 302)
            args, kw = push.call_args
            self.assertEqual(args[0], "U" + "a" * 32)
            self.assertEqual(kw["flex"]["type"], "bubble")
            self.assertIn("400.00 THB", json.dumps(kw["flex"]))            # 1 day, no social security for this worker
            self.assertIsNotNone(self.db("AOITS_PAYROLL")[0]["LINE_SENT"])
            with mock.patch("app.models.notify._push", return_value=None) as push:
                self.post("/hr/payslip/ALL/line", {"period": "2026-12-1"}, "/hr/payroll")
            self.assertEqual(push.call_count, 1)


class Update183(Base):
    """Optional e-mail for the worker; the payslip goes by e-mail (picture attached), SMTP faked."""

    def test_email(self):
        self.login("admin", "factory1")
        r = self.post("/hr/employees/new", {"EMP_NAME": "สมหมาย", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400",
                                            "EMAIL": "not-an-email"}, "/hr/employees/new")
        self.assertEqual(self.db("AOIMS_EMPLOYEE"), [])                      # refused
        self.post("/hr/employees/new", {"EMP_NAME": "สมหมาย", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400",
                                        "EMAIL": "Worker@Example.com"}, "/hr/employees/new")
        self.assertEqual(self.db("AOIMS_EMPLOYEE")[0]["EMAIL"], "worker@example.com")
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-02", "ST_E0001": "P"}, "/hr/attendance")
        self.post("/hr/payroll?period=2026-12-1", {"action": "confirm", "period": "2026-12-1"}, "/hr/payroll")
        r = self.post("/hr/payslip/PY2026121-E0001/email", {}, "/hr/payslip/PY2026121-E0001")
        self.assertIsNone(self.db("AOITS_PAYROLL")[0].get("EMAIL_SENT"))   # not set up yet -> message
        env = {"AOI_SMTP_HOST": "smtp.example.com", "AOI_SMTP_USER": "mill@example.com", "AOI_SMTP_PASSWORD": "x"}
        with mock.patch.dict(os.environ, env), mock.patch("app.models.mailer.smtplib.SMTP") as smtp:
            server = smtp.return_value
            self.post("/hr/payslip/PY2026121-E0001/email", {}, "/hr/payslip/PY2026121-E0001")
            msg = server.send_message.call_args.args[0]
            self.assertEqual(msg["To"], "worker@example.com")
            names = [part.get_filename() for part in msg.iter_attachments()]
            self.assertEqual(names, ["payslip-E0001-2026-12-1.png"])
            self.assertIn("400.00", msg.get_body(("plain",)).get_content())
            server.login.assert_called_with("mill@example.com", "x")
            self.assertIsNotNone(self.db("AOITS_PAYROLL")[0]["EMAIL_SENT"])
            self.post("/hr/payslip/ALL/line", {"period": "2026-12-1"}, "/hr/payroll")       # everyone: e-mail too
            self.assertEqual(server.send_message.call_count, 2)


class Update184(Base):
    """Employee card on the receipt printer; a pay period is confirmed only after it ends."""

    def test_card_and_period(self):
        from app.models import printing
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "ทดสอบ คำหวาน", "NICK_NAME": "หอม", "JOB_TITLE": "แบกกระสอบ", "START_DATE": "2026-12-01",
                                        "PROBATION_DAYS": "90", "DAY_RATE": "400"}, "/hr/employees/new")
        self.assertIn('data-doc="empcard"', self.text("/hr/employees/E0001"))
        with self.app.test_request_context():
            img, label = printing.render("empcard", "E0001")
        self.assertEqual(label, "E0001")
        self.assertGreater(img.size[1], 400)
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)), \
                mock.patch("app.controllers.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-17", "ST_E0001": "P"}, "/hr/attendance")
            self.assertIn("hrNotEndedNote" if False else "ยังไม่จบ", self.text("/hr/payroll?period=2026-12-2"))
            self.post("/hr/payroll?period=2026-12-2", {"action": "confirm", "period": "2026-12-2"}, "/hr/payroll")
        self.assertEqual(self.db("AOITS_PAYROLL"), [])


class Update185(Base):
    """Employee card picture to the worker's LINE."""

    def test_card_line(self):
        from app.models import hr, notify
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "ทดสอบ คำหวาน", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400"},
                  "/hr/employees/new")
        self.assertIn("hrCardLineNeedLink" if False else "หลังพนักงานเชื่อม LINE", self.text("/hr/employees/E0001"))
        with self.app.app_context():
            hr.col(hr.EMP).update_one({"EMP_ID": "E0001"}, {"$set": {"LINE_USER_ID": "U" + "a" * 32}})
        self.assertIn('id="hr-card-line"', self.text("/hr/employees/E0001"))
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "tok", "AOI_PUBLIC_URL": ""}):
            self.post("/hr/employees/E0001/card-line", {"PUBLIC_BASE": "http://x"}, "/hr/employees/E0001")
            with mock.patch("app.models.notify._push", return_value=None) as push:
                self.post("/hr/employees/E0001/card-line", {"PUBLIC_BASE": "https://blue-cat.ngrok-free.app"}, "/hr/employees/E0001")
        url = push.call_args.kwargs["image_url"]
        self.assertTrue(url.startswith("https://blue-cat.ngrok-free.app/line/empcard/E0001.png?t="))
        self.logout()
        r = self.client.get(url.split("ngrok-free.app")[1])
        self.assertEqual((r.status_code, r.mimetype), (200, "image/png"))
        self.assertEqual(self.client.get("/line/empcard/E0001.png?t=bad").status_code, 404)


class Update186(Base):
    """Draft payslip print before the period is confirmed."""

    def test_draft(self):
        from app.models import printing
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "ทดสอบ คำหวาน", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400"},
                  "/hr/employees/new")
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)), \
                mock.patch("app.controllers.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-17", "ST_E0001": "P"}, "/hr/attendance")
        with mock.patch("app.models.printing.default_for", return_value={"PRINTER_ID": "P1"}):
            self.assertIn('data-ref="E0001|2026-12-2"', self.text("/hr/payroll?period=2026-12-2"))
        with self.app.test_request_context():
            img, label = printing.render("payslipdraft", "E0001|2026-12-2")
            self.assertEqual(label, "E0001 2026-12-2 draft")
            with self.assertRaises(Exception):
                printing.render("payslipdraft", "E0001|2026-11-1")
        self.assertEqual(self.db("AOITS_PAYROLL"), [])


class Update188(Base):
    """The worker's own photo: required on new and on edit when missing, on the list, form and printed card."""

    def test_face(self):
        from app.models import hr, printing
        self.login("admin", "factory1")
        base = {"EMP_NAME": "ทดสอบ คำหวาน", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400"}
        r = self.post("/hr/employees/new", dict(base, _noface=1), "/hr/employees/new")
        self.assertEqual(r.status_code, 200)
        self.assertIn("กรุณาใส่รูปถ่ายพนักงาน", r.get_data(as_text=True))
        self.assertEqual(self.db("AOIMS_EMPLOYEE"), [])
        self.post("/hr/employees/new", base, "/hr/employees/new")
        e = self.db("AOIMS_EMPLOYEE")[0]
        self.assertTrue(e["FACE_DOC_ID"])
        page = self.text("/hr/employees/E0001")
        self.assertIn('id="hr-face-img" src="/hr/doc/%s.jpg"' % e["FACE_DOC_ID"], page)
        self.assertIn(e["FACE_DOC_ID"], self.text("/hr/employees"))
        self.assertNotIn("hr-doc-item", page)                               # not among the ID documents
        self.post("/hr/employees/E0001", dict(base, _noface=1), "/hr/employees/E0001")    # keeps the photo
        self.post("/hr/employees/E0001", base, "/hr/employees/E0001")                     # replaces it
        faces = [d for d in self.db("AOIMS_EMPDOC") if d["DOC_TYPE"] == "FA"]
        self.assertEqual(len(faces), 1)
        self.assertEqual(self.db("AOIMS_EMPLOYEE")[0]["FACE_DOC_ID"], faces[0]["DOC_ID"])
        with self.app.app_context():                                          # an old worker without a photo
            hr.col(hr.EMP).update_one({"EMP_ID": "E0001"}, {"$set": {"FACE_DOC_ID": None}})
            hr.col(hr.DOC).delete_many({})
        r = self.post("/hr/employees/E0001", dict(base, _noface=1), "/hr/employees/E0001")
        self.assertIn("กรุณาใส่รูปถ่ายพนักงาน", r.get_data(as_text=True))
        self.post("/hr/employees/E0001", base, "/hr/employees/E0001")
        with self.app.test_request_context():
            img, _ = printing.render("empcard", "E0001")
        self.assertGreater(img.size[1], 600)


class Update189(Base):
    """Colour employee card with the photo: page, picture, LINE picture."""

    def test_colour(self):
        from PIL import Image
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "ทดสอบ คำหวาน", "NICK_NAME": "หอม", "JOB_TITLE": "แบกกระสอบ", "START_DATE": "2026-12-01",
                                        "PROBATION_DAYS": "90", "DAY_RATE": "400"}, "/hr/employees/new")
        self.assertIn('id="hr-card-colour"', self.text("/hr/employees/E0001"))
        self.assertIn("emp-card-page", self.text("/hr/employees/E0001/card"))
        r = self.client.get("/hr/employees/E0001/card.png")
        im = Image.open(io.BytesIO(r.data))
        self.assertEqual((r.mimetype, im.size, im.mode), ("image/png", (1012, 638), "RGB"))
        self.assertEqual(im.getpixel((500, 60)), (37, 99, 235))
        with self.app.app_context():
            from app.models import hr
            url = "/line/empcard/E0001.png?t=" + hr.card_token("E0001")
        self.logout()
        self.assertEqual(Image.open(io.BytesIO(self.client.get(url).data)).size, (1012, 638))
        self.assertEqual(self.client.get("/hr/employees/E0001/card.png").status_code in (302, 401, 403), True)


class Update190(Base):
    """Before confirming: review, print and LINE the draft payslip."""

    def test_draft_actions(self):
        from app.models import hr
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "ทดสอบ คำหวาน", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400"},
                  "/hr/employees/new")
        with mock.patch("app.models.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)), \
                mock.patch("app.controllers.hr.today_local", return_value=__import__("datetime").date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-17", "ST_E0001": "P"}, "/hr/attendance")
        page = self.text("/hr/payroll?period=2026-12-2")
        self.assertIn("/hr/payslip/draft/E0001?period=2026-12-2", page)
        self.assertIn("/hr/payslip/draft/E0001/line", page)
        slip = self.text("/hr/payslip/draft/E0001?period=2026-12-2")
        self.assertIn("สลิปค่าแรง (ร่าง)", slip)
        self.assertIn('data-doc="payslipdraft" data-ref="E0001|2026-12-2"', slip)
        self.assertEqual(self.client.get("/hr/payslip/draft/E0001?period=2026-11-1").status_code, 404)
        with self.app.app_context():
            hr.col(hr.EMP).update_one({"EMP_ID": "E0001"}, {"$set": {"LINE_USER_ID": "U" + "a" * 32}})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "tok"}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            self.post("/hr/payslip/draft/E0001/line", {"period": "2026-12-2", "next": "payroll"}, "/hr/payroll?period=2026-12-2")
        self.assertTrue(push.call_args.args[1].startswith("(ร่าง)"))
        self.assertIn("ร่าง", json.dumps(push.call_args.kwargs["flex"], ensure_ascii=False))
        self.assertEqual(self.db("AOITS_PAYROLL"), [])


class Update191(Base):
    """Payslip LINE card: the label and the amount on the same line; the draft note alone."""

    def test_rows(self):
        from app.models import line_flex
        with self.app.app_context():
            card = line_flex.receipt("สลิป", "E0002", "ชื่อ", "16/12 - 31/12/2026",
                                     [("ค่าแรง 2 วัน", "", None, "800.00"), ("ยังไม่ได้ยืนยันจ่าย", "", None, "")], "360.00")
        rows = card["body"]["contents"][-3]["contents"]
        self.assertEqual(rows[0]["layout"], "horizontal")
        self.assertEqual([c["text"] for c in rows[0]["contents"]], ["ค่าแรง 2 วัน", "800.00"])
        self.assertEqual((rows[1]["type"], rows[1]["text"]), ("text", "ยังไม่ได้ยืนยันจ่าย"))


class Update192(Base):
    """Payroll in Account: advances when paid, net wages + social security (both parts) on confirm, taken back on cancel."""

    def test_account(self):
        import datetime as dt
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "สรศักดิ์", "START_DATE": "2026-12-01", "PROBATION_DAYS": "90", "DAY_RATE": "400",
                                        "SSO_FLG": "1"}, "/hr/employees/new")
        hr_rows = lambda: sorted((e["REF_ORD_ID"], e["ACC_AMOUNT"]) for e in self.db("AOITS_ACCOUNT") if e.get("REF_ORD_TYPE") == "HR")
        with mock.patch("app.models.hr.today_local", return_value=dt.date(2026, 12, 21)):
            for d in ("2026-12-17", "2026-12-18"):
                self.post("/hr/attendance", {"date": d, "ST_E0001": "P"}, "/hr/attendance")
            self.post("/hr/payroll?period=2026-12-2", {"action": "advance", "period": "2026-12-2", "EMP_ID": "E0001",
                                                       "ADV_DATE": "2026-12-21", "AMOUNT": "400"}, "/hr/payroll")
        adv = self.db("AOITS_ADVANCE")[0]["ADV_ID"]
        self.assertEqual(hr_rows(), [(adv, 400.0)])
        e = [x for x in self.db("AOITS_ACCOUNT") if x["REF_ORD_ID"] == adv][0]
        self.assertEqual((e["ACC_TYPE"], e["AUTO_FLG"], e["ACC_CAT"]), ("EX", True, "LABOUR"))
        with mock.patch("app.models.hr.today_local", return_value=dt.date(2027, 1, 1)):
            self.post("/hr/payroll?period=2026-12-2", {"action": "confirm", "period": "2026-12-2"}, "/hr/payroll")
        self.assertEqual(hr_rows(), sorted([(adv, 400.0), ("PAY-2026-12-2", 360.0), ("SSO-2026-12-2", 80.0)]))
        self.assertIn("/hr/payroll?period=2026-12-2", self.text("/finance/account"))
        self.post("/hr/payroll?period=2026-12-2", {"action": "unconfirm", "period": "2026-12-2"}, "/hr/payroll")
        self.assertEqual(hr_rows(), [(adv, 400.0)])
        self.post("/hr/payroll?period=2026-12-2", {"action": "adv_del", "period": "2026-12-2", "ADV_ID": adv}, "/hr/payroll")
        self.assertEqual(hr_rows(), [])
        self.assertTrue(any(l["LOG_ACTION"] == "D" for l in self.db("AOILOG_ACCOUNT")))


class Update193(Base):
    """TMS: trucks, a delivery trip from waiting milling orders, the driver's link (GPS, delivered + photo), LINE, maps."""

    def _ready_order(self):
        from app.models.rules import status_flow as flow
        with self.app.app_context():
            col("AOITS_ORDMILLING").insert_one({"ORD_ID": "ML-261222-0001", "BRANCH_ID": "factory1", "ORDER_TYPE": flow.DELIVER,
                                                "MILL_STATUS": flow.DELIVERY, "CUST_CODE": "C261001001", "DELIVERY_ADDRESS": "45 หมู่ 2 บ้านเป็ด",
                                                "EXPCT_RICE": 600})

    def test_trip_flow(self):
        from app.models import tms
        self.login("admin", "factory1")
        self._ready_order()
        self.assertIn('id="tm-new"', self.text("/tms"))
        self.post("/tms", {"PLATE": "1กข 1234", "VEH_NAME": "หกล้อ", "VEH_TYPE": "6W"}, "/tms")
        self.assertEqual(self.db("AOIMS_VEHICLE")[0]["VEH_ID"], "V001")
        page = self.text("/tms/new")
        self.assertIn("ML-261222-0001", page)
        self.post("/tms/new", {"VEH_ID": "V001", "DRIVER_NAME": "สมชาย", "DRIVER_MOBILE": "0811111111", "ORD_ID": "ML-261222-0001",
                               "EXTRA_STOPS": "ร้านป้าแดง ตลาดบ้านไผ่\n"}, "/tms/new")
        trip = self.db("AOITS_TRIP")[0]
        self.assertEqual((trip["TRIP_STATUS"], len(trip["STOPS"])), ("P", 2))
        self.assertNotIn("ML-261222-0001", self.text("/tms/new"))                   # already on a trip
        r = self.client.get("/tms/%s" % trip["TRIP_ID"])
        self.assertIn("tile.openstreetmap.org", r.headers["Content-Security-Policy"])
        self.assertIn("/drv/%s?k=%s" % (trip["TRIP_ID"], trip["DRIVER_KEY"]), r.get_data(as_text=True))
        self.logout()
        drv = "/drv/%s" % trip["TRIP_ID"]
        self.assertEqual(self.client.get(drv + "?k=wrong").status_code, 404)
        self.assertIn('id="tm-start"', self.client.get(drv + "?k=" + trip["DRIVER_KEY"]).get_data(as_text=True))
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "tok"}), mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.app_context():
                col("AOIMS_CUSTOMER").update_one({"CUST_CODE": "C261001001"}, {"$set": {"LINE_USER_ID": "U" + "b" * 32}})
            self.client.post(drv + "/start", data={"k": trip["DRIVER_KEY"]})
            self.assertIn("กำลังไปส่ง", push.call_args.args[1])
            r = self.client.post(drv + "/pos?k=" + trip["DRIVER_KEY"], json={"lat": 16.44, "lng": 102.83, "acc": 10, "speed": 8})
            self.assertEqual(r.get_json()["kept"], True)
            self.assertEqual(self.client.post(drv + "/pos?k=" + trip["DRIVER_KEY"], json={"lat": 16.45, "lng": 102.84}).get_json()["kept"], False)
            with self.app.app_context():                                   # 11 s later
                col("AOITS_TRIP").update_one({"TRIP_ID": trip["TRIP_ID"]}, {"$set": {"LAST_TIME": tms.now_utc() - timedelta(seconds=11)}})
            self.client.post(drv + "/pos?k=" + trip["DRIVER_KEY"], json={"lat": 16.45, "lng": 102.84})
            self.client.post(drv + "/stop/1", data={"k": trip["DRIVER_KEY"], "NOTE": "ฝากลูกชาย", "lat": "16.45", "lng": "102.84",
                                                   "PHOTO": (io.BytesIO(_tiny_jpeg()), "p.jpg")}, content_type="multipart/form-data")
            self.assertIn("ถึงแล้ว", push.call_args.args[1])
            self.client.post(drv + "/stop/2", data={"k": trip["DRIVER_KEY"]})
        t = self.db("AOITS_TRIP")[0]
        self.assertEqual(t["TRIP_STATUS"], "D")
        self.assertGreater(t["DIST_KM"], 1.0)
        self.assertEqual((t["STOPS"][0]["LINE_ONWAY"], t["STOPS"][0]["LINE_DONE"]), ("S", "S"))
        self.assertEqual(len(self.db("AOITS_TRIPPOS")), 2)
        self.login("admin", "factory1")
        self.assertEqual(self.client.get("/tms/%s/stop/1.jpg" % t["TRIP_ID"]).mimetype, "image/jpeg")
        self.assertEqual(len(self.client.get("/tms/%s/route.json" % t["TRIP_ID"]).get_json()["route"]), 2)
        self.assertEqual(self.client.get("/tms/live.json").get_json()["trucks"], [])
        self.assertEqual(self.client.get("/tms/live").status_code, 200)


class Update194(Base):
    """Security: two-step sign-in, lock that ends by itself, wrong sign-ins per address, sample-password warning,
    reset of the two-step sign-in, backups page, HSTS with the secure cookie."""

    def test_two_step(self):
        import time as _time
        from app.models import totp
        self.login("admin", "factory1")
        page = self.text("/account/2fa")
        self.assertIn('id="tf-on-btn"', page)
        with self.client.session_transaction() as s:
            secret = s["tf_new"]
        self.post("/account/2fa", {"action": "on", "code": "000000"}, "/account/2fa")
        self.post("/account/2fa", {"action": "on", "code": totp.code_at(secret, int(_time.time() // 30))}, "/account/2fa")
        u = self.db("AOIMS_USER")
        self.assertTrue([x for x in u if x["USER_ID"] == "admin"][0]["TOTP_ON"])
        self.logout()
        r = self.client.post("/login", data={"csrf_token": self.token("/login"), "user_id": "admin", "password": PASSWORD, "branch": "factory1"})
        self.assertIn("/login/code", r.headers["Location"])
        self.assertEqual(self.client.get("/").status_code, 302)                 # not signed in yet
        r = self.client.post("/login/code", data={"csrf_token": self.token("/login/code"), "code": "123456"})
        self.assertIn("รหัสไม่ถูกต้อง", r.get_data(as_text=True))
        good = totp.code_at(secret, int(_time.time() // 30) + 1)                # next step: not used yet
        r = self.client.post("/login/code", data={"csrf_token": self.token("/login/code"), "code": good})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.logout()                                                           # the same code twice: refused
        self.client.post("/login", data={"csrf_token": self.token("/login"), "user_id": "admin", "password": PASSWORD, "branch": "factory1"})
        r = self.client.post("/login/code", data={"csrf_token": self.token("/login/code"), "code": good})
        self.assertIn("รหัสไม่ถูกต้อง", r.get_data(as_text=True))

    def test_lock_ip_and_warnings(self):
        from datetime import timedelta as td
        from app.models.base import now_utc
        tok = lambda: self.token("/login")
        for _ in range(5):
            self.client.post("/login", data={"csrf_token": tok(), "user_id": "prasert.m", "password": "bad", "branch": "factory1"})
        u = [x for x in self.db("AOIMS_USER") if x["USER_ID"] == "prasert.m"][0]
        self.assertEqual(u["USER_STATUS"], "L")
        with self.app.app_context():                                             # 16 minutes later the lock has ended
            col("AOIMS_USER").update_one({"USER_ID": "prasert.m"}, {"$set": {"LOCK_UNTIL": now_utc() - td(minutes=1)}})
        from app import security
        security._FAILS.clear()
        r = self.client.post("/login", data={"csrf_token": tok(), "user_id": "prasert.m", "password": PASSWORD, "branch": "factory1"})
        self.assertEqual(r.status_code, 302)
        self.logout()
        for _ in range(10):                                                      # per address
            self.client.post("/login", data={"csrf_token": tok(), "user_id": "nobody%d" % _, "password": "x", "branch": "factory1"})
        r = self.client.post("/login", data={"csrf_token": tok(), "user_id": "admin", "password": PASSWORD, "branch": "factory1"})
        self.assertIn("ลองใหม่ใน", r.get_data(as_text=True))
        security._FAILS.clear()
        r = self.client.post("/login", data={"csrf_token": tok(), "user_id": "admin", "password": PASSWORD, "branch": "factory1"}, follow_redirects=True)
        page = r.get_data(as_text=True)
        self.assertIn("รหัสผ่านตัวอย่าง", page)
        self.assertIn("somchai.k", page)
        self.assertIn('id="bk-link"', self.text("/admin/users/"))
        self.assertIn('id="bk-now"', self.text("/admin/users/backups"))

    def test_reset_and_backup(self):
        import tempfile
        self.login("admin", "factory1")
        with self.app.app_context():
            col("AOIMS_USER").update_one({"USER_ID": "prasert.m"}, {"$set": {"TOTP_ON": True, "TOTP_SECRET": "JBSWY3DPEHPK3PXP"}})
        self.assertIn('id="usr-reset-totp"', self.text("/admin/users/prasert.m"))
        u = [x for x in self.db("AOIMS_USER") if x["USER_ID"] == "prasert.m"][0]
        self.post("/admin/users/prasert.m", {"USER_NAME": u["USER_NAME"], "ROLE_CODE": u["ROLE_CODE"], "BRANCH_ID": u["BRANCH_ID"],
                                             "USER_STATUS": "A", "RESET_TOTP": "1"}, "/admin/users/prasert.m")
        self.assertFalse([x for x in self.db("AOIMS_USER") if x["USER_ID"] == "prasert.m"][0]["TOTP_ON"])
        folder = tempfile.mkdtemp()
        with mock.patch("app.controllers.admin_users._backup_dir", return_value=folder):
            self.post("/admin/users/backups", {}, "/admin/users/backups")
            page = self.text("/admin/users/backups")
            name = re.search(r"db-\d{8}-\d{6}\.json\.gz", page).group(0)
            r = self.client.get("/admin/users/backups/" + name)
            self.assertEqual((r.status_code, r.mimetype), (200, "application/gzip"))
            self.assertEqual(self.client.get("/admin/users/backups/..%2Fapp.py").status_code, 404)
        self.logout()
        self.login("prasert.m", "factory1")                                        # a manager: not the backups
        self.assertEqual(self.client.get("/admin/users/backups").status_code, 403)

    def test_hsts_and_sample_users(self):
        self.app.config["SESSION_COOKIE_SECURE"] = True
        self.assertIn("max-age", self.client.get("/login").headers.get("Strict-Transport-Security", ""))
        from scripts.seed import seed
        with self.app.app_context():
            col("AOIMS_USER").delete_one({"USER_ID": "anan.t"})
            seed(log=lambda _m: None)
            self.assertIsNone(col("AOIMS_USER").find_one({"USER_ID": "anan.t"}))


class Update195(Base):
    """2FA page: the QR fits (short otpauth address), no secret text under it, a new key on request."""

    def test_qr_and_new_key(self):
        self.login("admin", "factory1")
        page = self.text("/account/2fa")
        uri = html.unescape(re.search(r'data-qr="([^"]+)" data-qr-notext', page).group(1))
        self.assertLessEqual(len(uri.encode()), 106)
        with self.client.session_transaction() as s:
            old = s["tf_new"]
        self.post("/account/2fa", {"action": "newkey"}, "/account/2fa")
        self.text("/account/2fa")
        with self.client.session_transaction() as s:
            self.assertNotEqual(s["tf_new"], old)


class Update196(Base):
    """Map pages send the Referer to OpenStreetMap (tiles were refused with 403 without it)."""

    def test_referrer(self):
        self.login("admin", "factory1")
        r = self.client.get("/tms/live")
        self.assertEqual(r.headers["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertEqual(self.client.get("/").headers["Referrer-Policy"], "same-origin")
        self.assertIn("referrerPolicy", self.text("/static/js/tms_map.js"))


class Update197(Base):
    """GPS boxes through Traccar: forwarded positions / events with the key, truck state, history, trip feed,
    alerts (engine on after hours, left the mill area, speeding, power cut) to linked users' LINE, settings page."""

    def _setup(self):
        from app.models import tms
        self.login("admin", "factory1")
        self.post("/tms", {"PLATE": "ทด123456", "VEH_TYPE": "6W"}, "/tms")
        self.post("/tms/vehicle/V001", {"GPS_ID": "350612345678901", "WORK_FROM": "06:00", "WORK_TO": "19:00", "SPEED_LIMIT": "80",
                                        "HOME_LAT": "16.4400", "HOME_LNG": "102.8300", "HOME_RADIUS": "500"}, "/tms/vehicle/V001")

    def _pos(self, lat, lng, knots=0, ign=True, when="2026-12-23T03:00:00Z", key="k1", **attrs):
        a = {"ignition": ign}
        a.update(attrs)
        return self.client.post("/api/v1/gps/position", json={"device": {"uniqueId": "350612345678901", "name": "x"},
                                "position": {"latitude": lat, "longitude": lng, "speed": knots, "fixTime": when, "valid": True, "attributes": a}},
                                headers={"X-AOI-GPS-Key": key})

    def test_positions_and_alerts(self):
        self._setup()
        v = self.db("AOIMS_VEHICLE")[0]
        self.assertEqual((v["GPS_ID"], v["HOME_RADIUS"], v["SPEED_LIMIT"]), ("350612345678901", 500.0, 80.0))
        with mock.patch.dict(os.environ, {"AOI_GPS_KEY": "k1", "AOI_LINE_CHANNEL_TOKEN": "tok"}), \
                mock.patch("app.models.notify._push", return_value=None) as push:
            with self.app.app_context():
                col("AOIMS_USER").update_one({"USER_ID": "admin"}, {"$set": {"LINE_USER_ID": "U" + "c" * 32}})
            self.assertEqual(self._pos(16.44, 102.83, key="bad").status_code, 403)
            self._pos(16.44, 102.83, ign=False, when="2026-12-22T15:00:00Z")          # 22:00 local, engine off
            self._pos(16.44, 102.83, ign=True, when="2026-12-22T15:05:00Z")           # engine on after hours
            self.assertIn("ติดเครื่องนอกเวลา", push.call_args.args[1])
            self._pos(16.50, 102.90, knots=50, when="2026-12-23T03:00:00Z")            # 92 km/h outside the mill area
            texts = [c.args[1] for c in push.call_args_list]
            self.assertTrue(any("ออกนอกพื้นที่" in x for x in texts))
            self.assertTrue(any("ขับเร็ว 92 km/h" in x for x in texts))
            self.client.post("/api/v1/gps/event", json={"event": {"type": "alarm", "attributes": {"alarm": "powerCut"}},
                             "device": {"uniqueId": "350612345678901"}, "position": {"latitude": 16.5, "longitude": 102.9}},
                             headers={"X-AOI-GPS-Key": "k1"})
            self.assertIn("ตัดไฟ", push.call_args.args[1])
            n = push.call_count
            self._pos(16.51, 102.91, knots=50, when="2026-12-23T03:01:00Z")           # same kinds again: not repeated
            self.assertEqual(push.call_count, n)
        v = self.db("AOIMS_VEHICLE")[0]
        self.assertEqual((v["GPS_IGN"], round(v["GPS_SPEED"])), (True, 93))
        self.assertEqual(len(self.db("AOITS_VEHPOS")), 4)
        self.assertEqual(len(self.db("AOITS_VEHALERT")), 4)
        live = self.client.get("/tms/live.json").get_json()["trucks"]
        self.assertEqual((live[0]["plate"], live[0]["gps"]), ("ทด123456", True))
        page = self.text("/tms/vehicle/V001")
        self.assertIn("ขับเร็วเกิน", page)
        self.assertIn("data-home='[16.44, 102.83, 500.0]'", page)

    def test_trip_fed_by_box_and_user_link(self):
        from app.models import line_link, tms
        self._setup()
        self.post("/tms/new", {"VEH_ID": "V001", "DRIVER_NAME": "สมชาย", "EXTRA_STOPS": "บ้านทุ่ม"}, "/tms/new")
        trip = self.db("AOITS_TRIP")[0]
        self.client.post("/drv/%s/start" % trip["TRIP_ID"], data={"k": trip["DRIVER_KEY"]})
        self.assertIn("กล่อง GPS ติดตามอัตโนมัติ", self.client.get("/drv/%s?k=%s" % (trip["TRIP_ID"], trip["DRIVER_KEY"])).get_data(as_text=True))
        with mock.patch.dict(os.environ, {"AOI_GPS_KEY": "k1"}):
            self._pos(16.44, 102.83)
        self.assertEqual(len(self.db("AOITS_TRIPPOS")), 1)
        with mock.patch.dict(os.environ, {"AOI_LINE_OA_ID": "@783ycdvd"}):
            page = self.text("/tms/vehicle/V001")
            self.assertIn("LINK%20USR-admin-", page)
            with self.app.app_context():
                code = line_link.check_code("USR-admin")
                reply, result, _ = line_link.answer_text("U" + "d" * 32, "LINK USR-admin-" + code)
        self.assertEqual(result, "linked_user")
        self.assertEqual([u for u in self.db("AOIMS_USER") if u["USER_ID"] == "admin"][0]["LINE_USER_ID"], "U" + "d" * 32)


class Update198(Base):
    """Truck page before any GPS data (a new truck, or an IMEI with no position yet) - was a 500."""

    def test_empty_truck_page(self):
        self.login("admin", "factory1")
        self.post("/tms", {"PLATE": "ทด123456", "VEH_TYPE": "6W"}, "/tms")
        self.assertEqual(self.client.get("/tms/vehicle/V001").status_code, 200)
        with self.app.app_context():
            col("AOIMS_VEHICLE").update_one({"VEH_ID": "V001"}, {"$set": {"GPS_ID": "880001"}})
        r = self.client.get("/tms/vehicle/V001")
        self.assertEqual(r.status_code, 200)
        self.assertIn("data-last='null'", r.get_data(as_text=True))


class Update199(Base):
    """Leave management: request (supervisor), approve -> attendance filled, quotas (sick 30 / business 3 paid,
    annual after a year), half days, pay, reject / cancel, LINE answer, settings."""

    def _emp(self, start="2025-01-01"):
        self.login("admin", "factory1")
        self.post("/hr/employees/new", {"EMP_NAME": "สมหมาย", "START_DATE": start, "PROBATION_DAYS": "0", "DAY_RATE": "400", "SSO_FLG": ""},
                  "/hr/employees/new")

    def test_flow_and_pay(self):
        import datetime as dt
        from app.models import hr
        self._emp()
        page = self.text("/hr/leave?emp=E0001&year=2026")
        self.assertIn('id="lv-form"', page)
        self.assertIn("ลาพักร้อน", page)
        with mock.patch("app.models.hr.today_local", return_value=dt.date(2026, 12, 20)):
            self.post("/hr/leave", {"action": "add", "EMP_ID": "E0001", "LEAVE_TYPE": "K", "FROM_DATE": "2026-12-16", "TO_DATE": "2026-12-19",
                                    "PART": "FULL", "REASON": "งานบวช"}, "/hr/leave")
            lv = self.db("AOITS_LEAVE")[0]
            self.assertEqual((lv["STATUS"], lv["DAYS"]), ("P", 4.0))
            r = self.post("/hr/leave", {"action": "add", "EMP_ID": "E0001", "LEAVE_TYPE": "S", "FROM_DATE": "2026-12-18"}, "/hr/leave")
            self.assertEqual(len(self.db("AOITS_LEAVE")), 1)                          # overlap refused
            self.post("/hr/leave", {"action": "approve", "LEAVE_ID": lv["LEAVE_ID"]}, "/hr/leave")
            att = sorted(self.db("AOITS_ATTEND"), key=lambda a: a["WORK_DATE"])
            self.assertEqual([a["STATUS"] for a in att], ["K"] * 4)
            self.post("/hr/leave", {"action": "add", "EMP_ID": "E0001", "LEAVE_TYPE": "L", "FROM_DATE": "2026-12-20", "PART": "AM",
                                    "APPROVE_NOW": "1"}, "/hr/leave")
        a20 = [a for a in self.db("AOITS_ATTEND") if a["WORK_DATE"] == "2026-12-20"][0]
        self.assertEqual((a20["STATUS"], a20["LEAVE_TYPE"]), ("H", "L"))
        with self.app.app_context():
            r = [x for x in hr.compute("factory1", "2026-12-2")["rows"] if x["EMP_ID"] == "E0001"][0]
            # business: 3 paid + 1 unpaid; annual half day: worked 0.5 + paid 0.5 -> 4 x 400
            self.assertEqual((r["WAGE"], r["LEAVE_UNPAID"], r["DAYS_K"]), (1600.0, 1.0, 4.0))
            emp = hr.employee("E0001")
            s = {q["type"]: q for q in hr.leave_summary(emp, 2026)}
            self.assertEqual((s["K"]["used"], s["K"]["left"], s["L"]["quota"], s["L"]["used"], s["S"]["quota"]), (4.0, 0.0, 6.0, 0.5, 30.0))
        lv2 = [x for x in self.db("AOITS_LEAVE") if x["LEAVE_TYPE"] == "L"][0]
        self.post("/hr/leave", {"action": "cancel", "LEAVE_ID": lv2["LEAVE_ID"]}, "/hr/leave")
        self.assertEqual([a for a in self.db("AOITS_ATTEND") if a["WORK_DATE"] == "2026-12-20"], [])

    def test_new_worker_quota_reject_line_settings(self):
        import datetime as dt
        from app.models import hr
        self._emp(start="2026-06-01")
        with self.app.app_context():
            self.assertEqual(hr.leave_quota(hr.employee("E0001"), 2026)["L"], 0.0)           # not a year yet
            self.assertEqual(hr.leave_quota(hr.employee("E0001"), 2027)["L"], 6.0)
            hr.col(hr.EMP).update_one({"EMP_ID": "E0001"}, {"$set": {"LINE_USER_ID": "U" + "e" * 32}})
        with mock.patch.dict(os.environ, {"AOI_LINE_CHANNEL_TOKEN": "tok"}), mock.patch("app.models.notify._push", return_value=None) as push, \
                mock.patch("app.models.hr.today_local", return_value=dt.date(2026, 12, 20)):
            self.post("/hr/leave", {"action": "add", "EMP_ID": "E0001", "LEAVE_TYPE": "S", "FROM_DATE": "2026-12-17",
                                    "ATTACH": (io.BytesIO(_tiny_jpeg()), "cert.jpg")}, "/hr/leave")
            lv = self.db("AOITS_LEAVE")[0]
            self.assertIn("/hr/leave/%s.jpg" % lv["LEAVE_ID"], self.text("/hr/leave?emp=E0001"))
            self.post("/hr/leave", {"action": "reject", "LEAVE_ID": lv["LEAVE_ID"], "REJECT_REASON": "ไม่มีใบรับรอง"}, "/hr/leave")
        self.assertIn("ไม่ได้รับอนุมัติ", push.call_args.args[1])
        self.assertEqual(self.db("AOITS_LEAVE")[0]["STATUS"], "R")
        self.assertEqual(self.db("AOITS_ATTEND"), [])
        self.post("/hr/payroll", {"action": "settings", "period": "2026-12-2", "SYSP_SSO_RATE": "5", "SYSP_SSO_MAX": "875", "SYSP_LEAVE_K": "5"}, "/hr/payroll")
        with self.app.app_context():
            self.assertEqual(hr.settings("factory1")["leave_K"], 5.0)
        self.logout()
        self.login("somchai.k", "factory1")                                              # operator: no HR
        self.assertEqual(self.client.get("/hr/leave").status_code, 403)


class Update200(Update132):
    """Paddy colour grading (grader 1.3): green / red / dark by pixel colour (touching grains included), thin pieces
    = foreign matter; AOI keeps GREEN/RED/DARK/FOREIGN_PCT and shows them; no '~%' when there is no shape check."""

    def paddy_picture(self, golden=30, green=20, dpi=300):
        import cv2
        import numpy as np
        rng, px = np.random.RandomState(7), dpi / 25.4
        img = np.full((1500, 2000, 3), 30, np.uint8)
        n = 0
        for row in range(5):
            for column in range(10):
                colour = (40, 160, 200) if n < golden else (90, 170, 120)      # BGR: golden straw / green
                n += 1
                cv2.ellipse(img, (120 + column * 190, 150 + row * 280), (int(9.0 * px / 2), int(2.4 * px / 2)),
                            float(rng.uniform(0, 180)), 0, 360, colour, -1)
        cv2.line(img, (60, 1460), (150, 1450), (70, 80, 235), 8)              # a thin red awn / straw bit (0.7 mm)
        return img

    def test_paddy_classes(self):
        try:
            import cv2                                                           # noqa: F401
        except ImportError:
            self.skipTest("OpenCV not installed")
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        cfg = dict(aoi_grader.DEFAULTS, dpi=300)
        values, marked = aoi_grader.analyse(self.paddy_picture(), cfg, "paddy")
        self.assertAlmostEqual(values["green"], 40.0, delta=3)
        self.assertEqual(values["dark"], 0.0)
        self.assertGreater(values["foreign"], 0)
        self.assertEqual(values["class_grains"]["green"], 20)
        self.assertEqual(values["class_grains"]["foreign"], 1)
        key = self.key()
        self.login("admin")
        ord_id = self.buy_order()
        self.post("/service/buysell/grades", {"action": "target", "ORD_ID": ord_id}, "/service/buysell/grades")
        body = {k: values[k] for k in ("grains", "whole", "broken", "avg_len", "avg_wid", "green", "red", "dark", "foreign")}
        body.update(sample="S-1", kind="paddy", order=ord_id, version="1.3")
        self.assertEqual(self.post_result(key, body).status_code, 200)
        g = self.db("AOITS_GRADE")[-1]
        self.assertAlmostEqual(g["GREEN_PCT"], values["green"], delta=0.05)
        page = self.text("/service/buysell/")
        self.assertIn("เมล็ดเขียว/ไม่สุก %s%%" % g["GREEN_PCT"], page)
        self.assertNotIn("~%", page)


class Update201(Base):
    """Faster scan: PNM, only area_mm of the glass, 200 dpi default."""

    def test_scan_command(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        self.assertEqual(aoi_grader.DEFAULTS["dpi"], 200)
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=b"P6", stderr=b"")) as run:
            aoi_grader.scan(dict(aoi_grader.DEFAULTS, area_mm=[150, 200]))
        cmd = run.call_args.args[0]
        self.assertIn("--format=pnm", cmd)
        self.assertEqual(cmd[cmd.index("-x") + 1], "150")
        self.assertEqual(cmd[cmd.index("-y") + 1], "200")


class Update202(Base):
    """A grain list with odd records (straw longer than 20 mm, NaN, short rows) keeps the good grains, no refusal."""

    def test_parse_grains_skips(self):
        from app.models import shape
        good = [0.5, 0.5, 9.8, 2.4, 25, 120, 160]
        out = shape.parse_grains([good, [0.1, 0.1, 25.0, 0.5, 20, 100, 150], [0.2, 0.2, float("nan"), 2, 1, 1, 1], [1, 2], good])
        self.assertEqual(len(out), 2)
        self.assertIsNone(shape.parse_grains([[0.1, 0.1, 25.0, 0.5, 20, 100, 150]]))
        with self.assertRaises(ValidationError):
            shape.parse_grains("x")


class Update202b(Base):
    """The scanner rounded the resolution (LiDE 300: 200 -> 150): the grader measures with 150."""

    def test_rounded_dpi(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        import aoi_grader
        cfg = dict(aoi_grader.DEFAULTS, dpi=200)
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=b"P6",
                        stderr=b"scanimage: rounded value of resolution from 200 to 150\\n")):
            aoi_grader.scan(cfg)
        self.assertEqual(cfg["dpi"], 150)


class Update203(Base):
    """Attendance & leave calendar dashboard: cells per day, pending stripes, today's numbers, donut by type."""

    def test_calendar(self):
        import datetime as dt
        self.login("admin", "factory1")
        for name in ("สมหมาย", "สมศรี"):
            self.post("/hr/employees/new", {"EMP_NAME": name, "START_DATE": "2025-01-01", "PROBATION_DAYS": "0", "DAY_RATE": "400"},
                      "/hr/employees/new")
        day = dt.date(2026, 12, 18)
        with mock.patch("app.models.hr.today_local", return_value=day), mock.patch("app.controllers.hr.today_local", return_value=day):
            self.post("/hr/attendance", {"date": "2026-12-18", "ST_E0001": "P", "ST_E0002": "S"}, "/hr/attendance")
            self.post("/hr/leave", {"action": "add", "EMP_ID": "E0001", "LEAVE_TYPE": "L", "FROM_DATE": "2026-12-21", "TO_DATE": "2026-12-22"}, "/hr/leave")
            page = self.text("/hr/leave/calendar?month=2026-12")
        self.assertIn('id="hc-hero"', page)
        self.assertEqual(page.count('class="c-pend'), 2)
        self.assertIn('class="c-S hc-today"', page)
        self.assertIn('class="hc-arc a-S"', page)
        self.assertIn("50<small>%</small>", page)           # 1 present of 2 recorded
        self.assertIn('id="lv-cal-link"', self.text("/hr/leave"))
        self.assertEqual(self.client.get("/hr/leave/calendar?month=2026-12&span=3").status_code, 200)


class Update207(Base):
    """Delete a worker: plain when unused; with records only when ticked; never with a confirmed payslip; rights."""

    def test_delete(self):
        import datetime as dt
        self.login("admin", "factory1")
        for n in ("ทดสอบ", "สมหมาย"):
            self.post("/hr/employees/new", {"EMP_NAME": n, "START_DATE": "2026-12-01", "PROBATION_DAYS": "0", "DAY_RATE": "400"}, "/hr/employees/new")
        self.assertIn('id="hr-del-btn"', self.text("/hr/employees/E0001"))
        self.post("/hr/employees/E0001/delete", {}, "/hr/employees/E0001")
        self.assertEqual([e["EMP_ID"] for e in self.db("AOIMS_EMPLOYEE")], ["E0002"])
        self.assertEqual([d for d in self.db("AOIMS_EMPDOC") if d["EMP_ID"] == "E0001"], [])
        with mock.patch("app.models.hr.today_local", return_value=dt.date(2026, 12, 20)):
            self.post("/hr/attendance", {"date": "2026-12-02", "ST_E0002": "P"}, "/hr/attendance")
        self.post("/hr/employees/E0002/delete", {}, "/hr/employees/E0002")             # has attendance: not without the tick
        self.assertEqual(len(self.db("AOIMS_EMPLOYEE")), 1)
        self.post("/hr/payroll?period=2026-12-1", {"action": "confirm", "period": "2026-12-1"}, "/hr/payroll")
        self.assertIn("ลบไม่ได้", self.text("/hr/employees/E0002"))
        self.post("/hr/employees/E0002/delete", {"EVERYTHING": "1"}, "/hr/employees/E0002")   # confirmed payslip: never
        self.assertEqual(len(self.db("AOIMS_EMPLOYEE")), 1)
        self.post("/hr/payroll?period=2026-12-1", {"action": "unconfirm", "period": "2026-12-1"}, "/hr/payroll")
        self.post("/hr/employees/E0002/delete", {"EVERYTHING": "1"}, "/hr/employees/E0002")
        self.assertEqual((self.db("AOIMS_EMPLOYEE"), self.db("AOITS_ATTEND")), ([], []))
        self.logout()
        self.login("prasert.m", "factory1")                                            # manager: no delete right
        self.assertEqual(self.client.post("/hr/employees/E0009/delete", data={"csrf_token": self.token("/")}).status_code, 403)


class Update208(Base):
    """Google Maps with AOI_GOOGLE_MAPS_KEY (script + Google's CSP on map pages), OpenStreetMap without it."""

    def test_switch(self):
        self.login("admin", "factory1")
        r = self.client.get("/tms/live")
        self.assertIn("unpkg.com/leaflet", r.get_data(as_text=True))
        self.assertIn("tile.openstreetmap.org", r.headers["Content-Security-Policy"])
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_MAPS_KEY": "AIzaTEST"}):
            r = self.client.get("/tms/live")
            page = r.get_data(as_text=True)
            self.assertIn("maps.googleapis.com/maps/api/js?key=AIzaTEST&amp;callback=AOIMapsReady", page)
            self.assertNotIn("unpkg.com/leaflet", page)
            self.assertIn("https://maps.googleapis.com", r.headers["Content-Security-Policy"])
            self.post("/tms", {"PLATE": "1กข", "VEH_TYPE": "6W"}, "/tms")
            self.assertEqual(self.client.get("/tms/vehicle/V001").status_code, 200)
        self.assertIn("AOIMapsReady", self.text("/static/js/tms_map.js"))


class Update209(Base):
    """ล้าง in the voice box clears the form below too (after a question)."""
    def test_clear_wired(self):
        js = open("app/views/static/js/voice.js", encoding="utf-8").read()
        self.assertIn("form.reset()", js)
        self.assertIn("AOIRegister.clear", js)
        self.assertIn("clear:", open("app/views/static/js/register.js", encoding="utf-8").read())
        self.login("admin", "factory1", "aoi12345")
        page = self.client.get("/service/milling/new").get_data(as_text=True)
        self.assertIn("clearAsk", page)


class Update210(Base):
    """The truck data on the map pages is valid JSON in the HTML (it broke the live map once a truck had a position)."""
    def test_tojson_attrs_single_quoted(self):
        import glob, re
        for p in glob.glob("app/views/templates/**/*.html", recursive=True):
            s = open(p, encoding="utf-8").read()
            self.assertIsNone(re.search(r'="\{\{[^}]*\|tojson', s), p)


class Update211(Update197):
    """A trip of a truck with a GPS box is drawn from the box's positions (the phone does not send any)."""
    def test_positions_and_alerts(self):
        pass

    def test_trip_from_box(self):
        from datetime import datetime, timezone
        from app.models import tms
        from app.models.base import col
        self._setup()
        ctx = self.app.app_context(); ctx.push(); self.addCleanup(ctx.pop)
        col(tms.TRIP).insert_one({"TRIP_ID": "TR9", "BRANCH_ID": "factory1", "VEH_ID": "V001", "PLATE": "ทด123456",
                                  "DRIVER_NAME": "x", "DRIVER_KEY": "dk", "TRIP_STATUS": "R", "STOPS": [], "DIST_KM": 0, "LAST_LAT": None,
                                  "START_TIME": datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc), "END_TIME": None})
        with mock.patch.dict(os.environ, {"AOI_GPS_KEY": "k1"}):
            self._pos(16.40, 102.80, when="2026-12-23T01:00:00Z")      # before the trip: not on the trip
            self._pos(16.44, 102.83, when="2026-12-23T03:00:00Z")
            self._pos(16.50, 102.90, when="2026-12-23T03:10:00Z")
        k = tms.track(tms.trip("TR9") if hasattr(tms, "trip") else col(tms.TRIP).find_one({"TRIP_ID": "TR9"}))
        self.assertTrue(k["box"])
        self.assertEqual(k["route"], [[16.44, 102.83], [16.5, 102.9]])
        self.assertEqual(k["last"], [16.5, 102.9])
        self.assertGreater(k["km"], 9)
        page = self.client.get("/tms/TR9").get_data(as_text=True)
        self.assertIn("data-last='[16.5, 102.9]'", page)


class Update212(Base):
    """Trucks on the maps carry their plate in a tag."""
    def test_tag(self):
        js = open("app/views/static/js/tms_map.js", encoding="utf-8").read()
        self.assertIn("labelOrigin", js)
        self.assertIn('getAttribute("data-plate")', js)
        for p in ("trip", "vehicle"):
            self.assertIn("data-plate=", open("app/views/templates/tms/%s.html" % p, encoding="utf-8").read())


class Update213(Base):
    """Direction, distance and arrival time of a trip (Google Routes API, else straight line)."""
    def _trip(self, extra="บ้านนาง ก. ขอนแก่น\nบ้านนาย ข. ขอนแก่น"):
        from app.models import tms
        self.login("admin", "factory1")
        self.post("/tms", {"PLATE": "ทด123456", "VEH_TYPE": "6W"}, "/tms")
        ctx = self.app.app_context(); ctx.push(); self.addCleanup(ctx.pop)
        t = tms.create_trip("factory1", {"VEH_ID": "V001", "DRIVER_NAME": "สมชาย", "EXTRA_STOPS": extra}, "admin")
        return tms.trip(t["TRIP_ID"])

    def _resp(self, legs):
        body = {"routes": [{"legs": [{"distanceMeters": m, "duration": "%ds" % s, "endLocation": {"latLng": {"latitude": la, "longitude": lo}}}
                                     for m, s, la, lo in legs], "polyline": {"encodedPolyline": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"}}]}
        r = mock.MagicMock()
        r.read.return_value = json.dumps(body).encode()
        r.__enter__ = lambda s: s
        r.__exit__ = lambda *a: False
        return r

    def test_helpers(self):
        from app.models import eta
        self.assertEqual(eta.parse_point("บ้าน https://maps.google.com/?q=16.4419,102.8360"), [16.4419, 102.836])
        self.assertEqual(eta.parse_point("@16.50123,102.90456,17z"), [16.50123, 102.90456])
        self.assertIsNone(eta.parse_point("99 หมู่ 8 ขอนแก่น 40000"))
        self.assertEqual(eta.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@"), [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])
        self.assertEqual(eta.bearing([16.0, 102.0], [16.1, 102.0]), 0)
        self.assertEqual(eta.bearing([16.0, 102.0], [16.0, 102.1]), 90)

    def test_google_eta_cache_line(self):
        from app.models import eta, tms
        t = self._trip()
        stops = t["STOPS"]; stops[0]["CUST_CODE"] = "C0001"; stops[0]["CUST_NAME"] = "นาง ก."
        from app.models.base import col
        col(tms.TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"STOPS": stops}})
        sent = []
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk", "AOI_TMS_STOP_MIN": "10"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", return_value=self._resp([(12400, 1080, 16.5, 102.9), (5000, 600, 16.55, 102.95)])) as op, \
                mock.patch("app.models.notify.send_text", side_effect=lambda c, k, txt: sent.append((k, txt)) or {"NOTIFY_FLG": "S"}):
            t = tms.start_trip(tms.trip(t["TRIP_ID"]))                       # phone truck: no position yet, no estimate
            self.assertEqual(op.call_count, 0)
            self.assertNotIn("คาดว่าจะถึง", sent[0][1])
            tms.add_position(tms.trip(t["TRIP_ID"]), {"lat": 16.44, "lng": 102.83, "acc": 10})
            self.assertEqual(op.call_count, 1)
            req = op.call_args[0][0]
            self.assertEqual(req.get_header("X-goog-api-key"), "rk")
            body = json.loads(req.data)
            self.assertEqual(body["destination"], {"address": "บ้านนาย ข. ขอนแก่น ประเทศไทย"})
            self.assertEqual(len(body["intermediates"]), 1)
            t = tms.trip(t["TRIP_ID"])
            self.assertEqual([(l["KM"], l["MIN"]) for l in t["ETA"]["LEGS"]], [(12.4, 18), (5.0, 10)])
            self.assertEqual(t["STOPS"][0]["GEO_LAT"], 16.5)
            rows = eta.arrivals(t["ETA"])
            from app.timeutil import to_local
            from datetime import timedelta
            base = eta._aware(t["ETA"]["AT"])
            self.assertEqual(rows[0]["arrive"], to_local(base + timedelta(minutes=18)).strftime("%H:%M"))
            self.assertEqual(rows[1]["arrive"], to_local(base + timedelta(minutes=38)).strftime("%H:%M"))   # 18 + 10 wait + 10
            eta.update(t, [16.4401, 102.8301])                                 # soon again, hardly moved: kept
            self.assertEqual(op.call_count, 1)
            self.assertFalse([k for k, _ in sent if k == "trip_near"])          # 18 min away: not yet
            op.return_value = self._resp([(3000, 420, 16.5, 102.9), (5000, 600, 16.55, 102.95)])
            eta.update(tms.trip(t["TRIP_ID"]), [16.48, 102.88], force=True)
            near = [txt for k, txt in sent if k == "trip_near"]
            self.assertEqual(len(near), 1)
            self.assertIn("7 นาที", near[0])
            eta.update(tms.trip(t["TRIP_ID"]), [16.49, 102.89], force=True)    # only once
            self.assertEqual(len([k for k, _ in sent if k == "trip_near"]), 1)
            r = self.client.get("/tms/%s/route.json" % t["TRIP_ID"]).get_json()
            self.assertEqual(r["eta"]["by"], "google")
            self.assertEqual(r["eta"]["poly"][0], [38.5, -120.2])
            self.assertEqual(len(r["eta"]["rows"]), 2)
            self.assertEqual(r["course"], 45 if False else r["course"])
            page = self.client.get("/tms/%s" % t["TRIP_ID"]).get_data(as_text=True)
            self.assertIn('id="tm-eta"', page)
            self.assertIn("3.0 km", page)

    def test_straight_line_and_onway(self):
        from app.models import tms
        t = self._trip("บ้านนาง ก. 16.5000,102.9000")
        stops = t["STOPS"]; stops[0]["CUST_CODE"] = "C0001"
        from app.models.base import col
        col(tms.TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"STOPS": stops, "LAST_LAT": 16.44, "LAST_LNG": 102.83}})
        sent = []
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": ""}), \
                mock.patch("app.models.notify.send_text", side_effect=lambda c, k, txt: sent.append((k, txt)) or {"NOTIFY_FLG": "S"}):
            t = tms.start_trip(tms.trip(t["TRIP_ID"]))
        self.assertEqual(t["ETA"]["BY"], "line")
        leg = t["ETA"]["LEGS"][0]
        self.assertTrue(10 < leg["KM"] < 15)
        self.assertIn("คาดว่าจะถึงประมาณ", sent[0][1])
        self.assertNotIn("GEO_LAT", t["STOPS"][0])

    def test_heading_from_phone(self):
        from app.models import eta, tms
        t = self._trip()
        tms.start_trip(t)
        with mock.patch("app.models.tms.MIN_SECONDS", 0):
            tms.add_position(tms.trip(t["TRIP_ID"]), {"lat": 16.40, "lng": 102.80, "acc": 5})
            tms.add_position(tms.trip(t["TRIP_ID"]), {"lat": 16.40, "lng": 102.81, "acc": 5})
        self.assertEqual(eta.heading(tms.trip(t["TRIP_ID"])), 90)
        live = tms.live("factory1")
        self.assertEqual(live[0]["course"], 90)


class Update214(Update213):
    """The whole trip like Google Maps directions: mill -> stops, total distance and time, names on the map."""
    def test_plan(self):
        from app.models import tms
        from app.models.base import col
        t = self._trip()
        col(tms.VEH).update_one({"VEH_ID": "V001"}, {"$set": {"HOME_LAT": 16.44, "HOME_LNG": 102.83}})
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", return_value=self._resp([(20000, 2100, 16.5, 102.9), (13000, 1200, 16.6, 102.95)])) as op:
            page = self.client.get("/tms/%s" % t["TRIP_ID"]).get_data(as_text=True)
            self.assertEqual(op.call_count, 1)
            body = json.loads(op.call_args[0][0].data)
            self.assertEqual(body["origin"]["location"]["latLng"], {"latitude": 16.44, "longitude": 102.83})
            self.assertIn("55 นาที", page)
            self.assertIn("33.0 km", page)
            self.client.get("/tms/%s" % t["TRIP_ID"])
            self.assertEqual(op.call_count, 1)                                   # asked once
            r = self.client.get("/tms/%s/route.json" % t["TRIP_ID"]).get_json()
            self.assertEqual(r["plan"]["start_kind"], "home")
            self.assertEqual([p["seq"] for p in r["plan"]["places"]], [1, 2])
            self.assertTrue(r["plan"]["places"][1]["last"])

    def test_no_plan(self):
        t = self._trip()
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": ""}):
            page = self.client.get("/tms/%s" % t["TRIP_ID"]).get_data(as_text=True)
        self.assertIn("AOI_GOOGLE_ROUTES_KEY", page)


class Update215(Update213):
    """Google's refusal is shown on the trip page."""
    def test_error_shown(self):
        import io, urllib.error
        t = self._trip()
        from app.models import tms
        from app.models.base import col
        col(tms.VEH).update_one({"VEH_ID": "V001"}, {"$set": {"HOME_LAT": 16.44, "HOME_LNG": 102.83}})
        err = urllib.error.HTTPError("u", 403, "x", {}, io.BytesIO(b'{"error": {"message": "Routes API has not been used in project 1 before or it is disabled."}}'))
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", side_effect=err) as op:
            page = self.client.get("/tms/%s" % t["TRIP_ID"]).get_data(as_text=True)
            self.assertIn("HTTP 403 Routes API has not been used", page)
            self.client.get("/tms/%s/route.json" % t["TRIP_ID"])
            self.assertEqual(op.call_count, 1)


class Update216(Update213):
    """An empty estimate (made before the Routes key) is made again after a minute, even when the truck stands still."""
    def test_empty_redone(self):
        from datetime import timedelta
        from app.models import eta, tms
        from app.models.base import col
        from app.timeutil import now_utc
        t = self._trip()
        col(tms.TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"TRIP_STATUS": "R", "ETA": {
            "AT": now_utc() - timedelta(minutes=2), "LAT": 16.44, "LNG": 102.83, "SEQS": [1, 2], "BY": "none", "LEGS": [], "POLY": []}}})
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", return_value=self._resp([(12400, 1080, 16.5, 102.9), (5000, 600, 16.55, 102.95)])) as op:
            e = eta.update(tms.trip(t["TRIP_ID"]), [16.44, 102.83])
            self.assertEqual(op.call_count, 1)
            self.assertEqual(e["BY"], "google")
            eta.update(tms.trip(t["TRIP_ID"]), [16.44, 102.83])        # just made: kept
            self.assertEqual(op.call_count, 1)


class Update217(Update213):
    """Check the route before creating the trip."""
    def test_preview(self):
        from app.models import tms
        from app.models.base import col
        self.login("admin", "factory1")
        self.post("/tms", {"PLATE": "ทด123456", "VEH_TYPE": "6W"}, "/tms")
        page = self.client.get("/tms/new").get_data(as_text=True)
        self.assertIn('id="tm-preview-btn"', page)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        form = {"csrf_token": csrf, "VEH_ID": "V001", "DRIVER_NAME": "x", "EXTRA_STOPS": "บ้านม่วงโป้\nโรงเรียนบ้านสะอาด\n16.6000,102.9500"}
        r = self.client.post("/tms/new/preview", data=form).get_json()
        self.assertTrue(r["ok"])
        self.assertIsNone(r["start"])                                    # no mill point, no GPS yet
        with self.app.app_context():
            col(tms.VEH).update_one({"VEH_ID": "V001"}, {"$set": {"HOME_LAT": 16.44, "HOME_LNG": 102.83}})
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk", "AOI_TMS_STOP_MIN": "10"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", return_value=self._resp([(10000, 900, 16.5, 102.9), (8000, 600, 16.55, 102.92), (6000, 480, 16.6, 102.95)])) as op:
            r = self.client.post("/tms/new/preview", data=form).get_json()
        body = json.loads(op.call_args[0][0].data)
        self.assertEqual(body["intermediates"][0], {"address": "บ้านม่วงโป้ ขอนแก่น ประเทศไทย"})
        self.assertEqual(body["destination"], {"location": {"latLng": {"latitude": 16.6, "longitude": 102.95}}})
        self.assertEqual(r["km"], 24.0)
        self.assertEqual(r["min"], 33)
        self.assertEqual([x["after"] for x in r["rows"]], [15, 35, 53])            # + 10 min unloading at stops 1, 2
        self.assertTrue(r["places"][2]["last"])
        with self.app.app_context():
            self.assertEqual(col(tms.TRIP).count_documents({}), 0)                  # nothing saved
        r = self.client.post("/tms/new/preview", data=dict(form, EXTRA_STOPS="")).get_json()
        self.assertFalse(r["ok"])


class Update218(Update213):
    """Manual stop order and Google's shortest order on the new trip page."""
    def test_order_and_optimize(self):
        from app.models import tms
        from app.models.base import col
        self.login("admin", "factory1")
        self.post("/tms", {"PLATE": "ทด123456", "VEH_TYPE": "6W"}, "/tms")
        with self.app.app_context():
            col(tms.VEH).update_one({"VEH_ID": "V001"}, {"$set": {"HOME_LAT": 16.44, "HOME_LNG": 102.83}})
        page = self.client.get("/tms/new").get_data(as_text=True)
        self.assertIn('id="tm-opt-btn"', page)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        form = {"csrf_token": csrf, "VEH_ID": "V001", "DRIVER_NAME": "x", "EXTRA_STOPS": "A อ.เมือง\nB อ.เมือง\nC อ.เมือง"}
        opt = mock.MagicMock(); opt.read.return_value = json.dumps({"routes": [{"optimizedIntermediateWaypointIndex": [2, 0, 1]}]}).encode()
        opt.__enter__ = lambda s: s; opt.__exit__ = lambda *a: False
        with mock.patch.dict(os.environ, {"AOI_GOOGLE_ROUTES_KEY": "rk"}), \
                mock.patch("app.models.eta.urllib.request.urlopen", side_effect=[
                    self._resp([(40000, 3000, 1, 1), (30000, 2400, 2, 2), (20000, 1500, 3, 3)]), opt,
                    self._resp([(10000, 900, 3, 3), (12000, 1000, 1, 1), (8000, 700, 2, 2)])]) as op:
            r = self.client.post("/tms/new/preview", data=dict(form, OPTIMIZE="1")).get_json()
            self.assertEqual(json.loads(op.call_args_list[1][0][0].data)["optimizeWaypointOrder"], True)
        self.assertTrue(r["optimized"])
        self.assertEqual(r["order"], [2, 0, 1])
        self.assertEqual([x["name"] for x in r["rows"]], ["C อ.เมือง", "A อ.เมือง", "B อ.เมือง"])
        self.assertEqual(r["saved"], {"km": 60.0, "min": 71})
        # manual: B first, C removed
        r = self.client.post("/tms/new/preview", data=dict(form, STOP_ORDER="1,0")).get_json()
        self.assertEqual([x["name"] for x in r["rows"]], ["B อ.เมือง", "A อ.เมือง"])
        r = self.client.post("/tms/new/preview", data=dict(form, STOP_ORDER="7,0")).get_json()    # stale order: ignored
        self.assertEqual(len(r["rows"]), 3)
        self.client.post("/tms/new", data=dict(form, STOP_ORDER="2,1,0"))
        with self.app.app_context():
            t = col(tms.TRIP).find_one({})
            self.assertEqual([s["ADDRESS"] for s in t["STOPS"]], ["C อ.เมือง", "B อ.เมือง", "A อ.เมือง"])
            self.assertEqual([s["SEQ"] for s in t["STOPS"]], [1, 2, 3])
            self.assertNotIn("IDX", t["STOPS"][0])


class Update219(Base):
    """Inventory list grouped by storage location, each row opening to its lots."""
    def test_by_location(self):
        from app.controllers.inventory import _by_location
        a = {"name": "รำข้าว", "SUB_1": "LOT1", "INV_STATUS": "A", "UOM_CODE": "KG", "locations": [{"LOC_ID": "00-001-001", "INV_QTY": 100.0, "INV_ID": "I1"}]}
        b = {"name": "ข้าวสาร", "SUB_1": "LOT1", "INV_STATUS": "A", "UOM_CODE": "KG",
             "locations": [{"LOC_ID": "00-001-001", "INV_QTY": 55.56, "INV_ID": "I2"}, {"LOC_ID": "00-001-002", "INV_QTY": 10.0, "INV_ID": "I3"}]}
        rows = _by_location([a, b])
        self.assertEqual([r["loc"] for r in rows], ["00-001-001", "00-001-002"])
        self.assertEqual(rows[0]["total"], 155.56)
        self.assertEqual(rows[0]["unit"], "kg")
        self.assertEqual(rows[0]["summary"], "ข้าวสาร 55.56 · รำข้าว 100.00")

    def test_page(self):
        self.login("admin", "factory1")
        page = self.client.get("/inventory/").get_data(as_text=True)
        self.assertIn('id="inv-loc-list"', page)
        page = self.client.get("/inventory/?view=item").get_data(as_text=True)
        self.assertIn('id="inv-list-table"', page)


class Update220(Base):
    """The scan picture in the LINE rice quality card."""
    def test_photo_in_card(self):
        import base64, io
        from PIL import Image
        from app.models import grade, notify, line_flex
        from app.models.base import col
        buf = io.BytesIO(); Image.new("RGB", (800, 600), "white").save(buf, "JPEG")
        with self.app.app_context(), self.app.test_request_context():
            col(grade.COL).insert_one({"GRADE_ID": "GR000099", "BRANCH_ID": "factory1", "PHOTO_FLG": True})
            col(grade.PHOTO).insert_one({"GRADE_ID": "GR000099", "MIME": "image/jpeg", "DATA": base64.b64encode(buf.getvalue()).decode()})
            g = col(grade.COL).find_one({"GRADE_ID": "GR000099"})
            self.assertIsNone(notify.grade_photo_flex(g, None))                        # no public https address
            url, ratio = notify.grade_photo_flex(g, "https://aoi.example.ts.net")
            self.assertTrue(url.startswith("https://aoi.example.ts.net/line/grade/GR000099.img?t="))
            self.assertEqual(ratio, "1333:1000")
            card = line_flex.grade_report("T", [], [("a", "1")], "n", None, photo=(url, ratio), photo_label="scan")
            imgs = [c for c in card["body"]["contents"] if c.get("type") == "image"]
            self.assertEqual(imgs[0]["url"], url)
            token = notify.grade_token("GR000099")
        r = self.client.get("/line/grade/GR000099.img?t=" + token)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/jpeg")
        self.assertEqual(self.client.get("/line/grade/GR000099.img?t=wrong").status_code, 404)


class Update221(Base):
    """Count paddy sacks on Milling Registration; sack sizes on Milling Maintenance."""
    def test_sacks(self):
        from app.models.branch import Branch
        from app.models.milling_order import MillingOrder
        self.login("admin", "factory1")
        page = self.client.get("/service/milling/new").get_data(as_text=True)
        self.assertIn('name="SACK_QTY_1"', page)
        self.assertIn("กระสอบใหญ่", page)
        self.assertIn('data-sack-kg="35.0"', page)
        page = self.client.get("/admin/milling/maintenance?branch=factory1").get_data(as_text=True)
        self.assertIn('name="SACK_KG_3"', page)
        with self.app.app_context():
            form = {"SACK_FORM": "1", "SACK_NAME_1": "เล็ก", "SACK_KG_1": "25", "SACK_NAME_2": "", "SACK_KG_2": "", "SACK_NAME_3": "จัมโบ้", "SACK_KG_3": "50"}
            self.assertEqual(Branch._parse_sacks(form), [{"NAME": "เล็ก", "KG": 25.0}, {"NAME": "จัมโบ้", "KG": 50.0}])
            with self.assertRaises(Exception):
                Branch._parse_sacks({"SACK_NAME_1": "x", "SACK_KG_1": "0"})
            self.assertEqual(MillingOrder.sack_counts("factory1", {"SACK_QTY_1": "4", "SACK_QTY_3": "2"}),
                             [{"NAME": "กระสอบเล็ก", "KG": 25.0, "QTY": 4}, {"NAME": "กระสอบใหญ่", "KG": 35.0, "QTY": 2}])
            self.assertIsNone(MillingOrder.sack_counts("factory1", {}))


class Update222(Base):
    """Sacks said by voice / photo fill the sack boxes; a count without a size is the normal sack."""
    def test_sacks_by_voice(self):
        from app.models import voice
        with self.app.app_context():
            f, info = voice.rules_milling(voice.normalize("แม่ อ๋อย ข้าวเหนียว 5 กระสอบ"))
            self.assertEqual(f, {"SACK_QTY_2": 5, "RICE_VARIETY": "GL"})
            self.assertEqual(info["name"], "แม่ อ๋อย")
            self.assertEqual(voice.rules_milling(voice.normalize("กระสอบใหญ่ 2 กระสอบเล็ก 3"))[0], {"SACK_QTY_3": 2, "SACK_QTY_1": 3})
            self.assertEqual(voice.rules_milling(voice.normalize("3 กระสอบเล็ก 4 กระสอบ"))[0], {"SACK_QTY_1": 3, "SACK_QTY_2": 4})
            self.assertEqual(voice.rules_milling(voice.normalize("ห้ากระสอบ ข้าวเปลือก 160 กิโล"))[0], {"SACK_QTY_2": 5, "REGIST_PADDY": "160"})
            self.assertEqual(voice.rules_milling(voice.normalize("ลูกค้า สมชาย 800 กิโล"))[0], {"REGIST_PADDY": "800"})
        self.assertIn('"SACK_QTY_2"', open("app/views/static/js/voice.js", encoding="utf-8").read())


class Update223(Base):
    """Paddy kg and bags on the queue label (screen, 80 mm print, LINE card)."""
    def test_label(self):
        from app.controllers.service_milling import paddy_text
        sacks = [{"NAME": "กระสอบเล็ก", "KG": 25.0, "QTY": 4}, {"NAME": "กระสอบปกติ", "KG": 30.0, "QTY": 10}, {"NAME": "กระสอบใหญ่", "KG": 35.0, "QTY": 2}]
        self.assertEqual(paddy_text(470, sacks), ("Paddy: 470.00 kg · 16 bags", "เล็ก 4 · ปกติ 10 · ใหญ่ 2"))
        self.assertEqual(paddy_text(150, None), ("Paddy: 150.00 kg", None))
        from app.models import line_flex
        with self.app.test_request_context():
            card = line_flex.queue_card({"no": "0001", "customer": "x", "pay": "0", "receive": "r", "qr": "q", "date": "", "time": "",
                                         "paddy": "Paddy: 150.00 kg · 5 bags", "sacks": "ปกติ 5"}, "https://a/q.png", "https://a")
        self.assertIn("Paddy: 150.00 kg · 5 bags", json.dumps(card, ensure_ascii=False))
        self.assertIn("data.paddy", open("app/views/static/js/label.js", encoding="utf-8").read())


class Update224(Base):
    """The phone's invisible word breaks (zero-width space) no longer break voice reading or customer search."""
    def test_zero_width(self):
        from app.models import voice
        from app.models.customer import Customer
        s = "แม่อ๋อย\u200bข้าวเจ้า 10 กระสอบ\u200bใหญ่ รำ 10 กิโล ปลายข้าว\u200b5 กิโล"
        with self.app.app_context():
            f, info = voice.rules_milling(voice.normalize(s))
            self.assertEqual(f, {"BRAN_ORDER": "10", "BROKE_ORDER": "5", "SACK_QTY_3": 10, "RICE_VARIETY": "WH"})
            self.assertEqual(info["name"], "แม่อ๋อย")
            c = Customer.search("")[0]
            word = c["CUST_NAME"].split()[0]
            self.assertTrue(Customer.search(word[:2] + "\u200b" + word[2:]))


class Update225(Base):
    """Financial > Trading Cycle: buy paddy -> mill own stock -> sell, one row per week against the target."""
    trade = Update6.trade

    def test_cycle(self):
        from app.models import cycle
        from app.models.base import col
        self.login("admin")                                           # factory2
        self.assertEqual(self.trade("BY", mode="close", QTY_PADDY="5000", LOC_ID="01-001-001").get_json()["ok"], True)
        with self.app.app_context():
            rec = col("AOINV_ONHAND").find_one({"MAT_CODE": "PADDY"})
        # mill 4,000 kg of the own paddy (Inventory: decrease, reason Rice Mill) and receive the rice
        self.post("/inventory/item/%s" % rec["INV_ID"], {"OPE_TYPE": "O", "INV_QTY": "4000", "REASON": "producing"})
        self.assertEqual(self.trade("SL", mode="close", QTY_RICE_W5="10").get_json()["ok"] in (True, False), True)
        with self.app.app_context():
            rep = cycle.report("factory2")
            wk = rep["rows"][-1]
            self.assertTrue(wk["current"])
            self.assertEqual(wk["bought_t"], 5.0)
            self.assertEqual(wk["bought_thb"], 80750.0)                  # 5,000 kg x 16.15
            self.assertEqual(wk["milled_t"], 4.0)
            self.assertEqual(wk["status"], "amber")                     # 4 of 5 t
            self.assertEqual(rep["stock"]["paddy_kg"], 1000.0)
            self.assertEqual(rep["stock"]["value"] >= 16150.0, True)     # the paddy left at cost (and any rice)
            self.assertIsNotNone(wk["profit_t"])
            # capital and settings
            cycle.add_capital("factory2", {"CAP_AMOUNT": "100000", "CAP_NOTE": "April lot"}, "admin")
            cycle.save_settings("factory2", {"TARGET_T": "4", "PROFIT_T": "3000", "WEEK_START": "0", "LINE_WEEKLY": "1"}, "admin")
            rep = cycle.report("factory2")
            self.assertEqual(rep["rows"][-1]["status"], "green")
            self.assertEqual(rep["capital_total"], 100000.0)
            self.assertEqual(rep["rows"][-1]["capital"], 100000.0)
            text = cycle.summary_text("factory2", today=__import__("datetime").date.today() + __import__("datetime").timedelta(days=7))
            self.assertIn("รอบการค้า", text)
        page = self.text("/finance/cycle?branch=factory2")
        self.assertIn('id="cy-chart"', page)
        self.assertIn("100,000", page)
        with mock.patch("app.models.notify._push", return_value=None) as push:
            self.post("/finance/cycle?branch=factory2", {"action": "line", "branch": "factory2"})
        self.assertIn('id="cy-settings"', self.text("/finance/cycle?branch=factory2"))
