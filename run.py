from flask import Flask, render_template, redirect, url_for, flash, jsonify
from flask_login import LoginManager, login_required, current_user
from config import Config
from dateutil.parser import parse
import os
from datetime import datetime, timedelta, timezone
from bson import ObjectId

# -----------------------------------
# Flask App Setup
# -----------------------------------

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config.from_object(Config)

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['BACKUP_PATH'], exist_ok=True)

# -----------------------------------
# Jinja Filter: datetime formatting
# -----------------------------------

@app.template_filter("datetime")
def format_datetime(value):
    if not value:
        return "-"
    try:
        if isinstance(value, str):
            value = parse(value)
        return value.strftime("%Y-%m-%d %H:%M")
    except:
        return "-"

# -----------------------------------
# Database + Login Manager
# -----------------------------------

from app.database import Database
Database.initialize()

from app.models import User

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'auth.login'
login_manager.login_message_category = 'warning'

@login_manager.user_loader
def load_user(user_id: str):
    return User.get_by_id(user_id)

# -----------------------------------
# Register Blueprints
# -----------------------------------

from app.auth import auth_bp
from app.vehicles import vehicles_bp
from app.trips import trips_bp
from app.parcels import parcels_bp
from app.fuel import fuel_bp
from app.maintenance import maintenance_bp
from app.drivers import drivers_bp
from app.finance import finance_bp
from app.reports import reports_bp
from app.notifications import notifications_bp

app.register_blueprint(auth_bp, url_prefix='/auth')
app.register_blueprint(vehicles_bp, url_prefix='/vehicles')
app.register_blueprint(trips_bp, url_prefix='/trips')
app.register_blueprint(parcels_bp, url_prefix='/parcels')
app.register_blueprint(fuel_bp, url_prefix='/fuel')
app.register_blueprint(maintenance_bp, url_prefix='/maintenance')
app.register_blueprint(drivers_bp, url_prefix='/drivers')
app.register_blueprint(finance_bp, url_prefix='/finance')
app.register_blueprint(reports_bp, url_prefix='/reports')
app.register_blueprint(notifications_bp, url_prefix='/api')

# -----------------------------------
# Dashboard API Blueprint (FIXED - Single Definition)
# -----------------------------------

from flask import Blueprint

api_bp = Blueprint('api', __name__, url_prefix='/api')

