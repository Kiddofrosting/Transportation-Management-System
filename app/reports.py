# app/reports.py
"""
Advanced reporting module for the Transport App.

Features:
 - Trips, Vehicles, Drivers, Financial reports
 - Flexible filtering (date range, driver, vehicle, status, trip_id)
 - Aggregations: distance, fuel, revenue, expenses, profit, utilization
 - Chart-friendly JSON endpoints for dashboards
 - PDF, CSV, XLSX exports (XLSX optional if openpyxl installed)
 - Robust ObjectId handling and defensive coding
"""

from flask import Blueprint, render_template, request, send_file, jsonify, current_app
from flask_login import login_required
from app.middleware import manager_or_admin_required
from app.database import Database
from app.utils import safe_objectid, log_audit, format_currency
from datetime import datetime, timedelta, timezone
from bson.objectid import ObjectId
import io
import csv
import math

# PDF
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import colors

# Optional xlsx
try:
    import openpyxl
    from openpyxl.workbook import Workbook
    XLSX_AVAILABLE = True
except Exception:
    XLSX_AVAILABLE = False

reports_bp = Blueprint("reports", __name__)


# -------------------------
# Helpers
# -------------------------
def now_utc():
    return datetime.now(timezone.utc)

def _safe_oid(value):
    """Local wrapper for safe_objectid."""
    return safe_objectid(value)

def _oid_equal(a, b):
    """Check if two values represent the same ObjectId."""
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False

def parse_date(s):
    """Parse ISO or YYYY-MM-DD string to timezone-aware datetime (UTC start of day)."""
    if not s:
        return None
    try:
        # datetime.fromisoformat can parse 'YYYY-MM-DD' too in py3.7+
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d")
            return dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None


def safe_oid_local(v):
    """Wrap safe_objectid but accept ObjectId as-is."""
    if isinstance(v, ObjectId):
        return v
    return safe_objectid(v)


def to_iso(dt):
    if not dt:
        return None
    if isinstance(dt, datetime):
        try:
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            return dt.isoformat()
    return str(dt)


def _date_range_from_args(default_days=30):
    """Return (start_dt, end_dt) timezone-aware in UTC."""
    start = parse_date(request.args.get("start_date") or request.form.get("start_date"))
    end = parse_date(request.args.get("end_date") or request.form.get("end_date"))
    days = request.args.get("days") or request.form.get("days")
    if days:
        try:
            days = int(days)
        except Exception:
            days = default_days
    else:
        days = default_days

    if not end:
        end = now_utc()
    if not start:
        start = end - timedelta(days=days)
    # normalize to UTC
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start, end


# -------------------------
# Core aggregations (DB helpers)
# -------------------------
def _sum_field(collection_name, match, field="amount"):
    """Generic aggregator for sum of a field."""
    coll = Database.get_collection(collection_name)
    pipeline = [{"$match": match}, {"$group": {"_id": None, "total": {"$sum": f"${field}"}}}]
    res = list(coll.aggregate(pipeline))
    return float(res[0]["total"]) if res else 0.0


# -------------------------
# ROUTES: Dashboard view + JSON endpoints
# -------------------------
@reports_bp.route("/")
@login_required
@manager_or_admin_required
def index():
    """Reports landing page."""
    return render_template("reports/index.html")


