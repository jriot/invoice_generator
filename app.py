from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, send_file, abort
)
import sqlite3
import os
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from io import BytesIO

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

app = Flask(__name__)
app.secret_key = "change-this-secret-key"

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATABASE = os.path.join(BASE_DIR, "invoice_generator.db")

VAT_RATE = Decimal("0.16")


# ---------------- DATABASE ----------------

def get_db():
    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    db = get_db()

    db.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_number TEXT UNIQUE,
            customer_name TEXT NOT NULL,
            customer_email TEXT,
            customer_phone TEXT,
            customer_address TEXT,
            invoice_date TEXT,
            due_date TEXT,
            notes TEXT,
            subtotal REAL,
            vat REAL,
            total REAL,
            created_at TEXT
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_id INTEGER,
            description TEXT,
            quantity REAL,
            unit_price REAL,
            amount REAL,
            FOREIGN KEY(invoice_id) REFERENCES invoices(id)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY,
            business_name TEXT,
            business_email TEXT,
            business_phone TEXT,
            business_address TEXT,
            business_pin TEXT
        )
    """)

    settings = db.execute(
        "SELECT id FROM settings WHERE id = 1"
    ).fetchone()

    if not settings:
        db.execute("""
            INSERT INTO settings (
                id, business_name, business_email,
                business_phone, business_address, business_pin
            )
            VALUES (1, 'My Business', '', '', '', '')
        """)

    db.commit()
    db.close()


def money(value):
    return Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )


def get_settings():
    db = get_db()
    settings = db.execute(
        "SELECT * FROM settings WHERE id = 1"
    ).fetchone()
    db.close()
    return settings


@app.context_processor
def inject_business():
    return {"business": get_settings()}


# ---------------- INVOICE CALCULATIONS ----------------

def calculate_invoice(form):
    descriptions = form.getlist("description[]")
    quantities = form.getlist("quantity[]")
    prices = form.getlist("unit_price[]")

    items = []
    subtotal = Decimal("0.00")

    for description, quantity, price in zip(
        descriptions, quantities, prices
    ):
        description = description.strip()

        if not description:
            continue

        try:
            qty = Decimal(quantity)
            unit_price = Decimal(price)

            if not qty.is_finite() or not unit_price.is_finite():
                raise ValueError()

            if qty <= 0 or unit_price < 0:
                raise ValueError()

        except Exception:
            raise ValueError(
                "Please enter valid quantities and prices."
            )

        amount = money(qty * unit_price)
        subtotal += amount

        items.append({
            "description": description,
            "quantity": qty,
            "unit_price": unit_price,
            "amount": amount
        })

    if not items:
        raise ValueError("Add at least one invoice item.")

    subtotal = money(subtotal)
    vat = money(subtotal * VAT_RATE)
    total = money(subtotal + vat)

    return items, subtotal, vat, total


def save_items(db, invoice_id, items):
    db.execute(
        "DELETE FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,)
    )

    for item in items:
        db.execute("""
            INSERT INTO invoice_items (
                invoice_id, description,
                quantity, unit_price, amount
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            invoice_id,
            item["description"],
            float(item["quantity"]),
            float(item["unit_price"]),
            float(item["amount"])
        ))


# ---------------- DASHBOARD ----------------

@app.route("/")
def index():
    db = get_db()

    invoice_count = db.execute(
        "SELECT COUNT(*) FROM invoices"
    ).fetchone()[0]

    total_invoiced = db.execute(
        "SELECT COALESCE(SUM(total), 0) FROM invoices"
    ).fetchone()[0]

    recent_invoices = db.execute("""
        SELECT * FROM invoices
        ORDER BY id DESC LIMIT 5
    """).fetchall()

    db.close()

    return render_template(
        "index.html",
        invoice_count=invoice_count,
        total_invoiced=total_invoiced,
        recent_invoices=recent_invoices
    )


# ---------------- INVOICE HISTORY ----------------

@app.route("/invoices")
def invoice_history():
    search = request.args.get("search", "").strip()

    db = get_db()

    invoices = db.execute("""
        SELECT * FROM invoices
        WHERE customer_name LIKE ?
        OR invoice_number LIKE ?
        ORDER BY id DESC
    """, (
        f"%{search}%",
        f"%{search}%"
    )).fetchall()

    db.close()

    return render_template(
        "invoice_history.html",
        invoices=invoices,
        search=search
    )


# ---------------- CREATE INVOICE ----------------

