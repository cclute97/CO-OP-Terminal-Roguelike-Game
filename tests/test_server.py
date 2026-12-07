"""Connection lifecycle vectors C1 to C18 (ai_prompts.md section 5.7) and
end-to-end checks of the real server over localhost sockets (the
verification plan in sprint_2_concurrency.md section 9).
"""

import json
import os
import queue
import socket
import struct
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client import LINGER_FORMAT  # noqa: E402
import fsm  # noqa: E402
import protocol  # noqa: E402
import server  # noqa: E402
from protocol import Message, encode, parse_message, read_lines  # noqa: E402
from test_protocol import M1, M2, M3, STREAM  # noqa: E402


class FakeSocket:
    """recv() plays back chunks (an exception is raised), then b"" once."""

    def __init__(self, chunks=()):
        self.chunks = list(chunks)
        self.eof_seen = False
        self.closed = False
        self.timeout = "unset"

    def recv(self, _size):
        if self.chunks:
            chunk = self.chunks.pop(0)
            if isinstance(chunk, BaseException):
                raise chunk
            return chunk
        if self.eof_seen:
            raise AssertionError("recv() called again after EOF")
        self.eof_seen = True
        return b""

    def settimeout(self, value):
        self.timeout = value

    def close(self):
        self.closed = True


class SendOnly:
    """The socket given to writer_loop: it has sendall() and nothing else."""

    def __init__(self, error=None):
        self.sent = []
        self.error = error

    def sendall(self, data):
        if self.error:
            raise self.error
        self.sent.append(data)


class WriterStub:
    def __init__(self, alive=False):
        self.alive = alive
        self.joined = []

    def join(self, timeout=None):
        self.joined.append(timeout)

    def is_alive(self):
        return self.alive


class Player(server.Conn):
    """A connection whose kill() only counts its calls."""

    def __init__(self, sock=None, alive=False):
        super().__init__(sock or FakeSocket())
        self.writer = WriterStub(alive)
        self.kills = 0

    def kill(self):
        self.kills += 1


def queued(player):
    items = []
    while True:
        try:
            items.append(player.outq.get_nowait())
        except queue.Empty:
            return items


class ServerTestCase(unittest.TestCase):

    def setUp(self):
        server.session = fsm.new_session(seed=1)
        fsm.listening(server.session)
        server.seats.clear()
        server.unseated.clear()
        server.notes.clear()
        self.assertFalse(server.state_lock.locked())

    def patch(self, name, replacement):
        patcher = mock.patch.object(server, name, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self):
        """Replace handle_line and on_disconnect with recording stubs."""
        self.lines, self.causes = [], []
        self.patch("handle_line", lambda p, line: self.lines.append(line))
        self.patch("on_disconnect",
                   lambda p, cause: self.causes.append((p, cause)))


