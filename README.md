# Sammie Tech and Mobile Hub: invoices, receipts and warranties

## Try it on your computer

1. Install Python 3.12 or newer from python.org.
2. Unzip this folder. On Windows, double-click `start.bat`. On Mac or Linux, run `./start.sh`.
3. The window prints a setup address. Open it. The shop name, phone and address are already filled in. Choose an owner passcode.
4. Save the owner login code it shows you. You sign in with that code and your passcode.
5. In Settings, add your logo, bank details and tax rate. In Staff, add each person. The first gets issuer code `ST-01`.

On your own computer, only you can open the app. Customer links, QR codes, phone alerts and AirDrop need it online.

## Put it online

You need a small server with Docker and a domain name pointed at it.

1. Copy the folder to the server.
2. Copy `.env.example` to `.env`. Set `DOMAIN` (for example `receipts.yourdomain.com`) and the `SMTP_` lines.
3. Run `docker compose up -d --build`.
4. Run `docker compose logs app` to see the setup address, then open it.

On another host, set `BASE_URL` to the public https address, keep `DATA_DIR` on a disk that survives restarts, and set
`TRUST_PROXY=1` only if the app is behind a proxy. Run one copy of the app, not several.

Do setup on the server where you will keep using the app. QR codes already printed keep the address they were made with.

## Selling a device

- Every device needs a model, a condition, brand-new or used, and an IMEI or serial number.
- An IMEI must be 15 digits and pass its check digit, which catches most typing mistakes. For a device without a valid IMEI, use the serial number.
- For a used device, enter the battery health percentage. If it is left empty, the receipt says "not recorded".
- The customer signs on the screen. If any detail changes after that, the signature is cleared and they sign again.
- Selling a device that is already on an active receipt shows a warning. If staff continue, you are told and it is logged.
- Warranty: 1 calendar month for brand-new, 14 days for used, counted from the date of purchase. Both can be changed in Settings.
- When a receipt is issued against an invoice, the warranty runs from the date of purchase on the first receipt.

For a return or warranty claim, open Devices and enter the IMEI from the phone in the customer's hand. If there is no record, it is
not the phone you sold. Staff can look up any device by its full number, but only see the customer for their own sales.

## Stock

- Under Stock, staff register each phone with its model, storage, IMEI, serial number, battery health, condition, supplier and price. Accessories need a quantity.
- The page shows how many are left of each model. The date, time and staff name are recorded with every entry.
- **Scan** reads the IMEI or serial number barcode with the camera, from the box or from the phone's *#06# screen. The camera needs the app's https address, or the computer the app runs on. A plugged-in or Bluetooth barcode scanner also works: click the field, then scan.
- Suppliers never appear on receipts.
- On a new receipt, choose the item from stock to fill in its details. It comes off the list when the receipt is issued.
- An item typed by hand also comes off if its IMEI, serial number or accessory name matches. Items that were never registered can still be sold.
- Invoices do not change the stock. The receipt does. Voiding a receipt puts the items back.
- Staff can register and restock. Only the owner can change a price or remove an item, and removing needs a reason.
- A returned phone does not go back by itself after a credit note. Register it again when it is ready to sell.

## Bank accounts

- The owner adds the shop's accounts under Accounts and switches on the ones to use. Changes apply straight away.
- For each transfer or invoice, staff pick from the accounts that are switched on. They cannot type one in or see the others.
- The chosen account prints under Payment details. Cash sales show "Cash". Every alert says which account was used, so you can check that the money arrived.

## Alerts and sending

- **Email:** fill in the `SMTP_` lines in `.env`, restart, then use "Send a test email" in Settings.
- **Phone push:** sign in as owner on your phone, open Alerts, and tap "Turn on alerts on this device". On an iPhone, first use
  Safari's Share menu to add the app to your Home Screen, and open it from there. Signing out turns the alerts off.
- **Webhook:** paste a Slack, Discord, Zapier or Make address into Settings.
- Failed emails, push alerts and webhooks are retried for about 17 hours.
- **Share PDF** opens the phone's own share sheet with the file, for AirDrop, WhatsApp or Mail. It appears on devices that support it.
- **WhatsApp** and **Gmail** open a ready-written message with a link to the PDF. **Email the PDF** attaches the file.

## How records are protected

- Login codes and PINs are stored only as salted scrypt hashes. A lost code is replaced, never looked up.
- An issued document or device record cannot be edited or deleted. The database itself refuses it. Mistakes are voided or credited, with a reason.
- Every document and audit entry is chained to the one before it with a secret key. "Check for tampering" in the audit log
  finds records, device details, signatures or PDFs changed directly in the database. Removing the newest records together
  with their audit entries is the one change it cannot see, so keep dated backups.
- Each document keeps the shop details and warranty terms it was issued with. Later changes do not alter it.
- Anyone with a document's share link can open its PDF. The QR check page hides most of the customer's name and IMEI.

## Looking after it

| Task | Command |
|---|---|
| Back up while running | `python manage.py backup desk-backup.db` |
| Locked out as owner | Double-click `owner-login.bat` on Windows, or `python manage.py owner-login` |
| Check every record | `python manage.py check` |
| Run the tests | `python -m unittest discover tests` |

With `start.sh` or `start.bat`, use the Python inside `.venv`. With Docker, put `docker compose exec app` in front, and save
backups under `/data`. To restore, stop the app, delete `desk.db-wal` and `desk.db-shm` from the data folder, and put the
backup there as `desk.db`. `secret.key` and `push.key` in the same folder must stay with it. Keep a private copy: without
`secret.key`, login codes and the tampering check stop working.

If you already used the earlier version, copy its `data` folder into this one before starting. Old documents keep their old numbers.

## Not included

- Different tax rates on one document, discounts, and tax-inclusive prices.
- Submission to a tax authority's e-invoicing system. Ask your accountant whether your business must use one.

The Montserrat font is included under the SIL Open Font License (`desk/fonts/OFL.txt`).

## Security

- **Sign-in:** 10 wrong tries from one connection, or 5 on one account, pause sign-in for 15 minutes. Easy PINs and passcodes are refused. Everyone signs in again after 12 idle hours or 14 days.
- **Rate limits** (`desk/limits.py`): 300 requests and 90 changes a minute per person, 40 PDFs a minute, 60 customer emails an hour, and 240 requests a minute for each connection that is not signed in. Counters are held in memory, so run one process only.
- **Behind a host that uses Cloudflare, such as Render:** set `TRUST_PROXY=1` and `CLIENT_IP_HEADER=cf-connecting-ip`, or everyone shares one limit. Leave both unset when nothing sits in front of the app.
- **Known and handled:** the installed Starlette has published flaws in its file serving on Windows (CVE-2026-152758) and route matching (CVE-2026-155940). The app refuses the addresses they rely on. Move to 1.11.2 or later once the tests have been run against it.
