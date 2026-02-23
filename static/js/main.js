// Initialize when DOM is ready
document.addEventListener('DOMContentLoaded', function() {
    console.log('🚀 Twende Transport System Loaded');

    // Initialize all components
    initPasswordToggle();
    initSidebarToggle();
    initFormValidation();
    initNotifications();
    initTooltips();

    // Auto-dismiss alerts after 5 seconds
    autoDismissAlerts();
});

// =============================
// PARCEL ACTIONS (Full Version)
// =============================
document.addEventListener("DOMContentLoaded", () => {

    // Check if action buttons exist before attaching events
    const updateStatusBtn = document.querySelector("#btnUpdateStatus");
    const assignTripBtn = document.querySelector("#btnAssignTrip");
    const recordPaymentBtn = document.querySelector("#btnRecordPayment");

    // -------- Update Status -------- //
    if (updateStatusBtn) {
        updateStatusBtn.addEventListener("click", () => {
            const parcelId = updateStatusBtn.dataset.id;

            const newStatus = prompt("Enter new status (pending, in_transit, delivered):");

            if (!newStatus) return;

            fetch(`/parcels/${parcelId}/update-status`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ status: newStatus })
            })
            .then(res => res.json())
            .then(data => {
                alert(data.message || "Status updated");
                location.reload();
            })
            .catch(err => console.error(err));
        });
    }

    // -------- Assign Trip -------- //
    if (assignTripBtn) {
        assignTripBtn.addEventListener("click", () => {
            const parcelId = assignTripBtn.dataset.id;

            const tripId = prompt("Enter the Trip ID to assign this parcel:");

            if (!tripId) return;

            fetch(`/parcels/${parcelId}/assign-trip`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ trip_id: tripId })
            })
            .then(res => res.json())
            .then(data => {
                alert(data.message || "Parcel assigned to trip");
                location.reload();
            })
            .catch(err => console.error(err));
        });
    }

    // -------- Record Payment -------- //
    if (recordPaymentBtn) {
        recordPaymentBtn.addEventListener("click", () => {
            const parcelId = recordPaymentBtn.dataset.id;

            if (!confirm("Mark this parcel as PAID?")) return;

            fetch(`/parcels/${parcelId}/record-payment`, {
                method: "POST"
            })
            .then(res => res.json())
            .then(data => {
                alert(data.message || "Payment recorded");
                location.reload();
            })
            .catch(err => console.error(err));
        });
    }

});


/**
 * Password Show/Hide Toggle
 */
function initPasswordToggle() {
    // Find all password inputs
    const passwordInputs = document.querySelectorAll('input[type="password"]');

    passwordInputs.forEach(input => {
        // Skip if already wrapped
        if (input.parentElement.classList.contains('password-input-group')) {
            return;
        }

        // Create wrapper
        const wrapper = document.createElement('div');
        wrapper.className = 'password-input-group';

        // Wrap the input
        input.parentNode.insertBefore(wrapper, input);
        wrapper.appendChild(input);

        // Create toggle button
        const toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.className = 'password-toggle';
        toggleBtn.innerHTML = '<i class="bi bi-eye"></i>';
        toggleBtn.setAttribute('aria-label', 'Toggle password visibility');

        // Add toggle functionality
        toggleBtn.addEventListener('click', function() {
            const type = input.type === 'password' ? 'text' : 'password';
            input.type = type;

            // Change icon
            const icon = toggleBtn.querySelector('i');
            if (type === 'password') {
                icon.className = 'bi bi-eye';
            } else {
                icon.className = 'bi bi-eye-slash';
            }
        });

        // Append button
        wrapper.appendChild(toggleBtn);
    });

    console.log('Password toggle initialized');
}

/**
 * Sidebar Toggle for Mobile
 */
function initSidebarToggle() {
    const sidebarToggle = document.getElementById('sidebarToggle');
    const sidebar = document.getElementById('sidebar');

    if (sidebarToggle && sidebar) {
        sidebarToggle.addEventListener('click', function() {
            sidebar.classList.toggle('show');
        });

        // Close sidebar when clicking outside on mobile
        document.addEventListener('click', function(event) {
            if (window.innerWidth <= 768) {
                if (!sidebar.contains(event.target) &&
                    !sidebarToggle.contains(event.target) &&
                    sidebar.classList.contains('show')) {
                    sidebar.classList.remove('show');
                }
            }
        });

        console.log(' Sidebar toggle initialized');
    }
}

/**
 * Form Validation Enhancement
 */
