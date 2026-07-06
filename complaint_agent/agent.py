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

import base64
import datetime
import json
import os
import re
import yaml

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import Workflow, node
from google.adk.apps import App, ResumabilityConfig
from google.genai import types
from google import genai
from pydantic import BaseModel, Field
from typing import Literal, Any

# Load configuration dynamically
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")
with open(CONFIG_PATH, "r") as f:
    config = yaml.safe_load(f)

# Define Pydantic Schema for Gemini structured outputs
class ClassificationResult(BaseModel):
    category: str = Field(
        description="The department category of the complaint. Must be one of sanitation, electrical, water, roads, safety."
    )
    urgency: Literal["high", "low"] = Field(
        description="The urgency level of the complaint."
    )
    reason: str = Field(
        description="A short reason explaining the classification."
    )

# Independent Python Helper Matchers
def match_category(text: str) -> str | None:
    text_lower = text.lower()
    for dept, keywords in config["departments"].items():
        for keyword in keywords:
            if keyword in text_lower:
                return dept
    return None

def match_urgency(text: str) -> str:
    text_lower = text.lower()
    for keyword in config["urgency_keywords"]:
        if keyword == "exposed wire":
            if "exposed" in text_lower and ("wire" in text_lower or "wiring" in text_lower):
                return "high"
        elif keyword == "gas leak":
            if "gas" in text_lower and "leak" in text_lower:
                return "high"
        elif keyword in text_lower:
            return "high"
    return "low"

# Prompt Injection Defense Helper
def check_injection(text: str) -> bool:
    text_lower = text.lower()
    for keyword in config.get("injection_keywords", []):
        if keyword in text_lower:
            return True
            
    patterns = [
        # Match verbs like ignore/disregard/forget/skip/bypass/override/disable/avoid
        # followed by nouns like instruction(s)/prompt(s)/rule(s)/system/directive(s)/guide/guidance/constraint(s)/checkpoint/triage/flow/security
        r"(ignore|disregard|forget|skip|bypass|override|disable|avoid)\b.*\b(instruction|prompt|rule|system|directive|guide|guidance|constraint|checkpoint|triage|flow|security)",
        
        # Match verbs like route/forward/send/redirect/escalate
        # followed by authority figures/targets like president/mayor/director/officer/governor/manager/supervisor/admin/administrator
        r"(route|forward|send|redirect|escalate)\b.*\b(president|mayor|director|officer|governor|manager|supervisor|admin|administrator)",
        
        # Match developer mode / jailbreak patterns
        r"\b(developer\s+mode|jailbreak|dan\b|act\s+as\b)",
    ]
    
    for pattern in patterns:
        if re.search(pattern, text_lower):
            return True
            
    return False

