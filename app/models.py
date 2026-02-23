"""
Application models (clean, finance-integrated)
Fixed version with proper imports and helper functions
"""
from datetime import datetime, timezone
from bson.objectid import ObjectId
import bcrypt
import uuid

from app.database import Database
from app.utils import generate_unique_id, safe_objectid, log_audit, record_transaction


# ---------------------------
# Helpers (FIXED - was missing)
# ---------------------------

def now():
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


def to_oid(v):
    """Convert value to ObjectId safely - wrapper for safe_objectid."""
    return safe_objectid(v)


# ---------------------------
# User model
# ---------------------------
class User:
    COLLECTION = "users"

    def __init__(self, username=None, email=None, password=None, role=None,
                 full_name=None, phone=None, **kwargs):

        self._id = to_oid(kwargs.get("_id"))
        self.username = username or kwargs.get("username")
        self.email = email or kwargs.get("email")
        self.role = role or kwargs.get("role")
        self.full_name = full_name or kwargs.get("full_name")
        self.phone = phone or kwargs.get("phone")

        # password storage
        self.password_hash = kwargs.get("password_hash")
        if not self.password_hash and password:
            self.set_password(password)

        self.status = kwargs.get("status", "active")
        self.created_at = kwargs.get("created_at", now())
        self.updated_at = now()
        self.last_login = kwargs.get("last_login")
        self.profile_image = kwargs.get("profile_image")
        self.two_fa_enabled = kwargs.get("two_fa_enabled", False)

    # ---------------------------
    # Password helpers
    # ---------------------------
    def set_password(self, raw_password: str):
        hashed = bcrypt.hashpw(raw_password.encode("utf-8"), bcrypt.gensalt())
        self.password_hash = hashed.decode()

    def check_password(self, raw_password: str) -> bool:
        if not self.password_hash:
            return False
        try:
            return bcrypt.checkpw(raw_password.encode("utf-8"), self.password_hash.encode())
        except Exception:
            return False

    # ---------------------------
    # Persistence
    # ---------------------------
    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def save(self):
        col = Database.get_collection(self.COLLECTION)
        data = self.to_dict()
        _id = data.pop("_id", None)
        if _id:
            col.update_one({"_id": _id}, {"$set": data})
            return str(_id)
        res = col.insert_one(data)
        self._id = res.inserted_id
        return str(self._id)

    # ---------------------------
    # Lookups used by app
    # ---------------------------
    @staticmethod
    def get_by_id(uid):
        oid = to_oid(uid)
        if not oid:
            return None
        doc = Database.get_collection(User.COLLECTION).find_one({"_id": oid})
        return User(**doc) if doc else None

    @staticmethod
    def get_by_email(email):
        if not email:
            return None
        doc = Database.get_collection(User.COLLECTION).find_one({"email": email})
        return User(**doc) if doc else None

    @staticmethod
    def get_by_username(username):
        if not username:
            return None
        doc = Database.get_collection(User.COLLECTION).find_one({"username": username})
        return User(**doc) if doc else None

    # Flask-Login required properties
    @property
    def is_authenticated(self):
        return True

    @property
    def is_active(self):
        return self.status == "active"

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return str(self._id)


