"""Server game state machine (sprint_1_fsm.md).

The FSM is pure: it touches no socket, lock or queue.  ``handle`` takes the
session and one event and returns a ``Result`` that says which messages to
send and which connections to close.  server.py calls it while holding
``state_lock``, so every transition is one critical section.

Each handler cites the transition numbers of sprint_1_fsm.md section
4 and records them in ``session.trace`` so the server can log them.
The numbers behind every roll and formula are in rules.py.

The FSM reads no clock: a Departure carries the time the server noticed
it, and a GraceCheck carries the current time (section 6.7).
"""

import copy
from dataclasses import dataclass, field
import random

import protocol
import rules

# States (section 3).  ``None`` is the end of the FSM after a shutdown.
INIT = "INIT"
WAITING_FOR_PLAYERS = "WAITING_FOR_PLAYERS"
GAME_START = "GAME_START"
CLASS_SELECT = "CLASS_SELECT"
PLAYER_TURN = "PLAYER_TURN"
EVALUATE_MOVE = "EVALUATE_MOVE"
ENEMY_TURN = "ENEMY_TURN"
PAUSED = "PAUSED"
GAME_OVER = "GAME_OVER"
CLEANUP = "CLEANUP"

# Connection status of a seated player (section 2).
CONNECTED = "CONNECTED"
TEMPORARILY_DISCONNECTED = "TEMPORARILY_DISCONNECTED"
QUIT_CAUSES = ("DISCONNECT", "ERROR")   # any other cause: connection lost

ROLES = ("P1", "P2")
FREE_ACTIONS = ("EQUIP", "UNEQUIP")
# Which MOVE actions each PLAYER_TURN sub-state accepts (section 5).
PHASE_ACTIONS = {
    "PATH": ("CHOOSE_PATH", "EQUIP", "UNEQUIP"),
    "COMBAT": ("USE_ABILITY", "USE_ITEM", "EQUIP", "UNEQUIP"),
    "EVENT": ("CHOOSE_OPTION", "USE_ITEM", "EQUIP", "UNEQUIP"),
}


@dataclass(frozen=True)
class Departure:
    """A connection has left.  ``now`` is a monotonic time in seconds.

    The cause decides, during a run, between quitting (QUIT_CAUSES) and a
    lost connection that pauses the run.
    """

    cause: str
    now: float = 0.0


@dataclass(frozen=True)
class GraceCheck:
    """The server's periodic check of the rejoin deadlines."""

    now: float


@dataclass(frozen=True)
class Event:
    """``message`` is a protocol.Message, a Departure or a GraceCheck."""

    sender: object
    message: object


@dataclass
class Result:
    """What the server must do after an event.

    ``messages`` holds (recipient, msg_type, payload) triples in sending
    order.  ``close`` lists the recipients whose connections are closed
    once their queued messages are sent.  A recipient is "P1", "P2", or
    the sender's own handle for a client without a seat.  ``seated`` is the
    role the sender was just given, or None.
    """

    messages: list = field(default_factory=list)
    close: list = field(default_factory=list)
    seated: str = None


@dataclass
class Player:
    """One seat: the connection handle, the alias and the character.

    While the player is TEMPORARILY_DISCONNECTED, ``conn`` is None and
    ``deadline`` is the monotonic time by which they must rejoin.
    """

    conn: object
    alias: str
    status: str = CONNECTED
    deadline: float = None
    class_id: str = None
    hp: int = None
    mp: int = None
    base_stats: dict = None
    equipment: dict = field(default_factory=rules.empty_equipment)
    inventory: list = field(default_factory=list)
    abilities: list = field(default_factory=list)

    @property
    def stats(self):
        """Effective stats: base stats plus worn items, clamped."""
        return rules.effective_stats(self.base_stats, self.equipment)


