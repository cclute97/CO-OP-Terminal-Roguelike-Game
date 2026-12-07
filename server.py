"""Game server for the two-player cooperative dungeon game.

Usage:  python3 server.py -p <port>

Threads (sprint_2_concurrency.md): the main thread accepts connections, and
every connection gets a reader thread (``serve_client``) and a writer
thread (``writer_loop``).  One lock, ``state_lock``, guards the game
session, the seats and the registry of unseated connections.  A received
line is parsed outside the lock; validation, the state change and the
queuing of every resulting message then happen in one critical section.
Nothing blocks while the lock is held: sending only queues a message, and
log lines are collected under the lock and printed after it is released.

A connection lost during a run pauses it and holds the seat for
GRACE_PERIOD seconds (sprint_1_fsm.md section 6.7).  The accept loop
checks the deadlines on every pass, so no timer thread is needed.
"""

import logging
import queue
import socket
import sys
import threading
import time

from cli import HelpfulParser, port_number
import fsm
from fsm import (Departure, Event, GraceCheck, handle as fsm_handle,
                 new_session)
from protocol import FramingError, encode, parse_message, read_lines
import rules

MAX_OUTQ = 64                       # queued messages per connection
CLOSE_GRACE = 2.0                   # seconds a closing connection gets to
#                                     flush its last message
CLOSE = object()                    # sentinel: send what is queued, then close
UNSEATED_TIMEOUT = 30.0             # seconds to send a valid CONNECT
MAX_UNSEATED = 8                    # connections waiting to be seated
KEEPALIVE = (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3))
CAUSES = {                          # how each departure cause is logged
    "DISCONNECT": "the player quit (DISCONNECT message)",
    "EOF": "the client closed the connection (EOF)",
    "RST": "the connection was reset (ConnectionResetError)",
    "BROKEN_PIPE": "broken pipe (BrokenPipeError)",
    "TIMEOUT": "the connection timed out (TimeoutError)",
    "OS_ERROR": "socket error (OSError)",
    "FRAMING": "the client sent a message that is too long",
    "SEND_FAILED": "a send to the client failed",
    "BACKPRESSURE": "the client stopped reading (output queue full)",
    "ERROR": "the server hit an unexpected error",
}

state_lock = threading.Lock()       # the only lock in the program
session = new_session()             # guarded by state_lock
seats = {}                          # role -> Conn, guarded by state_lock
unseated = set()                    # not seated yet, guarded by state_lock
notes = []                          # log lines, guarded by state_lock
running = True                      # cleared to stop the accept loop
log = logging.getLogger("server")


class Conn:
    """One accepted connection: the ``player`` of the blueprint listings."""

    def __init__(self, sock, addr=("?", 0)):
        self.sock = sock
        self.peer = f"{addr[0]}:{addr[1]}"
        self.outq = queue.Queue(maxsize=MAX_OUTQ)
        self.seat = None            # None, "P1" or "P2"
        self.departed = False
        self.cause = None           # "BACKPRESSURE" once its queue was full
        self.reader = None
        self.writer = None

    @property
    def name(self):
        return self.seat or self.peer

    def kill(self):
        """Wake both threads of this connection.  Never blocks, no lock.

        shutdown() wakes a blocked recv() on Linux and close() wakes it on
        Windows, so both are called.  Errors are ignored: the socket may
        already be closed.
        """
        for end in (lambda: self.sock.shutdown(socket.SHUT_RDWR),
                    self.sock.close):
            try:
                end()
            except OSError:
                pass


# --------------------------------------------------------------------------
# Logging.  note() only remembers a line, so it is safe under the lock.
# --------------------------------------------------------------------------

def note(text):                            # lock held
    notes.append(text)


def take_notes():                          # lock held
    taken = notes[:]
    notes.clear()
    return taken


def show(lines):
    """Print log lines.  Never call this while holding state_lock."""
    for line in lines:
        log.info(line)


def summary(msg_type, payload):
    """A short description of one message for the log."""
    if msg_type == "MOVE":
        keys = ("path_id", "ability_id", "item_id", "slot", "option_id",
                "target_id")
        values = [str(payload[key]) for key in keys if key in payload]
        return f"MOVE {payload['action']} {' '.join(values)}".rstrip()
    if msg_type == "STATE_RESUME":
        state = summary("STATE_UPDATE", payload["state"])
        return f"STATE_RESUME as {payload['role']}, {state[13:]}"
    if msg_type == "STATE_UPDATE":
        active = payload["active_player"] or "nobody"
        text = (f"STATE_UPDATE phase {payload['phase']}, "
                f"floor {payload['floor']}")
        if payload["round"]:
            text += f", round {payload['round']}"
        lost = [role for role, player in payload["players"].items()
                if not player["connected"]]
        if lost:
            text += f", {' and '.join(lost)} disconnected"
        return f"{text}, active {active}"
    if msg_type == "ERROR":
        return f"ERROR {payload['reason']}: {payload['detail']}"
    if msg_type == "GAME_OVER":
        return f"GAME_OVER {payload['outcome']}: {payload['message']}"
    if msg_type in ("CONNECT", "PICK_CLASS"):
        return f"{msg_type} {' '.join(str(v) for v in payload.values())}"
    return msg_type


