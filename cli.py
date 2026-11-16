"""Command-line helpers shared by client.py and server.py."""

import argparse
import sys

MIN_PORT = 1024
MAX_PORT = 65535


class HelpfulParser(argparse.ArgumentParser):
    """On a bad command line, print the full help and then the error."""

    def error(self, message):
        self.print_help(sys.stderr)
        self.exit(2, f"\n{self.prog}: error: {message}\n")


def port_number(text):
    """argparse type for a TCP port from 1024 to 65535."""
    try:
        port = int(text)
    except ValueError:
        port = None
    if port is None or not MIN_PORT <= port <= MAX_PORT:
        raise argparse.ArgumentTypeError(
            f"'{text}' is not a valid port: use a whole number from "
            f"{MIN_PORT} to {MAX_PORT}")
    return port
