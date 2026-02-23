from datetime import datetime, timezone, timedelta
import random
import string
import os
from math import radians, sin, cos, sqrt, atan2
import re
from bson.objectid import ObjectId
from werkzeug.utils import secure_filename

from app.database import Database
from config import Config


# ======================================================================
#  SAFE OBJECTID HANDLING
# ======================================================================

def safe_objectid(value):
    """Safely convert to ObjectId or return None."""
    if value is None:
        return None
    if isinstance(value, ObjectId):
        return value

    try:
        s = str(value).strip()
        if not s or s.lower() in ("none", "null"):
            return None
        return ObjectId(s)
    except Exception:
        return None

def safe_oid(value):
    return safe_objectid(value)



# ======================================================================
#  GENERAL UTILITIES
# ======================================================================

def generate_unique_id(prefix=''):
    """Generate unique ID with prefix (UTC timestamp + random suffix)."""
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    random_str = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    return f"{prefix}{timestamp}{random_str}"


def log_audit(user_id, action, details, related_id=None):
    """Insert audit trail entry (best-effort)."""
    if not getattr(Config, 'ENABLE_AUDIT_LOG', False):
        return

    try:
        audit_logs = Database.get_collection('audit_logs')
        entry = {
            'user_id': safe_objectid(user_id),
            'action': action,
            'details': details,
            'related_id': safe_objectid(related_id),
            'timestamp': datetime.now(timezone.utc),
            'ip_address': None
        }
        audit_logs.insert_one(entry)
    except Exception:
        # don't raise from logger helper
        pass


def allowed_file(filename):
    if not filename or '.' not in filename:
        return False
    return filename.rsplit('.', 1)[1].lower() in getattr(Config, 'ALLOWED_EXTENSIONS', [])


def save_uploaded_file(file, subfolder=''):
    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        filename = f"{timestamp}_{filename}"

        upload_path = os.path.join(getattr(Config, 'UPLOAD_FOLDER', '/tmp/uploads'), subfolder)
        os.makedirs(upload_path, exist_ok=True)

        filepath = os.path.join(upload_path, filename)
        file.save(filepath)

        return os.path.join(subfolder, filename).replace('\\', '/')

    return None


def format_currency(amount, currency='KES'):
    try:
        return f"{currency} {float(amount):,.2f}"
    except Exception:
        return f"{currency} 0.00"


# ======================================================================
#  FINANCE SYSTEM (FULL FEATURED)
# ======================================================================
# Goals:
#  - Robust record_transaction with duplicate prevention and type validation
#  - VAT/tax support and optional allocations (driver payout, owner split)
#  - Summary helpers: sum_transactions, get_financial_summary, cashflow
#  - Lightweight reconciliation helper for external references (MPESA)


def _validate_tx_type(tx_type):
    return tx_type in ('income', 'expense', 'transfer', 'revenue')


def record_transaction(
    transaction_type,   # 'income' or 'expense' (or 'transfer'/'revenue')
    category,           # 'trip', 'fuel', 'maintenance', 'parcel', 'salary', 'driver_payout', etc.
    amount,
    description='',
    payment_method=None,
    reference=None,
    related_id=None,
    recorded_by=None,
    currency='KES',
    date=None,
    meta=None,
    allow_duplicates=False
):
    """Create a financial transaction entry.

    Returns inserted_id (ObjectId) or existing id when duplicate detected.
    """
    if not _validate_tx_type(transaction_type):
        raise ValueError('transaction_type must be income or expense or transfer or revenue')

    try:
        amount = float(amount or 0.0)
    except Exception:
        raise ValueError('amount must be numeric')

    if date is None:
        date = datetime.now(timezone.utc)

    coll = Database.get_collection('transactions')

    tx = {
        'transaction_id': generate_unique_id('TXN'),
        'type': transaction_type,
        'category': category,
        'amount': amount,
        'currency': currency,
        'date': date,
        'description': description,
        'payment_method': payment_method,
        'reference': reference,
        'related_id': safe_objectid(related_id),
        'recorded_by': safe_objectid(recorded_by),
        'created_at': datetime.now(timezone.utc),
        'meta': meta or {}
    }

    # Prevent duplicates ONLY when reference is meaningful (non-empty)
    if reference and str(reference).strip() and not allow_duplicates:
        existing = coll.find_one({'reference': reference})
        if existing:
            return existing['_id']

    res = coll.insert_one(tx)

    # audit
    try:
        log_audit(recorded_by, 'transaction_create', f"{transaction_type} {category} {amount}", str(res.inserted_id))
    except Exception:
        pass

    return res.inserted_id


