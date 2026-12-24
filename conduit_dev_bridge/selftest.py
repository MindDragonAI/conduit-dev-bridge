"""Loopback integration checks using disposable credentials."""

import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
from argparse import Namespace
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from .cli import execute, initialize, keygen
from .core import load, read_secret, url_for
from .server import Bridge, encode, http
from .onboarding import setup_prompt


def call(url, token, body=None):
    req = Request(
        url,
        None if body is None else encode(body),
        {"Authorization": "Bearer " + token.decode(), "Content-Type": "application/json"},
    )
    try:
        with http.open(req, timeout=5) as response:
            raw = response.read()
            return (
                response.status,
                raw.decode()
                if response.headers.get_content_type() == "text/event-stream"
                else json.loads(raw),
            )
    except HTTPError as exc:
        exc.close()
        return exc.code, None


def discussion(line, rule="Reply only when useful."):
    return (
        '[Discussion: "Build"] You are @dev, one participant with @peer and the user.\n'
        "New messages in this thread since your last turn (oldest first):\n"
        f"{line}\nRules for this Discussion:\n- {rule}"
    )


@contextmanager
def transport():
    """Only selftests may fall back to pipes when TCP is forbidden."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM):
            pass
    except PermissionError:
        pass
    else:
        yield ThreadingHTTPServer, "tcp"
        return

    routes = {}

    class PairServer:
        def __init__(self, addr, handler):
            self.server_address = (addr[0], addr[1] or 30000 + len(routes))
            self.handler = handler
            routes[self.server_address] = self

        def serve_forever(self, poll_interval):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            routes.pop(self.server_address, None)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.server_close()

        def dispatch(self, sock):
            with sock:
                self.handler(sock, ("127.0.0.1", 1), self)

    class Pipe:
        def __init__(self, reader, writer):
            self.reader = reader
            self.writer = os.fdopen(writer, "wb", buffering=0)

        def makefile(self, mode, buffering=-1):
            return os.fdopen(os.dup(self.reader), mode, buffering)

        def sendall(self, data):
            self.writer.write(data)

        def settimeout(self, timeout):
            pass

        def close(self):
            if not self.writer.closed:
                self.writer.close()
                os.close(self.reader)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def connect(connection):
        server = routes[connection.host, connection.port]
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        client, peer = Pipe(r1, w2), Pipe(r2, w1)
        client.settimeout(connection.timeout)
        threading.Thread(target=server.dispatch, args=(peer,), daemon=True).start()
        connection.sock = client

    with patch("http.client.HTTPConnection.connect", connect):
        yield PairServer, "pipes"


@contextmanager
def mock_bridge():
    with TemporaryDirectory() as tmp, transport() as (server_type, mode):
        root = Path(tmp)
        keygen(root)
        token = read_secret(root / "reply_token")
        secret = secrets.token_hex().encode()
        (root / "hook").write_bytes(secret)
        calls = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                stamp = self.headers["X-Webhook-Timestamp"]
                sig = (
                    "v1="
                    + hmac.new(secret, stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
                )
                valid = (
                    self.headers["X-Webhook-Signature"] == sig
                    and self.headers["X-CDB-Signature"] == f"t={stamp},{sig}"
                    and abs(time.time() - int(stamp)) < 30
                )
                payload = json.loads(raw)
                calls.append(payload)
                msg = payload["message"]
                status = 200 if valid else 403
                if msg == "delay":
                    time.sleep(0.09)
                if not payload["reply_url"].startswith("http://127.0.0.1:"):
                    status = 400
                elif valid and msg not in ("timeout", "hold", "fail", "retry"):
                    status, _ = call(payload["reply_url"], token, {"text": " Received "})
                if msg == "fail":
                    status = 400
                if msg == "retry":
                    status = 503 if sum(c["message"] == msg for c in calls) < 2 else 400
                self.send_response(status)
                self.end_headers()

        with server_type(("127.0.0.1", 0), Mock) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                path = root / "config.json"
                cfg = {
                    "listen": ["127.0.0.1:0"],
                    "state_dir": tmp,
                    "keepalive_s": 0.025,
                    "api_key_file": str(root / "api_key"),
                    "reply_token_file": str(root / "reply_token"),
                    "bots": {
                        "dev": {
                            "display_name": "Dev",
                            "webhook_url": url_for(server.server_address),
                            "webhook_secret_file": str(root / "hook"),
                            "timeout_direct_s": 0.6,
                            "timeout_group_s": 1,
                        }
                    },
                }
                path.write_bytes(encode(cfg))
                with Bridge(load(path), server_type) as bridge:
                    bridge.transport = mode
                    yield bridge, calls, path
            finally:
                server.shutdown()
                thread.join()


def chat(bridge, text, stream=False, model="dev", system=""):
    messages = [{"role": "user", "content": text}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    return call(
        bridge.base + "/v1/chat/completions",
        bridge.api,
        {"model": model, "messages": messages, "stream": stream},
    )


def selftest():
    results = {}
    with mock_bridge() as (b, calls, config_path):

        def check(name, prompt, expected, count, stream=False, system=""):
            before = len(calls)
            status, body = chat(b, prompt, stream, system=system)
            ok = status == 200 and len(calls) == before + count
            if stream:
                chunks = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
                ok = (
                    ok and ": keepalive\n\n" in body and len(chunks) == 4 and chunks[-1] == "[DONE]"
                )
                if ok:
                    first, middle, last = [json.loads(c) for c in chunks[:-1]]
                    ok = (
                        first["choices"][0]["delta"] == {"role": "assistant"}
                        and middle["choices"][0]["delta"]["content"] == expected
                        and last["choices"][0]["finish_reason"] == "stop"
                        and last["usage"]["total_tokens"] == 0
                    )
            elif ok:
                choice = body["choices"][0]
                ok = (
                    choice["message"]["content"] == expected
                    and choice["finish_reason"] == "stop"
                    and body["usage"]["total_tokens"] == 0
                )
            results[name] = ok

        check("direct", "hello", "Received", 1)
        check("stream", "delay", "Received", 1, True)
        check("addressed", discussion("User: @dev hello"), "Received", 1)
        check("unmentioned", discussion("User: hello"), "(pass)", 0)
        check("bot_only", discussion("Peer: hello"), "(pass)", 0)
        check("title", "A new project", "(pass)", 0, system="You name chat sessions.")
        results["bad_api_key"] = call(b.base + "/v1/chat/completions", b"wrong", {})[0] == 401
        results["bad_reply_token"] = (
            call(b.base + "/v1/turns/unknown/reply", b"wrong", {})[0] == 401
        )
        check(
            "timeout", "timeout", "Dev didn't answer in time. If a late answer arrives, it can appear in the next direct chat with this bot.", 1
        )
        b.cfg["bots"]["peer"] = dict(b.cfg["bots"]["dev"])
        status, reply = chat(b, "ping", model="peer")
        extra = {
            "signed_multi_bot": status == 200
            and calls[-1]["bot"] == "peer"
            and reply["choices"][0]["message"]["content"] == "Received",
            "unknown_model": chat(b, "ping", model="absent")[0] == 404,
        }
        before = len(calls)
        status, reply = chat(b, "Project notes", system="Summarize this conversation.")
        extra["summary"] = (
            status == 200
            and len(calls) == before
            and reply["choices"][0]["message"]["content"] == "Project notes"
        )
        key = b.store.create("dev", "group", [], "ping", [], {}, "pending")
        manual = Namespace(
            cmd="reply",
            config=str(config_path),
            json=True,
            url=b.urls[0],
            turn_id=key,
            text=None,
            reply_token_env=None,
            **{"pass": True},
        )
        extra["manual_reply"] = (
            execute(manual)[1] == 0 and b.store.get(key)["reply"] == "(pass)"
        )
    with TemporaryDirectory() as tmp:
        args = Namespace(
            dir=tmp,
            bot="dev",
            display_name="Dev",
            handles=None,
            callback_url="https://bridge.example.com/prefix",
            reply_token_env="BOT_TOKEN",
            signature_header="X-CDB-Signature",
            template="standard",
        )
        path = Path(tmp) / "config.json"
        extra["init"] = len(initialize(args)["created"]) == 3 and not initialize(args)["created"]
        standard = setup_prompt(args, path)["routine_prompt"]
        args.template = "sensitive"
        sensitive = setup_prompt(args, path)["routine_prompt"]
        extra["prompts"] = (
            "BOT_TOKEN" in standard
            and "read-only" in sensitive
            and "read-only" not in standard
            and args.callback_url in standard
        )
    return {
        "ok": all(results.values()) and all(extra.values()),
        "transport": b.transport,
        "checks": results,
        "additional_checks": extra,
    }