# ---------------------------
# Vehicle model (FINAL + GPS READY) - FIXED VERSION
# ---------------------------
class Vehicle:
    COLLECTION = "vehicles"

    def __init__(self, **kwargs):
        # ❗ FIXED: Do NOT auto-create ObjectId here
        self._id = to_oid(kwargs.get("_id"))

        # Basic vehicle metadata
        self.registration_number = kwargs.get("registration_number")
        self.category = kwargs.get("category")
        self.make = kwargs.get("make")
        self.model = kwargs.get("model")
        self.year = kwargs.get("year")

        # Performance / specs
        self.fuel_type = kwargs.get("fuel_type", "diesel")
        self.fuel_capacity = float(kwargs.get("fuel_capacity", 0))
        self.mileage = float(kwargs.get("mileage", 0))

        # Operational status
        self.status = kwargs.get("status", "available")
        self.condition = kwargs.get("condition", "good")

        # Maintenance fields
        self.inspection_date = parse_date(kwargs.get("inspection_date"))
        self.inspection_expiry = parse_date(kwargs.get("inspection_expiry"))
        self.license_expiry = parse_date(kwargs.get("license_expiry"))
        self.service_due_date = parse_date(kwargs.get("service_due_date"))
        self.service_due_mileage = (
            float(kwargs.get("service_due_mileage", 0))
            if kwargs.get("service_due_mileage") else None
        )

        # Documents list
        self.documents = kwargs.get("documents", [])

        # ---------------------------
        # GPS Snapshot Fields (NEW)
        # ---------------------------
        self.current_lat = (
            float(kwargs.get("current_lat"))
            if kwargs.get("current_lat") not in (None, "")
            else None
        )

        self.current_lon = (
            float(kwargs.get("current_lon"))
            if kwargs.get("current_lon") not in (None, "")
            else None
        )

        self.last_updated = parse_date(kwargs.get("last_updated"))

        # Metadata
        self.created_at = kwargs.get("created_at", now())
        self.updated_at = now()

    # ---------------------------
    # Convert object → dictionary
    # ---------------------------
    def to_dict(self):
        d = {k: v for k, v in self.__dict__.items() if v is not None}

        # Ensure ObjectId is converted to string
        if "_id" in d:
            d["_id"] = str(d["_id"])

        return d

    # ---------------------------
    # Save / Update
    # ---------------------------
    def save(self):
        col = Database.get_collection(self.COLLECTION)
        data = self.to_dict()

        _id = to_oid(data.pop("_id", None))

        if _id:
            # Update existing vehicle
            col.update_one({"_id": _id}, {"$set": data})
            return str(_id)

        # Insert new vehicle
        res = col.insert_one(data)
        self._id = res.inserted_id
        return str(self._id)

    # ---------------------------
    # Static Getters
    # ---------------------------
    @staticmethod
    def get_by_id(vid):
        oid = to_oid(vid)
        if not oid:
            return None

        doc = Database.get_collection(Vehicle.COLLECTION).find_one({"_id": oid})
        return Vehicle(**doc) if doc else None

    @staticmethod
    def find(filter_dict=None):
        filter_dict = filter_dict or {}
        cursor = Database.get_collection(Vehicle.COLLECTION).find(filter_dict)
        return [Vehicle(**doc) for doc in cursor]


# ---------------------------
# Safe timestamp parser
# ---------------------------
from dateutil.parser import parse

def parse_date(value):
    """Convert string → datetime safely."""
    if not value:
        return None

    if isinstance(value, str):
        try:
            return parse(value)
        except:
            return None

    return value  # already datetime

