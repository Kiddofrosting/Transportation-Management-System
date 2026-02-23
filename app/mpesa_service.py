"""
M-Pesa Integration Service
Handles M-Pesa STK Push (Lipa na M-Pesa) for payments

This version (Option B - Finance-Ready):
- safer ObjectId handling
- idempotent callback processing
- creates transactions in `transactions` collection
- links payments to invoices or parcels
- improved logging, audit and error handling
"""

import requests
import base64
from datetime import datetime
from bson.objectid import ObjectId
from bson.errors import InvalidId
from config import Config
from app.database import Database
from app.utils import log_audit, safe_objectid, record_transaction
import logging

logger = logging.getLogger(__name__)


def _safe_oid(value):
    """Local wrapper for safe_objectid."""
    return safe_objectid(value)

def _oid_equal(a, b):
    """Check if two values represent the same ObjectId."""
    oid_a = _safe_oid(a)
    oid_b = _safe_oid(b)
    return oid_a == oid_b if (oid_a and oid_b) else False



class MpesaService:

    @staticmethod
    def _get_collection(name):
        return Database.get_collection(name)

    # -------------------------------
    # 1) Access Token
    # -------------------------------
    @staticmethod
    def get_access_token():
        url = Config.MPESA_OAUTH_URL
        auth = f"{Config.MPESA_CONSUMER_KEY}:{Config.MPESA_CONSUMER_SECRET}"
        encoded = base64.b64encode(auth.encode()).decode()

        headers = {
            "Authorization": f"Basic {encoded}"
        }

        response = requests.get(url, headers=headers)
        response.raise_for_status()

        return response.json().get("access_token")

    # -------------------------------
    # 2) Initiate STK Push
    # -------------------------------
    @staticmethod
    def initiate_stk_push(phone_number, amount, account_reference, transaction_desc):

        token = MpesaService.get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        payload = {
            "BusinessShortCode": Config.MPESA_SHORTCODE,
            "Password": Config.MPESA_PASSWORD,
            "Timestamp": datetime.now().strftime("%Y%m%d%H%M%S"),
            "TransactionType": "CustomerPayBillOnline",
            "Amount": amount,
            "PartyA": phone_number,
            "PartyB": Config.MPESA_SHORTCODE,
            "PhoneNumber": phone_number,
            "CallBackURL": Config.MPESA_CALLBACK_URL,
            "AccountReference": account_reference,
            "TransactionDesc": transaction_desc
        }

        response = requests.post(Config.MPESA_STK_PUSH_URL, json=payload, headers=headers)
        resp_json = response.json()

        # Store request in database (idempotent by CheckoutRequestID)
        checkout_id = resp_json.get("CheckoutRequestID")
        merchant_id = resp_json.get("MerchantRequestID")

        try:
            MpesaService.log_transaction(
                phone_number,
                amount,
                account_reference,
                checkout_id,
                merchant_id,
                resp_json.get("ResponseCode") or resp_json.get("ResponseCode", ""),
                status='pending'
            )
        except Exception as e:
            logger.exception("Failed to log STK push request: %s", e)

        return resp_json

    # -------------------------------
    # 3) Query STK Status (placeholder)
    # -------------------------------
    @staticmethod
    def query_transaction(checkout_request_id):
        # Not implemented in this version
        return {"status": "not_implemented"}

    # -------------------------------
    # 4) Record STK Push request
    # -------------------------------
    @staticmethod
    def log_transaction(phone_number, amount, account_reference,
                        checkout_request_id, merchant_request_id, response_code=None, status='pending'):

        mpesa_collection = MpesaService._get_collection("mpesa_transactions")

        # Upsert to avoid duplicate request records
        try:
            mpesa_collection.update_one(
                {"checkout_request_id": checkout_request_id},
                {"$set": {
                    "phone_number": phone_number,
                    "amount": amount,
                    "account_reference": account_reference,
                    "checkout_request_id": checkout_request_id,
                    "merchant_request_id": merchant_request_id,
                    "response_code": response_code,
                    "status": status,
                    "updated_at": datetime.now()
                },
                 "$setOnInsert": {"created_at": datetime.now()}
                },
                upsert=True
            )
        except Exception:
            # fallback insert
            mpesa_collection.insert_one({
                "phone_number": phone_number,
                "amount": amount,
                "account_reference": account_reference,
                "checkout_request_id": checkout_request_id,
                "merchant_request_id": merchant_request_id,
                "response_code": response_code,
                "status": status,
                "created_at": datetime.now(),
                "updated_at": datetime.now()
            })

    # -------------------------------
    # 5) Process Callback
    # -------------------------------
    @staticmethod
    def process_callback(callback_data):
        """Process M-Pesa API callback.

        This implementation is idempotent: if a checkout_request_id was already
        processed as completed we skip creating duplicate transactions.
        """
        try:
            body = callback_data.get("Body", {})
            stk_callback = body.get("stkCallback", {})

            checkout_request_id = stk_callback.get("CheckoutRequestID")
            result_code = stk_callback.get("ResultCode")
            result_desc = stk_callback.get("ResultDesc")

            mpesa_collection = MpesaService._get_collection("mpesa_transactions")

            logger.info(f"M-Pesa callback received: {stk_callback}")

            # Defensive: ensure we have checkout id
            if not checkout_request_id:
                logger.warning("Mpesa callback missing CheckoutRequestID: %s", stk_callback)
                return False

            # If result_code indicates success
            if result_code == 0:
                # Extract metadata safely
                metadata = stk_callback.get("CallbackMetadata", {}).get("Item", [])

                mpesa_receipt = None
                phone_number = None
                amount = None

                for item in metadata:
                    name = item.get("Name")
                    value = item.get("Value")
                    if name == "MpesaReceiptNumber":
                        mpesa_receipt = value
                    elif name == "PhoneNumber":
                        phone_number = value
                    elif name == "Amount":
                        amount = value

                # Load existing mpesa txn
                txn = mpesa_collection.find_one({"checkout_request_id": checkout_request_id})

                # Idempotency check: if already completed with same receipt, skip
                if txn and txn.get('status') == 'completed' and txn.get('mpesa_receipt') == mpesa_receipt:
                    logger.info("Mpesa callback already processed for %s", checkout_request_id)
                    return True

                # Update transaction record
                mpesa_collection.update_one(
                    {"checkout_request_id": checkout_request_id},
                    {"$set": {
                        "status": "completed",
                        "mpesa_receipt": mpesa_receipt,
                        "phone_number": phone_number,
                        "amount": amount,
                        "result_desc": result_desc,
                        "updated_at": datetime.now()
                    }}
                )

                # Fetch updated record
                txn = mpesa_collection.find_one({"checkout_request_id": checkout_request_id})

                if txn:
                    # Process business logic: mark invoice/parcel paid and create a transaction
                    MpesaService._handle_successful_payment(txn, mpesa_receipt, amount)

                return True

            else:
                # Failed STK Push - update record
                mpesa_collection.update_one(
                    {"checkout_request_id": checkout_request_id},
                    {"$set": {
                        "status": "failed",
                        "result_desc": result_desc,
                        "updated_at": datetime.now()
                    }}
                )
                logger.warning("Mpesa STK push failed: %s (%s)", checkout_request_id, result_desc)
                return False

        except Exception as e:
            logger.exception("M-Pesa callback error: %s", e)
            return False

    # -------------------------------
    # 6) Internal: handle successful payment linking & accounting
    # -------------------------------
    @staticmethod
    def _handle_successful_payment(mpesa_txn, mpesa_receipt, amount):
        """
        mpesa_txn: document from mpesa_transactions collection
        mpesa_receipt: str (receipt number)
        amount: numeric (from callback metadata) or None
        """
        account_reference = mpesa_txn.get('account_reference')
        if not account_reference:
            log_audit(None, 'mpesa_no_reference', f"MPESA txn {mpesa_txn.get('_id')} has no account_reference", str(mpesa_txn.get('_id')))
            return

        # Try invoice first
        invoices = MpesaService._get_collection('invoices')
        parcels = MpesaService._get_collection('parcels')

        invoice = invoices.find_one({'invoice_number': account_reference})

        recorded_by = getattr(Config, 'SYSTEM_USER_ID', None)
        currency = getattr(Config, 'DEFAULT_CURRENCY', 'KES')

        if invoice:
            # determine amount: prefer mpesa amount, fall back to invoice total
            pay_amount = amount if amount is not None else invoice.get('total') or invoice.get('amount_due')

            # update invoice record
            invoices.update_one(
                {'invoice_number': account_reference},
                {'$set': {
                    'status': 'paid',
                    'payment_method': 'mpesa',
                    'payment_reference': mpesa_receipt,
                    'paid_at': datetime.now()
                }}
            )

            # Update related parcels inside invoice
            for item in invoice.get('items', []):
                pid = safe_objectid(item.get('parcel_id'))
                if pid:
                    parcels.update_one(
                        {'_id': pid},
                        {'$set': {
                            'payment_status': 'paid',
                            'payment_method': 'mpesa',
                            'payment_reference': mpesa_receipt
                        }}
                    )

            # Create income transaction (idempotent check by reference)
            try:
                txs = MpesaService._get_collection('transactions')
                # Avoid duplicate by checking reference + mpesa_receipt
                existing = txs.find_one({'reference': mpesa_receipt, 'related_id': safe_objectid(invoice.get('_id'))})
                if not existing:
                    record_transaction(
                        transaction_type='income',
                        category='invoice',
                        amount=pay_amount or 0,
                        description=f"Invoice {account_reference} paid via M-Pesa",
                        payment_method='mpesa',
                        reference=mpesa_receipt,
                        related_id=invoice.get('_id'),
                        recorded_by=recorded_by,
                        currency=currency
                    )
            except Exception as e:
                logger.exception("Failed to record transaction for invoice %s: %s", account_reference, e)

            log_audit(recorded_by, 'mpesa_invoice_paid', f"Invoice {account_reference} paid via M-Pesa", str(invoice.get('_id')))
            return

        # Try parcel
        parcel = parcels.find_one({'tracking_number': account_reference})
        if parcel:
            pay_amount = amount if amount is not None else parcel.get('amount') or parcel.get('price') or parcel.get('amount_due')

            parcels.update_one(
                {'tracking_number': account_reference},
                {'$set': {
                    'payment_status': 'paid',
                    'payment_method': 'mpesa',
                    'payment_reference': mpesa_receipt,
                    'paid_at': datetime.now()
                }}
            )

            # Create income transaction (avoid dupes)
            try:
                txs = MpesaService._get_collection('transactions')
                existing = txs.find_one({'reference': mpesa_receipt, 'related_id': safe_objectid(parcel.get('_id'))})
                if not existing:
                    record_transaction(
                        transaction_type='income',
                        category='parcel',
                        amount=pay_amount or 0,
                        description=f"Parcel {account_reference} paid via M-Pesa",
                        payment_method='mpesa',
                        reference=mpesa_receipt,
                        related_id=parcel.get('_id'),
                        recorded_by=recorded_by,
                        currency=currency
                    )
            except Exception as e:
                logger.exception("Failed to record transaction for parcel %s: %s", account_reference, e)

            log_audit(recorded_by, 'mpesa_parcel_paid', f"Parcel {account_reference} paid via M-Pesa", str(parcel.get('_id')))
            return

        # If neither invoice nor parcel matched, log for manual reconciliation
        log_audit(recorded_by, 'mpesa_unknown_reference', f"Unknown account_reference {account_reference} paid via M-Pesa (receipt {mpesa_receipt})", str(mpesa_txn.get('_id')))
        logger.warning("MPESA payment received for unknown reference: %s", account_reference)
