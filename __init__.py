"""Hermes SDK entry point. Standalone installations need no Hermes imports."""

from argparse import Namespace

from hermes_sdk import CliArgument, CliResult, Plugin

from .conduit_dev_bridge import cli

plugin = Plugin()


def declare(command):
    arguments = tuple(CliArgument(name, **opts) for name, opts in cli.arguments(command))

    @plugin.cli_command(f"conduit-bridge {command}", arguments=arguments)
    def handle(ctx, args):
        return CliResult(*cli.execute(Namespace(cmd=command, **args), ctx.services))


for command in cli.COMMANDS:
    declare(command)