@dataclass
class Session:
    """The session variables of section 2.  Plain data, no behaviour."""

    seed: int = None                # kept across runs (server option)
    floors: int = rules.FINAL_FLOOR  # kept across runs (server option)
    state: str = INIT
    players: dict = field(default_factory=lambda: dict.fromkeys(ROLES))
    phase: str = None
    active_player: str = None
    round: int = None
    turn_order: list = None
    floor: int = 0
    final_floor: int = 0
    rng: random.Random = None
    run: list = None                # the generated floors (rules.py)
    paths: list = None
    enemies: list = None
    event: dict = None
    next_item: int = 1              # item ids are i1, i2, ... within a run
    resume_state: str = None        # the state PAUSED interrupted
    trace: list = field(default_factory=list)   # transitions just taken


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def other(role):
    return "P2" if role == "P1" else "P1"


def path_picker(floor):
    """Player 1 picks the path on odd floors, Player 2 on even floors."""
    return "P1" if floor % 2 else "P2"


def role_of(session, sender):
    """The seat a connection holds, or None.  Handles are opaque."""
    for role, player in session.players.items():
        if player is not None and player.conn is sender:
            return role
    return None


def fire(session, *numbers):
    session.trace.extend(numbers)


def take_trace(session):
    """Return and clear the transition numbers taken since the last call."""
    numbers, session.trace = session.trace, []
    return numbers


def away(session, role):
    """True while the player in that seat is TEMPORARILY_DISCONNECTED."""
    player = session.players[role]
    return player is not None and player.status == TEMPORARILY_DISCONNECTED


def connected_roles(session, leaving=None):
    """The seats whose player is connected, without ``leaving``."""
    return [role for role in ROLES if role != leaving
            and session.players[role] is not None and not away(session, role)]


def lost_aliases(session):
    return [session.players[role].alias for role in ROLES
            if away(session, role)]


def describe(session):
    """A one-line summary of the session for the server log."""
    text = f"state {session.state}"
    if session.state == PAUSED:
        return (f"{text}: game state kept in memory (resumes "
                f"{session.resume_state}), waiting up to "
                f"{protocol.GRACE_PERIOD:g} s for "
                f"{' and '.join(lost_aliases(session))} to rejoin")
    if session.state == PLAYER_TURN:
        text += f", phase {session.phase}, floor {session.floor}"
        if session.round:
            text += f", round {session.round}"
        text += f", active {session.active_player}"
    return text


def reject(recipient, reason, detail):
    """An ERROR to the sender only.  Nothing else changes."""
    return Result([(recipient, "ERROR", {"reason": reason, "detail": detail,
                                         "fatal": False})])


def broadcast(msg_type, payload):
    """The same payload for both players, P1's copy first."""
    return [(role, msg_type, payload) for role in ROLES]


def living(session):
    return [enemy for enemy in session.enemies if enemy["hp"] > 0]


def standing(session):
    """The roles of the players who are above 0 HP."""
    return [role for role in ROLES if session.players[role].hp > 0]


def gain(player, key, amount):
    """Add HP or MP up to the effective maximum.  Returns what was added."""
    current = getattr(player, key)
    added = max(0, min(amount, player.stats["max_" + key] - current))
    setattr(player, key, current + added)
    return added


# --------------------------------------------------------------------------
# Snapshots (blueprint section 4.6)
# --------------------------------------------------------------------------

def character(role, player):
    ready = player.base_stats is not None
    return {
        "role": role,
        "alias": player.alias,
        "connected": player.status == CONNECTED,
        "class_id": player.class_id,
        "hp": player.hp,
        "mp": player.mp,
        "base_stats": player.base_stats,
        "effective_stats": player.stats if ready else None,
        "equipment": player.equipment,
        "inventory": player.inventory,
        "abilities": player.abilities,
    }


def snapshot(session, log):
    """A full STATE_UPDATE payload, copied so later changes cannot leak."""
    return copy.deepcopy({
        "phase": session.phase or "CLASS_SELECT",
        "floor": session.floor,
        "final_floor": session.final_floor,
        "active_player": session.active_player,
        "round": session.round,
        "turn_order": session.turn_order,
        "players": {role: character(role, session.players[role])
                    for role in ROLES},
        "paths": session.paths,
        "enemies": session.enemies,
        "event": session.event,
        "log": log,
    })


