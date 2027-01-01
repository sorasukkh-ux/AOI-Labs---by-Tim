# AOI Labs - by Tim

Rice mill system: milling, buying, selling, inventory and finance.
This is the **base project**: Python (Flask) + MongoDB + HTML5/JavaScript, organised as **MVC**.

It follows the design prototype (`AOI Labs - by Tim.html`) and **AOI DB Structure 1.26**.

## What is built

| Area | Screens | Status |
|---|---|---|
| Sign-in | User ID, password, operating branch; account lock after 5 failed attempts | Built |
| Home | Menu groups and sub-groups, filtered by the role's View permission | Built |
| Administration | Milling Production, Milling Maintenance, User Maintenance, Role Authorization, Customer Registration | Built |
| Service | Customer Service (milling order registration with label preview; Buy and Sell tables), Milling Order List (editable details, delivery time confirmation, status with hold reason and inventory inbound at Finished, priority and pickup method on each card, details pop-up, cancellation requests, delivery details), Buying/Selling Order List (take-home bran/broken rice orders) | Built |
| Service | Current Services (prices and the queue status in one screen, refreshes every 30 s) | Built |
| Inventory | Inventory List (add, edit, transfer), Historical, Dashboard | Built |
| Financial | Pricing (market prices from the Thai Rice Millers Association, profit check), Market prices (source and mapping), Margin, Account, Marketing, Investment & Break-even (draft) | Built |
| Automation | AI (forecast, price advice, alerts, ask the system), Hardware Control (machine status, start/stop), Electricity (meter readings, rate, cost, post to Account), Machine Usage Statistics | Built, ready to connect devices |

Every menu opens its screen. A menu added later without a screen appears with a dashed border and opens a "not built yet" page.
Their collections and indexes already exist, and prices, the milling promotion and the account ledger
are already used by the milling orders (prices and promotion come from the starting data).

## Start it in GitHub Codespaces

1. Open the repository's codespace.
2. Put the project files in the codespace (first time only): drag `aoi-labs-base.zip` into the file list
   on the left, then in the terminal run:
   ```bash
   unzip -o aoi-labs-base.zip && rm aoi-labs-base.zip
   ```
3. Start everything:
   ```bash
   bash start.sh
   ```
   The script installs the Python packages, creates `.env` with a random secret key, starts MongoDB,
   adds the starting data and starts the server.
4. When the terminal shows `Running on http://127.0.0.1:5000`, open that address (a pop-up offers
   "Open in Browser"; the PORTS tab lists it too). The address is private to your GitHub account.
5. Sign in. Sample users (password `aoi12345` for all, change them in User Maintenance):

   | User ID | Role | Authorized branch |
   |---|---|---|
   | `admin` | Administrator | All factories |
   | `prasert.m` | Manager | All factories |
   | `somchai.k` | Operator | Factory 1 |
   | `wanida.s` | Accountant | Factory 2 |

6. Save the files to GitHub:
   ```bash
   git add -A && git commit -m "Base project" && git push
   ```

Stop the server with Ctrl+C. Start it again any time with `bash start.sh`.

### If MongoDB does not start

`start.sh` uses a `mongod` program if the codespace has one, otherwise Docker (`mongo:7`).
If neither is available it stops and lists the options:

- **Rebuild the codespace**: Command Palette, "Codespaces: Rebuild Container". The file
  `.devcontainer/devcontainer.json` uses GitHub's standard codespace image, which already has Python, pip
  and Docker, so `bash start.sh` works afterwards. (Do not add the "docker-in-docker" feature to it: on this
  image it fails to install and the codespace opens in recovery mode, without pip or Docker.)
- **Codespace in recovery mode** (the terminal shows Alpine Linux, "No module named pip"): make a new codespace
  instead. Push your work first (`git push`), or on github.com/codespaces use "Export changes to a branch".
- **Use MongoDB Atlas**: put the connection string in `.env` as `AOI_MONGO_URI`.
- **Look at the screens without a database**: `bash start.sh demo` (sample data, nothing is saved).

## Check that everything works

```bash
bash start.sh test
```

This runs the automated tests twice: on the in-memory stand-in, then on your MongoDB (each test in its
own throw-away database `aoi_test_...`, removed afterwards). **Run this once in the codespace**: the
project was developed where no MongoDB was available, so the tests have only been run on the stand-in.

## MVC structure

```
app/
  models/            MODEL        one module per collection + the business rules
    rules/                        plain functions: yield, charges, status flow, receive time
    schema.py                     every collection of DB Structure 1.26 and its indexes
  controllers/       CONTROLLER   URL routes: check permission, call models, choose a view
  views/             VIEW
    templates/                    HTML5 pages (Jinja), with the prototype's markup
    static/                       the prototype's stylesheet, JavaScript, logo
  translations/                   th.json, en.json (interface text)
  security.py                     session, role permissions, CSRF protection
  db.py                           MongoDB connection
  memory_db.py                    in-memory stand-in used by the tests and demo mode
scripts/seed.py                   starting data
tests/                            automated tests
run.py, start.sh                  start the server
```

How one request travels, for example saving the output ratios:

1. **View**: `views/templates/admin/milling_production.html` posts the form.
2. **Controller**: `controllers/admin_milling.py` checks the role has Edit on `AD_MILLPROD` and that
   the user may maintain that branch, then calls the model.
3. **Model**: `models/mill_yield.py` applies the rule in `models/rules/yield_rule.py`
   (the four ratios must not total more than 100%) and writes `AOIMS_MILLYIELD`.
4. **Controller** redirects back; the **View** shows the saved values or the error message.

### Adding a screen

1. Model: add `app/models/<name>.py` (reads and writes of its collection, validation).
2. Controller: add `app/controllers/<name>.py` with a blueprint, protect each route with
   `@require("MENU_CODE", "view" | "create" | "edit" | "delete" | "approve")`, register it in
   `controllers/__init__.py` and map the menu code in `controllers/common.py` (`MENU_ENDPOINTS`).
3. View: add templates under `app/views/templates/`, text keys in both translation files.
4. Add tests in `tests/`.

## Rules carried over from the design

- **Branch**: the operating branch is the one chosen at sign-in. A user fixed to one branch always
  works there. Only maintenance screens have a branch selector, limited to the user's branches.
- **Permissions**: checked on the server for every request. `ADMIN` always has full access. Cancelling
  an order needs the Delete right; answering a cancellation request needs the Approve right.
- **Output ratios**: each 0 to 1, total not more than 1.
- **Payment**: milling/packaging fee (rice output rounded up to full units) + bran and broken rice
  taken home (selling price, milling promotion discount up to the customer's own output) + delivery
  fee (distance x rate, delivery orders only). Posted to the account ledger when the order is closed.
- **Receive time**: orders In-process first, then the Queue by priority and registration time; milling
  only inside operating hours; rounded up to the next receiving period.
- **Status flow**: Queue -> In-process/Hold; In-process -> Hold/Finished; Hold -> Queue/Cancelled;
  Finished -> Ready for Delivery (delivery) / Closed (take-away) / Cancelled; Ready for Delivery -> Closed.
- **Linked orders (update 28)**: a milling order with take-home bran/broken rice cannot be Closed or Cancelled
  until its buying/selling orders (SL-...) are Closed or Cancelled; the order card shows which ones are still open.
- **One take-home order (update 39)**: the bran and broken rice a milling customer takes home are ONE selling order
  with a line per SKU (`ORD_ITEMS`). **Edit items** on the Buying/Selling Order List changes the kg per line while
  the order is Open or Prepared (charged as at registration: milling discount up to the customer's own output); at
  Prepared the stock kept for the customer is corrected; the milling order's take-home kg and charges follow.
  Prepared asks the kg received per line, one location. **Update 42:** a buying/selling order is prepared and closed on
  its own, without waiting for the milling order's status. Earlier orders (one per SKU, still Open) are merged once by
  `start.sh`.
- **Two views (update 46)**: the Milling Order List has *Active* (Queue, In process, Hold, Finished, Ready for
  delivery - in the list sequence below) and *Closed / cancelled* (newest first, the latest 200; search for older),
  each with its status chips and counts. A scanned label of an order in the other view opens that view.
- **List sequence (update 44)**: Milling Maintenance > Milling order list sequence, per factory: *material type base*
  (variety Jasmine, White, Glutinous > status > priority), *order status base* (status > variety > priority, the
  default) or *order priority base* (priority > variety > status). Orders waiting for an answer stay on top; the
  registration time decides last. It orders the Milling Order List, Current Services and the TV; receive times are
  calculated as before.
- **Numbers**: order ID `ML-YYYYMMDD-NNNN` (queue number `NNNN` restarts each day),
  customer code `C` + `YYMMDD` + 3 digits, QR text `AOI-ML-YYYYMMDD-NNNN`.

## Screens and the design prototype

The built screens use the prototype's own stylesheet (`app/views/static/css/app.css` starts with it,
unchanged) and its markup: the same buttons, cards, chips, coloured status drop-down, pop-up and
printed QR label. Differences that remain, and why:

- **Customer on a milling order**: must be chosen from the customer master (Scan QR, or search by
  name), because `AOITS_ORDMILLING.CUST_CODE` is mandatory. A walk-in name cannot be typed in.
- **Print QR** saves the order, prints its label (with the real queue number; the preview at Review
  shows the next free number) and then asks whether to go to the order list or register the next order.
  For a delivery order the button reads Confirm Order and nothing is printed.
- **Scan QR** chooses the customer when the full customer ID is entered and lists the matching
  customers for a partial ID.
- **New customer from Customer Service**: after saving, a pop-up asks whether to go back to Customer
  Service with that customer chosen.
- **Order details** open as a pop-up on the list, as in the prototype; each order also has its own
  page (used for reprinting the label).
- **Ready for Delivery card**: the address and distance can be corrected ("Update delivery details").
  The prototype's arrival-time confirmation is not built (the DB structure has no field for it).
- **Sign-in**: the branch list does not change with the typed user ID (that would reveal which user
  IDs exist), and there is no demo-account list. A user fixed to one branch is signed in there.
- **Receive time** fixes two prototype defects: In-process orders come before the Queue, and the real
  date is shown instead of "(+1d)". An order longer than one working day continues the next day.
- **Cancellation requests** normally come from the LINE app. Until that exists, the order details
  have a "Record cancellation request" button.

## Differences from the DB structure

- **One extra collection**, `AOISYS_COUNTER`, keeps the running numbers. It is not in the workbook.
- **Names** (customer, user, role) are stored once, as typed; they are not translated.
- **Not built yet**: LINE notifications, adding milled output to inventory, and writing
  `AOITS_QR_PRINT` records (the label is drawn from the order). `REMARK` is not on the form.
- **Manager role**: the sample Manager also has the Delete right on Milling Order List, so a
  manager can set Cancelled after approving a request.

## Rice varieties, milling tests and market prices

- **Varieties**: jasmine (HM), white (WH) and glutinous (GL). Paddy, rice and broken rice are separate SKUs per
  variety (`PADDY_HM`, `RICE_HM`, `BROKEN_HM` ...; the white-rice SKUs keep the old codes `PADDY`, `RICE_W5`,
  `BROKEN`); bran and husk are shared. A milling order has a variety: it decides the yields, the rice SKU received
  at Finished and the broken rice SKU the customer takes home. Old orders and data are white rice.
- **Milling tests** (Administration > Milling Production): paddy in, minutes, outputs out. The yield ratios of each
  variety and the minutes per kg (Milling Maintenance) become the weighted average of the tests. Outputs not
  weighed keep the typed ratio. Starting data: the mill's three tests (33 kg/9 min/17 kg rice/2 kg broken,
  36 kg/10 min/20.5 kg rice/2 kg broken, 39 kg/12.75 min/22.5 kg rice/3 kg broken): rice 55.56%, broken 6.48%,
  0.294 min/kg.
- **Market prices** (Financial > Pricing > Market source and mapping): the server downloads the newest
  `Pricerice<date>.pdf` from the Thai Rice Millers Association price page once a day (from `AOI_MARKET_HOUR`,
  `AOI_MARKET_AUTO=1`) and on **Fetch now**; the PDF can also be uploaded. The rows are read with `pypdf`;
  the mapping says which row and number is each SKU's market price (THB/100 kg x 0.01, THB/ton x 0.001). The
  suggestions are recalculated (market + margin) and changed prices **wait for approval**, as before. A price
  that moves more than 30% is not applied (shown for a check).
- **NABC daily farm prices** (source "NABC daily price" on Market prices): per SKU an exact NABC product name
  (from agriapi.nabc.go.th/home/price), optional provinces and median/average/low/high of the newest day's markets.
  `AOI_NABC_PRICE_URL` (default `https://agriapi.nabc.go.th/api/daily-prices/product`) is called with
  `?product_name=...&page=n`; prices in บาท/ตัน become THB/kg (x 0.001). The daily check reads page 1 only and
  downloads further pages only when page 1 has a newer day than the one stored. Jasmine paddy uses
  `ข้าวเปลือกเจ้าหอมมะลิ 105` by default; the other SKUs stay on the association report until their NABC name is set.
- **Profit check** (Pricing): per variety, the value of 1 kg paddy once milled (yields x selling prices), the
  processing cost (electricity from the meters or rated kW x minutes per kg, plus the other cost per kg on
  Milling Maintenance), the break-even and the recommended buying price (the lower of the market suggestion and
  break-even minus the paddy's buying margin target), profit per kg/ton and the rice break-even selling price.
  A paddy price waiting for approval starts from the recommended price. With an AI key, **Ask AI to review**
  sends these figures to Ask the system.

- **Labour cost** (Milling Maintenance): labour per worker per day (600 THB), workers per day (2) and planned paddy
  per day (2,000 kg). The profit check counts labour per kg = labour per day / planned paddy per day and shows the
  real average of the days with orders in the last 30 days beside it. Planned 0 = use the real average.
- **Electricity in the profit check**: from the meter readings when there are any; otherwise the monthly bill on
  Milling Maintenance (9,000 THB) / (planned paddy per day x working days per month, 26) = 0.17 THB/kg.
- **Supply indicator** (Automation > AI): the monthly agricultural production index of the National Agricultural
  Big Data Center (`AOI_NABC_INDEX_URL`, default `agriapi.nabc.go.th/api/production-index-month/sector`), fetched
  once a day with the market prices and on Fetch now. It is an index for the whole sector, not a price: compared
  with the same month last year it shows whether supply is up (paddy prices may soften) or down; more than 10%
  gives an alert, and Ask the system receives it.

## TV display per factory

Each factory has its own full-screen TV page for the waiting area: `/tv/factory1?key=...` and `/tv/factory2?key=...`.
Administration > Milling Maintenance > TV display shows the link of the chosen factory and issues a new key (the
old link stops at once). The TV does not sign in; open the link in the TV's browser and press **Full screen**
(top right, shown while the mouse / remote pointer moves; or double-click, or the F key) - like the SCADA.

**Testing in GitHub Codespaces:** the link shown is the codespace's forwarded address (it is built from the address
in your browser). A TV is not signed in to GitHub, so make the port public first: Ports tab > right-click port
5000 > Port Visibility > Public. The codespace still sleeps when it is idle and its address can change, so this is
for testing; for TVs that run all day the system needs a permanent server.

- Drawn for 1920 x 1080 and scaled to the screen (720p, full HD or 4K); dark, large text for a 50" TV at 3-5 m.
- Three columns: finished, ready to collect (newest first, marked for 5 minutes) - milling now (progress from the
  milling time per kg) - next in queue (pickup time); long columns turn pages every 10 seconds.
- Prices of the day at the bottom; the data refreshes every 15 seconds without reloading; the clock follows the
  server's time zone. Customer names show the first name and the surname's initial only (public screen).

## QR label, scan to start, and the status timeline

Every milling order (take-away and delivery) prints a QR label at registration; it goes on the customer's paddy
and is the key between the order and the material. To set an order to **In process**, the operator scans that
label (a handheld scanner types it; the code can also be typed: `AOI-ML-YYYYMMDD-NNNN`) and weighs the paddy.
A label of another order is refused. The rice received at Finished is kept as the actual rice.

Every status change is written to `AOILOG_MILLSTATUS` (from -> to, time, user, reason, QR scan, weights, minutes
in the previous status) and shown as a timeline in the order details. **Administration > Milling > Milling Analysis** (tabs: analysis by period, milling today, buy/sell today; it replaces the Service Dashboard) shows, for a
period, waiting and milling times, holds, cancellations and the real yield against the expected one, per rice
variety and per customer, with CSV downloads (orders, and every status change). Orders made before this update
get their timeline once from `AOILOG_ORDMILLING` when `start.sh` runs.

## Scan QR with the iPad / phone camera (update 37)

Every scan field has a camera button next to it: New Order "Scan QR" (customer card), Customer Maintenance,
the Milling Order List search, the Buying/Selling Order List search, "Change customer" in the order details and
the paddy label at **In process**. Tap it, hold the QR inside the frame: the code is read in the page
(`static/js/qrdecode.js`, written for this project - no library or outside service, the picture never leaves the
iPad) and fills the field (read twice the same, so a half-seen code is not used). Then the field does what Enter
does: New Order picks the customer, the list searches run. A Bluetooth / USB scanner (keyboard mode) still works
in the same fields without the button.

The **Milling Order List** has a search (order ID, queue no., customer code or name). Scanning the QR label on the
paddy bag (`AOI-ML-...`) shows that order and opens its details at once; status changes keep the search.

The browser gives the camera only on a secure link: `https://...` (GitHub Codespaces is https) or `localhost`. On a
plain `http://192.168.x.x` address the button explains this; the server for the mill needs https (a certificate,
e.g. Caddy or a Cloudflare tunnel) for the camera. First use: Safari asks to use the camera - **Allow** (iPad
Settings > Safari > Camera).

## LINE messages to customers