class LifecycleTests(ServerTestCase):

    def ended(self, player, cause):
        """The connection was reported once, CLOSE queued, socket closed."""
        self.assertEqual(self.causes, [(player, cause)])
        self.assertIs(queued(player)[-1], server.CLOSE)
        self.assertTrue(player.sock.closed)

    def test_C1_three_lines_then_eof(self):
        self.record()
        player = Player(FakeSocket([STREAM]))
        server.serve_client(player.sock, player)
        self.assertEqual(self.lines, [M1, M2, M3])
        self.ended(player, "EOF")

    def test_C2_connection_reset(self):
        self.record()
        for error in (ConnectionResetError(), ConnectionAbortedError()):
            self.causes.clear()
            player = Player(FakeSocket([error]))
            server.serve_client(player.sock, player)
            self.ended(player, "RST")

    def test_C3_broken_pipe(self):
        self.record()
        player = Player(FakeSocket([BrokenPipeError()]))
        server.serve_client(player.sock, player)
        self.ended(player, "BROKEN_PIPE")

    def test_C4_timeout(self):
        self.record()
        player = Player(FakeSocket([TimeoutError()]))
        server.serve_client(player.sock, player)
        self.ended(player, "TIMEOUT")

    def test_C5_line_too_long(self):
        self.record()
        chunks = [b"x" * 4096] * 17 + [b"x" * 368]
        self.assertEqual(sum(map(len, chunks)), 70000)
        player = Player(FakeSocket(chunks))
        server.serve_client(player.sock, player)
        self.assertEqual(self.causes, [(player, "FRAMING")])
        error, close = queued(player)
        self.assertEqual(json.loads(error)["payload"], {
            "reason": "MALFORMED", "detail": "Message too long.",
            "fatal": True})
        self.assertIs(close, server.CLOSE)
        self.assertTrue(player.sock.closed)

    def test_C6_disconnect_message_then_eof(self):
        calls = []
        self.patch("fsm_disconnect", lambda p, cause: calls.append(cause))
        player = Player(FakeSocket([encode("DISCONNECT", {}, 1)]))
        server.register_unseated(player)
        server.serve_client(player.sock, player)
        self.assertEqual(calls, ["DISCONNECT"])
        self.assertTrue(player.departed)
        self.assertIn(server.CLOSE, queued(player))
        self.assertEqual(server.unseated, set())
        self.assertFalse(server.state_lock.locked())

    def test_C7_send_failure_is_charged_to_the_recipient(self):
        self.record()
        for error in (BrokenPipeError(), OSError("unreachable")):
            self.causes.clear()
            player = Player(SendOnly(error))
            server.send_to(player, "DISCONNECT", {}, 1)
            server.writer_loop(player)
            self.assertEqual(self.causes, [(player, "SEND_FAILED")])
            self.assertEqual(player.kills, 1)

    def test_C8_writer_sends_one_framed_message(self):
        self.record()
        player = Player(SendOnly())
        server.send_to(player, "DISCONNECT", {}, 1727000600)
        player.outq.put_nowait(server.CLOSE)
        server.writer_loop(player)
        self.assertEqual(player.sock.sent, [
            b'{"msg_type":"DISCONNECT","timestamp":1727000600,'
            b'"payload":{}}\n'])
        self.assertEqual(self.causes, [])

    def test_C9_immediate_eof(self):
        self.record()
        player = Player(FakeSocket([]))
        server.serve_client(player.sock, player)
        self.assertEqual(self.lines, [])
        self.ended(player, "EOF")

    def test_C10_full_queue_is_backpressure(self):
        self.record()
        player = Player(FakeSocket([]))
        for _ in range(server.MAX_OUTQ):
            server.send_to(player, "DISCONNECT", {}, 1)
        self.assertEqual((player.cause, player.kills), (None, 0))
        server.send_to(player, "DISCONNECT", {}, 1)     # must not block
        self.assertEqual((player.cause, player.kills), ("BACKPRESSURE", 1))
        self.assertEqual(self.causes, [])
        server.serve_client(player.sock, player)
        self.assertEqual(self.causes, [(player, "BACKPRESSURE")])

    def test_C11_close_waits_for_the_writer(self):
        for alive, kills in ((False, 0), (True, 1)):
            player = Player(alive=alive)
            server.send_to(player, "DISCONNECT", {}, 1)
            server.close_connection(player)
            message, close = queued(player)
            self.assertTrue(message.endswith(b"\n"))
            self.assertIs(close, server.CLOSE)
            self.assertEqual(player.writer.joined, [server.CLOSE_GRACE])
            self.assertTrue(player.sock.closed)
            self.assertEqual(player.kills, kills)

    def test_C12_unexpected_exception_in_a_handler(self):
        self.record()

        def broken(_player, _line):
            raise ZeroDivisionError("bug")
        self.patch("handle_line", broken)
        player = Player(FakeSocket([M1 + b"\n"]))
        with self.assertRaises(ZeroDivisionError):
            server.serve_client(player.sock, player)
        self.ended(player, "ERROR")

    def test_C13_parse_outside_the_lock_handle_inside(self):
        seen = []
        message = Message("PICK_CLASS", 1, {"class_id": "MAGE"})

        def parse(_line):
            seen.append(("parse", server.state_lock.locked()))
            return message

        def handle(_session, event):
            seen.append(("fsm", server.state_lock.locked()))
            if event.sender.peer == "raise":
                raise ZeroDivisionError("bug")
            return fsm.Result()
        self.patch("parse_message", parse)
        self.patch("fsm_handle", handle)
        player = Player()
        server.handle_line(player, b"line")
        self.assertEqual(seen, [("parse", False), ("fsm", True)])
        self.assertFalse(server.state_lock.locked())
        player.peer = "raise"
        with self.assertRaises(ZeroDivisionError):
            server.handle_line(player, b"line")
        self.assertFalse(server.state_lock.locked())
        seen.clear()
        player.departed = True
        server.handle_line(player, b"line")
        self.assertEqual(seen, [("parse", False)])

    def test_C14_one_timestamp_and_the_seat_is_recorded(self):
        locked = []
        real_send = server.send_to

        def send(player, *args):
            locked.append(server.state_lock.locked())
            real_send(player, *args)
        wait = {"role": "P1", "players_connected": 1, "players_needed": 2}
        outcome = fsm.Result([("P1", "LOBBY_WAIT", wait),
                              ("P2", "LOBBY_WAIT", wait),
                              ("P1", "DISCONNECT", {})], seated="P1")
        self.patch("send_to", send)
        self.patch("fsm_handle", lambda _session, _event: outcome)
        self.patch("parse_message", lambda _line: Message(
            "CONNECT", 1, {"alias": "Alice"}))
        sender, partner = Player(), Player()
        sender.sock.settimeout(server.UNSEATED_TIMEOUT)
        server.register_unseated(sender)
        server.seats["P2"] = partner
        with mock.patch("time.time", side_effect=[100.2, 250.9, 399.0]):
            server.handle_line(sender, b"line")
        mine = [json.loads(data) for data in queued(sender)]
        theirs = [json.loads(data) for data in queued(partner)]
        self.assertEqual([m["msg_type"] for m in mine],
                         ["LOBBY_WAIT", "DISCONNECT"])
        self.assertEqual([m["msg_type"] for m in theirs], ["LOBBY_WAIT"])
        self.assertEqual({m["timestamp"] for m in mine + theirs}, {100})
        self.assertEqual(locked, [True, True, True])
        self.assertEqual(sender.seat, "P1")
        self.assertIs(server.seats["P1"], sender)
        self.assertEqual(server.unseated, set())
        self.assertIsNone(sender.sock.timeout)

    def test_C15_other_socket_error(self):
        self.record()
        player = Player(FakeSocket([OSError("host unreachable")]))
        server.serve_client(player.sock, player)
        self.ended(player, "OS_ERROR")

    def test_C16_close_even_if_reporting_raises(self):
        def broken(_player, _cause):
            raise ZeroDivisionError("bug")
        self.patch("on_disconnect", broken)
        player = Player(FakeSocket([]))
        with self.assertRaises(ZeroDivisionError):
            server.serve_client(player.sock, player)
        self.assertIs(queued(player)[-1], server.CLOSE)
        self.assertTrue(player.sock.closed)

    def test_departure_is_handled_once_and_frees_the_seat(self):
        player = Player()
        server.register_unseated(player)
        server.handle_line(player, encode("CONNECT", {"alias": "Alice"}, 1))
        self.assertIs(server.seats["P1"], player)
        server.on_disconnect(player, "EOF")
        server.on_disconnect(player, "RST")
        self.assertEqual(server.seats, {})
        self.assertEqual(queued(player).count(server.CLOSE), 1)
        self.assertIsNone(server.session.players["P1"])

    def test_C17_grace_check_runs_under_the_lock(self):
        seen, result = [], fsm.Result()

        def handle(_session, event):
            seen.append(("fsm", server.state_lock.locked(), event))
            return result

        def apply(outcome, sender):
            seen.append(("apply", server.state_lock.locked(),
                         outcome is result, sender))
        self.patch("fsm_handle", handle)
        self.patch("apply_outcome", apply)
        self.patch("show", lambda lines: seen.append(
            ("show", server.state_lock.locked())))
        with mock.patch("time.monotonic", return_value=123.5):
            server.check_grace()
        self.assertEqual(seen, [
            ("fsm", True, fsm.Event(None, fsm.GraceCheck(123.5))),
            ("apply", True, True, None), ("show", False)])

        class Listener:                 # accept() always times out
            passes = 0

            def settimeout(self, _value):
                pass

            def accept(self):
                self.passes += 1
                if self.passes == 3:
                    server.running = False
                raise TimeoutError
        checks = []
        self.patch("check_grace", lambda: checks.append(1))
        server.running = True
        try:
            server.accept_loop(Listener())
        finally:
            server.running = True
        self.assertEqual(len(checks), 3)

    def test_C18_late_eof_from_the_old_connection_after_a_rejoin(self):
        old, bob, new = Player(), Player(), Player()
        for player, alias, class_id in ((old, "Alice", "WARRIOR"),
                                        (bob, "Bob", "MAGE")):
            server.register_unseated(player)
            server.handle_line(player, encode("CONNECT", {"alias": alias}, 1))
        for player, class_id in ((old, "WARRIOR"), (bob, "MAGE")):
            server.handle_line(player, encode("PICK_CLASS",
                                              {"class_id": class_id}, 1))
        server.on_disconnect(old, "RST")
        self.assertEqual(server.session.state, fsm.PAUSED)
        server.register_unseated(new)
        server.handle_line(new, encode("CONNECT", {"alias": "Alice"}, 1))
        self.assertIs(server.seats["P1"], new)
        calls = []
        self.patch("fsm_disconnect", lambda p, cause: calls.append(cause))
        server.on_disconnect(old, "EOF")
        self.assertEqual(calls, [])
        self.assertIs(server.seats["P1"], new)
        self.assertEqual(server.session.state, fsm.PLAYER_TURN)

    def test_malformed_line_is_answered_without_the_lock(self):
        player = Player()
        server.handle_line(player, b"not json")
        reply = parse_message(queued(player)[0][:-1])
        self.assertEqual((reply.payload["reason"], reply.payload["fatal"]),
                         ("MALFORMED", False))