def update(session, log):
    """One STATE_UPDATE for both players."""
    return broadcast("STATE_UPDATE", snapshot(session, log))


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------

def new_session(seed=None, floors=rules.FINAL_FLOOR):
    """Transition 1: the process starts and the FSM is in INIT."""
    session = Session(seed=seed, floors=floors)
    fire(session, 1)
    return session


def listening(session):
    """Transition 2: the listening socket is bound."""
    fire(session, 2)
    session.state = WAITING_FOR_PLAYERS


def shutdown(session):
    """Transition 23: a shutdown request ends the FSM."""
    fire(session, 23)
    reset(session)
    session.state = None


def reset(session):
    """Clear every session variable.  The server options are kept."""
    fresh = Session(seed=session.seed, floors=session.floors)
    fresh.trace = session.trace
    session.__dict__.update(fresh.__dict__)


# --------------------------------------------------------------------------
# Entry point: validation steps 5 to 7 (blueprint section 5)
# --------------------------------------------------------------------------

def handle(session, event):
    """Apply one event and return the Result.  Step 5: state check."""
    if session.state is None:
        return Result()
    sender, message = event.sender, event.message
    if isinstance(message, GraceCheck):
        return grace_check(session, message.now)
    role = role_of(session, sender)
    if isinstance(message, Departure):
        return departure(session, role, message)
    if message.msg_type == "CONNECT":
        alias = message.payload["alias"]
        if session.state == PAUSED:
            return rejoin_check(session, sender, role, alias)
        return lobby_check(session, sender, role, alias)
    if role is None:
        return reject(sender, "UNEXPECTED_MESSAGE",
                      "Send CONNECT before anything else.")
    if session.state == PAUSED:
        lost = lost_aliases(session)
        verb = "rejoins" if len(lost) == 1 else "rejoin"
        return reject(role, "UNEXPECTED_MESSAGE",
                      f"The game is paused until {' and '.join(lost)} "
                      f"{verb}.")
    if message.msg_type == "PICK_CLASS" and session.state == CLASS_SELECT:
        return class_check(session, role, message.payload["class_id"])
    if message.msg_type == "MOVE" and session.state == PLAYER_TURN:
        return turn_check(session, role, message.payload)
    return reject(role, "UNEXPECTED_MESSAGE",
                  f"{message.msg_type} is not accepted in {session.state}.")


# --------------------------------------------------------------------------
# Lobby and class selection
# --------------------------------------------------------------------------

def lobby_check(session, sender, role, alias):
    """Transitions 3, 5 and 6: seat the client and start when two sit."""
    if role is not None:
        return reject(role, "UNEXPECTED_MESSAGE", "You are already seated.")
    if session.state != WAITING_FOR_PLAYERS:
        error = {"reason": "SERVER_FULL", "fatal": True,
                 "detail": "Two players are already seated."}
        return Result([(sender, "ERROR", error)], close=[sender])
    if session.players["P1"] is None:
        fire(session, 3)
        session.players["P1"] = Player(sender, alias)
        waiting = {"role": "P1", "players_connected": 1, "players_needed": 2}
        return Result([("P1", "LOBBY_WAIT", waiting)], seated="P1")
    fire(session, 5)
    session.players["P2"] = Player(sender, alias)
    session.state = GAME_START
    return Result(game_start(session), seated="P2")


def game_start(session):
    """Transition 6: GAME_START to both, then CLASS_SELECT."""
    fire(session, 6)
    session.state = CLASS_SELECT
    return [(role, "GAME_START", {
        "role": role,
        "partner_alias": session.players[other(role)].alias,
        "classes": copy.deepcopy(rules.CLASSES),
    }) for role in ROLES]