def note_outcome(outcome):                 # lock held
    """Log the transitions taken and every message queued."""
    numbers = fsm.take_trace(session)
    if numbers:
        taken = ", ".join(str(number) for number in numbers)
        note(f"    FSM transition(s) {taken} -> {fsm.describe(session)}")
    lines = []
    for recipient, msg_type, payload in outcome.messages:
        who = recipient if recipient in seats else "client"
        text = summary(msg_type, payload)
        if lines and lines[-1][1] == text:
            lines[-1][0].append(who)       # same message to both players
        else:
            lines.append(([who], text))
    for who, text in lines:
        note(f"    send to {', '.join(who)}: {text}")


# --------------------------------------------------------------------------
# Sending and closing (sprint_1_protocol.md section 6.4)
# --------------------------------------------------------------------------

def serve_client(sock, player):     # runs in the connection's reader thread
    """Read lines until the connection ends, then report and close it."""
    cause = "ERROR"                 # stays "ERROR" only if an unexpected
    try:                            # exception escapes
        for line in read_lines(sock):
            handle_line(player, line)
        cause = "EOF"               # the loop ended: recv() returned b""
    except (ConnectionResetError, ConnectionAbortedError):
        cause = "RST"
    except BrokenPipeError:
        cause = "BROKEN_PIPE"
    except TimeoutError:
        cause = "TIMEOUT"
    except OSError:
        cause = "OS_ERROR"          # any other socket error
    except FramingError:
        cause = "FRAMING"
        send_to(player, "ERROR", {"reason": "MALFORMED",
                                  "detail": "Message too long.",
                                  "fatal": True})
    finally:
        try:
            on_disconnect(player, player.cause or cause)
        finally:
            close_connection(player)


def send_to(player, msg_type, payload, timestamp=None):
    """Queue one message.  Never blocks; network failures never raise."""
    try:
        player.outq.put_nowait(encode(msg_type, payload, timestamp))
    except queue.Full:
        player.cause = "BACKPRESSURE"
        player.kill()


def writer_loop(player):            # runs in the connection's writer thread
    """Send queued messages in order.  The only caller of sendall()."""
    while True:
        data = player.outq.get()
        if data is CLOSE:
            break
        try:
            player.sock.sendall(data)
        except OSError:             # reset, aborted, broken pipe, timeout...
            on_disconnect(player, cause=player.cause or "SEND_FAILED")
            break
    player.kill()


def close_connection(player):
    """Let the writer flush what is queued, then close the socket."""
    try:
        player.outq.put_nowait(CLOSE)
    except queue.Full:
        player.kill()
    player.writer.join(timeout=CLOSE_GRACE)     # let the last message go out
    if player.writer.is_alive():                # stuck on a stalled peer
        player.kill()
    player.sock.close()


def request_close(conn):                   # lock held
    """The connection is finished: forget it and ask its writer to close.

    It is marked departed, so anything it still sends is ignored, and it
    leaves the seat table and the registry of unseated connections.
    """
    conn.departed = True
    unregister_unseated(conn)
    if seats.get(conn.seat) is conn:
        del seats[conn.seat]
    try:
        conn.outq.put_nowait(CLOSE)
    except queue.Full:
        conn.kill()


# --------------------------------------------------------------------------
# The pipeline for one received line (sprint_2_concurrency.md section 2)
# --------------------------------------------------------------------------

def handle_line(player, line):
    """Steps 2 to 4 outside the lock, steps 5 to 7 inside it."""
    result = parse_message(line)           # pure: touches no shared state
    if result.is_error:
        send_to(player, "ERROR", result.error_payload)
        show([f"{player.name} sent a malformed message: {result.detail}"])
        return
    with state_lock:                       # ONE critical section
        if not player.departed:            # a departed connection is ignored
            dispatch(player, result.message)
        lines = take_notes()
    show(lines)


def dispatch(player, message):             # lock held
    note(f"{player.name} sent {summary(message.msg_type, message.payload)}")
    if message.msg_type == "DISCONNECT":
        depart(player, "DISCONNECT")       # not on_disconnect: no re-entry
        return
    apply_outcome(fsm_handle(session, Event(player, message)), player)


def apply_outcome(outcome, sender):        # lock held
    """Queue the FSM's messages and close requests with one timestamp."""
    now = int(time.time())
    if outcome.seated:                     # the sender's CONNECT was accepted
        sender.seat = outcome.seated       # first, so its own reply finds it
        seats[outcome.seated] = sender
        unregister_unseated(sender)
        sender.sock.settimeout(None)       # a player may take minutes to move
        how = ("rejoins" if any(m[1] == "STATE_RESUME"
                                for m in outcome.messages) else "is seated")
        note(f"    {sender.peer} {how} as {sender.seat}")
    note_outcome(outcome)
    for recipient, msg_type, payload in outcome.messages:
        send_to(conn_for(recipient, sender), msg_type, payload, now)
    for recipient in outcome.close:
        request_close(conn_for(recipient, sender))


