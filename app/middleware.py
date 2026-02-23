from functools import wraps
from flask import abort, redirect, url_for, flash
from flask_login import current_user


def role_required(*allowed_roles):
    """
    Decorator to ensure the current user has one of the allowed roles.
    Usage:
        @role_required('admin', 'manager')
    """

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):

            # Must be authenticated
            if not current_user.is_authenticated:
                flash('Please login to access this page.', 'warning')
                return redirect(url_for('auth.login'))

            # Ensure user has a role assigned
            user_role = getattr(current_user, "role", None)
            if not user_role:
                flash('Account role is missing. Contact your administrator.', 'danger')
                abort(403)

            # Permission denied
            if user_role not in allowed_roles:
                flash('You do not have permission to access this page.', 'danger')
                abort(403)

            return f(*args, **kwargs)

        return wrapper

    return decorator


def admin_required(f):
    """Shortcut: Require user to be admin."""
    return role_required('admin')(f)


def manager_or_admin_required(f):
    """Shortcut: Require user to be manager or admin."""
    return role_required('admin', 'manager')(f)


def driver_required(f):
    """Shortcut: Require user to be driver."""
    return role_required('driver')(f)


def active_user_required(f):
    """
    Require user to be authenticated and marked as active.
    Prevents access for disabled accounts.
    """

    @wraps(f)
    def wrapper(*args, **kwargs):

        if not current_user.is_authenticated:
            flash('Please login to continue.', 'warning')
            return redirect(url_for('auth.login'))

        status = getattr(current_user, "status", None)
        if status != 'active':
            flash('Your account has been deactivated.', 'danger')
            return redirect(url_for('auth.logout'))

        return f(*args, **kwargs)

    return wrapper
