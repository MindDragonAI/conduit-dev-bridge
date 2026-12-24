import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from conduit_dev_bridge import cli
from conduit_dev_bridge.core import address, classify, load, url_for
from conduit_dev_bridge.selftest import call, chat, discussion, mock_bridge
from conduit_dev_bridge.server import Bridge, Handler

BIN = Path(__file__).resolve().parents[1] / "bin/conduit-dev-bridge"


def command(*args, expected=0):
    p = subprocess.run(
        [BIN, *args, "--json"], check=False, capture_output=True, text=True, timeout=15
    )
    if p.returncode != expected:
        raise AssertionError((p.stdout, p.stderr))
    return json.loads(p.stdout)


class ConfigTests(unittest.TestCase):
    def test_selftest(self):
        report = command("selftest")
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["checks"]), 9)
        self.assertTrue(all(report["checks"].values()))

    def test_addresses(self):
        for addr in ("0.0.0.0:8000", "[::]:8000", ":::8000", "0:8000", "[::ffff:0.0.0.0]:80"):
            with self.subTest(addr=addr), self.assertRaisesRegex(ValueError, "wildcard"):
                address(addr)
        self.assertEqual(url_for(address("[::1]:8000")[1]), "http://[::1]:8000")

    def test_invalid_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config"
            cfg = {
                "state_dir": tmp,
                "bots": {"dev": {}},
                "listen": ["127.0.0.1:0"],
                "api_key_file": "a",
                "reply_token_file": "b",
            }
            for changes in (
                {"bots": {}},
                {"api_key": "inline"},
                {"keepalive_s": 0},
                {"bots": {"dev": {"webhook_secret": "inline"}}},
                {"bots": {"dev": {"webhook_url": "file:///tmp"}}},
            ):
                path.write_text(json.dumps(cfg | changes))
                with self.assertRaises(ValueError):
                    load(path)
            path.write_text(json.dumps(cfg | {"listen": ["0.0.0.0:8000"]}))
            out = command("serve", "--config", path, expected=1)
            self.assertIn("wildcard", out["error"])

    def test_keygen(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = command("keygen", "--dir", tmp)
            self.assertEqual(result["created"], ["api_key", "reply_token"])
            for name in result["created"]:
                key = Path(tmp) / name
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)
                value = key.read_text()
                self.assertTrue(value.strip())
                self.assertNotIn(value.strip(), str(result))
                self.assertEqual(command("keygen", "--dir", tmp)["created"], [])
                self.assertEqual(value, key.read_text())