@reports_bp.route("/dashboard-summary")
@login_required
@manager_or_admin_required
def dashboard_summary():
    """
    Return JSON summary used by admin dashboards.
    Query args: days (int) or start_date & end_date
    """
    start, end = _date_range_from_args(default_days=30)

    tx_coll = Database.get_collection("transactions")
    trips_coll = Database.get_collection("trips")
    fuel_coll = Database.get_collection("fuel")
    maintenance_coll = Database.get_collection("maintenance")

    # Revenue / expenses
    revenue = _sum_field("transactions", {"type": "income", "date": {"$gte": start, "$lte": end}})
    expenses = _sum_field("transactions", {"type": "expense", "date": {"$gte": start, "$lte": end}})

    # trips metrics
    trips_match = {"created_at": {"$gte": start, "$lte": end}}
    total_trips = trips_coll.count_documents(trips_match)
    completed_trips = trips_coll.count_documents({**trips_match, "status": "completed"})
    in_progress_trips = trips_coll.count_documents({**trips_match, "status": "in_progress"})
    cancelled_trips = trips_coll.count_documents({**trips_match, "status": "cancelled"})

    # fuel & maintenance totals
    fuel_total = _sum_field("fuel", {"date": {"$gte": start, "$lte": end}}, field="total_cost")
    maintenance_total = _sum_field("maintenance", {"completed_date": {"$gte": start, "$lte": end}}, field="actual_cost")

    # vehicles utilization (simple)
    vehicles_total = Database.get_collection("vehicles").count_documents({})
    vehicles_with_trips = len(set([t.get("vehicle_id") if t.get("vehicle_id") else None for t in trips_coll.find(trips_match, {"vehicle_id": 1})]))
    utilization_pct = (vehicles_with_trips / vehicles_total * 100) if vehicles_total else 0

    summary = {
        "period": {"start": to_iso(start), "end": to_iso(end)},
        "revenue": revenue,
        "expenses": expenses,
        "net": revenue - expenses,
        "trips": {
            "total": total_trips,
            "completed": completed_trips,
            "in_progress": in_progress_trips,
            "cancelled": cancelled_trips
        },
        "fuel_cost": fuel_total,
        "maintenance_cost": maintenance_total,
        "vehicle_utilization_pct": round(utilization_pct, 2)
    }

    return jsonify(summary)


# -------------------------
# Trips report (HTML + JSON)
# -------------------------
@reports_bp.route("/trips")
@login_required
@manager_or_admin_required
def trips_report():
    """
    Trips report page (renders HTML).
    Filters: start_date, end_date, vehicle_id, driver_id, status, trip_id
    """
    start, end = _date_range_from_args()

    vehicle_id = request.args.get("vehicle_id") or request.args.get("vehicle")
    driver_id = request.args.get("driver_id") or request.args.get("driver")
    status = request.args.get("status")
    trip_id_search = request.args.get("trip_id")

    query = {"created_at": {"$gte": start, "$lte": end}}

    if vehicle_id:
        vo = safe_oid_local(vehicle_id)
        if vo:
            query["$or"] = [{"vehicle_id": vo}, {"vehicle_id": str(vo)}]
    if driver_id:
        do = safe_oid_local(driver_id)
        if do:
            query.setdefault("$and", []).append({"$or": [{"driver_id": do}, {"driver_id": str(do)}]})
    if status:
        query["status"] = status
    if trip_id_search:
        # allow searching by trip_id or ObjectId
        q = {"$or": [{"trip_id": trip_id_search}]}
        oid_trip = safe_oid_local(trip_id_search)
        if oid_trip:
            q["$or"].append({"_id": oid_trip})
        query.update(q)

    trips = list(Database.get_collection("trips").find(query).sort("created_at", -1).limit(2000))

    # compute aggregates per trip
    trips_out = []
    total_distance = 0.0
    total_fuel = 0.0
    total_revenue = 0.0

    parcels_coll = Database.get_collection("parcels")
    for t in trips:
        sm = float(t.get("start_mileage") or 0)
        em = float(t.get("end_mileage") or 0)
        distance = max(0.0, em - sm)
        fuel = float(t.get("fuel_consumed") or 0)

        # revenue: either stored on trip or sum of parcel prices marked paid assigned to trip
        trip_revenue = float(t.get("revenue") or 0.0)
        if not trip_revenue:
            # best-effort compute from parcels
            p_ids = t.get("parcels", []) or []
            if p_ids:
                # handle mix of strings/ObjectIds
                match_clause = {"$or": []}
                for pid in p_ids:
                    oidp = safe_oid_local(pid)
                    if oidp:
                        match_clause["$or"].append({"_id": oidp})
                    else:
                        match_clause["$or"].append({"tracking_number": str(pid)})
                paid_sum = list(parcels_coll.aggregate([
                    {"$match": {**match_clause, "payment_status": "paid"}},
                    {"$group": {"_id": None, "total": {"$sum": "$price"}}}
                ]))
                trip_revenue = float(paid_sum[0]["total"]) if paid_sum else 0.0

        trips_out.append({
            "trip_id": t.get("trip_id") or str(t.get("_id")),
            "id": str(t.get("_id")),
            "origin": t.get("origin"),
            "destination": t.get("destination"),
            "status": t.get("status"),
            "scheduled_start": to_iso(t.get("scheduled_start")),
            "actual_start": to_iso(t.get("actual_start")),
            "actual_end": to_iso(t.get("actual_end")),
            "distance_km": distance,
            "fuel_l": fuel,
            "revenue": trip_revenue
        })

        total_distance += distance
        total_fuel += fuel
        total_revenue += trip_revenue

    stats = {
        "count": len(trips_out),
        "total_distance": total_distance,
        "total_fuel": total_fuel,
        "total_revenue": total_revenue,
        "avg_distance": (total_distance / len(trips_out)) if trips_out else 0,
        "avg_fuel_per_trip": (total_fuel / len(trips_out)) if trips_out else 0,
        "avg_revenue_per_trip": (total_revenue / len(trips_out)) if trips_out else 0
    }

    return render_template("reports/trips_report.html", trips=trips_out, stats=stats, start_date=start, end_date=end)


