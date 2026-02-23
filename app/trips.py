# app/trips.py (GPS aligned to gps_service.save_gps_point)
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.models import Trip, Vehicle
from app.database import Database
from app.utils import (
    log_audit,
    send_notification,
    safe_objectid,
    record_transaction,
    calculate_trip_fare,
    generate_unique_id,
)
from app.services.gps_service import save_gps_point
from datetime import datetime, timezone, timedelta
from config import Config

trips_bp = Blueprint("trips", __name__)

# -----------------------
# Helpers
# -----------------------
def _safe_oid(value):
    return safe_objectid(value)

def _now():
    return datetime.now(timezone.utc)

def _oid_equal(a, b):
    a_oid = _safe_oid(a)
    b_oid = _safe_oid(b)
    return a_oid == b_oid if (a_oid and b_oid) else False

def load_trip_doc(trip_id):
    """
    Load trip using either:
      - MongoDB ObjectId
      - trip_id string (TRP123...)
    """
    trips = Database.get_collection("trips")

    # 1) Try ObjectId
    oid = safe_objectid(trip_id)
    if oid:
        doc = trips.find_one({"_id": oid})
        if doc:
            return doc

    # 2) Try loading by trip_id field
    doc = trips.find_one({"trip_id": str(trip_id)})
    if doc:
        return doc

    return None


def build_trip_from_doc(doc):
    """Convert MongoDB dict into Trip instance safely."""
    if not doc:
        return None

    try:
        cleaned = dict(doc)  # copy

        # Convert any string-like ObjectId
        if "_id" in cleaned:
            cleaned["_id"] = safe_objectid(cleaned["_id"])

        if "vehicle_id" in cleaned:
            cleaned["vehicle_id"] = safe_objectid(cleaned["vehicle_id"])

        if "driver_id" in cleaned:
            cleaned["driver_id"] = safe_objectid(cleaned["driver_id"])

        # Normalize timestamps (string → datetime)
        for key in ("scheduled_start", "scheduled_end",
                    "actual_start", "actual_end", "created_at"):
            if key in cleaned and isinstance(cleaned[key], str):
                try:
                    cleaned[key] = datetime.fromisoformat(cleaned[key])
                except:
                    cleaned[key] = None

        return Trip(**cleaned)

    except Exception as e:
        print("Trip build error:", e)
        return None


# -----------------------
# GPS DB helpers (aligned to gps_service)
# -----------------------
def get_latest_gps_point(trip_oid):
    gps_col = Database.get_collection("gps_tracking")
    try:
        latest = gps_col.find_one({"trip_id": safe_objectid(trip_oid)}, sort=[("timestamp", -1)])
        return latest
    except Exception:
        return None


def get_gps_history(trip_oid, minutes=60):
    """
    Return GPS points for trip_id within the last `minutes`.
    If minutes is None, return last N points (default 500) sorted ascending by timestamp.
    """
    gps_col = Database.get_collection("gps_tracking")
    try:
        if minutes:
            cutoff = _now() - timedelta(minutes=minutes)
            cursor = gps_col.find({"trip_id": safe_objectid(trip_oid), "timestamp": {"$gte": cutoff}}).sort("timestamp", 1).limit(500)
        else:
            cursor = gps_col.find({"trip_id": safe_objectid(trip_oid)}).sort("timestamp", 1).limit(500)
        return list(cursor)
    except Exception:
        return []


