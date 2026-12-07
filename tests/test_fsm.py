"""Game-state vectors L1 to L30 from ai_prompts.md section 5.6.

The FSM is pure, so each test builds a session, feeds it events and looks
at the returned Result.  Where a vector depends on a dice roll, the rule
in rules.py is replaced by a fixed answer for that test.
"""

import copy
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fsm  # noqa: E402
import protocol  # noqa: E402
import rules  # noqa: E402
from protocol import Message, encode, parse_message  # noqa: E402

A, B, C, D = "conn-a", "conn-b", "conn-c", "conn-d"   # opaque handles


def send(session, sender, msg_type, **payload):
    return fsm.handle(session, fsm.Event(sender, Message(msg_type, 1,
                                                         payload)))


def move(session, sender, action, **keys):
    return send(session, sender, "MOVE", action=action, **keys)


def leave(session, sender, cause="EOF", now=0.0):
    return fsm.handle(session, fsm.Event(sender, fsm.Departure(cause, now)))


def grace_check(session, now):
    return fsm.handle(session, fsm.Event(None, fsm.GraceCheck(now)))


def lobby(**options):
    session = fsm.new_session(seed=7, **options)
    fsm.listening(session)
    return session


def seated(**options):
    session = lobby(**options)
    send(session, A, "CONNECT", alias="Alice")
    send(session, B, "CONNECT", alias="Bob")
    return session


def running(first="WARRIOR", second="MAGE", **options):
    """A run in phase PATH on floor 1, with P1 active."""
    session = seated(**options)
    send(session, A, "PICK_CLASS", class_id=first)
    send(session, B, "PICK_CLASS", class_id=second)
    return session


def combat(enemies=("Goblin",), **options):
    """Floor 1 combat: P1 chose the path, so the order is P2 then P1."""
    session = running(**options)
    floor = session.run[session.floor - 1]
    floor["encounters"] = {path["path_id"]: ("COMBAT", list(enemies))
                           for path in floor["paths"]}
    move(session, A, "CHOOSE_PATH", path_id=0)
    session.trace.clear()
    return session


def errors(result):
    return [(to, payload["reason"]) for to, kind, payload in result.messages
            if kind == "ERROR"]


def updates(result, role="P1"):
    return [payload for to, kind, payload in result.messages
            if kind == "STATE_UPDATE" and to == role]


def sent(result):
    return [(to, kind) for to, kind, _ in result.messages]


def without_log(state):
    return {key: value for key, value in state.items() if key != "log"}


def game_over(result):
    return [(to, payload["outcome"]) for to, kind, payload in result.messages
            if kind == "GAME_OVER"]


def fixed_rolls(test, dodge=False, target="P2", loot=None):
    """Replace the dice of rules.py with fixed answers for one test."""
    for name, value in (("dodges", dodge), ("enemy_target", target),
                        ("roll_combat_loot", loot)):
        patcher = mock.patch.object(rules, name, return_value=value)
        patcher.start()
        test.addCleanup(patcher.stop)


