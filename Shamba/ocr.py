import os
import json
import base64
import requests


def ocr_enabled():
    return bool(os.getenv("OCR_API_KEY"))


def extract_items_from_image(image_bytes):
    """
    Sends the image to an OpenAI-compatible vision endpoint and expects a JSON
    list shaped as:
      {"supplier": "...", "document_date": "YYYY-MM-DD", "reference": "...",
       "items": [{"name": "DAP Fertilizer", "quantity": 10}, ...]}
    Returns None if OCR is disabled or fails.
    """
    api_key = os.getenv("OCR_API_KEY")
    if not api_key:
        return None

    model = os.getenv("OCR_MODEL", "gpt-4o-mini")
    endpoint = os.getenv("OCR_ENDPOINT", "https://api.openai.com/v1/chat/completions")

    b64 = base64.b64encode(image_bytes).decode()

    prompt = (
        "Extract the supplier, document date (YYYY-MM-DD), reference, and list of "
        "items with quantities from this delivery note or invoice. Reply ONLY "
        "with valid JSON in the shape "
        "{\"supplier\":\"\",\"document_date\":\"\",\"reference\":\"\","
        "\"items\":[{\"name\":\"\",\"quantity\":0}]}"
    )

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                ]
            }
        ]
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    try:
        r = requests.post(endpoint, json=payload, headers=headers, timeout=60)
        text = r.json()["choices"][0]["message"]["content"]
        text = text.strip().strip("`")
        if text.startswith("json"):
            text = text[4:].strip()
        return json.loads(text)
    except Exception as e:
        print(f"OCR error: {e}")
        return None
