"""Builds the Fuse Fabrication Partial Packing List PDF (same layout as the JobBOSS2 packing list)."""
import io
import os
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(HERE, "packing_logo.png")
PAGE_W, PAGE_H = 612.0, 792.0
ORANGE_RULE = 0.0

TERMS = [
    'TERMS AND CONDITIONS:',
    'All new customers’ terms are C.O.D. for the first order. After a business relationship has been established, the following terms apply to each',
    'transaction and are deemed accepted by the Customer upon execution of each purchase order:',
    '1. Unless expressly stated otherwise, before any contract shall be considered binding upon the parties thereto, Customer must provide Fuse',
    "Fabrication with a written purchase order that references the specific quote number and is signed by Customer's authorized representative.",
    '2. CHANGE ORDERS:',
    '- Any modifications to the original quote shall be reviewed and a written change order issued before it will be completed and changed',
    'from that stated.',
    '- WORK SCHEDULED HOURS AND BACKCHARGES: If any customer delays should arise;',
    'Fuse Fab may request Change Order at Labor and Equipment rate.',
    '- OTHER DELAYS Including; acts of nature and acts of government.',
    'Fuse Fab may in good faith requests reimbursement for cost of; Labor and Equipment rate.',
    '3. Prices: All prices quoted DO NOT INCLUDE sales, use, excise or other similar required taxes, and purchaser shall pay all such taxes if',
    'applicable.',
    '4. All quotes and pricing is good for 5 days from the date of quote. DUE TO SURGE OF MATERIAL PRICING WE ARE NO LONGER',
    'HONORING PRICES AFTER 5 DAYS FROM DATE OF QUOTE.',
    'ORDER DELIVERY DATES VARY DUE TO UNDETERMINED RECEIVING DATES OF RAW MATERIALS FOR MANUFACTURING.',
    '5. By default, payment shall generally be cash on delivery (COD). 30% down is required for Customers with approved terms and remaining',
    'balance is due within 30 days of the invoice date. If the account is not paid in full within the aforementioned time frame, then Customer',
    'agrees to pay a finance charge of 1.5% per month on any outstanding balances.',
    '6. If Customer fails to pay any invoice when it is due, in addition to the amounts payable there under including any finance charge as set forth',
    "in paragraph 5, Customer agrees to promptly reimburse Fuse Fabrication's collection costs, including reasonable attorney's fees. Further, the",
    'parties agree that the prevailing party to any litigation arising out of or relating to any dispute or claim between the Fuse Fabrication and',
    'Customer shall be entitled to recover its reasonable attorney’s fees incurred at all levels of dispute resolution, including pre-suit demands,',
    'litigation, mediation, and appeals, and any and all other costs incurred by such prevailing party as a result of such proceedings. Venue for',
    'any such litigation shall be exclusively in the state courts of Polk County, Florida, and the parties hereby waive any objection to personal',
    'jurisdiction therein.',
    '7. Fuse Fabrication hereby disclaims any applicable implied warranties, including the implied warranty of merchant-ability and the implied',
    'warranty of fitness for a particular purpose. Customer understanding and agrees that said warranties are hereby disclaimed.',
]

REMIT = ["Remit to:", "PO Box 6441", "Lakeland, FL 33807", "United States", "Phone: 863-225-5698"]


def _y(top, size):
    """pdf baseline for text whose top (measured from page top) is `top`."""
    return PAGE_H - (top + 0.79 * size)


def _wrap(text, font, size, width, sw):
    out = []
    for para in str(text).replace("\r", "").split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            t = (cur + " " + w) if cur else w
            if sw(t, font, size) <= width or not cur:
                cur = t
            else:
                out.append(cur)
                cur = w
        out.append(cur)
    while len(out) > 1 and not out[-1].strip():
        out.pop()
    return out


LINE_PITCH = 10.3
ROW_PAD = 4.1
CONT_TOP = 55.4          # first line item row on page 2 and later
CONT_LAST = 700.0        # lowest line top on later pages (signature lines sit below)


def layout(items, sw, note=""):
    """Flow every line item's description down the pages like JobBOSS2 does.
    Returns pages: a list of pages, each a list of (top, kind, payload)."""
    pages = [[], []]          # page 1 is the header and terms only; line items start on page 2
    top, last = CONT_TOP, CONT_LAST
    for it in items:
        lines = _wrap(it.get("description", "") or "", "Helvetica", 8.613, 180, sw) or [""]
        for k, line in enumerate(lines):
            if top > last:
                pages.append([])
                top, last = CONT_TOP, CONT_LAST
            if k == 0:
                pages[-1].append((top, "row", it))
            if line:
                pages[-1].append((top, "desc", line))
            top += LINE_PITCH
        top += ROW_PAD
    if note.strip():                       # one note for the whole packing list, under the last line item
        top += 6.0
        for line in _wrap(note, "Helvetica", 8.613, 560, sw):
            if top > last:
                pages.append([])
                top, last = CONT_TOP, CONT_LAST
            if line:
                pages[-1].append((top, "note", line))
            top += LINE_PITCH
    return pages


