from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.database import Database
from app.utils import (
    log_audit,
    send_notification,
    calculate_fuel_consumption,
    record_transaction,
    safe_objectid
)
from datetime import datetime, timedelta, timezone
from config import Config

fuel_bp = Blueprint("fuel", __name__)


# =====================================================
# SAFE OBJECT ID HELPERS
# =====================================================
def _safe_oid(value):
    return safe_objectid(value)

def _oid_equal(a, b):
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False


def _now():
    """UTC Now helper"""
    return datetime.now(timezone.utc)


# =====================================================
# LIST FUEL RECORDS
# =====================================================
@fuel_bp.route("/")
@login_required
@manager_or_admin_required
def index():
    page = request.args.get("page", 1, type=int)
    per_page = 20
    vehicle_filter = request.args.get("vehicle", "")

    fuel_col = Database.get_collection("fuel")
    vehicles_col = Database.get_collection("vehicles")

    query = {}
    if vehicle_filter:
        v_oid = _safe_oid(vehicle_filter)
        if v_oid:
            query["vehicle_id"] = v_oid

    total = fuel_col.count_documents(query)

    records = list(
        fuel_col.find(query)
        .sort("date", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    for rec in records:
        veh = vehicles_col.find_one({"_id": _safe_oid(rec.get("vehicle_id"))})
        rec["vehicle_name"] = (
            f"{veh.get('make')} {veh.get('model')} ({veh.get('registration_number')})"
            if veh else "Unknown Vehicle"
        )
        rec["_id"] = str(rec["_id"])

    total_pages = (total + per_page - 1) // per_page
    all_vehicles = list(vehicles_col.find({}))

    return render_template(
        "fuel/index.html",
        fuel_records=records,
        vehicles=all_vehicles,
        page=page,
        total_pages=total_pages,
        vehicle_filter=vehicle_filter
    )


# =====================================================
# ADD FUEL RECORD + FINANCE EXPENSE
# =====================================================
@fuel_bp.route("/add", methods=["GET", "POST"])
@login_required
@manager_or_admin_required
def add():
    if request.method == "POST":

        vehicle_oid = _safe_oid(request.form.get("vehicle_id"))
        if not vehicle_oid:
            flash("Invalid vehicle selected", "danger")
            return redirect(url_for("fuel.add"))

        # ------------------------------------------------------------------
        # ALWAYS use current system time for fuel + finance timestamps
        # ------------------------------------------------------------------
        date = _now()

        quantity = float(request.form.get("quantity"))
        cost_per_liter = float(request.form.get("cost_per_liter"))
        total_cost = quantity * cost_per_liter
        mileage = float(request.form.get("mileage"))
        station = request.form.get("station", "").strip()
        receipt_number = request.form.get("receipt_number", "").strip()
        trip_oid = _safe_oid(request.form.get("trip_id"))

        # -------------------------------------------
        # 1) Save Fuel Record
        # -------------------------------------------
        record = {
            "vehicle_id": vehicle_oid,
            "date": date,                 # <--- SYSTEM TIME
            "quantity": quantity,
            "cost_per_liter": cost_per_liter,
            "total_cost": total_cost,
            "mileage": mileage,
            "station": station,
            "receipt_number": receipt_number,
            "trip_id": trip_oid,
            "recorded_by": current_user._id,
            "created_at": date            # <--- SYSTEM TIME
        }

        result = Database.get_collection("fuel").insert_one(record)

        # -------------------------------------------
        # 2) Finance Expense Entry (Linked to Fuel)
        # -------------------------------------------
        fuel_ref = receipt_number if receipt_number else f"FUEL-{result.inserted_id}"

        record_transaction(
            transaction_type="expense",
            category="fuel",
            amount=total_cost,
            description=f"Fuel purchase at {station} (Receipt: {fuel_ref})",
            payment_method="cash",
            reference=fuel_ref,
            related_id=result.inserted_id,
            recorded_by=current_user._id,
            date=date                   # <--- SYSTEM TIME
        )

        # -------------------------------------------
        # 3) Consumption Alerts
        # -------------------------------------------
        check_abnormal_consumption(vehicle_oid, mileage, quantity)

        log_audit(
            current_user._id,
            "fuel_add",
            f"Fuel added for vehicle {vehicle_oid}",
            str(result.inserted_id)
        )

        flash("Fuel record added successfully", "success")
        return redirect(url_for("fuel.index"))

    vehicles = list(Database.get_collection("vehicles").find({}))
    active_trips = list(Database.get_collection("trips").find({"status": "in_progress"}))

    return render_template("fuel/add.html", vehicles=vehicles, trips=active_trips)


# =====================================================
# VIEW FUEL RECORD
# =====================================================
@fuel_bp.route("/<fuel_id>")
@login_required
@manager_or_admin_required
def view(fuel_id):
    f_oid = _safe_oid(fuel_id)
    if not f_oid:
        flash("Invalid ID", "danger")
        return redirect(url_for("fuel.index"))

    fuel_record = Database.get_collection("fuel").find_one({"_id": f_oid})
    if not fuel_record:
        flash("Record not found", "danger")
        return redirect(url_for("fuel.index"))

    vehicle = Database.get_collection("vehicles").find_one(
        {"_id": _safe_oid(fuel_record.get("vehicle_id"))}
    )

    trip = None
    if fuel_record.get("trip_id"):
        trip = Database.get_collection("trips").find_one(
            {"_id": _safe_oid(fuel_record["trip_id"])}
        )

    return render_template(
        "fuel/view.html",
        fuel_record=fuel_record,
        vehicle=vehicle,
        trip=trip,
    )


# =====================================================
# DELETE FUEL RECORD
# =====================================================
@fuel_bp.route("/<fuel_id>/delete", methods=["POST"])
@login_required
@manager_or_admin_required
def delete(fuel_id):
    f_oid = _safe_oid(fuel_id)
    if not f_oid:
        flash("Invalid fuel ID", "danger")
        return redirect(url_for("fuel.index"))

    Database.get_collection("fuel").delete_one({"_id": f_oid})

    log_audit(
        current_user._id,
        "fuel_delete",
        f"Deleted fuel record",
        fuel_id
    )

    flash("Fuel record deleted successfully", "success")
    return redirect(url_for("fuel.index"))


# =====================================================
# VEHICLE FUEL CONSUMPTION ANALYSIS
# =====================================================
@fuel_bp.route("/vehicle/<vehicle_id>/consumption")
@login_required
@manager_or_admin_required
def vehicle_consumption(vehicle_id):
    v_oid = _safe_oid(vehicle_id)
    if not v_oid:
        flash("Invalid vehicle ID", "danger")
        return redirect(url_for("fuel.index"))

    records = list(
        Database.get_collection("fuel")
        .find({"vehicle_id": v_oid})
        .sort("mileage", -1)
    )

    if len(records) < 2:
        flash("Not enough fuel records", "warning")
        return redirect(url_for("fuel.index"))

    consumption_data = []

    for i in range(len(records) - 1):
        curr = records[i]
        prev = records[i + 1]

        distance = curr["mileage"] - prev["mileage"]
        if distance <= 0:
            continue

        cons = calculate_fuel_consumption(distance, curr["quantity"])

        consumption_data.append({
            "date": curr["date"],
            "distance": distance,
            "fuel_used": curr["quantity"],
            "consumption": cons,
            "cost": curr["total_cost"],
        })

    vehicle = Database.get_collection("vehicles").find_one({"_id": v_oid})

    return render_template(
        "fuel/consumption.html",
        vehicle=vehicle,
        consumption_data=consumption_data
    )


# =====================================================
# ABNORMAL FUEL CONSUMPTION CHECK
# =====================================================
def check_abnormal_consumption(vehicle_oid, curr_mileage, fuel_qty):
    fuel_col = Database.get_collection("fuel")

    prev = fuel_col.find_one(
        {"vehicle_id": vehicle_oid, "mileage": {"$lt": curr_mileage}},
        sort=[("mileage", -1)]
    )

    if not prev:
        return

    distance = curr_mileage - prev["mileage"]
    if distance <= 0:
        return

    consumption = calculate_fuel_consumption(distance, fuel_qty)

    recent = list(
        fuel_col.find({"vehicle_id": vehicle_oid})
        .sort("date", -1)
        .limit(10)
    )

    if len(recent) < 3:
        return

    values = []
    for i in range(len(recent) - 1):
        c = recent[i]
        p = recent[i + 1]
        d = c["mileage"] - p["mileage"]
        if d > 0:
            values.append(calculate_fuel_consumption(d, c["quantity"]))

    if not values:
        return

    avg = sum(values) / len(values)

    if consumption > avg * Config.FUEL_ABNORMAL_CONSUMPTION:
        admins = Database.get_collection("users").find(
            {"role": {"$in": ["admin", "manager"]}}
        )

        vehicle = Database.get_collection("vehicles").find_one({"_id": vehicle_oid})
        if not vehicle:
            return

        for adm in admins:
            send_notification(
                str(adm["_id"]),
                "Abnormal Fuel Consumption Detected",
                (
                    f"Vehicle {vehicle['registration_number']} fuel usage is high.\n"
                    f"Current: {consumption:.2f} L/100km | "
                    f"Avg: {avg:.2f} L/100km"
                ),
                "warning",
            )


# =====================================================
# FUEL ANALYTICS SUMMARY
# =====================================================
@fuel_bp.route("/analytics")
@login_required
@manager_or_admin_required
def analytics():
    days = int(request.args.get("days", 30))
    start_date = _now() - timedelta(days=days)

    fuel_col = Database.get_collection("fuel")

    total_stats = list(fuel_col.aggregate([
        {"$match": {"date": {"$gte": start_date}}},
        {"$group": {
            "_id": None,
            "total_quantity": {"$sum": "$quantity"},
            "total_cost": {"$sum": "$total_cost"},
            "count": {"$sum": 1}
        }}
    ]))

    vehicle_stats = list(fuel_col.aggregate([
        {"$match": {"date": {"$gte": start_date}}},
        {"$group": {
            "_id": "$vehicle_id",
            "total_quantity": {"$sum": "$quantity"},
            "total_cost": {"$sum": "$total_cost"},
            "count": {"$sum": 1},
        }}
    ]))

    vehicles = Database.get_collection("vehicles")

    for v in vehicle_stats:
        veh = vehicles.find_one({"_id": _safe_oid(v["_id"])})

        v["vehicle_name"] = (
            f"{veh['make']} {veh['model']} ({veh['registration_number']})"
            if veh else "Unknown"
        )

    return render_template(
        "fuel/analytics.html",
        total_stats=total_stats[0] if total_stats else None,
        vehicle_stats=vehicle_stats,
        days=days
    )