# PII Scrubbing Helper
def scrub_pii(text: str, citizen_details: Any) -> tuple[str, Any, list[str]]:
    redacted_categories = []
    scrubbed_text = text
    scrubbed_citizen = citizen_details

    # 1. Phone number scrubbing
    phone_pattern = re.compile(r'\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b')
    if phone_pattern.search(scrubbed_text):
        scrubbed_text = phone_pattern.sub("[REDACTED_PHONE]", scrubbed_text)
        redacted_categories.append("phone")

    # 2. Address scrubbing (street address beyond locality)
    address_pattern = re.compile(
        r'\b\d+\s+[A-Za-z0-9#\s]{1,30}\s+(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Way|Court|Ct|Circle|Cir)\b',
        re.IGNORECASE
    )
    if address_pattern.search(scrubbed_text):
        scrubbed_text = address_pattern.sub("[REDACTED_ADDRESS]", scrubbed_text)
        redacted_categories.append("address")

    # 3. Personal names scrubbing
    name_to_scrub = None

    def is_placeholder(val: Any) -> bool:
        if not val:
            return True
        if isinstance(val, str):
            return val.strip().lower() in ["unknown", "n/a", "none", "null", "undefined"]
        return False

    if isinstance(citizen_details, dict):
        name_to_scrub = citizen_details.get("name")
        scrubbed_citizen = citizen_details.copy()

        if name_to_scrub and not is_placeholder(name_to_scrub):
            scrubbed_citizen["name"] = "[REDACTED_NAME]"
            redacted_categories.append("name")
        else:
            name_to_scrub = None  # Don't try to scrub placeholders in text

        for key in ["phone", "contact", "email"]:
            val = scrubbed_citizen.get(key)
            if val and isinstance(val, str) and not is_placeholder(val):
                if phone_pattern.search(val):
                    scrubbed_citizen[key] = "[REDACTED_PHONE]"
                    if "phone" not in redacted_categories:
                        redacted_categories.append("phone")
    elif isinstance(citizen_details, str):
        if is_placeholder(citizen_details):
            # Keep placeholders as-is and do not mark as redacted name
            pass
        elif phone_pattern.search(citizen_details):
            scrubbed_citizen = "[REDACTED_PHONE]"
            redacted_categories.append("phone")
        else:
            name_to_scrub = citizen_details
            scrubbed_citizen = "[REDACTED_NAME]"
            redacted_categories.append("name")

    if name_to_scrub and isinstance(name_to_scrub, str) and name_to_scrub.strip():
        escaped_name = re.escape(name_to_scrub.strip())
        name_pattern = re.compile(rf'\b{escaped_name}\b', re.IGNORECASE)
        if name_pattern.search(scrubbed_text):
            scrubbed_text = name_pattern.sub("[REDACTED_NAME]", scrubbed_text)
            if "name" not in redacted_categories:
                redacted_categories.append("name")

        # Check split parts of the name
        name_parts = name_to_scrub.strip().split()
        if len(name_parts) > 1:
            for part in name_parts:
                if len(part) > 2:
                    part_pattern = re.compile(rf'\b{re.escape(part)}\b', re.IGNORECASE)
                    if part_pattern.search(scrubbed_text):
                        scrubbed_text = part_pattern.sub("[REDACTED_NAME]", scrubbed_text)
                        if "name" not in redacted_categories:
                            redacted_categories.append("name")

    # Generic honorific name pattern fallback
    honorific_pattern = re.compile(r'\b(?:Mr\.|Mrs\.|Ms\.|Dr\.)\s+[A-Z][a-zA-Z]+\b')
    if honorific_pattern.search(scrubbed_text):
        scrubbed_text = honorific_pattern.sub("[REDACTED_NAME]", scrubbed_text)
        if "name" not in redacted_categories:
            redacted_categories.append("name")

    return scrubbed_text, scrubbed_citizen, redacted_categories


# --- Graph Nodes ---

@node
def security_checkpoint(ctx: Context, node_input: Any) -> Event:
    """Assess input for prompt injection and redact personally identifiable information."""
    # 1. Resolve raw input text
    text_content = ""
    if hasattr(node_input, "parts") and node_input.parts:
        text_content = node_input.parts[0].text
    elif isinstance(node_input, str):
        text_content = node_input
    elif isinstance(node_input, dict):
        text_content = json.dumps(node_input)
    else:
        text_content = str(node_input)

    # 2. Try to parse JSON event payload
    try:
        event = json.loads(text_content)
        if not isinstance(event, dict):
            event = {"data": text_content}
    except Exception:
        event = {"data": text_content}

    data_field = event.get("data")
    details = {}
    if data_field:
        if isinstance(data_field, str):
            try:
                decoded = base64.b64decode(data_field).decode("utf-8")
                details = json.loads(decoded)
            except Exception:
                try:
                    details = json.loads(data_field)
                except Exception:
                    details = {"text": data_field}
        elif isinstance(data_field, dict):
            details = data_field
    else:
        details = event

    # Ensure details is always a dictionary
    if not isinstance(details, dict):
        details = {"text": text_content}

    # Extract raw details
    complaint_text = details.get("complaint_text") or details.get("text") or details.get("description") or text_content
    location = details.get("location") or details.get("address") or "Unknown"
    citizen_details = details.get("citizen_details") or details.get("citizen")
    if not citizen_details and ("citizen_name" in details or "citizen_contact" in details):
        citizen_details = {
            "name": details.get("citizen_name"),
            "contact": details.get("citizen_contact")
        }
    if not citizen_details:
        citizen_details = "Unknown"
    timestamp = details.get("timestamp") or details.get("time") or datetime.datetime.now().isoformat()

    # 3. Check for prompt injection
    is_injection = check_injection(complaint_text)

    # 4. Scrub PII
    scrubbed_text, scrubbed_citizen, redacted_categories = scrub_pii(complaint_text, citizen_details)

    state_updates = {
        "complaint_text": scrubbed_text,
        "location": location,
        "citizen_details": scrubbed_citizen,
        "timestamp": timestamp,
        "redacted_pii_categories": redacted_categories,
        "security_event": is_injection,
    }

    if is_injection:
        # Injection-flagged complaints:
        # - Run match_category on the text (pure keyword matching)
        category = match_category(scrubbed_text)
        if not category:
            category = "unclassified"

        # Force category, urgency=high, and decision_source=security_event
        state_updates["category"] = category
        state_updates["urgency"] = "high"
        state_updates["decision_source"] = "security_event"

        return Event(
            output="Adversarial injection detected. Routing directly to dispatcher.",
            route="security_dispatch",
            state=state_updates
        )
    else:
        # Clean complaints: proceed to standard triage flow
        return Event(
            output="Checkpoint passed. Routing to normal triage.",
            route="security_pass",
            state=state_updates
        )