def rejoin_check(session, sender, role, alias):
    """Transitions 25 and 26: a lost player rejoins with the same alias."""
    if role is not None:
        return reject(role, "UNEXPECTED_MESSAGE", "You are already seated.")
    lost = [r for r in ROLES if away(session, r)
            and session.players[r].alias == alias]
    if not lost:
        names = " or ".join(lost_aliases(session))
        error = {"reason": "SERVER_FULL", "fatal": True,
                 "detail": f"The game is paused and only {names} can "
                           f"rejoin it."}
        return Result([(sender, "ERROR", error)], close=[sender])
    role = lost[0]                              # P1's seat first
    player = session.players[role]
    player.conn, player.status, player.deadline = sender, CONNECTED, None
    log = [f"{alias} rejoined the game."]
    if away(session, other(role)):
        fire(session, 26)
        return Result(resume(session, [role], log), seated=role)
    fire(session, 25)
    session.state, session.resume_state = session.resume_state, None
    return Result(resume(session, ROLES, log), seated=role)


def resume(session, recipients, log):
    """STATE_RESUME: what GAME_START said, plus the current snapshot."""
    state = snapshot(session, log)
    return [(role, "STATE_RESUME", {
        "role": role,
        "partner_alias": session.players[other(role)].alias,
        "classes": copy.deepcopy(rules.CLASSES),
        "state": state,
    }) for role in recipients]


def class_check(session, role, class_id):
    """Transitions 7, 8 and 9: reject, record, or record and start."""
    player = session.players[role]
    game_class = rules.find_class(class_id)
    if game_class is None:
        fire(session, 7)
        return reject(role, "INVALID_MOVE", f"Unknown class '{class_id}'.")
    if player.class_id is not None:
        fire(session, 7)
        return reject(role, "INVALID_MOVE", "You already picked a class.")
    player.class_id = class_id
    log = [f"{player.alias} chose {game_class['name']}."]
    if session.players[other(role)].class_id is None:
        fire(session, 8)
        return Result(update(session, log))
    fire(session, 9)
    start_run(session, log)
    return Result(update(session, log))


def start_run(session, log):
    """Transition 9: build both characters and generate the run."""
    session.rng = random.Random(session.seed)
    for role in ROLES:                          # P1's items get ids first
        player = session.players[role]
        game_class = rules.find_class(player.class_id)
        player.base_stats = dict(game_class["base_stats"])
        player.hp = player.base_stats["max_hp"]
        player.mp = player.base_stats["max_mp"]
        player.abilities = copy.deepcopy(game_class["abilities"])
        for name in game_class["starting_items"]:
            player.inventory.append(new_item(session, name))
    session.run = rules.generate_run(session.rng, session.floors)
    session.final_floor = len(session.run)
    session.floor = 1
    enter_floor(session)
    session.state = PLAYER_TURN
    log.append("The party enters the dungeon.")


def new_item(session, name):
    item = rules.make_item(name, f"i{session.next_item}")
    session.next_item += 1
    return item


def enter_floor(session):
    """Show the paths of the current floor to its path picker."""
    session.phase = "PATH"
    session.paths = session.run[session.floor - 1]["paths"]
    session.enemies = session.event = None
    session.round = session.turn_order = None
    session.active_player = path_picker(session.floor)


# --------------------------------------------------------------------------
# PLAYER_TURN: steps 6 and 7
# --------------------------------------------------------------------------

def turn_check(session, role, payload):
    """Transition 10: a MOVE from the player who is not active."""
    if role != session.active_player:
        fire(session, 10)
        active = session.players[session.active_player].alias
        return reject(role, "OUT_OF_TURN", f"It is {active}'s turn.")
    return move_check(session, role, payload)


def move_check(session, role, payload):
    """Transitions 11 and 12: an illegal MOVE, or on to EVALUATE_MOVE."""
    problem = illegal(session, session.players[role], payload)
    if problem:
        fire(session, 11)
        return reject(role, "INVALID_MOVE", problem)
    fire(session, 12)
    session.state = EVALUATE_MOVE
    return evaluate_move(session, role, payload)