def sum_transactions(tx_type='income', start_date=None, end_date=None, category=None):
    """Sum `amount` for transactions filtered by type, date-range and optional category."""
    try:
        pipeline = []
        match = {'type': tx_type}

        if start_date or end_date:
            date_q = {}
            if start_date:
                date_q['$gte'] = start_date
            if end_date:
                date_q['$lte'] = end_date
            match['date'] = date_q

        if category:
            match['category'] = category

        pipeline.append({'$match': match})
        pipeline.append({'$group': {'_id': None, 'total': {'$sum': '$amount'}}})

        res = list(Database.get_collection('transactions').aggregate(pipeline))
        return float(res[0]['total']) if res else 0.0

    except Exception:
        return 0.0


def get_financial_summary(days=30, include_breakdown=True):
    """Return financial snapshot for the last `days` days.

    Returns dict with total_income, total_expense, net, and optional breakdowns by category.
    """
    try:
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=days)

        income = sum_transactions('income', start_date=start, end_date=end)
        # Some parts of the app used 'revenue' synonym - include both
        revenue_extra = sum_transactions('revenue', start_date=start, end_date=end)
        total_income = income + revenue_extra

        total_expenses = sum_transactions('expense', start_date=start, end_date=end)

        out = {
            'total_income': total_income,
            'total_expenses': total_expenses,
            'net': total_income - total_expenses,
            'start_date': start,
            'end_date': end
        }

        if include_breakdown:
            # income by category
            tx = Database.get_collection('transactions')
            inc = list(tx.aggregate([
                {'$match': {'type': {'$in': ['income', 'revenue']}, 'date': {'$gte': start, '$lte': end}}},
                {'$group': {'_id': '$category', 'total': {'$sum': '$amount'}}},
                {'$sort': {'total': -1}}
            ]))
            exp = list(tx.aggregate([
                {'$match': {'type': 'expense', 'date': {'$gte': start, '$lte': end}}},
                {'$group': {'_id': '$category', 'total': {'$sum': '$amount'}}},
                {'$sort': {'total': -1}}
            ]))

            out['income_by_category'] = {r['_id'] or 'unspecified': r['total'] for r in inc}
            out['expenses_by_category'] = {r['_id'] or 'unspecified': r['total'] for r in exp}

        return out
    except Exception:
        return {'total_income': 0.0, 'total_expenses': 0.0, 'net': 0.0}


def get_cashflow(start_date, end_date):
    """Return daily cashflow (inflow/outflow) between dates.

    Output: [{date: date, inflow: x, outflow: y, net: x-y}, ...]
    """
    tx = Database.get_collection('transactions')

    pipeline = [
        {'$match': {'date': {'$gte': start_date, '$lte': end_date}}},
        {'$project': {'date_day': {'$dateToString': {'format': '%Y-%m-%d', 'date': '$date'}}, 'amount': 1, 'type': 1}},
        {'$group': {'_id': {'day': '$date_day', 'type': '$type'}, 'total': {'$sum': '$amount'}}},
        {'$group': {'_id': '$_id.day', 'items': {'$push': {'type': '$_id.type', 'total': '$total'}}}},
        {'$sort': {'_id': 1}}
    ]

    rows = list(tx.aggregate(pipeline))

    out = []
    for r in rows:
        day = r['_id']
        inflow = 0.0
        outflow = 0.0
        for it in r['items']:
            if it['type'] in ('income', 'revenue'):
                inflow += it['total']
            elif it['type'] == 'expense':
                outflow += it['total']
        out.append({'date': day, 'inflow': inflow, 'outflow': outflow, 'net': inflow - outflow})

    return out


