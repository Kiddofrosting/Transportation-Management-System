from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.models import Driver, User
from app.database import Database
from app.utils import log_audit, safe_objectid, record_transaction
from app.services.gps_service import save_gps_point  # <-- NEW: unified GPS service
from datetime import datetime, timezone
from bson.objectid import ObjectId

drivers_bp = Blueprint('drivers', __name__)

# Revenue split (55/30/15)
DRIVER_SHARE = 0.55
COMPANY_SHARE = 0.30
VEHICLE_OWNER_SHARE = 0.15


# -------------------------
# Helpers
# -------------------------
def _safe_oid(value):
    """Local wrapper for safe_objectid."""
    return safe_objectid(value)


def _oid_equal(a, b):
    """Check if two values represent the same ObjectId."""
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False


def to_oid(value):
    """Convert to ObjectId or return None."""
    if value is None:
        return None
    try:
        if isinstance(value, ObjectId):
            return value
        return ObjectId(str(value))
    except Exception:
        return None


def safe_str(value):
    """Stringify safely."""
    try:
        return '' if value is None else str(value)
    except Exception:
        return ''


# -------------------------
# List drivers
# -------------------------
@drivers_bp.route('/')
@login_required
@manager_or_admin_required
def index():
    page = request.args.get('page', 1, type=int)
    per_page = 20
    status_filter = request.args.get('status', '')

    drivers_col = Database.get_collection("drivers")
    users_col = Database.get_collection("users")

    query = {}
    if status_filter:
        query['status'] = status_filter

    total = drivers_col.count_documents(query) if drivers_col is not None else 0

    cursor = (
        drivers_col.find(query).sort('created_at', -1)
        .skip((page - 1) * per_page).limit(per_page)
        if drivers_col is not None else []
    )

    drivers_list = []
    for d in cursor:
        doc = dict(d)
        doc['_id'] = safe_str(doc.get('_id'))

        user_info = {}
        try:
            user_oid = to_oid(doc.get('user_id'))
            if user_oid and users_col is not None:
                u = users_col.find_one({'_id': user_oid})
                if u:
                    user_info = {
                        '_id': safe_str(u.get('_id')),
                        'full_name': u.get('full_name'),
                        'email': u.get('email'),
                        'phone': u.get('phone'),
                        'role': u.get('role')
                    }
        except Exception:
            user_info = {}

        doc.setdefault('total_trips', 0)
        doc.setdefault('total_distance', 0)
        doc.setdefault('performance_score', 0)
        doc['user_info'] = user_info

        drivers_list.append(doc)

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'drivers/index.html',
        drivers=drivers_list,
        page=page,
        total_pages=total_pages,
        status_filter=status_filter
    )


# -------------------------
# Add driver
# -------------------------
@drivers_bp.route('/add', methods=['GET', 'POST'])
@login_required
@manager_or_admin_required
def add():
    if request.method == 'POST':
        username = request.form.get('username')
        email = request.form.get('email')
        password = request.form.get('password')
        full_name = request.form.get('full_name')
        phone = request.form.get('phone')

        license_number = request.form.get('license_number')
        license_class = request.form.get('license_class')

        try:
            exp_years = int(request.form.get('experience_years') or 0)
        except Exception:
            exp_years = 0

        license_exp_raw = request.form.get('license_expiry')
        try:
            license_expiry = datetime.fromisoformat(license_exp_raw) if license_exp_raw else None
        except Exception:
            license_expiry = None

        # prevent duplicates
        if User.get_by_email(email) or User.get_by_username(username):
            flash('User with that email or username already exists', 'danger')
            return render_template('drivers/add.html')

        user = User(
            username=username,
            email=email,
            password=password,
            role='driver',
            full_name=full_name,
            phone=phone
        )
        user_id = user.save()

        driver = Driver(
            user_id=user_id,
            license_number=license_number,
            license_class=license_class,
            license_expiry=license_expiry,
            experience_years=exp_years,
            status='available'
        )
        driver_id = driver.save()

        log_audit(current_user._id, 'driver_create',
                  f'Created driver {full_name}', str(driver_id))

        flash('Driver added successfully', 'success')
        return redirect(url_for('drivers.view', driver_id=str(driver_id)))

    return render_template('drivers/add.html')


