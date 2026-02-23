# app/vehicles.py (updated)
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.middleware import manager_or_admin_required
from app.models import Vehicle
from app.database import Database
from app.utils import (
    log_audit,
    save_uploaded_file,
    send_notification,
    safe_objectid,
    record_transaction,
    format_currency,
)
from bson.objectid import ObjectId
from datetime import datetime, timezone

vehicles_bp = Blueprint('vehicles', __name__)


# ----------------------------------------------------------------------
# HELPERS
# ----------------------------------------------------------------------
def _now():
    return datetime.now(timezone.utc)


def _to_str_id(doc):
    """Ensure a document's _id is a string for templates."""
    if isinstance(doc, dict) and '_id' in doc:
        try:
            doc['_id'] = str(doc['_id'])
        except Exception:
            pass
    return doc


def _ensure_vehicle_docs(vehicle):
    """Make sure vehicle.documents is a list we can append to."""
    if not hasattr(vehicle, 'documents') or vehicle.documents is None:
        vehicle.documents = []
    if not isinstance(vehicle.documents, list):
        try:
            vehicle.documents = list(vehicle.documents)
        except Exception:
            vehicle.documents = []


# ----------------------------------------------------------------------
# LIST VEHICLES
# ----------------------------------------------------------------------
@vehicles_bp.route('/')
@login_required
@manager_or_admin_required
def index():
    page = request.args.get('page', 1, type=int)
    per_page = 20
    status_filter = request.args.get('status', '')
    category_filter = request.args.get('category', '')

    vehicles_collection = Database.get_collection('vehicles')

    query = {}
    if status_filter:
        query['status'] = status_filter
    if category_filter:
        query['category'] = category_filter

    total = vehicles_collection.count_documents(query)

    cursor = vehicles_collection.find(query).sort('created_at', -1).skip((page - 1) * per_page).limit(per_page)

    vehicles = []
    for v in cursor:
        v = _to_str_id(v)
        try:
            svc = v.get('service_due_date')
            if svc:
                if isinstance(svc, datetime):
                    days_until = (svc - _now()).days
                    if 0 <= days_until <= 7:
                        v['service_alert'] = f"Service due in {days_until} days"
        except Exception:
            pass

        vehicles.append(v)

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'vehicles/index.html',
        vehicles=vehicles,
        page=page,
        total_pages=total_pages,
        status_filter=status_filter,
        category_filter=category_filter
    )


# ----------------------------------------------------------------------
# ADD VEHICLE
# ----------------------------------------------------------------------
@vehicles_bp.route('/add', methods=['GET', 'POST'])
@login_required
@manager_or_admin_required
def add():
    if request.method == 'POST':
        try:
            registration_number = (request.form.get('registration_number') or '').strip()
            category = request.form.get('category') or ''
            make = request.form.get('make') or ''
            model = request.form.get('model') or ''
            year = int(request.form.get('year') or 0)
            fuel_type = request.form.get('fuel_type') or 'diesel'
            fuel_capacity = float(request.form.get('fuel_capacity') or 0)
            mileage = float(request.form.get('mileage') or 0)
        except Exception:
            flash('Invalid input provided', 'danger')
            return render_template('vehicles/add.html')

        if not registration_number:
            flash('Registration number is required', 'danger')
            return render_template('vehicles/add.html')

        vehicles_collection = Database.get_collection('vehicles')

        if vehicles_collection.find_one({'registration_number': registration_number}):
            flash('Vehicle with this registration number already exists', 'danger')
            return render_template('vehicles/add.html')

        vehicle = Vehicle(
            registration_number=registration_number,
            category=category,
            make=make,
            model=model,
            year=year,
            fuel_type=fuel_type,
            fuel_capacity=fuel_capacity,
            mileage=mileage,
            status='available',
            created_at=_now(),
            updated_at=_now(),
        )

        vehicle_id = vehicle.save()

        log_audit(current_user._id, 'vehicle_create', f'Created vehicle {registration_number}', str(vehicle_id))

        flash('Vehicle added successfully', 'success')
        return redirect(url_for('vehicles.view', vehicle_id=str(vehicle_id)))

    return render_template('vehicles/add.html')