# -------------------------
# INDEX / LIST
# -------------------------
@trips_bp.route("/")
@login_required
def index():
    page = request.args.get("page", 1, type=int)
    per_page = 20
    status_filter = request.args.get("status", "")

    trips_col = Database.get_collection("trips")
    users_col = Database.get_collection("users")

    query = {}
    if status_filter:
        query["status"] = status_filter

    # Drivers only see their trips
    if getattr(current_user, "role", "") == "driver":
        query["driver_id"] = _safe_oid(current_user._id)

    total = trips_col.count_documents(query)

    trips_cursor = (
        trips_col.find(query)
        .sort("scheduled_start", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    trips_list = []
    for t in trips_cursor:
        try:
            t["_id"] = str(t["_id"])
        except Exception:
            pass

        # vehicle display
        v_oid = _safe_oid(t.get("vehicle_id"))
        vehicle = None
        if v_oid:
            try:
                vehicle = Vehicle.get_by_id(str(v_oid))
            except Exception:
                vehicle = None
        t["vehicle_info"] = f"{vehicle.make} {vehicle.model} ({vehicle.registration_number})" if vehicle else "Unknown Vehicle"

        # driver name
        d_oid = _safe_oid(t.get("driver_id"))
        d_doc = users_col.find_one({"_id": d_oid}) if d_oid else None
        t["driver_name"] = d_doc.get("full_name") if d_doc else "Unknown"

        # Latest GPS point (if exists) - show lat/lon quickly for listing
        try:
            latest = get_latest_gps_point(t.get("_id"))
            if latest:
                t["latest_location"] = {"lat": latest.get("latitude"), "lon": latest.get("longitude"), "speed": latest.get("speed"), "ts": latest.get("timestamp")}
        except Exception:
            pass

        trips_list.append(t)

    total_pages = (total + per_page - 1) // per_page

    return render_template("trips/index.html", trips=trips_list, page=page, total_pages=total_pages, status_filter=status_filter)


# -------------------------
# ADD TRIP (with route support)
# -------------------------
@trips_bp.route("/add", methods=["GET", "POST"])
@login_required
@manager_or_admin_required
def add():
    if request.method == "POST":
        vehicle_oid = _safe_oid(request.form.get("vehicle_id"))
        driver_oid = _safe_oid(request.form.get("driver_id"))
        origin = request.form.get("origin")
        destination = request.form.get("destination")

        if not vehicle_oid:
            flash("Invalid vehicle.", "danger")
            return redirect(url_for("trips.add"))
        if not driver_oid:
            flash("Invalid driver.", "danger")
            return redirect(url_for("trips.add"))

        # scheduled times
        try:
            scheduled_start = datetime.fromisoformat(request.form.get("scheduled_start"))
            if scheduled_start.tzinfo is None:
                scheduled_start = scheduled_start.replace(tzinfo=timezone.utc)
        except Exception:
            scheduled_start = _now()

        scheduled_end = None
        if request.form.get("scheduled_end"):
            try:
                scheduled_end = datetime.fromisoformat(request.form.get("scheduled_end"))
                if scheduled_end.tzinfo is None:
                    scheduled_end = scheduled_end.replace(tzinfo=timezone.utc)
            except Exception:
                scheduled_end = None

        # distance optionally provided; driver route points optionally provided (JSON string or form)
        try:
            distance = float(request.form.get("distance", 0) or 0)
        except Exception:
            distance = 0.0

        # Route: support optional waypoints JSON (list of {"latitude":..,"longitude":..})
        route = None
        route_raw = request.form.get("route")
        if route_raw:
            try:
                import json
                route = json.loads(route_raw)
                # basic validation: list of dicts with latitude & longitude
                if not isinstance(route, list):
                    route = None
            except Exception:
                route = None

        vehicle = Vehicle.get_by_id(str(vehicle_oid))
        if not vehicle or getattr(vehicle, "status", "") not in ("available", "assigned"):
            flash("Vehicle not available.", "danger")
            return redirect(url_for("trips.add"))

        drivers_col = Database.get_collection("drivers")
        driver_doc = drivers_col.find_one({"user_id": driver_oid})
        if not driver_doc or driver_doc.get("status") != "available":
            flash("Driver not available.", "danger")
            return redirect(url_for("trips.add"))

        # Build trip dict and create Trip instance
        trip = Trip(
            vehicle_id=vehicle_oid,
            driver_id=driver_oid,
            origin=origin,
            destination=destination,
            scheduled_start=scheduled_start,
            scheduled_end=scheduled_end,
            distance=distance,
            route=route or [],  # store route waypoints if provided (Option C)
            status="scheduled",
            created_at=_now(),
            updated_at=_now(),
        )

        try:
            trip_id = trip.save()
        except Exception as e:
            flash("Failed to create trip.", "danger")
            log_audit(current_user._id, "trip_create_error", f"Error: {e}")
            return redirect(url_for("trips.add"))

        # mark vehicle and driver assigned
        vehicle.status = "assigned"
        vehicle.save()

        drivers_col.update_one({"user_id": driver_oid}, {"$set": {"status": "assigned"}})

        log_audit(current_user._id, "trip_create", f"Created trip {trip.trip_id}", trip_id)
        try:
            send_notification(str(driver_oid), "New Trip Assigned", f"You have been assigned a trip from {origin} to {destination}", "info")
        except Exception:
            pass

        flash("Trip created.", "success")
        return redirect(url_for("trips.view", trip_id=trip_id))

    vehicles_col = Database.get_collection("vehicles")
    drivers_col = Database.get_collection("drivers")
    users_col = Database.get_collection("users")

    available_vehicles = []
    for v in vehicles_col.find({"status": "available"}):
        v["_id"] = str(v["_id"])
        available_vehicles.append(v)

    available_drivers = []
    for d in drivers_col.find({"status": "available"}):
        user_doc = users_col.find_one({"_id": _safe_oid(d.get("user_id"))})
        if user_doc:
            d["_id"] = str(d["_id"])
            user_doc["_id"] = str(user_doc["_id"])
            d["user_info"] = user_doc
            available_drivers.append(d)

    return render_template("trips/add.html", vehicles=available_vehicles, drivers=available_drivers)


# -------------------------
# VIEW TRIP (includes GPS data)
# -------------------------
@trips_bp.route("/<trip_id>")
@login_required
def view(trip_id):
    doc = load_trip_doc(trip_id)
    if not doc:
        flash("Trip not found", "danger")
        return redirect(url_for("trips.index"))

    trip = build_trip_from_doc(doc)
    if not trip:
        flash("Trip load failed", "danger")
        return redirect(url_for("trips.index"))

    # restrict drivers to their own trips
    if getattr(current_user, "role", "") == "driver" and not _oid_equal(trip.driver_id, current_user._id):
        flash("Unauthorized", "danger")
        return redirect(url_for("trips.index"))

    vehicle = Vehicle.get_by_id(str(_safe_oid(trip.vehicle_id))) if trip.vehicle_id else None
    users_col = Database.get_collection("users")
    driver = users_col.find_one({"_id": _safe_oid(trip.driver_id)}) if trip.driver_id else None

    parcels_col = Database.get_collection("parcels")
    trip_oid = _safe_oid(doc.get("_id")) or doc.get("_id")
    parcels = list(parcels_col.find({"$or": [{"trip_id": trip_oid}, {"trip_id": str(doc.get("_id"))}] }))

    # GPS history (last 24 hours by default)
    try:
        history = get_gps_history(doc.get("_id"), minutes=1440)
    except Exception:
        history = []

    # latest point
    try:
        latest = get_latest_gps_point(doc.get("_id"))
    except Exception:
        latest = None

    return render_template("trips/view.html", trip=trip, vehicle=vehicle, driver=driver, parcels=parcels, gps_history=history, gps_latest=latest)


# -------------------------
# START TRIP
# -------------------------
@trips_bp.route("/<trip_id>/start", methods=["POST"])
@login_required
def start_trip(trip_id):
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    trip = build_trip_from_doc(doc)
    if not trip:
        return jsonify({"error": "Trip load failed"}), 500

    if getattr(current_user, "role", "") == "driver" and not _oid_equal(trip.driver_id, current_user._id):
        return jsonify({"error": "Unauthorized"}), 403

    if trip.status != "scheduled":
        return jsonify({"error": "Trip cannot be started"}), 400

    start_mileage = None
    if request.is_json:
        start_mileage = request.json.get("start_mileage")
    else:
        start_mileage = request.form.get("start_mileage")

    try:
        start_mileage = int(start_mileage) if start_mileage is not None else None
    except Exception:
        start_mileage = None

    trip.actual_start = _now()
    trip.start_mileage = start_mileage
    trip.status = "in_progress"
    trip.updated_at = _now()
    trip.save()

    vehicle = Vehicle.get_by_id(str(trip.vehicle_id))
    if vehicle:
        vehicle.status = "in_use"
        vehicle.save()

    drivers_col = Database.get_collection("drivers")
    drivers_col.update_one({"user_id": _safe_oid(trip.driver_id)}, {"$set": {"status": "on_trip"}})

    log_audit(current_user._id, "trip_start", f"Started trip {trip.trip_id}", str(doc.get("_id")))
    return jsonify({"success": True})


# -------------------------
# END TRIP
# -------------------------
@trips_bp.route("/<trip_id>/end", methods=["POST"])
@login_required
def end_trip(trip_id):
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    trip = build_trip_from_doc(doc)
    if not trip:
        return jsonify({"error": "Trip load failed"}), 500

    if getattr(current_user, "role", "") == "driver" and not _oid_equal(trip.driver_id, current_user._id):
        return jsonify({"error": "Unauthorized"}), 403

    if trip.status != "in_progress":
        return jsonify({"error": "Trip is not in progress"}), 400

    # Get payload
    if request.is_json:
        end_mileage = request.json.get("end_mileage")
        fuel_consumed = request.json.get("fuel_consumed", 0)
        fuel_cost_per_l = request.json.get("fuel_cost_per_liter")
        notes = request.json.get("notes", "")
        payment_method = request.json.get("payment_method")
        fuel_payment_method = request.json.get("fuel_payment_method")
        payout_method = request.json.get("payout_method")
    else:
        end_mileage = request.form.get("end_mileage")
        fuel_consumed = request.form.get("fuel_consumed", 0)
        fuel_cost_per_l = request.form.get("fuel_cost_per_liter")
        notes = request.form.get("notes", "")
        payment_method = request.form.get("payment_method")
        fuel_payment_method = request.form.get("fuel_payment_method")
        payout_method = request.form.get("payout_method")

    try:
        end_mileage = int(end_mileage) if end_mileage is not None else None
    except:
        end_mileage = None

    try:
        fuel_consumed = float(fuel_consumed) if fuel_consumed is not None else 0.0
    except:
        fuel_consumed = 0.0

    # Update trip basic info
    trip.actual_end = _now()
    trip.end_mileage = end_mileage
    trip.fuel_consumed = fuel_consumed
    trip.notes = notes
    trip.status = "completed"
    trip.updated_at = _now()

    # Calculate distance
    start_m = trip.start_mileage or 0
    driven_dist = (end_mileage - start_m) if (end_mileage is not None and start_m is not None) else 0

    # CRITICAL: Use driven distance if trip.distance not set
    if not trip.distance or trip.distance == 0:
        trip.distance = driven_dist

    # Save trip before finance operations
    trip.save()

    # Update vehicle
    vehicle = Vehicle.get_by_id(str(trip.vehicle_id))
    if vehicle:
        vehicle.status = "available"
        if end_mileage is not None:
            try:
                vehicle.mileage = int(end_mileage)
            except:
                pass
        vehicle.save()

    # Update driver
    drivers_col = Database.get_collection("drivers")
    try:
        drivers_col.update_one(
            {"user_id": _safe_oid(trip.driver_id)},
            {
                "$set": {"status": "available"},
                "$inc": {"total_trips": 1, "total_distance": driven_dist}
            }
        )
    except:
        pass

    # ============================================================
    # FINANCE RECORDING - FIXED VERSION (unchanged)
    # ============================================================
    tx_ids = []
    total_expenses = 0.0
    expenses_breakdown = {}

    try:
        # 1. CALCULATE REVENUE from trip fare + parcel revenue
        distance_km = trip.distance if trip.distance > 0 else driven_dist
        trip_fare = calculate_trip_fare(distance_km)

        # Add parcel revenue
        parcels_col = Database.get_collection("parcels")
        trip_oid = _safe_oid(doc.get("_id"))

        parcel_revenue = 0.0
        if trip_oid:
            parcel_agg = list(parcels_col.aggregate([
                {"$match": {
                    "$or": [
                        {"trip_id": trip_oid},
                        {"trip_id": str(doc.get("_id"))}
                    ],
                    "payment_status": "paid"
                }},
                {"$group": {"_id": None, "total": {"$sum": "$price"}}}
            ]))
            parcel_revenue = float(parcel_agg[0]["total"]) if parcel_agg else 0.0

        total_revenue = trip_fare + parcel_revenue

        # Record trip fare as income
        rev_tx_id = record_transaction(
            transaction_type="income",
            category="trip",
            amount=trip_fare,
            description=f"Trip {trip.trip_id} fare revenue ({distance_km} km)",
            payment_method=payment_method or "cash",
            reference=trip.trip_id,
            related_id=trip_oid,
            recorded_by=current_user._id,
            date=_now(),
            meta={
                "trip_id": str(doc.get("_id")),
                "vehicle_id": str(trip.vehicle_id),
                "driver_id": str(trip.driver_id),
                "distance_km": distance_km
            }
        )
        if rev_tx_id:
            tx_ids.append(str(rev_tx_id))

        # 2. DRIVER PAYOUT (EXPENSE)
        driver_commission_pct = float(getattr(Config, "DRIVER_COMMISSION_PERCENTAGE", 55))
        driver_payout = round(total_revenue * (driver_commission_pct / 100.0), 2)

        if driver_payout > 0:
            payout_tx = record_transaction(
                transaction_type="expense",
                category="driver_payout",
                amount=driver_payout,
                description=f"Driver commission for trip {trip.trip_id} ({driver_commission_pct}% of {total_revenue})",
                payment_method=payout_method or "pending",
                reference=f"PAYOUT-{trip.trip_id}",
                related_id=trip_oid,
                recorded_by=current_user._id,
                meta={
                    "driver_id": str(trip.driver_id),
                    "commission_pct": driver_commission_pct,
                    "total_revenue": total_revenue
                },
                date=_now()
            )
            if payout_tx:
                tx_ids.append(str(payout_tx))
                total_expenses += driver_payout
                expenses_breakdown["driver_payout"] = driver_payout

        trip.driver_payout_amount = driver_payout

        # 3. FUEL EXPENSE
        if fuel_consumed and fuel_cost_per_l:
            try:
                total_fuel_cost = float(fuel_consumed) * float(fuel_cost_per_l)
                fuel_tx = record_transaction(
                    transaction_type="expense",
                    category="fuel",
                    amount=total_fuel_cost,
                    description=f"Fuel for trip {trip.trip_id} ({fuel_consumed}L @ {fuel_cost_per_l}/L)",
                    payment_method=fuel_payment_method or "cash",
                    reference=f"FUEL-{trip.trip_id}",
                    related_id=trip_oid,
                    recorded_by=current_user._id,
                    meta={
                        "liters": fuel_consumed,
                        "cost_per_liter": float(fuel_cost_per_l),
                        "vehicle_id": str(trip.vehicle_id)
                    },
                    date=_now()
                )
                if fuel_tx:
                    tx_ids.append(str(fuel_tx))
                    total_expenses += total_fuel_cost
                    expenses_breakdown["fuel"] = total_fuel_cost
            except:
                pass

        # 4. DEPRECIATION (if enabled)
        if getattr(Config, "ENABLE_MILEAGE_DEPRECIATION", False) and driven_dist > 0:
            try:
                dep_rate = float(getattr(Config, "DEPRECIATION_RATE_PER_KM", 5.0))
                dep_amount = round(driven_dist * dep_rate, 2)

                dep_tx = record_transaction(
                    transaction_type="expense",
                    category="depreciation",
                    amount=dep_amount,
                    description=f"Vehicle depreciation for trip {trip.trip_id} ({driven_dist} km)",
                    related_id=trip_oid,
                    recorded_by=current_user._id,
                    meta={
                        "distance_km": driven_dist,
                        "rate_per_km": dep_rate,
                        "vehicle_id": str(trip.vehicle_id)
                    },
                    date=_now()
                )
                if dep_tx:
                    tx_ids.append(str(dep_tx))
                    total_expenses += dep_amount
                    expenses_breakdown["depreciation"] = dep_amount
            except:
                pass

        # 5. MAINTENANCE ALLOCATION (if enabled)
        maint_rate = getattr(Config, "MAINTENANCE_COST_PER_KM", None)
        if maint_rate and driven_dist > 0:
            try:
                maint_rate = float(maint_rate)
                maint_amt = round(driven_dist * maint_rate, 2)

                maint_tx = record_transaction(
                    transaction_type="expense",
                    category="maintenance_allocation",
                    amount=maint_amt,
                    description=f"Maintenance reserve for trip {trip.trip_id} ({driven_dist} km)",
                    related_id=trip_oid,
                    recorded_by=current_user._id,
                    meta={
                        "distance_km": driven_dist,
                        "rate_per_km": maint_rate,
                        "vehicle_id": str(trip.vehicle_id)
                    },
                    date=_now()
                )
                if maint_tx:
                    tx_ids.append(str(maint_tx))
                    total_expenses += maint_amt
                    expenses_breakdown["maintenance_allocation"] = maint_amt
            except:
                pass

        # Update trip with financial summary
        trip.revenue = total_revenue
        trip.total_expenses = total_expenses
        trip.expenses_breakdown = expenses_breakdown
        trip.finance_transactions = tx_ids
        trip.updated_at = _now()
        trip.save()

        log_audit(current_user._id, "trip_complete_finance",
                  f"Trip {trip.trip_id} completed: Revenue={total_revenue}, Expenses={total_expenses}, Profit={total_revenue - total_expenses}",
                  str(doc.get("_id")))

    except Exception as e:
        log_audit(current_user._id, "trip_finance_error",
                  f"Error recording finances for trip {trip.trip_id}: {str(e)}",
                  str(doc.get("_id")))

    log_audit(current_user._id, "trip_end", f"Completed trip {trip.trip_id}", str(doc.get("_id")))

    return jsonify({
        "success": True,
        "trip_id": str(doc.get("_id")),
        "revenue": total_revenue if 'total_revenue' in locals() else 0,
        "expenses": total_expenses,
        "transactions_created": len(tx_ids)
    })


# -------------------------
# CANCEL TRIP
# -------------------------
@trips_bp.route("/<trip_id>/cancel", methods=["POST"])
@login_required
@manager_or_admin_required
def cancel_trip(trip_id):
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    trip = build_trip_from_doc(doc)
    if not trip:
        return jsonify({"error": "Trip load failed"}), 500

    if trip.status == "completed":
        return jsonify({"error": "Cannot cancel completed trip"}), 400

    reason = (request.json.get("reason") if request.is_json else request.form.get("reason", ""))

    trip.status = "cancelled"
    trip.notes = f"Cancelled: {reason}"
    trip.updated_at = _now()
    trip.save()

    vehicle = Vehicle.get_by_id(str(trip.vehicle_id)) if trip.vehicle_id else None
    if vehicle:
        vehicle.status = "available"
        vehicle.save()

    drivers_col = Database.get_collection("drivers")
    drivers_col.update_one({"user_id": _safe_oid(trip.driver_id)}, {"$set": {"status": "available"}})

    # Attempt reversing finance txs (best-effort) - similar logic as before
    reversal_ids = []
    try:
        tx_ids = trip.finance_transactions or []
        tx_col = Database.get_collection("transactions")
        for tx in tx_ids:
            try:
                orig = None
                oid = _safe_oid(tx)
                if oid:
                    orig = tx_col.find_one({"_id": oid})
                if not orig:
                    orig = tx_col.find_one({"transaction_id": tx}) or tx_col.find_one({"_id": tx})
                if not orig:
                    continue

                reversal = {
                    "transaction_id": generate_unique_id("TXN_REV"),
                    "type": "expense" if orig.get("type") == "income" else "income",
                    "category": f"reversal_{orig.get('category')}",
                    "amount": orig.get("amount", 0),
                    "currency": orig.get("currency", getattr(Config, "CURRENCY", "KES")),
                    "date": _now(),
                    "description": f"Reversal of {orig.get('transaction_id')} due to trip cancellation",
                    "payment_method": None,
                    "reference": f"REV-{orig.get('transaction_id')}",
                    "related_id": _safe_oid(doc.get("_id")),
                    "recorded_by": _safe_oid(current_user._id),
                    "created_at": _now(),
                    "meta": {"reversed_tx": str(orig.get("_id"))}
                }
                rid = tx_col.insert_one(reversal).inserted_id
                reversal_ids.append(rid)
            except Exception:
                continue

        if reversal_ids:
            try:
                trip.mark_finance_reversed([str(r) for r in reversal_ids])
            except Exception:
                try:
                    Database.get_collection("trips").update_one(
                        {"_id": _safe_oid(doc.get("_id"))},
                        {"$set": {"finance_reversed": True}, "$push": {"finance_transactions": {"$each": [str(r) for r in reversal_ids]}}}
                    )
                except Exception:
                    pass
    except Exception:
        pass

    try:
        send_notification(str(trip.driver_id), "Trip Cancelled", f"Trip {trip.trip_id} has been cancelled. Reason: {reason}", "warning")
    except Exception:
        pass

    log_audit(current_user._id, "trip_cancel", f"Cancelled trip {trip.trip_id}: {reason}", str(doc.get("_id")))
    return jsonify({"success": True})


# -------------------------
# GPS / LOCATION UPDATE (driver posts live location)
# -------------------------
@trips_bp.route("/<trip_id>/location", methods=["POST"])
@login_required
def update_location(trip_id):
    """
    Endpoint for drivers to post current GPS location.
    Uses central save_gps_point() to insert into gps_tracking and
    update trip/parcel snapshots (model-aligned).
    Accepts JSON: { latitude, longitude, speed, heading, timestamp (ISO) }
    """
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    trip = build_trip_from_doc(doc)
    if not trip:
        return jsonify({"error": "Trip load failed"}), 500

    if getattr(current_user, "role", "") == "driver" and not _oid_equal(trip.driver_id, current_user._id):
        return jsonify({"error": "Unauthorized"}), 403

    payload = request.get_json(force=True, silent=True) or request.form or {}
    # flexible keys
    lat_raw = payload.get("latitude") or payload.get("lat") or payload.get("latitude_deg")
    lon_raw = payload.get("longitude") or payload.get("lon") or payload.get("longitude_deg")

    try:
        lat = float(lat_raw)
        lon = float(lon_raw)
    except Exception:
        return jsonify({"error": "Invalid coordinates"}), 400

    # optional speed
    try:
        speed = float(payload.get("speed")) if payload.get("speed") is not None else None
    except Exception:
        speed = None

    status = payload.get("status")
    heading = payload.get("heading")

    # optional timestamp parsing
    ts = None
    if payload.get("timestamp"):
        try:
            ts = datetime.fromisoformat(payload.get("timestamp"))
        except Exception:
            ts = None

    # Delegate to gps_service.save_gps_point which validates coordinates and updates snapshots
    try:
        result = save_gps_point(
            trip_id=doc.get("_id"),
            driver_id=getattr(current_user, "_id", None),
            vehicle_id=trip.vehicle_id,
            latitude=lat,
            longitude=lon,
            speed=speed,
            status=status,
            timestamp=ts
        )
    except Exception as e:
        # log and return error
        log_audit(getattr(current_user, "_id", "system"), "gps_service_error", f"Exception saving gps: {e}", str(doc.get("_id")))
        return jsonify({"error": "gps_service_failed"}), 500

    if not result.get("success"):
        # pass back detail from service
        return jsonify({"success": False, "error": result.get("error"), "detail": result.get("detail")}), 400

    # also store a lightweight summary on trip record for very fast access (non-destructive)
    try:
        Database.get_collection("trips").update_one(
            {"_id": _safe_oid(doc.get("_id"))},
            {"$set": {
                "current_location": {
                    "latitude": lat,
                    "longitude": lon,
                    "speed": speed,
                    "heading": heading,
                    "timestamp": datetime.fromisoformat(result.get("timestamp")) if result.get("timestamp") else _now()
                },
                "updated_at": _now()
            }}
        )
    except Exception:
        # don't fail the request if this secondary update fails
        pass

    return jsonify({
        "success": True,
        "gps_id": result.get("gps_id"),
        "timestamp": result.get("timestamp")
    })


# -------------------------
# GPS API: latest point for trip
# -------------------------
@trips_bp.route("/<trip_id>/gps/latest")
@login_required
def gps_latest(trip_id):
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    try:
        latest = get_latest_gps_point(doc.get("_id"))
        if not latest:
            return jsonify({"latest": None})
        # normalize ObjectId timestamp, etc.
        latest_out = {
            "_id": str(latest.get("_id")) if latest.get("_id") else None,
            "latitude": latest.get("latitude"),
            "longitude": latest.get("longitude"),
            "speed": latest.get("speed"),
            "status": latest.get("status"),
            "timestamp": latest.get("timestamp").isoformat() if latest.get("timestamp") else None
        }
        return jsonify({"latest": latest_out})
    except Exception:
        return jsonify({"latest": None})


# -------------------------
# GPS API: history for trip
# -------------------------
@trips_bp.route("/<trip_id>/gps/history")
@login_required
def gps_history(trip_id):
    minutes = request.args.get("minutes", 60, type=int)
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    try:
        history = get_gps_history(doc.get("_id"), minutes=minutes)
        # normalize records
        out = []
        for p in history:
            out.append({
                "_id": str(p.get("_id")) if p.get("_id") else None,
                "latitude": p.get("latitude"),
                "longitude": p.get("longitude"),
                "speed": p.get("speed"),
                "status": p.get("status"),
                "timestamp": p.get("timestamp").isoformat() if p.get("timestamp") else None
            })
        return jsonify({"history": out})
    except Exception:
        return jsonify({"history": []})


# -------------------------
# Fleet / Map API: all active vehicle locations (for dashboard)
# -------------------------
@trips_bp.route("/map/fleet")
@login_required
def fleet_map():
    """
    Returns a list of active trips with current location to render on dashboard map.
    Only returns trips with recent GPS points (last X minutes).
    """
    minutes = request.args.get("minutes", 15, type=int)
    cutoff = _now() - timedelta(minutes=minutes)

    gps_col = Database.get_collection("gps_tracking")
    trips_col = Database.get_collection("trips")

    # get latest gps points for trips by aggregation (group by trip_id max timestamp)
    try:
        pipeline = [
            {"$match": {"timestamp": {"$gte": cutoff}}},
            {"$sort": {"timestamp": -1}},
            {"$group": {
                "_id": "$trip_id",
                "latitude": {"$first": "$latitude"},
                "longitude": {"$first": "$longitude"},
                "speed": {"$first": "$speed"},
                "timestamp": {"$first": "$timestamp"}
            }},
            {"$limit": 1000}
        ]
        latest_points = list(gps_col.aggregate(pipeline))
    except Exception:
        latest_points = []

    out = []
    for p in latest_points:
        trip_doc = trips_col.find_one({"_id": p["_id"]})
        if not trip_doc:
            continue
        out.append({
            "trip_id": str(p["_id"]),
            "trip_code": trip_doc.get("trip_id"),
            "vehicle_id": str(trip_doc.get("vehicle_id")) if trip_doc.get("vehicle_id") else None,
            "driver_id": str(trip_doc.get("driver_id")) if trip_doc.get("driver_id") else None,
            "lat": p.get("latitude"),
            "lon": p.get("longitude"),
            "speed": p.get("speed"),
            "timestamp": p.get("timestamp").isoformat() if p.get("timestamp") else None
        })

    return jsonify({"fleet": out})


# -------------------------
# Utility: update route on an existing trip (accept waypoints)
# -------------------------
@trips_bp.route("/<trip_id>/route", methods=["POST"])
@login_required
@manager_or_admin_required
def update_route(trip_id):
    """
    Accepts JSON payload: { route: [ {latitude, longitude}, ... ] }
    Saves route into trip.document 'route' field for replay & deviation checks.
    """
    doc = load_trip_doc(trip_id)
    if not doc:
        return jsonify({"error": "Trip not found"}), 404

    payload = request.get_json(force=True, silent=True)
    if not payload or "route" not in payload:
        return jsonify({"error": "route is required"}), 400

    route = payload.get("route")
    if not isinstance(route, list):
        return jsonify({"error": "route must be list"}), 400

    # minimal validation
    validated = []
    for wp in route:
        try:
            lat = float(wp.get("latitude"))
            lon = float(wp.get("longitude"))
            validated.append({"latitude": lat, "longitude": lon})
        except Exception:
            continue

    if not validated:
        return jsonify({"error": "No valid waypoints provided"}), 400

    try:
        Database.get_collection("trips").update_one({"_id": _safe_oid(doc.get("_id"))}, {"$set": {"route": validated, "updated_at": _now()}})
        log_audit(current_user._id, "route_update", f"Updated route for trip {doc.get('trip_id')}", str(doc.get("_id")))
        return jsonify({"success": True})
    except Exception:
        return jsonify({"error": "Failed to update route"}), 500


@trips_bp.route("/<trip_id>/gps")
@login_required
def gps_page(trip_id):
    trip = Trip.get_by_id(trip_id)
    vehicle = Vehicle.get_by_id(trip.vehicle_id) if trip else None
    # Driver model may not be imported here; safe to leave None if missing
    return render_template("trips/gps.html", trip=trip, vehicle=vehicle, driver=None)


@trips_bp.route("/map")
@login_required
def fleet_map_page():
    # Minimal permission: only admin/manager can view full fleet by default
    if getattr(current_user, "role", "") not in ("admin", "manager"):
        flash("You do not have permission to view the fleet map", "danger")
        return redirect(url_for("dashboard"))

    # optional: pass some server-side defaults
    return render_template("trips/fleet_map.html")
