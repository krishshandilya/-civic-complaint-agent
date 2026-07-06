import os

# Load environment variables from complaint_agent/.env for testing
env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "complaint_agent", ".env")
if os.path.exists(env_path):
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                # Remove quotes if present
                val = val.strip().strip("'\"")
                os.environ[key.strip()] = val