@api_bp.route('/dashboard')
@login_required
def dashboard_data():
    """Returns JSON metrics for dashboard"""
    try:
        user_id = str(current_user._id)
        role = getattr(current_user, 'role', 'customer')

        db = Database.db

        if role in ["admin", "manager"]:
            # Admin/Manager Dashboard
            total_vehicles = db.vehicles.count_documents({})
            active_trips = db.trips.count_documents({"status": {"$in": ["in_progress", "scheduled"]}})
            total_parcels = db.parcels.count_documents({})
            available_vehicles = db.vehicles.count_documents({"status": "available"})

            # Today's stats
            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            today_end = today_start + timedelta(days=1)

            trips_today = db.trips.count_documents({
                "created_at": {"$gte": today_start, "$lt": today_end}
            })

            parcels_today = db.parcels.count_documents({
                "created_at": {"$gte": today_start, "$lt": today_end}
            })

            # Revenue today from transactions
            revenue_pipeline = [
                {"$match": {
                    "type": "income",
                    "date": {"$gte": today_start, "$lt": today_end}
                }},
                {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
            ]
            revenue_result = list(db.transactions.aggregate(revenue_pipeline))
            revenue_today = float(revenue_result[0]["total"]) if revenue_result else 0.0

            return jsonify({
                'totalVehicles': total_vehicles,
                'activeTrips': active_trips,
                'totalParcels': total_parcels,
                'availableVehicles': available_vehicles,
                'trips_today': trips_today,
                'parcels_today': parcels_today,
                'revenue_today': revenue_today
            })

        elif role == "driver":
            # Driver Dashboard
            try:
                driver_user_oid = ObjectId(user_id)
            except:
                driver_user_oid = user_id

            # Get driver document
            driver_doc = db.drivers.find_one({"user_id": driver_user_oid})

            # Total trips
            total_trips = db.trips.count_documents({
                "$or": [
                    {"driver_id": driver_user_oid},
                    {"driver_id": str(user_id)}
                ]
            })

            # Total distance
            distance_pipeline = [
                {"$match": {
                    "$or": [
                        {"driver_id": driver_user_oid},
                        {"driver_id": str(user_id)}
                    ],
                    "status": "completed"
                }},
                {"$group": {"_id": None, "total": {"$sum": "$distance"}}}
            ]
            distance_result = list(db.trips.aggregate(distance_pipeline))
            total_distance = float(distance_result[0]["total"]) if distance_result else 0.0

            # Performance score from driver doc
            performance_score = driver_doc.get("performance_score", 0) if driver_doc else 0

            # Current status
            active_trip = db.trips.find_one({
                "$or": [
                    {"driver_id": driver_user_oid},
                    {"driver_id": str(user_id)}
                ],
                "status": "in_progress"
            })

            driver_status = "On Trip" if active_trip else "Available"

            return jsonify({
                'driverTotalTrips': total_trips,
                'driverTotalDistance': total_distance,
                'performance': performance_score,
                'driverStatus': driver_status
            })

        elif role == "customer":
            # Customer Dashboard
            try:
                customer_oid = ObjectId(user_id)
            except:
                customer_oid = user_id

            total_parcels = db.parcels.count_documents({
                "$or": [
                    {"sender_id": customer_oid},
                    {"sender_id": str(user_id)}
                ]
            })

            in_transit = db.parcels.count_documents({
                "$or": [
                    {"sender_id": customer_oid},
                    {"sender_id": str(user_id)}
                ],
                "status": "in_transit"
            })

            delivered = db.parcels.count_documents({
                "$or": [
                    {"sender_id": customer_oid},
                    {"sender_id": str(user_id)}
                ],
                "status": "delivered"
            })

            pending = db.parcels.count_documents({
                "$or": [
                    {"sender_id": customer_oid},
                    {"sender_id": str(user_id)}
                ],
                "status": "pending"
            })

            return jsonify({
                'customerTotalParcels': total_parcels,
                'customerInTransit': in_transit,
                'customerDelivered': delivered,
                'customerPending': pending
            })

        return jsonify({})

    except Exception as e:
        import traceback
        print(f"Dashboard API Error: {str(e)}")
        print(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

# REGISTER API BLUEPRINT (Must be done AFTER all routes are defined)
app.register_blueprint(api_bp)


# -----------------------------------
# Dashboard Page (HTML)
# -----------------------------------

@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return render_template('landing.html')


@app.route('/dashboard')
@login_required
def dashboard():
    db = Database.db
    vehicles = db.vehicles
    trips = db.trips
    parcels = db.parcels
    users = db.users

    totals = {
        "total_vehicles": vehicles.count_documents({}),
        "active_trips": trips.count_documents({"status": {"$in": ["in_progress", "scheduled"]}}),
        "total_parcels": parcels.count_documents({}),
        "available_vehicles": vehicles.count_documents({"status": "available"}),
    }

    today = datetime.now(timezone.utc).date()
    start = datetime.combine(today, datetime.min.time()).replace(tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    totals["trips_today"] = trips.count_documents({"created_at": {"$gte": start, "$lt": end}})
    totals["parcels_today"] = parcels.count_documents({"created_at": {"$gte": start, "$lt": end}})
    totals["revenue_today"] = 0

    # Recent Trips
    recent_trips = []
    cursor = trips.find().sort("created_at", -1).limit(10)

    for t in cursor:
        driver_doc = users.find_one({"_id": t.get("driver_id")})
        driver_name = driver_doc.get("full_name") if driver_doc else "N/A"

        recent_trips.append({
            "_id": str(t["_id"]),
            "trip_id": t.get("trip_id", "N/A"),
            "origin": t.get("origin", "-"),
            "destination": t.get("destination", "-"),
            "driver_name": driver_name,
            "status": t.get("status", "unknown"),
            "created_at": t.get("created_at"),
        })

    alerts = [
        {
            "vehicle": v.get("registration_number", "Vehicle"),
            "note": v.get("service_alert")
        }
        for v in vehicles.find({"service_alert": {"$exists": True, "$ne": ""}})
    ]

    # Driver Stats
    driver_stats = {}
    if current_user.role == "driver":
        did = str(current_user._id)

        driver_stats["total_trips"] = trips.count_documents({"driver_id": did})

        dist = trips.aggregate([
            {"$match": {"driver_id": did}},
            {"$group": {"_id": None, "sum": {"$sum": "$distance"}}}
        ])

        res = list(dist)
        driver_stats["total_distance"] = res[0]["sum"] if res else 0
        driver_stats["performance_score"] = 100 if driver_stats["total_trips"] else 0
        driver_stats["status"] = "Active"

    return render_template(
        "dashboard.html",
        user=current_user,
        totals=totals,
        recent_trips=recent_trips,
        alerts=alerts,
        driver_stats=driver_stats,
        chart_data={"labels": [], "values": []}
    )

# -----------------------------------
# Error Pages
# -----------------------------------

@app.errorhandler(404)
def not_found(error):
    return render_template('404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    return render_template('500.html'), 500

@app.errorhandler(403)
def forbidden(error):
    flash('You do not have permission to access this page', 'danger')
    return redirect(url_for('dashboard'))

# -----------------------------------
# Run Server
# -----------------------------------

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)