@app.route("/invoice/new", methods=["GET", "POST"])
def new_invoice():
    if request.method == "POST":
        customer_name = request.form.get(
            "customer_name", ""
        ).strip()

        if not customer_name:
            flash("Customer name is required.", "error")
            return redirect(url_for("new_invoice"))

        try:
            items, subtotal, vat, total = calculate_invoice(
                request.form
            )
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("new_invoice"))

        db = get_db()

        invoice_number = "INV-" + datetime.now().strftime(
            "%Y%m%d%H%M%S%f"
        )

        cursor = db.execute("""
            INSERT INTO invoices (
                invoice_number, customer_name,
                customer_email, customer_phone,
                customer_address, invoice_date,
                due_date, notes, subtotal, vat,
                total, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            invoice_number,
            customer_name,
            request.form.get("customer_email", ""),
            request.form.get("customer_phone", ""),
            request.form.get("customer_address", ""),
            request.form.get("invoice_date", ""),
            request.form.get("due_date", ""),
            request.form.get("notes", ""),
            float(subtotal),
            float(vat),
            float(total),
            datetime.now().isoformat()
        ))

        invoice_id = cursor.lastrowid
        save_items(db, invoice_id, items)

        db.commit()
        db.close()

        flash("Invoice created successfully!", "success")

        return redirect(
            url_for("invoice_detail", invoice_id=invoice_id)
        )

    return render_template("invoice_form.html")


# ---------------- VIEW INVOICE ----------------

@app.route("/invoice/<int:invoice_id>")
def invoice_detail(invoice_id):
    db = get_db()

    invoice = db.execute(
        "SELECT * FROM invoices WHERE id = ?",
        (invoice_id,)
    ).fetchone()

    if not invoice:
        db.close()
        abort(404)

    items = db.execute(
        "SELECT * FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,)
    ).fetchall()

    db.close()

    return render_template(
        "invoice_detail.html",
        invoice=invoice,
        items=items
    )


# ---------------- EDIT INVOICE ----------------

@app.route("/invoice/<int:invoice_id>/edit", methods=["GET", "POST"])
def edit_invoice(invoice_id):
    db = get_db()

    invoice = db.execute(
        "SELECT * FROM invoices WHERE id = ?",
        (invoice_id,)
    ).fetchone()

    if not invoice:
        db.close()
        abort(404)

    if request.method == "POST":
        customer_name = request.form.get(
            "customer_name", ""
        ).strip()

        if not customer_name:
            db.close()
            flash("Customer name is required.", "error")
            return redirect(url_for(
                "edit_invoice", invoice_id=invoice_id
            ))

        try:
            items, subtotal, vat, total = calculate_invoice(
                request.form
            )
        except ValueError as error:
            db.close()
            flash(str(error), "error")
            return redirect(url_for(
                "edit_invoice", invoice_id=invoice_id
            ))

        db.execute("""
            UPDATE invoices SET
                customer_name = ?,
                customer_email = ?,
                customer_phone = ?,
                customer_address = ?,
                invoice_date = ?,
                due_date = ?,
                notes = ?,
                subtotal = ?,
                vat = ?,
                total = ?
            WHERE id = ?
        """, (
            customer_name,
            request.form.get("customer_email", ""),
            request.form.get("customer_phone", ""),
            request.form.get("customer_address", ""),
            request.form.get("invoice_date", ""),
            request.form.get("due_date", ""),
            request.form.get("notes", ""),
            float(subtotal),
            float(vat),
            float(total),
            invoice_id
        ))

        save_items(db, invoice_id, items)

        db.commit()
        db.close()

        flash("Invoice updated successfully!", "success")

        return redirect(
            url_for("invoice_detail", invoice_id=invoice_id)
        )

    items = db.execute(
        "SELECT * FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,)
    ).fetchall()

    db.close()

    return render_template(
        "invoice_form.html",
        invoice=invoice,
        items=items,
        editing=True
    )


# ---------------- DELETE INVOICE ----------------

@app.route("/invoice/<int:invoice_id>/delete", methods=["POST"])
def delete_invoice(invoice_id):
    db = get_db()

    db.execute(
        "DELETE FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,)
    )

    db.execute(
        "DELETE FROM invoices WHERE id = ?",
        (invoice_id,)
    )

    db.commit()
    db.close()

    flash("Invoice deleted successfully.", "success")

    return redirect(url_for("invoice_history"))


# ---------------- PDF GENERATION ----------------

@app.route("/invoice/<int:invoice_id>/pdf")
def invoice_pdf(invoice_id):
    db = get_db()

    invoice = db.execute(
        "SELECT * FROM invoices WHERE id = ?",
        (invoice_id,)
    ).fetchone()

    if not invoice:
        db.close()
        abort(404)

    items = db.execute(
        "SELECT * FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,)
    ).fetchall()

    db.close()

    business = get_settings()

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)

    width, height = A4
    y = height - 55

    pdf.setFont("Helvetica-Bold", 22)
    pdf.drawString(45, y, "INVOICE")

    y -= 35

    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(
        45, y,
        business["business_name"] or "My Business"
    )

    y -= 20
    pdf.setFont("Helvetica", 9)

    for detail in [
        business["business_address"],
        business["business_email"],
        business["business_phone"],
        "Business PIN: " + (business["business_pin"] or "")
    ]:
        if detail:
            pdf.drawString(45, y, str(detail))
            y -= 14

    y -= 15

    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(45, y, "BILL TO")

    y -= 18
    pdf.setFont("Helvetica", 10)

    pdf.drawString(45, y, invoice["customer_name"])
    y -= 15

    for detail in [
        invoice["customer_address"],
        invoice["customer_email"],
        invoice["customer_phone"]
    ]:
        if detail:
            pdf.drawString(45, y, str(detail))
            y -= 14

    y -= 20

    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(45, y, "Invoice Number:")
    pdf.drawString(150, y, invoice["invoice_number"])

    y -= 16
    pdf.drawString(45, y, "Invoice Date:")
    pdf.drawString(150, y, invoice["invoice_date"] or "-")

    y -= 16
    pdf.drawString(45, y, "Due Date:")
    pdf.drawString(150, y, invoice["due_date"] or "-")

    y -= 30

    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(45, y, "DESCRIPTION")
    pdf.drawString(320, y, "QTY")
    pdf.drawString(370, y, "UNIT PRICE")
    pdf.drawString(470, y, "AMOUNT")

    y -= 10
    pdf.line(45, y, 550, y)
    y -= 18

    pdf.setFont("Helvetica", 9)

    for item in items:
        if y < 100:
            pdf.showPage()
            y = height - 60
            pdf.setFont("Helvetica", 9)

        description = str(item["description"])[:45]

        pdf.drawString(45, y, description)
        pdf.drawRightString(350, y, str(item["quantity"]))
        pdf.drawRightString(
            445, y, f'{item["unit_price"]:,.2f}'
        )
        pdf.drawRightString(
            550, y, f'{item["amount"]:,.2f}'
        )

        y -= 20

    y -= 10
    pdf.line(350, y, 550, y)

    y -= 22
    pdf.setFont("Helvetica", 10)

    pdf.drawRightString(
        445, y, "Subtotal:"
    )
    pdf.drawRightString(
        550, y, f'KES {invoice["subtotal"]:,.2f}'
    )

    y -= 20
    pdf.drawRightString(445, y, "VAT (16%):")
    pdf.drawRightString(
        550, y, f'KES {invoice["vat"]:,.2f}'
    )

    y -= 25
    pdf.setFont("Helvetica-Bold", 12)
    pdf.drawRightString(445, y, "TOTAL:")
    pdf.drawRightString(
        550, y, f'KES {invoice["total"]:,.2f}'
    )

    y -= 45

    if invoice["notes"]:
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(45, y, "Notes:")
        y -= 16

        pdf.setFont("Helvetica", 9)
        pdf.drawString(45, y, str(invoice["notes"])[:100])

    pdf.save()
    buffer.seek(0)

    filename = invoice["invoice_number"] + ".pdf"

    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )


# ---------------- BUSINESS SETTINGS ----------------

@app.route("/settings", methods=["GET", "POST"])
def settings():
    db = get_db()

    if request.method == "POST":
        db.execute("""
            UPDATE settings SET
                business_name = ?,
                business_email = ?,
                business_phone = ?,
                business_address = ?,
                business_pin = ?
            WHERE id = 1
        """, (
            request.form.get("business_name", ""),
            request.form.get("business_email", ""),
            request.form.get("business_phone", ""),
            request.form.get("business_address", ""),
            request.form.get("business_pin", "")
        ))

        db.commit()
        db.close()

        flash("Business settings saved.", "success")
        return redirect(url_for("settings"))

    business = db.execute(
        "SELECT * FROM settings WHERE id = 1"
    ).fetchone()

    db.close()

    return render_template(
        "settings.html",
        business=business
    )


# ---------------- ERROR PAGE ----------------

@app.errorhandler(404)
def not_found(error):
    return render_template("404.html"), 404


# ---------------- START APPLICATION ----------------

if __name__ == "__main__":
    init_db()
    app.run(debug=True)