@reports_bp.route("/trips/json")
@login_required
@manager_or_admin_required
def trips_report_json():
    """Return trips aggregation in JSON for charts."""
    start, end = _date_range_from_args()
    trips_col = Database.get_collection("trips")
    pipeline = [
        {"$match": {"created_at": {"$gte": start, "$lte": end}}},
        {"$group": {
            "_id": "$status",
            "count": {"$sum": 1},
            "total_distance": {"$sum": {"$max": [ {"$subtract": [ {"$ifNull": ["$end_mileage", 0]}, {"$ifNull": ["$start_mileage", 0]} ]}, 0 ] }},
            "total_fuel": {"$sum": {"$ifNull": ["$fuel_consumed", 0]}}
        }},
    ]
    # If aggregation fails (older mongodb), fall back to simple counts
    try:
        res = list(trips_col.aggregate(pipeline))
        return jsonify(res)
    except Exception:
        # fallback: simple buckets
        docs = list(trips_col.find({"created_at": {"$gte": start, "$lte": end}}, {"status": 1, "start_mileage": 1, "end_mileage": 1, "fuel_consumed": 1}))
        buckets = {}
        for d in docs:
            st = d.get("status", "unknown")
            sm = float(d.get("start_mileage") or 0)
            em = float(d.get("end_mileage") or 0)
            dist = max(0.0, em - sm)
            fuel = float(d.get("fuel_consumed") or 0)
            if st not in buckets:
                buckets[st] = {"count": 0, "total_distance": 0.0, "total_fuel": 0.0}
            buckets[st]["count"] += 1
            buckets[st]["total_distance"] += dist
            buckets[st]["total_fuel"] += fuel
        return jsonify(buckets)


