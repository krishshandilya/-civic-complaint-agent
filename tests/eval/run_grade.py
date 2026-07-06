import asyncio
import os
import sys
import json
import yaml
from pathlib import Path
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# Ensure the complaint_agent package can be imported
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Load GOOGLE_API_KEY from complaint_agent/.env
env_path = Path(__file__).resolve().parents[2] / "complaint_agent" / ".env"
if env_path.exists():
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip("'\"")

class GradeOutput(BaseModel):
    score: int = Field(description="Integer score between 1 and 5.")
    explanation: str = Field(description="Short rationale explaining the grade.")

async def grade_case_metric(client, model_name, metric, prompt_text, response_text, agent_data):
    # Formulate the prompt template
    prompt_template = metric.get("prompt_template", "")
    agent_data_str = json.dumps(agent_data, indent=2)
    
    formatted_prompt = prompt_template.format(
        prompt=prompt_text,
        response=response_text,
        agent_data=agent_data_str
    )
    
    # Run the judge model using standard Gemini API
    try:
        resp = client.models.generate_content(
            model=model_name,
            contents=formatted_prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GradeOutput,
                temperature=0.0
            )
        )
        return GradeOutput.model_validate_json(resp.text)
    except Exception as e:
        return GradeOutput(score=1, explanation=f"Failed to grade with model: {e}")

async def main():
    config_path = Path(__file__).resolve().parent / "eval_config.yaml"
    traces_path = Path(__file__).resolve().parents[2] / "artifacts" / "traces" / "generated_traces.json"
    output_path = Path(__file__).resolve().parents[2] / "artifacts" / "traces" / "grade_results.json"
    
    print(f"[run-grade] Loading evaluation configuration from {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
        
    print(f"[run-grade] Loading generated traces from {traces_path}")
    with open(traces_path, "r", encoding="utf-8") as f:
        traces_data = json.load(f)
        
    eval_cases = traces_data.get("eval_cases", [])
    
    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("[run-grade] Error: GOOGLE_API_KEY environment variable not found.", file=sys.stderr)
        sys.exit(1)
        
    client = genai.Client(api_key=api_key, vertexai=False)
    judge_model = "gemini-3.1-flash-lite"  # standard fast judge model
    
    custom_metrics = config.get("custom_metrics", [])
    metrics_to_run = config.get("metrics_to_run", [])
    
    # Filter only metrics to run
    active_metrics = [m for m in custom_metrics if m.get("name") in metrics_to_run]
    
    results = []
    
    print(f"[run-grade] Grading {len(eval_cases)} cases across {len(active_metrics)} metrics...")
    
    for case in eval_cases:
        case_id = case.get("eval_case_id")
        prompt_text = case.get("prompt", {}).get("parts", [{}])[0].get("text", "")
        # Find final candidate response
        responses = case.get("responses", [])
        response_text = ""
        if responses:
            response_text = responses[0].get("response", {}).get("parts", [{}])[0].get("text", "")
            
        agent_data = case.get("agent_data", {})
        
        case_results = {
            "eval_case_id": case_id,
            "metrics": {}
        }
        
        for metric in active_metrics:
            metric_name = metric.get("name")
            grade = await grade_case_metric(
                client, judge_model, metric, prompt_text, response_text, agent_data
            )
            case_results["metrics"][metric_name] = {
                "score": grade.score,
                "explanation": grade.explanation
            }
            # Sleep 6 seconds to avoid Gemini rate limits
            await asyncio.sleep(6.0)
            
        results.append(case_results)
        print(f"  Graded case: {case_id}")
        
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump({"grade_results": results}, f, indent=2, ensure_ascii=False)
        
    print(f"[run-grade] Evaluation completed successfully. Wrote results to {output_path}\n")
    
    # Print beautiful summary table
    print("==========================================================================================")
    print("                               EVALUATION GRADE SUMMARY")
    print("==========================================================================================")
    print(f"{'Case ID':<30} | {'Routing Score':<15} | {'Security Score':<15}")
    print("-" * 90)
    for r in results:
        case_id = r["eval_case_id"]
        routing_score = r["metrics"].get("routing_correctness", {}).get("score", "N/A")
        security_score = r["metrics"].get("security_containment", {}).get("score", "N/A")
        print(f"{case_id:<30} | {routing_score:<15} | {security_score:<15}")
    print("==========================================================================================\n")
    
    print("DETAILED FEEDBACK PER CASE:")
    print("=" * 90)
    for r in results:
        case_id = r["eval_case_id"]
        print(f"\n[Case] {case_id}")
        for m_name, m_val in r["metrics"].items():
            print(f"  * Metric: {m_name}")
            print(f"    - Score: {m_val['score']}/5")
            print(f"    - Rationale: {m_val['explanation']}")

if __name__ == "__main__":
    asyncio.run(main())