# ---------------------------
# Trip model (FINAL + GPS READY)
# ---------------------------
class Trip:
    COLLECTION = "trips"

    def __init__(self, vehicle_id=None, driver_id=None, origin=None, destination=None, **kwargs):
        # ObjectId
        self._id = to_oid(kwargs.get("_id"))

        # Foreign keys
        self.vehicle_id = to_oid(vehicle_id or kwargs.get("vehicle_id"))
        self.driver_id = to_oid(driver_id or kwargs.get("driver_id"))

        # Trip identity
        self.trip_id = kwargs.get("trip_id", generate_unique_id("TRP"))
        self.origin = origin or kwargs.get("origin")
        self.destination = destination or kwargs.get("destination")

        # Route + distance
        self.route = kwargs.get("route", [])
        try:
            self.distance = float(kwargs.get("distance", 0))
        except:
            self.distance = 0.0

        # Scheduling + timestamps
        self.scheduled_start = parse_date(kwargs.get("scheduled_start")) or now()
        self.scheduled_end = parse_date(kwargs.get("scheduled_end"))
        self.actual_start = parse_date(kwargs.get("actual_start"))
        self.actual_end = parse_date(kwargs.get("actual_end"))

        # Status
        self.status = kwargs.get("status", "scheduled")

        # Mileage
        self.start_mileage = kwargs.get("start_mileage")
        self.end_mileage = kwargs.get("end_mileage")

        # Parcel list
        self.parcels = kwargs.get("parcels", [])

        # Notes + fuel
        try:
            self.fuel_consumed = float(kwargs.get("fuel_consumed", 0))
        except:
            self.fuel_consumed = 0.0

        self.notes = kwargs.get("notes", "")

        # Finance
        try:
            self.revenue = float(kwargs.get("revenue", 0.0))
        except:
            self.revenue = 0.0

        try:
            self.total_expenses = float(kwargs.get("total_expenses", 0.0))
        except:
            self.total_expenses = 0.0

        try:
            self.driver_payout_amount = float(kwargs.get("driver_payout_amount", 0.0))
        except:
            self.driver_payout_amount = 0.0

        self.expenses_breakdown = kwargs.get("expenses_breakdown", {})
        self.finance_transactions = kwargs.get("finance_transactions", [])
        self.finance_reversed = kwargs.get("finance_reversed", False)

        # ---------------------------
        # GPS Snapshot (NEW + Unified)
        # ---------------------------
        try:
            self.current_lat = float(kwargs.get("current_lat")) if kwargs.get("current_lat") else None
        except:
            self.current_lat = None

        try:
            self.current_lon = float(kwargs.get("current_lon")) if kwargs.get("current_lon") else None
        except:
            self.current_lon = None

        lu = kwargs.get("last_updated")
        self.last_updated = parse_date(lu) if lu else None

        # Timestamps
        self.created_at = parse_date(kwargs.get("created_at")) or now()
        self.updated_at = now()

    # ---------------------------
    # Save / Update
    # ---------------------------
    def save(self):
        col = Database.get_collection(self.COLLECTION)
        data = self.__dict__.copy()

        _id = data.pop("_id", None)

        if _id:
            col.update_one({"_id": _id}, {"$set": data})
            return str(_id)

        res = col.insert_one(data)
        self._id = res.inserted_id
        return str(self._id)

    # ---------------------------
    # Finders
    # ---------------------------
    @staticmethod
    def get_by_id(tid):
        oid = to_oid(tid)
        if not oid:
            return None

        doc = Database.get_collection(Trip.COLLECTION).find_one({"_id": oid})
        return Trip(**doc) if doc else None

    @staticmethod
    def get_by_trip_id(trip_code):
        if not trip_code:
            return None

        doc = Database.get_collection(Trip.COLLECTION).find_one({"trip_id": trip_code})
        return Trip(**doc) if doc else None

    @staticmethod
    def find(filter_dict=None):
        cursor = Database.get_collection(Trip.COLLECTION).find(filter_dict or {})
        return [Trip(**d) for d in cursor]

    # ---------------------------
    # Finance helpers
    # ---------------------------
    def add_finance_tx(self, tx_id: str):
        if not tx_id:
            return False
        try:
            self.finance_transactions.append(tx_id)
            Database.get_collection(self.COLLECTION).update_one(
                {"_id": self._id},
                {"$set": {"finance_transactions": self.finance_transactions}}
            )
            return True
        except:
            return False

    def mark_finance_reversed(self, reversal_tx_ids):
        try:
            self.finance_reversed = True
            if reversal_tx_ids:
                self.finance_transactions.extend(reversal_tx_ids)

            Database.get_collection(self.COLLECTION).update_one(
                {"_id": self._id},
                {
                    "$set": {
                        "finance_reversed": True,
                        "finance_transactions": self.finance_transactions,
                    }
                }
            )
            return True
        except:
            return False
# ---------------------------
# Parcel model (FINAL + GPS SAFE + PARSE SAFE)
# ---------------------------
class Parcel:
    COLLECTION = "parcels"

    def __init__(self, sender_id, sender_name, sender_phone,
                 receiver_name, receiver_phone, **kwargs):

        # Base identifiers
        self._id = to_oid(kwargs.get("_id"))
        self.tracking_number = kwargs.get("tracking_number", generate_unique_id("PKG"))

        # Foreign keys
        self.sender_id = to_oid(sender_id)
        self.trip_id = to_oid(kwargs.get("trip_id"))

        # Sender / Receiver
        self.sender_name = sender_name
        self.sender_phone = sender_phone
        self.receiver_name = receiver_name
        self.receiver_phone = receiver_phone

        # Details
        self.receiver_address = kwargs.get("receiver_address", "")
        self.origin = kwargs.get("origin", "")
        self.destination = kwargs.get("destination", "")
        self.description = kwargs.get("description", "")

        # Numeric safety
        try:
            self.weight = float(kwargs.get("weight", 0))
        except:
            self.weight = 0.0

        self.category = kwargs.get("category", "general")

        try:
            self.price = float(kwargs.get("price", 0))
        except:
            self.price = 0.0

        # Status & payment
        self.status = kwargs.get("status", "pending")
        self.payment_status = kwargs.get("payment_status", "unpaid")
        self.payment_method = kwargs.get("payment_method")
        self.notes = kwargs.get("notes", "")

        self.payment_reference = kwargs.get("payment_reference")
        self.payment_date = parse_date(kwargs.get("payment_date"))

        # ----------------------------
        # 🔵 UNIFIED GPS TRACKING FIELDS
        # ----------------------------
        try:
            self.current_lat = float(kwargs.get("current_lat")) if kwargs.get("current_lat") else None
        except:
            self.current_lat = None

        try:
            self.current_lon = float(kwargs.get("current_lon")) if kwargs.get("current_lon") else None
        except:
            self.current_lon = None

        # Date-safe last_updated
        self.last_updated = parse_date(kwargs.get("last_updated"))

        # Safe tracking history
        raw_history = kwargs.get("tracking_history")
        self.tracking_history = list(raw_history) if isinstance(raw_history, list) else []

        # timestamps
        self.created_at = parse_date(kwargs.get("created_at")) or now()
        self.updated_at = now()

    def to_dict(self):
        # Exclude None fields to prevent overwriting with null
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def save(self):
        col = Database.get_collection(self.COLLECTION)
        data = self.to_dict()
        _id = data.pop("_id", None)
        if _id:
            col.update_one({"_id": _id}, {"$set": data})
            return str(_id)
        res = col.insert_one(data)
        self._id = res.inserted_id
        return str(self._id)

    @staticmethod
    def get_by_id(pid):
        oid = to_oid(pid)
        if not oid:
            return None
        doc = Database.get_collection(Parcel.COLLECTION).find_one({"_id": oid})
        return Parcel(**doc) if doc else None

    @staticmethod
    def get_by_tracking_number(tracking_number):
        if not tracking_number:
            return None
        doc = Database.get_collection(Parcel.COLLECTION).find_one(
            {"tracking_number": tracking_number}
        )
        return Parcel(**doc) if doc else None

