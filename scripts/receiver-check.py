#!/usr/bin/env python3
"""Exercise a disposable routine and callback recorder with signed test deliveries."""

import argparse
import hmac
import json
import secrets
import time
from http.client import HTTPException
from pathlib import Path
from urllib import error, request
from urllib.parse import urlsplit


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def check(webhook, secret, callback, bot):
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    results = []
    valid_id = "turn_" + secrets.token_urlsafe(20)
    for case in ("valid", "duplicate", "wrong_signature", "stale"):
        key = (
            valid_id
            if case in ("valid", "duplicate")
            else "turn_" + secrets.token_urlsafe(20)
        )
        url = callback.rstrip("/") + "/v1/turns/" + key
        body = json.dumps(
            dict(
                source="conduit-dev-bridge",
                bot=bot,
                turn_id=key,
                kind="direct",
                message="Disposable receiver check",
                history=[],
                group=None,
                turn_url=url,
                reply_url=url + "/reply",
                instructions="Reply once with disposable test text.",
            )
        ).encode()
        stamp = str(int(time.time()) - (600 if case == "stale" else 0))
        signing_key = secrets.token_bytes(32) if case == "wrong_signature" else secret
        sig = (
            "v1="
            + hmac.digest(signing_key, stamp.encode() + b"." + body, "sha256").hex()
        )
        headers = {
            "X-CDB-Signature": f"t={stamp},{sig}",
            "X-Webhook-Timestamp": stamp,
            "X-Webhook-Signature": sig,
            "Content-Type": "application/json",
        }
        try:
            with opener.open(
                request.Request(webhook, body, headers), timeout=15
            ) as response:
                status = response.status
        except error.HTTPError as exc:
            status = exc.code
            exc.close()
        except (OSError, HTTPException):
            status = None
        results.append(dict(case=case, turn_id=key, status=status))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("webhook", "secret-file", "callback-base", "bot"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        secret = Path(args.secret_file).read_bytes().strip()
        if not secret or any(
            urlsplit(url).scheme not in ("http", "https")
            for url in (args.webhook, args.callback_base)
        ):
            raise ValueError
        results = check(args.webhook, secret, args.callback_base, args.bot)
    except (OSError, ValueError):
        print(json.dumps({"error": "check secret file and URLs"}))
        return 1
    print(json.dumps(results))
    return int(any(row["status"] is None for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