# -------------------------
# DRIVER GPS UPDATE (unified ingestion)
# -------------------------
@drivers_bp.route("/<driver_id>/gps/update", methods=["POST"])
@login_required
def driver_gps_update(driver_id):
    """
    Unified GPS ingestion endpoint for drivers.
    Driver app will POST location here.
    """
    # Restrict drivers to only updating their own GPS
    if current_user.role == "driver" and str(current_user._id) != str(driver_id):
        return jsonify({"error": "Unauthorized"}), 403

    try:
        data = request.get_json(force=True)
    except Exception:
        data = request.form.to_dict()

    latitude = data.get("latitude")
    longitude = data.get("longitude")
    speed = data.get("speed")
    status = data.get("status")
    timestamp = data.get("timestamp")

    # Determine if driver has an active trip
    trips_col = Database.get_collection("trips")
    active_trip = trips_col.find_one({
        "driver_id": safe_objectid(driver_id),
        "status": "in_progress"
    })

    trip_id = active_trip["_id"] if active_trip else None

    # Save GPS through the unified service
    result = save_gps_point(
        trip_id=trip_id,
        driver_id=driver_id,
        latitude=latitude,
        longitude=longitude,
        speed=speed,
        status=status,
        timestamp=timestamp
    )

    log_audit(
        current_user._id,
        "driver_gps_update",
        f"Driver GPS: {latitude},{longitude}",
        str(driver_id)
    )

    return jsonify(result), (200 if result.get("success") else 400)