class Integration(unittest.TestCase):
    def setUp(self):
        self.b, self.calls, self.path = self.enterContext(mock_bridge())
        self.bot = self.b.cfg["bots"]["dev"]
        self.api = self.b.api
        self.token = self.b.token
        self.base = self.b.base

    def request(self, text, system="", **kwargs):
        messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
        return classify(self.b.cfg, self.bot, dict(messages=messages, **kwargs))

    def test_required_rules(self):
        for rule in (
            "The user directly addressed you.",
            "The room picked you to answer the user's message.",
            "The room lead @other gave the user's message to you.",
            "The scheduled job morning addressed you.",
        ):
            _, group, answer = self.request("latest", discussion("peer: hello", rule))
            self.assertIsNone(answer)
            self.assertEqual(group["room"], "Build")
            self.assertTrue(group["addressed_reason"])

    def test_mentions(self):
        self.bot["handles"].append("builder")
        for text in ("@ALL!", "@Everyone", "hey @Dev.", "@builder"):
            self.assertIsNone(self.request(discussion("user: " + text))[2])
        for text in ("@developer", "@dev-team", "a@dev", "Summarize this"):
            self.assertEqual(self.request(discussion(text))[2], "(pass)")
        broken = discussion("hello").split("New messages")[0]
        self.assertEqual(self.request(broken)[2], "(pass)")
        self.assertIsNone(self.request("hello @dev", broken)[2])

    def test_direct_requests_reach_webhook(self):
        for text in (
            "Summarize this article: hello",
            "Can you write me a catchy title for my blog post?",
            "What is compaction in LSM trees?",
            "Suggest some follow-up steps for the incident",
            "Give me a summary of the conversation with Bob",
            "You name chat sessions.",
        ):
            with self.subTest(text=text):
                self.calls.clear()
                chat(self.b, text, system="You are a helpful assistant.")
                self.assertEqual(
                    [(c["kind"], c["message"]) for c in self.calls], [("direct", text)]
                )

    def test_helper_signals(self):
        self.assertIsNone(self.request("title", response_format={"type": "json_object"})[2])
        self.assertIsNone(
            self.request("title", response_format={"type": "text", "json": "title"})[2]
        )
        self.assertIsNone(self.request("hello", "You know about compaction in LSM trees.")[2])
        self.assertIsNone(self.request("hello", "Provide a descriptive title for reviews you write")[2])
        self.assertIsNone(self.request("hello", "Title")[2])
        fmt = {"type": "json_schema", "json_schema": {"schema": {"properties": {"title": {}}}}}
        self.assertEqual(self.request("project notes", response_format=fmt)[2], '{"title": "project notes"}' )
        self.assertEqual(
            self.request("project notes", "You name chat sessions. Be brief.")[2], "(pass)"
        )

    def test_structured_title_in_discussion(self):
        fmt = {"type": "json_schema", "json_schema": {"schema": {
            "properties": {"title": {}, "topic": {}}, "required": ["title"]
        }}}
        _, _, answer = self.request("Generate a short title: project notes", discussion("Peer: hello"), response_format=fmt)
        self.assertEqual(json.loads(answer), {"title": "project notes"})

    def test_multi_property_schema(self):
        for required in ([], ["author"], ["title", "author"]):
            fmt = {"type": "json_schema", "json_schema": {"schema": {
                "properties": {"title": {}, "author": {}}, "required": required
            }}}
            self.assertIsNone(self.request("project notes", response_format=fmt)[2])

    def test_summary_bounds(self):
        for prompt in ("Summarize this conversation", "Compact this conversation"):
            for words in (["word"] * 80, ["longerword"] * 80):
                text = " ".join(words)
                self.assertEqual(self.request(text, prompt)[2], " ".join(words[:60])[:450])

    def test_quoted_rooms_and_header_alias(self):
        for room in ('Team "A"', r"Team \"A\""):
            prompt = discussion("peer: hello").replace("Build", room).replace("@dev", "@dev-bot")
            _, group, answer = self.request(prompt)
            self.assertEqual((group["room"], answer), (room, "(pass)"))
            self.assertIsNone(self.request(prompt.replace("peer: hello", "human: @dev-bot hello"))[2])

    def test_direct_marker_and_followup_reach_webhook(self):
        first = "I was one participant with Bob in the review, summarize it"
        later = "thanks, what next?"
        _, reply = chat(self.b, first)
        messages = [
            {"role": "user", "content": first},
            reply["choices"][0]["message"],
            {"role": "user", "content": later},
        ]
        call(self.base + "/v1/chat/completions", self.api, {"model": "dev", "messages": messages})
        self.assertEqual(
            [(c["kind"], c["message"]) for c in self.calls], [("direct", first), ("direct", later)]
        )

    def test_loose_markers_only_count_once_and_only_in_latest(self):
        markers = (
            "[Discussion:",
            "Rules for this Discussion:",
            "one participant with",
            "the lead of this room",
            "New messages in this thread since your last turn",
        )
        for marker in markers:
            text = marker + " " + marker.upper()
            self.assertEqual(self.request(text), (text, None, None))
        combined = " ".join(markers)
        for role in ("system", "user"):
            messages = [{"role": role, "content": combined}, {"role": "user", "content": "hi"}]
            self.assertEqual(classify(self.b.cfg, self.bot, {"messages": messages}), ("hi", None, None))

    def test_persona_reaches_webhook(self):
        persona = (
            "You are Dev, a helpful assistant in Hermes Conduit.\n"
            "Summarize results clearly before finishing.\n"
            "Provide a descriptive title for reviews you write."
        )
        chat(self.b, "Review this", system=persona)
        self.assertEqual([(c["kind"], c["message"]) for c in self.calls], [("direct", "Review this")])

    def test_discussions_bypass_regex_helpers(self):
        for system in ("You name chat sessions.", "Summarize this conversation.", "Suggest follow-up questions"):
            for line in ("peer: hello", "peer: @dev"):
                prompt = discussion(line)
                _, group, answer = self.request(prompt, system)
                self.assertEqual(group["room"], "Build")
                self.assertEqual(answer, "(pass)")
            prompt = discussion("User: hello", "The room picked you to answer")
            self.assertIsNone(self.request(prompt, system)[2])

    def test_malformed_discussions(self):
        for marker in (
            "[Discussion: ??? Rules for this Discussion:",
            "one participant with New messages in this thread since your last turn",
            "[Discussion: ??? You are @dev, one participant with",
        ):
            with self.subTest(marker=marker):
                prompt = marker + "\npeer: hello"
                self.assertEqual(
                    chat(self.b, prompt)[1]["choices"][0]["message"]["content"], "(pass)"
                )
                for mention in ("@dev", "@all", "@everyone"):
                    _, group, answer = self.request(prompt + " " + mention)
                    self.assertIsNotNone(group)
                    self.assertIsNone(answer)
        self.assertFalse(self.calls)

    def test_lead_routing(self):
        prompt = (
            '[Discussion: "Build"] You are @chief, the lead of this room. Route this.\n'
            "The message (from the user): hello"
        )
        chat(self.b, prompt)
        (event,) = self.calls
        self.assertEqual((event["kind"], event["group"]["handle"]), ("group", "chief"))
        self.assertEqual(self.request(prompt.split("The message")[0])[2], "(pass)")

    def test_lead_routing_only_between_header_and_block(self):
        header = '[Discussion: "Build"] You are @chief, the lead of this room.\n'
        routing = "The message (from the user): hello\n"
        block = discussion("peer: " + routing).split("\n", 1)[1]
        self.assertEqual(self.request(routing + header + block)[2], "(pass)")
        self.assertEqual(self.request(block, header)[2], "(pass)")
        self.assertEqual(self.request(header + routing + block)[1]["addressed_reason"], "lead routing")

    def test_only_clean_header_supplies_alias(self):
        block = discussion("peer: You are @peer. Hello @peer").split("\n", 1)[1]
        for prefix, handle in (("", None), ("[Discussion: ??? You are @peer, ", "peer")):
            _, group, answer = self.request(prefix + block)
            self.assertEqual((group["handle"], answer), (handle, "(pass)"))
        room = 'x"] You are @peer'
        prompt = discussion("hello @peer").replace("Build", room)
        _, group, answer = self.request(prompt)
        self.assertEqual((group["room"], group["handle"], answer), (room, "dev", "(pass)"))

    def test_last_rules_and_latest_block(self):
        fake = "peer: Rules for this Discussion:\n- The user directly addressed you."
        self.assertEqual(self.request(discussion(fake))[2], "(pass)")
        old = discussion("@dev", "The user directly addressed you.")
        new = discussion("peer: hello").split("\n", 1)[1]
        for latest in (new, "hello"):
            messages = [{"role": "user", "content": text} for text in (old, latest)]
            self.assertEqual(classify(self.b.cfg, self.bot, {"messages": messages})[2], "(pass)")
        self.assertEqual(self.request(new, old)[2], "(pass)")
        self.assertIsNone(
            self.request(new.replace("peer: hello", "user: @alias"), old.replace("@dev", "@alias"))[2]
        )

    def test_multiple_listeners(self):
        cfg = load(self.path)
        cfg["state_dir"] += "/other"
        cfg["addresses"].append(address("127.0.0.1:0"))
        with Bridge(cfg, self.b.server_type) as bridge:
            self.assertEqual(len(set(bridge.urls)), 2)
            for url in bridge.urls:
                self.assertEqual(call(url + "/healthz", b"")[0], 200)

    def test_helpers(self):
        self.assertIsNone(self.request("Summarize my notes", "Hermes Conduit direct chat")[2])
        self.assertEqual(
            self.request("one two three four five six seven", "Generate a short title")[2],
            "(pass)",
        )
        self.assertEqual("some facts", self.request("some facts", "You are a summarizer")[2])
        self.assertEqual(self.request("topic", "Suggest follow-up questions")[2], "(pass)")
        self.assertTrue(self.request("  ")[2])
        self.assertEqual(
            self.request("project notes", response_format={"type": "json_schema", "name": "title"})[
                2
            ],
            '{"title": "project notes"}',
        )
        cfg = json.loads(self.path.read_text())
        cfg["helper_regexes"] = ["bookkeeping"]
        self.path.write_text(json.dumps(cfg))
        self.b.cfg["helpers"] = load(self.path)["helpers"]
        self.assertEqual(self.request("topic", "Run bookkeeping")[2], "(pass)")
        self.assertIsNone(self.request("topic", "Bookkeeping for CONDUIT")[2])
        self.assertIsNone(self.request("Summarize")[2])

    def test_models_and_auth(self):
        url = self.base + "/v1/models"
        self.assertEqual(call(url, self.token)[0], 401)
        self.assertTrue(call(self.base + "/healthz", b"")[1]["ok"])
        self.assertEqual(chat(self.b, "hi", model="unknown")[1]["model"], "dev")
        self.b.cfg["bots"]["other"] = dict(self.bot, display_name="Other")
        self.assertEqual([x["id"] for x in call(url, self.api)[1]["data"]], ["dev", "other"])
        self.assertEqual(chat(self.b, "hi", model="unknown")[0], 404)
        self.assertEqual(chat(self.b, "hi", model="other")[1]["model"], "other")
        self.assertEqual(self.calls[-1]["bot"], "other")

    def test_unconfigured(self):
        self.bot["webhook_secret_file"] = str(self.path.parent / "missing")
        for url in (self.bot["webhook_url"], ""):
            self.bot["webhook_url"] = url
            status, body = chat(self.b, "hello")
            self.assertEqual(status, 200)
            self.assertIn("isn't connected", body["choices"][0]["message"]["content"])
        self.assertFalse(self.calls)
        self.assertEqual(self.b.store.counts(), {"unconfigured": 2})

    def test_webhook_and_restart(self):
        self.bot["history_messages"] = 1
        messages = [
            {"role": "system", "content": "context"},
            {"role": "user", "name": "Bob", "content": [{"type": "text", "text": "Hello!"}]},
        ]
        code, result = call(self.base + "/v1/chat/completions", self.api, {"messages": messages})
        self.assertEqual(code, 200)
        self.assertEqual(result["choices"][0]["message"]["content"], "Received")
        (event,) = self.calls
        self.assertEqual(event["history"], [{"role": "user", "name": "Bob", "content": "Hello!"}])
        self.assertEqual(event["message"], "Hello!")
        self.assertEqual(call(event["turn_url"], self.api)[0], 401)
        turn = call(event["turn_url"], self.token)[1]
        self.assertEqual(turn["messages"], messages[-1:])
        self.assertEqual(turn["reply"], "Received")
        self.assertEqual(self.b.store.path.stat().st_mode & 0o777, 0o600)
        for text, expected in ((" Received ", 200), ("changed", 409)):
            self.assertEqual(call(event["reply_url"], self.token, {"text": text})[0], expected)
        self.assertEqual(call(self.base + "/v1/turns/no/reply", self.token, {"pass": True})[0], 404)
        self.b.__exit__()
        with Bridge(load(self.path), self.b.server_type) as new:
            saved = call(new.base + "/v1/turns/" + turn["id"], new.token)[1]
            self.assertEqual(saved["status"], "answered")
            self.assertEqual(saved["history"], turn["history"])


    def test_timeout_and_late_reply(self):
        self.bot["timeout_direct_s"] = 0.1
        chat(self.b, "timeout")
        (event,) = self.calls
        for text in ("late", "replacement"):
            self.assertEqual(call(event["reply_url"], self.token, {"text": text})[0], 409)
        turn = self.b.store.get(event["turn_id"])
        self.assertEqual((turn["reply"], turn["status"]), ("late", "timeout"))

    def test_delivery_failure(self):
        for message, count, fallback, expected in (
            ("fail", 1, "Couldn't reach", ("error", "400")),
            ("retry", 2, "didn't answer in time", ("timeout", "unconfirmed: 400")),
        ):
            self.calls.clear()
            result = chat(self.b, message)[1]
            self.assertIn(fallback, result["choices"][0]["message"]["content"])
            self.assertEqual(len(self.calls), count)
            turn = self.b.store.get(self.calls[0]["turn_id"])
            self.assertEqual((turn["status"], turn["delivery"]), expected)

    def create(self, kind="direct"):
        return self.b.store.create("dev", kind, [], "hello", [], None, "pending")

    def test_restart_expires_pending_only_on_serve(self):
        key = self.create()
        self.assertEqual(command("status", "--config", self.path)["counts"], {"pending": 1})
        self.b.__exit__()
        with Bridge(load(self.path), self.b.server_type) as new:
            self.assertEqual(new.store.get(key)["status"], "timeout")
            self.assertEqual(new.store.reply(key, "late"), 409)

    def test_disconnect_expires_waiter(self):
        key = self.create()
        heartbeat = Mock(side_effect=BrokenPipeError)
        payload = {"turn_id": key, "kind": "direct"}
        with patch.object(self.b, "deliver"), self.assertRaises(BrokenPipeError):
            self.b.dispatch(self.bot, b"secret", payload, heartbeat)
        heartbeat.assert_called_once()
        self.assertNotIn(key, self.b.waiters)
        self.assertEqual(self.b.store.get(key)["status"], "timeout")
        self.assertEqual(self.b.store.reply(key, "late"), 409)

    def test_handler_stops_on_failed_keepalive(self):
        handler = Mock(bridge=self.b, info={})
        handler.wfile.write.side_effect = [None, BrokenPipeError]
        data = {"messages": [{"role": "user", "content": "hold"}], "stream": True}
        with patch.object(self.b, "deliver"):
            Handler.complete(handler, "dev", self.bot, data)
        self.assertEqual(handler.wfile.write.call_count, 2)
        handler.wfile.write.assert_called_with(b": keepalive\n\n")
        self.assertEqual(self.b.store.get(handler.info["turn_id"])["status"], "timeout")

    def test_handler_stops_on_nonstream_eof(self):
        connection = Mock(spec=socket.socket)
        connection.recv.return_value = b""
        handler = Mock(bridge=self.b, info={}, connection=connection)
        data = {"messages": [{"role": "user", "content": "hold"}]}
        with (
            patch.object(self.b, "deliver"),
            patch("conduit_dev_bridge.server.selectors.DefaultSelector"),
        ):
            from conduit_dev_bridge.server import selectors
            selectors.DefaultSelector.return_value.__enter__.return_value.select.return_value = [connection]
            Handler.complete(handler, "dev", self.bot, data)
        connection.recv.assert_called_once_with(1, socket.MSG_PEEK)
        handler.send_json.assert_not_called()
        self.assertEqual(self.b.store.get(handler.info["turn_id"])["status"], "timeout")

    def test_serve_umask(self):
        args = Mock(cmd="serve", config=self.path)
        with (
            patch.object(cli.os, "umask") as mask,
            patch.object(cli.signal, "signal"),
            patch.object(cli, "Bridge", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            cli.run(args)
        mask.assert_called_once_with(0o077)

    def test_competing_replies(self):
        key = self.create()
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(lambda text: self.b.store.reply(key, text), "abcd"))
        self.assertEqual(sorted(codes), [200, 409, 409, 409])

    def test_empty_and_pass(self):
        for kind, body, expected in (
            ("group", {"text": " "}, "(pass)"),
            ("direct", {"text": ""}, "…"),
            ("direct", {"pass": True}, "(pass)"),
        ):
            key = self.create(kind)
            url = self.base + "/v1/turns/" + key + "/reply"
            self.assertEqual(call(url, self.token, body)[0], 200)
            self.assertEqual(self.b.store.get(key)["reply"], expected)

    def test_option_like_random_id(self):
        with patch("conduit_dev_bridge.store.secrets.token_urlsafe", return_value="-abc"):
            key = self.create()
        self.assertEqual(command("turn", key, "--config", self.path)["id"], key)

    def test_cli(self):
        cfg = json.loads(self.path.read_text())
        cfg["listen"] = [self.base.removeprefix("http://")]
        self.path.write_text(json.dumps(cfg))
        key = self.create()
        with patch.dict(os.environ, CDB_CONFIG=str(self.path)):
            for args in (["health"], ["reply", key, "--pass"]):
                with (
                    patch.object(sys, "argv", [str(BIN), *args, "--json"]),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    self.assertEqual(cli.main(), 0)
                    self.assertTrue(json.loads(output.getvalue())["ok"])
            self.assertEqual(command("turn", key)["reply"], "(pass)")
            self.assertEqual(
                command("turns", "--bot", "dev", "--limit", "1", "--status", "answered")[0]["id"],
                key,
            )
            self.assertEqual(command("turns", "--bot", "absent"), [])
            status = command("status")
            self.assertEqual(status["counts"], {"answered": 1})
            self.assertTrue(status["bots"]["dev"]["secret_present"])
            self.assertNotIn(self.token.decode(), str(status))

    def test_malformed_and_logging(self):
        with redirect_stderr(io.StringIO()) as logs:
            for body in ({}, {"messages": [1]}, {"messages": [], "stream": "yes"}):
                self.assertEqual(call(self.base + "/v1/chat/completions", self.api, body)[0], 400)
            chat(self.b, "private message")
        for value in (self.token.decode(), self.api.decode(), "private message", "Authorization"):
            self.assertNotIn(value, logs.getvalue())
