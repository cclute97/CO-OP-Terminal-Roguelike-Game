"""Protocol vectors F, S, P, Q and D from ai_prompts.md section 5.

One test per vector, named after its ID.  Samples and tables are read from
sprint_1_protocol.md when the tests run, so the code and the document
cannot drift apart unnoticed.
"""

import copy
import json
import os
import re
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import protocol  # noqa: E402
from protocol import (  # noqa: E402
    ERROR_REASONS, MAX_LINE, MESSAGE_TYPES, MOVE_ACTIONS, SLOTS, STAT_KEYS,
    FramingError, Message, ProtocolError, encode, parse_message, read_lines)

M1 = (b'{"msg_type":"MOVE","timestamp":1727000100,'
      b'"payload":{"action":"EQUIP","item_id":"i3"}}')
M2 = (b'{"msg_type":"MOVE","timestamp":1727000101,'
      b'"payload":{"action":"EQUIP","item_id":"i4"}}')
M3 = (b'{"msg_type":"MOVE","timestamp":1727000102,"payload":'
      b'{"action":"USE_ABILITY","ability_id":"firebolt","target_id":"e1"}}')
STREAM = M1 + b"\n" + M2 + b"\n" + M3 + b"\n"

with open(os.path.join(ROOT, "sprint_1_protocol.md"), encoding="utf-8",
          newline="") as handle:
    BLUEPRINT = handle.read().replace("\r\n", "\n")


