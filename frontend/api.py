"""Thin HTTP client for the FastAPI backend. The UI never talks to the agent directly."""

import os

import requests

API_URL = os.getenv("API_URL", "http://localhost:8000")
TIMEOUT = 180  # seconds; an agent run includes several LLM and Google calls


class ApiError(Exception):
    pass


def _call(method: str, path: str, json: dict | None = None) -> dict:
    try:
        resp = requests.request(method, f"{API_URL}{path}", json=json, timeout=TIMEOUT)
    except requests.ConnectionError as exc:
        raise ApiError(f"Can't reach the API at {API_URL}. Is it running?") from exc
    except requests.Timeout as exc:
        raise ApiError("The assistant took too long to respond. Please try again.") from exc

    if not resp.ok:
        try:
            detail = resp.json().get("detail", resp.text)
        except ValueError:
            detail = resp.text
        raise ApiError(f"{resp.status_code}: {detail}")
    return resp.json()


def create_thread() -> dict:
    return _call("POST", "/threads")


def get_thread(thread_id: str) -> dict:
    return _call("GET", f"/threads/{thread_id}")


def send_message(thread_id: str, text: str) -> dict:
    return _call("POST", f"/threads/{thread_id}/messages", {"text": text})


def send_decisions(thread_id: str, decisions: list[dict]) -> dict:
    return _call("POST", f"/threads/{thread_id}/decisions", {"decisions": decisions})