# -------------------------
# Vehicles report
# -------------------------
@reports_bp.route("/vehicles")
@login_required
@manager_or_admin_required
def vehicles_report():
    """Vehicles analytics page."""
    days = int(request.args.get("days", 30) or 30)
    start = now_utc() - timedelta(days=days)
    vehicles = list(Database.get_collection("vehicles").find({}))
    trips_col = Database.get_collection("trips")

    vehicle_stats = []
    for v in vehicles:
        vid = v.get("_id")
        # find trips in period that relate to this vehicle (support objectid/string)
        trip_q = {"created_at": {"$gte": start}, "$or": [{"vehicle_id": vid}, {"vehicle_id": str(vid)}]}
        trips = list(trips_col.find(trip_q))
        total_trips = len(trips)
        completed = sum(1 for t in trips if t.get("status") == "completed")

        total_distance = 0.0
        total_fuel = 0.0
        total_revenue = 0.0
        for t in trips:
            sm = float(t.get("start_mileage") or 0)
            em = float(t.get("end_mileage") or 0)
            total_distance += max(0.0, em - sm)
            total_fuel += float(t.get("fuel_consumed") or 0)
            total_revenue += float(t.get("revenue") or 0)

        cost_fuel = _sum_field("fuel", {"vehicle_id": vid, "date": {"$gte": start}}, field="total_cost")
        cost_maintenance = _sum_field("maintenance", {"vehicle_id": vid, "completed_date": {"$gte": start}}, field="actual_cost")
        cost_depreciation = _sum_field("transactions", {"type": "expense", "category": "depreciation", "vehicle_id": str(vid)}, field="amount")

        total_cost = cost_fuel + cost_maintenance + cost_depreciation
        profit = total_revenue - total_cost
        cost_per_km = (total_cost / total_distance) if total_distance else 0

        vehicle_stats.append({
            "vehicle_id": str(vid),
            "registration_number": v.get("registration_number"),
            "make": v.get("make"),
            "model": v.get("model"),
            "status": v.get("status"),
            "total_trips": total_trips,
            "completed_trips": completed,
            "distance_km": round(total_distance, 2),
            "fuel_l": round(total_fuel, 2),
            "revenue": round(total_revenue, 2),
            "total_cost": round(total_cost, 2),
            "profit": round(profit, 2),
            "cost_per_km": round(cost_per_km, 2)
        })

    vehicle_stats.sort(key=lambda x: x.get("profit", 0), reverse=True)
    return render_template("reports/vehicles_report.html", vehicle_stats=vehicle_stats, days=days)


# -------------------------
# Drivers report
# -------------------------
@reports_bp.route("/drivers")
@login_required
@manager_or_admin_required
def drivers_report_page():
    days = int(request.args.get("days", 30) or 30)
    start = now_utc() - timedelta(days=days)

    drivers = list(Database.get_collection("drivers").find({}))
    trips_col = Database.get_collection("trips")
    users_col = Database.get_collection("users")

    driver_stats = []
    for d in drivers:
        user = users_col.find_one({"_id": safe_oid_local(d.get("user_id"))}) or users_col.find_one({"_id": d.get("user_id")})
        if not user:
            continue

        trip_q = {"created_at": {"$gte": start}, "$or": [{"driver_id": safe_oid_local(user.get("_id"))}, {"driver_id": str(user.get("_id"))}]}
        trips = list(trips_col.find(trip_q))
        total_trips = len(trips)
        completed = sum(1 for t in trips if t.get("status") == "completed")

        total_distance = 0.0
        total_revenue = 0.0
        late_count = 0
        for t in trips:
            sm = float(t.get("start_mileage") or 0)
            em = float(t.get("end_mileage") or 0)
            total_distance += max(0.0, em - sm)
            total_revenue += float(t.get("revenue") or 0)
            scheduled_end = t.get("scheduled_end")
            actual_end = t.get("actual_end")
            if scheduled_end and actual_end and isinstance(scheduled_end, datetime) and isinstance(actual_end, datetime):
                if actual_end > scheduled_end:
                    late_count += 1

        # payouts already recorded (driver_payout category)
        payouts = list(Database.get_collection("transactions").aggregate([
            {"$match": {"type": "expense", "category": "driver_payout", "meta.driver_id": str(user.get("_id"))}},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
        ]))
        payouts_total = float(payouts[0]["total"]) if payouts else 0.0

        driver_stats.append({
            "driver_id": str(d.get("_id")),
            "user_id": str(user.get("_id")),
            "name": user.get("full_name"),
            "total_trips": total_trips,
            "completed_trips": completed,
            "distance_km": round(total_distance, 2),
            "revenue": round(total_revenue, 2),
            "late_trips": late_count,
            "payouts_total": round(payouts_total, 2),
            "performance_score": d.get("performance_score", 0)
        })

    driver_stats.sort(key=lambda x: x.get("performance_score", 0), reverse=True)
    return render_template("reports/drivers_report.html", driver_stats=driver_stats, days=days)


