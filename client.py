"""Game client for the two-player cooperative dungeon game.

Usage:  python3 client.py -i <server hostname or IP> -p <port>

The main thread reads what the player types and sends it.  A receiver
thread reads the server's messages with the framing of protocol.py and
redraws the screen.  The client holds no game logic: the server decides
everything and this program only shows its STATE_UPDATE snapshots.

"quit" ends the run for both players.  Ctrl+C resets the connection
instead, so the server keeps the seat and the player can rejoin by running
the client again with the same name (sprint_1_protocol.md section 6.5).
"""

import socket
import struct
import sys
import threading

from cli import HelpfulParser, port_number
from protocol import (ALIAS_RE, GRACE_PERIOD, FramingError, encode,
                      parse_message, read_lines)
import ui

# struct linger: two C ints on Linux and macOS, two u_shorts on Windows.
LINGER_FORMAT = "HH" if sys.platform == "win32" else "ii"

CONNECT_TIMEOUT = 10.0              # seconds to wait for the TCP handshake


def resolve(hostname):
    """Resolve the server name with DNS, or exit(1) with clear advice."""
    try:
        return socket.gethostbyname(hostname)
    except (socket.gaierror, UnicodeError):     # UnicodeError: a name that
        print(f"[ERROR] Unable to resolve DNS hostname "    # cannot be valid
              f"'{hostname}'.")
        print("Please check your Cisco router DNS configuration "
              "('ip dns server' / 'ip host') or verify domain spelling.")
        sys.exit(1)


