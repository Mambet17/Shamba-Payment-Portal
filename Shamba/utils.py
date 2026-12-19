import os
import base64
import requests
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

SANDBOX_URL = "https://sandbox.safaricom.co.ke"
PRODUCTION_URL = "https://api.safaricom.co.ke"


def base_url():
    if os.getenv("DARAJA_ENV", "sandbox").lower() == "production":
        return PRODUCTION_URL
    return SANDBOX_URL


def get_access_token(consumer_key, consumer_secret):
    url = f"{base_url()}/oauth/v1/generate?grant_type=client_credentials"
    response = requests.get(url, auth=(consumer_key, consumer_secret))
    if response.status_code == 200:
        return response.json().get("access_token")
    print(f"Token error: {response.status_code} {response.text}")
    return None


def generate_password(shortcode, passkey):
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    data_to_encode = shortcode + passkey + timestamp
    encoded = base64.b64encode(data_to_encode.encode()).decode()
    return encoded, timestamp


def query_stk_status(checkout_request_id, consumer_key, consumer_secret,
                     shortcode, passkey):
    token = get_access_token(consumer_key, consumer_secret)
    if not token:
        return {"error": "Failed to get access token"}

    password, timestamp = generate_password(shortcode, passkey)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {
        "BusinessShortCode": shortcode,
        "Password": password,
        "Timestamp": timestamp,
        "CheckoutRequestID": checkout_request_id
    }
    response = requests.post(
        f"{base_url()}/mpesa/stkpushquery/v1/query",
        json=payload,
        headers=headers
    )
    return response.json()
