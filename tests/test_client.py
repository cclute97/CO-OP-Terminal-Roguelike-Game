"""Client checks: command-line arguments, DNS failure, screens, commands.

These cover the Sprint 3 requirements that are about the client itself,
and vectors K1 to K5 (ai_prompts.md section 5.8) for rejoining.  The
blueprint's STATE_UPDATE and STATE_RESUME samples are the screens to draw.
"""

import contextlib
import io
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import client  # noqa: E402
from protocol import encode, parse_message, read_lines  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
from test_protocol import combat_update, sample  # noqa: E402


def run(function, *args):
    """Call something that may exit.  Returns (exit status, output)."""
    out = io.StringIO()
    status = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            function(*args)
        except SystemExit as stop:
            status = stop.code
    return status, out.getvalue()


def view(role="P1"):
    start = sample("GAME_START")["payload"]
    state = combat_update()["payload"]
    alias = state["players"][role]["alias"]
    partner = state["players"][ui.other(role)]["alias"]
    return ui.View(alias, role, partner, start["classes"], state)


class ArgumentTests(unittest.TestCase):

    def test_client_requires_host_and_port(self):
        args = client.parse_args(["-i", "server.clute.edu", "-p", "8080"])
        self.assertEqual((args.host, args.port), ("server.clute.edu", 8080))
        for argv in ([], ["-i", "localhost"], ["-p", "8080"],
                     ["-i", "", "-p", "8080"]):
            status, text = run(client.parse_args, argv)
            self.assertEqual(status, 2)
            self.assertIn("usage:", text)
            self.assertIn("example: python3 client.py", text)

    def test_server_requires_port(self):
        self.assertEqual(server.parse_args(["-p", "8080"]).port, 8080)
        status, text = run(server.parse_args, [])
        self.assertEqual(status, 2)
        self.assertIn("example: python3 server.py -p 8080", text)

    def test_port_range_is_1024_to_65535(self):
        for good in ("1024", "65535"):
            self.assertEqual(server.parse_args(["-p", good]).port, int(good))
        for bad in ("1023", "65536", "0", "-5", "80.5", "http", ""):
            for parse, argv in ((server.parse_args, ["-p", bad]),
                                (client.parse_args, ["-i", "h", "-p", bad])):
                status, text = run(parse, argv)
                self.assertEqual(status, 2, bad)
                self.assertIn("1024 to 65535", text)

    def test_help_exits_cleanly(self):
        for parse in (client.parse_args, server.parse_args):
            status, text = run(parse, ["-h"])
            self.assertEqual(status, 0)
            self.assertIn("-p PORT", text)