# -------------------------
# View driver & earnings (unchanged except formatting)
# -------------------------
@drivers_bp.route('/<driver_id>')
@login_required
def view(driver_id):
    driver = Driver.get_by_id(driver_id)
    if not driver:
        flash('Driver not found', 'danger')
        return redirect(url_for('drivers.index'))

    # Load user
    user = None
    try:
        if getattr(driver, 'user_id', None):
            user = User.get_by_id(str(driver.user_id))
    except Exception:
        user = None

    trips_col = Database.get_collection('trips')
    parcels_col = Database.get_collection('parcels')
    txs_col = Database.get_collection('transactions')

    driver_user_oid = to_oid(getattr(driver, 'user_id', None))
    driver_doc_oid = to_oid(driver_id)

    trips_query = {'status': 'completed', '$or': []}

    if driver_user_oid:
        trips_query['$or'].append({'driver_id': driver_user_oid})
    if driver_doc_oid:
        trips_query['$or'].append({'driver_id': driver_doc_oid})
    if driver_user_oid:
        trips_query['$or'].append({'driver_id': str(driver_user_oid)})
    if driver_doc_oid:
        trips_query['$or'].append({'driver_id': str(driver_doc_oid)})
    trips_query['$or'].append({'driver_id': str(driver_id)})

    if hasattr(driver, 'user_id') and driver.user_id:
        trips_query['$or'].append({'driver_id': str(driver.user_id)})

    trips_query['$or'] = [q for q in trips_query['$or'] if q.get('driver_id')]

    if not trips_query['$or']:
        flash('No valid driver ID found', 'warning')
        return render_template(
            'drivers/view.html',
            driver=driver.__dict__,
            user=user.__dict__ if user else None,
            trips=[],
            earnings={
                'total_trip_revenue': 0,
                'total_parcel_revenue': 0,
                'total_revenue': 0,
                'driver_share_pct': DRIVER_SHARE,
                'company_share_pct': COMPANY_SHARE,
                'vehicle_owner_share_pct': VEHICLE_OWNER_SHARE,
                'total_driver_due': 0,
                'total_payouts': 0,
                'outstanding_payable': 0
            }
        )

    try:
        trip_docs = list(trips_col.find(trips_query).sort('scheduled_start', -1).limit(1000))
    except Exception:
        trip_docs = []

    trip_oids = [t.get('_id') for t in trip_docs if t.get('_id')]

    # ---- Revenue calculations (unchanged) ----
    trip_revenue = 0.0
    if txs_col is not None and trip_oids:
        try:
            agg = list(txs_col.aggregate([
                {'$match': {'category': 'trip', 'type': 'income', 'related_id': {'$in': trip_oids}}},
                {'$group': {'_id': None, 'total': {'$sum': '$amount'}}}
            ]))
            trip_revenue = float(agg[0]['total']) if agg else 0.0
        except Exception:
            pass

    if trip_revenue == 0.0 and trip_docs:
        from app.utils import calculate_trip_fare
        for t in trip_docs:
            dist = t.get('distance') or (t.get('end_mileage') or 0) - (t.get('start_mileage') or 0)
            try:
                trip_revenue += float(calculate_trip_fare(dist))
            except Exception:
                pass

    # Parcel revenue
    if parcels_col and trip_oids:
        parcel_docs = list(parcels_col.find({'trip_id': {'$in': trip_oids}}))
    else:
        parcel_docs = []

    parcel_revenue = 0.0
    parcel_oids = [p.get('_id') for p in parcel_docs if p.get('_id')]

    if txs_col and parcel_oids:
        try:
            agg = list(txs_col.aggregate([
                {'$match': {'category': 'parcel', 'type': 'income', 'related_id': {'$in': parcel_oids}}},
                {'$group': {'_id': None, 'total': {'$sum': '$amount'}}}
            ]))
            parcel_revenue = float(agg[0]['total']) if agg else 0.0
        except Exception:
            pass

    if parcel_revenue == 0.0 and parcel_docs:
        for p in parcel_docs:
            if str(p.get('payment_status', '')).lower() == 'paid':
                parcel_revenue += float(p.get('price') or p.get('amount') or 0)

    total_revenue = trip_revenue + parcel_revenue

    driver_amt = total_revenue * DRIVER_SHARE

    # Payouts
    total_payouts = 0.0
    if txs_col:
        try:
            driver_id_str = str(getattr(driver, 'user_id', None)) or str(driver_id)
            match_queries = [
                {'type': 'expense', 'category': 'driver_payout', 'meta.driver_id': driver_id_str},
                {'type': 'expense', 'category': 'driver_payout', 'related_id': driver_user_oid} if driver_user_oid else None,
                {'type': 'expense', 'category': 'driver_payout', 'related_id': driver_doc_oid} if driver_doc_oid else None
            ]

            match_queries = [q for q in match_queries if q]

            for mq in match_queries:
                try:
                    agg = list(txs_col.aggregate([
                        {'$match': mq},
                        {'$group': {'_id': None, 'total': {'$sum': '$amount'}}}
                    ]))
                    if agg:
                        total_payouts += float(agg[0]['total'])
                except Exception:
                    pass
        except Exception:
            pass

    outstanding = driver_amt - total_payouts

    # Build per trip info
    per_trip_info = []
    for t in trip_docs:
        t_id = t['_id']
        tp_parcels = [p for p in parcel_docs if p.get('trip_id') == t_id]

        parcel_rev_trip = sum(
            float(p.get('amount') or p.get('price') or 0)
            for p in tp_parcels
            if p.get('payment_status', '').lower() == 'paid'
        )

        trip_fare = 0.0
        if txs_col:
            tx = txs_col.find_one({'category': 'trip', 'type': 'income', 'related_id': t_id})
            if tx:
                trip_fare = float(tx.get('amount', 0))

        if trip_fare <= 0:
            from app.utils import calculate_trip_fare
            dist = t.get('distance') or (
                (t.get('end_mileage') or 0) - (t.get('start_mileage') or 0)
            )
            trip_fare = float(calculate_trip_fare(dist))

        trip_total = trip_fare + parcel_rev_trip

        per_trip_info.append({
            '_id': safe_str(t_id),
            'origin': t.get('origin'),
            'destination': t.get('destination'),
            'status': t.get('status'),
            'scheduled_start': t.get('scheduled_start'),
            'trip_fare': trip_fare,
            'parcel_revenue': parcel_rev_trip,
            'trip_revenue_total': trip_total,
            'driver_amount': trip_total * DRIVER_SHARE,
            'company_amount': trip_total * COMPANY_SHARE,
            'vehicle_owner_amount': trip_total * VEHICLE_OWNER_SHARE,
            'parcels': [
                {
                    'tracking_number': p.get('tracking_number'),
                    'price': float(p.get('price') or p.get('amount') or 0),
                    'payment_status': p.get('payment_status', 'pending')
                }
                for p in tp_parcels
            ]
        })

    driver_doc = driver.__dict__.copy()
    driver_doc['_id'] = safe_str(driver_doc.get('_id'))
    driver_doc.setdefault('total_trips', len(trip_docs))
    driver_doc.setdefault('total_distance', sum(t.get('distance', 0) for t in trip_docs))
    driver_doc.setdefault('performance_score', 0)

    for t in per_trip_info:
        ss = t['scheduled_start']
        if isinstance(ss, datetime):
            t['scheduled_start_str'] = ss.strftime('%Y-%m-%d %H:%M')
        else:
            t['scheduled_start_str'] = str(ss) if ss else '-'

    earnings = {
        'total_trip_revenue': trip_revenue,
        'total_parcel_revenue': parcel_revenue,
        'total_revenue': total_revenue,
        'driver_share_pct': DRIVER_SHARE * 100,
        'company_share_pct': COMPANY_SHARE * 100,
        'vehicle_owner_share_pct': VEHICLE_OWNER_SHARE * 100,
        'total_driver_due': driver_amt,
        'total_payouts': total_payouts,
        'outstanding_payable': outstanding
    }

    return render_template(
        'drivers/view.html',
        driver=driver_doc,
        user=user.__dict__ if user else None,
        trips=per_trip_info,
        earnings=earnings
    )


