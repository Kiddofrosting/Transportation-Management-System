from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from datetime import datetime, timezone
from bson.objectid import ObjectId
from app.models import Trip
import uuid
from app.database import Database
from app.models import Parcel
from app.utils import (
    log_audit,
    send_notification,
    calculate_parcel_price,
    safe_objectid,
    record_transaction
)


parcels_bp = Blueprint('parcels', __name__)


# -------------------------
# Helpers
# -------------------------

def now():
    return datetime.now(timezone.utc)


def _safe_oid(value):
    """Local wrapper for safe_objectid."""
    return safe_objectid(value)

def _oid_equal(a, b):
    """Check if two values represent the same ObjectId."""
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False



def _as_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except Exception:
        return None


def serialize(doc: dict):
    """Normalize DB document for templates (string ids, formatted datetimes)."""
    if not doc:
        return None
    d = dict(doc)

    if isinstance(d.get('_id'), ObjectId):
        d['_id'] = str(d['_id'])

    for dt_field in ('created_at', 'updated_at', 'payment_date'):
        if dt_field in d:
            dt = _as_datetime(d[dt_field])
            d[dt_field] = dt.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M') if dt else d.get(dt_field)

    if 'trip_id' in d and isinstance(d['trip_id'], ObjectId):
        d['trip_id'] = str(d['trip_id'])

    if 'sender_id' in d and isinstance(d['sender_id'], ObjectId):
        d['sender_id'] = str(d['sender_id'])

    if 'price' in d:
        try:
            d['price'] = float(d['price'])
        except Exception:
            pass

    return d


# -------------------------
# LIST PARCELS
# -------------------------
@parcels_bp.route('/')
@login_required
def index():
    page = request.args.get('page', 1, type=int)
    per_page = 20
    status_filter = request.args.get('status', '')

    parcels_col = Database.get_collection('parcels')

    query = {}
    if status_filter:
        query['status'] = status_filter

    # customers only see their parcels
    if getattr(current_user, 'role', None) == 'customer':
        query['sender_id'] = _safe_oid(current_user._id)

    total = parcels_col.count_documents(query)

    parcels = list(
        parcels_col.find(query)
        .sort('created_at', -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )

    parcels = [serialize(p) for p in parcels]
    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'parcels/index.html',
        parcels=parcels,
        page=page,
        total_pages=total_pages,
        status_filter=status_filter
    )


# -------------------------
# CREATE PARCEL
# -------------------------
@parcels_bp.route('/add', methods=['GET', 'POST'])
@login_required
def add():
    if request.method == 'POST':
        try:
            weight = float(request.form.get('weight', 0) or 0)
        except Exception:
            flash('Invalid weight', 'danger')
            return redirect(url_for('parcels.add'))

        try:
            distance = float(request.form.get('distance', 0) or 0)
        except Exception:
            distance = 0.0

        receiver_name = request.form.get('receiver_name')
        receiver_phone = request.form.get('receiver_phone')
        receiver_address = request.form.get('receiver_address')
        origin = request.form.get('origin')
        destination = request.form.get('destination')
        description = request.form.get('description')
        category = request.form.get('category', 'general')

        # Price calculation (utility)
        price = calculate_parcel_price(weight, distance, category)

        parcel = Parcel(
            sender_id=_safe_oid(current_user._id),
            sender_name=getattr(current_user, 'full_name', ''),
            sender_phone=getattr(current_user, 'phone', ''),
            receiver_name=receiver_name,
            receiver_phone=receiver_phone,
            receiver_address=receiver_address,
            origin=origin,
            destination=destination,
            description=description,
            weight=weight,
            category=category,
            price=float(price),
            status='pending',
            created_at=now(),
            updated_at=now(),
            payment_status='unpaid'
        )

        parcel_id = parcel.save()

        # notify user (best-effort)
        try:
            send_notification(
                str(current_user._id),
                'Parcel Registered',
                f'Your parcel has been created. Tracking Number: {parcel.tracking_number}',
                'success'
            )
        except Exception:
            pass

        log_audit(current_user._id, 'parcel_create', f'Created parcel {parcel.tracking_number}', str(parcel_id))

        flash('Parcel registered successfully!', 'success')
        return redirect(url_for('parcels.view', parcel_id=str(parcel_id)))

    return render_template('parcels/add.html')