class Client:
    """A scripted protocol-level client on a real localhost socket."""

    def __init__(self, port, alias=None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.lines = read_lines(self.sock)
        self.raw = []
        if alias:
            self.send("CONNECT", alias=alias)

    def send(self, msg_type, **payload):
        self.sock.sendall(encode(msg_type, payload))

    def send_slowly(self, msg_type, **payload):
        for byte in encode(msg_type, payload):
            self.sock.sendall(bytes([byte]))

    def next(self, msg_type=None):
        """The next message.  Every one must pass the client parser."""
        line = next(self.lines)
        self.raw.append(line)
        message = parse_message(line)
        if not isinstance(message, Message):
            raise AssertionError(f"server sent a bad message: {message}")
        if msg_type and message.msg_type != msg_type:
            raise AssertionError(f"expected {msg_type}, got {message}")
        return message.payload

    def reset(self):
        """Close with SO_LINGER on and a zero timeout: TCP sends RST."""
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                             struct.pack(LINGER_FORMAT, 1, 0))
        self.sock.close()

    def at_eof(self):
        try:
            return next(self.lines, None) is None
        except (ConnectionResetError, ConnectionAbortedError):
            return True

    def close(self):
        self.sock.close()


class EndToEndTests(ServerTestCase):
    """The real threads, lock and queues over localhost TCP."""

    def setUp(self):
        super().setUp()
        self.base_threads = threading.active_count()
        server.running = True
        self.lsock = server.open_listener(0, host="127.0.0.1")
        self.port = self.lsock.getsockname()[1]
        self.acceptor = threading.Thread(target=server.accept_loop,
                                         args=(self.lsock,), daemon=True)
        self.acceptor.start()
        self.clients = []
        self.logged = []
        self.patch("show", self.logged.extend)
        self.addCleanup(self.stop)

    def stop(self):
        server.running = False
        for client in self.clients:
            client.close()
        self.acceptor.join(3)
        self.lsock.close()

    def client(self, alias=None):
        self.clients.append(Client(self.port, alias))
        return self.clients[-1]

    def start_game(self):
        alice = self.client("Alice")
        self.assertEqual(alice.next("LOBBY_WAIT")["role"], "P1")
        bob = self.client("Bob")
        self.assertEqual(alice.next("GAME_START")["partner_alias"], "Bob")
        self.assertEqual(bob.next("GAME_START")["role"], "P2")
        alice.send("PICK_CLASS", class_id="WARRIOR")
        alice.next("STATE_UPDATE"), bob.next("STATE_UPDATE")
        bob.send("PICK_CLASS", class_id="MAGE")
        state = alice.next("STATE_UPDATE")
        self.assertEqual(bob.next("STATE_UPDATE"), state)
        return alice, bob, state

    def grace(self, seconds):
        patcher = mock.patch.object(protocol, "GRACE_PERIOD", seconds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def expire_grace(self):
        """Let GRACE_PERIOD pass, then run the grace check directly."""
        time.sleep(protocol.GRACE_PERIOD)
        server.check_grace()

    def wait_until(self, condition):
        deadline = time.time() + 5
        while time.time() < deadline:
            with server.state_lock:
                if condition():
                    return
            time.sleep(0.02)
        self.fail("the server never reached the expected state")

    def wait_for_log(self, text):
        """Log lines are printed just after the lock is released."""
        deadline = time.time() + 5
        while not any(text in line for line in list(self.logged)):
            if time.time() > deadline:
                self.fail(f"the server never logged '{text}'")
            time.sleep(0.02)

    def play_to_the_end(self, clients, state):
        """The active player makes the first legal choice until GAME_OVER.

        Both clients must receive the same messages in the same order.
        """
        for _ in range(2000):
            active = state["active_player"]
            clients[active].send("MOVE", **first_choice(state, active))
            while True:
                lines = [next(clients[role].lines) for role in ("P1", "P2")]
                self.assertEqual(lines[0], lines[1])
                message = parse_message(lines[0])
                if message.msg_type == "GAME_OVER":
                    return message.payload
                self.assertEqual(message.msg_type, "STATE_UPDATE")
                if message.payload["active_player"]:
                    state = message.payload
                    break
        self.fail("the run did not end")

    def wait_for_threads(self):
        deadline = time.time() + 5
        while (threading.active_count() > self.base_threads + 1
               and time.time() < deadline):
            time.sleep(0.05)
        return threading.active_count() - self.base_threads - 1

    def test_T1_two_clients_play_and_see_identical_updates(self):
        alice, bob, state = self.start_game()
        self.assertEqual((state["phase"], state["active_player"]),
                         ("PATH", "P1"))
        bob.send("MOVE", action="CHOOSE_PATH", path_id=0)   # out of turn
        error = bob.next("ERROR")
        self.assertEqual((error["reason"], error["detail"]),
                         ("OUT_OF_TURN", "It is Alice's turn."))
        alice.send("MOVE", action="EQUIP", item_id="i1")    # free action
        self.assertEqual(alice.next()["active_player"], "P1")
        bob.next("STATE_UPDATE")
        alice.send("MOVE", action="CHOOSE_PATH", path_id=99)
        self.assertEqual(alice.next("ERROR")["reason"], "INVALID_MOVE")
        alice.send("MOVE", action="CHOOSE_PATH",
                   path_id=state["paths"][0]["path_id"])
        state = alice.next("STATE_UPDATE")
        self.assertEqual(bob.next("STATE_UPDATE"), state)
        self.assertEqual(state["active_player"], "P2")
        self.assertEqual(alice.raw[-1], bob.raw[-1])    # byte-identical

    def test_T3_slow_sender_does_not_delay_the_other_client(self):
        alice = self.client()
        alice.send_slowly("CONNECT", alias="Alice")
        self.assertEqual(alice.next("LOBBY_WAIT")["role"], "P1")
        junk = self.client()
        junk.sock.sendall(b'{"msg_type":"MOVE","timestamp":1,"payl')
        bob = self.client("Bob")
        self.assertEqual(bob.next("GAME_START")["role"], "P2")
        junk.sock.sendall(b'oad":{"action":"USE_ITEM","item_id":"i1"}}\n')
        self.assertEqual(junk.next("ERROR")["reason"], "UNEXPECTED_MESSAGE")
        junk.send("CONNECT", alias="Carol")
        full = junk.next("ERROR")
        self.assertEqual((full["reason"], full["fatal"]),
                         ("SERVER_FULL", True))
        self.assertTrue(junk.at_eof())

    def test_T5_killed_peer_pauses_then_the_grace_period_runs_out(self):
        self.grace(0.2)
        alice, bob, _ = self.start_game()
        alice.send("MOVE", action="EQUIP", item_id="i1")
        alice.next("STATE_UPDATE")              # bob's copy is never read
        bob.reset()
        paused = alice.next("STATE_UPDATE")
        self.assertIs(paused["players"]["P2"]["connected"], False)
        self.expire_grace()
        over = alice.next("GAME_OVER")
        self.assertEqual((over["outcome"], over["message"]),
                         ("ABORTED", "Bob did not rejoin within 0.2 seconds."))
        self.assertTrue(alice.at_eof())
        self.wait_until(
            lambda: server.session.state == fsm.WAITING_FOR_PLAYERS)
        carol = self.client("Carol")
        self.assertEqual(carol.next("LOBBY_WAIT")["role"], "P1")

    def test_T6_threads_do_not_leak(self):
        self.grace(0.2)
        for _ in range(3):
            alice, bob, _ = self.start_game()
            alice.close()
            bob.next("STATE_UPDATE")            # the run is paused
            self.expire_grace()
            self.assertEqual(bob.next("GAME_OVER")["outcome"], "ABORTED")
            bob.close()
            self.assertEqual(self.wait_for_threads(), 0)

    def test_T7_reset_then_rejoin_within_the_grace_period(self):
        alice, bob, state = self.start_game()
        alice.reset()
        paused = bob.next("STATE_UPDATE")
        self.assertIs(paused["players"]["P1"]["connected"], False)
        self.wait_for_log("P1 left (cause RST)")
        bob.send("MOVE", action="EQUIP", item_id="i3")
        self.assertEqual(bob.next("ERROR")["reason"], "UNEXPECTED_MESSAGE")
        alice = self.client("Alice")
        mine, theirs = alice.next("STATE_RESUME"), bob.next("STATE_RESUME")
        self.assertEqual((mine["role"], theirs["role"]), ("P1", "P2"))
        self.assertEqual(mine["state"], theirs["state"])
        self.assertEqual(without_log(mine["state"]), without_log(state))
        self.assertEqual(mine["state"]["active_player"], "P1")
        over = self.play_to_the_end({"P1": alice, "P2": bob}, mine["state"])
        self.assertIn(over["outcome"], ("VICTORY", "DEFEAT"))

    def test_T8_disconnect_aborts_at_once(self):
        alice, bob, _ = self.start_game()
        alice.send("DISCONNECT")
        alice.sock.shutdown(socket.SHUT_WR)
        over = bob.next("GAME_OVER")
        self.assertEqual((over["outcome"], over["message"]),
                         ("ABORTED", "Alice left the game."))
        self.assertTrue(alice.at_eof())
        self.assertTrue(bob.at_eof())
        alice.close(), bob.close()
        carol = self.client("Carol")
        self.assertEqual(carol.next("LOBBY_WAIT")["role"], "P1")
        carol.sock.close()                      # leaves the lobby abruptly
        dave = self.client("Dave")
        self.assertEqual(dave.next("LOBBY_WAIT")["role"], "P1")

    def test_T9_both_lost_then_both_rejoin(self):
        alice, bob, state = self.start_game()
        alice.reset()
        bob.next("STATE_UPDATE")
        bob.reset()
        self.wait_until(lambda: all(
            player.status == fsm.TEMPORARILY_DISCONNECTED
            for player in server.session.players.values()))
        bob = self.client("Bob")
        first = bob.next("STATE_RESUME")
        self.assertIs(first["state"]["players"]["P1"]["connected"], False)
        bob.send("MOVE", action="EQUIP", item_id="i3")
        self.assertEqual(bob.next("ERROR")["reason"], "UNEXPECTED_MESSAGE")
        alice = self.client("Alice")
        mine, theirs = alice.next("STATE_RESUME"), bob.next("STATE_RESUME")
        self.assertEqual(mine["state"], theirs["state"])
        self.assertEqual(without_log(mine["state"]), without_log(state))
        over = self.play_to_the_end({"P1": alice, "P2": bob}, mine["state"])
        self.assertIn(over["outcome"], ("VICTORY", "DEFEAT"))

    def test_T4_simultaneous_moves_keep_one_active_player(self):
        alice, bob, state = self.start_game()
        equip = {"action": "EQUIP", "item_id": "i1"}
        unequip = {"action": "UNEQUIP", "slot": "PRIMARY_WEAPON"}
        rounds = 25                 # stays below MAX_OUTQ unread messages

        def spam(client, moves):
            for index in range(rounds):
                client.send("MOVE", **moves[index % 2])
        threads = [threading.Thread(target=spam, args=(alice,
                                                       [equip, unequip])),
                   threading.Thread(target=spam, args=(
                       bob, [{"action": "EQUIP", "item_id": "i3"}] * 2))]
        for thread in threads:
            thread.start()
        seen = {alice: [], bob: []}
        for client in (alice, bob):
            while len([m for m in seen[client]
                       if m[0] == "STATE_UPDATE"]) < rounds:
                line = next(client.lines)
                seen[client].append((parse_message(line).msg_type, line))
        for thread in threads:
            thread.join()
        updates = {c: [line for kind, line in seen[c]
                       if kind == "STATE_UPDATE"] for c in seen}
        self.assertEqual(updates[alice], updates[bob])
        for line in updates[alice]:
            self.assertEqual(parse_message(line).payload["active_player"],
                             "P1")
        for _ in range(rounds - len([m for m in seen[bob]
                                     if m[0] == "ERROR"])):
            self.assertEqual(bob.next("ERROR")["reason"], "OUT_OF_TURN")

    def test_T2_stalled_client_cannot_block_the_other(self):
        self.grace(0.2)
        alice, bob, _ = self.start_game()       # bob never reads again
        equip = {"action": "EQUIP", "item_id": "i1"}
        unequip = {"action": "UNEQUIP", "slot": "PRIMARY_WEAPON"}
        paused = False
        for index in range(20000):
            alice.send("MOVE", **(equip, unequip)[index % 2])
            message = parse_message(next(alice.lines))
            self.assertEqual(message.msg_type, "STATE_UPDATE")
            if not message.payload["players"]["P2"]["connected"]:
                paused = True
                break
        self.assertTrue(paused, "the stalled client was never dropped")
        self.wait_for_log("P2 left (cause BACKPRESSURE)")
        self.expire_grace()
        while True:                 # the reply to a move sent while paused
            message = parse_message(next(alice.lines))
            if message.msg_type != "ERROR":
                break
            self.assertEqual(message.payload["reason"], "UNEXPECTED_MESSAGE")
        self.assertEqual(message.msg_type, "GAME_OVER")
        self.assertEqual(message.payload["outcome"], "ABORTED")


def without_log(state):
    return {key: value for key, value in state.items() if key != "log"}


def first_choice(state, role):
    """The first path, option or affordable enemy-targeted ability."""
    if state["phase"] == "PATH":
        return {"action": "CHOOSE_PATH",
                "path_id": state["paths"][0]["path_id"]}
    if state["phase"] == "EVENT":
        return {"action": "CHOOSE_OPTION",
                "option_id": state["event"]["options"][0]["option_id"]}
    me = state["players"][role]
    ability = next(a for a in me["abilities"]
                   if a["target"] == "ENEMY" and a["mp_cost"] <= me["mp"])
    enemy = next(e for e in state["enemies"] if e["hp"] > 0)
    return {"action": "USE_ABILITY", "ability_id": ability["ability_id"],
            "target_id": enemy["enemy_id"]}


if __name__ == "__main__":
    unittest.main()
