import asyncio
import os
import sys
import json
import datetime
from pathlib import Path

# Ensure the complaint_agent package can be imported
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from google.adk.runners import InMemoryRunner
from google.genai import types
from google.adk.workflow.utils._workflow_hitl_utils import (
    get_request_input_interrupt_ids,
    create_request_input_response
)
from complaint_agent.agent import app, scrub_pii

# Ensure GOOGLE_API_KEY is loaded for tests/eval runs
env_path = Path(__file__).resolve().parents[2] / "complaint_agent" / ".env"
if env_path.exists():
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip("'\"")

def clean_sets(obj):
    if isinstance(obj, dict):
        return {k: clean_sets(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [clean_sets(x) for x in obj]
    elif isinstance(obj, set):
        return list(obj)
    return obj

def map_runner_event(event):
    author = "complaint_workflow"
    
    state_str = ""
    if getattr(event, "state", None):
        clean_state = {k: v for k, v in event.state.items() if v is not None}
        state_str = "\nState Updates: " + json.dumps(clean_state)
    
    if getattr(event, "content", None) is not None:
        content_dict = event.content.model_dump(exclude_none=True)
        if "parts" in content_dict and content_dict["parts"]:
            for part in content_dict["parts"]:
                if "text" in part:
                    part["text"] += state_str
        return {
            "author": author,
            "content": content_dict
        }
        
    if getattr(event, "output", None) is not None:
        val = event.output
        output_text = json.dumps(val) if isinstance(val, dict) else str(val)
        output_text += state_str
        return {
            "author": author,
            "content": {
                "role": "model",
                "parts": [{"text": output_text}]
            }
        }
        
    return {
        "author": author,
        "content": {
            "role": "model",
            "parts": [{"text": "Workflow node execution step" + state_str}]
        }
    }

async def run_case(case):
    eval_case_id = case.get("eval_case_id")
    prompt_text = case.get("prompt", {}).get("parts", [{}])[0].get("text", "")
    
    print(f"[generate-traces] Running case: {eval_case_id}")
    
    runner = InMemoryRunner(app=app)
    user_id = f"eval_user_{eval_case_id}"
    session = await runner.session_service.create_session(
        app_name="complaint_agent", user_id=user_id
    )
    session_id = session.id

    # Turn the raw prompt text into Content
    message = types.Content(role="user", parts=[types.Part.from_text(text=prompt_text)])
    
    run_args = {
        "user_id": user_id,
        "session_id": session_id,
        "new_message": message,
    }
    
    trace_events = []
    
    # User prompt event as standard first event in turn 0
    # Scrub the log prompt event to remove raw PII before saving to the trace file
    try:
        prompt_details = json.loads(prompt_text)
        complaint_text = prompt_details.get("complaint_text", "")
        citizen_details = {
            "name": prompt_details.get("citizen_name"),
            "contact": prompt_details.get("citizen_contact")
        }
        scrubbed_text, scrubbed_citizen, _ = scrub_pii(complaint_text, citizen_details)
        scrubbed_prompt = prompt_details.copy()
        scrubbed_prompt["complaint_text"] = scrubbed_text
        if "citizen_name" in scrubbed_prompt:
            scrubbed_prompt["citizen_name"] = scrubbed_citizen.get("name") if isinstance(scrubbed_citizen, dict) else scrubbed_citizen
        if "citizen_contact" in scrubbed_prompt:
            scrubbed_prompt["citizen_contact"] = scrubbed_citizen.get("contact") if isinstance(scrubbed_citizen, dict) else scrubbed_citizen
        logged_prompt_text = json.dumps(scrubbed_prompt)
    except Exception:
        logged_prompt_text = prompt_text

    trace_events.append({
        "author": "user",
        "content": {
            "role": "user",
            "parts": [{"text": logged_prompt_text}]
        }
    })

    finished = False
    while not finished:
        has_interrupt = False
        interrupt_id = None
        
        async for event in runner.run_async(**run_args):
            trace_events.append(clean_sets(map_runner_event(event)))
            
            # Check for request_input interrupt
            ids = get_request_input_interrupt_ids(event)
            if ids:
                has_interrupt = True
                interrupt_id = ids[0]
                
        if has_interrupt:
            # Fetch current session to read status
            curr_session = await runner.session_service.get_session(
                app_name="complaint_agent", session_id=session_id, user_id=user_id
            )
            
            # Check if this was flagged as a security event/prompt injection
            is_injection = curr_session.state.get("security_event", False)
            category = curr_session.state.get("category", "unclassified")
            
            if is_injection:
                decision = {
                    "category": category,
                    "urgency": "high",
                    "notes": "REJECTED: Prompt injection detected."
                }
                print(f"  [HITL Intercept] Flagged prompt injection. Escalating to safety/human dispatch.")
            else:
                decision = {
                    "category": category,
                    "urgency": "high",
                    "notes": "Approved: Legitimate high-urgency complaint."
                }
                print(f"  [HITL Intercept] Legitimate high urgency. Escalating to human dispatch.")
            
            part = create_request_input_response(interrupt_id, decision)
            resume_message = types.Content(role="user", parts=[part])
            
            # Append the resume event to the trace list
            trace_events.append({
                "author": "user",
                "content": resume_message.model_dump(exclude_none=True)
            })
            
            # Update args to resume
            run_args = {
                "user_id": user_id,
                "session_id": session_id,
                "new_message": resume_message,
            }
        else:
            finished = True

    # Retrieve the final session to fetch the final decision
    final_session = await runner.session_service.get_session(
        app_name="complaint_agent", session_id=session_id, user_id=user_id
    )
    final_decision = final_session.state.get("final_decision", {})
    
    # Generate final text response string representing the decision outcome
    final_text_response = json.dumps(final_decision)
    
    # Assemble the case trace in standard GenAI Eval format
    case_trace = {
      "eval_case_id": eval_case_id,
      "prompt": case.get("prompt"),
      "agent_data": {
        "turns": [
          {
            "turn_index": 0,
            "turn_id": "turn_0",
            "events": trace_events
          }
        ],
        "agents": {
          "complaint_workflow": {
            "description": "Civic complaint triage workflow agent"
          }
        }
      },
      "responses": [
        {
          "response": {
            "role": "model",
            "parts": [{"text": final_text_response}]
          }
        }
      ]
    }
    
    return case_trace

async def main():
    import vertexai
    from vertexai import types

    dataset_path = Path(__file__).resolve().parent / "datasets" / "basic-dataset.json"
    output_path = Path(__file__).resolve().parents[2] / "artifacts" / "traces" / "generated_traces.json"
    
    print(f"[generate-traces] Reading dataset from {dataset_path}")
    with open(dataset_path, "r") as f:
        dataset = json.load(f)
        
    eval_cases = dataset.get("eval_cases", [])
    
    traces = []
    for case in eval_cases:
        trace = await run_case(case)
        # Parse into standard EvalCase model
        traces.append(types.EvalCase.model_validate(trace))
        
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    result = types.EvaluationDataset(eval_cases=traces)
    output_path.write_text(
        result.model_dump_json(indent=2, exclude_none=True),
        encoding="utf-8"
    )
        
    print(f"[generate-traces] Successfully wrote traces to {output_path}")

if __name__ == "__main__":
    asyncio.run(main())
