from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_user, logout_user, login_required, current_user
from app.models import User
from app.utils import log_audit, safe_objectid
from datetime import datetime, timezone
import re

auth_bp = Blueprint('auth', __name__)


def _safe_oid(value):
    """Local wrapper for safe_objectid."""
    return safe_objectid(value)

def _oid_equal(a, b):
    """Check if two values represent the same ObjectId."""
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False


# -----------------------------------------------------
# VALIDATORS
# -----------------------------------------------------

def validate_email(email: str) -> bool:
    """Validate email format."""
    if not email:
        return False
    pattern = r'^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$'
    return re.match(pattern, email) is not None


def validate_password(password: str) -> (bool, str):
    """Validate password strength and return (ok, message)."""
    if not password or len(password) < 8:
        return False, "Password must be at least 8 characters long"
    if not re.search(r'[A-Z]', password):
        return False, "Password must contain at least one uppercase letter"
    if not re.search(r'[a-z]', password):
        return False, "Password must contain at least one lowercase letter"
    if not re.search(r'[0-9]', password):
        return False, "Password must contain at least one number"
    if not re.search(r'[@$!%*?&#]', password):
        return False, "Password must contain at least one special character (@$!%*?&#)"
    return True, "Password is valid"


# -----------------------------------------------------
# LOGIN
# -----------------------------------------------------


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """User login."""

    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        email = (request.form.get('email') or '').strip()
        password = request.form.get('password') or ''
        remember = bool(request.form.get('remember'))

        if not email or not password:
            flash('Please provide both email and password', 'danger')
            return render_template('auth/login.html')

        user = User.get_by_email(email)

        if user and user.check_password(password):

            if getattr(user, 'status', 'active') != 'active':
                flash('Your account has been deactivated. Please contact administrator.', 'danger')
                # audit disabled login attempt
                log_audit(str(user._id), 'login_blocked', 'Attempt to login on inactive account')
                return render_template('auth/login.html')

            # Update last login time (UTC)
            try:
                user.last_login = datetime.now(timezone.utc)
                user.save()
            except Exception:
                # Don't block login because audit/timestamp failed
                pass

            login_user(user, remember=remember)

            # Audit log
            try:
                log_audit(str(user._id), 'login', 'User logged in')
            except Exception:
                pass

            flash(f'Welcome back, {user.full_name}!', 'success')

            # Redirect to `next` or dashboard (no open redirect check implemented here)
            next_page = request.args.get('next')

            # Validate to prevent open redirects
            if next_page:
                # Only allow relative URLs starting with /
                if not next_page.startswith('/'):
                    next_page = None
                # Additional: check it doesn't redirect to external site
                elif next_page.startswith('//'):
                    next_page = None

            return redirect(next_page) if next_page else redirect(url_for('dashboard'))

        else:
            flash('Invalid email or password', 'danger')
            # Audit failed login (do not reveal whether user exists)
            try:
                log_audit(email, 'login_failed', 'Failed login attempt')
            except Exception:
                pass

    return render_template('auth/login.html')


# -----------------------------------------------------
# REGISTER
# -----------------------------------------------------


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    """User registration."""

    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':

        username = (request.form.get('username') or '').strip()
        email = (request.form.get('email') or '').strip()
        password = request.form.get('password') or ''
        confirm_password = request.form.get('confirm_password') or ''
        full_name = (request.form.get('full_name') or '').strip()
        phone = (request.form.get('phone') or '').strip()
        role = (request.form.get('role') or 'customer').strip()

        # Required fields
        if not all([username, email, password, confirm_password, full_name, phone]):
            flash('All fields are required', 'danger')
            return render_template('auth/register.html')

        if password != confirm_password:
            flash('Passwords do not match', 'danger')
            return render_template('auth/register.html')

        if not validate_email(email):
            flash('Invalid email format', 'danger')
            return render_template('auth/register.html')

        # Password strength
        is_valid, message = validate_password(password)
        if not is_valid:
            flash(message, 'danger')
            return render_template('auth/register.html')

        # Check uniqueness
        if User.get_by_email(email):
            flash('Email already registered', 'danger')
            return render_template('auth/register.html')

        if User.get_by_username(username):
            flash('Username already taken', 'danger')
            return render_template('auth/register.html')

        # Create user
        try:
            user = User(
                username=username,
                email=email,
                password=password,
                role=role,
                full_name=full_name,
                phone=phone
            )
            user.save()

            try:
                log_audit(str(user._id), 'register', 'User registered')
            except Exception:
                pass

            flash('Registration successful! Please login.', 'success')
            return redirect(url_for('auth.login'))

        except Exception as e:
            # Don't leak internals
            flash('Failed to create account. Contact administrator.', 'danger')
            try:
                log_audit(None, 'register_error', f'Registration failed: {e}')
            except Exception:
                pass
            return render_template('auth/register.html')

    return render_template('auth/register.html')