def build(d):
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase.pdfmetrics import stringWidth as sw
    from reportlab.lib.utils import ImageReader

    now = datetime.datetime.now()
    stamp = now.strftime("%m/%d/%Y ") + str(int(now.strftime("%I"))) + now.strftime(":%M:%S %p")

    f = lambda k: str(d.get(k, "") or "").strip()
    items = [i for i in (d.get("items") or []) if isinstance(i, dict)] or [{}]
    pages = layout(items, sw, str(d.get("note", "") or ""))
    total_pages = max(2, len(pages))
    while len(pages) < total_pages:
        pages.append([])

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    c.setTitle("Packing List " + f("shipno"))
    c.setAuthor("Fuse Fabrication, LLC")

    def txt(x, top, s, font="Helvetica", size=8.613, align="l"):
        c.setFont(font, size)
        y = _y(top, size)
        if align == "r":
            c.drawRightString(x, y, s)
        elif align == "c":
            c.drawCentredString(x, y, s)
        else:
            c.drawString(x, y, s)

    def footer(n):
        txt(18.29, 765.4, "Report Generated:  " + stamp, size=7.7)
        txt(591.2, 761.8, "Page %d of %d" % (n, total_pages), size=7.7, align="r")

    def col_header(shift):
        t = lambda v: v - shift
        txt(62.97, t(689.6), "-" * 30, "Helvetica-Bold", 7.752)
        txt(142.6, t(689.6), "Quantity", "Helvetica-Bold", 7.752)
        txt(176.2, t(689.6), "-" * 30, "Helvetica-Bold", 7.752)
        txt(536.7, t(696.8), "Job", "Helvetica-Bold", 7.752)
        c.setLineWidth(0.7)
        for x, label, size in ((18.29, "Item", 7.752), (83.77, "Open", 7.6), (122.47, "Shipped", 7.752),
                               (168.81, "Back Ord", 7.752), (226.41, "Canceled", 7.752), (263.09, "Unit", 7.752),
                               (291.89, "Description", 7.752), (479.08, "Revision", 7.6), (536.69, "Number", 7.752)):
            txt(x, t(711.2), label, "Helvetica-Bold", size)
            wd = sw(label, "Helvetica-Bold", size)
            yy = PAGE_H - t(718.27)
            c.line(x, yy, x + wd, yy)

    def draw_ops(ops):
        for top, kind, p in ops:
            if kind == "desc":
                txt(291.92, top, p)
            elif kind == "note":
                txt(18.32, top, p)
            else:
                g = lambda k: str(p.get(k, "") or "").strip()
                txt(18.32, top, g("item"))
                for x_right, key in ((96.2, "open"), (153.8, "shipped"), (204.2, "backord"), (261.9, "canceled")):
                    txt(x_right, top, g(key), align="r")
                txt(263.12, top, g("unit"))
                txt(479.16, top, g("revision"))
                txt(529.52, top, g("jobnum"))

    # ------------------------------------------------------------------ page 1
    if os.path.exists(LOGO):
        c.drawImage(ImageReader(LOGO), 18, PAGE_H - 140.4, 108, 108, mask="auto")
    txt(306, 34.6, "Fuse Fabrication, LLC", "Helvetica-Bold", 13.398, "c")
    for i, line in enumerate(REMIT):
        txt(306, 55.4 + 10.3 * i, line, align="c")
    txt(306, 142.4, "Packing List", "Helvetica-BoldOblique", 12.058, "c")

    for x_lab, x_val, lab in ((39.4, 61.5, "Bill"), (322.0, 349.5, "Ship")):
        key = "billto" if lab == "Bill" else "shipto"
        lines = [l.strip() for l in f(key).split("\n") if l.strip()][:5]
        txt(x_lab, 185.0, lab, "Helvetica-Bold", 8.613)
        txt(x_lab + 0.1 + (5 if lab == "Ship" else 0), 199.4, "To:", "Helvetica-Bold", 8.613)
        for t_, l in zip([185.0, 199.4, 209.7, 220.0, 230.3], lines):
            txt(x_val, t_, l)

    c.setFillColorRGB(0, 0, 0)
    c.rect(35.6, PAGE_H - 366.8, 544.0, 3.2, stroke=0, fill=1)
    c.rect(579.6, PAGE_H - 366.8, 3.2, 100.8, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setLineWidth(0.69)
    c.rect(32.4, PAGE_H - 363.6, 547.2, 100.8, stroke=1, fill=1)
    c.setFillColorRGB(0, 0, 0)
    left = (("Shipment No:", "shipno"), ("Shipment Date:", "shipdate"), ("Ship Via:", "shipvia"), ("Terms:", "terms"))
    right = (("Customer Contact:", "contact"), ("Phone:", "phone"), ("PO Number:", "ponum"),
             ("Order Number:", "ordernum"), ("Order Date:", "orderdate"))
    for i, (lab, key) in enumerate(left):
        top = 278.5 + 14.4 * i
        txt(145.3, top, lab, "Helvetica-Bold", 7.752, "r")
        txt(155.12, top + 0.1, f(key))
    for i, (lab, key) in enumerate(right):
        top = 278.5 + 14.4 * i
        txt(397.5, top, lab, "Helvetica-Bold", 7.752, "r")
        txt(407.12, top + 0.1, f(key))

    for i, line in enumerate(TERMS):
        txt(306, 379.4 + 10.3 * i, line, align="c")

    footer(1)
    c.showPage()

    # ------------------------------------------------------------------ continuation pages
    for n in range(2, total_pages + 1):
        col_header(670.3)
        draw_ops(pages[n - 1])
        if n == total_pages:
            cust = ([l.strip() for l in f("shipto").split("\n") if l.strip()] or [""])[0]
            for x in (25.52, 349.52):
                txt(x, 714.2, "_" * 40)
            txt(25.52, 728.6, "Packing Clerk's Signature")
            txt(25.52, 743.0, "Fuse Fabrication, LLC")
            txt(349.52, 728.6, "Received In Good Order By")
            txt(349.52, 743.0, cust)
        footer(n)
        c.showPage()
    c.save()
    return buf.getvalue()
