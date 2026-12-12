"""Transport for gateway-only operations. No retries after ambiguous delivery."""
import random
import time

import requests

from .config import gateway_headers, gateway_url, load_config


def retry_delay(response, attempt: int) -> float | None:
    """Only a positive acknowledgement of rejection BEFORE dispatch allows a replay."""
    if attempt >= 2 or response.status_code not in (429, 503):
        return None
    try:
        payload = response.json()
        delay = int(response.headers.get("Retry-After", "1"))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not 0 <= delay <= 3:
        return None
    if not (response.status_code == 429 and payload.get("code") == "token_busy" or
            response.status_code == 503 and payload.get("code") == "pool_busy" and
            isinstance(payload.get("details"), dict) and payload["details"].get("dispatched") is False):
        return None
    return max(0.25, delay) + random.uniform(0, 0.25 * (attempt + 1))


def post_checked(url: str, *, headers: dict, json: dict, timeout: float) -> requests.Response:
    # Use the VM's configured proxy, but never follow a redirect with a token or replayed body.
    for attempt in range(3):
        response = requests.post(url, json=json, headers=headers, timeout=timeout, allow_redirects=False)
        delay = retry_delay(response, attempt)
        if delay is None:
            if 300 <= response.status_code < 400:
                raise requests.RequestException("gateway redirects refused")
            return response
        time.sleep(delay)


def gateway_post(route: str, body: dict, *, timeout: float = 65) -> requests.Response:
    config = load_config()
    return post_checked(gateway_url(config) + route, json=body, headers=gateway_headers(config), timeout=timeout)