def illegal(session, player, payload):
    """Step 7.  Return why the move is not allowed now, or None."""
    action = payload["action"]
    if action not in PHASE_ACTIONS[session.phase]:
        return f"{action} is not allowed in phase {session.phase}."
    return LEGALITY[action](session, player, payload)


def illegal_path(session, _player, payload):
    if not any(p["path_id"] == payload["path_id"] for p in session.paths):
        return f"Path {payload['path_id']} was not offered."
    return None


def illegal_ability(session, player, payload):
    ability = find(player.abilities, "ability_id", payload["ability_id"])
    if ability is None:
        return f"You do not have the ability '{payload['ability_id']}'."
    if player.mp < ability["mp_cost"]:
        return (f"{ability['name']} costs {ability['mp_cost']} MP "
                f"and you have {player.mp}.")
    target_id = payload.get("target_id")
    if ability["target"] == "ENEMY":
        enemy = find(session.enemies, "enemy_id", target_id)
        if enemy is None or enemy["hp"] <= 0:
            return f"{ability['name']} needs a living enemy as target_id."
    if ability["target"] == "PLAYER" and target_id not in ROLES:
        return f"{ability['name']} needs P1 or P2 as target_id."
    return None


def illegal_item(_session, player, payload):
    item = find(player.inventory, "item_id", payload["item_id"])
    if item is None:
        return f"You do not carry the item '{payload['item_id']}'."
    if item["type"] != "CONSUMABLE":
        return f"{item['name']} cannot be used. Equip it instead."
    return None


def illegal_equip(_session, player, payload):
    item = find(player.inventory, "item_id", payload["item_id"])
    if item is None:
        return f"You do not carry the item '{payload['item_id']}'."
    if item["type"] != "EQUIPMENT":
        return f"{item['name']} cannot be worn."
    worn = dict(player.equipment)
    worn[item["slot"]] = item
    return too_heavy(player, worn)


def illegal_unequip(_session, player, payload):
    slot = payload["slot"]
    if player.equipment[slot] is None:
        return f"Nothing is worn in {slot}."
    worn = dict(player.equipment)
    worn[slot] = None
    return too_heavy(player, worn)


def too_heavy(player, worn):
    item = rules.unmet_requirement(player.base_stats, worn)
    if item is None:
        return None
    return (f"{item['name']} would need {item['min_phys_str']} "
            f"strength without counting itself.")


def illegal_option(session, _player, payload):
    options = session.event["options"]
    if find(options, "option_id", payload["option_id"]) is None:
        return f"Option '{payload['option_id']}' was not offered."
    return None


LEGALITY = {
    "CHOOSE_PATH": illegal_path,
    "USE_ABILITY": illegal_ability,
    "USE_ITEM": illegal_item,
    "EQUIP": illegal_equip,
    "UNEQUIP": illegal_unequip,
    "CHOOSE_OPTION": illegal_option,
}


def find(entries, key, value):
    for entry in entries:
        if entry[key] == value:
            return entry
    return None


# --------------------------------------------------------------------------
# EVALUATE_MOVE: apply the action
# --------------------------------------------------------------------------

def evaluate_move(session, role, payload):
    """Transitions 13 to 17: apply the move, then classify the result."""
    log = []
    action = payload["action"]
    APPLY[action](session, role, payload, log)
    return outcome(session, role, action, log)


def apply_equip(session, role, payload, log):
    player = session.players[role]
    item = find(player.inventory, "item_id", payload["item_id"])
    player.inventory.remove(item)
    old = player.equipment[item["slot"]]
    if old is not None:
        player.inventory.append(old)
    player.equipment[item["slot"]] = item
    fit_to_maximum(player)
    log.append(f"{player.alias} equips {item['name']}.")


def apply_unequip(session, role, payload, log):
    player = session.players[role]
    item = player.equipment[payload["slot"]]
    player.equipment[payload["slot"]] = None
    player.inventory.append(item)
    fit_to_maximum(player)
    log.append(f"{player.alias} takes off {item['name']}.")