class FakeSocket:
    """recv() returns each chunk, then b"" once.  A later call fails."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.eof_seen = False

    def recv(self, _size):
        if self.chunks:
            return self.chunks.pop(0)
        if self.eof_seen:
            raise AssertionError("recv() called again after EOF")
        self.eof_seen = True
        return b""


def split(data, size):
    return [data[i:i + size] for i in range(0, len(data), size)]


def section(number):
    """The text of one top-level section of the blueprint."""
    match = re.search(rf"^## {number}\. .*?(?=^## |\Z)", BLUEPRINT,
                      re.S | re.M)
    return match.group(0)


def first_column(text):
    """The back-quoted names in the first column of a markdown table."""
    return tuple(re.findall(r"^\| `([A-Za-z_]+)` \|", text, re.M))


def blueprint_samples():
    """Every single-message JSON sample in the blueprint, as dicts."""
    samples = []
    for kind, body in re.findall(r"```(json|text)\n(.*?)```", BLUEPRINT,
                                 re.S):
        if kind == "json":
            candidates = [body]
        else:
            candidates = [line[:-2] if line.endswith("\\n") else line
                          for line in body.splitlines()]
        for text in candidates:
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict) and "msg_type" in data:
                samples.append(data)
    return samples


SAMPLES = blueprint_samples()


def sample(msg_type, index=0):
    found = [s for s in SAMPLES if s["msg_type"] == msg_type]
    return copy.deepcopy(found[index])


def combat_update():
    """The combat STATE_UPDATE sample of section 4.6."""
    return sample("STATE_UPDATE")


def parse(data):
    return parse_message(json.dumps(data).encode("utf-8"))


class FramingTests(unittest.TestCase):

    def test_F1_three_messages_in_three_uneven_chunks(self):
        chunks = [STREAM[:127], STREAM[127:204], STREAM[204:]]
        self.assertEqual([len(c) for c in chunks], [127, 77, 89])
        self.assertEqual(list(read_lines(FakeSocket(chunks))), [M1, M2, M3])

    def test_F2_one_chunk(self):
        self.assertEqual(len(STREAM), 293)
        self.assertEqual(list(read_lines(FakeSocket([STREAM]))),
                         [M1, M2, M3])

    def test_F3_one_byte_per_recv(self):
        self.assertEqual(list(read_lines(FakeSocket(split(STREAM, 1)))),
                         [M1, M2, M3])

    def test_F4_empty_lines_are_ignored(self):
        chunks = [b"\n", b"  \r\n", b"\n"]
        self.assertEqual(list(read_lines(FakeSocket(chunks))), [])

    def test_F5_partial_line_at_eof_is_discarded(self):
        chunks = [M1 + b"\n", M2[:40]]
        self.assertEqual(list(read_lines(FakeSocket(chunks))), [M1])

    def test_F6_carriage_return_stays(self):
        self.assertEqual(list(read_lines(FakeSocket([b'{"a":1}\r\n']))),
                         [b'{"a":1}\r'])

    def test_F7_exact_max_line(self):
        line = b"x" * MAX_LINE
        chunks = split(line + b"\n", 4096)
        self.assertEqual(list(read_lines(FakeSocket(chunks))), [line])

    def test_F8_one_byte_over_max_line(self):
        chunks = split(b"x" * (MAX_LINE + 1) + b"\n", 4096)
        with self.assertRaises(FramingError):
            list(read_lines(FakeSocket(chunks)))

    def test_F9_no_newline_within_limit(self):
        with self.assertRaises(FramingError):
            list(read_lines(FakeSocket(split(b"x" * 70000, 4096))))

    def test_F10_eof_ends_the_loop(self):
        sock = FakeSocket([M1 + b"\n"])
        self.assertEqual(list(read_lines(sock)), [M1])
        self.assertTrue(sock.eof_seen)


class SerializationTests(unittest.TestCase):

    def test_S1_pick_class(self):
        self.assertEqual(
            encode("PICK_CLASS", {"class_id": "WARRIOR"}, 1727000010),
            b'{"msg_type":"PICK_CLASS","timestamp":1727000010,'
            b'"payload":{"class_id":"WARRIOR"}}\n')

    def test_S2_move_equals_m1(self):
        self.assertEqual(
            encode("MOVE", {"action": "EQUIP", "item_id": "i3"}, 1727000100),
            M1 + b"\n")

    def test_S3_empty_payload(self):
        self.assertEqual(
            encode("DISCONNECT", {}, 1727000600),
            b'{"msg_type":"DISCONNECT","timestamp":1727000600,'
            b'"payload":{}}\n')

    def test_S4_newline_and_non_ascii_are_escaped(self):
        detail = "a\nb é"
        data = encode("ERROR", {"reason": "MALFORMED", "detail": detail,
                                "fatal": False}, 1727000125)
        self.assertTrue(data.isascii())
        self.assertEqual(data.count(b"\n"), 1)
        self.assertTrue(data.endswith(b"\n"))
        self.assertEqual(json.loads(data)["payload"]["detail"], detail)

    def test_S5_unknown_type(self):
        with self.assertRaises(ValueError):
            encode("HELLO", {}, 1)

    def test_S6_payload_not_a_dict(self):
        with self.assertRaises(ValueError):
            encode("MOVE", [], 1)

    def test_S7_default_timestamp(self):
        stamp = json.loads(encode("CONNECT", {"alias": "Alice"}))["timestamp"]
        self.assertIs(type(stamp), int)
        self.assertLessEqual(abs(stamp - int(time.time())), 5)

    def test_S8_every_blueprint_sample_round_trips(self):
        self.assertEqual(len(SAMPLES), 20)
        for data in SAMPLES:
            line = encode(data["msg_type"], data["payload"],
                          data["timestamp"])
            self.assertEqual(
                parse_message(line[:-1]),
                Message(data["msg_type"], data["timestamp"],
                        data["payload"]))


class ServerInputTests(unittest.TestCase):
    """Vectors P1 to P26: messages the server receives."""

    def accepted(self, line):
        result = parse_message(line)
        self.assertIsInstance(result, Message, result)
        return result

    def rejected(self, line):
        result = parse_message(line)
        self.assertEqual((type(result), result.reason, result.fatal),
                         (ProtocolError, "MALFORMED", False))

    def test_P1_connect(self):
        result = self.accepted(b'{"msg_type":"CONNECT","timestamp":'
                               b'1727000000,"payload":{"alias":"Alice"}}')
        self.assertEqual(result.payload, {"alias": "Alice"})

    def test_P2_no_target_id(self):
        self.accepted(b'{"msg_type":"MOVE","timestamp":1727000106,"payload":'
                      b'{"action":"USE_ABILITY","ability_id":"cleave"}}')

    def test_P3_extra_keys_are_ignored(self):
        self.accepted(b'{"msg_type":"CONNECT","timestamp":1,"payload":'
                      b'{"alias":"Alice","x":1},"player_id":"P2"}')

    def test_P4_trailing_carriage_return(self):
        self.accepted(b'{"msg_type":"DISCONNECT","timestamp":1,'
                      b'"payload":{}}\r')

    def test_P5_not_json(self):
        self.rejected(b"not json")

    def test_P6_not_utf8(self):
        self.rejected(b"\xff\xfe")

    def test_P7_not_an_object(self):
        self.rejected(b"[1,2,3]")

    def test_P8_no_payload(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1}')

    def test_P9_unknown_msg_type(self):
        self.rejected(b'{"msg_type":"HELLO","timestamp":1,"payload":{}}')

    def test_P10_lower_case_msg_type(self):
        self.rejected(b'{"msg_type":"connect","timestamp":1,'
                      b'"payload":{"alias":"Alice"}}')

    def test_P11_timestamp_string(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":"1",'
                      b'"payload":{"alias":"Alice"}}')

    def test_P12_timestamp_boolean(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":true,'
                      b'"payload":{"alias":"Alice"}}')

    def test_P13_timestamp_float(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1.5,'
                      b'"payload":{"alias":"Alice"}}')

    def test_P14_payload_not_an_object(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1,"payload":[]}')

    def test_P15_alias_with_space(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1,'
                      b'"payload":{"alias":"Al ice"}}')

    def test_P16_alias_too_long(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1,'
                      b'"payload":{"alias":"AAAAAAAAAAAAAAAAA"}}')

    def test_P17_alias_missing(self):
        self.rejected(b'{"msg_type":"CONNECT","timestamp":1,"payload":{}}')

    def test_P18_class_id_missing(self):
        self.rejected(b'{"msg_type":"PICK_CLASS","timestamp":1,"payload":{}}')

    def test_P19_unknown_action(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"ATTACK","target_id":"e1"}}')

    def test_P20_path_id_string(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"CHOOSE_PATH","path_id":"1"}}')

    def test_P21_path_id_boolean(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"CHOOSE_PATH","path_id":true}}')

    def test_P22_ability_id_missing(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"USE_ABILITY"}}')

    def test_P23_target_id_int(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":{"action":'
                      b'"USE_ABILITY","ability_id":"firebolt","target_id":3}}')

    def test_P24_unknown_slot(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"UNEQUIP","slot":"WEAPON"}}')

    def test_P25_item_id_int(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":'
                      b'{"action":"EQUIP","item_id":5}}')

    def test_P26_action_missing(self):
        self.rejected(b'{"msg_type":"MOVE","timestamp":1,"payload":{}}')

    def test_parser_never_raises_on_hostile_input(self):
        for line in (b"[" * 100000, b"NaN", b"1" * 5000, b"", b"null",
                     b'{"msg_type":"MOVE","timestamp":1,"payload":null}'):
            self.rejected(line)


class ClientInputTests(unittest.TestCase):
    """Vectors Q1 to Q17: messages the client receives."""

    def rejected(self, data):
        result = parse(data)
        self.assertEqual((type(result), result.reason),
                         (ProtocolError, "MALFORMED"))

    def test_Q1_every_server_sample_is_accepted(self):
        kinds = set()
        for data in SAMPLES:
            if data["msg_type"] in ("LOBBY_WAIT", "GAME_START",
                                    "STATE_UPDATE", "ERROR", "GAME_OVER",
                                    "STATE_RESUME"):
                self.assertIsInstance(parse(data), Message)
                kinds.add(data["msg_type"])
        self.assertEqual(len(kinds), 6)

    def test_Q2_unknown_phase(self):
        data = combat_update()
        data["payload"]["phase"] = "LOBBY"
        self.rejected(data)

    def test_Q3_unknown_active_player(self):
        data = combat_update()
        data["payload"]["active_player"] = "P3"
        self.rejected(data)

    def test_Q4_turn_order_with_one_entry(self):
        data = combat_update()
        data["payload"]["turn_order"] = ["P2"]
        self.rejected(data)

    def test_Q5_equipment_slot_missing(self):
        data = combat_update()
        del data["payload"]["players"]["P1"]["equipment"]["AMULET"]
        self.rejected(data)

    def test_Q6_stat_above_range(self):
        data = combat_update()
        data["payload"]["players"]["P1"]["base_stats"]["phys_str"] = 11
        self.rejected(data)

    def test_Q7_max_hp_below_range(self):
        data = combat_update()
        data["payload"]["players"]["P1"]["base_stats"]["max_hp"] = 9
        self.rejected(data)

    def test_Q8_max_mp_above_range(self):
        data = combat_update()
        data["payload"]["players"]["P2"]["base_stats"]["max_mp"] = 101
        self.rejected(data)

    def test_Q9_item_without_min_phys_str(self):
        data = combat_update()
        del data["payload"]["players"]["P1"]["inventory"][0]["min_phys_str"]
        self.rejected(data)

    def test_Q10_enemy_without_stats(self):
        data = combat_update()
        del data["payload"]["enemies"][0]["stats"]
        self.rejected(data)

    def test_Q11_unknown_ability_target(self):
        data = combat_update()
        data["payload"]["players"]["P1"]["abilities"][0]["target"] = (
            "EVERYONE")
        self.rejected(data)

    def test_Q12_player_missing(self):
        data = combat_update()
        del data["payload"]["players"]["P2"]
        self.rejected(data)

    def test_Q13_unknown_outcome(self):
        data = sample("GAME_OVER")
        data["payload"]["outcome"] = "DRAW"
        self.rejected(data)

    def test_Q14_unknown_error_reason(self):
        data = sample("ERROR")
        data["payload"]["reason"] = "TIMEOUT"
        self.rejected(data)

    def test_Q15_connected_missing_or_not_a_boolean(self):
        data = combat_update()
        del data["payload"]["players"]["P1"]["connected"]
        self.rejected(data)
        data = combat_update()
        data["payload"]["players"]["P1"]["connected"] = 1
        self.rejected(data)

    def test_Q16_resume_state_is_checked_like_a_state_update(self):
        data = sample("STATE_RESUME")
        data["payload"]["state"]["phase"] = "LOBBY"
        self.rejected(data)

    def test_Q17_resume_without_classes(self):
        data = sample("STATE_RESUME")
        del data["payload"]["classes"]
        self.rejected(data)


class SchemaDriftTests(unittest.TestCase):
    """Vectors D1 to D7: the constants equal the blueprint tables."""

    def test_D1_message_types(self):
        self.assertEqual(first_column(section(1).split("Typical session")[0]),
                         MESSAGE_TYPES)

    def test_D2_move_actions(self):
        table = section(4).split("| `action` | Allowed in phase")[1]
        self.assertEqual(first_column(table.split("\n\n")[0]), MOVE_ACTIONS)

    def test_D3_error_reasons(self):
        table = section(5).split("| `reason` | Meaning")[1]
        self.assertEqual(first_column(table), ERROR_REASONS)

    def test_D4_slots(self):
        line = re.search(r"^\*\*Slot:\*\*.*$", BLUEPRINT, re.M).group(0)
        self.assertEqual(tuple(re.findall(r'`"([A-Z_]+)"`', line)), SLOTS)

    def test_D5_stat_keys(self):
        table = section(3).split("**Stats:**")[1].split("**Item**")[0]
        self.assertEqual(first_column(table), STAT_KEYS)

    def test_D6_max_line(self):
        number = re.search(r"\| `MAX_LINE` \| (\d+) bytes", section(7))
        self.assertEqual(int(number.group(1)), MAX_LINE)

    def test_D7_alias_rule(self):
        row = re.search(r"^\| Alias \| (.*) \|$", section(7), re.M).group(1)
        self.assertEqual(
            row, "1 to 16 characters from `A-Z`, `a-z`, `0-9`, `_`")
        good = "Az09_" + "a" * 11
        for alias, valid in ((good, True), (good + "a", False)):
            result = parse({"msg_type": "CONNECT", "timestamp": 1,
                            "payload": {"alias": alias}})
            self.assertEqual(isinstance(result, Message), valid)

    def test_constants_agree_with_each_other(self):
        self.assertEqual(set(protocol.PAYLOAD_SCHEMAS), set(MESSAGE_TYPES))
        self.assertEqual(set(protocol.MOVE_SCHEMAS), set(MOVE_ACTIONS))


if __name__ == "__main__":
    unittest.main()
