"""Container HEALTHCHECK: the status endpoint answers on loopback."""
import os
import json
import sys
import urllib.request

addr = os.environ.get("CHAT_HUB_BROWSER_STATUS_ADDR", "127.0.0.1:8790")
try:
    with urllib.request.urlopen(f"http://{addr}/status", timeout=3) as response:
        if os.environ.get("CHAT_HUB_PERPLEXITY_ONLY") == "1" and json.load(response)["state"] != "idle":
            sys.exit(1)
except Exception:
    sys.exit(1)
