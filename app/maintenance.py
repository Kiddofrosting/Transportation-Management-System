from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.database import Database
from app.utils import (
    log_audit,
    send_notification,
    record_transaction,
    safe_objectid,
)
from datetime import datetime, timezone

maintenance_bp = Blueprint("maintenance", __name__)


# =========================================================
# TIME HELPER
# =========================================================
def now():
    return datetime.now(timezone.utc)


# =========================================================
# SAFE OBJECTID WRAPPER
# =========================================================
def safe_oid(value):
    return safe_objectid(value)

def _safe_oid(value):
    return safe_oid(value)

def _oid_equal(a, b):
    oid_a = safe_oid(a)
    oid_b = safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False


# =========================================================
# LIST MAINTENANCE
# =========================================================
@maintenance_bp.route("/")
@login_required
@manager_or_admin_required
def index():
    page = request.args.get("page", 1, type=int)
    per_page = 20

    status_filter = request.args.get("status", "")
    vehicle_filter = request.args.get("vehicle", "")

    maintenance_col = Database.get_collection("maintenance")
    vehicles_col = Database.get_collection("vehicles")

    query = {}

    if status_filter:
        query["status"] = status_filter

    if vehicle_filter:
        v_oid = safe_oid(vehicle_filter)
        if v_oid:
            query["vehicle_id"] = v_oid

    total = maintenance_col.count_documents(query)

    records = (
        maintenance_col.find(query)
        .sort("scheduled_date", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    results = []
    for rec in records:
        veh = vehicles_col.find_one({"_id": safe_oid(rec.get("vehicle_id"))})
        rec["vehicle_name"] = (
            f"{veh['make']} {veh['model']} ({veh['registration_number']})"
            if veh else "Unknown Vehicle"
        )
        rec["_id"] = str(rec["_id"])
        results.append(rec)

    total_pages = (total + per_page - 1) // per_page
    vehicles = list(vehicles_col.find({}))

    return render_template(
        "maintenance/index.html",
        maintenance_records=results,
        vehicles=vehicles,
        page=page,
        total_pages=total_pages,
        status_filter=status_filter,
        vehicle_filter=vehicle_filter,
    )


# =========================================================
# ADD / SCHEDULE MAINTENANCE
# =========================================================
@maintenance_bp.route("/add", methods=["GET", "POST"])
@login_required
@manager_or_admin_required
def add():
    if request.method == "POST":

        # Validate vehicle
        v_oid = safe_oid(request.form.get("vehicle_id"))
        if not v_oid:
            flash("Invalid vehicle selected.", "danger")
            return redirect(url_for("maintenance.add"))

        # Validate date
        scheduled_date_str = request.form.get("scheduled_date")
        if not scheduled_date_str:
            flash("Scheduled date is required.", "danger")
            return redirect(url_for("maintenance.add"))

        try:
            scheduled_date = datetime.fromisoformat(scheduled_date_str)
        except Exception:
            flash("Invalid scheduled date.", "danger")
            return redirect(url_for("maintenance.add"))

        maintenance_type = request.form.get("maintenance_type")
        description = request.form.get("description")
        estimated_cost = float(request.form.get("estimated_cost", 0))

        record = {
            "vehicle_id": v_oid,
            "maintenance_type": maintenance_type,
            "scheduled_date": scheduled_date,
            "description": description,
            "estimated_cost": estimated_cost,
            "status": "scheduled",
            "scheduled_by": current_user._id,
            "created_at": now(),
        }

        res = Database.get_collection("maintenance").insert_one(record)

        # Auto-update vehicle status if maintenance starts today
        if scheduled_date.date() == now().date():
            Database.get_collection("vehicles").update_one(
                {"_id": v_oid},
                {"$set": {"status": "maintenance"}},
            )

        log_audit(
            current_user._id,
            "maintenance_schedule",
            f"Scheduled maintenance for vehicle {v_oid}",
            str(res.inserted_id),
        )

        flash("Maintenance scheduled successfully", "success")
        return redirect(url_for("maintenance.index"))

    vehicles = list(Database.get_collection("vehicles").find({}))
    return render_template("maintenance/add.html", vehicles=vehicles)


# =========================================================
# VIEW A MAINTENANCE RECORD
# =========================================================
@maintenance_bp.route("/<maintenance_id>")
@login_required
@manager_or_admin_required
def view(maintenance_id):
    m_oid = safe_oid(maintenance_id)
    if not m_oid:
        flash("Invalid maintenance ID", "danger")
        return redirect(url_for("maintenance.index"))

    record = Database.get_collection("maintenance").find_one({"_id": m_oid})
    if not record:
        flash("Maintenance record not found", "danger")
        return redirect(url_for("maintenance.index"))

    vehicle = Database.get_collection("vehicles").find_one(
        {"_id": safe_oid(record.get("vehicle_id"))}
    )

    return render_template(
        "maintenance/view.html",
        maintenance_record=record,
        vehicle=vehicle,
    )


# =========================================================
# COMPLETE MAINTENANCE + FINANCE EXPENSE
# =========================================================
@maintenance_bp.route("/<maintenance_id>/complete", methods=["POST"])
@login_required
@manager_or_admin_required
def complete(maintenance_id):
    m_oid = safe_oid(maintenance_id)
    if not m_oid:
        return jsonify({"error": "Invalid maintenance ID"}), 400

    data = request.json or {}
    actual_cost = float(data.get("actual_cost", 0))
    notes = data.get("notes", "")
    parts_replaced = data.get("parts_replaced", [])

    record = Database.get_collection("maintenance").find_one({"_id": m_oid})
    if not record:
        return jsonify({"error": "Maintenance record not found"}), 404

    Database.get_collection("maintenance").update_one(
        {"_id": m_oid},
        {
            "$set": {
                "status": "completed",
                "completed_date": now(),
                "actual_cost": actual_cost,
                "completion_notes": notes,
                "parts_replaced": parts_replaced,
                "completed_by": current_user._id,
            }
        },
    )

    # Restore vehicle status
    v_oid = safe_oid(record.get("vehicle_id"))
    if v_oid:
        Database.get_collection("vehicles").update_one(
            {"_id": v_oid}, {"$set": {"status": "available"}}
        )

    # Finance entry
    if actual_cost > 0:
        record_transaction(
            transaction_type="expense",
            category="maintenance",
            amount=actual_cost,
            description=f"Completed {record.get('maintenance_type')} maintenance",
            payment_method="cash",
            reference=f"MTN{str(m_oid)[:6]}",
            related_id=m_oid,
            recorded_by=current_user._id,
            date=now(),
        )

    log_audit(
        current_user._id,
        "maintenance_complete",
        f"Completed maintenance {maintenance_id}",
        maintenance_id,
    )

    return jsonify({"success": True, "message": "Maintenance marked as complete"})


# =========================================================
# CANCEL MAINTENANCE
# =========================================================
@maintenance_bp.route("/<maintenance_id>/cancel", methods=["POST"])
@login_required
@manager_or_admin_required
def cancel(maintenance_id):
    m_oid = safe_oid(maintenance_id)
    if not m_oid:
        return jsonify({"error": "Invalid maintenance ID"}), 400

    reason = request.json.get("reason", "")

    record = Database.get_collection("maintenance").find_one({"_id": m_oid})
    if not record:
        return jsonify({"error": "Maintenance record not found"}), 404

    Database.get_collection("maintenance").update_one(
        {"_id": m_oid},
        {
            "$set": {
                "status": "cancelled",
                "cancellation_reason": reason,
                "cancelled_at": now(),
                "cancelled_by": current_user._id,
            }
        },
    )

    log_audit(
        current_user._id,
        "maintenance_cancel",
        f"Cancelled maintenance {maintenance_id}",
        maintenance_id,
    )

    return jsonify({"success": True, "message": "Maintenance cancelled"})


# =========================================================
# BREAKDOWN REPORT
# =========================================================
@maintenance_bp.route("/breakdown", methods=["GET", "POST"])
@login_required
def report_breakdown():
    vehicles_col = Database.get_collection("vehicles")
    maintenance_col = Database.get_collection("maintenance")

    if request.method == "POST":
        v_oid = safe_oid(request.form.get("vehicle_id"))

        location = request.form.get("location")
        description = request.form.get("description")
        severity = request.form.get("severity", "medium")

        record = {
            "vehicle_id": v_oid,
            "maintenance_type": "breakdown",
            "scheduled_date": now(),
            "description": f"Breakdown at {location}: {description}",
            "severity": severity,
            "status": "scheduled",
            "reported_by": current_user._id,
            "created_at": now(),
        }

        res = maintenance_col.insert_one(record)
        breakdown_id = str(res.inserted_id)

        # Mark vehicle unavailable
        if v_oid:
            vehicles_col.update_one({"_id": v_oid}, {"$set": {"status": "maintenance"}})

        # Notify managers
        vehicle = vehicles_col.find_one({"_id": v_oid}) if v_oid else None
        if vehicle:
            managers = Database.get_collection("users").find(
                {"role": {"$in": ["admin", "manager"]}}
            )
            for m in managers:
                send_notification(
                    str(m["_id"]),
                    "Vehicle Breakdown Reported",
                    f"Vehicle {vehicle['registration_number']} broke down at {location}",
                    "danger",
                )

        log_audit(
            current_user._id,
            "breakdown_report",
            f"Reported breakdown for vehicle {v_oid}",
            breakdown_id,
        )

        flash("Breakdown reported successfully!", "success")
        return redirect(url_for("maintenance.view", maintenance_id=breakdown_id))

    # Drivers only see their active trip vehicle
    if current_user.role == "driver":
        trip = Database.get_collection("trips").find_one(
            {
                "driver_id": current_user._id,
                "status": "in_progress",
            }
        )
        if trip:
            v_oid = safe_oid(trip.get("vehicle_id"))
            vehicles = [vehicles_col.find_one({"_id": v_oid})] if v_oid else []
        else:
            vehicles = []
    else:
        vehicles = list(vehicles_col.find({}))

    return render_template("maintenance/report_breakdown.html", vehicles=vehicles)


# =========================================================
# MAINTENANCE ALERTS
# =========================================================
@maintenance_bp.route("/alerts")
@login_required
@manager_or_admin_required
def alerts():
    from config import Config

    vehicles = list(Database.get_collection("vehicles").find({}))
    alerts = []

    for v in vehicles:

        # Service reminders
        if v.get("service_due_date"):
            days = (v["service_due_date"] - now()).days
            if 0 <= days <= Config.MAINTENANCE_ALERT_DAYS:
                alerts.append(
                    {
                        "vehicle_id": str(v["_id"]),
                        "vehicle_name": f"{v['make']} {v['model']} ({v['registration_number']})",
                        "type": "service_due",
                        "message": f"Service due in {days} days",
                        "priority": "high" if days <= 3 else "medium",
                        "due_date": v["service_due_date"],
                    }
                )

        # License expiration alerts
        if v.get("license_expiry"):
            days = (v["license_expiry"] - now()).days
            if 0 <= days <= 30:
                alerts.append(
                    {
                        "vehicle_id": str(v["_id"]),
                        "vehicle_name": f"{v['make']} {v['model']} ({v['registration_number']})",
                        "type": "license_expiry",
                        "message": f"License expires in {days} days",
                        "priority": "high" if days <= 7 else "medium",
                        "due_date": v["license_expiry"],
                    }
                )

    alerts.sort(key=lambda a: (a["priority"] != "high", a.get("due_date")))

    return render_template("maintenance/alerts.html", alerts=alerts)