def fit_to_maximum(player):
    """HP and MP never exceed the effective maximum."""
    player.hp = min(player.hp, player.stats["max_hp"])
    player.mp = min(player.mp, player.stats["max_mp"])


def apply_path(session, role, payload, log):
    """The party walks on (regeneration), then the encounter starts."""
    picker = session.players[role]
    path = find(session.paths, "path_id", payload["path_id"])
    log.append(f"{picker.alias} chooses: {path['label']}.")
    for walker in ROLES:
        player = session.players[walker]
        hp, mp = rules.regeneration(player.stats)
        hp, mp = gain(player, "hp", hp), gain(player, "mp", mp)
        if hp or mp:
            log.append(f"{player.alias} recovers {hp} HP and {mp} MP "
                       f"on the way.")
    kind, content = session.run[session.floor - 1]["encounters"][
        path["path_id"]]
    session.paths = None
    session.phase = kind
    if kind == "COMBAT":
        session.enemies = rules.spawn_enemies(content)
        session.round = 1
        session.turn_order = [other(role), role]    # non-picker acts first
        names = ", ".join(enemy["name"] for enemy in session.enemies)
        log.append(f"Enemies block the way: {names}.")
    else:
        session.event = rules.event_view(content)
        log.append(f"The party finds: {session.event['title']}.")


def apply_ability(session, role, payload, log):
    caster = session.players[role]
    ability = find(caster.abilities, "ability_id", payload["ability_id"])
    name = ability["name"]
    stats = caster.stats
    caster.mp -= ability["mp_cost"]
    if ability["kind"] == "SPELL" and rules.backfires(
            session.rng, ability, stats):
        lost = min(caster.hp, rules.backfire_damage(ability))
        caster.hp -= lost
        log.append(f"{caster.alias}'s {name} backfires for {lost} damage!")
        if caster.hp == 0:
            log.append(f"{caster.alias} is down!")
        return
    effect, power = rules.ABILITY_EFFECTS[ability["ability_id"]]
    if effect == "HEAL":
        target = session.players[payload["target_id"]]
        was_down = target.hp == 0
        healed = gain(target, "hp", rules.healing(power, stats))
        log.append(f"{caster.alias} casts {name} on {target.alias} "
                   f"for {healed} HP.")
        if was_down and target.hp > 0:
            log.append(f"{target.alias} is back on their feet.")
    elif effect == "RESTORE_MP":
        restored = gain(caster, "mp", rules.mp_restored(power, stats))
        log.append(f"{caster.alias} uses {name} and regains {restored} MP.")
    else:
        if ability["target"] == "ENEMY":
            targets = [find(session.enemies, "enemy_id",
                            payload["target_id"])]
        else:
            targets = living(session)
        verb = "casts" if ability["kind"] == "SPELL" else "uses"
        for enemy in targets:
            strike(session, ability["kind"], power, stats, enemy, log,
                   f"{caster.alias} {verb} {name} on {enemy['name']}")


def strike(session, kind, power, stats, enemy, log, lead):
    """One hit on one enemy.  Only an ATTACK can be dodged."""
    if kind == "ATTACK" and rules.dodges(session.rng, enemy["stats"]):
        log.append(f"{lead}, but it dodges.")
        return
    hurt = rules.damage(kind, power, stats, enemy["stats"])
    enemy["hp"] = max(0, enemy["hp"] - hurt)
    log.append(f"{lead} for {hurt} damage.")
    if enemy["hp"] == 0:
        log.append(f"{enemy['name']} is defeated.")


def apply_item(session, role, payload, log):
    player = session.players[role]
    item = find(player.inventory, "item_id", payload["item_id"])
    player.inventory.remove(item)
    key, amount = rules.CONSUMABLES[item["name"]]
    restored = gain(player, key, amount)
    log.append(f"{player.alias} uses {item['name']} and regains "
               f"{restored} {key.upper()}.")