class LobbyTests(unittest.TestCase):

    def test_L1_first_connect_is_seated_as_p1(self):
        session = lobby()
        result = send(session, A, "CONNECT", alias="Alice")
        self.assertEqual(result.seated, "P1")
        self.assertEqual(result.messages, [("P1", "LOBBY_WAIT", {
            "role": "P1", "players_connected": 1, "players_needed": 2})])
        self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
        self.assertEqual(fsm.take_trace(session), [1, 2, 3])

    def test_L2_second_connect_starts_the_game(self):
        session = lobby()
        send(session, A, "CONNECT", alias="Alice")
        result = send(session, B, "CONNECT", alias="Bob")
        self.assertEqual(result.seated, "P2")
        self.assertEqual([(to, kind, p["role"], p["partner_alias"])
                          for to, kind, p in result.messages],
                         [("P1", "GAME_START", "P1", "Bob"),
                          ("P2", "GAME_START", "P2", "Alice")])
        self.assertEqual(result.messages[0][2]["classes"], rules.CLASSES)
        self.assertEqual(session.state, fsm.CLASS_SELECT)

    def test_L3_third_client_is_refused(self):
        session = seated()
        before = fsm.snapshot(session, [])
        result = send(session, C, "CONNECT", alias="Carol")
        self.assertEqual(result.messages, [(C, "ERROR", {
            "reason": "SERVER_FULL", "fatal": True,
            "detail": "Two players are already seated."})])
        self.assertEqual(result.close, [C])
        self.assertIsNone(result.seated)
        self.assertEqual(fsm.snapshot(session, []), before)

    def test_L4_second_connect_from_a_seated_client(self):
        session = lobby()
        send(session, A, "CONNECT", alias="Alice")
        result = send(session, A, "CONNECT", alias="Alice")
        self.assertEqual(errors(result), [("P1", "UNEXPECTED_MESSAGE")])
        self.assertIsNone(result.seated)

    def test_L22_unseated_connection_may_only_connect(self):
        for session in (lobby(), seated(), running()):
            for msg_type, payload in (
                    ("MOVE", {"action": "CHOOSE_PATH", "path_id": 0}),
                    ("PICK_CLASS", {"class_id": "MAGE"}),
                    ("GAME_OVER", {})):
                state = session.state
                result = send(session, C, msg_type, **payload)
                self.assertEqual(errors(result), [(C, "UNEXPECTED_MESSAGE")])
                self.assertEqual((result.close, result.seated), ([], None))
                self.assertEqual(session.state, state)
                self.assertIsNone(fsm.role_of(session, C))

    def test_waiting_player_leaves_the_lobby(self):
        session = lobby()
        send(session, A, "CONNECT", alias="Alice")
        result = leave(session, A)
        self.assertEqual((result.messages, result.close), ([], []))
        self.assertEqual(send(session, B, "CONNECT", alias="Bob").seated,
                         "P1")


class ClassSelectTests(unittest.TestCase):

    def test_L5_move_during_class_select(self):
        session = seated()
        for sender, role in ((A, "P1"), (B, "P2")):
            result = move(session, sender, "CHOOSE_PATH", path_id=0)
            self.assertEqual(errors(result), [(role, "UNEXPECTED_MESSAGE")])

    def test_L6_second_pick_and_unknown_class(self):
        session = seated()
        first = send(session, A, "PICK_CLASS", class_id="WARRIOR")
        self.assertEqual(updates(first)[0]["phase"], "CLASS_SELECT")
        self.assertEqual(updates(first)[0]["players"]["P1"]["class_id"],
                         "WARRIOR")
        self.assertIsNone(updates(first)[0]["players"]["P1"]["hp"])
        again = send(session, A, "PICK_CLASS", class_id="MAGE")
        unknown = send(session, B, "PICK_CLASS", class_id="BARD")
        self.assertEqual(errors(again), [("P1", "INVALID_MOVE")])
        self.assertEqual(errors(unknown), [("P2", "INVALID_MOVE")])
        self.assertEqual(session.players["P1"].class_id, "WARRIOR")
        self.assertIsNone(session.players["P2"].class_id)

    def test_L7_both_picked_starts_the_run(self):
        session = seated()
        send(session, B, "PICK_CLASS", class_id="MAGE")
        result = send(session, A, "PICK_CLASS", class_id="WARRIOR")
        self.assertEqual([to for to, _, _ in result.messages], ["P1", "P2"])
        state = updates(result)[0]
        self.assertEqual(state, updates(result, "P2")[0])
        self.assertEqual((state["phase"], state["floor"],
                          state["active_player"]), ("PATH", 1, "P1"))
        self.assertGreater(state["final_floor"], 0)
        alice, bob = state["players"]["P1"], state["players"]["P2"]
        warrior, mage = rules.CLASSES
        self.assertEqual((alice["hp"], alice["mp"]), (10, 10))
        self.assertEqual(alice["base_stats"], warrior["base_stats"])
        self.assertEqual(alice["effective_stats"], warrior["base_stats"])
        self.assertEqual(alice["abilities"], warrior["abilities"])
        self.assertEqual([(i["item_id"], i["name"])
                          for i in alice["inventory"]],
                         [("i1", "Iron Sword"), ("i2", "Small Potion")])
        self.assertEqual([(i["item_id"], i["name"]) for i in bob["inventory"]],
                         [("i3", "Oak Staff"), ("i4", "Cloth Robe")])
        self.assertEqual(bob["abilities"], mage["abilities"])
        self.assertEqual(session.state, fsm.PLAYER_TURN)


