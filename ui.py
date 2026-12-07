"""Text screens and command parsing for the client.

Everything here is a pure function of the last messages the server sent.
The client never computes a game result: it draws the STATE_UPDATE
snapshot and turns what the player types into a message for the server,
which stays the only judge of what is allowed.
"""

from dataclasses import dataclass

from protocol import GRACE_PERIOD, SLOTS

WIDTH = 66
RULE = "=" * WIDTH
THIN = "-" * WIDTH
SHORT_STATS = (("phys_str", "STR"), ("knowledge", "KNO"),
               ("attunement", "ATT"), ("endurance", "END"), ("armor", "ARM"),
               ("will", "WIL"), ("agility", "AGI"))
TARGET_TEXT = {"ENEMY": "one enemy", "ALL_ENEMIES": "all enemies",
               "PLAYER": "one player", "SELF": "yourself"}
HELP = [
    "Commands:",
    "  <number>            choose a class, a path, an ability or an option",
    "  <number> <target>   use an ability on that enemy number",
    "                      (healing ability: 1 = Player 1, 2 = Player 2)",
    "  use <number>        use a consumable from your bag (costs your turn)",
    "  equip <number>      wear an item from your bag (free action)",
    "  unequip <number>    take off a worn item (free action)",
    "  inv                 show your bag and what you wear",
    "  stats               show both players' stats and abilities",
    "  help                show this list",
    "  quit                leave the game (this ends the run for both)",
    "  Ctrl+C              drop out; the run waits while you run the",
    f"                      client again with the same name (up to "
    f"{GRACE_PERIOD} s)",
]


@dataclass
class View:
    """What this client knows: only what the server has told it."""

    alias: str
    role: str = None
    partner: str = None
    classes: list = None
    state: dict = None


class BadCommand(Exception):
    """The typed text cannot be turned into a message."""


# --------------------------------------------------------------------------
# Screens
# --------------------------------------------------------------------------

def bar(value, maximum, width=10):
    """A text gauge such as [######----]."""
    filled = 0 if maximum <= 0 else round(width * value / maximum)
    filled = max(0, min(width, filled))
    if value > 0 and filled == 0:
        filled = 1
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def player_number(role):
    return "Player 1" if role == "P1" else "Player 2"


def stat_line(stats):
    numbers = "  ".join(f"{short} {stats[key]}" for key, short in SHORT_STATS)
    return f"HP {stats['max_hp']}  MP {stats['max_mp']}  {numbers}"


def ability_line(number, ability):
    return (f"  {number}) {ability['name']:<9} {ability['mp_cost']} MP  "
            f"{TARGET_TEXT[ability['target']]:<11} "
            f"{ability['description']}")


def item_text(item):
    if item["type"] == "CONSUMABLE":
        return f"{item['name']} (use)"
    changes = ", ".join(f"{key} {change:+d}"
                        for key, change in item["modifiers"].items())
    need = (f", needs STR {item['min_phys_str']}"
            if item["min_phys_str"] else "")
    return f"{item['name']} ({item['slot']}: {changes}{need})"


def lobby(view):
    return [f"You are {player_number(view.role)} ({view.alias}).",
            "Waiting for Player 2 to join..."]


def banner(view, title):
    return [RULE, f" {title} - you are {player_number(view.role)} "
                  f"({view.alias}). Your partner is {view.partner}.", RULE]


def class_list(view):
    lines = [" Classes:"]
    for number, game_class in enumerate(view.classes, start=1):
        lines.append(f" {number}) {game_class['name']}: "
                     f"{stat_line(game_class['base_stats'])}")
        lines.append("      Starts with: "
                     + ", ".join(game_class["starting_items"]))
        for ability in game_class["abilities"]:
            lines.append(f"      {ability['name']} ({ability['mp_cost']} "
                         f"MP): {ability['description']}")
    return lines


def game_start(view):
    return (banner(view, "GAME START") + class_list(view)
            + [THIN, " >>> Choose your class: type its number and press "
                     "Enter. <<<"])


def resumed(view):
    """The first screen after a rejoin (STATE_RESUME)."""
    lines = banner(view, "GAME RESUMED")
    me = view.state["players"][view.role]
    if view.state["phase"] == "CLASS_SELECT" and me["class_id"] is None:
        lines += class_list(view)
    return lines + screen(view)


def class_name(view, class_id):
    for game_class in view.classes or []:
        if game_class["class_id"] == class_id:
            return game_class["name"]
    return class_id or "choosing..."