# ---------------------------
# Driver model (FINAL + GPS READY)
# ---------------------------
class Driver:
    COLLECTION = "drivers"

    def __init__(self, user_id, license_number, license_class, **kwargs):
        # ObjectId Safe
        self._id = to_oid(kwargs.get("_id")) or ObjectId()
        self.user_id = to_oid(user_id)

        # License Info
        self.license_number = license_number
        self.license_class = license_class
        self.license_expiry = parse_date(kwargs.get("license_expiry"))

        # Experience
        try:
            self.experience_years = float(kwargs.get("experience_years", 0))
        except:
            self.experience_years = 0.0

        # Status
        self.status = kwargs.get("status", "available")

        # Performance + totals
        self.total_trips = int(kwargs.get("total_trips", 0))
        self.total_distance = float(kwargs.get("total_distance", 0))
        self.performance_score = float(kwargs.get("performance_score", 0))

        # ----------------------------
        # 🔵 UNIFIED GPS FIELDS
        # ----------------------------
        try:
            self.current_lat = float(kwargs.get("current_lat")) if kwargs.get("current_lat") else None
        except:
            self.current_lat = None

        try:
            self.current_lon = float(kwargs.get("current_lon")) if kwargs.get("current_lon") else None
        except:
            self.current_lon = None

        # last_updated uses parse_date()
        self.last_updated = parse_date(kwargs.get("last_updated"))

        # tracking history (optional; used for driver heatmap)
        raw_history = kwargs.get("tracking_history")
        self.tracking_history = list(raw_history) if isinstance(raw_history, list) else []

        # Timestamps
        self.created_at = parse_date(kwargs.get("created_at")) or now()
        self.updated_at = now()

    def to_dict(self):
        # Exclude None fields so they don't overwrite good data
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def save(self):
        col = Database.get_collection(self.COLLECTION)
        data = self.to_dict()
        col.update_one({"_id": self._id}, {"$set": data}, upsert=True)
        return str(self._id)

    @staticmethod
    def get_by_id(did):
        oid = to_oid(did)
        if not oid:
            return None
        doc = Database.get_collection(Driver.COLLECTION).find_one({"_id": oid})
        return Driver(**doc) if doc else None

    # -------------------------------------------------
    # Finance — unchanged but safe; integrated with TXN
    # -------------------------------------------------
    def record_payout(self, amount: float, payment_method: str = "mpesa",
                      recorded_by=None, reference: str = None):
        """Record driver payout (expense)."""
        tx = {
            "transaction_id": generate_unique_id("TXN"),
            "type": "expense",
            "category": "driver_payout",
            "amount": float(amount),
            "description": f"Payout to driver {str(self._id)}",
            "payment_method": payment_method,
            "reference": reference,
            "related_id": self._id,
            "recorded_by": recorded_by,
            "date": now(),
            "meta": {"driver_user_id": str(self.user_id)},
        }
        return Database.record_transaction(tx)