When a take-away order is set to **Finished** the customer gets "your rice is ready"; for a delivery order the
message goes when the operator confirms the delivery time on Ready for Delivery. Each message is kept in
`AOITS_NOTIFY` and shown on the Milling Order List card (LINE Sent / LINE not sent / LINE Failed, with
"Send LINE again"). A LINE problem never stops the status change.

LINE Notify closed in March 2025, so the messages go through the **LINE Messaging API** of the mill's
LINE Official Account (push message):

1. Create a LINE Official Account for the mill and turn on its Messaging API (LINE Developers console).
2. Copy the channel access token into `.env` as `AOI_LINE_CHANNEL_TOKEN`, then restart (`bash start.sh`).
3. Put the channel secret in `.env` as `AOI_LINE_CHANNEL_SECRET` and the account's basic ID (for example
   `@783ycdvd`) as `AOI_LINE_OA_ID`, restart, and make port 5000 Public in Codespaces.
4. Administration > Milling Maintenance > **LINE messages to customers** shows the checklist and the
   **Webhook URL** (`https://<server>/line/webhook`). Paste it in LINE Developers > Messaging API > Webhook URL,
   tap **Verify**, turn on **Use webhook**, and in LINE Official Account Manager > Response settings turn the
   default auto-response off (otherwise both answer).

**How customers link their LINE** (LINE never shows a user ID, so the customer links themself):
- the queue label has a second QR "LINE": the customer scans it, adds the account and taps Send; the ready-made
  message `LINK <order>-<check>` links that order's customer (the 6-character check stops guessed order numbers);
- or, from the counter poster (Milling Maintenance > Print poster), the customer adds the account and sends the
  mobile number registered at the mill (only when exactly one customer has it and it is not linked to another LINE).
The system answers in the chat (reply messages are free). A "rice ready" message that could not be sent because
the customer was not linked is sent again right after linking. Every event is listed on the setup card
(`AOILOG_LINE`). The order card shows why a message was not sent.

Push messages count toward the Official Account's monthly quota (replies do not). For daily use the system needs
a permanent server: a sleeping codespace cannot receive LINE's calls.

**LINE Message Maintenance** (Administration > Customers): every text the customers receive (order messages and chat
replies) with its message ID, name and {parameters} (queue no, customer, time, date, rice kg, amount, factory,
address). A preview shows sample values; the order messages can be switched off; "Back to default" restores the text.
Once a customer is linked, their new queue tickets no longer show the LINE QR, and the customer record keeps the
LINE display name and how it was linked.

**Link another LINE account** (Administration > Customer Registration > the customer > LINE account): shows a QR
with `LINK <customer code>-<check>`. The customer scans it with the new LINE and taps Send; the new account replaces
the old one (`STAFF_QR`). "Remove LINE link" clears it, so the next queue ticket shows the LINE QR again.

## Queue QR to the customer's LINE (update 47)

When a milling order is registered (Print QR) and the customer is linked to the mill's LINE OA, the customer also
gets the queue number, payment and receive time (message **ML_LABEL**, editable on LINE Message Maintenance) **and the
QR picture** of the label, to show when collecting. The order details have **Send QR to LINE** to send it again.
LINE downloads the picture from the app (`/line/qr/<order>.png?t=<secret token>`), so the app needs a public https
address: `AOI_PUBLIC_URL` in `.env`, or else the address in the staff's browser (in Codespaces: port 5000 **Public**,
as for the TV). Without one, the text is sent alone. The picture is made by the server (`app/models/qr_png.py`, the
same QR as the printed label; no extra package).

## Server health on AI (update 48)

Automation > AI starts with **Server health**: disk, memory (RAM), CPU, the database answer time, the app's errors and
warnings of the last hour (the log list below it), and machine devices that stopped reporting. The server checks itself
every 5 minutes (and **Check now**); limits: disk / memory 85 % warning, 95 % critical; CPU 85 / 97 %; database
500 / 3000 ms; errors 1 / 20 per hour; warnings 20 / 200. When something is not ok, the **home menu shows a red "!"**
on AI (and its group) and a banner with the problem - for everyone who can open AI. With an AI key, **Ask AI what to do**
explains the risk and the next step (the health figures are part of what the AI sees). The app's own warnings and errors
are kept in `AOITS_SYSLOG` (14 days), the checks in `AOITS_HEALTH` (7 days).

**Customer card to LINE:** Print QR card also sends the card (text LN_CARD + the QR picture of the customer code) to the
customer's LINE when "Also send to the customer's LINE" is ticked (shown for customers linked to LINE); "Send to LINE
only" sends without printing. The same public https address is needed as for the queue QR (update 47).

## Weekly trading cycle (update 225)

- **Financial > Trading Cycle** (menu FN_CYCLE): one row per week (buy paddy → mill own stock → sell) against the targets (default 5 t paddy a week, 3,000 THB profit per tonne), with a chart, green / amber / red status, working capital now (own stock at cost + cash in the cycle), cycle time estimate and the profit of the year.
- Everything comes from existing data: buying orders of paddy (day received), own-stock paddy leaving stock for milling (Inventory), closed selling orders (not the take-home bran / broken rice of milling customers), the milling cost per kg of the profit check, transport expenses (Account category Transport). Paddy cost = average buying price of the variety; rice / broken / bran / husk share the cost by selling value.
- Own capital put in (April lot, pre-rain buffer, harvest buy) is entered on the page: capital, not income.
- Last week's summary goes by LINE on the first day of the week at 08:00 to users who linked LINE and may see the page (switch in the settings; also a "send now" button).
- DB 2.00: AOIMS_CYCLE, AOITS_CYCLECAP, AOITS_CYCLESENT.

## Voice fix: invisible word breaks (update 224)

- The phone's speech-to-text puts invisible breaks (zero-width space) between Thai words. They made "10 กระสอบใหญ่" read as normal sacks, "ปลายข้าว 5 กิโล" read as 5 kg of paddy, and "แม่อ๋อย" not find the customer. They are now treated as spaces (voice, photo and customer search).

## Paddy kg and bags on the queue label (update 223)

- The milling queue label (screen preview, 80 mm print, LINE card) shows **Paddy: 470.00 kg · 16 bags** and the sizes (เล็ก 4 · ปกติ 10 · ใหญ่ 2). The bags are kept with the milling order (REGIST_SACKS, update 221).

## Sacks by voice / photo (update 222)

- Saying (or writing) the sacks fills the sack boxes: "5 กระสอบ" = 5 normal sacks, "กระสอบใหญ่ 2 กระสอบเล็ก 3", "3 กระสอบเล็ก 4 กระสอบ", "ใหญ่ 2 กระสอบ". A count without a size is the normal sack (the size named ปกติ on Milling Maintenance). The paddy kg is worked out from the sacks; a kg that is also said wins.

## Count paddy sacks on Milling Registration (update 221)

- Milling Registration has **🛍️ นับกระสอบ**: type how many sacks of each size; AOI fills the paddy kg (e.g. 4 × 25 + 10 × 30 + 2 × 35 = 470 kg). The kg can still be typed. The counts are kept with the order and shown in its details.
- Sack names and weights (up to 5 sizes, default กระสอบเล็ก 25 / กระสอบปกติ 30 / กระสอบใหญ่ 35 kg) are set per branch on **Milling Maintenance**. DB 1.99: SYSP_SACKS, REGIST_SACKS.

## Scan picture in the LINE rice quality card (update 220)

- The rice quality result sent by LINE now carries the grader's scan picture under the results (tap it to open it full size), like the printed slip. LINE fetches the picture from AOI's public address through a secret link.

## Inventory list by location (update 219)

- รายการคลังสินค้า now shows one row per storage location (📍 location · what lies there · total · number of lots). Tap a row to open its lots (product, lot, quantity, status, kept for, date in, also stored at). **📦 ตามสินค้า** switches back to the list by product. Search works in both.

## Stop order: manual and shortest (update 218)

- In the route check of a new trip each stop has **▲ ▼** (move) and **✕** (remove); the map, distances and times are worked out again at once and the trip is created in that order.
- **✨ แนะนำลำดับที่ระยะทางสั้นที่สุด**: Google's shortest order (counted as a round trip back to the mill), with how many km / minutes it saves and **↩ ใช้ลำดับเดิม** to go back. Needs `AOI_GOOGLE_ROUTES_KEY` and the truck's mill point.

## Check the route before creating a trip (update 217)

- New trip page: **🔍 ตรวจเส้นทางก่อนสร้างเที่ยว** shows the map (mill → stops → red pin at the last stop), each stop's distance, drive time and time after leaving (with unloading), the whole-trip total, and stops Google could not find (orange). Pressing **สร้างเที่ยว** the first time shows this check; the second press creates the trip. Changing the stops asks for a new check. Nothing is saved by the check.
- A stop typed without its province is looked for in `AOI_TMS_AREA` (default ขอนแก่น), so "บ้านม่วงโป้" is not found in another province.

## Next-stop times refresh (update 216)

- The next-stops card is worked out again every 5 minutes even when the truck stands still, and after 1 minute when the last try had no road (e.g. made before the Routes key was added).

## Google's reason on the trip page (update 215)

- When Google refuses the route (key, API not enabled, address not found, no internet), the trip page shows Google's reason; AOI then waits 2 minutes before asking again. The map no longer zooms in too far when the points are close together.

## Trip route like Google Maps directions (update 214)

- The trip map shows the whole trip: the **start** (the truck's mill point from its GPS settings, else where the trip started) → every stop with its number and name → the **last stop** as a red pin, joined by the planned road (blue). Above the map: total drive time and distance of the whole trip. The road the truck really drove is the dark line, the truck is the arrow.
- Google is asked once per trip (again only if the stops or the start change). Needs `AOI_GOOGLE_ROUTES_KEY` (update 213). DB 1.98: AOITS_TRIP.PLAN.

## Direction, distance and arrival time (update 213)

- The truck on the maps is an **arrow** pointing the way it drives (GPS box course, or the last phone positions).
- Trip page: card **จุดส่งถัดไป** with each stop not yet delivered: road distance, drive time with traffic and the arrival time; the planned road is a dashed green line and the stops are numbered green pins. Live map and driver page show the next stop's distance and arrival.
- LINE to the customer: "on the way" carries the expected arrival when AOI knows the truck's position; one "almost there" message about 10 minutes before.
- Needs a second Google key for the server: enable **Routes API**, create a key restricted to Routes API, put `AOI_GOOGLE_ROUTES_KEY=` in `.env`. AOI asks about every 5 minutes per running trip (free up to 10,000 a month). `AOI_TMS_STOP_MIN` (default 10) is counted at each stop.
- Without the key: stops whose address has a point (`16.44,102.83` or a Google Maps link) get a straight-line estimate.
- DB 1.97: AOITS_TRIP.ETA, STOPS[].GEO_LAT / GEO_LNG / LINE_NEAR; AOIMS_VEHICLE.GPS_COURSE.

## Truck tags on the maps (update 212)

- Each truck on the live map, trip map and truck page shows a white tag with 🚚 and its plate above a small dot (red = engine on, grey = off on the live map), so several trucks can be told apart. Works on Google Maps and OpenStreetMap.

## Trip map uses the truck's GPS box (update 211)

- A trip on a truck with a GPS box (or the Traccar phone test) is now drawn from the box's positions between the trip start and end; the red dot is the box's latest position and the distance is counted from the box. Trucks without a box still use the driver's phone.

## Live truck map fix (update 210)

- The live truck map broke (JSON error) as soon as a truck had a position, on both OpenStreetMap and Google Maps. The truck data in the page is now written safely.

## Voice box "ล้าง" clears the whole form (update 209)

- On Milling Registration and Customer Registration, **ล้าง** in the voice box now asks first, then empties the spoken text **and** the form below (back to its starting values, customer cleared, voice marks removed).

## Google Maps on the TMS maps (update 208)

`AOI_GOOGLE_MAPS_KEY=<Maps JavaScript API key>` in `.env` (restart): the trip, live and truck maps use Google Maps
(roadmap / satellite, Thai labels); without the key they stay on Leaflet + OpenStreetMap. tms_map.js draws through a
small adapter (leaflet() / google_()); Google calls AOIMapsReady; gm_authFailure shows "map not available".
Map pages then send Google's recommended CSP (maps.googleapis.com, *.gstatic.com, 'unsafe-inline' styles,
'unsafe-eval', blob: workers) - only on those pages. Restrict the key to HTTP referrers
https://aoilabs-nuc15crli5.tail3a1c03.ts.net/* and https://192.168.0.139/* and to the Maps JavaScript API.

## Delete a worker (update 207)

Worker page > **ลบพนักงาน** (HR_EMP delete right: Administrator; give it to other roles in Role Authorization): a
worker with no records is deleted with the photos; with attendance / advances / leave only after ticking "delete them
too" (advance entries leave Account); never with a confirmed payslip (wage records must be kept - set to resigned).

## Dashboard colour: navy (update 204), calendar first (205), cleaner overview (206)

Update 206: the overview is a navy band with three numbers, then white cards: today (5 small counters in one row), why away (small donut + list with days and %, zero types faded), most leave. Two columns on a wide screen.

Update 205: the calendar grid (month switch, legend) is at the top of the page, the navy overview below it.

