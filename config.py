import os
from datetime import timedelta


class Config:
    """Application configuration"""

    # Flask
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'dev-secret-key-change-in-production'
    DEBUG = os.environ.get('DEBUG', 'False').lower() == 'true'

    # MongoDB
    MONGO_URI = os.environ.get('MONGO_URI') or 'mongodb://localhost:27017/'
    MONGO_DB = os.environ.get('MONGO_DB') or 'twende_transport'

    # File Upload
    UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'uploads')
    ALLOWED_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg', 'gif', 'doc', 'docx', 'xlsx'}
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB max file size

    # Backup
    BACKUP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')

    # Session
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)
    SESSION_COOKIE_SECURE = False  # Set to True in production with HTTPS
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'

    # Security
    ENABLE_AUDIT_LOG = True

    # GPS Tracking
    GPS_ENABLED = os.environ.get('GPS_ENABLED', 'True').lower() == 'true'

    # Frequency (driver → server)
    GPS_RATE_LIMIT = int(os.environ.get('GPS_RATE_LIMIT', 5))  # seconds

    # How long to keep GPS points before cleanup
    GPS_DATA_RETENTION_HOURS = int(os.environ.get('GPS_DATA_RETENTION_HOURS', 48))

    # Detect idle/stuck vehicle
    GPS_MAX_IDLE_MINUTES = int(os.environ.get('GPS_MAX_IDLE_MINUTES', 20))


    # Fuel Management
    FUEL_ABNORMAL_CONSUMPTION = 1.5  # 50% higher than average triggers alert

    # Maintenance Alerts
    MAINTENANCE_ALERT_DAYS = 7  # Alert X days before maintenance due

    # M-Pesa Configuration (Sandbox - change for production)
    MPESA_ENVIRONMENT = os.environ.get('MPESA_ENVIRONMENT', 'sandbox')
    MPESA_CONSUMER_KEY = os.environ.get('MPESA_CONSUMER_KEY', '')
    MPESA_CONSUMER_SECRET = os.environ.get('MPESA_CONSUMER_SECRET', '')
    MPESA_SHORTCODE = os.environ.get('MPESA_SHORTCODE', '174379')
    MPESA_PASSKEY = os.environ.get('MPESA_PASSKEY', '')
    MPESA_CALLBACK_URL = os.environ.get('MPESA_CALLBACK_URL', 'https://yourdomain.com/mpesa/callback')

    # Email Configuration (optional)
    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 587))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'True').lower() == 'true'
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER', 'noreply@twende.com')

    # SMS Configuration (optional)
    SMS_API_KEY = os.environ.get('SMS_API_KEY', '')
    SMS_SENDER_ID = os.environ.get('SMS_SENDER_ID', 'TWENDE')

    # Add these to your Config class in config.py


    # FINANCIAL CONFIGURATION
    CURRENCY = 'KES'

    # Driver Commission (percentage of total trip revenue)
    DRIVER_COMMISSION_PERCENTAGE = 20  # 20% to driver
    COMPANY_SHARE_PERCENTAGE = 70  # 70% to company
    VEHICLE_OWNER_PERCENTAGE = 10  # 15% to vehicle owner

    # Trip Fare Calculation
    TRIP_BASE_FARE = 500  # Base fare in KES
    TRIP_PER_KM_RATE = 20  # Rate per kilometer
    TRIP_MIN_FARE = 300  # Minimum fare

    # Parcel Pricing
    PARCEL_BASE_PRICE = 100
    PARCEL_WEIGHT_RATE = 50  # Per kg
    PARCEL_DISTANCE_RATE = 10  # Per km
    PARCEL_CATEGORY_RATES = {
            'general': 1.0,
            'fragile': 1.3,
            'perishable': 1.5,
            'valuable': 2.0,
            'hazardous': 2.5
        }

    # Vehicle Costs (optional - set to None to disable)
    ENABLE_MILEAGE_DEPRECIATION = True
    DEPRECIATION_RATE_PER_KM = 5.0  # KES per km
    MAINTENANCE_COST_PER_KM = 2.0  # KES per km reserve

    # System User for automated transactions
    SYSTEM_USER_ID = None  # Will use current_user._id