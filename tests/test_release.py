import errno
import fcntl
import os
import queue
import resource
import sqlite3
import socket
import hmac
import io
import json
import runpy
import subprocess
import threading
import time
import unittest
from contextlib import nullcontext, redirect_stderr
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from conduit_dev_bridge import cli
from conduit_dev_bridge.core import classify, load
from conduit_dev_bridge.selftest import call, chat, discussion, mock_bridge
from conduit_dev_bridge.server import Bridge, Handler
from tests.test_bridge import BIN, command


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.b, self.calls, self.path = self.enterContext(mock_bridge())
        self.store = self.b.store
        self.bot = self.b.cfg["bots"]["dev"]
        self.root = self.path.parent

    def turn(self, bot="dev", room=None, status="pending"):
        return self.store.create(
            bot,
            "group" if room else "direct",
            [],
            "test",
            [],
            {"room": room} if room else None,
            status,
        )

    def test_scoped_late_answers(self):
        for bot, room, status, reply in (
            ("other", None, "timeout", "wrong bot"),
            ("dev", None, "error", "direct"),
            ("dev", "Build", "error", "room answer"),
            ("dev", "Other", "timeout", "other room"),
            ("dev", "Build", "timeout", "(pass)"),
            ("dev", None, "timeout", "old"),
        ):
            key = self.turn(bot, room, status)
            self.assertEqual(self.store.reply(key, reply), 409)
        with self.store.db() as db:
            db.execute("UPDATE turns SET answered_at=0 WHERE id=?", (key,))

        def answer(text):
            return chat(self.b, text)[1]["choices"][0]["message"]["content"]

        self.assertEqual(answer(discussion("Peer: @dev")), "(pass)")
        with patch.object(self.b, "dispatch", return_value="(pass)"):
            self.assertEqual(
                answer(discussion("User: @dev")),
                "Late answer to your earlier message:\nroom answer",
            )
        self.assertEqual(
            answer("hi"),
            "Late answer to your earlier message:\ndirect\n\n---\nReceived",
        )
        self.assertEqual(answer("again"), "Received")

    def test_retry_and_uncertain_delivery(self):
        for code in (408, 429, 503):
            key = self.turn()
            self.b.waiters[key] = threading.Event()
            exc = HTTPError("http://127.0.0.1", code, "", {}, None)
            with (
                patch.object(self.b.closed, "wait", return_value=False),
                patch("conduit_dev_bridge.server.http.open", side_effect=exc) as send,
            ):
                self.b.deliver(self.bot["webhook_url"], b"test", {"turn_id": key})
            self.assertEqual(send.call_count, 4)
            self.assertEqual(self.store.get(key)["delivery"], f"unconfirmed: {code}")
            self.assertEqual(
                call(
                    self.b.base + "/v1/turns/" + key + "/reply",
                    self.b.token,
                    {"text": "ok"},
                )[0],
                200,
            )

    def test_rejection_after_uncertain_delivery(self):
        key = self.turn()
        self.b.waiters[key] = event = threading.Event()
        with (
            patch.object(self.b.closed, "wait", return_value=False),
            patch("conduit_dev_bridge.server.http.open", side_effect=[
                TimeoutError(), HTTPError("http://localhost", 403, "", {}, None)
            ]),
        ):
            self.b.deliver(self.bot["webhook_url"], b"test", {"turn_id": key})
        self.assertFalse(event.is_set())
        self.assertEqual(self.store.get(key)["delivery"], "unconfirmed: 403")
        self.assertEqual(self.store.reply(key, "received"), 200)

    def test_delivery_network_outcomes(self):
        for exc, definitive in (
            (URLError(ConnectionRefusedError()), True),
            (URLError(socket.gaierror()), True),
            (ValueError(), True),
            (HTTPError("http://localhost", 302, "", {}, None), True),
            (TimeoutError(), False),
            (ConnectionResetError(), False),
        ):
            key = self.turn()
            self.b.waiters[key] = event = threading.Event()
            with (
                patch.object(self.b.closed, "wait", return_value=False),
                patch("conduit_dev_bridge.server.http.open", side_effect=exc),
            ):
                self.b.deliver(self.bot["webhook_url"], b"test", {"turn_id": key})
            self.assertEqual(event.is_set(), definitive)
            self.assertEqual(
                self.store.get(key)["status"], "error" if definitive else "pending"
            )

    def test_unreadable_signing_file(self):
        with patch("pathlib.Path.read_bytes", side_effect=PermissionError):
            self.assertFalse(cli.secret_present(self.bot["webhook_secret_file"], None))
            self.assertIn(
                "isn't connected",
                chat(self.b, "hi")[1]["choices"][0]["message"]["content"],
            )

    def test_nullable_base_and_explicit_receiver_secret(self):
        config = json.loads(self.path.read_text())
        config["public_base_url"] = None
        config["listen"] = ["127.0.0.1:8765"]
        config["bots"]["dev"].update(
            reply_token_file="dev.token", reply_token_env_var="CUSTOM"
        )
        self.path.write_text(json.dumps(config))
        for flags, env in (
            ([], "CUSTOM"),
            (["--reply-token-env", "OVERRIDE"], "OVERRIDE"),
        ):
            result = command(
                "setup-prompt", "--bot", "dev", "--config", self.path, *flags
            )
            self.assertIn(env, result["routine_prompt"])

    def test_tokens_and_permissions(self):
        first = command("keygen", "--dir", self.root, "--bot", "dev")
        token_file = self.root / "dev.reply_token"
        self.assertEqual(first["permissions"][str(token_file)], "0600")
        self.assertFalse(
            command("keygen", "--dir", self.root, "--bot", "dev")["created"]
        )
        cfg = json.loads(self.path.read_text())
        cfg["bots"]["dev"]["reply_token_file"] = str(token_file)
        cfg["bots"]["other"] = {}
        cfg["state_dir"] += "/isolated"
        self.path.write_text(json.dumps(cfg))
        with Bridge(load(self.path), self.b.server_type) as other:
            key = other.store.create("dev", "direct", [], "", [], None, "pending")
            url = other.base + "/v1/turns/" + key
            for suffix, body in (("", None), ("/reply", {"text": "ok"})):
                self.assertEqual(call(url + suffix, other.token, body)[0], 401)
                self.assertEqual(
                    call(url + suffix, token_file.read_bytes().strip(), body)[0], 200
                )
            with patch(
                "sys.argv",
                [
                    str(BIN),
                    "reply",
                    key,
                    "--bot",
                    "dev",
                    "--url",
                    other.base,
                    "--text",
                    "ok",
                    "--config",
                    str(self.path),
                ],
            ):
                self.assertEqual(cli.execute(cli.parse())[1], 0)
            key = other.store.create("other", "direct", [], "", [], None, "pending")
            url = other.base + "/v1/turns/" + key
            self.assertEqual(call(url, token_file.read_bytes().strip())[0], 401)
            self.assertEqual(call(url, other.token)[0], 200)
        cfg["listen"] = ["127.0.0.1:19876"]
        self.path.write_text(json.dumps(cfg))
        result = command("setup-prompt", "--bot", "dev", "--config", self.path)
        self.assertIn("CONDUIT_BRIDGE_REPLY_TOKEN_DEV", result["routine_prompt"])
        self.assertIn("127.0.0.1:19876/v1", result["hermes_profile_config"])
        self.assertIn(
            "absent",
            str(
                command("setup-prompt", "--bot", "missing", "--config", self.path)[
                    "warnings"
                ]
            ),
        )
        cfg = load(self.path)
        for source in (cfg["api_key_file"], cfg["reply_token_file"]):
            cfg["bots"]["dev"]["reply_token_file"] = source
            with self.assertRaisesRegex(ValueError, "distinct"):
                Bridge(cfg)
        cfg["bots"]["dev"]["reply_token_file"] = str(token_file)
        cfg["bots"]["other"]["reply_token_file"] = str(token_file)
        with self.assertRaisesRegex(ValueError, "distinct"):
            Bridge(cfg)
        token_file.chmod(0o644)
        self.assertTrue(
            command("keygen", "--dir", self.root, "--bot", "dev")["warnings"]
        )

    def test_capacity_and_body_validation(self):
        url = self.b.base + "/v1/chat/completions"
        body = {"messages": [{"role": "user", "content": "hi"}], "stream": None}
        self.assertEqual(call(url, self.b.api, body)[0], 200)
        self.b.chats = threading.BoundedSemaphore(1)
        with self.b.chats:
            self.assertEqual(call(url, self.b.api, body)[0], 503)
            self.assertEqual(call(self.calls[0]["turn_url"], self.b.token)[0], 200)
        for surrogate in ({"nested": ["\ud800"]}, {"\udfff": 2}):
            self.assertEqual(
                call(url, self.b.api, body | surrogate | {"stream": True})[0], 400
            )
            self.assertEqual(
                call(self.calls[0]["reply_url"], self.b.token, surrogate)[0], 400
            )
        for field, target, token in (
            ("max_reply_bytes", self.calls[0]["reply_url"], self.b.token),
            ("max_body_bytes", url, self.b.api),
        ):
            self.b.cfg[field] = 100
            self.assertEqual(call(target, token, {"text": "x" * 140})[0], 413)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.store.counts(), {"answered": 1})

    def test_capacity_drains_bounded_body(self):
        handler = Mock(
            path="/v1/chat/completions", command="POST", bridge=self.b, info={}
        )
        handler.headers = {
            "Content-Length": "99999999",
            "Authorization": "Bearer " + self.b.api.decode(),
        }
        self.b.chats = threading.BoundedSemaphore(1)
        with self.b.chats:
            Handler.route(handler)
        handler.rfile.read.assert_called_once_with(self.b.cfg["max_body_bytes"])
        handler.fail.assert_called_once_with(503, "Too many pending chats")

    def test_connection_limit_before_thread_creation(self):
        server = self.b.servers[0]
        self.b.connections = threading.BoundedSemaphore(1)
        sock = Mock()
        with (
            self.b.connections,
            patch.object(server, "shutdown_request", create=True) as close,
        ):
            server.process_request(sock, ("127.0.0.1", 0))
            close.assert_called_once_with(sock)
        headers, body = sock.sendall.call_args.args[0].split(b"\r\n\r\n")
        self.assertIn(b"503", headers)
        self.assertEqual(json.loads(body)["error"]["code"], 503)

    def test_privacy_and_history(self):
        for forward in (False, True):
            self.b.cfg["forward_system_messages"] = forward
            chat(self.b, "hi", system="private context")
            event = self.calls[-1]
            record = self.store.get(event["turn_id"])
            self.assertEqual("private context" in str(record), forward)
            self.assertEqual("private context" in str(event), forward)
            self.assertNotIn(
                "system", str(call(event["turn_url"], self.b.token)[1]["messages"])
            )
        self.bot["history_messages"] = 0
        record = call(event["turn_url"], self.b.token)[1]
        self.assertEqual((record["messages"], record["history"]), ([], []))

    def test_classification(self):
        def answer(text, *older):
            messages = [{"role": "user", "content": v} for v in (*older, text)]
            return classify(self.b.cfg, self.bot, {"messages": messages})

        self.assertEqual(answer(discussion("Peer: @all"))[2], "(pass)")
        self.assertIsNone(answer(discussion("Peer: @all\nUser: @dev"))[2])
        for speaker in ("Peer", "**Peer**", "- [12:01] Peer (bot)", "[12:01] **Peer**"):
            self.assertEqual(
                answer(discussion(speaker + ": hi\nplease ask @dev"))[2], "(pass)"
            )
            self.assertIsNone(answer(discussion(speaker + ": hi\nUser: ask @dev"))[2])
        for label in ("Jane Doe", "Jane (admin)", "[12:01:05] User",
                      "[12:01 PM] User", "[2026-12-24 12:01] User"):
            with self.subTest(label=label):
                self.assertIsNone(answer(discussion(f"Peer: hi\n{label}: @dev help"))[2])
        self.bot["wake_on_bot_mentions"] = True
        self.assertIsNone(answer(discussion("Peer: @all"))[2])
        self.assertIsNone(answer("hello", "quoted\n" + discussion("Peer: hi"))[1])
        self.assertIsNone(answer("hello", " " * 17000 + discussion("Peer: hi"))[1])
        image = {"type": "image_url", "image_url": {"url": "disposable"}}
        self.assertIn("as text", answer([image])[2])
        self.assertEqual(answer([image], discussion("Peer: hello"))[2], "(pass)")
        for rule, expected in (
            ("The room picked you to answer", "as text"),
            ("Wait", "(pass)"),
        ):
            messages = [
                {"role": "system", "content": discussion("User: hi", rule)},
                {"role": "user", "content": [image]},
            ]
            self.assertIn(
                expected, classify(self.b.cfg, self.bot, {"messages": messages})[2]
            )
        for part in ({"type": "input_text", "text": "hello"}, {"text": "hello"}):
            self.assertEqual(answer([part]), ("hello", None, None))
        self.assertIn(
            "1 attachment(s) omitted",
            answer([image, {"type": "text", "text": "hi"}])[0],
        )
        body = chat(self.b, "hello", system="Summarize this Conduit conversation.")[1]
        self.assertEqual(body["choices"][0]["message"]["content"], "Received")
        self.assertEqual(len(self.calls), 1)

    def test_internal_error_logs_and_waiter_cleanup(self):
        logs = queue.Queue()
        with (
            patch.object(Handler, "complete", side_effect=RuntimeError("private")),
            patch(
                "conduit_dev_bridge.server.print",
                side_effect=lambda line, **kw: logs.put(line),
            ),
        ):
            self.assertEqual(chat(self.b, "hi")[0], 500)
            line = logs.get(timeout=3)
        self.assertNotIn("private", line)
        record = json.loads(line)
        self.assertEqual((record["status"], record["exception"]), (500, "RuntimeError"))
        key = self.turn()
        with patch.object(self.b, "deliver"), self.assertRaises(ValueError):
            self.b.dispatch(
                self.bot,
                b"secret",
                {"kind": "direct", "turn_id": key},
                Mock(side_effect=ValueError()),
            )
        self.assertEqual(self.store.get(key)["status"], "timeout")
        self.assertNotIn(key, self.b.waiters)

    def test_lock_retention_version(self):
        pending = self.turn()
        with self.assertRaisesRegex(ValueError, "locked"):
            with Bridge(load(self.path), self.b.server_type):
                pass
        old = self.turn(status="error")
        fresh = self.turn(status="timeout")
        with self.store.db() as db:
            db.execute(
                "UPDATE turns SET created_at=0 WHERE id IN (?,?)", (pending, old)
            )
        for flags in (["--dry-run"], []):
            self.assertEqual(
                command("purge", "--older-than", "1", "--config", self.path, *flags)[
                    "count"
                ],
                1,
            )
        self.assertIsNone(self.store.get(old))
        self.assertEqual(self.store.get(pending)["status"], "pending")
        self.assertIsNotNone(self.store.get(fresh))
        self.b.__exit__()
        cfg = load(self.path)
        cfg["retention_days"] = 1
        with Bridge(cfg, self.b.server_type):
            self.assertIsNone(self.store.get(pending))
        self.assertEqual(
            subprocess.check_output([BIN, "--version"], text=True).strip(), "1.1.0"
        )

    def test_group_errors_and_deadlines(self):
        for status in ("error", "timeout"):
            with patch.object(self.b, "deliver") as send:
                if status == "error":

                    def reject(url, secret, payload):
                        key = payload["turn_id"]
                        self.store.delivered(key, "403", False)
                        self.b.waiters[key].set()

                    send.side_effect = reject
                self.bot["timeout_group_s"] = 0.05
                result = chat(self.b, discussion("User: @dev"))[1]
                self.assertEqual(result["choices"][0]["message"]["content"], "(pass)")

    def test_cli_errors_and_startup_warnings(self):
        absent = self.root / "absent"
        self.assertIn(
            "not found", command("status", "--config", absent, expected=1)["error"]
        )
        absent.write_text('{\n"x": }')
        self.assertIn(
            "line 2", command("status", "--config", absent, expected=1)["error"]
        )
        cfg = json.loads(self.path.read_text())
        cfg["bots"]["dev"]["webhook_url"] = (
            "http://example.test/disposable-private-path"
        )
        self.path.write_text(json.dumps(cfg))
        self.path.chmod(0o644)
        with patch("sys.argv", [str(BIN), "serve", "--config", str(self.path)]):
            args = cli.parse()
        for exc, expect in (
            (PermissionError(), "permission"),
            (OSError(errno.EADDRINUSE, "private"), "in use"),
        ):
            with (
                patch.object(cli, "Bridge", side_effect=exc),
                patch("os.umask"),
                patch("signal.signal"),
                redirect_stderr(io.StringIO()) as logs,
            ):
                result, status = cli.execute(args)
            self.assertEqual(status, 1)
            self.assertIn(expect, result)
            self.assertIn("group", logs.getvalue())
            self.assertIn("plain HTTP", logs.getvalue())
            self.assertNotIn("disposable-private-path", logs.getvalue())
        for field, expected in (
            ("api_key_file", "API key"),
            ("reply_token_file", "reply token"),
        ):
            with self.assertRaisesRegex(ValueError, expected):
                Bridge(load(self.path) | {field: str(self.root / "missing")})

    def test_receiver_check_uses_disposable_signed_cases(self):
        check = runpy.run_path(str(BIN.parents[1] / "scripts/receiver-check.py"))[
            "check"
        ]
        deliveries = []

        def accept(req, timeout):
            stamp = req.get_header("X-webhook-timestamp")
            digest = hmac.digest(
                b"fixture", stamp.encode() + b"." + req.data, "sha256"
            ).hex()
            signature_ok = req.get_header("X-cdb-signature") == f"t={stamp},v1={digest}"
            fresh = abs(time.time() - int(stamp)) < 300
            deliveries.append((signature_ok, fresh))
            if not (signature_ok and fresh):
                raise HTTPError(req.full_url, 403, "", {}, None)
            return nullcontext(Mock(status=200))

        with patch("urllib.request.OpenerDirector.open", side_effect=accept):
            results = check(
                "http://127.0.0.1/routine", b"fixture", "http://127.0.0.1", "dev"
            )
        self.assertEqual(
            deliveries, [(True, True), (True, True), (False, True), (True, False)]
        )
        self.assertEqual([r["status"] for r in results], [200, 200, 403, 403])
        self.assertEqual(results[0]["turn_id"], results[1]["turn_id"])
        self.assertEqual(len({r["turn_id"] for r in results}), 3)

    def test_hourly_retention(self):
        self.b.cfg["retention_days"] = 2
        with (
            patch.object(
                self.b.closed, "wait", side_effect=[False, False, True]
            ) as wait,
            patch.object(
                self.store, "purge", side_effect=[sqlite3.Error(), 0]
            ) as purge,
        ):
            self.b.maintain()
        self.assertEqual(wait.call_count, 3)
        wait.assert_called_with(3600)
        self.assertEqual(purge.call_count, 2)
        purge.assert_called_with(2)

    def test_legacy_database_and_atomic_late_claim(self):
        import sqlite3
        from concurrent.futures import ThreadPoolExecutor

        from conduit_dev_bridge.store import Store

        root = self.root / "legacy"
        root.mkdir()
        with sqlite3.connect(root / "turns.sqlite3") as db:
            db.execute("""CREATE TABLE turns(id TEXT PRIMARY KEY, bot TEXT, kind TEXT, status TEXT,
                       created_at REAL, answered_at REAL, messages TEXT, message TEXT, reply TEXT,
                       history TEXT, meta TEXT, delivery TEXT)""")
        store = Store(root)
        with sqlite3.connect(root / "turns.sqlite3") as db:
            db.execute(
                """INSERT INTO turns VALUES('old','dev','direct','timeout',0,?,
                       '[]','test','late','[]','null',NULL)""",
                (time.time(),),
            )
        store = Store(root)
        keys = [
            store.create("dev", "direct", [], "", [], None, "pending") for _ in range(2)
        ]
        with ThreadPoolExecutor(2) as pool:
            replies = list(
                pool.map(
                    lambda key: store.late_answers("dev", "direct", None, key), keys
                )
            )
        self.assertEqual(sorted(replies), [[], ["late"]])
        self.assertEqual(store.get("old")["reply"], "late")

    def test_waiter_cleanup_preserves_racing_answer(self):
        key = self.turn()

        def heartbeat():
            self.assertEqual(self.store.reply(key, "finished"), 200)
            raise RuntimeError

        with patch.object(self.b, "deliver"), self.assertRaises(RuntimeError):
            self.b.dispatch(
                self.bot, b"secret", {"kind": "direct", "turn_id": key}, heartbeat
            )
        self.assertEqual(self.store.get(key)["status"], "answered")
        self.assertNotIn(key, self.b.waiters)

    def test_heartbeat_with_high_file_descriptor(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard <= 1024:
            self.skipTest("hard file descriptor limit is too low for a high descriptor")
        if soft != resource.RLIM_INFINITY and soft <= 1024:
            resource.setrlimit(resource.RLIMIT_NOFILE, (1025, hard))
            self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        high = fcntl.fcntl(reader, fcntl.F_DUPFD_CLOEXEC, 1024)
        self.addCleanup(os.close, high)
        os.write(writer, b"x")
        connection = Mock(spec=socket.socket)
        connection.fileno.return_value = high
        connection.recv.return_value = b""
        handler = Mock(bridge=self.b, info={}, connection=connection)
        with patch.object(self.b, "deliver"):
            Handler.complete(
                handler,
                "dev",
                self.bot,
                {"messages": [{"role": "user", "content": "hold"}]},
            )
        connection.recv.assert_called_once_with(1, socket.MSG_PEEK)
        self.assertEqual(self.store.get(handler.info["turn_id"])["status"], "timeout")