# -------------------------
# VIEW PARCEL
# -------------------------
@parcels_bp.route('/<parcel_id>')
@login_required
def view(parcel_id):
    p_oid = _safe_oid(parcel_id)
    if not p_oid:
        flash('Invalid parcel ID', 'danger')
        return redirect(url_for('parcels.index'))

    parcels_col = Database.get_collection('parcels')
    parcel = parcels_col.find_one({'_id': p_oid})

    if not parcel:
        flash('Parcel not found', 'danger')
        return redirect(url_for('parcels.index'))

    # customer access control
    if getattr(current_user, 'role', None) == 'customer':
        if parcel.get('sender_id') != _safe_oid(current_user._id):
            flash('Unauthorized access', 'danger')
            return redirect(url_for('parcels.index'))

    trip_info = None
    if parcel.get('trip_id'):
        t_oid = _safe_oid(parcel['trip_id'])
        if t_oid:
            trips_col = Database.get_collection('trips')
            t = trips_col.find_one({'_id': t_oid})
            if t:
                trip_info = {
                    '_id': str(t.get('_id')),
                    'trip_id': t.get('trip_id'),
                    'origin': t.get('origin'),
                    'destination': t.get('destination'),
                    'status': t.get('status')
                }

    return render_template('parcels/view.html', parcel=serialize(parcel), trip=trip_info)


# -------------------------
# TRACK PARCEL
# -------------------------
@parcels_bp.route('/track', methods=['GET', 'POST'])
def track():
    if request.method == 'POST':
        tracking = (request.form.get('tracking_number') or '').strip()
        if not tracking:
            flash('Please enter a tracking number', 'warning')
            return render_template('parcels/track.html')

        parcel = Parcel.get_by_tracking_number(tracking)
        if parcel:
            parcels_col = Database.get_collection('parcels')
            raw = parcels_col.find_one({'_id': _safe_oid(parcel._id)})

            trip_info = None
            if parcel.trip_id:
                t_oid = _safe_oid(parcel.trip_id)
                if t_oid:
                    trips_col = Database.get_collection('trips')
                    t = trips_col.find_one({'_id': t_oid})
                    if t:
                        trip_info = {
                            '_id': str(t.get('_id')),
                            'trip_id': t.get('trip_id'),
                            'origin': t.get('origin'),
                            'destination': t.get('destination'),
                            'status': t.get('status')
                        }

            return render_template('parcels/track_result.html', parcel=serialize(raw), trip=trip_info)

        flash('Parcel not found', 'danger')

    return render_template('parcels/track.html')


# -------------------------
# ASSIGN PARCEL TO TRIP
# -------------------------
@parcels_bp.route('/<parcel_id>/assign-trip', methods=['POST'])
@login_required
def assign_trip(parcel_id):
    if getattr(current_user, 'role', None) not in ['admin', 'manager']:
        return jsonify({'error': 'Unauthorized'}), 403

    p_oid = _safe_oid(parcel_id)
    if not p_oid:
        return jsonify({'error': 'Invalid parcel id'}), 400

    req_json = request.get_json(silent=True) or {}
    trip_id_raw = req_json.get('trip_id') or request.form.get('trip_id')
    if not trip_id_raw:
        return jsonify({'error': 'Missing trip_id'}), 400

    parcels_col = Database.get_collection('parcels')
    trips_col = Database.get_collection('trips')

    parcel = parcels_col.find_one({'_id': p_oid})
    if not parcel:
        return jsonify({'error': 'Parcel not found'}), 404

    t_oid = _safe_oid(trip_id_raw)
    trip = None
    if t_oid:
        trip = trips_col.find_one({'_id': t_oid})
    if not trip:
        trip = trips_col.find_one({'trip_id': trip_id_raw})

    if not trip:
        return jsonify({'error': 'Trip not found'}), 404

    real_trip_oid = trip.get('_id')

    parcels_col.update_one(
        {'_id': p_oid},
        {'$set': {'trip_id': real_trip_oid, 'status': 'picked_up', 'updated_at': now()}}
    )

    pushed = False
    try:
        trips_col.update_one({'_id': real_trip_oid}, {'$push': {'parcels': str(p_oid)}})
        pushed = True
    except Exception:
        try:
            trips_col.update_one({'_id': real_trip_oid}, {'$push': {'parcels': p_oid}})
            pushed = True
        except Exception:
            pushed = False

    log_audit(current_user._id, 'parcel_assign',
              f"Assigned parcel {parcel.get('tracking_number')} to trip {trip.get('trip_id', str(real_trip_oid))}",
              str(p_oid))

    return jsonify({'success': True, 'message': 'Parcel assigned to trip', 'parcel_id': str(p_oid), 'pushed_to_trip': pushed})


