from app import app
from models import db, Merchant
from werkzeug.security import generate_password_hash

with app.app_context():
    # This will create the tables if they don't exist
    db.create_all()

    # Check if admin exists so we don't get the UNIQUE constraint error
    if not Merchant.query.filter_by(username='admin').first():
        new_merchant = Merchant(
            username='admin',
            password_hash=generate_password_hash('shamba123'),
            business_name='Shamba Agrovet'
        )
        db.session.add(new_merchant)
        db.session.commit()
        print("✅ Database rebuilt and Admin user created!")
    else:
        print("ℹ️ Admin user already exists.")