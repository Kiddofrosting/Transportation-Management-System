"""Quick admin creation script"""
from app.database import Database
from app.models import User

# Initialize database
print("Connecting to database...")
Database.initialize()

# Create admin
print("Creating admin user...")
admin = User(
    username='admin',
    email='admin@twende.com',
    password='Admin@123',
    role='admin',
    full_name='System Administrator',
    phone='+254700000000',
    status='active'
)

admin_id = admin.save()

print("\n✅ Admin created successfully!")
print(f"\n🔐 Login Credentials:")
print(f"   Email: admin@twende.com")
print(f"   Password: Admin@123")
print(f"\n🌐 Login: http://127.0.0.1:5000/auth/login")