# -------------------------
# UPDATE PARCEL STATUS
# -------------------------
@parcels_bp.route('/<parcel_id>/update-status', methods=['POST'])
@login_required
def update_status(parcel_id):
    if getattr(current_user, 'role', None) not in ['admin', 'manager', 'driver']:
        return jsonify({'error': 'Unauthorized'}), 403

    p_oid = _safe_oid(parcel_id)
    if not p_oid:
        return jsonify({'error': 'Invalid parcel id'}), 400

    req_json = request.get_json(silent=True) or {}
    new_status = req_json.get('status') or request.form.get('status')
    notes = req_json.get('notes', '') or request.form.get('notes', '')

    if not new_status:
        return jsonify({'error': 'Missing status'}), 400

    parcels_col = Database.get_collection('parcels')
    parcel = parcels_col.find_one({'_id': p_oid})
    if not parcel:
        return jsonify({'error': 'Parcel not found'}), 404

    parcels_col.update_one(
        {'_id': p_oid},
        {'$set': {'status': new_status, 'notes': notes, 'updated_at': now()}}
    )

    # Notify sender (best-effort)
    try:
        send_notification(
            str(parcel.get('sender_id')),
            'Parcel Status Updated',
            f"Your parcel {parcel.get('tracking_number')} is now {new_status}.",
            'info'
        )
    except Exception:
        pass

    log_audit(current_user._id, 'parcel_status_update',
              f"Updated parcel {parcel.get('tracking_number')} → {new_status}", str(p_oid))

    return jsonify({'success': True, 'message': 'Status updated', 'status': new_status})


# -------------------------
# RECORD PAYMENT (creates transactions entry)
# -------------------------
@parcels_bp.route('/<parcel_id>/record-payment', methods=['POST'])
@login_required
def record_payment(parcel_id):
    if getattr(current_user, 'role', None) not in ['admin', 'manager']:
        return jsonify({'error': 'Unauthorized'}), 403

    p_oid = _safe_oid(parcel_id)
    if not p_oid:
        return jsonify({'error': 'Invalid parcel id'}), 400

    parcels_col = Database.get_collection('parcels')
    parcel_doc = parcels_col.find_one({'_id': p_oid})
    if not parcel_doc:
        return jsonify({'error': 'Parcel not found'}), 404

    # If already paid, short-circuit
    if parcel_doc.get('payment_status') == 'paid':
        return jsonify({'success': True, 'message': 'Payment already recorded'}), 200

    payment_reference = f"PAY-{uuid.uuid4().hex[:10].upper()}"
    payment_date = now()
    amount = float(parcel_doc.get('price', 0.0) or 0.0)

    parcels_col.update_one(
        {'_id': p_oid},
        {'$set': {
            'payment_status': 'paid',
            'payment_reference': payment_reference,
            'payment_date': payment_date,
            'updated_at': now()
        }}
    )

    # Get payment method
    payment_method = (request.json.get('payment_method') if request.is_json
                     else request.form.get('payment_method')) or 'cash'

    # Record transaction using utils helper
    try:
        record_transaction(
            transaction_type='income',
            category='parcel',
            amount=amount,
            description=f"Parcel {parcel_doc.get('tracking_number')} payment",
            payment_method=payment_method,
            reference=payment_reference,
            related_id=p_oid,
            recorded_by=current_user._id,
            date=payment_date
        )
    except Exception as e:
        log_audit(current_user._id, 'transaction_error',
                 f'Failed to create transaction: {e}', str(p_oid))

    # Notify sender
    try:
        send_notification(
            str(parcel_doc.get('sender_id')),
            'Payment Confirmed',
            f"Payment for parcel {parcel_doc.get('tracking_number')} recorded. "
            f"Reference: {payment_reference}",
            'success'
        )
    except Exception:
        pass

    log_audit(current_user._id, 'parcel_payment',
              f"Marked parcel {parcel_doc.get('tracking_number')} as PAID",
              str(p_oid))

    return jsonify({
        'success': True,
        'message': 'Payment recorded successfully',
        'payment_reference': payment_reference
    })

