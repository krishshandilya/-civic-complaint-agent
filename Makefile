.PHONY: install playground run generate-traces grade

install:
	uv run agents-cli install

playground:
	uv run adk web .

run:
	uv run python -m complaint_agent.fast_api_app

generate-traces:
	uv run python tests/eval/generate_traces.py

grade:
	uv run python tests/eval/run_grade.py
