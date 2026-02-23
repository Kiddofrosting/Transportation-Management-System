from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.errors import ConnectionFailure, DuplicateKeyError
from config import Config
from datetime import datetime, timezone, timedelta
import logging
import json
import os
from bson import ObjectId

logger = logging.getLogger(__name__)


# -----------------------------------------
# DATABASE MANAGER
# -----------------------------------------
class Database:
    client = None
    db = None

    @staticmethod
    def initialize():
        """Initialize MongoDB connection safely."""
        try:
            if Database.client is None:
                Database.client = MongoClient(
                    Config.MONGO_URI,
                    serverSelectionTimeoutMS=5000
                )

            Database.db = Database.client[Config.MONGO_DB]
            Database.client.admin.command("ping")
            logger.info("MongoDB connected successfully")

            Database.create_indexes()
            return True

        except ConnectionFailure as e:
            logger.error(f"MongoDB connection failure: {e}")
            return False
        except Exception as e:
            logger.error(f"Unexpected DB initialization error: {e}")
            return False

    @staticmethod
    def create_indexes():
        """Create optimized query indexes for all modules."""
        if Database.db is None:
            logger.error("Index creation failed: DB not initialized.")
            return

        try:
            db = Database.db

            # USERS
            db.users.create_index([("email", ASCENDING)], unique=True)
            db.users.create_index([("username", ASCENDING)], unique=True)
            db.users.create_index([("role", ASCENDING)])

            # DRIVERS
            db.drivers.create_index([("license_number", ASCENDING)], unique=True)
            db.drivers.create_index([("user_id", ASCENDING)])
            db.drivers.create_index([("status", ASCENDING)])

            # VEHICLES
            db.vehicles.create_index([("registration_number", ASCENDING)], unique=True)
            db.vehicles.create_index([("status", ASCENDING)])
            db.vehicles.create_index([("category", ASCENDING)])

            # TRIPS
            db.trips.create_index([("trip_id", ASCENDING)], unique=True)
            db.trips.create_index([("vehicle_id", ASCENDING)])
            db.trips.create_index([("driver_id", ASCENDING)])
            db.trips.create_index([("status", ASCENDING)])
            db.trips.create_index([("scheduled_start", DESCENDING)])
            db.trips.create_index([("created_at", DESCENDING)])
            db.trips.create_index([("revenue", DESCENDING)])

            # PARCELS
            db.parcels.create_index([("tracking_number", ASCENDING)], unique=True)
            db.parcels.create_index([("trip_id", ASCENDING)])
            db.parcels.create_index([("sender_id", ASCENDING)])
            db.parcels.create_index([("status", ASCENDING)])
            db.parcels.create_index([("receiver_phone", ASCENDING)])
            db.parcels.create_index([("payment_status", ASCENDING)])

            # FUEL
            db.fuel.create_index([("vehicle_id", ASCENDING)])
            db.fuel.create_index([("trip_id", ASCENDING)])
            db.fuel.create_index([("date", DESCENDING)])
            db.fuel.create_index([("total_cost", DESCENDING)])

            # MAINTENANCE
            db.maintenance.create_index([("vehicle_id", ASCENDING)])
            db.maintenance.create_index([("status", ASCENDING)])
            db.maintenance.create_index([("scheduled_date", ASCENDING)])
            db.maintenance.create_index([("completed_date", DESCENDING)])
            db.maintenance.create_index([("actual_cost", DESCENDING)])

            # TRANSACTIONS
            db.transactions.create_index([("transaction_id", ASCENDING)], unique=True)
            db.transactions.create_index([("date", DESCENDING)])
            db.transactions.create_index([("type", ASCENDING)])
            db.transactions.create_index([("category", ASCENDING)])
            db.transactions.create_index([("related_id", ASCENDING)])
            db.transactions.create_index([("payment_method", ASCENDING)])
            db.transactions.create_index([("reference", ASCENDING)])

            # INVOICES
            db.invoices.create_index([("invoice_number", ASCENDING)], unique=True)
            db.invoices.create_index([("customer_id", ASCENDING)])
            db.invoices.create_index([("status", ASCENDING)])
            db.invoices.create_index([("created_at", DESCENDING)])

            # AUDIT LOGS
            db.audit_logs.create_index([("timestamp", DESCENDING)])
            db.audit_logs.create_index([("user_id", ASCENDING)])

            # NOTIFICATIONS
            db.notifications.create_index([("user_id", ASCENDING)])
            db.notifications.create_index([("read", ASCENDING)])
            db.notifications.create_index([("created_at", DESCENDING)])

            logger.info("All indexes created successfully")

        except Exception as e:
            logger.error(f"Index creation failed: {e}")

    @staticmethod
    def get_collection(name):
        if Database.db is None:
            raise RuntimeError("Database not initialized")
        return Database.db[name]

    @staticmethod
    def record_transaction(transaction):
        try:
            tx = Database.get_collection('transactions')
            now = datetime.now(timezone.utc)

            transaction.setdefault("date", now)
            transaction["created_at"] = now

            if "related_id" in transaction:
                if isinstance(transaction["related_id"], str):
                    try:
                        transaction["related_id"] = ObjectId(transaction["related_id"])
                    except Exception:
                        pass

            if "transaction_id" in transaction:
                existing = tx.find_one({"transaction_id": transaction["transaction_id"]})
                if existing:
                    logger.warning("Duplicate transaction ignored.")
                    return existing.get("_id")

            res = tx.insert_one(transaction)
            return res.inserted_id

        except Exception as e:
            logger.error(f"Failed to record transaction: {e}")
            return None

    @staticmethod
    def sum_transactions(tx_type='income', start_date=None, end_date=None, category=None):
        try:
            pipeline = [{"$match": {"type": tx_type}}]

            if start_date or end_date:
                date_filter = {}
                if start_date:
                    date_filter["$gte"] = start_date
                if end_date:
                    date_filter["$lt"] = end_date
                pipeline[0]["$match"]["date"] = date_filter

            if category:
                pipeline[0]["$match"]["category"] = category

            pipeline.append({"$group": {"_id": None, "total": {"$sum": "$amount"}}})

            result = list(Database.get_collection("transactions").aggregate(pipeline))
            return result[0]["total"] if result else 0.0

        except Exception as e:
            logger.error(f"sum_transactions error: {e}")
            return 0.0

    @staticmethod
    def get_financial_summary(days=30):
        try:
            end = datetime.now(timezone.utc)
            start = end - timedelta(days=days)

            total_revenue = Database.sum_transactions("income", start_date=start, end_date=end)
            total_expenses = Database.sum_transactions("expense", start_date=start, end_date=end)

            return {
                "total_revenue": total_revenue,
                "total_expenses": total_expenses,
                "net": total_revenue - total_expenses
            }

        except Exception as e:
            logger.error(f"get_financial_summary error: {e}")
            return {"total_revenue": 0.0, "total_expenses": 0.0, "net": 0.0}

    @staticmethod
    def backup_database():
        try:
            backup_dir = Config.BACKUP_PATH
            os.makedirs(backup_dir, exist_ok=True)

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = os.path.join(backup_dir, f"backup_{timestamp}.json")

            def convert(value):
                if isinstance(value, ObjectId):
                    return str(value)
                if isinstance(value, datetime):
                    return value.astimezone(timezone.utc).isoformat()
                if isinstance(value, (list, tuple)):
                    return [convert(v) for v in value]
                if isinstance(value, dict):
                    return {k: convert(v) for k, v in value.items()}
                return value

            export = {}

            for name in Database.db.list_collection_names():
                col = Database.db[name]
                export[name] = []

                for doc in col.find():
                    export[name].append(convert(doc))

            with open(path, "w", encoding="utf-8") as f:
                json.dump(export, f, indent=4)

            logger.info(f"Database backup saved to {path}")
            return path

        except Exception as e:
            logger.error(f"Backup failed: {e}")
            return None