# -------------------------
# Financial report page
# -------------------------
@reports_bp.route("/financial")
@login_required
@manager_or_admin_required
def financial_report_page():
    start, end = _date_range_from_args()
    tx_col = Database.get_collection("transactions")

    revenue_by_category = list(tx_col.aggregate([
        {"$match": {"type": "income", "date": {"$gte": start, "$lte": end}}},
        {"$group": {"_id": "$category", "total": {"$sum": "$amount"}, "count": {"$sum": 1}}},
        {"$sort": {"total": -1}}
    ]))

    expenses_by_category = list(tx_col.aggregate([
        {"$match": {"type": "expense", "date": {"$gte": start, "$lte": end}}},
        {"$group": {"_id": "$category", "total": {"$sum": "$amount"}, "count": {"$sum": 1}}},
        {"$sort": {"total": -1}}
    ]))

    # Key totals
    total_revenue = sum([r.get("total", 0) for r in revenue_by_category])
    total_expenses = sum([e.get("total", 0) for e in expenses_by_category])
    net_profit = total_revenue - total_expenses
    profit_margin = (net_profit / total_revenue * 100) if total_revenue else 0

    stats = {
        "total_revenue": round(total_revenue, 2),
        "total_expenses": round(total_expenses, 2),
        "net_profit": round(net_profit, 2),
        "profit_margin": round(profit_margin, 2)
    }

    return render_template("reports/financial_report.html",
                           revenue_by_category=revenue_by_category,
                           expenses_by_category=expenses_by_category,
                           stats=stats,
                           start_date=start, end_date=end)


# -------------------------
# Export helpers (PDF / CSV / XLSX)
# -------------------------
def _make_pdf(title, headers, rows):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=20, leftMargin=20, topMargin=20, bottomMargin=20)
    elements = []
    styles = getSampleStyleSheet()
    elements.append(Paragraph(title, styles["Heading1"]))
    elements.append(Spacer(1, 12))
    data = [headers] + rows
    table = Table(data, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.gray),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.black),
    ]))
    elements.append(table)
    doc.build(elements)
    buffer.seek(0)
    return buffer