def apply_option(session, role, payload, log):
    chooser = session.players[role]
    effect, amount, text = rules.event_result(
        session.rng, session.event["event_id"], payload["option_id"])
    log.append(text.format(name=chooser.alias))
    if effect == "LOOT":
        give_loot(session, rules.roll_loot(session.rng), log)
    elif effect == "HURT":
        lost = min(amount, chooser.hp - 1)      # an event never downs
        chooser.hp -= lost
        log.append(f"{chooser.alias} loses {lost} HP.")
    elif effect in ("HEAL_ALL", "MP_ALL"):
        key = "hp" if effect == "HEAL_ALL" else "mp"
        for target in ROLES:
            player = session.players[target]
            restored = gain(player, key, amount)
            log.append(f"{player.alias} regains {restored} {key.upper()}.")


def give_loot(session, name, log):
    """Loot goes to a random player and shows up in the next update."""
    if name is None:
        return
    player = session.players[rules.loot_recipient(session.rng)]
    player.inventory.append(new_item(session, name))
    log.append(f"{player.alias} receives: {name}.")


APPLY = {
    "CHOOSE_PATH": apply_path,
    "USE_ABILITY": apply_ability,
    "USE_ITEM": apply_item,
    "EQUIP": apply_equip,
    "UNEQUIP": apply_unequip,
    "CHOOSE_OPTION": apply_option,
}


# --------------------------------------------------------------------------
# EVALUATE_MOVE: classify the result (the "outcome" choice of the diagram)
# --------------------------------------------------------------------------

def outcome(session, role, action, log):
    """Pick the transition that follows an applied move (13 to 17)."""
    if action in FREE_ACTIONS:
        return free_action(session, log)
    if action == "CHOOSE_PATH":
        return turn_passes(session, role, log)
    if session.phase == "EVENT":
        if action == "CHOOSE_OPTION":           # an event ends in one step
            return encounter_cleared(session, log)
        return turn_passes(session, role, log)
    if not standing(session):
        return party_defeated(session, 17, log)
    if not living(session):
        if session.floor == session.final_floor:
            return boss_defeated(session, log)
        return encounter_cleared(session, log)
    first, second = session.turn_order
    if role == first and session.players[second].hp > 0:
        return turn_passes(session, role, log)
    return enemy_turn(session, log)


def free_action(session, log):
    """Transition 13: EQUIP or UNEQUIP, the same player keeps the turn."""
    fire(session, 13)
    session.state = PLAYER_TURN
    return Result(update(session, log))


def turn_passes(session, role, log):
    """Transition 14: the encounter goes on with the other player."""
    fire(session, 14)
    session.active_player = other(role)
    session.state = PLAYER_TURN
    return Result(update(session, log))


def encounter_cleared(session, log):
    """Transition 16: next floor, and the path picker alternates."""
    fire(session, 16)
    if session.phase == "COMBAT":
        revive_downed(session, log)
        give_loot(session, rules.roll_combat_loot(session.rng), log)
    session.floor += 1
    enter_floor(session)
    session.state = PLAYER_TURN
    log.append(f"The party descends to floor {session.floor}.")
    return Result(update(session, log))


def revive_downed(session, log):
    """A player at 0 HP gets 1 HP when a combat is cleared."""
    for role in ROLES:
        player = session.players[role]
        if player.hp == 0:
            player.hp = 1
            log.append(f"{player.alias} gets back up with 1 HP.")


def boss_defeated(session, log):
    """Transition 17: the final-floor boss is defeated, VICTORY."""
    fire(session, 17)
    revive_downed(session, log)
    return finish(session, "VICTORY", "The party defeated the dungeon boss.",
                  update_first(session, log))


def party_defeated(session, number, log, messages=()):
    """Transitions 17 and 18: both players are at 0 HP, DEFEAT."""
    fire(session, number)
    return finish(session, "DEFEAT",
                  f"The party fell on floor {session.floor}.",
                  list(messages) + update_first(session, log))


def update_first(session, log):
    """The last STATE_UPDATE of a run: nobody is active any more."""
    session.active_player = None
    return update(session, log)


# --------------------------------------------------------------------------
# ENEMY_TURN
# --------------------------------------------------------------------------

