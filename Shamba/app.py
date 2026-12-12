import os
import requests
import csv
import io
from datetime import datetime
from flask import Flask, \
    request, \
    jsonify, \
    render_template, \
    redirect, \
    url_for, \
    flash, \
    Response
from flask_login import LoginManager, \
    login_user, \
    login_required, \
    logout_user, \
    current_user
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
from models import db, Transaction, Merchant
from utils import get_access_token, generate_password, query_stk_status

load_dotenv()

app = Flask(__name__)

# --- DATABASE CONFIGURATION (UPDATED FOR SUPABASE) ---
database_url = os.getenv("DATABASE_URL", "sqlite:///shamba_ledger.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = os.getenv("FLASK_SECRET_KEY")
# -----------------------------------------------------

db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

SHORTCODE = os.getenv("SHORTCODE")
CALLBACK_URL = os.getenv("CALLBACK_URL")
BASE_URL = "https://sandbox.safaricom.co.ke"


@login_manager.user_loader
def load_user(user_id):
    return Merchant.query.get(int(user_id))


# --- ROUTES ---

@app.route('/')
@login_required
def home():
    return render_template('index.html', business_name=current_user.business_name)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        merchant = Merchant.query.filter_by(username=username).first()

        if merchant and check_password_hash(merchant.password_hash, password):
            login_user(merchant)
            return redirect(url_for('home'))
        else:
            flash('Invalid username or password')
    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


@app.route("/pay", methods=["POST"])
@login_required
def initiate_payment():
    data = request.json
    phone = data.get("phone")
    amount = data.get("amount", 1)
    order_ref = data.get("order_reference", f"SHAMBA-{int(datetime.now().timestamp())}")

    existing_tx = Transaction.query.filter_by(order_reference=order_ref).first()
    if existing_tx:
        return jsonify({
            "error": f"Order Reference '{order_ref}' has already been used."
        }), 400

    new_tx = Transaction(
        merchant_id=current_user.id,
        order_reference=order_ref,
        phone_number=phone,
        amount=amount
    )
    db.session.add(new_tx)
    db.session.commit()

    try:
        token = get_access_token()
        if not token:
            return jsonify({"error": "Failed to get access token."}), 500

        password, timestamp = generate_password()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        payload = {
            "BusinessShortCode": SHORTCODE,
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline",
            "Amount": amount,
            "PartyA": phone,
            "PartyB": SHORTCODE,
            "PhoneNumber": phone,
            "CallBackURL": CALLBACK_URL,
            "AccountReference": order_ref,
            "TransactionDesc": "Shamba Payment"
        }

        response = requests.post(
            f"{BASE_URL}/mpesa/stkpush/v1/processrequest",
            json=payload,
            headers=headers
        )

        if response.status_code != 200:
            return jsonify({
                "error": f"Safaricom API Error: {response.text}"
            }), response.status_code

        res_data = response.json()
        if res_data.get("ResponseCode") == "0":
            new_tx.checkout_request_id = res_data.get("CheckoutRequestID")
            db.session.commit()
            return jsonify(res_data)
        else:
            return jsonify({
                "error": res_data.get("errorMessage", "Unknown error")
            }), 400

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/check_status/<order_ref>", methods=["POST"])
@login_required
def check_status(order_ref):
    tx = Transaction.query.filter_by(
        order_reference=order_ref,
        merchant_id=current_user.id
    ).first()

    if not tx:
        return jsonify({"error": "Transaction not found"}), 404

    if not tx.checkout_request_id:
        return jsonify({"error": "No Checkout ID found for this transaction"}), 400

    response = query_stk_status(tx.checkout_request_id)

    if response.get("ResultCode") == "0":
        tx.status = "Success"
        tx.mpesa_receipt = "Queried-Success"
        db.session.commit()
        return jsonify({"message": "Payment successful!", "status": "Success"})
    elif response.get("ResultCode") in ["1032", "1037", "1"]:
        tx.status = "Failed"
        db.session.commit()
        return jsonify({"message": "Payment failed or timed out.", "status": "Failed"})
    else:
        return jsonify({"message": "Still pending...", "status": "Pending"})


@app.route("/callback", methods=["POST"])
def mpesa_callback():
    data = request.get_json()
    try:
        stk_callback = data["Body"]["stkCallback"]
        checkout_id = stk_callback["CheckoutRequestID"]
        result_code = stk_callback["ResultCode"]

        tx = Transaction.query.filter_by(checkout_request_id=checkout_id).first()
        if tx:
            if result_code == 0:
                items = stk_callback["CallbackMetadata"]["Item"]
                amount = next(i["Value"] for i in items if i["Name"] == "Amount")
                receipt = next(
                    i["Value"] for i in items if i["Name"] == "MpesaReceiptNumber"
                )
                tx.status = "Success"
                tx.mpesa_receipt = receipt
                tx.amount = amount
            else:
                tx.status = "Failed"
            db.session.commit()
    except Exception as e:
        print(f"Error processing callback: {e}")
    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


@app.route("/ledger", methods=["GET"])
@login_required
def view_ledger():
    transactions = Transaction.query.filter_by(merchant_id=current_user.id).order_by(
        Transaction.created_at.desc()
    ).all()

    total_collected = sum(t.amount for t in transactions if t.status == "Success")
    pending_count = sum(1 for t in transactions if t.status == "Pending")
    failed_count = sum(1 for t in transactions if t.status == "Failed")

    return render_template(
        'ledger.html',
        transactions=transactions,
        business_name=current_user.business_name,
        total_collected=total_collected,
        pending_count=pending_count,
        failed_count=failed_count
    )


@app.route("/export_ledger")
@login_required
def export_ledger():
    transactions = Transaction.query.filter_by(merchant_id=current_user.id).order_by(
        Transaction.created_at.desc()
    ).all()

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        'Order Reference',
        'Phone Number',
        'Amount (KES)',
        'Status',
        'M-Pesa Receipt',
        'Date Created'
    ])

    for t in transactions:
        writer.writerow([
            t.order_reference,
            t.phone_number,
            t.amount,
            t.status,
            t.mpesa_receipt if t.mpesa_receipt else '-',
            t.created_at.strftime("%Y-%m-%d %H:%M:%S")
        ])

    output.seek(0)
    return Response(
        output,
        mimetype="text/csv",
        headers={
            "Content-Disposition": f"attachment;filename=Shamba_Ledger_{current_user.business_name}.csv"
        }
    )


@app.route("/setup-merchant")
def setup_merchant():
    if Merchant.query.first():
        return "Merchant already exists!"
    hashed_pw = generate_password_hash("shamba123")
    new_merchant = Merchant(
        username="admin",
        password_hash=hashed_pw,
        business_name="Shamba Agrovet"
    )
    db.session.add(new_merchant)
    db.session.commit()
    return "Merchant created! Username: admin, Password: shamba123"


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(port=5000, debug=True)
