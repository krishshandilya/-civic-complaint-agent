import requests
import json
import base64

BASE_URL = "http://127.0.0.1:8080"
HEADERS = {"Content-Type": "application/json"}

# 1. Prepare Rohan Mehta's low-urgency complaint payload
complaint_1 = {
    "complaint_text": "Garbage has not been collected on our street for 5 days",
    "location": "Sector 14, near community hall",
    "citizen_name": "Rohan Mehta",
    "citizen_contact": "9876543210",
    "timestamp": "2026-06-18T10:30:00"
}

# Encode data as base64 (Pub/Sub sends data base64-encoded)
encoded_data_1 = base64.b64encode(json.dumps(complaint_1).encode("utf-8")).decode("utf-8")

pubsub_payload_1 = {
    "message": {
        "data": encoded_data_1,
        "messageId": "msg-rohan-12345"
    },
    "subscription": "projects/my-project/subscriptions/civic-sanitation-sub"
}

def main():
    print("=== Sending Pub/Sub Payload ===")
    response = requests.post(BASE_URL, json=pubsub_payload_1, headers=HEADERS)
    print(f"Status Code: {response.status_code}")
    print("Response JSON:")
    print(json.dumps(response.json(), indent=2))

if __name__ == "__main__":
    main()