def reconcile_reference(reference):
    """Return transaction document(s) that match an external reference (eg MPESA receipt)."""
    if not reference:
        return None
    coll = Database.get_collection('transactions')
    docs = list(coll.find({'reference': reference}))
    return docs


# ======================================================================
#  TRIP / PARCEL FINANCE HELPERS
# ======================================================================

def create_trip_financials(trip, recorded_by=None, payment_method=None, create_driver_payout=True):
    """Convenience: create revenue + optional payout for a completed Trip model instance.

    - trip: Trip object or dict with attributes used: distance, trip_id, _id
    - recorded_by: user id who recorded
    - create_driver_payout: if Config.DRIVER_COMMISSION_PERCENTAGE set -> create payout expense
    """
    try:
        distance_km = float(getattr(trip, 'distance', 0) or 0)
        fare = calculate_trip_fare(distance_km)

        # revenue
        record_transaction(
            transaction_type='income',
            category='trip',
            amount=fare,
            description=f"Trip {getattr(trip, 'trip_id', '')} revenue ({distance_km} km)",
            payment_method=payment_method,
            reference=getattr(trip, 'trip_id', None),
            related_id=getattr(trip, '_id', None),
            recorded_by=recorded_by,
        )

        # driver payout
        pct = getattr(Config, 'DRIVER_COMMISSION_PERCENTAGE', None)
        if create_driver_payout and pct is not None:
            payout = round(fare * float(pct) / 100.0, 2)
            record_transaction(
                transaction_type='expense',
                category='driver_payout',
                amount=payout,
                description=f"Driver payout for trip {getattr(trip, 'trip_id', '')} ({pct}%)",
                payment_method=None,
                reference=f"PAYOUT-{getattr(trip, 'trip_id', '')}",
                related_id=getattr(trip, '_id', None),
                recorded_by=recorded_by,
                meta={'driver_id': str(getattr(trip, 'driver_id', ''))}
            )

        return True
    except Exception:
        return False


# -------------------------------
# NEW: calculate_trip_fare helper
# -------------------------------
def calculate_trip_fare(distance_km, vehicle_type=None, surge=1.0):
    """
    Estimate trip fare.

    Uses Config if available:
      - TRIP_BASE_FARE (default 200)
      - TRIP_PER_KM_RATE (default 20)
      - TRIP_MIN_FARE (optional)
      - TRIP_VEHICLE_TYPE_MULTIPLIERS (dict) to apply multipliers per vehicle type

    Parameters:
      - distance_km: numeric distance in kilometers
      - vehicle_type: optional string (e.g. 'truck', 'van')
      - surge: multiplier for dynamic pricing (default 1.0)

    Returns: float (rounded to 2 decimals)
    """
    try:
        distance = float(distance_km or 0)
    except Exception:
        distance = 0.0

    base = float(getattr(Config, 'TRIP_BASE_FARE', 200))
    per_km = float(getattr(Config, 'TRIP_PER_KM_RATE', 20))
    min_fare = getattr(Config, 'TRIP_MIN_FARE', None)

    # vehicle type multiplier support
    mult = 1.0
    vt_map = getattr(Config, 'TRIP_VEHICLE_TYPE_MULTIPLIERS', {})
    if vehicle_type and isinstance(vt_map, dict):
        mult = float(vt_map.get(vehicle_type, 1.0))

    fare = (base + (per_km * distance)) * mult * float(surge or 1.0)

    if min_fare is not None:
        try:
            min_f = float(min_fare)
            if fare < min_f:
                fare = min_f
        except Exception:
            pass

    return round(fare, 2)


# ======================================================================
#  MISC: geographic & phone utils
# ======================================================================

def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat/2)**2 + cos(lat1)*cos(lat2)*sin(dlon/2)**2
    c = 2*atan2(sqrt(a), sqrt(1-a))
    return R*c


def calculate_fuel_consumption(distance, fuel_used):
    try:
        distance = float(distance)
        fuel_used = float(fuel_used)
        if distance <= 0:
            return 0
        return round((fuel_used / distance) * 100, 2)
    except Exception:
        return 0


