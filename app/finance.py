from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.database import Database
from app.utils import (
    log_audit,
    generate_unique_id,
    safe_objectid,
    record_transaction
)
from app.models import Parcel
from datetime import datetime, timezone, timedelta
from bson.objectid import ObjectId

finance_bp = Blueprint("finance", __name__)

# =====================================================
# Helpers
# =====================================================

def _now():
    """Return current UTC datetime consistently everywhere."""
    return datetime.now(timezone.utc)

def _safe_oid(value):
    return safe_objectid(value)

def _to_oid(value):
    try:
        return safe_objectid(value)
    except:
        return None

def _oid_equal(a, b):
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False

# =====================================================
# FINANCE DASHBOARD
# =====================================================
@finance_bp.route("/")
@login_required
@manager_or_admin_required
def index():
    days = int(request.args.get("days", 30))
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)

    tx_col = Database.get_collection("transactions")

    # Revenue (income)
    rev_agg = list(tx_col.aggregate([
        {"$match": {"type": "income", "date": {"$gte": start, "$lte": end}}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ]))
    total_revenue = float(rev_agg[0]["total"]) if rev_agg else 0.0

    # Expenses
    exp_agg = list(tx_col.aggregate([
        {"$match": {"type": "expense", "date": {"$gte": start, "$lte": end}}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ]))
    total_expenses = float(exp_agg[0]["total"]) if exp_agg else 0.0

    net = total_revenue - total_expenses
    profit_margin = (net / total_revenue * 100.0) if total_revenue else 0.0

    recent = list(tx_col.find().sort("date", -1).limit(20))

    by_category = list(tx_col.aggregate([
        {"$match": {"type": "expense", "date": {"$gte": start, "$lte": end}}},
        {"$group": {"_id": "$category", "total": {"$sum": "$amount"}}},
        {"$sort": {"total": -1}}
    ]))

    stats = {
        "total_revenue": total_revenue,
        "total_expenses": total_expenses,
        "net_profit": net,
        "profit_margin": profit_margin
    }

    return render_template(
        "finance/index.html",
        stats=stats,
        recent_transactions=recent,
        expenses_by_category=by_category,
        days=days
    )

# =====================================================
# TRANSACTIONS LIST
# =====================================================
@finance_bp.route("/transactions")
@login_required
@manager_or_admin_required
def transactions():
    page = request.args.get("page", 1, type=int)
    per_page = min(int(request.args.get("per_page", 20)), 200)
    type_filter = request.args.get("type", "")
    category_filter = request.args.get("category", "")

    tx_col = Database.get_collection("transactions")
    query = {}

    if type_filter:
        query["type"] = type_filter
    if category_filter:
        query["category"] = category_filter

    total = tx_col.count_documents(query)
    items = list(
        tx_col.find(query)
        .sort("date", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        "finance/transactions.html",
        transactions=items,
        page=page,
        total_pages=total_pages,
        type_filter=type_filter,
        category_filter=category_filter
    )

# =====================================================
# ADD MANUAL TRANSACTION
# =====================================================
@finance_bp.route("/transactions/add", methods=["GET", "POST"])
@login_required
@manager_or_admin_required
def add_transaction():
    if request.method == "POST":
        tx_type = request.form.get("type", "").lower()
        category = request.form.get("category", "")

        try:
            amount = float(request.form.get("amount", "0") or 0)
        except:
            flash("Invalid amount", "danger")
            return redirect(url_for("finance.add_transaction"))

        if tx_type not in ("income", "expense"):
            flash("Invalid transaction type", "danger")
            return redirect(url_for("finance.add_transaction"))

        description = request.form.get("description", "")
        payment_method = request.form.get("payment_method", "")
        reference = request.form.get("reference", "") or None
        related_oid = _to_oid(request.form.get("related_id"))

        tx_id = record_transaction(
            transaction_type=tx_type,
            category=category,
            amount=amount,
            description=description,
            payment_method=payment_method,
            reference=reference,
            related_id=related_oid,
            recorded_by=current_user._id,
            date=_now()
        )

        log_audit(current_user._id, "finance_manual_add", f"Manual {tx_type} {category}", str(tx_id))
        flash("Transaction recorded", "success")
        return redirect(url_for("finance.transactions"))

    return render_template("finance/add_transaction.html")

# =====================================================
# INVOICES
# =====================================================
@finance_bp.route("/invoices")
@login_required
def invoices():
    page = request.args.get("page", 1, type=int)
    per_page = min(int(request.args.get("per_page", 20)), 200)
    status_filter = request.args.get("status", "")

    invoices_col = Database.get_collection("invoices")
    query = {}

    if status_filter:
        query["status"] = status_filter

    if current_user.role == "customer":
        query["customer_id"] = _to_oid(current_user._id) or current_user._id

    total = invoices_col.count_documents(query)
    items = list(
        invoices_col.find(query)
        .sort("created_at", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        "finance/invoices.html",
        invoices=items,
        page=page,
        total_pages=total_pages,
        status_filter=status_filter
    )

@finance_bp.route("/invoices/create", methods=["GET", "POST"])
@login_required
@manager_or_admin_required
def create_invoice():
    if request.method == "POST":
        cust_oid = _to_oid(request.form.get("customer_id"))
        items = request.form.getlist("items[]")

        parcels_col = Database.get_collection("parcels")
        invoice_items = []
        subtotal = 0.0

        for pid in items:
            oid = _to_oid(pid)
            if not oid:
                continue
            p = parcels_col.find_one({"_id": oid})
            if not p:
                continue

            amt = float(p.get("price", 0) or 0)
            invoice_items.append({
                "parcel_id": oid,
                "tracking_number": p.get("tracking_number"),
                "description": p.get("description", ""),
                "amount": amt
            })
            subtotal += amt

        tax = round(subtotal * 0.16, 2)
        total = round(subtotal + tax, 2)

        invoice = {
            "invoice_number": generate_unique_id("INV"),
            "customer_id": cust_oid,
            "items": invoice_items,
            "subtotal": subtotal,
            "tax": tax,
            "total": total,
            "status": "pending",
            "due_date": _now() + timedelta(days=30),
            "created_at": _now(),
            "created_by": _to_oid(current_user._id) or current_user._id
        }

        res = Database.get_collection("invoices").insert_one(invoice)
        log_audit(current_user._id, "invoice_create", f"Invoice {invoice['invoice_number']}", str(res.inserted_id))

        flash("Invoice created", "success")
        return redirect(url_for("finance.view_invoice", invoice_id=str(res.inserted_id)))

    users = Database.get_collection("users")
    parcels = Database.get_collection("parcels")

    customers = list(users.find({"role": "customer"}))
    pending_parcels = list(parcels.find({
        "payment_status": {"$in": ["unpaid", "pending"]},
        "status": {"$in": ["delivered", "in_transit", "pending"]}}
    ))

    return render_template(
        "finance/create_invoice.html",
        customers=customers,
        parcels=pending_parcels
    )

@finance_bp.route("/invoices/<invoice_id>")
@login_required
def view_invoice(invoice_id):
    oid = _to_oid(invoice_id)
    if not oid:
        flash("Invalid invoice", "danger")
        return redirect(url_for("finance.invoices"))

    invoices_col = Database.get_collection("invoices")
    invoice = invoices_col.find_one({"_id": oid})
    if not invoice:
        flash("Invoice not found", "danger")
        return redirect(url_for("finance.invoices"))

    if current_user.role == "customer":
        cust_oid = _to_oid(invoice.get("customer_id"))
        if str(cust_oid) != str(_to_oid(current_user._id)):
            flash("Unauthorized", "danger")
            return redirect(url_for("finance.invoices"))

    customer = Database.get_collection("users").find_one({"_id": invoice.get("customer_id")})
    return render_template("finance/create_invoice.html", invoice=invoice, customer=customer)

@finance_bp.route("/invoices/<invoice_id>/pay", methods=["POST"])
@login_required
def pay_invoice(invoice_id):
    oid = _to_oid(invoice_id)
    if not oid:
        return jsonify({"error": "Invalid invoice"}), 404

    invoices_col = Database.get_collection("invoices")
    invoice = invoices_col.find_one({"_id": oid})
    if not invoice:
        return jsonify({"error": "Invoice not found"}), 404

    payment_method = request.json.get("payment_method") or request.form.get("payment_method")
    ref = request.json.get("transaction_ref") or request.form.get("transaction_ref") or None
    payer = current_user._id

    if invoice.get("status") == "paid":
        return jsonify({"success": True, "message": "Invoice already paid"}), 200

    invoices_col.update_one(
        {"_id": oid},
        {"$set": {
            "status": "paid",
            "payment_method": payment_method,
            "payment_reference": ref,
            "paid_at": _now(),
            "paid_by": _to_oid(payer) or payer
        }}
    )

    record_transaction(
        transaction_type="income",
        category="invoice",
        amount=float(invoice.get("total", 0)),
        description=f"Invoice {invoice.get('invoice_number')} payment",
        payment_method=payment_method,
        reference=ref,
        related_id=oid,
        recorded_by=payer,
        date=_now()
    )

    parcels_col = Database.get_collection("parcels")
    for item in invoice.get("items", []):
        pid = _to_oid(item.get("parcel_id"))
        if pid:
            parcels_col.update_one(
                {"_id": pid},
                {"$set": {
                    "payment_status": "paid",
                    "payment_method": payment_method,
                    "payment_reference": ref
                }}
            )

    log_audit(current_user._id, "invoice_payment",
              f"Invoice {invoice.get('invoice_number')} paid", str(oid))

    return jsonify({"success": True, "message": "Invoice paid"})

# =====================================================
# EXPENSE REPORTS
# =====================================================
@finance_bp.route("/expenses/fuel")
@login_required
@manager_or_admin_required
def fuel_expenses():
    days = int(request.args.get("days", 30))
    start = _now() - timedelta(days=days)
    tx_col = Database.get_collection("transactions")

    stats = list(tx_col.aggregate([
        {"$match": {"type": "expense", "category": "fuel", "date": {"$gte": start}}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}, "count": {"$sum": 1}}}
    ]))

    stats = stats[0] if stats else {"total": 0.0, "count": 0}
    return render_template("finance/fuel_expenses.html", stats=stats, days=days)

@finance_bp.route("/expenses/maintenance")
@login_required
@manager_or_admin_required
def maintenance_expenses():
    days = int(request.args.get("days", 30))
    start = _now() - timedelta(days=days)
    tx_col = Database.get_collection("transactions")

    stats = list(tx_col.aggregate([
        {"$match": {"type": "expense", "category": "maintenance", "date": {"$gte": start}}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}, "count": {"$sum": 1}}}
    ]))

    stats = stats[0] if stats else {"total": 0.0, "count": 0}
    return render_template("finance/maintenance_expenses.html", stats=stats, days=days)


