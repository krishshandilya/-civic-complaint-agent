# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import os
import base64
import json
import logging
import httpx
from fastapi import FastAPI, Request, HTTPException
from google.adk.cli.fast_api import get_fast_api_app

from complaint_agent.app_utils.telemetry import setup_telemetry
from complaint_agent.app_utils.typing import Feedback

# Configure standard Python logging for console logs
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

setup_telemetry()

allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",") if os.getenv("ALLOW_ORIGINS") else None
)

# Artifact bucket for ADK (created by Terraform, passed via env var)
logs_bucket_name = os.environ.get("LOGS_BUCKET_NAME")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
session_service_uri = None
artifact_service_uri = f"gs://{logs_bucket_name}" if logs_bucket_name else None

# Initialize FastAPI app with otel_to_cloud=False
app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=artifact_service_uri,
    allow_origins=allow_origins,
    session_service_uri=session_service_uri,
    otel_to_cloud=False,  # Set telemetry to local
    auto_create_session=True, # Enable auto session creation
)
app.title = "civic-complaint-agent"
app.description = "API for interacting with the Agent civic-complaint-agent"


@app.post("/feedback")
def collect_feedback(feedback: Feedback) -> dict[str, str]:
    """Collect and log feedback using standard Python logging."""
    logger.info(f"Feedback received: {feedback.model_dump()}")
    return {"status": "success"}


@app.post("/")
@app.post("/apps/complaint_agent/trigger/pubsub")
async def pubsub_trigger(request: Request):
    """Accepts Pub/Sub push trigger messages and runs them through the workflow."""
    try:
        body = await request.json()
    except Exception as e:
        logger.error(f"Failed to parse request JSON: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON body: {e}")

    message = body.get("message")
    if not message:
        logger.error("Missing 'message' field in Pub/Sub payload")
        raise HTTPException(status_code=400, detail="Missing 'message' field in Pub/Sub payload")

    subscription_path = body.get("subscription")
    if not subscription_path:
        logger.error("Missing 'subscription' field in Pub/Sub payload")
        raise HTTPException(status_code=400, detail="Missing 'subscription' field in Pub/Sub payload")

    # Normalize fully-qualified subscription path to short name
    # e.g., "projects/my-project/subscriptions/my-subscription" -> "my-subscription"
    subscription_short = subscription_path.split("/")[-1]

    data_field = message.get("data")
    if not data_field:
        logger.error("Missing 'data' field in Pub/Sub message")
        raise HTTPException(status_code=400, detail="Missing 'data' field in Pub/Sub message")

    # Decode base64 data payload
    try:
        # Pub/Sub sends base64 encoded data, decode it
        decoded_bytes = base64.b64decode(data_field)
        decoded_data = decoded_bytes.decode("utf-8")
    except Exception as e:
        logger.warning(f"Failed to base64-decode data field: {e}. Using raw data string.")
        decoded_data = data_field

    # Scrub PII from the decoded JSON payload at the entry boundary
    try:
        from complaint_agent.agent import scrub_pii
        details = json.loads(decoded_data)
        if isinstance(details, dict):
            complaint_text = details.get("complaint_text") or details.get("text") or details.get("description", "")
            citizen_details = details.get("citizen_details") or details.get("citizen")
            if not citizen_details and ("citizen_name" in details or "citizen_contact" in details):
                citizen_details = {
                    "name": details.get("citizen_name"),
                    "contact": details.get("citizen_contact")
                }
            if citizen_details:
                scrubbed_text, scrubbed_citizen, _ = scrub_pii(complaint_text, citizen_details)
                details["complaint_text"] = scrubbed_text
                if "citizen_name" in details:
                    details["citizen_name"] = scrubbed_citizen.get("name") if isinstance(scrubbed_citizen, dict) else scrubbed_citizen
                if "citizen_contact" in details:
                    details["citizen_contact"] = scrubbed_citizen.get("contact") if isinstance(scrubbed_citizen, dict) else scrubbed_citizen
                decoded_data = json.dumps(details)
    except Exception as e:
        logger.warning(f"Failed to scrub PII from decoded_data at boundary: {e}")

    session_id = message.get("messageId", "default-session")
    logger.info(f"Received Pub/Sub message from subscription: {subscription_short} (messageId: {session_id})")

    # Trigger agent execution by calling the /run endpoint internally
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        run_payload = {
            "app_name": "complaint_agent",
            "user_id": subscription_short,
            "session_id": session_id,
            "new_message": {
                "role": "user",
                "parts": [{"text": decoded_data}]
            }
        }
        
        try:
            response = await client.post("/run", json=run_payload)
            if response.status_code != 200:
                logger.error(f"Internal run failed with status {response.status_code}: {response.text}")
                raise HTTPException(status_code=response.status_code, detail=response.text)
                
            return response.json()
        except Exception as e:
            logger.error(f"Exception during internal /run execution: {e}")
            raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    # Serve on port 8080
    uvicorn.run(app, host="0.0.0.0", port=8080)