class PlayerTurnTests(unittest.TestCase):

    def test_L8_pick_class_during_player_turn(self):
        result = send(running(), A, "PICK_CLASS", class_id="MAGE")
        self.assertEqual(errors(result), [("P1", "UNEXPECTED_MESSAGE")])

    def test_L9_out_of_turn_move_changes_nothing(self):
        session = running()
        before = fsm.snapshot(session, [])
        for action, keys in (("CHOOSE_PATH", {"path_id": 0}),
                             ("EQUIP", {"item_id": "i3"})):
            result = move(session, B, action, **keys)
            self.assertEqual(result.messages, [("P2", "ERROR", {
                "reason": "OUT_OF_TURN", "fatal": False,
                "detail": "It is Alice's turn."})])
        self.assertEqual(fsm.snapshot(session, []), before)

    def test_L10_illegal_moves_in_phase_path(self):
        session = running()
        ability = move(session, A, "USE_ABILITY", ability_id="strike",
                       target_id="e1")
        path = move(session, A, "CHOOSE_PATH", path_id=99)
        self.assertEqual(errors(ability), [("P1", "INVALID_MOVE")])
        self.assertEqual(errors(path), [("P1", "INVALID_MOVE")])
        self.assertEqual(session.phase, "PATH")

    def test_L11_illegal_abilities_in_combat(self):
        session = combat(["Goblin", "Cave Rat"])
        session.enemies[1]["hp"] = 0
        session.players["P2"].mp = 2
        before = fsm.snapshot(session, [])
        for keys in ({"ability_id": "strike", "target_id": "e1"},   # not his
                     {"ability_id": "firebolt", "target_id": "e1"},  # 3 MP
                     {"ability_id": "jab"},                     # no target
                     {"ability_id": "jab", "target_id": "e2"},  # dead
                     {"ability_id": "mend", "target_id": "e1"}):
            result = move(session, B, "USE_ABILITY", **keys)
            self.assertEqual(errors(result), [("P2", "INVALID_MOVE")], keys)
        self.assertEqual(fsm.snapshot(session, []), before)

    def test_L12_target_is_ignored_for_all_enemies(self):
        fixed_rolls(self)
        session = combat(first="MAGE", second="WARRIOR")
        result = move(session, B, "USE_ABILITY", ability_id="cleave",
                      target_id="nonsense")
        self.assertEqual(errors(result), [])
        self.assertLess(updates(result)[0]["enemies"][0]["hp"], 20)

    def test_L13_strength_requirements(self):
        session = running(first="MAGE", second="WARRIOR")
        mage = session.players["P1"]
        self.assertEqual(mage.base_stats["phys_str"], 2)
        sword = fsm.new_item(session, "Iron Sword")
        ring = fsm.new_item(session, "Ring of Strength")
        mage.inventory += [sword, ring]
        self.assertEqual((sword["min_phys_str"],
                          ring["modifiers"]["phys_str"]), (5, 3))
        first = move(session, A, "EQUIP", item_id=sword["item_id"])
        move(session, A, "EQUIP", item_id=ring["item_id"])
        second = move(session, A, "EQUIP", item_id=sword["item_id"])
        third = move(session, A, "UNEQUIP", slot="RIGHT_RING")
        self.assertEqual(errors(first), [("P1", "INVALID_MOVE")])
        self.assertEqual(errors(second), [])
        self.assertEqual(errors(third), [("P1", "INVALID_MOVE")])
        self.assertIs(mage.equipment["PRIMARY_WEAPON"], sword)
        self.assertEqual(mage.stats["phys_str"], 7)

    def test_L14_free_actions_keep_the_turn(self):
        session = running()
        equip = move(session, A, "EQUIP", item_id="i1")
        state = updates(equip)[0]
        self.assertEqual([to for to, _, _ in equip.messages], ["P1", "P2"])
        self.assertEqual((state["active_player"], state["phase"]),
                         ("P1", "PATH"))
        alice = state["players"]["P1"]
        self.assertEqual(alice["equipment"]["PRIMARY_WEAPON"]["name"],
                         "Iron Sword")
        self.assertEqual(alice["effective_stats"]["phys_str"], 9)
        state = updates(move(session, A, "UNEQUIP",
                             slot="PRIMARY_WEAPON"))[0]
        self.assertEqual((state["active_player"], state["phase"]),
                         ("P1", "PATH"))
        self.assertIsNone(state["players"]["P1"]["equipment"][
            "PRIMARY_WEAPON"])
        self.assertEqual(fsm.take_trace(session)[-4:], [12, 13, 12, 13])
        empty = move(session, A, "UNEQUIP", slot="AMULET")
        self.assertEqual(errors(empty), [("P1", "INVALID_MOVE")])

    def test_choose_path_starts_combat_with_the_other_player(self):
        session = running()
        floor = session.run[0]
        floor["encounters"][0] = ("COMBAT", ["Goblin", "Cave Rat"])
        state = updates(move(session, A, "CHOOSE_PATH", path_id=0))[0]
        self.assertEqual((state["phase"], state["round"],
                          state["turn_order"], state["active_player"]),
                         ("COMBAT", 1, ["P2", "P1"], "P2"))
        self.assertEqual([e["enemy_id"] for e in state["enemies"]],
                         ["e1", "e2"])
        self.assertIsNone(state["paths"])

    def test_event_passes_the_turn_and_ends_in_one_option(self):
        session = running()
        session.players["P2"].inventory.append(
            fsm.new_item(session, "Small Potion"))
        session.run[0]["encounters"][0] = ("EVENT", "spring")
        state = updates(move(session, A, "CHOOSE_PATH", path_id=0))[0]
        self.assertEqual((state["phase"], state["active_player"]),
                         ("EVENT", "P2"))
        self.assertEqual(state["event"]["event_id"], "spring")
        bad = move(session, B, "CHOOSE_OPTION", option_id="dance")
        self.assertEqual(errors(bad), [("P2", "INVALID_MOVE")])
        state = updates(move(session, B, "USE_ITEM", item_id="i5"))[0]
        self.assertEqual((state["phase"], state["active_player"]),
                         ("EVENT", "P1"))
        state = updates(move(session, A, "CHOOSE_OPTION",
                             option_id="drink"))[0]
        self.assertEqual((state["phase"], state["floor"],
                          state["active_player"]), ("PATH", 2, "P2"))
        self.assertIsNone(state["event"])