function initFormValidation() {
    const forms = document.querySelectorAll('form');

    forms.forEach(form => {
        form.addEventListener('submit', function(event) {
            // Check password confirmation
            const password = form.querySelector('input[name="password"]');
            const confirmPassword = form.querySelector('input[name="confirm_password"]');

            if (password && confirmPassword) {
                if (password.value !== confirmPassword.value) {
                    event.preventDefault();
                    showAlert('Passwords do not match!', 'danger');
                    confirmPassword.focus();
                    return false;
                }
            }

            // Check phone format for Kenyan numbers
            const phone = form.querySelector('input[name="phone"]');
            if (phone && phone.value) {
                const phonePattern = /^(\+?254|0)[17]\d{8}$/;
                if (!phonePattern.test(phone.value.replace(/\s/g, ''))) {
                    event.preventDefault();
                    showAlert('Invalid phone number format. Use: +254712345678 or 0712345678', 'danger');
                    phone.focus();
                    return false;
                }
            }
        });
    });

    console.log(' Form validation initialized');
}

/**
 * Load Notifications
 */
function initNotifications() {
    // Check if user is authenticated
    const notificationBadge = document.getElementById('notificationCount');
    if (!notificationBadge) return;

    loadNotificationCount();

    // Refresh every 30 seconds
    setInterval(loadNotificationCount, 30000);

    console.log(' Notifications initialized');
}

function loadNotificationCount() {
    fetch('/api/notifications/count')
        .then(response => response.json())
        .then(data => {
            const badge = document.getElementById('notificationCount');
            if (badge) {
                if (data.count > 0) {
                    badge.textContent = data.count;
                    badge.style.display = 'block';
                } else {
                    badge.style.display = 'none';
                }
            }
        })
        .catch(error => {
            console.error('Error loading notifications:', error);
        });
}

/**
 * Initialize Bootstrap Tooltips
 */
function initTooltips() {
    const tooltipTriggerList = document.querySelectorAll('[data-bs-toggle="tooltip"]');
    if (tooltipTriggerList.length > 0 && typeof bootstrap !== 'undefined') {
        const tooltipList = [...tooltipTriggerList].map(tooltipTriggerEl =>
            new bootstrap.Tooltip(tooltipTriggerEl)
        );
        console.log(' Tooltips initialized');
    }
}

/**
 * Auto-dismiss Alerts
 */
function autoDismissAlerts() {
    const alerts = document.querySelectorAll('.alert:not(.alert-permanent)');

    alerts.forEach(alert => {
        setTimeout(() => {
            const bsAlert = new bootstrap.Alert(alert);
            bsAlert.close();
        }, 5000);
    });
}

/**
 * Show Alert Message
 */
function showAlert(message, type = 'info') {
    const alertContainer = document.createElement('div');
    alertContainer.className = `alert alert-${type} alert-dismissible fade show`;
    alertContainer.setAttribute('role', 'alert');
    alertContainer.innerHTML = `
        ${message}
        <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
    `;

    // Insert at the top of main content
    const mainContent = document.querySelector('.main-content') || document.body;
    mainContent.insertBefore(alertContainer, mainContent.firstChild);

    // Auto-dismiss after 5 seconds
    setTimeout(() => {
        alertContainer.remove();
    }, 5000);
}

/**
 * Confirm Delete Action
 */
function confirmDelete(message = 'Are you sure you want to delete this item?') {
    return confirm(message);
}

/**
 * Format Currency (Kenyan Shillings)
 */
function formatCurrency(amount) {
    return new Intl.NumberFormat('en-KE', {
        style: 'currency',
        currency: 'KES'
    }).format(amount);
}

/**
 * Format Date
 */
function formatDate(date) {
    return new Date(date).toLocaleDateString('en-KE', {
        year: 'numeric',
        month: 'long',
        day: 'numeric'
    });
}

/**
 * Show Loading Spinner
 */
function showLoading(element) {
    const spinner = document.createElement('span');
    spinner.className = 'spinner';
    spinner.id = 'loadingSpinner';
    element.appendChild(spinner);
}

function hideLoading() {
    const spinner = document.getElementById('loadingSpinner');
    if (spinner) {
        spinner.remove();
    }
}

/**
 * Copy to Clipboard
 */
function copyToClipboard(text) {
    navigator.clipboard.writeText(text).then(() => {
        showAlert('Copied to clipboard!', 'success');
    }).catch(err => {
        console.error('Failed to copy:', err);
        showAlert('Failed to copy to clipboard', 'danger');
    });
}

/**
 * Validate Email
 */
function validateEmail(email) {
    const re = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    return re.test(email);
}

/**
 * Validate Phone (Kenyan format)
 */
function validatePhone(phone) {
    const re = /^(\+?254|0)[17]\d{8}$/;
    return re.test(phone.replace(/\s/g, ''));
}

// Export functions for use in other scripts
window.TwendeApp = {
    showAlert,
    confirmDelete,
    formatCurrency,
    formatDate,
    showLoading,
    hideLoading,
    copyToClipboard,
    validateEmail,
    validatePhone,
    loadNotificationCount
};

console.log('Twende Transport JavaScript Loaded');