# ----------------------------------------------------------------------
# VIEW VEHICLE (WITH GPS SNAPSHOT)
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>')
@login_required
def view(vehicle_id):
    vehicle = Vehicle.get_by_id(vehicle_id)

    if not vehicle:
        flash('Vehicle not found', 'danger')
        return redirect(url_for('vehicles.index'))

    oid = safe_objectid(vehicle_id)

    trips_collection = Database.get_collection('trips')
    fuel_collection = Database.get_collection('fuel')
    maintenance_collection = Database.get_collection('maintenance')

    # dual match
    trips = list(trips_collection.find({
        "$or": [
            {'vehicle_id': oid},
            {'vehicle_id': str(vehicle_id)}
        ]
    }).sort('created_at', -1).limit(10))

    fuel_records = list(fuel_collection.find({
        "$or": [
            {'vehicle_id': oid},
            {'vehicle_id': str(vehicle_id)}
        ]
    }).sort('date', -1).limit(10))

    maintenance_records = list(maintenance_collection.find({
        "$or": [
            {'vehicle_id': oid},
            {'vehicle_id': str(vehicle_id)}
        ]
    }).sort('scheduled_date', -1).limit(10))

    # Normalize for template
    for t in trips:
        t['_id'] = str(t['_id'])
    for f in fuel_records:
        f['_id'] = str(f['_id'])
    for m in maintenance_records:
        m['_id'] = str(m['_id'])

    # ----------------------------------------------------------------------
    # GPS SNAPSHOT (aligned to gps_service.py)
    # ----------------------------------------------------------------------
    gps_col = Database.get_collection("gps_tracking")
    latest_gps = gps_col.find_one(
        {
            "$or": [
                {"vehicle_id": oid},
                {"vehicle_id": str(vehicle_id)}
            ]
        },
        sort=[("timestamp", -1)]
    )

    if latest_gps:
        latest_gps["_id"] = str(latest_gps["_id"])
        latest_gps["timestamp"] = latest_gps["timestamp"].isoformat()

    return render_template(
        'vehicles/view.html',
        vehicle=vehicle,
        trips=trips,
        fuel_records=fuel_records,
        maintenance_records=maintenance_records,
        latest_gps=latest_gps
    )


# ----------------------------------------------------------------------
# EDIT VEHICLE
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/edit', methods=['GET', 'POST'])
@login_required
@manager_or_admin_required
def edit(vehicle_id):
    vehicle = Vehicle.get_by_id(vehicle_id)

    if not vehicle:
        flash('Vehicle not found', 'danger')
        return redirect(url_for('vehicles.index'))

    if request.method == 'POST':
        try:
            vehicle.make = request.form.get('make') or vehicle.make
            vehicle.model = request.form.get('model') or vehicle.model
            vehicle.year = int(request.form.get('year') or vehicle.year)
            vehicle.fuel_type = request.form.get('fuel_type') or vehicle.fuel_type
            vehicle.fuel_capacity = float(request.form.get('fuel_capacity') or vehicle.fuel_capacity)
            vehicle.mileage = float(request.form.get('mileage') or vehicle.mileage)
            vehicle.status = request.form.get('status') or vehicle.status
            vehicle.condition = request.form.get('condition') or vehicle.condition

            svc_date = request.form.get('service_due_date')
            if svc_date:
                try:
                    if isinstance(svc_date, str):
                        vehicle.service_due_date = datetime.fromisoformat(svc_date)
                except Exception:
                    pass

            lic_exp = request.form.get('license_expiry')
            if lic_exp:
                try:
                    vehicle.license_expiry = datetime.fromisoformat(lic_exp)
                except Exception:
                    pass

            vehicle.updated_at = _now()
            vehicle.save()

            log_audit(current_user._id, 'vehicle_update', f'Updated vehicle {vehicle.registration_number}', str(vehicle_id))

            flash('Vehicle updated successfully', 'success')
            return redirect(url_for('vehicles.view', vehicle_id=str(vehicle_id)))
        except Exception:
            flash('Failed to update vehicle', 'danger')
            return redirect(url_for('vehicles.edit', vehicle_id=str(vehicle_id)))

    return render_template('vehicles/edit.html', vehicle=vehicle)