def party(view):
    """The shared score: both players' HP and MP."""
    lines = [" PARTY" + " " * 23 + "HP" + " " * 17 + "MP"]
    for role in ("P1", "P2"):
        player = view.state["players"][role]
        you = "you>" if role == view.role else "    "
        who = (f"{player['alias']} "
               f"({class_name(view, player['class_id'])})")
        if player["hp"] is None:
            lines.append(f" {you} {role[1]}) {who}")
            continue
        stats = player["effective_stats"]
        down = "  DOWN" if player["hp"] == 0 else ""
        lines.append(
            f" {you} {role[1]}) {who:<18} "
            f"{bar(player['hp'], stats['max_hp'])} "
            f"{player['hp']:>2}/{stats['max_hp']:<3} "
            f"{bar(player['mp'], stats['max_mp'])} "
            f"{player['mp']:>2}/{stats['max_mp']}{down}")
    return lines


def screen(view):
    """The full screen for the latest STATE_UPDATE."""
    state = view.state
    if state["phase"] == "CLASS_SELECT":
        return ([THIN] + [f" * {entry}" for entry in state["log"]]
                + party(view) + [THIN] + turn_status(view))
    title = f" FLOOR {state['floor']} of {state['final_floor']}"
    if state["round"]:
        title += f"  |  COMBAT, round {state['round']}"
    else:
        title += f"  |  {state['phase']}"
    lines = [RULE, title, THIN] + party(view)
    if state["enemies"]:
        lines.append(" ENEMIES")
        for number, enemy in enumerate(state["enemies"], start=1):
            maximum = enemy["stats"]["max_hp"]
            status = "  defeated" if enemy["hp"] == 0 else ""
            lines.append(f"      {number}) {enemy['name']:<18} "
                         f"{bar(enemy['hp'], maximum)} "
                         f"{enemy['hp']:>2}/{maximum}{status}")
    if state["log"]:
        lines.append(THIN)
        lines += [f" * {entry}" for entry in state["log"]]
    lines.append(THIN)
    if state["paths"]:
        lines.append(" Paths ahead:")
        lines += [f"  {number}) {path['label']} ({path['kind'].lower()})"
                  for number, path in enumerate(state["paths"], start=1)]
    if state["event"]:
        lines += [f" {state['event']['title']}",
                  f" {state['event']['text']}"]
        lines += [f"  {number}) {option['label']}" for number, option
                  in enumerate(state["event"]["options"], start=1)]
    return lines + turn_status(view)


def turn_status(view):
    """Whose turn it is, and what this player can type now."""
    state = view.state
    me = state["players"][view.role]
    partner = state["players"][other(view.role)]
    if not partner["connected"]:
        return [f" {partner['alias']} lost connection. The game is paused "
                f"until they rejoin (up to {GRACE_PERIOD} s).",
                " (you can still type: inv, stats, help, quit)"]
    if state["phase"] == "CLASS_SELECT":
        if me["class_id"] is None:
            return [" >>> Choose your class: type its number. <<<"]
        return [f" Waiting for {player_number(other(view.role))} "
                f"({view.partner}) to choose a class..."]
    active = state["active_player"]
    if active is None:
        fighting = (any(enemy["hp"] > 0 for enemy in state["enemies"])
                    and any(player["hp"] > 0
                            for player in state["players"].values()))
        return [" The enemies are about to act..."] if fighting else []
    if active != view.role:
        return [f" Waiting for {player_number(active)} "
                f"({state['players'][active]['alias']})...",
                " (you can still type: inv, stats, help, quit)"]
    lines = [" >>> YOUR TURN <<<"]
    if state["phase"] == "PATH":
        lines.append(" Choose a path: type its number.")
    elif state["phase"] == "EVENT":
        lines.append(" Choose an option: type its number.")
    else:
        lines += [ability_line(number, ability) for number, ability
                  in enumerate(me["abilities"], start=1)]
        lines.append(" Type an ability number, then an enemy number if "
                     "needed (example: 1 2).")
    if me["inventory"]:
        bag = "  ".join(f"{number}) {item['name']}" for number, item
                        in enumerate(me["inventory"], start=1))
        lines.append(f" Your bag: {bag}")
    lines.append(" Also: use <n>, equip <n>, unequip <n>, inv, stats, "
                 "help, quit")
    return lines


def inventory(view):
    me = view.state["players"][view.role]
    lines = [" Your bag:"]
    lines += [f"  {number}) {item_text(item)}" for number, item
              in enumerate(me["inventory"], start=1)] or ["  (empty)"]
    lines.append(" You are wearing:")
    lines += [f"  {number}) {item_text(item)}" for number, item
              in enumerate(worn_items(me), start=1)] or ["  (nothing)"]
    return lines


def stats(view):
    lines = []
    for role in ("P1", "P2"):
        player = view.state["players"][role]
        lines.append(f" {player_number(role)} {player['alias']} "
                     f"({class_name(view, player['class_id'])})")
        if player["effective_stats"] is None:
            continue
        lines.append(f"   {stat_line(player['effective_stats'])}")
        lines += ["   " + ability_line(number, ability).strip()
                  for number, ability
                  in enumerate(player["abilities"], start=1)]
    return lines