class DnsTests(unittest.TestCase):

    def test_hostname_is_resolved_by_dns(self):
        self.assertEqual(client.resolve("localhost"), "127.0.0.1")
        with mock.patch.object(socket, "gethostbyname",
                               return_value="192.168.20.100") as lookup:
            self.assertEqual(client.resolve("server.clute.edu"),
                             "192.168.20.100")
        lookup.assert_called_once_with("server.clute.edu")

    def test_dns_failure_exits_1_with_advice_and_no_traceback(self):
        for error in (socket.gaierror(11001, "getaddrinfo failed"),
                      UnicodeError("label empty or too long")):
            with mock.patch.object(socket, "gethostbyname",
                                   side_effect=error):
                status, text = run(client.resolve, "server.clute.edu")
            self.assertEqual(status, 1)
            self.assertEqual(text.splitlines(), [
                "[ERROR] Unable to resolve DNS hostname 'server.clute.edu'.",
                "Please check your Cisco router DNS configuration "
                "('ip dns server' / 'ip host') or verify domain spelling."])

    def test_refused_connection_exits_1(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()                           # nothing listens here now
        status, text = run(client.connect, "127.0.0.1", "localhost", port)
        self.assertEqual(status, 1)
        self.assertIn("[ERROR] Cannot connect to localhost", text)


class ScreenTests(unittest.TestCase):

    def test_turn_status_for_both_players(self):
        mine = "\n".join(ui.screen(view("P1")))
        theirs = "\n".join(ui.screen(view("P2")))
        self.assertIn(">>> YOUR TURN <<<", mine)
        self.assertNotIn("YOUR TURN", theirs)
        self.assertIn("Waiting for Player 1 (Alice)...", theirs)
        for text in (mine, theirs):             # the shared score
            self.assertIn("FLOOR 3 of 10", text)
            self.assertIn("Alice (Warrior)", text)
            self.assertIn(" 8/10", text)
            self.assertIn("Goblin", text)
            self.assertIn("14/20", text)
            self.assertIn("Bob casts Firebolt on Goblin for 6 damage.", text)
            self.assertLessEqual(max(map(len, text.splitlines())), 79)

    def test_lobby_and_game_start(self):
        waiting = "\n".join(ui.lobby(ui.View("Alice", "P1")))
        self.assertIn("Waiting for Player 2 to join...", waiting)
        start = "\n".join(ui.game_start(view("P2")))
        self.assertIn("you are Player 2 (Bob). Your partner is Alice.", start)
        self.assertIn("1) Warrior", start)

    def test_game_over_summary(self):
        text = "\n".join(ui.game_over(view(), sample("GAME_OVER")["payload"]))
        self.assertIn("GAME OVER - VICTORY!", text)
        self.assertIn("Final score: reached floor 10 of 10", text)
        self.assertIn("Bob (Mage)", text)

    def test_bar(self):
        self.assertEqual(ui.bar(0, 10), "[----------]")
        self.assertEqual(ui.bar(1, 45), "[#---------]")
        self.assertEqual(ui.bar(10, 10), "[##########]")


class CommandTests(unittest.TestCase):

    def sent(self, text, role="P1"):
        kind, msg_type, payload = ui.interpret(text, view(role))
        self.assertEqual((kind, msg_type), ("send", "MOVE"))
        return payload

    def test_ability_with_and_without_target(self):
        self.assertEqual(self.sent("1 2"), {
            "action": "USE_ABILITY", "ability_id": "strike",
            "target_id": "e2"})
        self.assertEqual(self.sent("2"), {
            "action": "USE_ABILITY", "ability_id": "cleave"})
        self.assertEqual(self.sent("2 1", "P2"), {
            "action": "USE_ABILITY", "ability_id": "mend",
            "target_id": "P1"})
        for text, role in (("1", "P1"), ("2", "P2"), ("7", "P1"),
                           ("1 9", "P1"), ("dance", "P1"), ("use", "P1"),
                           ("equip 1", "P2")):
            with self.assertRaises(ui.BadCommand):
                ui.interpret(text, view(role))

    def test_single_living_enemy_needs_no_target(self):
        one = view()
        one.state["enemies"][1]["hp"] = 0
        self.assertEqual(ui.interpret("1", one)[2]["target_id"], "e1")

    def test_items(self):
        self.assertEqual(self.sent("use 1"), {
            "action": "USE_ITEM", "item_id": "i2"})
        self.assertEqual(self.sent("unequip 1"), {
            "action": "UNEQUIP", "slot": "PRIMARY_WEAPON"})
        self.assertEqual(self.sent("unequip 2", "P2"), {
            "action": "UNEQUIP", "slot": "BODY_ARMOR"})

    def test_paths_options_and_classes(self):
        path = view()
        path.state.update(phase="PATH", enemies=None, paths=[
            {"path_id": 0, "label": "A", "kind": "COMBAT"},
            {"path_id": 5, "label": "B", "kind": "EVENT"}])
        self.assertEqual(ui.interpret("2", path)[2], {
            "action": "CHOOSE_PATH", "path_id": 5})
        self.assertIn("2) B (event)", "\n".join(ui.screen(path)))
        event = view()
        event.state.update(phase="EVENT", enemies=None, event={
            "event_id": "c", "title": "T", "text": "X", "options": [
                {"option_id": "open", "label": "Open"}]})
        self.assertEqual(ui.interpret("1", event)[2], {
            "action": "CHOOSE_OPTION", "option_id": "open"})
        start = view()
        start.state = None
        self.assertEqual(ui.interpret("2", start), (
            "send", "PICK_CLASS", {"class_id": "MAGE"}))

    def test_local_commands_send_nothing(self):
        self.assertEqual(ui.interpret("quit", view()), ("quit",))
        for text in ("help", "inv", "stats", ""):
            self.assertEqual(ui.interpret(text, view())[0], "show")
        with self.assertRaises(ui.BadCommand):
            ui.interpret("1", ui.View("Alice"))     # before GAME_START


class FakeServer:
    """One localhost connection: reads CONNECT, sends GAME_START, then
    records every message type until EOF ("EOF") or a reset ("RST")."""

    def __init__(self):
        self.lsock = socket.create_server(("127.0.0.1", 0))
        self.port = self.lsock.getsockname()[1]
        self.received, self.end = [], None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        conn, _ = self.lsock.accept()
        with conn:
            lines = read_lines(conn)
            try:
                self.received.append(parse_message(next(lines)).msg_type)
                conn.sendall(encode("GAME_START",
                                    sample("GAME_START")["payload"]))
                for line in lines:
                    self.received.append(parse_message(line).msg_type)
                self.end = "EOF"
            except (ConnectionResetError, ConnectionAbortedError):
                self.end = "RST"
        self.lsock.close()


class FakeSocket:
    """recv() returns b"" or raises ``error``."""

    def __init__(self, error=None):
        self.error = error

    def recv(self, _size):
        if self.error:
            raise self.error
        return b""


class RejoinTests(unittest.TestCase):

    def play(self, typed):
        """Run client.main against a FakeServer.  ``typed`` is what the
        player types once GAME_START is on screen, or KeyboardInterrupt."""
        fake = FakeServer()
        out = io.StringIO()

        def keyboard():
            deadline = time.time() + 5
            while "GAME START" not in out.getvalue():
                if time.time() > deadline:
                    raise AssertionError("GAME_START was never shown")
                time.sleep(0.01)
            if typed is KeyboardInterrupt:
                raise KeyboardInterrupt
            return typed
        with (mock.patch("builtins.input", keyboard),
              contextlib.redirect_stdout(out)):
            status = client.main(["-i", "127.0.0.1", "-p", str(fake.port),
                                  "-n", "Bob"])
        fake.thread.join(5)
        return status, out.getvalue(), fake

    def test_K1_state_resume_as_the_first_message(self):
        me = client.Client(None, "Bob")
        payload = sample("STATE_RESUME")["payload"]
        _, text = run(me.on_message, "STATE_RESUME", payload)
        self.assertEqual((me.view.role, me.view.partner),
                         ("P2", "Alice"))
        self.assertEqual(me.view.classes, payload["classes"])
        self.assertEqual(me.view.state, payload["state"])
        self.assertIn("GAME RESUMED - you are Player 2 (Bob). Your partner "
                      "is Alice.", text)
        self.assertIn("1) Warrior", text)
        self.assertIn("Alice rejoined the game.", text)
        self.assertIn(">>> Choose your class: type its number. <<<", text)
        self.assertEqual(ui.interpret("2", me.view), (
            "send", "PICK_CLASS", {"class_id": "MAGE"}))

    def test_K2_ctrl_c_resets_the_connection_and_keeps_the_seat(self):
        status, text, fake = self.play(KeyboardInterrupt)
        self.assertEqual(fake.received, ["CONNECT"])    # no DISCONNECT
        self.assertEqual(fake.end, "RST")
        self.assertEqual(status, 130)
        self.assertIn("run the client again with the same name (-n Bob) "
                      "within 60 seconds", text)

    def test_K3_quit_sends_disconnect_then_fin(self):
        status, text, fake = self.play("quit")
        self.assertEqual(fake.received, ["CONNECT", "DISCONNECT"])
        self.assertEqual(fake.end, "EOF")
        self.assertEqual(status, 0)
        self.assertIn("You left the game.", text)

    def test_K4_paused_status_instead_of_your_turn(self):
        paused = view("P1")
        self.assertEqual(paused.state["active_player"], "P1")
        paused.state["players"]["P2"]["connected"] = False
        text = "\n".join(ui.screen(paused))
        self.assertNotIn("YOUR TURN", text)
        self.assertIn("Bob lost connection. The game is paused", text)
        self.assertLessEqual(max(map(len, text.splitlines())), 79)

    def test_K5_lost_connection_prints_how_to_rejoin(self):
        for error in (None, ConnectionResetError("reset")):
            me = client.Client(FakeSocket(error), "Alice")
            me.view = view("P1")
            _, text = run(me.receive_loop)
            self.assertTrue(me.failed)
            self.assertIn("[ERROR] The connection to the server was lost.",
                          text)
            self.assertIn("run the client again with the same name "
                          "(-n Alice) within 60 seconds", text)


if __name__ == "__main__":
    unittest.main()