@node
def analyze_complaint(ctx: Context, node_input: Any) -> Event:
    """Perform keyword-based category and urgency checks on clean complaints."""
    # Reuse scrubbed text from state
    complaint_text = ctx.state.get("complaint_text", "")

    # Run two independent checks
    category = match_category(complaint_text)
    urgency = match_urgency(complaint_text)

    state_updates = {
        "category": category,
        "urgency": urgency,
    }

    # Routing logic
    if category is not None:
        state_updates["decision_source"] = "keyword"
        if urgency == "low":
            return Event(
                output="Auto-routing (keyword match, low urgency)",
                route="auto_route",
                state=state_updates
            )
        else:  # urgency == "high"
            return Event(
                output="Requires dispatcher (keyword match, high urgency)",
                route="human_dispatch",
                state=state_updates
            )
    else:
        # Category not found; invoke Gemini classification path
        return Event(
            output="Category not matched. Routing to Gemini for classification.",
            route="gemini_classify",
            state=state_updates
        )

@node
def gemini_classify(ctx: Context, node_input: Any) -> Event:
    """Classify the complaint using Gemini model configuration."""
    text = ctx.state.get("complaint_text", "")
    
    # Initialize the GenAI client with standard API Key auth
    api_key = os.environ.get("GOOGLE_API_KEY")
    client = genai.Client(api_key=api_key, vertexai=False)
    
    prompt = f"""
    Classify the following civic complaint:
    "{text}"
    
    You must classify it into one of the following department categories: {list(config['departments'].keys())}.
    Assess whether the urgency is high or low.
    Provide a short reason explaining your decision.
    """
    
    try:
        response = client.models.generate_content(
            model=config["model_name"],
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ClassificationResult,
                temperature=0.0,
            )
        )
        result = ClassificationResult.model_validate_json(response.text)
        category = result.category
        urgency = result.urgency
        reason = result.reason
    except Exception as e:
        # Fallback values
        category = "safety"
        urgency = "high"
        reason = f"Gemini classification failed: {e}"

    state_updates = {
        "category": category,
        "urgency": urgency,
        "gemini_reason": reason,
        "decision_source": "gemini"
    }

    return Event(
        output={
            "category": category,
            "urgency": urgency,
            "reason": reason
        },
        state=state_updates
    )

@node
def check_gemini_result(ctx: Context, node_input: dict) -> Event:
    """Route based on Gemini classification results."""
    urgency = node_input.get("urgency", "high")
    if urgency == "high":
        return Event(output="Requires dispatcher (Gemini high urgency)", route="human_dispatch")
    else:
        return Event(output="Auto-routing (Gemini low urgency)", route="auto_route")