def conn_for(recipient, sender):           # lock held
    """"P1" and "P2" are seats; any other recipient is the sender itself."""
    if recipient in ("P1", "P2"):
        return seats[recipient]
    return sender


def fsm_disconnect(player, cause):         # lock held
    """Tell the FSM that a connection left (transitions 4, 20-22, 24, 27)."""
    departure = Departure(cause, time.monotonic())
    apply_outcome(fsm_handle(session, Event(player, departure)), player)


def check_grace():
    """End a paused run whose rejoin deadline passed (transitions 28, 21, 22).

    Called by the accept thread on every pass, never with the lock held.
    """
    with state_lock:
        check = GraceCheck(time.monotonic())
        apply_outcome(fsm_handle(session, Event(None, check)), None)
        lines = take_notes()
    show(lines)


def depart(player, cause):                 # lock held
    """Handle a departure once, however many signals report it."""
    if player.departed:
        return
    player.departed = True
    note(f"{player.name} left (cause {cause}): {CAUSES.get(cause, cause)}")
    fsm_disconnect(player, cause)
    request_close(player)


def on_disconnect(player, cause):
    """Report a departure from a reader or writer thread (lock not held)."""
    with state_lock:
        depart(player, cause)
        lines = take_notes()
    show(lines)


# --------------------------------------------------------------------------
# Accepting connections
# --------------------------------------------------------------------------

def unseated_count():                      # lock held
    return len(unseated)


def register_unseated(conn):               # lock held
    unseated.add(conn)


def unregister_unseated(conn):             # lock held
    unseated.discard(conn)


def set_options(sock):
    """TCP_NODELAY, and keepalive that finds a dead peer in about 60 s."""
    options = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
               (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)]
    for option_name, value in KEEPALIVE:
        if hasattr(socket, option_name):   # not every system has all three
            options.append((socket.IPPROTO_TCP,
                            getattr(socket, option_name), value))
    for level, option, value in options:
        try:
            sock.setsockopt(level, option, value)
        except OSError:                    # the reader will find a dead socket
            pass


def accept_loop(lsock):
    """Accept connections until ``running`` is cleared.  Never gives up."""
    lsock.settimeout(1.0)                  # notice shutdown and Ctrl+C, and
    while running:                         # run the grace check every second
        check_grace()
        try:
            sock, addr = lsock.accept()
        except TimeoutError:
            continue
        except OSError:                    # e.g. a client that reset early
            time.sleep(0.1)                # never spin, never stop accepting
            continue
        conn = Conn(sock, addr)
        with state_lock:
            too_many = unseated_count() >= MAX_UNSEATED
            if not too_many:
                register_unseated(conn)
        if too_many:
            sock.close()
            show([f"{conn.peer} refused: too many unseated connections"])
            continue
        set_options(sock)
        sock.settimeout(UNSEATED_TIMEOUT)  # removed when the player is seated
        conn.writer = threading.Thread(target=writer_loop, args=(conn,),
                                       daemon=True)
        conn.reader = threading.Thread(target=serve_client,
                                       args=(conn.sock, conn), daemon=True)
        conn.writer.start()
        conn.reader.start()
        show([f"{conn.peer} connected"])


def open_listener(port, host="0.0.0.0"):
    """Create the listening TCP socket (FSM state INIT)."""
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform != "win32":            # on Windows this would let a
        lsock.setsockopt(socket.SOL_SOCKET,    # second server steal the port
                         socket.SO_REUSEADDR, 1)
    lsock.bind((host, port))
    lsock.listen()
    return lsock


def parse_args(argv=None):
    parser = HelpfulParser(
        description="Server for the two-player cooperative dungeon game. "
                    "Listens on 0.0.0.0 and waits for two clients.",
        epilog="example: python3 server.py -p 8080")
    parser.add_argument("-p", "--port", type=port_number, required=True,
                        help="TCP port to listen on (1024-65535), required")
    parser.add_argument("--floors", type=int, default=rules.FINAL_FLOOR,
                        choices=range(1, 21), metavar="N",
                        help="depth of the boss floor, 1-20 (default: "
                             "%(default)s)")
    parser.add_argument("--seed", type=int, default=None,
                        help="make every run identical, for testing")
    return parser.parse_args(argv)


def main(argv=None):
    global session, running
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    session = new_session(seed=args.seed, floors=args.floors)
    try:
        lsock = open_listener(args.port)
    except OSError as error:
        print(f"[ERROR] Cannot listen on port {args.port}: {error}")
        print("Is another server already using this port?")
        return 1
    with state_lock:
        fsm.listening(session)             # transition 2
        numbers = fsm.take_trace(session)
    show([f"Listening on 0.0.0.0 port {args.port} (FSM transitions "
          f"{numbers[0]}, {numbers[1]} -> {session.state}). "
          f"Press Ctrl+C to stop."])
    try:
        accept_loop(lsock)
    except KeyboardInterrupt:
        pass
    finally:
        running = False
        lsock.close()
        with state_lock:
            fsm.shutdown(session)          # transition 23
        show(["Server stopped (FSM transition 23)."])
    return 0


if __name__ == "__main__":
    sys.exit(main())
