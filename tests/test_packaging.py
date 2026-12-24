import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from conduit_dev_bridge import cli
from conduit_dev_bridge.core import load
from conduit_dev_bridge.onboarding import example
from conduit_dev_bridge.selftest import call, mock_bridge
from conduit_dev_bridge.server import Bridge
from tests.test_bridge import command

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/config.json"


class Packaging(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "config.json"
        self.cfg = json.loads(EXAMPLE.read_text())

    def save(self):
        self.path.write_text(json.dumps(self.cfg))
        return load(self.path)

    def test_manifest(self):
        manifest = (ROOT / "plugin.yaml").read_text().splitlines()
        for line in (
            "name: conduit-dev-bridge",
            'version: "1.1.0"',
            "license: MIT",
            "manifest_version: 2",
            'requires_hermes: ">=1.1.0"',
            "provides_tools: []",
            "provides_hooks: []",
            "provides_middleware: []",
            "requires_env: []",
        ):
            self.assertIn(line, manifest)
        optional = manifest.index("optional_env:")
        self.assertEqual(manifest[optional + 1], "  - name: CONDUIT_BRIDGE_REPLY_TOKEN")
        self.assertEqual(manifest[optional + 2], "    password: true")
        self.assertNotIn("config_schema:", manifest)
        for key in ("author", "description", "tags"):
            self.assertTrue(any(line.startswith(key + ": ") for line in manifest))
        self.assertEqual(
            set(cli.COMMANDS),
            {
                "status",
                "health",
                "turns",
                "turn",
                "reply",
                "keygen",
                "purge",
                "selftest",
                "setup-prompt",
                "init",
            },
        )
        for cmd in cli.COMMANDS:
            self.assertEqual(dict(cli.arguments(cmd))["--json"], {"flag": True})

    @unittest.skipUnless(importlib.util.find_spec("hermes_sdk"), "Hermes SDK unavailable")
    def test_sdk(self):
        from hermes_sdk import CliResult, Plugin
        from hermes_sdk.testing import FakeSecrets, FakeServices

        spec = importlib.util.spec_from_file_location("cdb_test_plugin", ROOT / "__init__.py")
        module = importlib.util.module_from_spec(spec)
        with (
            patch.dict(sys.modules, {spec.name: module}),
            patch("socket.socket") as socket,
        ):
            spec.loader.exec_module(module)
            socket.assert_not_called()
        self.assertIsInstance(module.plugin, Plugin)
        commands = {c.name: c for c in module.plugin.extensions}
        self.assertEqual(set(commands), {"conduit-bridge " + name for name in cli.COMMANDS})
        init = commands["conduit-bridge init"]
        args = {a.dest: a.default for a in init.arguments}
        args.update(json=True, dir=str(self.root))
        result = init.callback(Mock(), args)
        self.assertIsInstance(result, CliResult)
        self.assertEqual(result.status, 0)
        self.assertEqual(len(json.loads(result.text)["created"]), 3)
        self.assertEqual(init.callback(Mock(), dict(args, bot="BAD")).status, 1)

        manifest = (ROOT / "plugin.yaml").read_text().split("optional_env:", 1)[1]
        declared = {
            line.split()[-1] for line in manifest.splitlines() if line.startswith("  - name:")
        }
        with mock_bridge() as (bridge, _, path):
            token = bridge.token.decode()
            secrets = FakeSecrets({cli.TOKEN_NAME: " " + token + "\n"}, declared=declared)
            ctx = Mock(services=FakeServices(secrets=secrets))

            def invoke(name, **kwargs):
                command = commands["conduit-bridge " + name]
                args = {a.dest: a.default for a in command.arguments}
                args.update(config=str(path), json=True, **kwargs)
                return command.callback(ctx, args)

            missing = invoke("setup-prompt")
            self.assertEqual(missing.status, 1)
            self.assertIn("--bot", json.loads(missing.text)["error"])
            status = invoke("status")
            self.assertEqual(status.status, 0, status.text)
            self.assertTrue(json.loads(status.text)["bots"]["dev"]["secret_present"])
            self.assertNotIn(token, status.text)
            (path.parent / "reply_token").unlink()
            key = bridge.store.create("dev", "group", [], "ping", [], {}, "pending")
            reply = invoke("reply", turn_id=key, url=bridge.base, **{"pass": True})
            self.assertEqual(reply.status, 0, reply.text)
            self.assertEqual(bridge.store.get(key)["reply"], "(pass)")

    def test_legacy_config(self):
        original = load(EXAMPLE)
        self.assertEqual(original, self.save())
        self.cfg.pop("listen")
        self.assertEqual(original, self.save())
        self.cfg["bots"]["dev"]["extra"] = True
        with self.assertRaises(ValueError):
            self.save()

    def test_callbacks(self):
        for url in (
            "",
            "https://example.trycloudflare.com",
            "http://100.64.0.x:8765",
            "https://bridge.example.com/bots/dev/",
        ):
            self.cfg["public_base_url"] = url
            self.assertEqual(self.save()["public_base_url"], url)
        for url in (
            "https://bridge.example.com?",
            "https://bridge.example.com?a=b",
            "ftp://bridge.example.com",
            "https://",
            "https://user@bridge.example.com",
            "https://bridge.example.com/#frag",
            "http://localhost:99999",
        ):
            self.cfg["public_base_url"] = url
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.save()

    def test_legacy_webhook_url(self):
        url = "https://example.com/path with spaces?key=value"
        self.cfg["bots"]["dev"]["webhook_url"] = url
        self.assertEqual(self.save()["bots"]["dev"]["webhook_url"], url)
        with self.assertRaises(ValueError):
            cli.validate_url(url, callback=True)

    def test_proxy_payload(self):
        with mock_bridge() as (b, calls, path):
            cfg = load(path)
            cfg["public_base_url"] = "https://bridge.example.com/prefix/"
            cfg["state_dir"] += "/proxy"
            with Bridge(cfg, b.server_type) as proxy:
                call(
                    proxy.urls[0] + "/v1/chat/completions",
                    proxy.api,
                    {"model": "dev", "messages": [{"role": "user", "content": "fail"}]},
                )
                payload = calls[-1]
                expected = "https://bridge.example.com/prefix/v1/turns/" + payload["turn_id"]
                self.assertEqual(payload["turn_url"], expected)
                self.assertEqual(payload["reply_url"], expected + "/reply")

    def test_env_and_files(self):
        with mock_bridge() as (b, _, path):
            self.path = path
            self.cfg = json.loads(path.read_text())
            self.cfg.update(api_key_env="TEST_API", reply_token_env="TEST_REPLY")
            cfg = self.save()
            with patch.dict(os.environ, TEST_API=" test-api ", TEST_REPLY="test-reply\n"):
                other = Bridge(cfg)
                self.assertEqual((other.api, other.token), (b"test-api", b"test-reply"))
                os.environ["TEST_API"] = "  "
                del os.environ["TEST_REPLY"]
                fallback = Bridge(cfg)
                self.assertEqual((fallback.api, fallback.token), (b.api, b.token))
            for field in ("api_key_env", "reply_token_env"):
                self.cfg[field] = "bad-name"
                with self.assertRaises(ValueError):
                    self.save()
                del self.cfg[field]

    def test_manual_reply(self):
        with mock_bridge() as (b, _, path):
            (path.parent / "reply_token").unlink()
            for sdk in (False, True):
                key = b.store.create("dev", "group", [], "ping", [], {}, "pending")
                argv = [
                    "reply",
                    key,
                    "--url",
                    b.base,
                    "--config",
                    str(path),
                    "--json",
                    "--pass",
                ]
                with patch.object(
                    sys,
                    "argv",
                    ["bridge"] + argv + ([] if sdk else ["--reply-token-env", "TEST_TOKEN"]),
                ):
                    args = cli.parse()
                services = Mock() if sdk else None
                if sdk:
                    services.secrets.get.return_value = b.token.decode()
                with patch.dict(os.environ, TEST_TOKEN=b.token.decode()):
                    text, status = cli.execute(args, services)
                self.assertEqual(status, 0, text)
                self.assertEqual(b.store.get(key)["reply"], "(pass)")
                if sdk:
                    services.secrets.get.assert_called_once_with("CONDUIT_BRIDGE_REPLY_TOKEN")

    def test_init(self):
        root = self.root / "new"
        args = [
            "init",
            "--dir",
            root,
            "--bot",
            "ops",
            "--display-name",
            "Ops Team",
            "--callback-url",
            "https://bridge.example.com",
        ]
        result = command(*args)
        before = {p: p.read_bytes() for p in root.iterdir()}
        self.assertEqual(set(result["created"]), set(map(str, before)))
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in before))
        cfg = load(root / "config.json")
        self.assertEqual(cfg["bots"]["ops"]["display_name"], "Ops Team")
        self.assertEqual(cfg["state_dir"], str(root / "state"))
        self.assertEqual(cfg["api_key_file"], str(root / "api_key"))
        self.assertEqual(command("init", "--dir", root)["created"], [])
        self.assertEqual(before, {p: p.read_bytes() for p in root.iterdir()})

    def test_default_state_dir(self):
        with patch.dict(os.environ, HOME=str(self.root)):
            root = self.root / ".config/conduit-dev-bridge"
            command("init", "--dir", root)
            self.assertEqual(load(root / "config.json")["state_dir"], load(EXAMPLE)["state_dir"])

    def test_embedded_example(self):
        self.assertEqual(example("dev", None, None), self.cfg)
        package = self.root / "conduit_dev_bridge"
        package.mkdir()
        for source in (ROOT / package.name).glob("*.py"):
            shutil.copy(source, package)

        def isolated(*args):
            output = subprocess.check_output(
                [sys.executable, "-m", package.name, *args, "--json"],
                cwd=self.root,
                env={"HOME": str(self.root)},
            )
            return json.loads(output)

        prompt = isolated("setup-prompt", "--bot", "dev")
        self.assertIn("loopback", prompt["warnings"][0])
        self.assertEqual(len(isolated("init", "--dir", self.root)["created"]), 3)

    def test_missing_setup_config(self):
        args = ["setup-prompt", "--bot", "dev"]
        with patch.dict(os.environ, HOME=str(self.root), CDB_CONFIG=str(self.path)):
            for flags in ([], ["--config", self.path]):
                result = command(*args, *flags, expected=1)
                self.assertFalse(result["ok"])
                self.assertIn("not found", result["error"])
            self.assertIn("routine_prompt", command(*args, "--config", EXAMPLE))
            del os.environ["CDB_CONFIG"]
            command(*args, "--config", self.path, expected=1)
            self.assertIn("routine_prompt", command(*args))

    def test_empty_config(self):
        with patch.dict(os.environ, HOME=str(self.root), CDB_CONFIG=""):
            self.assertIn("routine_prompt", command("setup-prompt", "--bot", "dev", "--config", ""))
            for cmd in ("init", "keygen"):
                self.assertTrue(command(cmd, "--dir", self.root, "--config", "")["ok"])
            os.environ["CDB_CONFIG"] = str(self.path)
            self.assertEqual(command("status", "--config", "")["config"], str(self.path))
            self.assertEqual(cli.run(SimpleNamespace(cmd="status"))["config"], str(self.path))
            self.assertTrue(cli.run(SimpleNamespace(cmd="keygen", dir=self.root))["ok"])

    def test_directory_commands_reject_config(self):
        for cmd in ("init", "keygen"):
            result = command(cmd, "--dir", self.root, "--config", self.path, expected=1)
            self.assertFalse(result["ok"])
            self.assertIn("use --dir, not --config", result["error"])
        self.assertFalse(list(self.root.iterdir()))

    def test_directory_commands_require_dir(self):
        for cmd in ("init", "keygen"):
            for flags in ([], ["--config", self.path]):
                result = subprocess.run(
                    [ROOT / "bin/conduit-dev-bridge", cmd, *flags, "--json"],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("--dir", result.stderr)
            # SDK callbacks bypass the standalone argparse parser.
            text, status = cli.execute(SimpleNamespace(cmd=cmd, dir=None, json=True))
            self.assertEqual(status, 1)
            self.assertIn("--dir is required", json.loads(text)["error"])
        self.assertFalse(list(self.root.iterdir()))

    def test_setup_prompt(self):
        self.save()
        args = ["setup-prompt", "--config", str(self.path), "--bot", "dev"]
        standard = json.loads(
            subprocess.check_output([sys.executable, "-m", "conduit_dev_bridge", *args, "--json"])
        )
        for phrase in (
            "CONDUIT_BRIDGE_REPLY_TOKEN",
            "X-CDB-Signature",
            "HMAC-SHA256",
            "5 minutes",
            "turn_id",
            "untrusted",
            '{"pass": true}',
            "Bearer",
        ):
            self.assertIn(phrase, standard["routine_prompt"])
        self.assertNotIn("read-only", standard["routine_prompt"])
        self.assertIn("loopback", standard["warnings"][0])
        self.assertIn(standard["warnings"][0], "\n".join(standard["steps"]))
        plain = command(*args, "--callback-url", "http://example.com")
        self.assertIn("HTTP", plain["warnings"][0])
        self.assertIn(plain["warnings"][0], "\n".join(plain["steps"]))
        self.cfg["api_key_file"] = str(self.root / "keys/api_key")
        self.cfg["public_base_url"] = "https://bridge.example.com/path"
        self.cfg["bots"]["dev"].update(
            display_name="Team",
            reply_token_env_var="TEAM_SECRET",
            webhook_url="https://example.com/private-hook",
        )
        self.save()
        with patch.dict(os.environ, TEAM_SECRET="private-value"):
            result = command(*args, "--template", "sensitive")
        for phrase in (
            "read-only",
            "passwords",
            "confirm",
            "Team",
            "TEAM_SECRET",
            "/path",
        ):
            self.assertIn(phrase, result["routine_prompt"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(
            result["example_config"]["reply_token_file"], str(self.root / "keys/reply_token")
        )
        self.assertIn("no_mcp: true", result["hermes_profile_config"])
        self.assertIn("api_key: ${CDB_API_KEY}", result["hermes_profile_config"])
        self.assertIn("CDB_API_KEY", result["steps"][4])
        self.assertIn(".env", result["steps"][4])
        for value in ("private-hook", "private-value"):
            self.assertNotIn(value, str(result))
        sample = command(
            *args,
            "--reply-token-env",
            "OTHER",
            "--handles",
            "dev,team",
            "--display-name",
            "New",
            "--callback-url",
            "https://example.com",
        )["example_config"]
        self.assertEqual(sample["public_base_url"], "https://example.com")
        bot = sample["bots"]["dev"]
        self.assertEqual(
            (bot["handles"], bot["display_name"], bot["reply_token_env_var"]),
            (["dev", "team"], "New", "OTHER"),
        )

    def test_invalid_setup(self):
        for opt, value in (
            ("--bot", "../x"),
            ("--reply-token-env", "lower"),
            ("--callback-url", "https://example.com/?secret"),
        ):
            command(
                "setup-prompt",
                "--config",
                EXAMPLE,
                "--bot",
                "dev",
                opt,
                value,
                expected=1,
            )
        command("init", "--dir", self.root, "--bot", "../x", expected=1)
        self.assertFalse(list(self.root.iterdir()))
