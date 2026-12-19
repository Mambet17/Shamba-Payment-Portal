import os
import io
import csv
import json
import requests
from datetime import datetime, date
from flask import Flask, \
    request, \
    jsonify, \
    render_template, \
    redirect, \
    url_for, \
    flash, \
    Response, \
    session, \
    send_file
from flask_login import LoginManager, \
    login_user, \
    login_required, \
    logout_user, \
    current_user
from werkzeug.security import generate_password_hash, check_password_hash
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from dotenv import load_dotenv

from models import (
    db, Transaction, Merchant, Product, TransactionItem,
    ReturnRecord, ReturnItem, Customer, CreditSale, CreditPayment,
    Expense, StockReceipt, StockReceiptItem
)
from utils import get_access_token, generate_password, query_stk_status, base_url
import ocr

load_dotenv()

app = Flask(__name__)

database_url = os.getenv("DATABASE_URL", "sqlite:///shamba_ledger.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = os.getenv("FLASK_SECRET_KEY")

db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'


@login_manager.user_loader
def load_user(user_id):
    return Merchant.query.get(int(user_id))


# ================= AUTH =================

@app.route('/')
@login_required
def home():
    return redirect(url_for('dashboard'))


@app.route('/dashboard')
@login_required
def dashboard():
    transactions = Transaction.query.filter_by(
        merchant_id=current_user.id
    ).order_by(Transaction.created_at.desc()).all()

    total_collected = sum(t.amount for t in transactions if t.status == "Success")
    pending_count = sum(1 for t in transactions if t.status == "Pending")
    failed_count = sum(1 for t in transactions if t.status == "Failed")
    success_count = sum(1 for t in transactions if t.status == "Success")
    refunded_count = sum(1 for t in transactions if t.status == "Refunded")

    products = Product.query.filter_by(merchant_id=current_user.id).all()
    low_stock = [p for p in products if p.stock_quantity <= 5]

    credit_total = 0
    for c in Customer.query.filter_by(merchant_id=current_user.id).all():
        sold = db.session.query(db.func.sum(CreditSale.amount)).filter_by(
            customer_id=c.id).scalar() or 0
        paid = db.session.query(db.func.sum(CreditPayment.amount)).filter_by(
            customer_id=c.id).scalar() or 0
        credit_total += (sold - paid)

    expense_total = db.session.query(db.func.sum(Expense.amount)).filter_by(
        merchant_id=current_user.id).scalar() or 0

    recent = transactions[:5]

    return render_template(
        'dashboard.html',
        business_name=current_user.business_name,
        total_collected=total_collected,
        pending_count=pending_count,
        failed_count=failed_count,
        success_count=success_count,
        refunded_count=refunded_count,
        product_count=len(products),
        low_stock=low_stock,
        recent=recent,
        credit_total=credit_total,
        expense_total=expense_total
    )


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        merchant = Merchant.query.filter_by(username=username).first()

        if merchant and check_password_hash(merchant.password_hash, password):
            if not merchant.is_active:
                flash('Account is inactive. Contact support.')
                return render_template('login.html')
            login_user(merchant)
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid username or password')
    return render_template('login.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        business_name = request.form.get('business_name')
        username = request.form.get('username')
        password = request.form.get('password')
        shortcode = request.form.get('shortcode')
        consumer_key = request.form.get('consumer_key')
        consumer_secret = request.form.get('consumer_secret')
        passkey = request.form.get('passkey')
        callback_url = request.form.get('callback_url')

        if Merchant.query.filter_by(username=username).first():
            flash('Username already exists')
            return render_template('register.html')

        merchant = Merchant(
            username=username,
            password_hash=generate_password_hash(password),
            business_name=business_name,
            consumer_key=consumer_key,
            consumer_secret=consumer_secret,
            passkey=passkey,
            shortcode=shortcode,
            callback_url=callback_url or f"{request.host_url.rstrip('/')}/callback"
        )
        db.session.add(merchant)
        db.session.commit()
        flash('Account created! Please log in.')
        return redirect(url_for('login'))

    return render_template('register.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    session.clear()
    return redirect(url_for('login'))


# ================= SETTINGS =================

@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    if request.method == 'POST':
        current_user.business_name = request.form.get('business_name', current_user.business_name)
        current_user.shortcode = request.form.get('shortcode')
        current_user.consumer_key = request.form.get('consumer_key')
        current_user.consumer_secret = request.form.get('consumer_secret')
        current_user.passkey = request.form.get('passkey')
        current_user.callback_url = request.form.get('callback_url')

        new_password = request.form.get('password')
        if new_password:
            current_user.password_hash = generate_password_hash(new_password)

        db.session.commit()
        flash('Settings updated successfully')
        return redirect(url_for('settings'))

    return render_template('settings.html', business_name=current_user.business_name)


# ================= INVENTORY =================

@app.route('/inventory', methods=['GET', 'POST'])
@login_required
def inventory():
    if request.method == 'POST':
        name = request.form.get('name')
        price = float(request.form.get('price'))
        stock = int(request.form.get('stock'))
        discount = float(request.form.get('discount_percent', 0))

        db.session.add(Product(
            merchant_id=current_user.id,
            name=name,
            price=price,
            stock_quantity=stock,
            discount_percent=discount
        ))
        db.session.commit()
        flash('Product added successfully!')
        return redirect(url_for('inventory'))

    products = Product.query.filter_by(merchant_id=current_user.id).all()
    return render_template('inventory.html', products=products,
                           business_name=current_user.business_name)


# ================= CART / POS =================

@app.route('/cart', methods=['GET', 'POST'])
@login_required
def cart():
    if 'cart' not in session:
        session['cart'] = []

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'add':
            product_id = request.form.get('product_id')
            product = Product.query.get(product_id)
            quantity = int(request.form.get('quantity', 1))

            if product and product.stock_quantity >= quantity:
                session['cart'].append({
                    'product_id': product.id,
                    'name': product.name,
                    'price': product.price,
                    'quantity': quantity,
                    'discount_percent': product.discount_percent or 0
                })
                session.modified = True
            else:
                flash('Not enough stock!')

        elif action == 'clear':
            session['cart'] = []
            session.modified = True

        return redirect(url_for('cart'))

    products = Product.query.filter_by(merchant_id=current_user.id).all()
    cart_items = session.get('cart', [])
    customers = Customer.query.filter_by(merchant_id=current_user.id).all()

    original_total = 0
    discount_total = 0
    for item in cart_items:
        line_original = item['price'] * item['quantity']
        line_discount = line_original * (item.get('discount_percent', 0) / 100)
        original_total += line_original
        discount_total += line_discount
    total = original_total - discount_total

    return render_template(
        'cart.html',
        products=products,
        cart_items=cart_items,
        customers=customers,
        original_total=original_total,
        discount_total=discount_total,
        total=total,
        business_name=current_user.business_name
    )


@app.route('/pay', methods=['POST'])
@login_required
def initiate_payment():
    data = request.json
    phone = data.get('phone')

    cart_items = session.get('cart', [])
    if not cart_items:
        return jsonify({'error': 'Cart is empty.'}), 400

    original_total = 0
    discount_total = 0
    for item in cart_items:
        line_original = item['price'] * item['quantity']
        line_discount = line_original * (item.get('discount_percent', 0) / 100)
        original_total += line_original
        discount_total += line_discount

    total_amount = original_total - discount_total
    order_ref = f"SHAMBA-{int(datetime.now().timestamp())}"

    new_tx = Transaction(
        merchant_id=current_user.id,
        order_reference=order_ref,
        phone_number=phone,
        amount=total_amount,
        original_amount=original_total,
        discount_amount=discount_total,
        discount_reason='Product discount',
        status='Pending'
    )
    db.session.add(new_tx)
    db.session.commit()

    for item in cart_items:
        db.session.add(TransactionItem(
            transaction_id=new_tx.id,
            product_id=item['product_id'],
            quantity=item['quantity'],
            price_at_sale=item['price']
        ))
    db.session.commit()

    try:
        if not all([current_user.consumer_key, current_user.consumer_secret,
                    current_user.shortcode, current_user.passkey,
                    current_user.callback_url]):
            return jsonify({'error': 'Merchant Daraja credentials are incomplete.'}), 400

        token = get_access_token(current_user.consumer_key,
                                 current_user.consumer_secret)
        if not token:
            return jsonify({'error': 'Failed to get access token.'}), 500

        password, timestamp = generate_password(
            current_user.shortcode, current_user.passkey)
        headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}

        payload = {
            'BusinessShortCode': current_user.shortcode,
            'Password': password,
            'Timestamp': timestamp,
            'TransactionType': 'CustomerPayBillOnline',
            'Amount': int(total_amount),
            'PartyA': phone,
            'PartyB': current_user.shortcode,
            'PhoneNumber': phone,
            'CallBackURL': current_user.callback_url,
            'AccountReference': order_ref,
            'TransactionDesc': 'Shamba POS Payment'
        }

        response = requests.post(
            f'{base_url()}/mpesa/stkpush/v1/processrequest',
            json=payload, headers=headers)

        if response.status_code != 200:
            return jsonify({'error': f'Safaricom API Error: {response.text}'}), response.status_code

        res_data = response.json()
        if res_data.get('ResponseCode') == '0':
            new_tx.checkout_request_id = res_data.get('CheckoutRequestID')
            db.session.commit()
            session['cart'] = []
            session.modified = True
            return jsonify(res_data)
        else:
            return jsonify({'error': res_data.get('errorMessage', 'Unknown error')}), 400

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ================= CUSTOMERS & CREDIT =================

@app.route('/customers', methods=['GET', 'POST'])
@login_required
def customers():
    if request.method == 'POST':
        db.session.add(Customer(
            merchant_id=current_user.id,
            name=request.form.get('name'),
            phone=request.form.get('phone'),
            notes=request.form.get('notes')
        ))
        db.session.commit()
        flash('Customer added successfully')
        return redirect(url_for('customers'))

    customers = Customer.query.filter_by(merchant_id=current_user.id).order_by(
        Customer.name).all()
    balances = {}
    for c in customers:
        sold = db.session.query(db.func.sum(CreditSale.amount)).filter_by(
            customer_id=c.id).scalar() or 0
        paid = db.session.query(db.func.sum(CreditPayment.amount)).filter_by(
            customer_id=c.id).scalar() or 0
        balances[c.id] = sold - paid

    return render_template('customers.html', customers=customers,
                           balances=balances, business_name=current_user.business_name)


@app.route('/customer/<int:customer_id>', methods=['GET', 'POST'])
@login_required
def customer_detail(customer_id):
    c = Customer.query.filter_by(
        id=customer_id, merchant_id=current_user.id).first_or_404()

    if request.method == 'POST':
        amount = float(request.form.get('amount', 0))
        note = request.form.get('note', '')
        if amount > 0:
            db.session.add(CreditPayment(
                customer_id=c.id,
                merchant_id=current_user.id,
                amount=amount,
                note=note
            ))
            db.session.commit()
            flash(f'Payment of KES {amount} recorded')
        return redirect(url_for('customer_detail', customer_id=customer_id))

    sales = CreditSale.query.filter_by(customer_id=c.id).order_by(
        CreditSale.created_at.desc()).all()
    payments = CreditPayment.query.filter_by(customer_id=c.id).order_by(
        CreditPayment.created_at.desc()).all()

    total_sold = sum(s.amount for s in sales)
    total_paid = sum(p.amount for p in payments)

    return render_template(
        'customer_detail.html',
        customer=c,
        sales=sales,
        payments=payments,
        total_sold=total_sold,
        total_paid=total_paid,
        balance=total_sold - total_paid,
        business_name=current_user.business_name
    )


@app.route('/credit_sale', methods=['POST'])
@login_required
def credit_sale():
    customer_id = int(request.form.get('customer_id'))
    cart_items = session.get('cart', [])
    if not cart_items:
        flash('Cart is empty')
        return redirect(url_for('cart'))

    c = Customer.query.filter_by(id=customer_id,
                                 merchant_id=current_user.id).first()
    if not c:
        flash('Customer not found')
        return redirect(url_for('cart'))

    original_total = 0
    discount_total = 0
    for item in cart_items:
        line_original = item['price'] * item['quantity']
        line_discount = line_original * (item.get('discount_percent', 0) / 100)
        original_total += line_original
        discount_total += line_discount
    total_amount = original_total - discount_total

    order_ref = f"SHAMBA-CREDIT-{int(datetime.now().timestamp())}"
    tx = Transaction(
        merchant_id=current_user.id,
        order_reference=order_ref,
        phone_number=c.phone or '',
        amount=total_amount,
        original_amount=original_total,
        discount_amount=discount_total,
        discount_reason='Credit sale',
        status='Credit'
    )
    db.session.add(tx)
    db.session.commit()

    for item in cart_items:
        db.session.add(TransactionItem(
            transaction_id=tx.id,
            product_id=item['product_id'],
            quantity=item['quantity'],
            price_at_sale=item['price']
        ))
        p = Product.query.get(item['product_id'])
        if p:
            p.stock_quantity -= item['quantity']
    db.session.commit()

    db.session.add(CreditSale(
        customer_id=c.id,
        merchant_id=current_user.id,
        transaction_id=tx.id,
        amount=total_amount,
        balance=total_amount
    ))
    db.session.commit()

    session['cart'] = []
    session.modified = True
    flash(f'Credit sale of KES {total_amount} recorded for {c.name}')
    return redirect(url_for('customers'))


# ================= CHECK STATUS / CALLBACK =================

@app.route('/check_status/<order_ref>', methods=['POST'])
@login_required
def check_status(order_ref):
    tx = Transaction.query.filter_by(
        order_reference=order_ref, merchant_id=current_user.id).first()
    if not tx:
        return jsonify({'error': 'Transaction not found'}), 404
    if not tx.checkout_request_id:
        return jsonify({'error': 'No Checkout ID found for this transaction'}), 400

    response = query_stk_status(
        tx.checkout_request_id,
        current_user.consumer_key,
        current_user.consumer_secret,
        current_user.shortcode,
        current_user.passkey
    )

    if response.get('ResultCode') == '0':
        tx.status = 'Success'
        tx.mpesa_receipt = 'Queried-Success'
        db.session.commit()
        return jsonify({'message': 'Payment successful!', 'status': 'Success'})
    elif response.get('ResultCode') in ['1032', '1037', '1']:
        tx.status = 'Failed'
        db.session.commit()
        return jsonify({'message': 'Payment failed or timed out.', 'status': 'Failed'})
    else:
        return jsonify({'message': 'Still pending...', 'status': 'Pending'})


@app.route('/callback', methods=['POST'])
def mpesa_callback():
    data = request.get_json()
    try:
        stk_callback = data['Body']['stkCallback']
        checkout_id = stk_callback['CheckoutRequestID']
        result_code = stk_callback['ResultCode']

        tx = Transaction.query.filter_by(checkout_request_id=checkout_id).first()
        if tx:
            if result_code == 0:
                items = stk_callback['CallbackMetadata']['Item']
                amount = next(i['Value'] for i in items if i['Name'] == 'Amount')
                receipt = next(i['Value'] for i in items if i['Name'] == 'MpesaReceiptNumber')
                tx.status = 'Success'
                tx.mpesa_receipt = receipt
                tx.amount = amount

                for tx_item in tx.items:
                    product = Product.query.get(tx_item.product_id)
                    if product:
                        product.stock_quantity -= tx_item.quantity
            else:
                tx.status = 'Failed'
            db.session.commit()
    except Exception as e:
        print(f'Error processing callback: {e}')
    return jsonify({'ResultCode': 0, 'ResultDesc': 'Accepted'}), 200


# ================= RETURNS =================

@app.route('/process_return/<order_ref>', methods=['GET', 'POST'])
@login_required
def process_return(order_ref):
    tx = Transaction.query.filter_by(
        order_reference=order_ref, merchant_id=current_user.id).first()

    if not tx:
        flash('Transaction not found')
        return redirect(url_for('view_ledger'))
    if tx.status != 'Success':
        flash('Only successful transactions can be refunded')
        return redirect(url_for('view_ledger'))

    if request.method == 'POST':
        reason = request.form.get('reason', '')
        total_refund = 0
        return_items = []

        for item in tx.items:
            qty = int(request.form.get(f'qty_{item.id}', 0))
            if qty > 0:
                total_refund += qty * item.price_at_sale
                return_items.append((item, qty, item.price_at_sale))

        if total_refund == 0:
            flash('Select at least one item to return')
            return redirect(url_for('process_return', order_ref=order_ref))

        ret = ReturnRecord(
            transaction_id=tx.id,
            merchant_id=current_user.id,
            amount_refunded=total_refund,
            reason=reason
        )
        db.session.add(ret)
        db.session.commit()

        for item, qty, price in return_items:
            db.session.add(ReturnItem(
                return_id=ret.id,
                product_id=item.product_id,
                quantity=qty,
                price_at_sale=price
            ))
            product = Product.query.get(item.product_id)
            if product:
                product.stock_quantity += qty

        tx.status = 'Refunded'
        db.session.commit()
        flash(f'Refund of KES {total_refund} recorded. Stock restored.')
        return redirect(url_for('view_ledger'))

    return render_template('return.html', tx=tx,
                           business_name=current_user.business_name)


# ================= LEDGER / REPORTS =================

@app.route('/ledger')
@login_required
def view_ledger():
    transactions = Transaction.query.filter_by(merchant_id=current_user.id).order_by(
        Transaction.created_at.desc()).all()

    total_collected = sum(t.amount for t in transactions if t.status == 'Success')
    pending_count = sum(1 for t in transactions if t.status == 'Pending')
    failed_count = sum(1 for t in transactions if t.status == 'Failed')

    return render_template(
        'ledger.html',
        transactions=transactions,
        business_name=current_user.business_name,
        total_collected=total_collected,
        pending_count=pending_count,
        failed_count=failed_count
    )


@app.route('/sales_report')
@login_required
def sales_report():
    transactions = Transaction.query.filter_by(
        merchant_id=current_user.id, status='Success').all()

    product_sales = {}
    for tx in transactions:
        for item in tx.items:
            pid = item.product_id
            if pid not in product_sales:
                product_sales[pid] = {
                    'name': item.product.name if item.product else 'Unknown',
                    'quantity': 0,
                    'revenue': 0
                }
            product_sales[pid]['quantity'] += item.quantity
            product_sales[pid]['revenue'] += item.quantity * item.price_at_sale

    products = Product.query.filter_by(merchant_id=current_user.id).all()
    stock_map = {p.id: p.stock_quantity for p in products}

    report = []
    for pid, data in product_sales.items():
        report.append({
            'product_id': pid,
            'name': data['name'],
            'quantity_sold': data['quantity'],
            'revenue': data['revenue'],
            'stock_remaining': stock_map.get(pid, 0)
        })
    report.sort(key=lambda x: x['revenue'], reverse=True)

    return render_template(
        'sales_report.html',
        report=report,
        total_revenue=sum(r['revenue'] for r in report),
        business_name=current_user.business_name
    )


@app.route('/expenses', methods=['GET', 'POST'])
@login_required
def expenses():
    if request.method == 'POST':
        db.session.add(Expense(
            merchant_id=current_user.id,
            category=request.form.get('category'),
            description=request.form.get('description'),
            amount=float(request.form.get('amount', 0))
        ))
        db.session.commit()
        flash('Expense recorded')
        return redirect(url_for('expenses'))

    rows = Expense.query.filter_by(merchant_id=current_user.id).order_by(
        Expense.created_at.desc()).all()
    total = sum(e.amount for e in rows)
    return render_template('expenses.html', expenses=rows,
                           total=total, business_name=current_user.business_name)


@app.route('/reports')
@login_required
def reports():
    txs = Transaction.query.filter_by(merchant_id=current_user.id).all()
    expenses = Expense.query.filter_by(merchant_id=current_user.id).all()

    sales_total = sum(t.amount for t in txs if t.status == 'Success')
    expense_total = sum(e.amount for e in expenses)

    today = date.today()
    today_sales = sum(t.amount for t in txs
                      if t.status == 'Success' and t.created_at.date() == today)
    today_expenses = sum(e.amount for e in expenses
                         if e.created_at.date() == today)

    return render_template(
        'reports.html',
        business_name=current_user.business_name,
        sales_total=sales_total,
        expense_total=expense_total,
        profit=sales_total - expense_total,
        today_sales=today_sales,
        today_expenses=today_expenses,
        today_profit=today_sales - today_expenses
    )


@app.route('/export_ledger')
@login_required
def export_ledger():
    transactions = Transaction.query.filter_by(merchant_id=current_user.id).order_by(
        Transaction.created_at.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Order Reference', 'Phone Number', 'Amount (KES)',
        'Original Amount', 'Discount', 'Status', 'M-Pesa Receipt',
        'Items Sold', 'Date Created'
    ])
    for t in transactions:
        items_sold = ', '.join([f'{i.quantity}x {i.product.name}' for i in t.items])
        writer.writerow([
            t.order_reference, t.phone_number, t.amount, t.original_amount,
            t.discount_amount, t.status,
            t.mpesa_receipt if t.mpesa_receipt else '-',
            items_sold, t.created_at.strftime('%Y-%m-%d %H:%M:%S')
        ])
    output.seek(0)
    return Response(
        output, mimetype='text/csv',
        headers={'Content-Disposition':
                 f'attachment;filename=Shamba_Ledger_{current_user.business_name}.csv'}
    )


# ================= STOCK RECEIVING (XLSX + OCR REVIEW) =================

STOCK_COLUMNS = ['Product Name', 'Quantity', 'Unit Cost']


@app.route('/order_template')
@login_required
def order_template():
    wb = Workbook()
    ws = wb.active
    ws.title = 'Order'

    title_font = Font(bold=True, size=14, color='006600')
    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill('solid', fgColor='006600')
    thin = Side(style='thin', color='999999')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws['A1'] = 'SHAMBA AGRICULTURAL ORDER / DELIVERY DOCUMENT'
    ws['A1'].font = title_font
    ws.merge_cells('A1:C1')
    ws['A1'].alignment = Alignment(horizontal='center')

    ws['A3'] = 'Supplier:'
    ws['B3'] = ''
    ws['A4'] = 'Document Date (YYYY-MM-DD):'
    ws['B4'] = ''
    ws['A5'] = 'Reference:'
    ws['B5'] = ''

    ws['A7'] = STOCK_COLUMNS[0]
    ws['B7'] = STOCK_COLUMNS[1]
    ws['C7'] = STOCK_COLUMNS[2]
    for cell in ['A7', 'B7', 'C7']:
        ws[cell].font = header_font
        ws[cell].fill = header_fill
        ws[cell].border = border

    for r in range(8, 28):
        for c in 'ABC':
            ws[f'{c}{r}'].border = border

    ws.column_dimensions['A'].width = 32
    ws.column_dimensions['B'].width = 14
    ws.column_dimensions['C'].width = 14

    ws.print_area = 'A1:C27'
    ws.page_setup.orientation = 'portrait'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True,
        download_name='Shamba_Order_Template.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


@app.route('/receive_stock', methods=['GET', 'POST'])
@login_required
def receive_stock():
    if request.method == 'POST':
        supplier = request.form.get('supplier', '')
        document_date = request.form.get('document_date') or None
        reference = request.form.get('reference', '')

        names = request.form.getlist('product_name')
        quantities = request.form.getlist('quantity')
        costs = request.form.getlist('unit_cost')

        receipt = StockReceipt(
            merchant_id=current_user.id,
            supplier=supplier,
            document_date=datetime.strptime(document_date, '%Y-%m-%d').date() if document_date else None,
            reference=reference,
            source=request.form.get('source', 'excel'),
            total_items=len([n for n in names if n.strip()])
        )
        db.session.add(receipt)
        db.session.commit()

        for n, q, c in zip(names, quantities, costs):
            if not n.strip():
                continue
            qty = int(q or 0)
            if qty <= 0:
                continue
            db.session.add(StockReceiptItem(
                receipt_id=receipt.id,
                product_name=n.strip(),
                quantity=qty,
                unit_cost=float(c) if c else None
            ))

            product = Product.query.filter_by(
                merchant_id=current_user.id, name=n.strip()).first()
            if product:
                product.stock_quantity += qty
            else:
                db.session.add(Product(
                    merchant_id=current_user.id,
                    name=n.strip(),
                    price=float(c) if c else 0,
                    stock_quantity=qty
                ))
        db.session.commit()
        flash('Stock received and updated')
        return redirect(url_for('inventory'))

    return render_template('receive_stock.html',
                           business_name=current_user.business_name,
                           ocr_ready=ocr.ocr_enabled())


@app.route('/receive_stock/excel', methods=['POST'])
@login_required
def receive_stock_excel():
    file = request.files.get('file')
    if not file:
        flash('No file selected')
        return redirect(url_for('receive_stock'))

    try:
        wb = load_workbook(file, data_only=True)
        ws = wb.active

        supplier = ws['B3'].value or ''
        doc_date = ws['B4'].value
        reference = ws['B5'].value or ''

        rows = []
        for r in range(8, ws.max_row + 1):
            name = ws[f'A{r}'].value
            qty = ws[f'B{r}'].value
            cost = ws[f'C{r}'].value
            if name and qty:
                rows.append({
                    'name': str(name),
                    'quantity': int(qty),
                    'unit_cost': float(cost) if cost else 0
                })

        return render_template(
            'receive_stock.html',
            business_name=current_user.business_name,
            ocr_ready=ocr.ocr_enabled(),
            prefill={
                'supplier': supplier,
                'document_date': str(doc_date)[:10] if doc_date else '',
                'reference': reference,
                'rows': rows,
                'source': 'excel'
            }
        )
    except Exception as e:
        flash(f'Could not read the Excel file: {e}')
        return redirect(url_for('receive_stock'))


@app.route('/receive_stock/ocr', methods=['POST'])
@login_required
def receive_stock_ocr():
    if not ocr.ocr_enabled():
        flash('OCR is not enabled on this deployment')
        return redirect(url_for('receive_stock'))

    file = request.files.get('photo')
    if not file:
        flash('No photo uploaded')
        return redirect(url_for('receive_stock'))

    result = ocr.extract_items_from_image(file.read())
    if not result:
        flash('Could not read the document. Try a clearer photo.')
        return redirect(url_for('receive_stock'))

    return render_template(
        'receive_stock.html',
        business_name=current_user.business_name,
        ocr_ready=True,
        prefill={
            'supplier': result.get('supplier', ''),
            'document_date': result.get('document_date', ''),
            'reference': result.get('reference', ''),
            'rows': result.get('items', []),
            'source': 'ocr'
        }
    )


# ================= BOOTSTRAP =================

def initialize_database():
    with app.app_context():
        db.create_all()


initialize_database()

if __name__ == '__main__':
    app.run(port=5000, debug=True)
