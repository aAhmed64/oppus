"""Prints the model names your AI key can use. Copy one into LLM_MODEL in .env.

Usage:  python list_models.py
"""
import os

import requests
from dotenv import load_dotenv

load_dotenv(override=True)
base = os.environ["LLM_BASE_URL"].rstrip("/")
key = os.environ.get("LLM_API_KEY", "ollama")

r = requests.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
if r.status_code != 200:
    print("Failed:", r.status_code, r.text[:300])
    raise SystemExit(1)

names = sorted(m["id"].removeprefix("models/") for m in r.json().get("data", []))
print("Models available to your key:\n")
for n in names:
    print(" ", n)
print("\nPick a 'flash' (or 'flash-lite') model for free use, e.g. LLM_MODEL=<name>")