class CombatTests(unittest.TestCase):

    def test_L15_a_full_round(self):
        fixed_rolls(self)
        session = combat()
        first = move(session, B, "USE_ABILITY", ability_id="firebolt",
                     target_id="e1")
        self.assertEqual(len(first.messages), 2)
        self.assertEqual(updates(first)[0]["active_player"], "P1")
        self.assertEqual(updates(first)[0]["enemies"][0]["hp"], 14)
        self.assertEqual(session.players["P2"].mp, 7)
        second = move(session, A, "USE_ABILITY", ability_id="strike",
                      target_id="e1")
        self.assertEqual([to for to, _, _ in second.messages],
                         ["P1", "P2", "P1", "P2"])
        about_to_act, after = updates(second)
        self.assertEqual(updates(second, "P2"), [about_to_act, after])
        self.assertIsNone(about_to_act["active_player"])
        self.assertEqual(about_to_act["round"], 1)
        self.assertEqual((after["round"], after["active_player"]), (2, "P2"))
        self.assertLess(after["players"]["P2"]["hp"], 10)
        self.assertEqual(fsm.take_trace(session), [12, 14, 12, 15, 19])

    def test_L16_a_down_player_is_skipped(self):
        fixed_rolls(self)
        session = combat()
        session.turn_order = ["P1", "P2"]
        session.players["P1"].hp = 0
        self.assertEqual(session.active_player, "P2")
        result = move(session, B, "USE_ABILITY", ability_id="jab",
                      target_id="e1")
        first, second = updates(result)
        self.assertIsNone(first["active_player"])
        self.assertEqual((second["round"], second["active_player"]),
                         (2, "P2"))
        self.assertEqual(second["players"]["P1"]["hp"], 0)
        self.assertEqual(fsm.take_trace(session), [12, 15, 19])

    def test_L16_enemies_act_right_after_the_first_if_second_is_down(self):
        fixed_rolls(self)
        session = combat()
        session.players["P1"].hp = 0
        result = move(session, B, "USE_ABILITY", ability_id="jab",
                      target_id="e1")
        self.assertEqual(len(updates(result)), 2)
        self.assertEqual(session.active_player, "P2")

    def test_L17_defeat_after_the_enemy_phase(self):
        fixed_rolls(self)
        session = combat()
        session.players["P1"].hp = 0
        session.players["P2"].hp = 1
        result = move(session, B, "USE_ABILITY", ability_id="jab",
                      target_id="e1")
        self.assertEqual(game_over(result), [("P1", "DEFEAT"),
                                             ("P2", "DEFEAT")])
        self.assertEqual([kind for _, kind, _ in result.messages],
                         ["STATE_UPDATE"] * 4 + ["GAME_OVER"] * 2)
        self.assertEqual(updates(result)[-1]["players"]["P2"]["hp"], 0)
        self.assertEqual(result.close, ["P1", "P2"])
        self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
        self.assertEqual(fsm.take_trace(session), [12, 15, 18, 21, 22])

    def test_L18_cleared_combat_raises_the_down_player(self):
        fixed_rolls(self)
        session = combat()
        session.enemies[0]["hp"] = 1
        session.players["P1"].hp = 0
        result = move(session, B, "USE_ABILITY", ability_id="jab",
                      target_id="e1")
        state = updates(result)[0]
        self.assertEqual(state["players"]["P1"]["hp"], 1)
        self.assertEqual((state["phase"], state["floor"]), ("PATH", 2))
        self.assertEqual((state["round"], state["turn_order"],
                          state["enemies"]), (None, None, None))

    def test_L19_first_player_ends_the_encounter(self):
        fixed_rolls(self, loot="Mana Vial")
        session = combat()
        session.enemies[0]["hp"] = 1
        with mock.patch.object(rules, "loot_recipient", return_value="P1"):
            result = move(session, B, "USE_ABILITY", ability_id="jab",
                          target_id="e1")
        self.assertEqual(len(result.messages), 2)       # no enemy phase
        state = updates(result)[0]
        self.assertEqual((state["phase"], state["floor"],
                          state["active_player"]), ("PATH", 2, "P2"))
        self.assertEqual(state["players"]["P1"]["inventory"][-1]["name"],
                         "Mana Vial")
        self.assertEqual(fsm.take_trace(session), [12, 16])

    def test_L20_boss_defeated_is_victory(self):
        fixed_rolls(self)
        session = running(floors=1)
        self.assertEqual((session.floor, session.final_floor), (1, 1))
        move(session, A, "CHOOSE_PATH", path_id=0)
        self.assertEqual(session.enemies[0]["name"], "Dungeon Warden")
        session.enemies[0]["hp"] = 1
        session.players["P1"].hp = 0
        result = move(session, B, "USE_ABILITY", ability_id="firebolt",
                      target_id="e1")
        self.assertEqual(game_over(result), [("P1", "VICTORY"),
                                             ("P2", "VICTORY")])
        final = result.messages[-1][2]
        self.assertEqual((final["floor_reached"], final["final_floor"]),
                         (1, 1))
        last = updates(result)[-1]
        self.assertEqual(last["players"]["P1"]["hp"], 1)
        self.assertIsNone(last["active_player"])
        self.assertEqual(result.close, ["P1", "P2"])
        self.assertEqual(fsm.take_trace(session)[-4:], [12, 17, 21, 22])

    def test_backfire_can_defeat_the_party(self):
        fixed_rolls(self)
        session = combat()
        session.players["P1"].hp = 0
        session.players["P2"].hp = 2
        session.players["P2"].base_stats["knowledge"] = 1
        with mock.patch.object(rules, "backfires", return_value=True):
            result = move(session, B, "USE_ABILITY", ability_id="firebolt",
                          target_id="e1")
        self.assertEqual(game_over(result), [("P1", "DEFEAT"),
                                             ("P2", "DEFEAT")])
        self.assertEqual(fsm.take_trace(session), [12, 17, 21, 22])

    def test_mend_revives_and_item_heals(self):
        fixed_rolls(self, target="P1")
        session = combat()
        session.players["P1"].hp = 0
        result = move(session, B, "USE_ABILITY", ability_id="mend",
                      target_id="P1")
        state = updates(result)[0]
        self.assertEqual(state["players"]["P1"]["hp"], 6)
        self.assertEqual(state["active_player"], "P1")
        session.players["P1"].hp = 3
        state = updates(move(session, A, "USE_ITEM", item_id="i2"))[0]
        self.assertEqual(state["players"]["P1"]["hp"], 8)
        self.assertEqual([i["name"] for i in
                          state["players"]["P1"]["inventory"]],
                         ["Iron Sword"])