# ----------------------------------------------------------------------
# DELETE VEHICLE
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/delete', methods=['POST'])
@login_required
@manager_or_admin_required
def delete(vehicle_id):
    oid = safe_objectid(vehicle_id)
    if not oid:
        flash('Invalid vehicle ID', 'danger')
        return redirect(url_for('vehicles.index'))

    vehicles_collection = Database.get_collection('vehicles')
    vehicle = vehicles_collection.find_one({'_id': oid})

    if not vehicle:
        flash('Vehicle not found', 'danger')
        return redirect(url_for('vehicles.index'))

    trips_collection = Database.get_collection('trips')

    active_trips = trips_collection.count_documents({
        'status': 'in_progress',
        "$or": [
            {'vehicle_id': oid},
            {'vehicle_id': str(vehicle_id)}
        ]
    })

    if active_trips > 0:
        flash('Cannot delete vehicle with active trips', 'danger')
        return redirect(url_for('vehicles.view', vehicle_id=str(vehicle_id)))

    vehicles_collection.delete_one({'_id': oid})

    log_audit(current_user._id, 'vehicle_delete', f'Deleted vehicle {vehicle.get("registration_number")}', str(vehicle_id))

    flash('Vehicle deleted successfully', 'success')
    return redirect(url_for('vehicles.index'))


# ----------------------------------------------------------------------
# UPLOAD DOCUMENT
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/upload-document', methods=['POST'])
@login_required
@manager_or_admin_required
def upload_document(vehicle_id):
    vehicle = Vehicle.get_by_id(vehicle_id)

    if not vehicle:
        return jsonify({'error': 'Vehicle not found'}), 404

    if 'document' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400

    file = request.files['document']
    doc_type = request.form.get('document_type') or 'document'

    if file:
        filepath = save_uploaded_file(file, 'vehicles')
        if filepath:
            document = {
                'type': doc_type,
                'filename': file.filename,
                'filepath': filepath,
                'uploaded_at': _now(),
                'uploaded_by': safe_objectid(current_user._id)
            }

            _ensure_vehicle_docs(vehicle)

            vehicle.documents.append(document)
            vehicle.updated_at = _now()
            vehicle.save()

            log_audit(current_user._id, 'vehicle_document_upload',
                      f'Uploaded {doc_type} for {vehicle.registration_number}', str(vehicle_id))

            return jsonify({'success': True, 'document': document})

    return jsonify({'error': 'File upload failed'}), 400


# ----------------------------------------------------------------------
# SCHEDULE SERVICE
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/schedule-service', methods=['POST'])
@login_required
@manager_or_admin_required
def schedule_service(vehicle_id):
    v = Vehicle.get_by_id(vehicle_id)
    if not v:
        return jsonify({'error': 'Vehicle not found'}), 404

    date_str = request.form.get('scheduled_date') if request.form else None
    if not date_str and request.is_json:
        date_str = request.json.get('scheduled_date')

    description = (request.form.get('description') if request.form else None) or \
                  (request.json.get('description') if request.is_json else None)
    est_cost = (request.form.get('estimated_cost') if request.form else None) or \
               (request.json.get('estimated_cost') if request.is_json else None)

    try:
        scheduled_date = datetime.fromisoformat(date_str) if date_str else _now()
        if scheduled_date.tzinfo is None:
            scheduled_date = scheduled_date.replace(tzinfo=timezone.utc)
    except Exception:
        scheduled_date = _now()

    try:
        est_cost = float(est_cost) if est_cost else 0.0
    except Exception:
        est_cost = 0.0

    maintenance_col = Database.get_collection('maintenance')
    rec = {
        'vehicle_id': safe_objectid(v._id) or v._id,
        'maintenance_type': 'service',
        'scheduled_date': scheduled_date,
        'description': description,
        'estimated_cost': est_cost,
        'status': 'scheduled',
        'scheduled_by': safe_objectid(current_user._id) or current_user._id,
        'created_at': _now()
    }

    res = maintenance_col.insert_one(rec)

    if est_cost > 0:
        try:
            record_transaction(
                transaction_type='expense',
                category='maintenance_reserve',
                amount=est_cost,
                description=f'Estimated maintenance for {v.registration_number} (record {res.inserted_id})',
                related_id=res.inserted_id,
                recorded_by=current_user._id
            )
        except Exception:
            log_audit(current_user._id, 'transaction_error', 'Failed to record maintenance reservation',
                      str(res.inserted_id))

    if scheduled_date.date() == _now().date():
        vehicles_col = Database.get_collection('vehicles')
        vehicles_col.update_one(
            {'_id': safe_objectid(v._id)},
            {'$set': {'status': 'maintenance', 'updated_at': _now()}}
        )

    log_audit(current_user._id, 'maintenance_schedule',
              f'Scheduled maintenance for vehicle {vehicle_id}', str(res.inserted_id))

    try:
        managers = Database.get_collection('users').find({'role': {'$in': ['admin', 'manager']}})
        for m in managers:
            send_notification(
                str(m.get('_id')),
                'Maintenance Scheduled',
                f'Vehicle {v.registration_number} maintenance scheduled for {scheduled_date.date()}',
                'info'
            )
    except Exception:
        pass

    return jsonify({'success': True, 'maintenance_id': str(res.inserted_id)})


