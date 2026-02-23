from flask import Blueprint, jsonify, request
from flask_login import login_required, current_user
from datetime import datetime, timezone
from bson.objectid import ObjectId
from bson.errors import InvalidId

from app.database import Database
from app.utils import (
    send_notification,
    mark_notification_read,
    get_user_notifications
)

notifications_bp = Blueprint("notifications", __name__)


###############################################
# SAFE HELPERS
###############################################

def safe_oid(value):
    """Convert to ObjectId safely or return None."""
    if not value:
        return None
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError, ValueError):
        return None


def to_serializable(value):
    """Recursively convert MongoDB objects to JSON-safe types."""
    if isinstance(value, list):
        return [to_serializable(v) for v in value]

    if isinstance(value, dict):
        converted = {}
        for k, v in value.items():
            if isinstance(v, ObjectId):
                converted[k] = str(v)
            elif isinstance(v, datetime):
                converted[k] = v.astimezone(timezone.utc).isoformat()
            else:
                converted[k] = to_serializable(v)
        return converted

    return value


###############################################
# ROUTES
###############################################

@notifications_bp.route("/notifications", methods=["GET"])
@login_required
def get_notifications_route():
    """Return notifications for the logged-in user."""
    unread_only = request.args.get("unread", "false").lower() == "true"

    notifications = get_user_notifications(
        user_id=str(current_user.get_id()), unread_only=unread_only
    )

    return jsonify(to_serializable(notifications))


@notifications_bp.route("/notifications/<notification_id>/read", methods=["POST"])
@login_required
def mark_single_read(notification_id):
    """Mark one notification as read."""
    n_oid = safe_oid(notification_id)
    if not n_oid:
        return jsonify({"error": "Invalid notification ID"}), 400

    notifications_collection = Database.get_collection("notifications")
    notif = notifications_collection.find_one({"_id": n_oid})

    if not notif:
        return jsonify({"error": "Notification not found"}), 404

    # ensure user owns this notification
    user_oid = safe_oid(current_user.get_id())
    if notif.get("user_id") != user_oid:
        return jsonify({"error": "Unauthorized"}), 403

    mark_notification_read(str(n_oid))
    return jsonify({"success": True})


@notifications_bp.route("/notifications/mark-all-read", methods=["POST"])
@login_required
def mark_all_read():
    """Mark all notifications of current user as read."""
    user_oid = safe_oid(current_user.get_id())
    if not user_oid:
        return jsonify({"error": "Invalid user"}), 400

    notifications = Database.get_collection("notifications")
    notifications.update_many(
        {"user_id": user_oid, "read": False},
        {"$set": {"read": True, "updated_at": datetime.now(timezone.utc)}}
    )

    return jsonify({"success": True})


@notifications_bp.route("/notifications/count", methods=["GET"])
@login_required
def unread_count():
    """Return unread notifications count for current user."""
    user_oid = safe_oid(current_user.get_id())
    if not user_oid:
        return jsonify({"count": 0})

    notifications = Database.get_collection("notifications")
    count = notifications.count_documents({"user_id": user_oid, "read": False})

    return jsonify({"count": count})

@notifications_bp.route('/count', methods=['GET'])
@login_required
def notification_count():
    '''Return unread notification count for current user.'''
    try:
        user_oid = safe_oid(current_user.get_id())
        if not user_oid:
            return jsonify({'count': 0})

        notifications = Database.get_collection('notifications')
        count = notifications.count_documents({
            'user_id': user_oid,
            'read': False
        })

        return jsonify({'count': count})
    except Exception as e:
        print(f"Notification count error: {e}")
        return jsonify({'count': 0})