class DepartureTests(unittest.TestCase):

    def test_L21_quitting_aborts_the_run(self):
        for build in (seated, running, combat):
            for cause in ("DISCONNECT", "ERROR"):
                session = build()
                floor = session.floor
                result = leave(session, B, cause)
                self.assertEqual(game_over(result), [("P1", "ABORTED")])
                payload = result.messages[0][2]
                self.assertEqual(
                    (payload["message"], payload["floor_reached"]),
                    ("Bob left the game.", floor))
                self.assertEqual(result.close, ["P1", "P2"])
                self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
                self.assertEqual(session.players, {"P1": None, "P2": None})
                self.assertEqual(fsm.take_trace(session)[-3:], [20, 21, 22])
                self.assertEqual(leave(session, A).messages, [])  # ignored
                self.assertEqual(send(session, C, "CONNECT",
                                      alias="Carol").seated, "P1")

    def test_shutdown_ends_the_fsm(self):
        session = running()
        fsm.shutdown(session)
        self.assertIsNone(session.state)
        self.assertEqual(fsm.take_trace(session)[-1], 23)
        self.assertEqual(send(session, C, "CONNECT", alias="C").messages, [])


class ReconnectTests(unittest.TestCase):
    """Vectors L23 to L30: the pause and rejoin rules of section 6.7."""

    def assertValid(self, result):
        for _, msg_type, payload in result.messages:
            line = encode(msg_type, payload, 1)[:-1]
            self.assertIsInstance(parse_message(line), Message)

    def test_L23_lost_connection_pauses_the_run(self):
        for cause in ("RST", "EOF"):
            session = running()
            self.assertEqual(session.active_player, "P1")
            before = fsm.snapshot(session, [])
            result = leave(session, A, cause, now=100.0)
            self.assertEqual(session.state, fsm.PAUSED)
            self.assertEqual(sent(result), [("P2", "STATE_UPDATE")])
            self.assertValid(result)
            state = result.messages[0][2]
            self.assertIs(state["players"]["P1"]["connected"], False)
            expected = copy.deepcopy(before)
            expected["players"]["P1"]["connected"] = False
            self.assertEqual(without_log(state), without_log(expected))
            self.assertEqual(result.close, [])
            self.assertEqual(fsm.take_trace(session)[-1], 24)

    def test_L24_paused_run_accepts_no_moves(self):
        session = combat()
        self.assertEqual(session.active_player, "P2")
        leave(session, A, "RST")
        before = fsm.snapshot(session, [])
        for msg_type, payload in (
                ("MOVE", {"action": "USE_ABILITY", "ability_id": "firebolt",
                          "target_id": "e1"}),
                ("PICK_CLASS", {"class_id": "MAGE"})):
            result = send(session, B, msg_type, **payload)
            self.assertEqual(errors(result), [("P2", "UNEXPECTED_MESSAGE")])
            self.assertEqual(len(result.messages), 1)
            self.assertEqual((result.close, result.seated), ([], None))
            self.assertEqual(session.state, fsm.PAUSED)
            self.assertEqual(fsm.snapshot(session, []), before)

    def test_L25_rejoin_resumes_the_run(self):
        session = combat()
        before = fsm.snapshot(session, [])
        leave(session, A, "RST", now=100.0)
        result = send(session, C, "CONNECT", alias="Alice")
        self.assertEqual(result.seated, "P1")
        self.assertEqual(sent(result), [("P1", "STATE_RESUME"),
                                        ("P2", "STATE_RESUME")])
        self.assertValid(result)
        first, second = (payload for _, _, payload in result.messages)
        self.assertEqual((first["role"], first["partner_alias"]),
                         ("P1", "Bob"))
        self.assertEqual((second["role"], second["partner_alias"]),
                         ("P2", "Alice"))
        for payload in (first, second):
            self.assertEqual(payload["classes"], rules.CLASSES)
            self.assertEqual(payload["state"], first["state"])
            self.assertEqual(without_log(payload["state"]),
                             without_log(before))
        self.assertEqual(session.state, fsm.PLAYER_TURN)
        self.assertEqual(fsm.role_of(session, C), "P1")
        self.assertEqual(fsm.take_trace(session)[-1], 25)

    def test_L26_only_the_lost_player_can_rejoin(self):
        session = combat()
        leave(session, A, "RST")
        before = fsm.snapshot(session, [])
        for alias in ("Carol", "Bob"):
            result = send(session, C, "CONNECT", alias=alias)
            self.assertEqual(sent(result), [(C, "ERROR")])
            error = result.messages[0][2]
            self.assertEqual((error["reason"], error["fatal"]),
                             ("SERVER_FULL", True))
            self.assertEqual((result.close, result.seated), ([C], None))
            self.assertEqual(session.state, fsm.PAUSED)
            self.assertEqual(fsm.snapshot(session, []), before)

    def test_L27_grace_period_runs_out(self):
        session = combat()
        floor = session.floor
        leave(session, A, "RST", now=100.0)
        early = grace_check(session, 100.0 + protocol.GRACE_PERIOD - 1)
        self.assertEqual((early.messages, early.close), ([], []))
        self.assertEqual(session.state, fsm.PAUSED)
        result = grace_check(session, 100.0 + protocol.GRACE_PERIOD)
        self.assertEqual(game_over(result), [("P2", "ABORTED")])
        payload = result.messages[0][2]
        self.assertIn("Alice", payload["message"])
        self.assertEqual(payload["floor_reached"], floor)
        self.assertEqual(result.close, ["P2"])
        self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
        self.assertEqual(session.players, {"P1": None, "P2": None})
        self.assertEqual(fsm.take_trace(session)[-3:], [28, 21, 22])

    def test_L28_both_lost_and_both_rejoin(self):
        session = combat()
        before = fsm.snapshot(session, [])
        leave(session, A, "RST", now=100.0)
        result = leave(session, B, "EOF", now=110.0)
        self.assertEqual((result.messages, result.close), ([], []))
        self.assertEqual(session.state, fsm.PAUSED)
        self.assertEqual(fsm.take_trace(session)[-1], 27)
        result = send(session, D, "CONNECT", alias="Bob")
        self.assertEqual(result.seated, "P2")
        self.assertEqual(sent(result), [("P2", "STATE_RESUME")])
        self.assertValid(result)
        players = result.messages[0][2]["state"]["players"]
        self.assertIs(players["P1"]["connected"], False)
        self.assertEqual(session.state, fsm.PAUSED)
        result = send(session, C, "CONNECT", alias="Alice")
        self.assertEqual(result.seated, "P1")
        self.assertEqual(sent(result), [("P1", "STATE_RESUME"),
                                        ("P2", "STATE_RESUME")])
        self.assertEqual(session.state, fsm.PLAYER_TURN)
        self.assertEqual(without_log(result.messages[0][2]["state"]),
                         without_log(before))

    def test_L29_quit_while_paused_ends_the_run(self):
        session = combat()
        leave(session, A, "RST")
        leave(session, B, "DISCONNECT")
        self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
        self.assertEqual(fsm.take_trace(session)[-3:], [20, 21, 22])
        result = send(session, C, "CONNECT", alias="Alice")
        self.assertEqual(result.seated, "P1")
        self.assertEqual(sent(result), [("P1", "LOBBY_WAIT")])

    def test_L30_rejoin_during_class_select(self):
        session = seated()
        send(session, A, "PICK_CLASS", class_id="WARRIOR")
        leave(session, B, "RST")
        self.assertEqual(session.state, fsm.PAUSED)
        result = send(session, D, "CONNECT", alias="Bob")
        self.assertEqual(result.seated, "P2")
        self.assertEqual(sent(result), [("P1", "STATE_RESUME"),
                                        ("P2", "STATE_RESUME")])
        self.assertValid(result)
        for _, _, payload in result.messages:
            self.assertEqual(payload["state"]["phase"], "CLASS_SELECT")
            self.assertEqual(payload["state"]["players"]["P1"]["class_id"],
                             "WARRIOR")
        self.assertEqual(session.state, fsm.CLASS_SELECT)
        result = send(session, D, "PICK_CLASS", class_id="MAGE")
        self.assertEqual(fsm.take_trace(session)[-1], 9)
        self.assertEqual(session.state, fsm.PLAYER_TURN)
        self.assertEqual(updates(result)[0]["phase"], "PATH")