# -------------------------
# Delete driver
# -------------------------
@drivers_bp.route('/<driver_id>/delete', methods=['POST'])
@login_required
@manager_or_admin_required
def delete(driver_id):
    oid = to_oid(driver_id)
    if oid is None:
        return jsonify({'error': 'Invalid driver ID'}), 400

    drivers_col = Database.get_collection('drivers')
    if drivers_col is None:
        return jsonify({'error': 'Drivers collection unavailable'}), 500

    res = drivers_col.delete_one({'_id': oid})
    if res.deleted_count == 0:
        return jsonify({'error': 'Driver not found'}), 404

    log_audit(current_user._id, 'driver_delete',
              f'Deleted driver {driver_id}', driver_id)
    return jsonify({'success': True, 'message': 'Driver deleted successfully'})


# -------------------------
# Payout driver
# -------------------------
@drivers_bp.route('/<driver_id>/payout', methods=['POST'])
@login_required
@manager_or_admin_required
def payout_driver(driver_id):
    oid = to_oid(driver_id)
    if oid is None:
        return jsonify({'error': 'Invalid driver ID'}), 400

    driver = Driver.get_by_id(driver_id)
    if not driver:
        return jsonify({'error': 'Driver not found'}), 404

    try:
        payload = request.get_json(force=True)
    except Exception:
        payload = request.form.to_dict()

    try:
        amount = float(payload.get('amount', 0))
    except Exception:
        return jsonify({'error': 'Invalid amount'}), 400

    if amount <= 0:
        return jsonify({'error': 'Amount must be positive'}), 400

    payment_method = payload.get('payment_method', 'cash')
    reference = payload.get('reference') or f"PAYOUT-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    note = payload.get('note', '')

    try:
        tx_id = record_transaction(
            transaction_type='expense',
            category='driver_payout',
            amount=amount,
            description=f'Payout to driver {driver_id}. {note}',
            payment_method=payment_method,
            reference=reference,
            related_id=oid,
            recorded_by=current_user._id,
            date=datetime.now(timezone.utc),
            meta={
                'driver_id': str(getattr(driver, 'user_id', None)) or str(driver_id),
                'driver_doc_id': str(driver_id),
                'payout_type': 'manual'
            }
        )

        if not tx_id:
            raise Exception("Transaction recording failed")

    except Exception as e:
        log_audit(current_user._id, 'driver_payout_error',
                  f'Failed: {e}', driver_id)
        return jsonify({'error': 'Failed to record payout',
                        'details': str(e)}), 500

    log_audit(current_user._id, 'driver_payout',
              f'Recorded payout {amount} KES', str(tx_id))

    return jsonify({
        'success': True,
        'message': 'Payout recorded successfully',
        'transaction_id': str(tx_id),
        'amount': amount,
        'reference': reference
    })


# -------------------------
# Driver GPS Page
# -------------------------
@drivers_bp.route("/gps")
@login_required
def gps_page():
    if current_user.role != "driver":
        abort(403)

    trips_col = Database.get_collection("trips")

    trip = trips_col.find_one({
        "driver_id": safe_objectid(current_user._id),
        "status": "in_progress"
    })

    active_parcel = None
    if trip:
        active_parcel = (trip.get("parcels") or [None])[0]

    return render_template(
        "drivers/gps.html",
        trip=trip,
        active_parcel_id=active_parcel
    )
