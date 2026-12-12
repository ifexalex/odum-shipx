# China Office Staff Handbook

As **China Office Staff**, you manage cargo intake at origin—creating containers, capturing customer packing lists, importing manifests, updating origin/transit statuses, and assisting Nigeria with CBM measurement disputes and missing-item checks.

---

## 1. Your Daily Starting Point: Work Queue

When you sign in, ShipX opens your **Work queue** (`/work-queue`). It surfaces items requiring immediate origin action:

- **Draft or Rejected Packing Lists** waiting for completion or corrections.
- **Unverified Manifests** requiring follow-up.
- **Escalated CBM Disputes** sent back by Nigeria for measurement verification.
- **Missing Item Loading Checks** flagged after arrival in Nigeria.

---

## 2. Managing Containers

Open **Containers** from the sidebar:

1. Click **New container** to register a new shipment container.
2. Enter the container number, container size/capacity, vessel name, voyage number, and estimated departure/arrival dates.
3. Keep the container status updated as it progresses through origin milestones (`loading → loaded → in_transit`).
4. Upload shipping documents (such as the Bill of Lading or export certificates) on the container's **Documents** tab.

> **Note:** Container vendor expenses and Container P&L are restricted to the Finance Team and Tenant Admin and are not shown on China Office views.

---

## 3. Creating & Editing Packing Lists

Open **Packing lists** from the sidebar:

- **Manual Entry:** Click **New packing list**, choose the container and customer, and add each line item (description, quantity, package unit such as carton/bag/bale, actual weight in kg, and measured CBM).
  - ShipX automatically applies your company's minimum billable CBM floor where applicable.
  - Mark any restricted or held items with **On hold** and a hold reason so Nigeria knows before release.
- **Bulk Excel Import:** Click **Import from Excel** to upload a packing list or full container manifest spreadsheet. ShipX validates every row, auto-creates matching customers and packing lists where configured, generates carton tags and tracking codes, and sends new customers a portal invite.
- **Submitting & Editing:** You can edit draft or rejected packing lists. Once approved, packing lists lock to preserve billing integrity.

### Printing & Sharing Origin Documents

From any approved packing list, you can:
- Download the **Packing List PDF** (English or Chinese).
- Download the **Loading Receipt PDF** (bilingual Chinese/English summary for the supplier or customer).
- Share approved documents directly to the customer's WhatsApp using **Share via WhatsApp**.

---

## 4. Handling CBM Disputes & Missing Items

### CBM Disputes (`Coordination → CBM disputes`)
When a customer or Nigeria staff disputes a carton's CBM measurement:
1. Open the dispute to review the original China measurements alongside Nigeria's inspection notes.
2. Verify warehouse intake photos or supplier measurements.
3. Record your findings:
   - Choose **No change** (`resolved_no_change`) if the original China CBM measurement is confirmed accurate.
   - Leave notes for Finance if the measurement was overstated—**only Finance or Tenant Admin** can adjust the invoice price or trigger an overpayment refund.

### Missing Items (`Coordination → Missing items`)
When Nigeria reports an item missing during container offloading:
1. Open the missing-item record.
2. Complete the **China Supply & Loading Check**—confirm whether the carton was received from the supplier, loaded into the container, or left behind in the China warehouse for the next container.
3. Update the status so Nigeria Office Staff and the customer know whether the item is being re-shipped or moving to a refund/claim.