# -----------------------------------------------------
# LOGOUT
# -----------------------------------------------------


@auth_bp.route('/logout')
@login_required
def logout():
    """User logout."""
    try:
        log_audit(str(current_user._id), 'logout', 'User logged out')
    except Exception:
        pass

    logout_user()
    flash('You have been logged out successfully', 'success')
    return redirect(url_for('auth.login'))


# -----------------------------------------------------
# PROFILE
# -----------------------------------------------------


@auth_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    """View & update user profile."""

    if request.method == 'POST':
        full_name = (request.form.get('full_name') or '').strip()
        phone = (request.form.get('phone') or '').strip()

        # Basic validation
        if not full_name or not phone:
            flash('Full name and phone are required', 'danger')
            return redirect(url_for('auth.profile'))

        try:
            current_user.full_name = full_name
            current_user.phone = phone
            current_user.save()
            log_audit(str(current_user._id), 'profile_update', 'Profile updated')
            flash('Profile updated successfully', 'success')
        except Exception:
            flash('Failed to update profile', 'danger')

        return redirect(url_for('auth.profile'))

    return render_template('auth/profile.html', user=current_user)


# -----------------------------------------------------
# CHANGE PASSWORD
# -----------------------------------------------------


@auth_bp.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    """Change password."""

    if request.method == 'POST':
        current_password = request.form.get('current_password') or ''
        new_password = request.form.get('new_password') or ''
        confirm_password = request.form.get('confirm_password') or ''

        if not current_user.check_password(current_password):
            flash('Current password is incorrect', 'danger')
            return render_template('auth/change_password.html')

        if new_password != confirm_password:
            flash('New passwords do not match', 'danger')
            return render_template('auth/change_password.html')

        # Validate new password
        is_valid, message = validate_password(new_password)
        if not is_valid:
            flash(message, 'danger')
            return render_template('auth/change_password.html')

        try:
            # Prefer model method if available
            if hasattr(current_user, 'set_password'):
                current_user.set_password(new_password)
            else:
                # fallback to internal hash attribute if model exposes it
                current_user.password_hash = current_user._hash_password(new_password)
            current_user.save()
            log_audit(str(current_user._id), 'password_change', 'Password changed')
            flash('Password changed successfully', 'success')
            return redirect(url_for('auth.profile'))
        except Exception:
            flash('Failed to change password', 'danger')
            return render_template('auth/change_password.html')

    return render_template('auth/change_password.html')


# -----------------------------------------------------
# FORGOT PASSWORD (NO EMAIL SYSTEM YET)
# -----------------------------------------------------


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Send a password reset email (placeholder)."""

    if request.method == 'POST':
        email = (request.form.get('email') or '').strip()
        user = User.get_by_email(email)

        # Do NOT reveal if email exists – safer
        flash('If the email is registered, reset instructions have been sent.', 'info')

        # TODO: Add email sending
        if user:
            try:
                log_audit(str(user._id), 'password_reset_request', 'Requested password reset')
            except Exception:
                pass

        return redirect(url_for('auth.login'))

    return render_template('auth/forgot_password.html')