Tim: the HR calendar hero was too dark - now a lighter navy blue (#3d74d6 -> #12346d), lighter glass tiles, and
the calendar header rows in the same navy.

## Attendance & leave calendar dashboard (update 203, DB 1.96)

HR > การลา > **📅 ปฏิทินการมาทำงานและการลา** (`/hr/leave/calendar?month=YYYY-MM&span=1|3`): a dark "infographic"
hero (workers, attendance rate, leave days, today: at work / on leave / absent / not recorded / waiting approvals, a
donut and tiles of leave by type, most leave), then a colour grid of every worker x day (like the office attendance
sheet): present, half, holiday work, sick, business, annual, unpaid, absent; yellow stripes = leave waiting; half-day
leave split cell; purple dot = OT; weekends shaded; today in red and scrolled into view; leave / absent totals.

## Grader results refused / scanner resolution (update 202, grader 1.4)

- AOI refused whole results with grErrGrains when one grain record was out of range (e.g. a straw piece): odd grain
  records are now skipped, the result is kept. Refused files wait in grader_queue/rejected/ - move them back to
  grader_queue/ and the grader sends them again.
- Canon LiDE 300 has no 200 dpi (75/150/300/600...): scanimage rounds it ("from 200 to 150") - the grader now reads
  that message and measures with the resolution really used. Use "dpi": 300 on the LiDE 300 (accurate) with
  "area_mm" for speed.

## Faster grader scan (update 201, grader 1.4)

Scan time on the Canon PIXMA (full A4, 300 dpi, PNG) was over a minute. Grader 1.4: PNM output (no compression),
`"area_mm": [150, 200]` in grader.json scans only that part of the glass from the corner (put the black sheet and
the grains there), default 200 dpi (a 7 mm grain is still 55 px). The service log shows the time of the scan and of
the grading. Existing grader.json keeps its own "dpi": set it to 200 by hand.

## Paddy colour grading (update 200, DB 1.96, grader 1.3)

- Grader (scripts/aoi_grader.py 1.3): a paddy scan also gives **green / immature %**, **red %**, **dark / damaged %**
  by the colour of every grain pixel (touching grains included, so clumps of one colour do not bias it; % by area
  follows weight) and **foreign matter %** (pieces thinner than 0.55 x a grain: straw, awns). Separate grains are
  counted per class and outlined: cyan green, magenta red, blue dark, grey foreign, green normal. Limits in
  grader.json (paddy_green_h/s, paddy_red_h/s, paddy_dark_v, paddy_foreign_w) are starting values: compare with
  hand counts and adjust. Raise VERSION when they change (exam).
- AOI keeps GREEN_PCT / RED_PCT / DARK_PCT / FOREIGN_PCT (AOITS_GRADE), shows them on the order card and the slip.
- The order card no longer prints "~%" when a grade has no shape check (missing fields read with .get).

## Leave management (update 199, DB 1.95)

HR > **การลา** (HR_LEAVE; seed: MANAGER vcead, ACCOUNT v): pick a worker (photo card), enter a leave (type, full /
morning / afternoon, dates, reason, photo e.g. medical certificate; "approve now" for approvers), yearly bars per type
(used green, waiting yellow, remaining), history, and a waiting list to approve / reject (with reason) / cancel.
- Types and paid days a year (Thai labour law defaults, Payroll > settings SYSP_LEAVE_S/K/L): sick 30, business 3,
  annual 6 once the worker has worked a year, unpaid. Over the quota: unpaid.
- Approve fills Daily Attendance (S / K / L / U, or H + LEAVE_TYPE for a half day) with LEAVE_ID; cancel removes it;
  a confirmed period cannot change. Used days count from attendance, so ticks made by hand count too.
- Pay: business leave (K) is now paid within its 3 days (was unpaid); attendance has the new statuses L and U.
- The worker gets the answer by LINE (approved / not approved + reason) when linked.

## Truck page 500 fix (update 198, DB 1.94)

A truck with no GPS data yet (new truck, or an IMEI that has not sent a position) gave a 500 on its 🛰️ page: the
template tested missing fields with `is not none` (an undefined field is not None) and then formatted them.
The page now reads them with `v.get(...)`.

## GPS boxes in the trucks via Traccar (update 197, DB 1.94)

- **Server**: `AOI_TRACCAR=1` in `.env`, then `bash start.sh install-service` -> Traccar in Docker (container
  `aoi-traccar`, host network, H2 database in `traccar/`), protocols Teltonika (5027) and OsmAnd (5055, the free
  Traccar Client phone app - for testing without a box). Web page `http://<NUC>:8082`. Traccar forwards JSON positions
  and events to `POST /api/v1/gps/position|event` with `X-AOI-GPS-Key: $AOI_GPS_KEY` (made by start.sh).
- **Router**: forward TCP 5027 to the NUC (192.168.0.139); the box is configured (Teltonika Configurator / SMS) with
  the mill's public IP or a dynamic DNS name and port 5027.
- **AOI**: TMS > truck 🛰️ page: IMEI (GPS_ID), working hours, speed limit, mill point + radius (or "use the truck's
  position now"), the day's route, alerts. AOITS_VEHPOS (all positions, 180 days), AOITS_VEHALERT. Alerts by LINE to
  users who scanned "receive alerts by LINE" (LINK USR-<user>-<check>; AOIMS_USER.LINE_USER_ID): engine on outside
  working hours, left the mill area with no running trip, speeding, power cut / low battery, tampering / jamming,
  SOS, box offline (not repeated within 30 minutes per kind). A running trip of a truck with a box is fed by the box;
  the driver's page then does not track the phone. Live map shows every truck with a box (grey = engine off).

## Map tiles: Referer for OpenStreetMap (update 196, DB 1.93)

OpenStreetMap answered every tile with 403 "Access blocked": AOI sends `Referrer-Policy: same-origin`, so the
browser sent no Referer, which the OSM tile policy requires. The map pages now send `strict-origin-when-cross-origin`
(the site address only) and Leaflet's tile layer asks for the same.

## Two-step sign-in QR fix (update 195, DB 1.93)

The authenticator address was longer than the page's QR can hold (106 bytes), so the page showed the text with the key
instead of a QR. The address is now short (`otpauth://totp/AOI:<user>?secret=...&issuer=AOI`, 6 digits / 30 s are
the defaults), the key text is not printed under the QR, and **สร้างรหัสใหม่** makes a new key.

## Security update (update 194, DB 1.93)

- **Two-step sign-in (TOTP)**: 🔒 in the session bar -> `/account/2fa`: scan the QR with Google / Microsoft
  Authenticator, type a code. Then every sign-in asks the 6-digit code (`/login/code`, 5 tries, 5 minutes, a code works
  once). Turn off with password + code. Administrators can reset it on the user page (phone lost).
  `AOI_REQUIRE_2FA_ADMIN=1` makes it compulsory for administrators. AOIMS_USER TOTP_ON / TOTP_SECRET / TOTP_LAST / TOTP_DATE.
- **Lock ends by itself**: 5 wrong passwords lock the account for `AOI_LOCK_MINUTES` (15) - LOCK_UNTIL; a lock set
  by an administrator stays until unlocked.
- **Wrong sign-ins per address**: 10 in 15 minutes (`AOI_IP_MAX_FAILS`, `AOI_IP_BLOCK_MINUTES`) block that address
  for 15 minutes (X-Forwarded-For behind Caddy / Tailscale).
- **Sample password warning**: an administrator signing in sees which active users still have `AOI_SEED_PASSWORD`.
  Seed creates the sample users only on an empty system (deleted ones stay deleted; `AOI_SEED_SAMPLE_USERS=1` forces).
- **HSTS** when `AOI_COOKIE_SECURE=1`.
- **Backups page** (administrators): User Maintenance > 💾 Backups - back up now, download the nightly files.

## TMS - delivery trips with truck tracking (update 193, DB 1.92)

Service > **จัดส่ง / TMS** (menu SV_TMS; seed gives MANAGER vced, OPERATOR vce):
- **Trucks** (AOIMS_VEHICLE): plate, name, type (pickup / 6W / 10W / other), in use.
- **New trip** (AOITS_TRIP): truck, driver (employee or a typed name), the milling orders waiting for delivery
  (status ready for delivery, delivery type, not on another open trip) and typed addresses.
- **Driver link** `/drv/<trip>?k=<secret>` (QR on the trip page, or sent to the driver's LINE when the driver is a
  linked employee). No sign-in, no CSRF (blueprint tms_drv). Start trip -> customers get "on the way" by LINE; the page
  sends the phone's GPS every 30 s while it is open (Wake Lock keeps the screen on where supported) into
  AOITS_TRIPPOS, distance from the positions (jumps over 150 km/h ignored); per stop: Google Maps navigation link
  (free), call, delivered with optional photo + note -> customer gets "delivered" by LINE; all stops done -> trip done.
- **Maps**: trip route + truck, live map of running trucks (refresh 30 s). Leaflet 1.9.4 from unpkg (SRI) and
  OpenStreetMap tiles - allowed by a CSP on the map pages only; needs internet in the viewer's browser.
- Limits: iPhone stops sending when the page is closed / screen locked; a GPS box can later write AOITS_TRIPPOS.
  Milling orders are not closed by the trip - close them as before (Account posting).

## Payroll connected to Account (update 192, DB 1.91)

Cash basis, REF_ORD_TYPE `HR`, auto entries (cannot be deleted by hand), ACC_CAT LABOUR:
- cash advance recorded -> expense "เบิกล่วงหน้า <name>" on the advance date (REF `AV00001`); deleted advance -> removed
- period confirmed -> expense "ค่าแรงงวด ..." = total net pay (REF `PAY-<period>`) and "ประกันสังคม งวด ..." = worker 5%
  + employer 5% (REF `SSO-<period>`), dated the period's last day; ยกเลิกยืนยัน removes both
- Account links HR entries to the Payroll page. Every add/remove is in AOILOG_ACCOUNT.

## Payslip LINE card rows on one line (update 191, DB 1.90)

The payslip card sent by LINE put each amount on the line under its label (receipt item layout). Payslip rows now show
the label and the amount on the same line; the draft note is a small line of its own (no "-").

## Draft payslip: review, print, LINE (update 190, DB 1.90)

Before a period is confirmed each worker card on Payroll has **ดูสลิป** (review page `/hr/payslip/draft/<id>?period=`),
**พิมพ์สลิป (ร่าง)** and **LINE (ร่าง)**. The LINE card and text say "(ร่าง)" with the not-confirmed note. Nothing is
saved; after confirming, the normal payslip buttons take over.

## Employee photo (required) + colour employee card (updates 188-189, DB 1.90)

- **รูปถ่ายพนักงาน** at the top of the worker form is required: a new worker cannot be saved without it, and an
  existing worker without one must get it on the next save. One photo per worker (AOIMS_EMPDOC DOC_TYPE FA,
  AOIMS_EMPLOYEE.FACE_DOC_ID), replaced by choosing a new one; shown on the list and the form.
- **Colour employee card** (ID-card size 85.6 x 54 mm, 1012 x 638 px): photo, name, nickname, job, ID, QR, start
  date. Worker page > **บัตรพนักงานสี** opens `/hr/employees/<id>/card` - print on a colour printer or Save as PDF,
  or save the picture. The LINE card (update 185) is now this colour picture. The 80 mm receipt printer still
  prints black and white (with the photo dithered).

## ID document photo: camera or photo library (update 187, DB 1.89)

The employee document photo field no longer forces the camera (`capture` removed): on iPhone it offers
Photo Library / Take Photo / Choose File, so a photo already taken can be used.

## Draft payslip print (update 186, DB 1.89)

Before a period is confirmed, each worker card on Payroll has **พิมพ์สลิป (ร่าง)**: the 80 mm slip marked "ร่าง" with
"not confirmed yet - amounts may change", worked out from today's attendance. Nothing is saved or locked.

## Employee card by LINE (update 185, DB 1.89)

Worker page > **ส่งบัตรพนักงานทาง LINE** (shown once the worker's LINE is linked) sends the card picture (same as the
80 mm print). LINE fetches the picture from `https://<public>/line/empcard/<id>.png?t=<token>`, so the server needs a
public https address: set `AOI_PUBLIC_URL=https://<your>.ngrok-free.app` in `.env`. The LINE webhook must use the same
address (`https://<your>.ngrok-free.app/line/webhook`), "Use webhook" on and auto-response off - otherwise LINK
messages get only the OA's automatic answer and the worker is never linked.

## Employee card + pay period confirmed only after it ends (update 184, DB 1.89)

**Employee card:** HR > Employees > open a worker > **พิมพ์บัตรพนักงาน** prints an 80 mm card on the receipt printer
(name, nickname, job, ID, QR `AOI-EMP-<id>`, start date, mobile). Laminate it.

Tim found 22/12 locked on Daily Attendance: the 16-31 Dec period had been confirmed (a test) before its days were
worked, and a confirmed period locks its attendance. Now **ยืนยันจ่ายงวดนี้** works only from the period's last day
(the payroll page says from when), and the lock note on Daily Attendance links to the period to undo it.

## Payslip by e-mail (update 183, DB 1.89)

- Employees have an optional **อีเมล (E-mail)** field.
- Payslips go by e-mail too: **📧 อีเมล** on the payroll card and the payslip page; **ส่งสลิปให้ทุกคน** sends by LINE
  and / or e-mail to every worker who has them. The e-mail has the slip as a table and the 80 mm slip picture attached.
- Mail settings in `.env`: `AOI_SMTP_HOST` / `AOI_SMTP_PORT` / `AOI_SMTP_USER` / `AOI_SMTP_PASSWORD` (Gmail: smtp.gmail.com,
  587, the account and an App password). `app/models/mailer.py`. AOITS_PAYROLL EMAIL_SENT / EMAIL_ERROR.

## Employee ID documents (update 182, DB 1.88)

Employees now keep the **photo of the Thai ID card / passport / work permit** (AOIMS_EMPDOC, JPEG 1600 px, up to 6 per
worker, shown only to users with the Employees menu) and the fields **name in English, document type / number / expiry,
nationality, birthday, current address**. Choosing the photo on the employee form reads it online at once (Gemini /
ChatGPT / Claude - never the NUC): name, number, birthday (Buddhist year converted), expiry and address are filled in
green; check them (an ID card gives the registered address - change it to the current one) and Save. If it cannot be
read, the reason is shown and the fields are typed by hand. `POST /hr/doc/read`, `/hr/doc/<id>.jpg`, `hr_doc.js`.
- **Payslip by LINE** (as well as the 80 mm print): the worker scans the LINE QR on the employee page (LINK E0001-…,
  same as customers) once; then Payroll / Payslip has **💬 LINE** per worker and **send to everyone** for a confirmed
  period - the slip goes as a card like the receipt (wage, OT, social security, advance, net).

## Online readers only, with the reason (update 181, DB 1.87)

Tim: no voice / photo reading by the NUC; when Gemini cannot be used, type it in by hand - and say why.
- The NUC's own readers (Whisper, Typhoon OCR) are off unless `AOI_OFFLINE_READERS=1` in `.env`: not loaded, not
  installed by install-service, no browser speech fallback. Voice and photos go to Gemini (or ChatGPT / Claude when
  their keys are set).
- When the online reader fails, the box says "ใช้ Gemini ไม่ได้: <reason> — กรุณาพิมพ์ข้อมูลเองในช่องด้านล่าง" with the
  reason: no key in .env, wrong key, free quota used up, model not served, no internet / too slow, Google problem,
  nothing heard / unclear photo.

## Gemini model name (update 180, DB 1.87)

On the NUC every Gemini call failed: `gemini-flash-latest` and `gemini-2.5-flash` answered 404 ("no longer available to
new users ... use models/gemini-3.5-flash-lite"), so AOI fell back to the NUC's reader. Now a 404 tries the model
Google names in its answer, then gemini-3.5-flash-lite / 3.6-flash / 3.8-flash / 2.5-flash, and keeps the one that
works. `AOI_GEMINI_MODEL` in `.env` still picks one directly.

## Google Gemini - free tier to try (update 179, DB 1.87)

OpenAI needs credit before the first call. Gemini has a free tier: a key from **aistudio.google.com** (Get API key) in
`.env` as `AOI_GEMINI_API_KEY` lets voice and photos be read by Gemini (`AOI_GEMINI_MODEL`, default
`gemini-flash-latest`, falls back to `gemini-2.5-flash`). Order: ChatGPT -> Gemini -> Claude (photos) -> the NUC.
The free tier is rate limited ("ใช้ Gemini ฟรีครบโควตาแล้ว") and Google may use what is sent on it to improve its products
(the recordings / photos hold customer names and phones) - move to a paid key for daily use. `app/models/gemini_api.py`.

## Voice / photo fixes (update 178, DB 1.87)

- The NUC's install log showed "Thaweewat/whisper-th-medium-ct2 could not be loaded ([Errno 9] Bad file descriptor);
  using medium": the models were loaded by every script that starts the app (the seed step of install-service), and the
  download was cut off when the script ended. Now only the server (run.py) loads them, in the background.
- The voice box says which reader was used: "อ่านโดย ChatGPT", "อ่านโดย Claude" or "อ่านโดยเครื่อง NUC (ออฟไลน์)".

## ChatGPT online for voice and photos (update 177, DB 1.87)

The readers on the NUC are not good enough for Thai handwriting and names. With `AOI_OPENAI_API_KEY` in `.env`:
- **Voice** goes to OpenAI speech to text (`AOI_OPENAI_STT_MODEL`, default `gpt-4o-transcribe`, Thai, with the mill's
  words as a hint); **photos** go to OpenAI vision (`AOI_OPENAI_VISION_MODEL`, default `gpt-4o`).
- Order: ChatGPT -> Claude (when `AOI_AI_API_KEY` is set, photos only) -> the NUC (Whisper / Typhoon OCR) when the
  internet is down. `AOI_VOICE_ENGINE=local` / `AOI_PHOTO_ENGINE=local|openai|ai` force one.
- Wrong key / no credit / no internet each give a clear message; the recording or photo is not kept on the server.
- `app/models/openai_api.py`; `/voice/stt` returns `by` (openai / local).

## HR: employees, attendance, payroll (update 176, DB 1.87)

New home group **บุคคล / ค่าแรง (HR)** with three screens (rights: Manager all, Accountant views + payroll, Operator none):
- **พนักงาน (Employees, HR_EMP)** - workers with start date, probation (90 days), day rate in probation (400) and after
  (550-650 by performance; used automatically after the probation end), social security yes / no, bank account, left.
- **ลงเวลาทำงานรายวัน (Daily Attendance, HR_ATTEND)** - the supervisor ticks each worker for a day: มา / ครึ่งวัน /
  วันหยุด (worked on a holiday, 2x) / ป่วย (paid, up to 30 days a year) / กิจ (unpaid) / ขาด, plus OT hours (1.5x) and
  holiday OT hours (3x). "ทุกคนมาทำงาน" ticks everyone not marked yet. Days of a confirmed pay period are locked.
- **เงินเดือน / ค่าแรง (Payroll, HR_PAY)** - pay every two weeks (1st-15th, 16th-end): wage + OT - social security (5% of
  the wage, at most 875 THB a month in 2026, settable) - cash advances. Confirm saves the payslips; payslips print on
  the receipt printer (doc "payslip"). Cash advances are recorded here and deducted at the next confirmed pay.
- Model `app/models/hr.py`, controller `app/controllers/hr.py`, templates `hr/`, `static/js/hr.js`.

## Photo: best reader first, NUC as fallback (update 175, DB 1.86)

Tim's handwritten note ("ชื่อ นายแหมาน คำจันทร์ / โทร 085 988 6991 / ที่อยู่ สาวะถี หมู่ 8 / ระยะทาง 3 กม.") was read by the
NUC's small model as "นาย หมาน คำจันทร์ โทร 085 936 691 ที่อยู่ สำโรง กิ่ง หมู่ 2 ซอย ทาง 3 กม." - messy Thai handwriting is
beyond a 3B model on a CPU.
- Photos now go to the AI service first (reads handwriting well, about 5-10 s) whenever the AI key is set and the
  internet is up; without internet the NUC's reader takes over automatically. `AOI_PHOTO_ENGINE=local` = never use
  the internet; `=ai` = AI only.
- Fields read by the NUC's reader, and any phone number without 10 digits, turn **orange** ("check"), not green.
- "ซอย ทาง 3 กม." is read as distance 3; place correction is word by word and only for close words (first 3 letters
  the same) so a real place like สำโรง is no longer changed into สำราญ.

## Faster offline photo reading (update 174, DB 1.86)

On the NUC a photo stayed at "กำลังอ่านรูป… 97%" for too long. The picture size decides the work for the model on a CPU:
- the phone now sends 960 px (not 1600) when the NUC reads the photo, and the server shrinks it again if needed
  (`AOI_OCR_MAX_SIDE`, default 960) - about a third of the picture tokens;
- the model stays loaded (keep_alive 60 min) and is loaded when AOI starts, so the first photo does not wait for loading;
- shorter answers (num_predict 400, num_ctx 4096); the time each photo took is written to the log
  ("Local photo reading took N s");
- after 170 s the page stops waiting and suggests voice; ปิด stops a photo that is still being read.

## Photos read offline on the NUC (update 173, DB 1.86)

Tim needs the photo option without internet. Photos are now read on the NUC by **Typhoon OCR** (SCB 10X, open model for
Thai / English documents incl. handwritten notes, Apache-2.0) running in **Ollama** (`app/models/ocr_local.py`). The
text then goes through the same rules as voice (the form words, numbers, sums, customer matching).

- `bash start.sh install-service` installs Ollama and downloads `scb10x/typhoon-ocr1.5-3b` once (about 2-3 GB). After that
  no internet is needed. A photo takes roughly 20-60 s on the NUC's CPU (the progress bar shows it).
- Engine: local when Ollama has the model, else the AI service (AI key + internet). `AOI_PHOTO_ENGINE=ai` prefers the AI
  service (reads messy handwriting better); `AOI_PHOTO_LOCAL=0` turns the local reader off; `AOI_OCR_MODEL` picks the model.
- Neat writing with the form words ("ชื่อลูกค้า … ข้าวเปลือก 80 กก. รับรำกลับ 5") reads best; messy handwriting may need
  correcting in the text box.

## Photo of a note instead of voice (update 172, DB 1.86)

Next to **🎤 พูดเพื่อกรอกข้อมูล** on Customer Registration and Milling Registration there is **📷 ถ่ายรูปใบจด**: take a photo
of a handwritten note (or pick one), the AI service reads it (Claude vision, the key `AOI_AI_API_KEY` in `.env`) and the
fields are filled and turned green, the same way as voice; the note's text shows in the box and can be corrected.

- The button shows only when `AOI_AI_API_KEY` is set. The phone shrinks the photo to 1600 px JPEG before sending.
- The photo goes to the AI service (Anthropic) and is not kept on the server. Up to 60 photos per user per hour.
- `POST /voice/photo` (multipart `photo`, `kind`) -> `voice.parse_photo`: the AI returns the note's text and the fields;
  the rules fill gaps; the customer is matched by phone / name like voice.

## Voice: the form's own words (update 171, DB 1.86)

Tim read the labels out ("ข้าวเปลือกแปดสิบกิโลกรัม ระดับความสำคัญสูง รับรำกลับ 5 กิโลกรัม รับปลายข้าวกลับ 2 กิโลกรัม") and the
bran, broken rice and priority stayed empty. Now the words of the Milling Registration form work, in any order:
รับรำกลับ / รับปลายข้าวกลับ (with กลับ), ระดับความสำคัญ ด่วนมาก / สูง / ปานกลาง / ต่ำ, วิธีรับสินค้า รับสินค้าเอง / จัดส่ง,
พันธุ์ข้าว; the customer name stops at these words.

## Voice and phone fixes (update 170, DB 1.86)

- Tapping a field on iPhone no longer zooms the page: on phones / tablets every field uses 16 px text (Safari zooms
  into anything smaller).
- A place heard right is never changed: the correction list now uses only words found in at least two customers'
  addresses (a one-off typo "สางะถี" had turned a correct "บ้านสาวะถี" into "บ้าสางะถี"), and a place found exactly in
  the text is protected.
- "ศูนย์โมง 8" (Whisper's mishearing of หมู่ 8) becomes "หมู่ 8"; hesitation sounds (อ่า, เอ่อ, อืม) are dropped.

## Customer screens apart (update 169, DB 1.86)

Tim: no scrolling past the customer list to register someone, and no LINE ID fields.
- Customer Registration: the list screen has **➕ ลงทะเบียนลูกค้าใหม่** on top (and no empty form under the list);
  the new-customer screen shows only the form (voice box, name, phone on its own row, address, distance, birthday).
- LINE ID and LINE user ID inputs removed (LINE is linked by the customer's QR scan; the LINE card on the customer
  still shows the link). Saved LINE_ID values stay in the data (`Customer._validate` only sets it when sent).
- Milling Registration: the same **➕ ลงทะเบียนลูกค้าใหม่** button on top of the customer card; LINE ID field removed.

## Voice: reading what was said (update 168, DB 1.86)

Tim's test: Whisper heard most of it ("เบอร์โทรศัพท์ … ชื่อลูกค้าเลื่อนคำมอง ที่อยู่สาวะหิวเมืองที่แปด ระยะทางสองจุดลง"), but only
3 fields were filled: AOI expected the name first. Now:
- **ชื่อลูกค้า / ชื่อ** anywhere marks the name; the address stops where the name, phone, LINE or distance starts.
- Misheard place names are corrected against the places in customers' addresses plus a list around the mill
  (สาวะหิว -> สาวะถี, บ้านเปิด -> บ้านเป็ด); "เมืองที่ 8" becomes "หมู่ที่ 8".
- Milling Registration also finds a customer whose name was heard slightly wrong (อรุณ พงพัย -> อรุณ พงษ์ไพร).

## Thai-trained speech model (update 167, DB 1.86)

OpenAI's Whisper medium got Thai wrong most of the time. The default is now **Thonburian Whisper** (Biodatlab, Mahidol
University), Whisper medium trained further on Thai speech, in the CTranslate2 format faster-whisper reads
(`Thaweewat/whisper-th-medium-ct2`; Thai WER about 7 % on Common Voice 13 per its model card).

- `bash start.sh install-service` changes `AOI_STT_MODEL=medium` in `.env` to `thai-medium` and downloads it once (about 1.5 GB).
- `AOI_STT_MODEL=thai-large` uses the large-v3 Thai model (`Avocaduu14/whisper-th-large-v3-ct2`): a little more accurate,
  about 3x slower on the NUC.
- The word prompt is off by default (`AOI_STT_PROMPT=1` turns it on): a prompt can be echoed back when speech is unclear.
- If the Thai model cannot be loaded, AOI falls back to OpenAI's medium when it is on the NUC.

## Progress bar while converting (update 166, DB 1.86)

While the NUC turns the voice into text (a few seconds) the voice box shows a progress bar and a percentage. Whisper
cannot report how far it is, so the bar follows an estimate - seconds of speech x the time per second that the last
recordings took (learnt per phone, kept in the browser) - stops near the end if it takes longer, and jumps to 100 % when
the text arrives.

## Speech to text fix (update 165, DB 1.86)

On the NUC every recording failed with `open() got an unexpected keyword argument 'metadata_errors'`: faster-whisper's
audio reader uses an option that the newer PyAV it installed no longer has. AOI now reads the recording itself with
PyAV (16 kHz mono) and hands Whisper the samples (`stt._decode`).

## Install fix (update 164, DB 1.86)

`bash start.sh install-service` from update 163 stopped silently after the printer line when `.env` had no
`AOI_STT_MODEL` line (the script stops on any failing command, and grep finding nothing counts as one), so Whisper was
not installed and the service was not restarted. Fixed.

## Speech to text on the NUC (update 163, DB 1.86)

iPhone Safari's own speech recognition gave nothing back for Thai. Now the 🎤 records the voice and the AOI server turns
it into text with **Whisper** (the faster-whisper package, `app/models/stt.py`), then fills the form straight away
(the text stays in the box: correct it and tap Fill in again if needed). Works the same on every phone; the voice
stays on the server - no cloud, no key.

- `bash start.sh install-service` installs `requirements-voice.txt` and downloads the model once (medium, about 1.5 GB).
  If that fails, the page falls back to the browser's recognition / the keyboard mic.
- `.env`: `AOI_STT=0` off; `AOI_STT_MODEL` small / medium (default) / large-v3-turbo / large-v3; `AOI_STT_THREADS` (4).
- One recording at a time, up to 45 s on the page (server limit 60 s / 3 MB); a sentence takes a few seconds on the NUC.
- New: `POST /voice/stt` (multipart `audio`, `kind`, `lang`); the model loads in the background when AOI starts.

## Voice fix for iPhone (update 162, DB 1.86)

On iPhone Safari the mic said "listening" and nothing came back (continuous recognition stalls on iOS). Now on iOS each
tap of the mic listens to one sentence and stops by itself (tap again to add more); a 12-second guard stops listening
when nothing is heard, and tapping the mic always stops it. "Didn't hear anything" tells the operator to try again or use
the keyboard's mic. Use AOI in Safari itself (or the home-screen icon): in-app browsers may not allow speech recognition.

## Speak to fill in (update 161, DB 1.86)

Operators found typing on the phone slow. **Customer Registration** (new / edit) and **Milling Registration** now have a
**🎤 Speak to fill in** button:

1. Tap it, tap the big mic and say everything in one go, e.g. *"นายสมชาย ใจดี เบอร์ 081 234 5678 ข้าวหอมมะลิ 28 คูณ 2 บวก 5 กิโล
   รำ 10 กิโล ส่งถึงบ้าน ระยะ 5 กิโล ด่วน"*. The words appear in the box and can be corrected.
2. Tap **Fill in**. The fields are filled and turn green; on Milling Registration the customer is picked by phone number
   or name (several matches: pick from the list; none: *Register customer* opens with the name and phone already in).
3. Check, then Review / Save as usual. Nothing is saved by the voice step.

- Speech to text is done by the phone's browser (Safari / Chrome, needs internet). If the page cannot listen, the box says
  so and the keyboard's mic can be used to speak into it.
- The words are read on the AOI server by rules (`app/models/voice.py`): Thai number words and sums (ยี่สิบแปดคูณสอง),
  phone numbers, variety words, kilos, bran (รำ) / broken (ปลาย), delivery (ส่งบ้าน / รับเอง), distance, urgency (ด่วน).
  Sacks (กระสอบ) are not taken as kilos.
- Optional: `AOI_VOICE_AI=1` in `.env` (with `AOI_AI_API_KEY`) also asks the AI service to read the words. This sends
  what was said, names and phone numbers included; default 0 keeps everything on the server.
- New: `POST /voice/parse` (models/voice.py, controllers/voice.py, static/js/voice.js, macro `voice_box`). No DB change.

## Posters on the TV (update 160, DB 1.86)

Milling Maintenance > TV display > **Posters on the TV**: upload PNG / JPG / WebP pictures (1920 x 1080, at most 3 MB,
10 per branch), name, seconds each (5-120), on / off, and how often they show (every 20-3600 s, default 60). The queue
board, the price billboard and the prices + queue page show the posters that are on, full screen one after another,
then go back (tap to close early); the TV reads the list again every 5 minutes. Seed adds Tim's hiring poster to
Factory 1 once. New AOITS_TVPOSTER, AOIMS_SYSPARAM.SYSP_TVPOSTER_EVERY.

## USB printer: no more gibberish after the logo (update 159, DB 1.85)

Update 154 wrote to the USB printer without blocking; the Linux printer driver then drops bytes in the middle of a
picture (the logo printed, the rest came out as gibberish text, or nothing printed). Writes block again, in a writer
thread: the job still fails after 15 s when the printer does not answer, and the next job waits until the writer has
really finished. The location label page now says "not printed yet" when the job is still waiting. No DB change.

## One print job at a time per printer (update 158, DB 1.85)

Two jobs sent together (each in its own thread) mixed their bytes on the USB printer: the second label printed the logo
and then raster data as text. Jobs now wait for the one before them on the same printer (up to 120 s). No DB change.

## Latin letters on printouts with a Thai-only font (update 157, DB 1.85)

Noto Sans Thai (on the NUC) has no Latin letters or digits: the location label printed boxes for "01-002-001",
"LOCATION", "QR". Printing now prefers fonts with Thai and Latin (Sarabun, Loma, Garuda ...); when only a Thai-only font
is there, Thai is drawn with it and the rest with a Latin font (DejaVu Sans, Noto Sans ...) on the same baseline.
`bash start.sh install-service` installs fonts-thai-tlwg when no Loma / Garuda / Sarabun font is found. No DB change.

## Sums in weight fields, scan location QR, location labels (update 156, DB 1.85)

- Weight fields (registered / weighed paddy, inbound quantity, take-home bran / broken rice, Buy / Sell quantities)
  take a sum: `(28 * 2) + 5` becomes 61 when the field is left (x, × and ÷ work too). The server understands a sum as
  well (`models/base.calc`, no eval).
- Every location field (Finished inbound of rice, Prepare, Buy close, Add item, Transfer) has the camera button; the
  outbound "take from" choice of bran / broken rice too (picks the scanned location).
- Inventory > **Location QR labels** (`/inventory/locations`): print a label per location on the branch printer
  (QR `AOI-LOC-01-002-005`, the location in large print), for a range (01-002-001 .. 01-002-010, at most 100,
  new locations added) or the ticked / one row. Print job kind `loc`. No DB change.

## Prices + milling queue on one TV (update 155, DB 1.85)

`/tv/<branch>/combo?key=<TV key>` (link on Milling Maintenance > TV display): the price billboard and the milling
queue in one page, one full-screen button (or double-click / F). Default **split** (side by side, each board at half
size); `&mode=rotate&seconds=30` shows them in turn at full size (10-300 s). Same display key. No DB change.

## A stuck USB printer no longer freezes printing (update 154, DB 1.85)

A USB printer in error (cover open, paper out, red light) blocked the write for ever: the screen stayed on
"printing..." and nothing else printed until AOI restarted. AOI now writes without blocking and gives up after 15 s:
the job fails with "printer not responding - check the printer: paper, cover closed, no red light". No DB change.

## USB printer kept for AOI (update 153, DB 1.85)

On the NUC, Ubuntu's CUPS took the Epson (Driver=usbfs) and printed PostScript junk, and the printer came back as
lp1 instead of lp0. `bash start.sh install-service` now: masks cups / cups-browsed / ipp-usb (AOI prints by itself),
loads the usblp driver at boot, binds a free Epson printer to it, and adds the udev rule
`/etc/udev/rules.d/60-aoi-printer.rules` -> fixed name **/dev/aoi-printer** (mode 0666). Set `/dev/aoi-printer` as the
USB device on Printer Maintenance. When the set device is missing, AOI also tries /dev/aoi-printer, then the only
/dev/usb/lp*. No DB change.

## Printer test page fixed (update 152, DB 1.85)

Test on Printer Maintenance said "Print failed: -" while the job was still being sent (it goes in a thread). It now
waits up to 15 s for the real answer: printed, failed with the reason, or still queued. No DB change.

## Variety shape check with reference samples (update 151, DB 1.85)

Rice Quality Grading > **Variety reference samples**: scan PURE seed of each variety you buy (name, group jasmine /
white / glutinous, paddy or milled; 10-20 scans of 100-200 grains). From then on every order scan reports an
**estimate**: % of grains whose shape (length, width, length/width, colour) fits the declared variety group, the
off-shape grains (circled red on the photo) and the closest reference. It is not a variety test: KDML105 and RD15 look
the same. The grader (program 1.2) sends every grain to AOI (AOITS_GRADEGRAIN) - also the training data for a variety
model later. After installing: `sudo systemctl restart aoi-grader`.

## Grading slip on the receipt printer, with the scan (update 150, DB 1.84)

Print on the grading result prints on the branch's printer (80 mm) with the scan picture (inverted: grains dark on
white, dithered) and the grader's note. When the server cannot print, the screen now says why before the browser
print opens. No DB change.

## Grader: refused key no longer silent (update 149, DB 1.84)

The grader service logs one line whenever its link to AOI changes: "AOI REFUSED the key (401)" (New key + --init),
"AOI NOT REACHABLE" or "AOI accepted the key". `--init` says the key prompt is hidden (paste with Ctrl+Shift+V) and
tests the key at the end. No DB change.

## LINE QR links fixed (update 148, DB 1.84)

LINE's chat link is `https://line.me/R/oaMessage/<OA>/?<message>` - the message comes right after `?`. AOI put
`text=` in front, so a customer scanning the leaflet sent "text=สมัคร". The leaflet QR (print and picture) and the
queue label LINE QR now send only the message. AOI still understands old prints with `text=`. No DB change.

## LINE leaflet as a picture (update 147, DB 1.84)

Customers > LINE member leaflet: **Download picture** (general, and on each batch) and on the print page gives the
leaflet as a PNG (A5 landscape, 2100 x 1480) with the same QR, to post on LINE / Facebook or send to a print shop.
Drawn on the server with Pillow and the Thai font (`models/leaflet_png.py`). No DB change.

## See the scanned picture (update 146, DB 1.84)

- A scan that cannot be graded now comes back with its picture: the order card shows the reason, a thumbnail and **ดูภาพที่สแกน** (bright background = the raw scan; few / touching grains = the marked picture: green whole, red broken, yellow touching).
- A finished scan shows the marked result picture on the card (**ดูภาพผลตรวจ**).
- Touching grains no longer stop the scan: they are left out (yellow) and the separate ones are graded; refused only when fewer than 40 separate grains are left (`min_single` in grader.json).
- `aoi_grader.py --init` no longer shows the device key while it is typed.

## สแกน from AOI - the grader as a service on the NUC (update 144, DB 1.84)

The NUC has no keyboard at the counter, so the grader program runs in the background and scans when the staff ask in AOI:

1. Once on the NUC (in the AOI folder): `.venv/bin/python scripts/aoi_grader.py --init` (address `http://127.0.0.1:5000`, grader id, device key from Rice Quality Grading > New key), then `bash start.sh install-grader` (service `aoi-grader`, starts at boot, restarts after a crash). Update 145: it uses AOI's own Python (.venv) with OpenCV (`opencv-python-headless`, installed by pip when missing) - Ubuntu 26.04 has no python3-opencv for its Python.
2. Staff: on the buying order press **เลือกออเดอร์นี้เพื่อตรวจ**, put the grains on the scanner, press **📷 สแกน**. The card shows waiting -> scanning -> done (the result is on the order) or the reason it failed (no grains, grains touching, scanner missing). Paddy orders are graded as paddy, rice orders as milled rice.
3. Check: `systemctl status aoi-grader`, log `journalctl -u aoi-grader -f`.

## Print the queue card again (update 143, DB 1.83)

Each card on the Milling Order List has **พิมพ์บัตรคิว** (Print queue card) next to รายละเอียด, and the details pop-up has it too: the server prints the queue card again on the branch printer. The print buttons now work on cards refreshed by the list and in pop-ups.

## Unlock a user on the server (update 142, DB 1.83)

After 5 wrong passwords a user is locked; another administrator unlocks it on User Maintenance. When the admin itself is locked, on the server (in the AOI folder):

    .venv/bin/python -m scripts.reset_user admin               unlock, keep the password
    .venv/bin/python -m scripts.reset_user admin --password    unlock and type a new password (8+ characters)

(Use `python3` instead of `.venv/bin/python` when there is no .venv folder.)

## Server printing (update 141, DB 1.83)

Phones and tablets never print: every Print button (queue card at registration and in the order details, customer card, Print Billing receipt, grading slip) asks the server (`POST /print`), which prints on the branch's default printer. The server draws the document as a black-and-white picture (Thai text and QR) and sends ESC/POS to the printer: USB on the NUC (`/dev/usb/lp0`, Epson TM-T81III) or LAN port 9100 later. Retry 3 times 10 s apart, then Failed with the reason; Reprint (with a reason) on the job list. Without a printer (Codespaces) the screens still print through the browser.

On the NUC after this update:

    bash start.sh install-service       (adds the AOI user to the lp group, installs a Thai font if missing, restarts AOI)

Then **Administration > Printer Maintenance**: the page lists the USB printers the server sees; add the printer (Kind receipt, ESC/POS, USB, `/dev/usb/lp0`, 203 dpi, 80 mm, default) and press **Test page**. If the test fails with "permission denied", reboot the NUC once (the new group takes effect).

## Receipt includes the milling fee (update 140, DB 1.82)

Tim's first end-to-end test: the queue card said Payment 4,177.50 but the receipt of the take-home order totalled 3,961.50 (the 216 THB milling fee was missing). The receipt (Print Billing and Send LINE) of an order that comes from a milling order now adds a line "ค่าสีข้าว (คิว #0001)" with the paddy kg, and the delivery fee when there is one, so its total equals the queue card's Payment. A milling-order coupon is shown and taken off as well. Ledger unchanged (the milling order still posts its own fee).

## MongoDB in Docker on the server (update 139, DB 1.82)

Tim keeps Ubuntu 26.04 on the mini PC; MongoDB's own packages are made for 24.04, so MongoDB runs in Docker (the official mongo:7 image, the same as in Codespaces):

    sudo apt install -y docker.io python3-venv git
    sudo usermod -aG docker $USER        (then log out and log in once)
    bash start.sh install-service

`install-service` now starts the container `aoi-mongo` when there is no `mongod`, with `--restart unless-stopped` (it comes back after a power cut; data in the Docker volume `aoi-mongo-data`), makes the `aoi` service wait for Docker and for the database, and the nightly backup works the same. Check: `docker ps` shows aoi-mongo, `systemctl status aoi` is active.

## Variety breakdown and miniLyzer results (update 138, DB 1.82)

Tim's miniLyzer report shows every variety in the sample (e.g. หอมสยาม1 48.1%, ข้าวหอมมะลิ 24.2%, other 16.4% ...). AOI now keeps the whole breakdown with the grading result.

- **Rice Quality Grading > Result from another analyser (miniLyzer)**: choose the buying order (or none, attach later), the scan code, and type one variety per line: `หอมสยาม1 153` (name, grains; a % after it is optional; CSV lines `name,grains,%` can be pasted). AOI works out the % from the grains; the largest share is the purity. Moisture / head rice / broken can be added (moisture deducts the paddy weight as in update 137).
- The breakdown shows on the grading list, on the order card, on the printed result slip and the LINE card (every variety with its grains and %).
- Device API: `"varieties": [{"name": "หอมสยาม1", "grains": 153, "pct": 48.1}, ...]` on `POST /api/v1/graders/<id>/results` (a future CSV import or a miniLyzer link can send this).

## Paddy moisture on buying orders (update 137, DB 1.81)

Tim: buying paddy deducts the weight to 15% moisture: **paid kg = weighed kg x (100 - moisture) / 85** (no change at 15% or below).

- **Customer Service > Buy**: field *Paddy moisture (%)*. The sub-totals and the total follow on the screen; Open and Complete both save it.
- **Update Buy/Sell Status**: an Open buying order with paddy has a *Save moisture* box. The order shows *weighed 1,000 kg -> paid 941.18 kg*; the bill shows it too. A new reading always starts again from the weighed kg (the newest wins). After the goods are received (Prepared) it no longer changes.
- **Moisture meter with a data output** (USB / RS-232 / Bluetooth): add it as a device on *Rice Quality Grading* (e.g. "Moisture meter"), New key, then on the Pi / mini PC it is plugged into:
  `pip install pyserial` and `python3 scripts/aoi_moisture.py --init`, `--list-ports`, then `python3 scripts/aoi_moisture.py` (listens). `--value 17.8` sends one reading by hand as a test. Choose the order and the meter with *Grade a sample* like the grader; the next reading goes to that order. Readings wait in `moisture_queue/` while AOI is offline. `moisture.json` holds the key (gitignored).
- The meter model is not chosen yet: the script takes the number with a decimal point (5-40) from each line the meter prints. Set `port`, `baud` and `pattern` in moisture.json from the meter's manual.
- Stock is received in paid (dry, 15%) kg: the inbound quantity is prefilled with it.

## Server: own Python environment, system service, nightly backup (update 136, DB 1.80)

For the mini PC server (Ubuntu 24.04) before go-live on 6 Dec 2026.

- **`.venv`:** Ubuntu 24.04's Python refuses `pip install` ("externally managed"). start.sh now makes AOI's own environment in `.venv` once (needs `sudo apt install python3-venv`) and uses it from then on.
- **`bash start.sh install-service`** (once, then after every update zip instead of `bash start.sh`): installs packages, seeds, and installs the systemd service `aoi` (starts at boot, restarts 5 s after a crash, after MongoDB) and the timer `aoi-backup` (every night 23:00). `systemctl status aoi`, `journalctl -u aoi -f`.
- **`scripts/backup.py`** (Python only): `python3 -m scripts.backup` writes `backups/db-YYYYMMDD-HHMMSS.json.gz` with every AOI collection (kept 14 days); `--list`; `--restore FILE --yes` (type RESTORE; the data before the restore is backed up first). Copy the newest file to a USB drive weekly.
- For the LAN: `AOI_HOST=0.0.0.0` in `.env`. No DB change.

## Results in baht & AI exams (update 135, DB 1.80)

Two rules of "7 คาถากันตาย" (AI Expo Thailand). Page: AI > **วัดผลเป็นเงิน & ข้อสอบ AI** (`/automation/ai/check`, `models/evaluate.py`).

- **Rule 3 - managers buy baht, not %:** five measures per branch (AOIMS_KPI) with the value before AOI (typed once; its date kept), the value now (paddy milled per day and net cash per month worked out by AOI from the last 30 days; staff paperwork hours, phone calls and money lost to mistakes typed) and baht per unit. The page shows the gain in THB per month and warns while "before" values are missing - write them down before go-live.
- **Rule 7 - an exam before trusting a change:**
  - *Grader:* staff grade a sample by hand and record it with the grader's result (AOITS_GRADECHECK). Live score per measure: average difference, bias, share within ±2 points; "ready for pricing" at 20+ samples with an average difference of 1.5 points or less for whole and broken. Samples marked as exam samples form the fixed set: `python3 scripts/aoi_grader.py --exam` on the Pi grades their kept raw scans (`grader_scans/`, 60 days, exam samples kept) with the current program and sends the score (`GET /api/v1/graders/<id>/golden`, `POST .../exam`), kept per program `VERSION` (AOITS_AIEXAM) - raise VERSION whenever the counting changes and compare.
  - *Price signals:* back-test per SKU - every 7th day of the last 12 months, the signal from the prices known that day, scored on the price 30 days later, next to "price rose anyway"; kept with the SMA settings.

## fengshuiX Bazi API: a personal reading in the birthday card (update 134, DB 1.79)

Tim (AI Expo Thailand, อ.แบ๊ท's session): fengshuiX has a partner API at https://bazi.fengshuix.com (update 133 wrongly said there was none).

- **`models/bazi_api.py`:** `POST {AOI_BAZI_ENDPOINT}` (default `/api/v2/daily`) with `{"birth": {"date", "time"?, "gender"}, "lang": "th"}`, headers `x-api-key` (`AOI_BAZI_API_KEY` in `.env`), `Idempotency-Key` (one per customer and year, so a retry is not charged twice), `X-End-User` = customer code (never a name or phone), optional `X-Max-Cost` (`AOI_BAZI_MAX_COST`).
- **In the birthday card:** one call per customer per year, only with consent and a gender (the API needs it; birth time optional). The reading is added under the wishes (or where `{fortune}` is in LN_BIRTHDAY). API not set up, failing or unreadable: the card still goes with the zodiac line; the reason is kept and shown.
- **The /daily answer is not documented in the partner guide**, so AOI takes the first readable text in `data` (summary, verdict, message ...). **Marketing > วันเกิดลูกค้า > ทดสอบ API** makes one call and shows the raw answer, to check it with the real key (a test key works only with fengshuiX's sample profiles).
- Customer form and LINE member form: gender and birth time; the consent text now says the birth date and gender go to fengshuiX.

## Customer birthdays: LINE wishes + coupon with the Chinese zodiac (update 133, DB 1.78)

Tim's marketing idea after the fengshuiX Bazi workshop (fengshuiX has no API, so the zodiac is worked out inside AOI).

- **Birth date and consent:** Customer Registration and the LINE member form take an optional birth date (a Buddhist year such as 2528 becomes 1985) and a separate tick "agrees to birthday wishes and coupons by LINE" (PDPA: nothing is sent without it; the consent time is kept). The customer page shows the zodiac year and element, e.g. 🐂 ปีฉลู ธาตุไม้.
- **Zodiac (`models/birthday.py`):** animal and element of the birth year, the year starting at Lichun (about 4 February) as in Bazi. Not a full Bazi chart.
- **Daily card:** every morning (`AOI_BDAY_HOUR`, default 8) the scheduler sends the customers whose birthday is today a LINE card: a pink birthday coupon (value and valid days per branch) or the greeting only when the value is 0. Only customers with consent and LINE, once a year, from the branch of their latest order; a branch with cards off sends nothing. 29 February birthdays get it on 28 February. The coupon is used at the counter like a campaign coupon and posted as an expense on close. The text is LN_BIRTHDAY on LINE Message Maintenance ({name} {zodiac} {age}).
- **Marketing > วันเกิดลูกค้า** (`/finance/birthday`): settings (on/off, coupon value, valid days), counts, birthdays in the next 30 days with whether each card is ready, the cards sent with the coupon state, and "send today's cards now".

## The real grader program: flatbed scanner, works offline (update 132, DB 1.77)

Tim (after comparing with a commercial analyser): use a flatbed scanner instead of a camera, and keep results when the link is down.

- **`scripts/aoi_grader.py`** - the program for the Raspberry Pi. It scans with any scanner Linux SANE supports (`scanimage`), counts the grains with OpenCV and sends the same message as the simulator. Set-up: `sudo apt install sane-utils python3-opencv python3-numpy`, then `python3 scripts/aoi_grader.py --init` (address, grader id, device key -> `grader.json`, not committed). Daily: `python3 scripts/aoi_grader.py`, Enter = scan. `--image file.png` grades a picture without a scanner.
- **Measured:** grains, whole / broken % (broken = shorter than 3/4 of a whole grain, % by area), average length / width in mm from the scanner's dpi (no calibration), chalky and yellow % for milled rice (`--sample white`), moisture typed from the meter, and head rice % from a test-milled sample (`--paddy-g 100 --milled-g 66`). The photo sent to AOI is marked: green = whole, red = broken, yellow = touching grains (not measured). A bright background or too many touching grains is refused with the reason. **Not measured: the variety.** The chalky / yellow limits in `grader.json` are starting values to adjust against hand grading.
- **Offline:** every result is written to `grader_queue/` first and sent from there, oldest first; with no connection it waits and goes out when the link is back or the program is restarted (`--flush` sends only). A result AOI refuses goes to `grader_queue/rejected/` so it does not block the others. AOI takes results up to 7 days old.
- **Order:** when AOI can be reached, the order chosen with เลือกออเดอร์นี้เพื่อตรวจ is sent with the result. A result graded offline arrives not attached (attach by hand within 72 h). `grade.save_result` now uses the chosen order only for a sample graded after the order was chosen, so a late result never lands on the next customer's order.
- OpenCV is needed on the Pi only, not by the AOI server (not in requirements.txt). No DB change.

## Husk furnace and charcoal briquette line (update 131, DB 1.77)

Tim: the husk-to-charcoal route of the general arrangement drawing (AOI-GA-001 rev D, items 17-24) must be controlled by AOI.

- **Screen:** Hardware Control > **เตาแกลบและสายถ่านอัดแท่ง** (`/automation/charline`, `automation/charline.html`): live hot-air and char (T7) temperature and husk bin level, a flow picture of the two routes, Start / Stop per unit, dampers of silo 1 / 2, **หยุดทั้งสาย**, a 2-hour temperature chart, settings and the event list. It refreshes itself every 3 s. Starting / stopping needs the Hardware Control approve right (as for the machines); settings and the key need its edit right.
- **One controller (a Raspberry Pi) per line, one device key** (`models/charline.py`, AOIMS_CHARLINE; F1-CHAR / F2-CHAR seeded). It reports `POST /api/v1/charlines/<LINE_ID>/state` and AOI answers what may run now.
- **Rules (`charline.decide`):** the husk feed follows the hot-air temperature (set point ± band; needs the blower running and a damper open; stops at the hot-air limit) - the char screw runs only at or below the char limit (60 C), hotter: the water spray comes on first - mixer, extruder and dryer are interlocked (each runs only while the next one runs; start order dryer, extruder, mixer) - a unit in fault is off.
- **Alarms** (hot char, hot air over the limit, a unit fault, husk bin low) go to the event list and to the LINE of the people in "แจ้งเตือนถึง" (customer codes linked to LINE).
- **Safety:** AOI is not the safety system. The same rules must run inside the controller (AOI's answer carries the settings), and E-stop, overloads and the furnace over-temperature cut-out are hardwired (drawing note 4). The screen says so.
- **Simulator:** `python3 scripts/charline_sim.py F2-CHAR <key>`; `bash start.sh sim` starts it too.

## Several graders in a branch: choose the order and the grader (update 130, DB 1.76)

Tim: today there is one grader, later there will be more - the staff select the order and the grader before grading.

- **Grader registry on the grading page** (Hardware Control edit right): **เพิ่มเครื่องตรวจ** adds F2-GRADER2, F2-GRADER3 ... (`grade.add_device`, at most 20 per branch), rename, **เลิกใช้ / กลับมาใช้** (`grade.update_device`; a grader out of use: its key stops working and its chosen order is dropped). The table shows the order chosen on each grader.
- **Order card:** with two or more graders in use (with a key) a dropdown of graders appears beside **เลือกออเดอร์นี้เพื่อตรวจ** - id, name, online / offline and "กำลังตรวจ #0004" when it holds another order; free graders first. With one grader nothing changes (no dropdown).
- Each grader holds one order; several graders work on different orders at the same time, and the same order may be chosen on two graders. **ตรวจเสร็จ** ends the choice on that grader only. Choosing an order on a busy grader moves the grader to the new order.
- `grade.waiting` now gives a list per order; `grade.choosable` = the graders that can be chosen. No DB change (the graders are rows of AOIMS_GRADER).

## Choose the order, then grade as many times as needed (update 129, DB 1.76)

Tim: before grading the order is selected first, grading maps to the selected order automatically, and one order can be graded several times.

- The button on the buying order card is now **เลือกออเดอร์นี้เพื่อตรวจ**. The order stays the grader's chosen order: every result sent meanwhile is kept with it (update 128 ended the choice after one result). It ends with **ตรวจเสร็จ**, when another order is chosen, or by itself 15 minutes after the press.
- An order with two or more results shows their average (head rice, broken, moisture: `grade.average`) under the newest result; the older results stay folded.
- `GET /api/v1/graders/<id>/orders` also returns `target_since`; the simulator sends one sample per press and its periodic samples go to the chosen order while it is chosen.
- No DB change.

## Grade a sample: the result finds its order (update 128, DB 1.76)

Tim: it must be clear how the operator maps a grader result to the right order.

- **Main way - choose the order first.** Button **ตรวจตัวอย่าง** on every open buying order card. The branch's grader then waits for that order's sample for 15 minutes (`grade.set_target`: AOIMS_GRADER.TARGET_ORD / TARGET_USER / TARGET_DATE) and the next result it sends is kept with the order by itself (`save_result`), LINK_USER = the staff who pressed. The card shows a yellow "waiting" bar with **ยกเลิกการรอ**; the page refreshes itself every 5 s while waiting, so the result appears without a reload. Nothing has to be picked on the grader (the Pi needs no screen). `GET /api/v1/graders/<id>/orders` also returns `"target"` and a `results` count per order.
- **By hand (a result sent without choosing first).** The dropdowns now say who and what: `#0005 · customer · material kg · time` (grading page) and `time · GR… · material · head rice` (order card), grouped "ชนิดตรงกัน" first and "⚠ ชนิดไม่ตรง" after. Attaching a sample of another material asks for confirmation (`select[data-diff-confirm]`, a few lines at the end of app.js).
- **After attaching.** A sample of another material than the order is marked in red on the order card and the grading page (`grade.differs`). The order card shows the newest result; older ones fold under "ผลก่อนหน้า (n)".
- **Simulator.** `grader_sim.py --every N` answers "ตรวจตัวอย่าง" within a few seconds with a sample of the order's material; `--link` only takes an open order that has no result yet.

## Grading result slip and LINE (update 127, DB 1.75)

Tim: a grading result must be printable in the same format as a receipt and shared with the customer by LINE.

- Button **พิมพ์ / LINE** on every result (Rice quality grading page) and a slip link on the buying order card. It opens the result as a slip in the receipt format (`service/_grade_report.html`: mill header, slip no. = GRADE_ID, customer, order, material, tested date, table of results with head rice in bold, photo of the sample, note) with **Print** and **Send LINE**.
- Send LINE (`POST /service/buysell/grades/line`, edit right): a Flex card `line_flex.grade_report` through `notify.send_grade`. It needs the result attached to a buying order and the customer linked to LINE. The text is the new message LN_GRADE in LINE Message Maintenance. LINE_DATE / LINE_USER are kept on the result and shown on the slip. The photo is on the printed slip only.
- Optional fields from the grader: `variety` (VARIETY, text) and `purity` (PURITY_PCT). They are shown on the slip, the LINE card, the grading page and the order card when sent. The real grader can name a variety only after a model is trained on labelled grains; `scripts/grader_sim.py` makes one up.

## Rice quality grader and its simulator (update 126, DB 1.74)

AOI side of Tim's DIY grader (Raspberry Pi + camera). A grader is a small device of its own (AOIMS_GRADER, one per branch seeded: F1-GRADER, F2-GRADER) with a device key. It posts each sample to the device API:

    POST /api/v1/graders/<GRADER_ID>/results   X-Device-Key: <key>
         {"sample", "order" (optional buying order id or AOI-<id>), "material" (optional SKU), "moisture", "grains", "whole",
          "broken", "head_rice", "chalky", "yellow", "avg_len", "avg_wid", "note", "photo" (base64 JPEG / PNG <= 400 KB), "time"}
    GET  /api/v1/graders/<GRADER_ID>/orders    open buying orders (id, QR, material, kg - no customer data)

Results are stored in AOITS_GRADE (photo in AOITS_GRADEPHOTO). Service > Buying/Selling Order List has a link to the new page **Rice quality grading** (`/service/buysell/grades`): the graders (online / offline, "New device key" - needs the edit right on Hardware Control; the key is shown once), 30-day averages and the latest results with photo; a result without an order can be attached to an open buying order (edit right), also directly on a buying order's card in the list, where attached results show head rice %, broken %, moisture and the photo. The numbers are not used for prices yet.

**Simulators (no hardware needed).** `python3 scripts/grader_sim.py F2-GRADER <key> --every 30 [--link]` is a pretend grader: it makes up a tray of grains, draws it into a PNG photo and counts whole / broken grains the way the real one will (broken = shorter than 3/4 of a whole grain). `bash start.sh sim` now simulates the motors (virtual inverters + gateway, as before) AND the grader (a sample every 60 s, `--grader-every N`), with no key to copy. The real Pi grader will send the same message; only `make_sample` is replaced by the camera and OpenCV.

## Motor control process flow (update 125, DB 1.73 unchanged)

Hardware Control has a new card with Tim's design of the real control panel, drawn as SVG (`automation/_motor_flow.html`, Thai / English): Main switch -> Contactor KM0 (cut by the E-stop) -> Line reactor -> VFD 22 kW, which drives ONE motor at a time through Contactor KM1 / KM2 (interlocked) -> Overload OL1 / OL2 -> Motor 1 (30 HP) / Motor 2 (30 HP, new). Control: AOI (choose motor, start, stop) <-> Raspberry Pi -> Modbus RS485 to the VFD, relays to the KM1 / KM2 coils, reads the KM feedback contacts. Under it the switching sequence motor 1 -> motor 2 from Tim's whiteboard "AOI Two-Motor Switching" (7 steps: select in AOI, safety check, stop the VFD and wait for 0 Hz, open KM1 and confirm, close KM2 and confirm, load motor 2's parameter set, ready), the rule when a check fails (stop, both contactors open, fault shown, no auto-retry) and the hard-wired E-stop note. It documents the plan; the gateway (`scripts/aoi_gateway.py`, selector) already follows the same order.

## Quick jumps and "to top" on every long page (update 124, DB 1.73 unchanged)

The sticky bar of quick jumps (chips to each section, ‹ › and ≡ when they do not fit) was only on the Administration pages and Hardware Control. It is now on every page that is longer than about 1.6 screens and has at least two sections, and every page longer than 1.4 screens gets a round ↑ button at the bottom right. The first chip is "↑ Top". Sections are found automatically (cards and panels with a title; a card of a one-column list counts, small tiles of a grid do not); a page can name a block itself with `data-qj-title` (SCADA diagram, user list, role details). The AI page and Price analysis keep their own chip labels - the bar is built from their chip row (now also Competitor analysis and Product transformation formulas) and replaces it. Sections swapped by the live refresh are found again by id. Not on embedded pages, the TV pages or print.

## Formulas page as a dashboard (update 123, DB 1.73 unchanged)

Tim asked for the product transformation formulas page in a dashboard look (his sample: a PPC analytics dashboard). The page is now wide and opens with a gradient title band with the branch picker, six gradient tiles (active / all formulas, fully costed, better than raw, best value per kg, best profit per batch, profit if the free stock goes to the best formula), three chart panels drawn on the server as SVG (formulas by source product as a donut, value per kg against the raw selling price, cost and revenue per batch) and the comparison as one heat table (each column shaded from its lowest to its highest value). The formula cards sit two per row on a wide screen. `formula.dashboard()` builds all of it; no inline styles (CSP).

## Product transformation formulas (update 122, DB 1.73)

AI > สูตรการแปรรูปสินค้า (card on the AI page, `/automation/ai/formulas`): formulas that turn a mill product (rice bran, husk, broken rice, rice, paddy) into another product - one product can have any number of formulas (AOIMS_FORMULA). A formula has the ingredients per batch (a mill SKU or any other item, quantity, unit, price per unit), other cost per batch, output quantity / unit / selling price, process days, steps, source link and note. Costing is per branch: a mill SKU without its own price is valued at the branch's current selling price (what selling it raw would bring). The page shows each batch cost, revenue, profit, cost per output unit, the value per kg of the source product against its raw selling price, and how many batches the mill's free stock allows; a comparison table ranks the formulas per product. Edit right: save; create right: copy and the AI; delete right: delete. "Ask the AI" runs in the background (AOITS_AIJOB kind formula) and ranks the formulas, lists missing prices and risks, and suggests which to pilot. Stock is not moved (production runs can come later). The seed adds 4 starter templates once, with blank selling prices: bokashi 1:1:1 (bran, manure, husk), LDD compost พด.1, husk charcoal (36.97 % yield), husk-charcoal briquettes (tapioca starch 5 %).

## Google Trends removed (update 121, DB 1.72)

Tim decided the Google Trends card does not help the business (national, relative search interest; manual CSV uploads), so it is removed to keep the system lean: the card on AI > Price analysis, the Marketing link, the upload actions, the "market interest" given to the AI and `app/models/gtrend.py`. The seed drops AOITS_GTREND, AOITS_GTRENDBATCH and AOIMS_GTRENDTERM, and `start.sh` deletes the old model file (unzip never deletes files). DB structure 1.72.

## Market interest from Google Trends (update 120, DB 1.71)

AI > Price analysis has a new card "ความสนใจตลาด (Google Trends)" (also linked from Marketing). Download the CSV of the "Interest over time" chart on trends.google.com (Explore, up to 5 terms, Thailand, past 5 years) and upload it on the card. Each upload is kept as its own batch, because Google Trends values are relative (0-100 within one download); a term is read from its newest batch. The card shows the lines, and per term: latest value, change against the previous points (rising / falling / flat at ±15%), year on year, the busiest month, and what the term is about (jasmine / white / glutinous rice or milling service - guessed, can be changed). The terms of the selected SKU's variety are highlighted, and the AI (Ask AI) receives the signals as "market interest" - an early hint of demand, never a price. New collections AOITS_GTREND, AOITS_GTRENDBATCH, AOIMS_GTRENDTERM. Automatic weekly fetching (official Google Trends API once access is granted, or a paid provider) can come later on the same card.

## TV display and price billboard in one card (update 119)

Milling Maintenance: the TV display card and the price billboard settings are now one card "จอทีวีและป้ายราคา". On top, "ลิงก์สำหรับทีวี" has both links, each with its own Open button (milling queue screen and price billboard, the same key) and "ออกรหัสใหม่" (both old links stop at once); below it the billboard settings (sections 1-4, saved automatically) and the own music files. No DB change.

## Price billboard settings save themselves (update 118)

Milling Maintenance > price billboard settings: no Save button any more. Every change (a tick, the order, a price toggle, the theme, the seconds, a running message) is saved by itself after a short pause; the note beside the button shows "กำลังบันทึก…", then "บันทึกอัตโนมัติแล้ว ✓ <time>" or the reason it could not be saved. "เปิดป้ายราคา →" saves a waiting change first, then opens the billboard. No DB change.

## Web price search in the background, summary without notes (update 117, DB 1.70)

AI > Price analysis: "ค้นหาราคาวันนี้" and the 3-year history (web search, can take minutes) now run in the background like the competitor summary: the page answers at once, shows "AI กำลังค้นหา..." and checks `/automation/ai/job/<id>` every 4 seconds, then shows the result message (no more HTTP 504 "took too long to respond"). New collection AOITS_AIJOB. Competitor summary: Gemini is asked for JSON `{"answer": ...}` so its working notes ("Refine & Check Rules: All Thai? Yes ...") cannot become the summary; a reply that still looks like notes (note phrases, or mostly English when Thai was asked) is asked once more, then shown as an error to try again. Models without JSON output (HTTP 400) are asked as plain text.

## AI summary in the background (update 116, DB 1.69)

Pressing "ให้ AI สรุปตอนนี้" no longer waits for the AI inside the page request (Codespaces gave HTTP 504 "took too long to respond" when the AI was slow or busy). The page answers at once, shows "AI กำลังสรุป..." and checks every 4 seconds (`/automation/ai/competitor/ai-state`); when the AI is done the page shows the summary, or the reason it failed. One summary at a time per branch. AOITS_COMPAI: STATUS, ERROR, DONE_DATE.

## AI summary shows only the answer (update 115)

Gemini 3 models send their working notes ("Refine & Check Rules ...") as separate "thought" parts; these are now dropped, the model is asked to start the answer with ===ANSWER=== (anything before it is cut), the answer may use up to 8,000 tokens (a cut answer ends with "(…)"), and the summary is shown formatted (headings, bold, bullets). No DB change.

## AI busy: automatic fallback model (update 114)

When the main Gemini model stays busy (503 "high demand") and `AOI_GEMINI_FALLBACK_MODEL` is not set, the system reads the key's own model list from Google (kept 6 hours) and tries up to two other Flash models (newest full Flash first, then Flash-Lite, previews last). The AI summary shows which model answered. No DB change.

## AI busy: try again + fallback model (update 113)

HTTP 503 ("the model is overloaded") is Google's / Anthropic's server being busy, not a setting problem. The system now tries again by itself twice (after 2 and 6 seconds). With `AOI_GEMINI_FALLBACK_MODEL=<another model>` in `.env`, Gemini calls switch to that model when the main one stays busy. No DB change.

## AI errors say why (update 112)

"เรียก AI ไม่สำเร็จ" now tells the reason with the HTTP code and the AI service's own short message: 400 bad request (often a wrong key or model name), 401/403 key not valid, 404 model not found, 429 quota / no credit, 5xx service down, or no internet. The key is never shown. Gemini 2.5 Flash no longer spends the answer's tokens on hidden "thinking" in the competitor summary. No DB change.

## Fix: competitor counts (update 111)

The "รายการที่มีราคาคู่แข่ง" card showed "0 / <built-in method items ...>" instead of "0 / 9": the template read the dictionary's own items() method. The key is now `total`. No DB change.

## Menu moves (update 110)

- Competitor analysis is now part of AI: Automation > AI shows a competitor card (counts and the biggest gaps) with "เปิดวิเคราะห์คู่แข่ง"; the page is `/automation/ai/competitor`, rights AT_AI (view / edit). It left Marketing.
- The LINE member leaflet is now part of Customer Registration (Administration > Customer Registration, link at the top); the page is `/admin/customers/leaflet`, rights AD_CUSTOMER. It left Marketing.
The old `/finance/competitor` and `/finance/leaflet` links redirect to the new pages. No DB change.

## Competitor analysis (update 109, DB 1.68)

Marketing > "วิเคราะห์คู่แข่ง": add the competing mills / buyers of the branch, then record the prices staff saw or heard (date, source, any of: paddy buying price, rice / bran / broken selling price, milling fee per kg paddy). The page shows:
- the comparison table: our price today vs each competitor's latest price (within 60 days), gap THB/kg and %, red where the competitor is better for the customer;
- a chart of one item over 30 / 90 / 180 / 365 days (our price as a step line, competitors as dashed lines);
- "ให้ AI สรุปตอนนี้": the AI (AOI_AI_API_KEY or AOI_GEMINI_API_KEY) writes where we are behind / ahead, trends, 3-5 actions and data gaps (max 10 a day per branch). Only prices and competitor names are sent.
Same rights as Marketing (FN_MARKETING view / edit).

## LINE member leaflet (update 108, DB 1.67)

Marketing > "ใบปลิวสมัครสมาชิกผ่าน LINE": make a leaflet batch (e.g. a market day or a village), print it (A5, two per A4 sheet, cut line), and see how many members each batch brought.
1. The QR opens AOI's LINE chat with "สมัคร REG-L0001" typed in; the person taps Send. (Typing "สมัคร", adding the account, or sending a mobile number that is not registered also gets the link.)
2. LINE replies with a link to the member form (signed for that LINE account, valid 3 days): name, mobile, address, interests, consent.
3. A new customer is made and linked to LINE; LINE sends the welcome (LN_REG_DONE) and the member card. A mobile number already at the mill links that customer instead.
Needs `AOI_LINE_OA_ID` and `AOI_PUBLIC_URL` (the https address, port 5000 Public) in `.env`. The reply texts are in LINE Message Maintenance (LN_REG_INVITE, LN_REG_COUNTER, LN_REG_DONE).

## Music file for every billboard theme (update 107, DB 1.66)

The own-music upload now works for all five billboard themes (default, Christmas, Songkran, price cards, ranking). Default, price cards and ranking have no built-in tune, so they play music only when a file is uploaded; the speaker button now also shows in the price cards and ranking themes.

## Your own billboard music (update 106, DB 1.65)

Milling Maintenance > Price billboard > "เพลงของร้านเอง (ไฟล์เพลง)": upload an MP3 / M4A / OGG / WAV file (up to 10 MB) for the Christmas or Songkran theme. The billboard then loops that file instead of the built-in tune, with the same on / off switch, volume and speaker button; delete it to go back to the built-in tune. The file is kept in MongoDB (`AOITS_BB_MUSIC`) and streamed at `/tv/<branch>/music/<theme>.<ext>?key=...` with the display key. The shop must own the music and hold a licence to play it in public.

## Coupon QR on LINE (update 105)

The QR picture of the LINE coupon card was blank: the picture route sent `Cache-Control: no-store`, which LINE's image server does not show. It now sends `public, max-age=86400` like the order and member-card QR routes, and the picture URL has `v=2` so LINE fetches it again. After installing, press "ส่ง LINE อีกครั้ง" on the coupon to resend the card.

## Songkran music (update 104)

- With the Songkran theme the billboard plays an original, cheerful tune written for AOI in the Thai pentatonic scale: ranat-like xylophone melody (4 phrases in turn), soft khong bass, klong drum and ching-chap in a ramwong-style beat. Not a copy of any copyrighted Songkran song. Same switch and volume as the Christmas music (billboard settings "Festival music"), same tap-to-start / mute button.

## Songkran billboard: people playing water (update 103)

- The Songkran theme is now bright daytime (blue sky, sun, clouds drifting, golden chedi and a red giant swing that slowly pan) with a lively street at the bottom: one throws water from a bowl, one gets splashed and jumps, one shoots a water gun, one runs across with a bucket, an elephant sprays water with its trunk with a rider waving, one sprays a hose; bunting flags sway and palms move. Original flat drawings.

## Songkran (updates 101-102, DB 1.64)

- Marketing: a second entry "Songkran campaign"; the campaign page has + Christmas / New Year and + Songkran, and a Campaign theme choice. Songkran sets 1-20 April, water / sunset colours on the campaign page and the lucky wheel, and a blue coupon card on LINE (💦). Everything else (points, ranks, wheel, coupons) is the same.
- Price billboard theme "Songkran": dusk sky with a warm sun, temple silhouettes (own simple drawings), falling water drops and splashes, glowing cyan / orange prices, "สุขสันต์วันสงกรานต์ · Happy Songkran". Choose it in the billboard settings or try &theme=songkran.

## Gift winners list (update 100)

- Campaign page > "Gift winners": everyone who earns a gift - rank 1-3 of each type and the special gift (latest spin) - with mobile / LINE, points and the status: waiting (campaign not ended), to hand over, handed over (date and staff). Filter All / To hand over / Handed over, the count handed over, "mark as given" and Undo.

## Wheel can be spun again (update 99)

- Each spin is a new random draw and is kept (Spin 1, 2, ...); the list of all spins is under the wheel and the latest is the winner on the campaign page.

## Lucky draw includes everyone (update 98)

- The special gift draw now includes every customer with the minimum points, the rank 1-3 winners too (chance still by points). Set the minimum points to 1 to let every customer with points in.

## Lucky wheel full screen (update 97)

- The lucky wheel page has a Full screen button (top right, or the F key): the wheel, title and winner card fill the screen for showing to customers. Names on the left half of the wheel now read the right way up.

## Campaign coupons by LINE (update 96, DB 1.63)

- Campaign page > Discount coupons: pick a customer linked to LINE (type or scan the customer code), value (THB), valid-until (default the campaign's last day) and a note, then "Issue and send by LINE". The customer gets a coupon card with a QR (needs the public https address, AOI_PUBLIC_URL, like the queue card). The list shows sent / not sent, status (active, used, cancelled, expired), Send LINE again and Cancel.
- At the counter: milling order details (payment part) and the Buy/Sell list for customer buying orders (SL) have "Scan the customer's coupon QR" + Use coupon. The coupon must belong to that customer and branch, be active and not expired; one coupon per order. It takes off min(value, payment); if it is worth more, the rest is lost and the coupon is used up. "To pay after the coupon" shows on the order and on the receipt.
- Remove coupon (order still open) or cancelling the order makes the coupon active again. At Closed the ledger keeps the full income and posts the coupon as an expense (EX "Coupon ...").
- Not for buying orders where the mill pays the customer (BY).

## Campaign levels are ranks (update 95, DB 1.62)

- Level 1 / 2 / 3 = rank 1 / 2 / 3, ONE customer each: the customer with the most points per order type gets the level 1 gift, the next one level 2, then level 3 (ties: more kg, then who got there first).
- Per type: "minimum points" to be ranked or enter the draw (instead of points per level), and the 3 rank gifts.
- During the campaign the table shows the rank so far; after the last day the ranking is final, gifts can be marked as given (one per rank) and the special gift drawn. The rank 1-3 winners are not in the special draw.

## Campaign points table before the first save (update 94)

- The customers' points card now shows before the campaign is saved, with what to do (fill the gifts, switch the campaign on, Save). An empty table also says why: campaign off, not started yet (points count from the start date) or ended.

## Christmas / New Year campaign (update 93, DB 1.61)

- Financial > Marketing > "Christmas / New Year campaign" (right: Marketing; Edit to change, hand gifts over and draw).
- Set-up: name, dates, kg per point (default 10 kg = 1 point), on / off; for each order type - Milling, Buying (from customers), Selling (to customers) - 3 gift levels (points + gift you type) and one special gift.
- Points add up per customer and type during the campaign: milling = finished orders (weighed paddy, else registered), buying / selling = closed orders. The customers' table shows kg, points, level medals, points to the next level and the gifts earned; "mark as given" records the hand-over (once per level).
- Special gift: Open the lucky wheel. Customers who reached level 1 are on the wheel, slice size = points. SPIN asks the server, which draws the winner once (secure random, weighted by points) and keeps it; the wheel spins with ticks and stops on the winner, then confetti, a fanfare and the winner card. Afterwards the wheel only replays the same result.
- New collections AOIMS_CAMPAIGN, AOITS_CAMPGIFT, AOITS_CAMPDRAW.

## Ranking: buying and selling take turns (update 92)

- The ranking theme now shows both lists: the selling-price ranking (blue), then the buying-price ranking (green), switching after the highlight has walked through the list. Only one list when only one side has prices. Five rows or fewer are drawn bigger.

## Billboard settings layout (update 91)

- Milling Maintenance > Price billboard settings is tidied into 4 numbered sections: 1 products and prices (compact table; the buying / selling price is a green pill when shown, struck through when hidden), 2 display (theme, seconds, promotion switch), 3 Christmas music (switch, volume with live %), 4 running messages; Open billboard and Save sit together at the bottom. No change to what is saved.

## Billboard themes: price cards and ranking (updates 89-90, DB 1.60)

- The Poster wall theme is removed (a saved "poster" shows as Price cards).
- Price cards (theme cards): light background with colourful wavy corner shapes and white dots / + / x / zigzag, three white cards at a time, each with a spinning starburst badge with the price, the product name, buying / selling rows with tick icons, the change and the note, a 30-day line and a round product button. Cards bounce in and the page turns with the spotlight time; dots show the page.
- Price ranking (theme ranking): "Today's price ranking - Top N" list sorted by the selling price (or buying when only buying is shown), bars growing to the price, the highlight walking down the list, tilted signs with the product names on the left, a bright hall with a moving floor grid and light beams. Original designs, no brand logos.
- Choose in Milling Maintenance > Price billboard settings > Billboard theme, or try &theme=cards / &theme=ranking.

## Christmas music (update 87, DB 1.59)

- Price billboard settings: "Christmas music" on / off and volume (0-100). With the Christmas theme the billboard plays soft music-box carols made in the browser (no audio files): Jingle Bells, Silent Night, We Wish You a Merry Christmas, Deck the Halls (public domain).
- Browsers allow sound only after one tap / click / remote key on the TV: the "Tap for music" button blinks until then. The speaker button mutes / unmutes that TV (remembered on it). For a kiosk without anyone to tap, start Chrome with --autoplay-policy=no-user-gesture-required.

## Brighter Christmas theme with 3D gifts and trees (update 86)

- Brighter, more colourful: red / pink / green / teal background with a warm glow, coloured bokeh lights twinkling, white and gold scribble frames, glowing mint and gold prices, a rainbow ticker, an orange-red spotlight row.
- 3D in the background (CSS 3D, no library): 12 gift boxes (6 faces with ribbons and a bow), Christmas trees (two crossed planes) and shiny baubles drift through the room at different depths while they spin; they show through the panels.
- Same switch as before (Billboard theme = Christmas, or &theme=christmas). Turned off on screens set to reduce motion.

## Christmas theme for the price billboard (update 85, DB 1.58)

- Milling Maintenance > Price billboard settings > "Billboard theme": Standard (like the TV) or Christmas. The billboard changes within 15 seconds.
- Christmas: dark green / red night, hand-drawn scribble frames around the panels (drawn in when the page opens), falling snow, blinking string lights, holly, a little tree, a "Merry Christmas" greeting, candy-stripe timer and Mali handwriting font. Original drawings (not the Adobe Stock template, which is licensed artwork).
- Try it without saving: add &theme=christmas to the link. Saved in SYSP_BB.THEME.

## Price billboard settings (update 84, DB 1.57)

- Administration > Milling Maintenance > "Price billboard settings" (needs Edit on Milling Maintenance), per factory:
  - per SKU: Show, Order (1 = first), buying price and / or selling price, and a promotion note (shown as a yellow ribbon on the spotlight and in the ticker);
  - seconds per SKU in the spotlight (4-30);
  - the milling discount promotion on / off;
  - up to 3 running messages (they take turns at the top and run in the ticker).
- Saved in AOIMS_SYSPARAM.SYSP_BB; the billboard follows within 15 seconds. &show=buy / &show=sell on the link still narrows it further.

## Price billboard - moving prices in the TV theme (update 83)

- New page /tv/<branch>/prices?key=<TV key> (no sign-in, the same display key as the TV). Open it from Administration > Milling Maintenance > TV display > "Open the price billboard".
- Spotlight: one SKU every 7 seconds slides in with its picture, buying and selling price in rolling digits, the change from the previous price (up / down, %), and the 30-day trend drawn in. A timer bar shows when the next SKU comes.
- Right: all prices, the spotlight row highlighted. Bottom: a ticker that scrolls all prices. The milling promotion (take-home discount) shows at the top when one is running.
- Refreshes every 15 seconds; a price changed on Pricing Maintenance flashes on the board and takes the spotlight with a "New price" badge.
- &show=buy or &show=sell shows only the buying (ราคารับซื้อ) or selling price; default both. Full screen: button, double-click or F; arrow keys move the spotlight. History from AOILOG_PRICE (no DB change).

## Buy / Sell table column order (update 82)

- Customer Service > Buy / Sell: columns are now Product, Price, Quantity (kg), Sub-total. Tapping a quantity of 0 selects it, so typing 30 gives 30 (not 030).

## Export (FOB) price check (update 81)

- AI > Price analysis: when the latest export price of a SKU is below 65% or above 180% of its home price (millers' report, applied, NABC or AI web), a warning shows the export row, US$/ton and the exchange rate used, and the export price is NOT used as the base of the signals.
- Base source order is now home first: NABC, millers' report, applied, AI web, then export. With fewer than 20 prices, a home source with 2+ prices is used before the export price.
- First guess of the export row: a whole-grain SKU never takes a broken rice row (ปลาย / A1 Super), and the plainest matching row is chosen.
- To fix the jasmine row yourself: Price analysis > Sources > export rows - choose "Hom Mali 100%" for Jasmine rice, and check the USD/THB rate (about 32-33 in Oct 2026).

## Milling Analysis as a dashboard (update 80)

- AI > Milling Analysis > Analysis by period is now a wide dashboard: 8 KPI tiles (orders with a finished / in progress / cancelled bar, paddy -> rice, real yield coloured against expected, QR scan ring, waiting, milling, registration to ready, held).
- Charts: paddy per day (bars) with the real yield line and the expected yield (dashed) - per week for periods over 62 days; where the time goes (queue / milling / hold-finishing / ready-to-closed); rice varieties (paddy share donut, yield vs expected scale, waiting and milling bars, held / cancelled); registrations by hour (busiest hour); top 8 customers by paddy.
- Colours: green = yield within 0.5 pt of expected, amber = up to 2 pt below, red = more. Hover a bar for its numbers. The number tables are still there under "Show the number tables"; CSV export unchanged. Drawn on the server as SVG (no chart library).

## Bran / broke price typed by hand on the milling order - super user (update 79, DB 1.56)

- Same right as update 78: Administrator, or a role with **Approve** on Customer Service.
- Customer Service > Milling: new boxes **Bran price** and **Broke rice price** (THB/kg). Blank = branch price (shown in grey, follows the variety). A typed price needs a reason; Review shows the charge at that price.
- Update Milling Status > order details > Edit details: the same two boxes while the quantities can be changed. Clear them to go back to the branch price. Changing only the price keeps the queue and receive time.
- The take-home selling order line uses the typed price (UNIT_PRICE) and keeps the branch price (LIST_PRICE); the details show "Price set by hand ... by <user>: <reason>".

## Price typed by hand on a buy / sell order - super user (update 78, DB 1.55)

- Who: the Administrator, or a role given **Approve** on Customer Service (SV_SERVICE) in User Authorization. Everyone else sees the branch price only (the server refuses a changed price: 403 / "No right to change the price").
- Where: Customer Service > Buy / Sell - the price cell of each SKU is a box (branch price filled in). A changed price is highlighted and needs a **reason**.
- Later: Buy / Sell order list > **Change price** on Open / Prepared / Unpaid orders (not take-home orders of a milling order). Amounts are recalculated; the reason is required.
- Range 0.01 - 1,000 THB/kg. The order keeps the branch price (LIST_PRICE) per line and PRICE_OVR_FLG / USER / DATE / REASON on the header; the list shows "Price set by <user>: <reason>".

## Market prices found on the web by AI; white paddy row fix (update 77)

* **AI > Price analysis > Market prices found on the web by AI**: once a day (and with "Search prices now") an AI that
  searches the web finds today's market price of every traded SKU in the mill's area (AOI_AI_PRICE_REGION, default
  Khon Kaen / Isan): THB/kg low-high, the date and the source link. Gemini with Google Search when
  `AOI_GEMINI_API_KEY` is set (Google AI Studio; model AOI_GEMINI_MODEL, default gemini-2.5-flash), else Claude with web
  search through the Ask AI key `AOI_AI_API_KEY`. A value needs a source, a believable THB/kg (per ton / per 100 kg
  are converted) and a recent date. It is drawn as its own line (AIWEB, purple) and goes into Ask AI.
* **Monthly history, 3 years (estimate)**: one request for the monthly averages of every SKU (AIHIST, dashed) so
  every SKU has a trend line at once - an estimate, for the trend only.
* The signals now use the first source with at least 20 prices (unless one is chosen in the settings), so a SKU with
  one applied price and a daily AI price uses the AI price instead of showing nothing.
* Rice millers' report: white paddy (key "ข้าวเปลือกเจ้า") no longer takes the jasmine row "ข้าวเปลือกเจ้าหอมมะลิ..." -
  a row with a grade word the key does not have (หอมมะลิ, หอม, ปทุม, เหนียว) is skipped. Price analysis warns when a
  white / glutinous price is 90% or more of jasmine of the same stage, and when a base price is more than 25% from
  the AI web price. After installing, check Financial > Pricing Maintenance: the white paddy market price changes.
DB 1.54 (AOITS_AIPRICE).

## Logo opens the home page (update 76)

Tapping the AOI logo (or the system name) at the top left of any screen opens the home menu.

## The mill's own trading on Price analysis (update 75)

AI > Price analysis has a new card **The mill's trading in AOI** for the SKU and period chosen: what the mill bought
(customer selling orders) and sold (customer buying orders) - kg, average THB/kg, value, orders and customers, and
the gap to the main market price on the same days; the margin sell - buy per kg, the estimated gross profit, net kg
bought, kg sold per day (30 days) and how many days the stock lasts; a bar per week (month for 3 years) - bought up,
sold down; and plain findings (buying above the market, selling below it, no margin, slow stock). Cancelled orders
are left out. The same figures (6 months) go to Ask AI with the market signals.

## One order per registration, all customers listed, QR picture (update 74)

* Buy / Sell on Customer Service: everything registered together for one customer is **one order** with a line per
  SKU (before: one order per SKU). Prepared receives every line into stock (customer selling) or takes every line
  out of stock and keeps it (customer buying - a "take from" choice per SKU; refused when any SKU is short, nothing is
  kept then); Closed posts the total. Orders registered earlier stay as they are.
* Customer search on Customer Service: with no name typed, the list shows every customer (it scrolls); a typed name
  shows the first 50 matches (it was 8, so names further down the alphabet were missing).
* Milling / Buying-Selling lists with a search: after a status change the list follows the order to the tab it moved
  to; the "close when ..." note names the open buying/selling order and its status (e.g. Unpaid) and links to it.
* The QR picture sent to LINE is now an RGB PNG (it was grey-scale). If the queue card still shows no QR, port 5000 of
  the Codespace must be Public (see update 67).

## Tabs with a search (update 73)

On the Milling Order List and the Buying / Selling Order List, a search jumps to the tab where the order is only right
after the search (or from a return link); tapping another tab afterwards stays on that tab, even with the search
still in the box (it shows 0 there - tap Clear to see all orders of the tab).

## Cancelled milling order: stock Pending maintenance (update 72)

Cancelling a milling order no longer leaves goods kept for the customer: the milled rice and the take-home bran /
broken rice (received by its buying order) become the mill's stock where they are, with the new status **Pending
maintenance** (P) - shown on the Inventory list, not sold until someone checks them and changes the status to
Available (or moves / adjusts them). Cancelling a take-home order after its goods were received does the same for
those goods. start.sh moves stock still kept for orders cancelled before this update. DB 1.52.

## SCADA / AOI 3D switch (update 69)

Both screens have a **SCADA | AOI 3D** switch at the top. Outside full screen it opens the other screen. In full
screen the other view opens inside the current one (the same screen with ?embed=1, without the page header), so the
full screen stays; tap the first tab to come back. Leaving full screen returns to the screen's own view.
Update 70: the 3D view inside SCADA keeps its Reset view / Top view / Auto-rotate buttons; Auto-rotate is
remembered in the browser. Update 71: the 3D full screen fits the screen (no scrolling; the 3D area takes the
rest), also inside SCADA; while SCADA is shown inside the 3D screen, the 3D buttons hide and the title follows the view.

## Take-home goods leave with the rice (update 68)

A customer buying order linked to a milling order (its take-home bran / broken rice, or linked by hand) keeps its
goods in stock after it is Closed (paid) - the card says "still in stock, picked up with milling order #...". They
leave the stock when the milling order is Closed (picked up with the rice) or Cancelled. An order that is not linked
releases its stock at Closed, as before. The income is posted when the buying order is Closed.

## LINE pictures need a public address (update 67)

LINE fetches the QR picture of a queue card / customer card from the app's https address without signing in. In
GitHub Codespaces a port is Private by default (also after it was removed and added again), so LINE gets GitHub's
sign-in page and the card shows an empty space where the QR should be. Fix: Ports tab → port 5000 → Port Visibility →
Public (or set AOI_PUBLIC_URL to a public address). After sending, the server now checks the picture address the way
LINE does and tells the staff when it is blocked.

## 3D plant (update 66)

Automation > SCADA > **3D view** (/automation/scada/3d) draws the plant in 3D from the same live data as the SCADA
(every 2 seconds): silos, conveyors, intake bin, sorter, the mill selector, main motor 1 / 2 with the mill, packer and
AMR, placed by their SCADA column / row and joined by the FEEDS_TO pipes. Colours follow the status; a machine with
a device moves only on fresh telemetry (the motor coupling turns at its output Hz, belts and the AMR move); rice flows
in the pipes of running machines, from the selector only to the motor it points at, and the selector's chute turns to
that motor. Drag to turn, pinch / scroll to zoom, two fingers to move, tap a machine for its details. Commands stay
on the SCADA screen. Own small WebGL code (js/plant3d.js) - no library, works without internet.

## Cancel reason, list tabs, LINE link notice, clearing transactions (update 65)

* Milling Order List: cancelling an order asks for the reason in the same pop-up (required, kept in CANCEL_REASON and
  on the CC status event; shown on the card and in the order details). An approved cancellation request suggests
  its hold reason. "Update delivery details" only opens the fields again - no "order updated" pop-up.
* Buying / Selling Order List: two tabs - Open / Prepared / Unpaid, and Closed / Cancelled (newest first, the
  newest 200). A search finds an order in the other tab.
* When a customer links their LINE account, the staff (Customer Service, order lists, Customers rights) get a notice
  on whatever page they have open (asked every 20 s): name, code, LINE name, how they linked, and "Open customer".
* Start again with clean data, keeping customers and every master:
  ```
  python -m scripts.clear_transactions          # shows what would be deleted
  python -m scripts.clear_transactions --yes    # backs up to backups/ (not sent to GitHub), then deletes
  ```
  It deletes milling and buying/selling orders with their history, QR prints, LINE messages, stock and the ledger,
  and restarts their running numbers (add --machine-data for machine commands, telemetry, meter readings and
  health history). Stop the server first.

## Hardware devices card (update 64)

AI > Hardware devices shows only the devices of the branch you work in (each factory has its own "main motor 1 / 2",
which looked like duplicates) - a line under the cards says how many are in other branches. The mill selector
(ชุดสลับเครื่องสี, motor switching device) is listed too, with the motor it points at; a stopped selector device is a
health warning like the motors.

## Live AI screens (update 63)

Everything on Automation > AI is read from the database and the server itself (orders, prices, the device reports, the
server's disk / memory / CPU) - nothing is demo data unless the server runs with AOI_DB=memory (the yellow banner).
Before, the server health shown was the check saved every 5 minutes (up to 10 minutes old) and a device counted as
connected until 5 minutes after its last report, so a stopped simulator still showed "normal" for a while.
Now:
* the health is checked when the screen asks (kept 10 seconds); the 5-minute check is still saved for the 24-hour chart;
* a device is offline 1 minute after its last report (the gateway reports every second) - the health turns to
  warning and the device card shows offline;
* the AI screen updates itself every 15 seconds (Price analysis 60 s, Milling Analysis 30 s) without reloading: only
  the parts that changed are swapped, the scroll position stays. It pauses while you type, a pop-up is open or a filter
  was changed and not sent yet, and while the tab is hidden;
* the green bar shows the time of the last update; when the server cannot be reached it turns red ("cannot reach the
  server since ...") and the banner shows "No connection".

## Receipt to LINE (update 62)

The receipt pop-up (Print Billing) of customer buying/selling orders has a **Send LINE** button next to Print. It sends the
receipt as a LINE card (Flex Message): logo, AOI Labs, address, receipt title and order type, order numbers, customer, date,
each line (kg x THB/kg = THB) and the total. The text LN_RECEIPT (LINE Message Maintenance) is the card's notification
preview. The logo needs a public https address (AOI_PUBLIC_URL or the Codespaces address); without one the card is sent
without the logo. The button is grey when the customer is not linked to LINE. Each send is saved in AOITS_NOTIFY
(NOTIFY_KIND receipt, ORD_TYPE BY / SL). DB 1.50.

## One broken rice SKU (update 61)

Broken rice is one SKU, **BROKEN (ปลายข้าว)**, for every variety - like bran and husk: one price, one stock, one
row in the Buy / Sell tables, and the take-home broken rice of every milling order. start.sh merges the old
BROKEN_HM / BROKEN_GL: their stock and open orders move to BROKEN, their prices and market mappings are removed
(check the BROKEN price on Pricing Maintenance). Closed orders and history keep the old codes, shown as broken rice.
The milling yield of broken rice is still kept per variety.

## Milling Order List in three groups (update 60)

The list has three tabs: **Queue / In process / Hold** (default), **Finished / Ready for delivery** and **Closed /
cancelled** (newest first). A searched or scanned order opens the tab it is in.

## Milling Analysis in AI (update 58)

Milling Analysis is part of the AI feature: the tile is in Automation (after AI), the screen is
/automation/ai/milling (old links redirect), the AI dashboard has a "Milling Analysis · last 30 days" card (yield
gauge vs expected, orders, waiting / milling time, holds, scanned, yield per variety), and the AI sees these
figures ("Ask AI about the milling" on the analysis screen). Rights stay on the menu AD_MILLANALYSIS.

## Customer Buying / Selling Order (update 56)

- Names from the customer's side: **Customer Selling Order** (BY: the customer sells, the mill buys - Prepared =
  Inventory Inbound) and **Customer Buying Order** (SL: the customer buys, the mill sells).
- A Customer Buying Order can be **linked with a milling order #** of the same customer: on Customer Service (the
  field under the table, type or scan the label) or later with "Link milling order" on the list. The badge
  "Milling #..." opens that milling order. It is only a link: the milling order closes on its own.
- **Inventory Outbound**: Prepared of a Customer Buying Order opens a pop-up - the free stock, take from a location or
  oldest first; the goods are kept for the order (Inventory List) until Closed; Cancelled puts them back.
- Milling Order List: search by customer name (also without spaces / with other tone marks, names offered while
  typing), code or phone.
- A Finished take-away changed to **Delivery** opens the delivery pop-up (address, distance, arrival time): the order
  goes to Ready for Delivery and the customer gets the LINE message with the time.

## Back to the milling order (update 55)

When the take-home selling order of a milling order (bran / broken rice) is closed or cancelled on the
Buying/Selling Order List, a pop-up asks "Back to the milling order now, to close it?" and opens the Milling Order
List on that order. The "From Milling #..." badge on a buying/selling card is also a link to its milling order.

## The day in the LINE messages (update 54)

The order messages have a new parameter **{day}**: วันนี้ / พรุ่งนี้ / เมื่อวาน, otherwise วันที่ DD/MM/YYYY (the day of
the time in the message, compared with the day the message is sent). The default texts use it ("...โดยประมาณพรุ่งนี้
เวลา 10:00"); saved texts that were still the old default are moved to the new one by start.sh; your own texts are
kept - add {day} on LINE Message Maintenance. Drop-downs that ask first (Close, Cancel, Hold ...) let the iPad
drop-down close before the pop-up opens, and scripts / styles are re-checked by the browser after every update.

## The whole card on LINE (update 52)

Print QR (queue) and Print QR card (customer) now send the **whole card** to the customer's LINE as a LINE Flex
Message, not only the QR picture: the customer card with the logo, AOI Labs, "โรงสีข้าว · บัตรลูกค้า", name,
customer code, mobile, the note and the QR; the queue card with MILLING + queue number, address, customer, payment,
receive time, the QR, the order code, phone / e-mail and the date. LINE draws the card (Thai text always right) and
fetches the logo and the QR from the public https address (as before: AOI_PUBLIC_URL or the browser address; the
Codespace port must be Public). The message text is the notification preview. Without an https address the text is
sent alone, as before.

## Mill selector turns by itself (update 51)

ON for the main motor the mill selector does not point at now **turns the selector first** (when the selector has
its own device: remote control, key, online), then the motor starts: the Start waits (AFTER_CMD) until the selector
reports it is there, and fails if the selector fails. A selector without a device must still be switched by hand first.
Only while no main motor runs. `bash start.sh sim` now also simulates the selector (it takes about 4 seconds to
turn). A command a gateway took but never answered (gateway stopped) fails after 5 minutes, so it no longer blocks
the selector; the inverter's live value wins over an old "running" status. On the SCADA the arrow of main motor 2
ends in packing (it looked like it went to the AMR).

## AI dashboard and Price analysis (update 50)

**Automation > AI** is a dashboard: a KPI strip (server, queue, paddy expected in 7 days, price signals, alerts, API
calls), gauges and a 24-hour line for disk / memory / CPU, API traffic bars and calls per hour, LINE status, device
tiles, the forecast chart, price-signal cards with sparklines, price-advice cards and the supply index.

**Automation > AI > Price analysis** puts every price source of a product on one chart (THB/kg):
NABC farm prices, the rice millers' report, the **rice exporters' weekly FOB prices**
(`AOI_EXPORT_URL`, default http://www.thairiceexporters.or.th/price.htm, US$/ton x the exchange rate), the applied
market price and your own buying / selling prices. On the base source it works out, like a stock chart: moving
averages (7 / 30 days), Bollinger bands, RSI 14, support / resistance, golden / death crosses (B / S on the chart), a
score (strong buy .. strong sell) with the reasons, the buy point and sell point, and for the stock on hand the cost
(average buying price of 90 days, or the price you type), profit / loss, **take profit** and **stop loss** (8 % / 5 %,
set on the screen). "Ask AI" explains it (the figures are part of what the AI sees). The exporters' page has no API:
the server reads the table every day with the other market prices; "Import" takes a saved copy of the page (HTML or
PDF) if the page cannot be downloaded. Set the exchange rate (THB per US$) once on Settings (or `AOI_USD_THB`).
Signals are statistics on past prices, not a promise: prices still change only on Pricing Maintenance.

## API, LINE and hardware monitoring (update 49)

The Server health card also shows:

- **API (last hour)** per area - app screens, device API (machines), LINE webhook, public (TV, QR pictures): calls,
  4xx, 5xx, slow (> 2 s), average / max ms, and device calls with a wrong key. Counted per hour in `AOITS_MONITOR`
  (3 days). Findings: server errors 1 / 10 per hour, slow 10 / 50, wrong device keys 20 / 200.
- **LINE interface**: token and channel secret set, the token checked with LINE every 30 minutes (refused = critical),
  the last call from LINE, the last message sent, messages refused / waiting in 24 h.
- **Hardware devices**: every machine in use with remote control and every meter with a key - online / offline / no
  key, live values, last report, failed or expired commands and faults in 24 h (warning when any).

The same findings give the red "!" on the menu and are part of what the AI sees.

## Customer Registration

- The name must not be registered yet (case and extra spaces ignored). The screen checks it before saving and
  shows a pop-up with the details to confirm; the server checks again.
- After a new registration the system asks whether to queue the customer for milling now.
- **Delete**: refused while the customer has an open order. With no orders the record is removed; with past orders
  it is hidden (`CUST_STATUS` D) so the accounts and the analysis keep it, the LINE link is cleared and the name can
  be registered again.

Administration pages with three or more sections have a **quick jump** bar at the top (sticky, highlights the
section on screen, "Top" goes back up).

## Investment & Break-even (draft, update 27)

Financial > **Investment & Break-even** (FN_INVEST, `/finance/investment`), per factory, three tabs:

- **Project investment**: project settings (loan amount, interest %, years; business mix = % of paddy milled as a
  service, % of the service by-products the mill keeps, variety for the per-kg figures) and the investment items
  (category, amount, purchase date, useful life, salvage value, own funds or loan). Straight-line depreciation; land
  and working capital are not depreciated. Loan repayment table (equal yearly payments). "Load sample project" fills
  a factory that has no items, for review.
- **Budget**: yearly budget per category (income; expense fixed or variable), "Fill labour & electricity from
  Milling Maintenance", "Copy from last year", and budget vs actual per category and per month. Actual figures come
  from Account: milling orders = milling fee, selling orders = sales, buying orders = purchase, `EL-` postings =
  electricity; manual entries now have an optional budget category (`ACC_CAT`).
- **Break-even point**: fixed cost per month (depreciation + year-1 loan interest + fixed budget lines / 12),
  revenue and variable cost per kg paddy (from the profit check on Pricing), contribution per kg, break-even kg per
  month and per day, capacity needed, margin of safety, profit per month/year, ROI, payback and a 10-year cash flow;
  chart of revenue against total cost with hover values.

## Market price history

Financial > Pricing Maintenance has two tabs: **Price Maintenance** (the profit check and the SKU prices) and
**Market Price** (the market sources, the mapping and a graph of every SKU's market price over 3, 6, 12 or 36
months, with SKU selection, hover/tap values and a summary table). The NABC API keeps daily prices from January
2025: "Download price history" (and the daily job, once per product) reads all of them. Association report SKUs use
the reports kept by the system, plus the older reports its page still lists.

## Main milling motor: ON/OFF, speed and live values (updates 29-30)

Hardware Control shows the **main milling motor** first (F1-MOTOR / F2-MOTOR: Mitsubishi SUPER LINE SF-J, 20 HP / 15 kW,
4 pole, 380 V 50 Hz, 30 A, 1450 rpm): **ON / OFF**, **speed** (30-50 Hz, slider + number; ON starts at the last speed
set), **Reset fault**, and the inverter's live values every 2 seconds (output Hz, current A, rpm, speed set, fault,
current above the rated 30 A) with two small charts of the last 10 minutes. The mill never runs in reverse: there is
no reverse command, and the gateway never writes the reverse-run signal. The sample machines (husker, whitener ...)
are kept but "not in use".

**Test without hardware (virtual inverter):**
1. Start the app (`bash start.sh`), open Hardware Control > Machine setup > **New key** for F2-MOTOR and copy the key.
2. In a second terminal:
   `python3 scripts/aoi_gateway.py --machine F2-MOTOR --key <key> --simulate`
   (the gateway starts the virtual inverter `scripts/vfd_sim.py` and links it to the app; in Codespaces the app is
   at http://127.0.0.1:5000, the default).
3. On Hardware Control: ON, change the speed, OFF. The motor ramps up and down in 5 seconds.
4. Type in the gateway terminal to test the alarms: `load 120` (motor overload, E.THM after a while), `jam`
   (overcurrent trip E.OC2), `clear`, `fault`, `status`. Then **Reset fault** on the screen.
5. Safety checks: stop the app while the motor runs - the gateway stops the motor after 30 seconds; stop the
   gateway - the virtual inverter stops by itself after 10 seconds without communication (E.SER).

**All motors at once (update 45) - no keys to copy:** `bash start.sh sim` starts the app AND simulates every machine in
use with remote control (main motor 1 and 2): `scripts/sim_all.py` gives each a device key straight in the database
(kept in `.gateways.local.json`, private, not in git, reused next time) and runs one gateway for all. Or, with the app
already running: `python3 scripts/sim_all.py` in a second terminal. Test commands there: `1 load 120`, `2 jam`,
`1 clear`, `2 fault`, `status`. A machine whose key belongs to a real device that is online is left alone. (Needs
MongoDB - not `start.sh demo`.)

**One gateway for several machines:** `python3 scripts/aoi_gateway.py --config pi.json` - one Raspberry Pi, both
inverters on the same RS-485 bus with station numbers 1 and 2. `python3 scripts/sim_all.py --export pi.json` writes that
file with the keys; copy it to the Pi (keep it private), check the url, port and station numbers.

**Later, the real inverter:** the same gateway on a Raspberry Pi with a USB-RS485 adapter:
`pip install pyserial` then `--modbus rtu:/dev/ttyUSB0:19200:E:1` instead of `--simulate`. The register map (REG in
`scripts/aoi_gateway.py`) follows the Mitsubishi Modbus map: check it against the inverter's manual, and set the
inverter for Modbus RTU, its station number, reverse rotation prevention (Pr.78 = 1) and a communication check time.
The emergency stop, the motor overload relay and the local/remote switch stay hard-wired; the app never replaces them.
Device API for any other device: `POST /api/v1/machines/<id>/telemetry` (see `app/controllers/device_api.py`).

## Two main motors and the mill selector (update 43)

Main motor 1 and main motor 2 are both in use, with the **mill selector** (ชุดสลับเครื่องสี, `F?-SELECT`) between them:
inbound -> selector -> motor 1 or motor 2 -> packing. **Only one main motor runs at a time**: ON is refused while the
other one runs (or is starting), and only the motor the selector points at can start. The selector can be switched
only while both motors are stopped - on the SCADA (tap the selector: "Switch to ...") or on Hardware Control. Without
its own device it is switched **by hand**: move the mechanical switch, then confirm in the app. With a device later
(remote control + key), the app sends `SELECT` (value = the motor's machine ID) and the position changes when the device
confirms; the device can also report its sensor as `"position": "F2-MOTOR2"` in the telemetry. The motors have no day /
night shift any more. Keep an electrical interlock in the panel too: the app's rule cannot stop a start at the inverter.
Hardware Control has quick links (each machine, commands, history, Machine setup) like the Administration pages.

## SCADA and the plant plan (updates 31, 34)

Update 34: the control-room design Tim approved (deep navy circuit-board background, glowing machine tiles on lit platforms,
glowing flow links, details panel with a speed gauge, monitors for output Hz, motor current and alarms). Fonts Chakra Petch /
IBM Plex Sans Thai come from Google Fonts (allowed in the security policy); without internet the system font is used.
Packing now feeds the AMR (Tim's updated plan).


Automation > **SCADA** (`/automation/scada`, Admin / Manager / Operator) draws the plant as Tim planned it, per factory:
Silo 1-2 -> Conveyor in 1-2 -> Milling inbound (queue) <- Sorting; Milling inbound -> Main motor 1 (day shift) and
Main motor 2 (night shift) -> Packing; Inventory storage/retrieval (AMR). Only **main motor 1 is in use**; the others are
planned and drawn dashed ("Disabled"). It refreshes every 2 seconds: state of each machine (colour only for state:
green running, red fault blinking, grey idle / no data), arrows that move where material flows, the main motor's Hz,
A and rpm with a speed bar, the current shift (day 06:00-18:00), plant figures (machines running, main motor, queue,
paddy today, energy today, alarms) and the alarms of the last 24 hours. Tap a machine for details; machines in use
can be switched ON/OFF, set to a speed or reset there. "Full screen" for the TV in the control room.
Each machine's place (SCADA column 0-5, row 0-3), the machines it feeds and its shift are set in Hardware Control >
Machine setup; turning on "In use" there adds it to Hardware Control. The sample machines of update 9 (husker,
whitener, polisher, grader) are removed when nobody set them up.


**Full screen (update 40):** the ON / OFF confirmation and the camera scanner now show inside full screen, and ON, OFF,
speed and Reset are sent without reloading the page, so the SCADA stays in full screen; a short message at the top shows
the answer.

## Automation and devices

The Automation screens work without any hardware: operators set a machine's status by hand and type
meter readings. To connect real machines (a PLC or a small computer next to the machine) and smart
meters later, they talk to the **device API** with a key issued on the screen (shown once, stored hashed):

| Call | Purpose |
|---|---|
| `POST /api/v1/machines/<ID>/status` `{"status": "R"}` | report the status (R running, I idle, F fault, M maintenance, O offline) |
| `GET /api/v1/machines/<ID>/commands` | fetch start/stop work (call every few seconds; it also marks the device as connected) |
| `POST /api/v1/commands/<CMD_ID>/ack` `{"ok": true}` | report the command result |
| `POST /api/v1/meters/<ID>/readings` `{"kwh": 12345.6}` | send a meter reading (cumulative kWh) |

Every call sends the header `X-Device-Key: <key>`. Try it without hardware:

```bash
python3 scripts/device_sim.py machine F2-HUSK <key>      # a pretend machine: reports status, carries out start/stop
python3 scripts/device_sim.py meter F2-MAIN <key>        # a pretend smart meter: a reading every 30 seconds
```

Start/stop is only offered for a machine with *Allow remote start/stop* ticked, a key, and a device
that called in during the last 5 minutes; it needs the Approve right and asks for confirmation.
A command not picked up within 2 minutes expires and never runs late. The device itself must keep
its own safety interlocks and emergency stop: the system only asks it to start or stop.

**Ask the system** (AI screen) needs an AI service key: put `AOI_AI_API_KEY=...` in `.env` and restart.
Only totals of the branch are sent (no customer names or phone numbers); each user can ask 20
questions an hour. Forecasts, price advice and alerts work without a key: they are worked out from
the branch's own data.

## Before real use

- Change every sample password, and set `AOI_SEED_PASSWORD` before seeding a new database.
- Give the User Maintenance and Role Authorization rights to administrators only: whoever can edit
  roles can grant any permission.
- Set `AOI_COOKIE_SECURE=1` when the site is served over HTTPS only, and keep `.env` out of Git.
- Run it behind a production web server (for example `gunicorn`), not `python run.py`.
- Set the real electricity rate on Electricity (the 4.5 THB/kWh in new databases is a sample), and keep
  `AOI_AI_API_KEY` secret (only in `.env`, never in Git or in the chat).
- Put the mill's own address, phone and email for the label in `.env`
  (`AOI_LABEL_ADDRESS_EN`, `AOI_LABEL_ADDRESS_TH`, `AOI_LABEL_TEL`, `AOI_LABEL_EMAIL`).