def error(payload):
    lines = [f" [SERVER] {payload['reason']}: {payload['detail']}"]
    if payload["fatal"]:
        lines.append(" The server is closing this connection.")
    return lines


def game_over(view, payload):
    """The final score summary."""
    titles = {"VICTORY": "VICTORY!", "DEFEAT": "DEFEAT",
              "ABORTED": "RUN ABORTED"}
    lines = [RULE, f" GAME OVER - {titles[payload['outcome']]}",
             f" {payload['message']}", THIN,
             f" Final score: reached floor {payload['floor_reached']} "
             f"of {payload['final_floor']}"]
    if view.state and view.state["phase"] != "CLASS_SELECT":
        lines += party(view)
    lines += [RULE, " Press Enter to exit."]
    return lines


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def other(role):
    return "P2" if role == "P1" else "P1"


def worn_items(player):
    return [player["equipment"][slot] for slot in SLOTS
            if player["equipment"][slot]]


def pick(entries, word, what):
    """Entry number ``word`` (counted from 1) of a list shown on screen."""
    if not word.isdigit() or not 1 <= int(word) <= len(entries):
        if not entries:
            raise BadCommand(f"There is no {what} to choose.")
        raise BadCommand(f"No such {what}: type a number from 1 to "
                         f"{len(entries)}.")
    return entries[int(word) - 1]


def interpret(text, view):
    """Turn typed text into an action.

    Returns ("send", msg_type, payload), ("show", lines) or ("quit",).
    Raises BadCommand with a message for the player.
    """
    words = text.split()
    if not words:
        return "show", []
    command, arguments = words[0].lower(), words[1:]
    if command in ("quit", "exit"):
        return ("quit",)
    if command in ("help", "?"):
        return "show", HELP
    if view.classes is None:
        raise BadCommand("The game has not started yet. Waiting for "
                         "Player 2...")
    if view.state is None or view.state["phase"] == "CLASS_SELECT":
        if command.isdigit():
            game_class = pick(view.classes, command, "class")
            return "send", "PICK_CLASS", {"class_id": game_class["class_id"]}
        if command in ("inv", "stats") and view.state:
            return "show", stats(view)
        raise BadCommand("Type the number of a class.")
    me = view.state["players"][view.role]
    if command in ("inv", "bag", "i"):
        return "show", inventory(view)
    if command == "stats":
        return "show", stats(view)
    if command in ("use", "equip", "unequip"):
        if len(arguments) != 1:
            raise BadCommand(f"Type: {command} <number>  (see: inv)")
        if command == "unequip":
            item = pick(worn_items(me), arguments[0], "worn item")
            return "send", "MOVE", {"action": "UNEQUIP",
                                    "slot": item["slot"]}
        item = pick(me["inventory"], arguments[0], "bag item")
        action = "USE_ITEM" if command == "use" else "EQUIP"
        return "send", "MOVE", {"action": action, "item_id": item["item_id"]}
    if command.isdigit():
        return "send", "MOVE", numbered_move(view, me, command, arguments)
    raise BadCommand(f"Unknown command '{words[0]}'. Type help for the "
                     f"list.")


def numbered_move(view, me, number, arguments):
    """A bare number means: path, option or ability, by phase."""
    state = view.state
    if state["phase"] == "PATH":
        path = pick(state["paths"], number, "path")
        return {"action": "CHOOSE_PATH", "path_id": path["path_id"]}
    if state["phase"] == "EVENT":
        option = pick(state["event"]["options"], number, "option")
        return {"action": "CHOOSE_OPTION", "option_id": option["option_id"]}
    ability = pick(me["abilities"], number, "ability")
    payload = {"action": "USE_ABILITY", "ability_id": ability["ability_id"]}
    if ability["target"] == "ENEMY":
        alive = [enemy for enemy in state["enemies"] if enemy["hp"] > 0]
        if arguments:
            enemy = pick(state["enemies"], arguments[0], "enemy")
        elif len(alive) == 1:
            enemy = alive[0]                # only one choice: no need to ask
        else:
            raise BadCommand(f"{ability['name']} needs a target. Type: "
                             f"{number} <enemy number>")
        payload["target_id"] = enemy["enemy_id"]
    elif ability["target"] == "PLAYER":
        if not arguments or arguments[0] not in ("1", "2"):
            raise BadCommand(f"{ability['name']} needs a target. Type: "
                             f"{number} 1 (Player 1) or {number} 2 "
                             f"(Player 2)")
        payload["target_id"] = "P" + arguments[0]
    return payload