def connect(address, hostname, port):
    """Open the TCP connection, or exit(1) with a readable reason."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(CONNECT_TIMEOUT)
    try:
        sock.connect((address, port))
    except ConnectionRefusedError:
        reason = "the connection was refused. Is the server running?"
    except TimeoutError:
        reason = "no answer (timed out). Check the address and the network."
    except OSError as error:
        reason = f"{error}."
    else:
        sock.settimeout(None)       # a turn may take minutes
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock
    sock.close()
    print(f"[ERROR] Cannot connect to {hostname} ({address}) port {port}: "
          f"{reason}")
    sys.exit(1)


def ask_alias(alias):
    """Return a valid alias, asking until the player types one."""
    while alias is None or not ALIAS_RE.fullmatch(alias):
        if alias is not None:
            print("Use 1 to 16 letters, digits or underscores.")
        try:
            alias = input("Your name: ").strip()
        except EOFError:
            sys.exit(1)
    return alias


class Client:
    """One connection to the server and the screen that shows it."""

    def __init__(self, sock, alias):
        self.sock = sock
        self.view = ui.View(alias)
        self.lock = threading.Lock()    # guards view, flags and the screen
        self.finished = False           # no more messages will be sent
        self.failed = False             # the connection was lost

    def show(self, lines):              # lock held
        if lines:
            print("\n".join(lines), flush=True)

    def send_message(self, msg_type, payload):
        """Send one framed message.  Only the main thread sends."""
        try:
            self.sock.sendall(encode(msg_type, payload))
        except OSError:
            self.lost("the connection to the server was lost.")

    def lost(self, reason):
        with self.lock:
            if not self.finished:
                self.finished = self.failed = True
                lines = [f"[ERROR] {reason[0].upper()}{reason[1:]}"]
                if self.view.classes is not None:     # a run has a seat
                    lines.append(self.rejoin_hint())
                self.show(lines + [" Press Enter to exit."])

    def rejoin_hint(self):
        return (f" To rejoin, run the client again with the same name "
                f"(-n {self.view.alias}) within {GRACE_PERIOD} seconds.")

    def abort(self):
        """Ctrl+C: reset the connection, so the server keeps the seat."""
        with self.lock:
            playing = not self.finished
            seated = playing and self.view.classes is not None
            self.finished = True
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                 struct.pack(LINGER_FORMAT, 1, 0))
            self.sock.shutdown(socket.SHUT_RD)  # wakes the receiver on Linux
        except OSError:
            pass
        self.sock.close()                       # zero linger: RST, not FIN
        if playing:
            print("\nYou dropped out of the game.")
        if seated:
            print(self.rejoin_hint())

    # ---------------------------------------------------- receiver thread

    def receive_loop(self):
        """Read messages until the server closes the connection."""
        try:
            for line in read_lines(self.sock):
                message = parse_message(line)
                if message.is_error:
                    self.lost(f"the server sent a message this client does "
                              f"not understand ({message.detail})")
                    return
                self.on_message(message.msg_type, message.payload)
        except FramingError:
            self.lost("the server sent a message that is too long.")
        except OSError:                 # reset, aborted, timed out...
            pass
        self.lost("the connection to the server was lost.")

    def on_message(self, msg_type, payload):
        """Update the view from one server message and redraw."""
        view = self.view
        with self.lock:
            if msg_type == "LOBBY_WAIT":
                view.role = payload["role"]
                self.show(ui.lobby(view))
            elif msg_type == "GAME_START":
                view.role = payload["role"]
                view.partner = payload["partner_alias"]
                view.classes = payload["classes"]
                self.show(ui.game_start(view))
            elif msg_type == "STATE_RESUME":
                view.role = payload["role"]
                view.partner = payload["partner_alias"]
                view.classes = payload["classes"]
                view.state = payload["state"]
                self.show(ui.resumed(view))
            elif msg_type == "STATE_UPDATE":
                view.state = payload    # a full snapshot replaces the old one
                self.show(ui.screen(view))
            elif msg_type == "ERROR":
                self.finished = self.finished or payload["fatal"]
                self.show(ui.error(payload))
            elif msg_type == "GAME_OVER":
                self.finished = True    # send nothing more (blueprint 6.4)
                self.show(ui.game_over(view, payload))

    # -------------------------------------------------------- main thread

    def input_loop(self):
        """Read commands until the game ends or the player quits."""
        echo = not sys.stdin.isatty()   # show piped input in a captured log
        while True:
            try:
                text = input()
            except EOFError:
                text = "quit"
            with self.lock:
                if self.finished:
                    return
                if echo:
                    self.show([f"> {text}"])
                try:
                    action = ui.interpret(text, self.view)
                except ui.BadCommand as problem:
                    action = ("show", [f" {problem}"])
                if action[0] == "show":
                    self.show(action[1])
                    continue
                self.finished = action[0] == "quit"
            if action[0] == "quit":
                self.leave()
                return
            self.send_message(action[1], action[2])

    def leave(self):
        """Graceful termination (blueprint 6.1): DISCONNECT, then FIN."""
        self.send_message("DISCONNECT", {})
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        print("You left the game.")


def parse_args(argv=None):
    parser = HelpfulParser(
        description="Client for the two-player cooperative dungeon game.",
        epilog="example: python3 client.py -i server.clute.edu -p 8080")
    parser.add_argument("-i", "--host", required=True, metavar="HOST",
                        help="server DNS hostname or IP address, required")
    parser.add_argument("-p", "--port", type=port_number, required=True,
                        help="server TCP port (1024-65535), required")
    parser.add_argument("-n", "--name", default=None,
                        help="your player name: 1-16 letters, digits or "
                             "underscores (asked for if omitted)")
    args = parser.parse_args(argv)
    if not args.host.strip():
        parser.error("argument -i/--host: the hostname is empty")
    return args


def main(argv=None):
    args = parse_args(argv)
    address = resolve(args.host)            # DNS first: fail early and clearly
    alias = ask_alias(args.name)            # before connecting: the server
    sock = connect(address, args.host, args.port)   # expects CONNECT at once
    print(f"Connected to {args.host} ({address}) port {args.port}.")
    client = Client(sock, alias)
    client.send_message("CONNECT", {"alias": alias})
    receiver = threading.Thread(target=client.receive_loop, daemon=True)
    receiver.start()
    try:
        client.input_loop()
    except KeyboardInterrupt:               # Ctrl+C: drop out, keep the seat
        client.abort()
        return 130
    receiver.join(timeout=2.0)              # let the server's FIN arrive
    sock.close()
    return 1 if client.failed else 0


if __name__ == "__main__":
    sys.exit(main())