# ----------------------------------------------------------------------
# COMPLETE SERVICE
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/complete-service/<maintenance_id>', methods=['POST'])
@login_required
@manager_or_admin_required
def complete_service(vehicle_id, maintenance_id):
    v = Vehicle.get_by_id(vehicle_id)
    if not v:
        return jsonify({'error': 'Vehicle not found'}), 404

    maintenance_col = Database.get_collection('maintenance')
    m_oid = safe_objectid(maintenance_id)
    rec = maintenance_col.find_one({'_id': m_oid})
    if not rec:
        return jsonify({'error': 'Maintenance record not found'}), 404

    if request.is_json:
        actual_cost_raw = request.json.get('actual_cost')
        notes = request.json.get('notes', '')
    else:
        actual_cost_raw = request.form.get('actual_cost')
        notes = request.form.get('notes', '')

    try:
        actual_cost = float(actual_cost_raw) if actual_cost_raw else 0.0
    except Exception:
        actual_cost = 0.0

    maintenance_col.update_one(
        {'_id': m_oid},
        {'$set': {
            'status': 'completed',
            'completed_date': _now(),
            'actual_cost': actual_cost,
            'completion_notes': notes,
            'completed_by': safe_objectid(current_user._id) or current_user._id,
            'updated_at': _now()
        }}
    )

    if actual_cost > 0:
        try:
            record_transaction(
                transaction_type='expense',
                category='maintenance',
                amount=actual_cost,
                description=f'Completed maintenance for {v.registration_number}: {notes}',
                related_id=m_oid,
                recorded_by=current_user._id
            )
        except Exception:
            log_audit(current_user._id, 'transaction_error',
                      'Failed to record maintenance expense', str(m_oid))

    Database.get_collection('vehicles').update_one(
        {'_id': safe_objectid(v._id)},
        {'$set': {'status': 'available', 'updated_at': _now()}}
    )

    log_audit(current_user._id, 'maintenance_complete',
              f'Completed maintenance {maintenance_id} for vehicle {vehicle_id}', str(maintenance_id))

    return jsonify({'success': True})


# ----------------------------------------------------------------------
# REMINDERS
# ----------------------------------------------------------------------
@vehicles_bp.route('/<vehicle_id>/reminders')
@login_required
def check_reminders(vehicle_id):
    vehicle = Vehicle.get_by_id(vehicle_id)
    if not vehicle:
        return jsonify({'error': 'Vehicle not found'}), 404

    reminders = []

    try:
        if getattr(vehicle, 'service_due_date', None):
            days = (vehicle.service_due_date - _now()).days
            if days <= 7:
                reminders.append({
                    'type': 'service',
                    'message': f'Service due in {days} days',
                    'priority': 'high' if days <= 3 else 'medium'
                })

        if getattr(vehicle, 'license_expiry', None):
            days = (vehicle.license_expiry - _now()).days
            if days <= 30:
                reminders.append({
                    'type': 'license',
                    'message': f'License expires in {days} days',
                    'priority': 'high' if days <= 7 else 'medium'
                })

        if getattr(vehicle, 'inspection_expiry', None):
            days = (vehicle.inspection_expiry - _now()).days
            if days <= 30:
                reminders.append({
                    'type': 'inspection',
                    'message': f'Inspection expires in {days} days',
                    'priority': 'high' if days <= 7 else 'medium'
                })

    except Exception:
        pass

    return jsonify({'reminders': reminders})
@vehicles_bp.route('/<vehicle_id>/gps')
@login_required
def gps_page(vehicle_id):
    vehicle = Vehicle.get_by_id(vehicle_id)
    if not vehicle:
        flash("Vehicle not found", "danger")
        return redirect(url_for('vehicles.index'))

    gps_col = Database.get_collection("gps_tracking")
    gps_points = list(gps_col.find(
        {
            "$or": [
                {"vehicle_id": safe_objectid(vehicle_id)},
                {"vehicle_id": vehicle_id}
            ]
        }
    ).sort("timestamp", -1).limit(50))

    for p in gps_points:
        p["_id"] = str(p["_id"])
        if isinstance(p["timestamp"], datetime):
            p["timestamp"] = p["timestamp"].isoformat()

    return render_template(
        "vehicles/gps_page.html",
        vehicle=vehicle,
        gps_points=gps_points
    )