class RulesTests(unittest.TestCase):

    def test_blueprint_firebolt_sample(self):
        mage = dict(rules.CLASSES[1]["base_stats"], knowledge=9)
        goblin = rules.ENEMIES["Goblin"][0]
        self.assertEqual(rules.damage("SPELL", 2, mage, goblin), 6)

    def test_every_class_has_a_free_ability(self):
        for game_class in rules.CLASSES:
            self.assertTrue(any(
                a["mp_cost"] == 0 and a["target"] == "ENEMY"
                for a in game_class["abilities"]))
            for ability in game_class["abilities"]:
                self.assertIn(ability["ability_id"], rules.ABILITY_EFFECTS)

    def test_effective_stats_are_clamped(self):
        worn = rules.empty_equipment()
        worn["RIGHT_RING"] = rules.make_item("Ring of Strength", "i1")
        worn["HEAD_ARMOR"] = rules.make_item("Great Helm", "i2")
        base = dict(rules.CLASSES[0]["base_stats"], phys_str=9)
        stats = rules.effective_stats(base, worn)
        self.assertEqual((stats["phys_str"], stats["knowledge"]), (10, 1))

    def test_catalogue_is_consistent(self):
        for name in rules.LOOT + sum(
                (c["starting_items"] for c in rules.CLASSES), []):
            self.assertIn(name, rules.ITEMS)
        for name, (kind, _, _, _) in rules.ITEMS.items():
            self.assertEqual(kind == "CONSUMABLE", name in rules.CONSUMABLES)
        for _, groups in rules.ENCOUNTERS:
            for group in groups:
                for name in group:
                    self.assertIn(name, rules.ENEMIES)