def calculate_parcel_price(weight, distance, category='general'):
    base_price = getattr(Config, 'PARCEL_BASE_PRICE', 100)
    weight_rate = getattr(Config, 'PARCEL_WEIGHT_RATE', 50)
    distance_rate = getattr(Config, 'PARCEL_DISTANCE_RATE', 10)

    category_rates = getattr(Config, 'PARCEL_CATEGORY_RATES', {
        'general': 1.0,
        'fragile': 1.3,
        'perishable': 1.5,
        'valuable': 2.0,
        'hazardous': 2.5
    })

    multiplier = category_rates.get(category, 1.0)

    weight = float(weight or 0)
    distance = float(distance or 0)

    price = base_price + (weight * weight_rate) + (distance * distance_rate)
    return round(price * multiplier, 2)


# ======================================================================
#  NOTIFICATIONS (thin wrappers)
# ======================================================================

def send_notification(user_id, title, message, notification_type='info'):
    coll = Database.get_collection('notifications')
    n = {
        'user_id': safe_objectid(user_id),
        'title': title,
        'message': message,
        'type': notification_type,
        'read': False,
        'created_at': datetime.now(timezone.utc)
    }
    coll.insert_one(n)
    return n


def get_user_notifications(user_id, unread_only=False):
    coll = Database.get_collection('notifications')
    oid = safe_objectid(user_id)
    query = {'user_id': oid}
    if unread_only:
        query['read'] = False
    items = list(coll.find(query).sort('created_at', -1).limit(50))
    for n in items:
        n['_id'] = str(n['_id'])
        n['user_id'] = str(n['user_id'])
        n['created_at'] = n['created_at'].isoformat()
    return items


def mark_notification_read(notification_id):
    coll = Database.get_collection('notifications')
    oid = safe_objectid(notification_id)
    coll.update_one({'_id': oid}, {'$set': {'read': True}})


# ======================================================================
#  DASHBOARD / QUICK STATS
# ======================================================================

def get_dashboard_stats(user_role, user_id=None):
    user_oid = safe_objectid(user_id)

    vehicles = Database.get_collection('vehicles')
    trips = Database.get_collection('trips')
    parcels = Database.get_collection('parcels')
    drivers = Database.get_collection('drivers')

    stats = {}

    if user_role in ['admin', 'manager']:
        stats['total_vehicles'] = vehicles.count_documents({})
        stats['available_vehicles'] = vehicles.count_documents({'status': 'available'})
        stats['active_trips'] = trips.count_documents({'status': 'in_progress'})
        stats['pending_parcels'] = parcels.count_documents({'status': 'pending'})
        stats['total_parcels'] = parcels.count_documents({})

        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        stats['trips_today'] = trips.count_documents({'created_at': {'$gte': today}})
        stats['parcels_today'] = parcels.count_documents({'created_at': {'$gte': today}})

        # Finance snapshot
        fin = get_financial_summary(days=30)
        stats['finance_30d'] = fin

    elif user_role == 'driver':
        driver = drivers.find_one({'user_id': user_oid}) or {}
        stats['total_trips'] = driver.get('total_trips', 0)
        stats['total_distance'] = driver.get('total_distance', 0)
        stats['performance_score'] = driver.get('performance_score', 0)
        stats['active_trip'] = trips.find_one({'driver_id': user_oid, 'status': 'in_progress'})

    elif user_role == 'customer':
        match = {'sender_id': user_oid}
        stats['total_parcels'] = parcels.count_documents(match)
        stats['in_transit'] = parcels.count_documents({**match, 'status': 'in_transit'})
        stats['delivered'] = parcels.count_documents({**match, 'status': 'delivered'})
        stats['pending'] = parcels.count_documents({**match, 'status': 'pending'})

    return stats


# ======================================================================
#  PHONE UTILITIES
# ======================================================================

def validate_kenyan_phone(phone):
    phone = str(phone).strip().replace(' ', '')
    pattern = r'^(\+?254|0)(7\d{8}|1\d{8}|11\d{7})$'
    return re.match(pattern, phone) is not None


def format_phone_number(phone):
    phone = str(phone).strip().replace(' ', '')
    if phone.startswith('+254'):
        return phone
    if phone.startswith('254'):
        return f'+{phone}'
    if phone.startswith('0'):
        return f'+254{phone[1:]}'
    return phone