# ------------------------------
# GPS: Update parcel location
# ------------------------------
@parcels_bp.route("/<parcel_id>/update_location", methods=["POST"])
@login_required
def update_parcel_location(parcel_id):
    """
    Unified GPS update endpoint.
    Drivers & system clients POST GPS points here.
    All GPS data is stored in gps_tracking via gps_service.save_gps_point().
    """
    from datetime import datetime
    from app.services.gps_service import save_gps_point

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Invalid JSON"}), 400

    # Flexible latitude/longitude handling
    lat = payload.get("latitude") or payload.get("lat") or payload.get("latitude_deg")
    lon = payload.get("longitude") or payload.get("lon") or payload.get("longitude_deg")

    if lat is None or lon is None:
        return jsonify({"error": "Missing latitude or longitude"}), 400

    speed = payload.get("speed")
    status = payload.get("status")
    timestamp = None

    if payload.get("timestamp"):
        try:
            timestamp = datetime.fromisoformat(payload["timestamp"])
        except Exception:
            timestamp = None

    # Load parcel → derive trip
    parcel = Parcel.get_by_id(parcel_id)
    if not parcel:
        return jsonify({"error": "Parcel not found"}), 404

    trip_id = getattr(parcel, "trip_id", None)
    if not trip_id:
        return jsonify({"error": "Parcel not assigned to any trip"}), 403

    # Driver authorization check
    if getattr(current_user, "role", None) == "driver":
        trip = Trip.get_by_id(trip_id)
        if not trip or str(trip.driver_id) != str(current_user._id):
            return jsonify({"error": "Unauthorized: Not your trip"}), 403

    # Save GPS point
    result = save_gps_point(
        trip_id=trip_id,
        driver_id=getattr(current_user, "_id", None),
        latitude=lat,
        longitude=lon,
        speed=speed,
        status=status,
        timestamp=timestamp
    )

    if not result.get("success"):
        return jsonify({
            "success": False,
            "error": result.get("error"),
            "detail": result.get("detail")
        }), 500

    return jsonify({
        "success": True,
        "parcel_id": parcel_id,
        "tracking_number": getattr(parcel, "tracking_number", None),
        "gps_id": result["gps_id"],
        "location": {
            "lat": float(lat),
            "lon": float(lon),
            "speed": speed,
            "status": status,
            "timestamp": result["timestamp"]
        }
    })

# ------------------------------
# GPS: Public parcel tracking
# ------------------------------
@parcels_bp.route("/api/track/<tracking_number>", methods=["GET"])
def public_track_parcel(tracking_number):
    """
    PUBLIC:
    Returns parcel details + trip GPS latest location + parcel historical entries.
    All real-time GPS now comes *only* from gps_tracking.
    """
    parcel = Parcel.get_by_tracking_number(tracking_number)
    if not parcel:
        return jsonify({"error": "Parcel not found"}), 404

    parcel_dict = parcel.to_dict()
    parcel_dict["_id"] = str(parcel._id)
    parcel_dict["sender_id"] = str(parcel.sender_id) if parcel.sender_id else None
    parcel_dict["trip_id"] = str(parcel.trip_id) if parcel.trip_id else None

    trip_id = parcel_dict.get("trip_id")
    latest = None

    # Latest GPS from gps_tracking
    if trip_id:
        gps_col = Database.get_collection("gps_tracking")
        latest_gps = gps_col.find_one(
            {"trip_id": safe_objectid(trip_id)},
            sort=[("timestamp", -1)]
        )
        if latest_gps:
            latest = {
                "latitude": latest_gps.get("latitude"),
                "longitude": latest_gps.get("longitude"),
                "speed": latest_gps.get("speed"),
                "timestamp": latest_gps["timestamp"].isoformat()
                if latest_gps.get("timestamp") else None
            }

    # Historical parcel-level history
    history = []
    for entry in getattr(parcel, "tracking_history", []):
        history.append({
            "latitude": entry.get("latitude"),
            "longitude": entry.get("longitude"),
            "speed": entry.get("speed"),
            "status": entry.get("status"),
            "timestamp": entry["timestamp"].isoformat()
            if entry.get("timestamp") else None
        })

    return jsonify({
        "success": True,
        "parcel": parcel_dict,
        "latest_location": latest,
        "tracking_history": history,
        "trip": None,
        "vehicle": None
    })

# ------------------------------
# GPS: Get latest GPS for a trip
# Used by live map / websocket polling
# ------------------------------
@parcels_bp.route("/api/trip/<trip_id>/gps", methods=["GET"])
def get_trip_gps(trip_id):
    gps_col = Database.get_collection("gps_tracking")
    trips_col = Database.get_collection("trips")

    trip = trips_col.find_one({"_id": safe_objectid(trip_id)})
    if not trip:
        return jsonify({"status": "not_found"}), 404

    latest = gps_col.find_one(
        {"trip_id": safe_objectid(trip_id)},
        sort=[("timestamp", -1)]
    )

    if not latest:
        return jsonify({"status": "no_data", "gps": None})

    return jsonify({
        "status": "ok",
        "gps": {
            "lat": latest.get("latitude"),
            "lng": latest.get("longitude"),
            "speed": latest.get("speed"),
            "timestamp": latest["timestamp"].isoformat()
            if latest.get("timestamp") else None
        }
    })