class WholeGameTests(unittest.TestCase):
    """Random play: the FSM never breaks and every message is valid."""

    def choose(self, session, rng):
        role = session.active_player
        player = session.players[role]
        moves = []
        if session.phase == "PATH":
            moves = [("CHOOSE_PATH", {"path_id": p["path_id"]})
                     for p in session.paths]
        elif session.phase == "EVENT":
            moves = [("CHOOSE_OPTION", {"option_id": o["option_id"]})
                     for o in session.event["options"]]
        else:
            enemy = fsm.living(session)[0]["enemy_id"]
            for ability in player.abilities:
                if ability["mp_cost"] <= player.mp:
                    target = {"ENEMY": enemy, "PLAYER": rng.choice(
                        fsm.ROLES)}.get(ability["target"])
                    keys = {"ability_id": ability["ability_id"]}
                    if target:
                        keys["target_id"] = target
                    moves.append(("USE_ABILITY", keys))
        for item in player.inventory:
            action = "EQUIP" if item["type"] == "EQUIPMENT" else "USE_ITEM"
            if action in fsm.PHASE_ACTIONS[session.phase]:
                moves.append((action, {"item_id": item["item_id"]}))
        action, keys = rng.choice(moves)
        return role, action, keys

    def test_random_games_end_and_stay_valid(self):
        rng = random.Random(457)
        handles = {"P1": A, "P2": B}
        results = {"VICTORY": 0, "DEFEAT": 0}
        fired = set()
        for game in range(60):
            session = fsm.new_session(seed=game)
            fsm.listening(session)
            send(session, A, "CONNECT", alias="Alice")
            send(session, B, "CONNECT", alias="Bob")
            send(session, A, "PICK_CLASS", class_id=rng.choice(
                ["WARRIOR", "MAGE"]))
            send(session, B, "PICK_CLASS", class_id=rng.choice(
                ["WARRIOR", "MAGE"]))
            for _ in range(2000):
                role, action, keys = self.choose(session, rng)
                wrong = move(session, handles[fsm.other(role)], action,
                             **keys)
                self.assertEqual(errors(wrong),
                                 [(fsm.other(role), "OUT_OF_TURN")])
                result = move(session, handles[role], action, **keys)
                for _, msg_type, payload in result.messages:
                    line = encode(msg_type, payload, 1)[:-1]
                    self.assertIsInstance(parse_message(line), Message,
                                          parse_message(line))
                    if msg_type == "STATE_UPDATE":
                        active = payload["active_player"]
                        if active:
                            self.assertGreater(
                                payload["players"][active]["hp"], 0)
                if game_over(result):
                    results[game_over(result)[0][1]] += 1
                    break
            else:
                self.fail("the game did not end")
            fired.update(fsm.take_trace(session))
            self.assertEqual(session.state, fsm.WAITING_FOR_PLAYERS)
        self.assertGreater(min(results.values()), 0, results)
        self.assertLessEqual({1, 2, 3, 5, 6, 8, 9, 10, 12, 13, 14, 15, 16,
                              17, 18, 19, 21, 22}, fired)

    def test_every_handler_cites_its_transitions(self):
        with open(fsm.__file__, encoding="utf-8") as handle:
            source = handle.read()
        cited = set()
        for docstring in __import__("re").findall(
                r'"""Transitions? ([^:]*):', source):
            cited.update(int(n) for n in
                         __import__("re").findall(r"\d+", docstring))
            if " to " in docstring:
                low, high = (int(n) for n in __import__("re").findall(
                    r"\d+", docstring))
                cited.update(range(low, high + 1))
        self.assertEqual(cited, set(range(1, 29)))


if __name__ == "__main__":
    unittest.main()