def enemy_turn(session, log):
    """Transitions 15, 18 and 19: the round is over and the enemies act."""
    fire(session, 15)
    session.active_player = None                # the enemies are about to act
    session.state = ENEMY_TURN
    messages = update(session, log)
    log = []
    for enemy in living(session):
        targets = standing(session)
        if not targets:
            break
        enemy_acts(session, enemy, session.players[
            rules.enemy_target(session.rng, targets)], log)
    if not standing(session):
        return party_defeated(session, 18, log, messages)
    fire(session, 19)
    session.round += 1
    session.active_player = next(role for role in session.turn_order
                                 if session.players[role].hp > 0)
    session.state = PLAYER_TURN
    return Result(messages + update(session, log))


def enemy_acts(session, enemy, target, log):
    kind, power = rules.enemy_attack(enemy["name"])
    if kind == "ATTACK" and rules.dodges(session.rng, target.stats):
        log.append(f"{target.alias} dodges {enemy['name']}'s attack.")
        return
    hurt = min(target.hp, rules.damage(kind, power, enemy["stats"],
                                       target.stats))
    target.hp -= hurt
    verb = "hits" if kind == "ATTACK" else "curses"
    log.append(f"{enemy['name']} {verb} {target.alias} for {hurt} damage.")
    if target.hp == 0:
        log.append(f"{target.alias} is down!")


# --------------------------------------------------------------------------
# Departures, GAME_OVER and CLEANUP
# --------------------------------------------------------------------------

def departure(session, role, leaving):
    """Transitions 4, 20, 24 and 27: a client left the lobby or a run."""
    if role is None:
        return Result()                         # it holds no seat (any more)
    if session.state == WAITING_FOR_PLAYERS:
        fire(session, 4)
        session.players[role] = None
        return Result()
    if leaving.cause in QUIT_CAUSES:
        fire(session, 20)
        alias = session.players[role].alias
        return finish(session, "ABORTED", f"{alias} left the game.", [],
                      remaining=connected_roles(session, leaving=role))
    return connection_lost(session, role, leaving.now)


def connection_lost(session, role, now):
    """Transitions 24 and 27: hold the seat and pause the run."""
    player = session.players[role]
    player.conn, player.status = None, TEMPORARILY_DISCONNECTED
    player.deadline = now + protocol.GRACE_PERIOD
    if session.state == PAUSED:
        fire(session, 27)
        return Result()
    fire(session, 24)
    session.state, session.resume_state = PAUSED, session.state
    log = [f"{player.alias} lost connection. The game is paused for up to "
           f"{protocol.GRACE_PERIOD:g} seconds while {player.alias} "
           f"rejoins."]
    return Result([(other(role), "STATE_UPDATE", snapshot(session, log))])


def grace_check(session, now):
    """Transition 28: a lost player did not rejoin in time, ABORTED."""
    if session.state != PAUSED:
        return Result()
    late = [role for role in ROLES
            if away(session, role) and now >= session.players[role].deadline]
    if not late:
        return Result()
    fire(session, 28)
    alias = session.players[late[0]].alias
    return finish(session, "ABORTED",
                  f"{alias} did not rejoin within "
                  f"{protocol.GRACE_PERIOD:g} seconds.", [],
                  remaining=connected_roles(session))


def finish(session, result, text, messages, remaining=ROLES):
    """Transition 21: GAME_OVER to every remaining client, then CLEANUP."""
    fire(session, 21)
    session.state = GAME_OVER
    payload = {"outcome": result, "floor_reached": session.floor,
               "final_floor": session.final_floor, "message": text}
    messages = messages + [(role, "GAME_OVER", payload)
                           for role in remaining]
    return Result(messages, close=cleanup(session))


def cleanup(session):
    """Transition 22: close every connection and reset for a new run."""
    fire(session, 22)
    session.state = CLEANUP
    seated = connected_roles(session)      # a lost player has no connection
    reset(session)
    session.state = WAITING_FOR_PLAYERS
    return seated