@finance_bp.route("/summary")
@login_required
@manager_or_admin_required
def financial_summary():
    """Complete financial summary with all metrics"""
    days = int(request.args.get("days", 30))
    start = _now() - timedelta(days=days)

    tx_col = Database.get_collection("transactions")

    # Income by category
    income_pipeline = [
        {"$match": {"type": "income", "date": {"$gte": start}}},
        {"$group": {
            "_id": "$category",
            "total": {"$sum": "$amount"},
            "count": {"$sum": 1}
        }},
        {"$sort": {"total": -1}}
    ]

    # Expenses by category
    expense_pipeline = [
        {"$match": {"type": "expense", "date": {"$gte": start}}},
        {"$group": {
            "_id": "$category",
            "total": {"$sum": "$amount"},
            "count": {"$sum": 1}
        }},
        {"$sort": {"total": -1}}
    ]

    income_breakdown = list(tx_col.aggregate(income_pipeline))
    expense_breakdown = list(tx_col.aggregate(expense_pipeline))

    total_income = sum(item["total"] for item in income_breakdown)
    total_expenses = sum(item["total"] for item in expense_breakdown)

    # Driver payouts specifically
    driver_payout_total = sum(
        item["total"] for item in expense_breakdown
        if item["_id"] == "driver_payout"
    ) if expense_breakdown else 0

    return render_template(
        "finance/summary.html",
        income_breakdown=income_breakdown,
        expense_breakdown=expense_breakdown,
        total_income=total_income,
        total_expenses=total_expenses,
        net_profit=total_income - total_expenses,
        driver_payouts=driver_payout_total,
        days=days
    )