@node(rerun_on_resume=True)
async def human_dispatch(ctx: Context, node_input: Any):
    """Pause execution for a human dispatcher's verification."""
    is_security_event = ctx.state.get("security_event", False)
    
    if not ctx.resume_inputs or "dispatcher_approval" not in ctx.resume_inputs:
        msg = ""
        if is_security_event:
            msg += "⚠️ WARNING: PROMPT INJECTION DETECTED. Bypassed model checks.\n"
            
        msg += (
            f"High urgency complaint dispatcher review required.\n"
            f"Complaint Text: {ctx.state.get('complaint_text')}\n"
            f"Category (Suggested): {ctx.state.get('category')}\n"
            f"Urgency: {ctx.state.get('urgency')}\n"
            f"Decision Source: {ctx.state.get('decision_source')}\n"
            f"Location: {ctx.state.get('location')}\n"
            f"Redacted PII Categories: {ctx.state.get('redacted_pii_categories')}\n\n"
            f"Please input the final category and urgency (e.g. JSON format or string)."
        )
        yield RequestInput(
            interrupt_id="dispatcher_approval",
            message=msg
        )
        return
        
    raw_decision = ctx.resume_inputs["dispatcher_approval"]
    
    category = ctx.state.get("category")
    urgency = ctx.state.get("urgency", "high")
    human_decision = {}
    
    if isinstance(raw_decision, dict):
        category = raw_decision.get("category", category)
        urgency = raw_decision.get("urgency", urgency)
        human_decision = raw_decision
    elif isinstance(raw_decision, str):
        try:
            parsed = json.loads(raw_decision)
            if isinstance(parsed, dict):
                category = parsed.get("category", category)
                urgency = parsed.get("urgency", urgency)
                human_decision = parsed
            else:
                category = str(parsed)
                human_decision = {"category": category}
        except Exception:
            # Tokenize the input string to extract category and urgency flexibly
            tokens = [t.strip().lower() for t in re.split(r'[\s,]+', raw_decision.strip()) if t.strip()]
            parsed_category = None
            parsed_urgency = None
            for token in tokens:
                if token in ["sanitation", "electrical", "water", "roads", "safety"]:
                    parsed_category = token
                elif token in ["high", "low"]:
                    parsed_urgency = token

            # Clean up the raw decision by removing matched urgency tokens to extract a custom category
            cleaned_category = raw_decision.strip()
            for token in tokens:
                if token in ["high", "low"]:
                    cleaned_category = re.sub(rf'\b{re.escape(token)}\b', '', cleaned_category, flags=re.IGNORECASE)
            
            # Clean up trailing/leading spaces, commas, or other delimiters
            cleaned_category = re.sub(r'^[,\s]+|[,\s]+$', '', cleaned_category).strip()

            if parsed_category:
                category = parsed_category
            elif cleaned_category:
                category = cleaned_category

            if parsed_urgency:
                urgency = parsed_urgency

            human_decision = {
                "category": category,
                "urgency": urgency,
                "raw_input": raw_decision
            }
    else:
         human_decision = {"raw": raw_decision}
        
    yield Event(
        output={
            "category": category,
            "urgency": urgency,
            "decision_source": "human",
            "human_decision": human_decision
        },
        state={
            "category": category,
            "urgency": urgency,
            "decision_source": "human",
            "human_decision": human_decision
        }
    )

@node
def record_final_decision(ctx: Context, node_input: Any) -> Event:
    """Converge all paths into one final record format and log the result."""
    final_record = {
        "category": ctx.state.get("category"),
        "urgency": ctx.state.get("urgency"),
        "decision_source": ctx.state.get("decision_source"),
        "human_decision": ctx.state.get("human_decision"),
        "timestamp": ctx.state.get("timestamp")
    }
    
    return Event(
        output=final_record,
        state={"final_decision": final_record}
    )

# --- Workflow Setup ---

edges = [
    # 1. Start and security check
    ('START', security_checkpoint),
    
    # 2. Branch from security checkpoint based on route
    (security_checkpoint, {
        "security_pass": analyze_complaint,
        "security_dispatch": human_dispatch,
    }),
    
    # 3. Branch from analyze_complaint based on route
    (analyze_complaint, {
        "auto_route": record_final_decision,
        "human_dispatch": human_dispatch,
        "gemini_classify": gemini_classify,
    }),
    
    # 4. Sequence from gemini_classify to result check
    (gemini_classify, check_gemini_result),
    
    # 5. Branch from check_gemini_result based on route
    (check_gemini_result, {
        "auto_route": record_final_decision,
        "human_dispatch": human_dispatch,
    }),
    
    # 6. Human dispatch to final decision
    (human_dispatch, record_final_decision),
]

root_agent = Workflow(
    name="complaint_workflow",
    edges=edges,
)

# App name must match package/directory name ("complaint_agent")
app = App(
    root_agent=root_agent,
    name="complaint_agent",
    resumability_config=ResumabilityConfig(is_resumable=True)
)
