"""Single place that keeps localhost traffic away from system/VPN proxies.

Without this, requests to Ollama (127.0.0.1:11434) are forwarded to the proxy,
time out, and surface as HTTP 503. Every entry point (bot, panel, supervisor,
CLI) must call ensure_localhost_no_proxy() before its first HTTP request.
Standard library only, so it is safe to import first.
"""
import os

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def ensure_localhost_no_proxy() -> None:
    for key in ("NO_PROXY", "no_proxy"):
        parts = [p.strip() for p in os.environ.get(key, "").split(",") if p.strip()]
        for host in LOCAL_HOSTS:
            if host not in parts:
                parts.append(host)
        os.environ[key] = ",".join(parts)


ensure_localhost_no_proxy()