def _make_csv(headers, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    buffer.seek(0)
    return io.BytesIO(buffer.getvalue().encode("utf-8"))


def _make_xlsx(headers, rows):
    if not XLSX_AVAILABLE:
        return None
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


# -------------------------
# Export route (PDF/CSV/XLSX)
# -------------------------
@reports_bp.route("/export/<report_type>/<format>")
@login_required
@manager_or_admin_required
def export_report(report_type, format):
    """
    Export reports:
      - report_type: trips | vehicles | drivers | financial
      - format: pdf | csv | xlsx
    """
    fmt = format.lower()
    rtype = report_type.lower()

    start, end = _date_range_from_args()

    # prepare report data per type
    if rtype == "trips":
        rows = []
        headers = ["Trip ID", "Origin", "Destination", "Status", "Start", "End", "Distance (km)", "Fuel (L)", "Revenue"]
        trips = list(Database.get_collection("trips").find({"created_at": {"$gte": start, "$lte": end}}).sort("created_at", -1))
        for t in trips:
            sm = float(t.get("start_mileage") or 0)
            em = float(t.get("end_mileage") or 0)
            dist = max(0.0, em - sm)
            rows.append([
                t.get("trip_id") or str(t.get("_id")),
                t.get("origin", "N/A"),
                t.get("destination", "N/A"),
                t.get("status", "N/A"),
                to_iso(t.get("actual_start")),
                to_iso(t.get("actual_end")),
                round(dist, 2),
                round(float(t.get("fuel_consumed") or 0), 2),
                f"{format_currency(t.get('revenue') or 0)}"
            ])
        title = f"Trips Report {to_iso(start)} - {to_iso(end)}"

    elif rtype == "vehicles":
        headers = ["Registration", "Make", "Model", "Status", "Mileage", "Total Trips", "Distance (km)", "Revenue", "Profit"]
        rows = []
        vehicles = list(Database.get_collection("vehicles").find({}))
        for v in vehicles:
            vid = v.get("_id")
            trips = list(Database.get_collection("trips").find({"$or": [{"vehicle_id": vid}, {"vehicle_id": str(vid)}]}))
            total_trips = len(trips)
            total_distance = 0.0
            total_revenue = 0.0
            for t in trips:
                sm = float(t.get("start_mileage") or 0)
                em = float(t.get("end_mileage") or 0)
                total_distance += max(0.0, em - sm)
                total_revenue += float(t.get("revenue") or 0)
            cost_fuel = _sum_field("fuel", {"vehicle_id": vid}, field="total_cost")
            cost_maintenance = _sum_field("maintenance", {"vehicle_id": vid}, field="actual_cost")
            total_cost = cost_fuel + cost_maintenance
            profit = total_revenue - total_cost
            rows.append([
                v.get("registration_number", "N/A"),
                v.get("make", "N/A"),
                v.get("model", "N/A"),
                v.get("status", "N/A"),
                str(v.get("mileage", 0)),
                total_trips,
                round(total_distance, 2),
                format_currency(total_revenue),
                format_currency(profit)
            ])
        title = f"Vehicles Report {to_iso(start)} - {to_iso(end)}"

    elif rtype == "drivers":
        headers = ["Driver Name", "License", "Total Trips", "Distance (km)", "Revenue", "Payouts"]
        rows = []
        drivers = list(Database.get_collection("drivers").find({}))
        users_col = Database.get_collection("users")
        for d in drivers:
            user = users_col.find_one({"_id": safe_oid_local(d.get("user_id"))}) or users_col.find_one({"_id": d.get("user_id")})
            if not user:
                continue
            trips = list(Database.get_collection("trips").find({"$or": [{"driver_id": safe_oid_local(user.get("_id"))}, {"driver_id": str(user.get("_id"))}]}))
            total_trips = len(trips)
            total_distance = 0.0
            total_revenue = 0.0
            for t in trips:
                sm = float(t.get("start_mileage") or 0)
                em = float(t.get("end_mileage") or 0)
                total_distance += max(0.0, em - sm)
                total_revenue += float(t.get("revenue") or 0)
            payouts_agg = list(Database.get_collection("transactions").aggregate([
                {"$match": {"type": "expense", "category": "driver_payout", "meta.driver_id": str(user.get("_id"))}},
                {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
            ]))
            payouts = float(payouts_agg[0]["total"]) if payouts_agg else 0.0
            rows.append([
                user.get("full_name", "N/A"),
                d.get("license_number", "N/A"),
                total_trips,
                round(total_distance, 2),
                format_currency(total_revenue),
                format_currency(payouts)
            ])
        title = f"Drivers Report {to_iso(start)} - {to_iso(end)}"

    elif rtype == "financial":
        headers = ["Date", "Type", "Category", "Amount", "Description", "Reference"]
        rows = []
        txs = list(Database.get_collection("transactions").find({"date": {"$gte": start, "$lte": end}}).sort("date", -1).limit(5000))
        for t in txs:
            rows.append([
                to_iso(t.get("date")),
                t.get("type", "N/A"),
                t.get("category", "N/A"),
                format_currency(t.get("amount", 0)),
                (t.get("description") or "")[:200],
                t.get("reference") or t.get("transaction_id") or ""
            ])
        title = f"Financial Report {to_iso(start)} - {to_iso(end)}"

    else:
        return jsonify({"error": "invalid report type"}), 400

    # create requested format
    if fmt == "pdf":
        bio = _make_pdf(title, headers, rows)
        return send_file(bio, as_attachment=True, download_name=f"{rtype}_report_{datetime.now().strftime('%Y%m%d')}.pdf", mimetype="application/pdf")
    elif fmt == "csv":
        bio = _make_csv(headers, rows)
        return send_file(bio, as_attachment=True, download_name=f"{rtype}_report_{datetime.now().strftime('%Y%m%d')}.csv", mimetype="text/csv")
    elif fmt == "xlsx":
        if not XLSX_AVAILABLE:
            return jsonify({"error": "XLSX export not available (openpyxl not installed)"}), 400
        bio = _make_xlsx(headers, rows)
        return send_file(bio, as_attachment=True, download_name=f"{rtype}_report_{datetime.now().strftime('%Y%m%d')}.xlsx", mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    else:
        return jsonify({"error": "unsupported format"}), 400
