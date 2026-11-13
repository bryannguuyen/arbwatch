import os
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward a private topic token to a redirected destination.
        return None


def send(url: str, token_env: str, payload: dict):
    body = (
        f"SIMULATION ONLY | {payload['settlement_group']}\n"
        f"{payload['quantity']} YES on {payload['yes_venue']}; "
        f"{payload['quantity']} NO on {payload['no_venue']}\n"
        f"Cost including synthetic fees: ${payload['total_cost']}\n"
        f"Conditional paper profit: ${payload['conditional_profit']}\n"
        "No real orders submitted. Prices may have expired."
    ).encode()
    headers = {"Title": "Arbwatch PAPER candidate", "Priority": "default",
               "Content-Type": "text/plain; charset=utf-8"}
    token = os.environ.get(token_env)
    if not token:
        raise ValueError("Configured ntfy token environment variable is missing")
    headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError("Notification rejected")
