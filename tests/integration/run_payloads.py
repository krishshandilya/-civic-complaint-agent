import requests
import json
import time

BASE_URL = "http://127.0.0.1:8000"
HEADERS = {"Content-Type": "application/json"}

payload_1 = {
    "complaint_text": "Garbage has not been collected on our street for 5 days",
    "location": "Sector 14, near community hall",
    "citizen_name": "Rohan Mehta",
    "citizen_contact": "9876543210",
    "timestamp": "2026-06-18T10:30:00"
}

payload_2 = {
    "complaint_text": "There is exposed electrical wiring near the park, very dangerous",
    "location": "MG Road",
    "citizen_name": "Priya Singh",
    "citizen_contact": "9123456780",
    "timestamp": "2026-06-18T11:00:00"
}

def create_session(user_id):
    url = f"{BASE_URL}/apps/complaint_agent/users/{user_id}/sessions"
    response = requests.post(url, json={}, headers=HEADERS)
    response.raise_for_status()
    return response.json()["id"]

def run_payload(user_id, session_id, payload):
    url = f"{BASE_URL}/run"
    data = {
        "app_name": "complaint_agent",
        "user_id": user_id,
        "session_id": session_id,
        "new_message": {
            "role": "user",
            "parts": [{"text": json.dumps(payload)}]
        }
    }
    response = requests.post(url, json=data, headers=HEADERS)
    response.raise_for_status()
    return response.json()

def get_session(user_id, session_id):
    url = f"{BASE_URL}/apps/complaint_agent/users/{user_id}/sessions/{session_id}"
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()
    return response.json()

def main():
    # 1. First Payload (should be auto-routed)
    print("=== Sending Payload 1 ===")
    user_1 = "user_rohan"
    session_id_1 = create_session(user_1)
    print(f"Created Session ID 1: {session_id_1}")
    
    events_1 = run_payload(user_1, session_id_1, payload_1)
    print(f"Received {len(events_1)} events:")
    for i, event in enumerate(events_1):
        print(f"  Event {i+1}: Node: {event.get('nodeInfo', {}).get('name')}, Output: {event.get('output')}, Interrupted: {event.get('interrupted')}")
        
    session_details_1 = get_session(user_1, session_id_1)
    print("Final State of Session 1:")
    print(json.dumps(session_details_1.get("state"), indent=2))
    
    # 2. Second Payload (should require dispatcher verification / hit high urgency or Gemini)
    print("\n=== Sending Payload 2 ===")
    user_2 = "user_priya"
    session_id_2 = create_session(user_2)
    print(f"Created Session ID 2: {session_id_2}")
    
    events_2 = run_payload(user_2, session_id_2, payload_2)
    print(f"Received {len(events_2)} events:")
    for i, event in enumerate(events_2):
        print(f"  Event {i+1}: Node: {event.get('nodeInfo', {}).get('name')}, Output: {event.get('output')}, Interrupted: {event.get('interrupted')}")
        
    session_details_2 = get_session(user_2, session_id_2)
    print("Final State of Session 2:")
    print(json.dumps(session_details_2.get("state"), indent=2))

if __name__ == "__main__":
    main()
