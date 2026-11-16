"""Game content and formulas (fsm_specification.md section 8).

Everything that decides a number lives here: the classes, items, enemies
and events, and the damage, healing, regeneration and loot rules.  The
state machine in fsm.py calls these functions and never hard-codes a rule,
so the game can be rebalanced by editing this file and section 8 together.
All randomness comes from the ``rng`` argument (the session's generator).
"""

from protocol import SLOTS, STAT_KEYS, STAT_RANGES

FINAL_FLOOR = 5                 # default depth of the boss floor
PATHS_PER_FLOOR = 3
DODGE_PER_AGILITY = 0.03        # chance to dodge an ATTACK, per agility point
BACKFIRE_CHANCE = 0.5           # when knowledge is below min_knowledge
LOOT_CHANCE = 0.75              # a cleared combat drops one item


def _stats(max_hp, max_mp, phys_str, knowledge, attunement, endurance,
           armor, will, agility):
    return dict(zip(STAT_KEYS, (max_hp, max_mp, phys_str, knowledge,
                                attunement, endurance, armor, will, agility)))


def _ability(ability_id, name, kind, target, mp_cost, min_knowledge,
             description):
    return {"ability_id": ability_id, "name": name, "kind": kind,
            "target": target, "mp_cost": mp_cost,
            "min_knowledge": min_knowledge, "description": description}


# The classes exactly as GAME_START lists them (blueprint section 3.2).
CLASSES = [
    {
        "class_id": "WARRIOR",
        "name": "Warrior",
        "base_stats": _stats(10, 10, 7, 2, 2, 6, 5, 3, 4),
        "starting_items": ["Iron Sword", "Small Potion"],
        "abilities": [
            _ability("strike", "Strike", "ATTACK", "ENEMY", 0, 0,
                     "A solid blow against one enemy."),
            _ability("cleave", "Cleave", "ATTACK", "ALL_ENEMIES", 1, 0,
                     "Sweep your weapon through every enemy."),
        ],
    },
    {
        "class_id": "MAGE",
        "name": "Mage",
        "base_stats": _stats(10, 10, 2, 8, 7, 3, 2, 7, 5),
        "starting_items": ["Oak Staff", "Cloth Robe"],
        "abilities": [
            _ability("firebolt", "Firebolt", "SPELL", "ENEMY", 3, 6,
                     "Hurl a bolt of fire at one enemy."),
            _ability("mend", "Mend", "SPELL", "PLAYER", 2, 5,
                     "Restore health to one player."),
            _ability("jab", "Jab", "ATTACK", "ENEMY", 0, 0,
                     "A weak strike that costs no magicka."),
            _ability("focus", "Focus", "SPELL", "SELF", 0, 0,
                     "Gather your thoughts to restore magicka."),
        ],
    },
]

# What each ability does: (effect, power).  DAMAGE hurts the target or
# targets, HEAL restores HP to the target, RESTORE_MP refills the caster.
# Every class has an ability that costs 0 MP, so a turn is always possible.
ABILITY_EFFECTS = {
    "strike": ("DAMAGE", 2),
    "cleave": ("DAMAGE", 1),
    "firebolt": ("DAMAGE", 2),
    "mend": ("HEAL", 2),
    "jab": ("DAMAGE", 1),
    "focus": ("RESTORE_MP", 2),
}

# Item templates: name -> (type, slot, modifiers, min_phys_str).
ITEMS = {
    "Iron Sword": ("EQUIPMENT", "PRIMARY_WEAPON", {"phys_str": 2}, 5),
    "Oak Staff": ("EQUIPMENT", "PRIMARY_WEAPON", {"knowledge": 1}, 0),
    "Cloth Robe": ("EQUIPMENT", "BODY_ARMOR", {"will": 1}, 0),
    "Wooden Shield": ("EQUIPMENT", "SECONDARY_WEAPON", {"armor": 1}, 3),
    "Leather Cap": ("EQUIPMENT", "HEAD_ARMOR", {"armor": 1}, 0),
    "Great Helm": ("EQUIPMENT", "HEAD_ARMOR",
                   {"armor": 3, "knowledge": -3}, 6),
    "Chain Shirt": ("EQUIPMENT", "BODY_ARMOR", {"armor": 2}, 5),
    "Swift Boots": ("EQUIPMENT", "LOWER_LEG_ARMOR", {"agility": 2}, 0),
    "Amulet of Insight": ("EQUIPMENT", "AMULET", {"knowledge": 1}, 0),
    "Ring of Strength": ("EQUIPMENT", "RIGHT_RING", {"phys_str": 3}, 0),
    "Ring of Warding": ("EQUIPMENT", "LEFT_RING", {"will": 2}, 0),
    "Small Potion": ("CONSUMABLE", None, {}, 0),
    "Mana Vial": ("CONSUMABLE", None, {}, 0),
}

# What USE_ITEM does to the user: name -> (what is restored, amount).
CONSUMABLES = {
    "Small Potion": ("hp", 5),
    "Mana Vial": ("mp", 5),
}

# Loot table: a name listed more often drops more often.
LOOT = ["Small Potion", "Small Potion", "Small Potion", "Mana Vial",
        "Mana Vial", "Wooden Shield", "Leather Cap", "Great Helm",
        "Chain Shirt", "Swift Boots", "Amulet of Insight",
        "Ring of Strength", "Ring of Warding"]

# Enemy templates: name -> (stats, kind of its attack, power of its attack).
ENEMIES = {
    "Cave Rat": (_stats(10, 10, 2, 1, 1, 1, 1, 1, 6), "ATTACK", 2),
    "Goblin": (_stats(20, 10, 4, 1, 1, 2, 2, 1, 3), "ATTACK", 2),
    "Skeleton": (_stats(16, 10, 5, 1, 1, 2, 4, 2, 2), "ATTACK", 2),
    "Cultist": (_stats(14, 10, 2, 6, 3, 2, 1, 5, 3), "SPELL", 2),
    "Dungeon Warden": (_stats(45, 10, 7, 3, 2, 5, 4, 4, 2), "ATTACK", 3),
}
BOSS = ["Dungeon Warden"]

# Combat encounters by depth: (deepest floor the list is used on, groups).
ENCOUNTERS = [
    (1, [["Cave Rat"], ["Goblin"], ["Cave Rat", "Cave Rat"]]),
    (3, [["Goblin", "Cave Rat"], ["Skeleton"], ["Cultist", "Cave Rat"]]),
    (None, [["Skeleton", "Goblin"], ["Cultist", "Skeleton"],
            ["Goblin", "Goblin", "Cave Rat"]]),
]

PATH_LABELS = ["Torch-lit corridor", "Flooded side passage",
               "Unmarked stairwell", "Collapsed tunnel", "Spiral staircase",
               "Narrow crawlway", "Rusted iron gate", "Mossy archway",
               "Bone-strewn hall"]
BOSS_PATH_LABEL = "The Warden's gate"

# Events.  Each option lists its possible results as (weight, effect,
# amount, log text).  Effects: LOOT (an item for a random player), HURT
# (the chooser loses HP but never drops below 1), HEAL_ALL and MP_ALL (both
# players), NOTHING.  "{name}" in a text is replaced by the chooser's alias.
EVENTS = {
    "chest": {
        "title": "A dusty chest",
        "text": "A chest sits in the middle of the room. It is not locked.",
        "options": [
            ("open", "Open the chest", [
                (3, "LOOT", 0, "{name} opens the chest."),
                (1, "HURT", 2, "A dart trap fires as {name} lifts the lid!"),
            ]),
            ("leave", "Leave it alone", [
                (1, "NOTHING", 0, "The party leaves the chest alone."),
            ]),
        ],
    },
    "spring": {
        "title": "A clear spring",
        "text": "Cold water runs out of the rock into a stone basin.",
        "options": [
            ("drink", "Drink from the spring", [
                (1, "HEAL_ALL", 4, "The water is cold and sweet."),
            ]),
            ("rest", "Rest beside it", [
                (1, "MP_ALL", 4, "The party rests by the water."),
            ]),
        ],
    },
    "shrine": {
        "title": "A forgotten shrine",
        "text": "A small altar stands here. Its candles are still lit.",
        "options": [
            ("pray", "Kneel and pray", [
                (1, "HEAL_ALL", 10, "A warm light fills the room."),
                (1, "NOTHING", 0, "Nothing answers {name}'s prayer."),
            ]),
            ("search", "Search behind the altar", [
                (1, "LOOT", 0, "{name} finds something behind the altar."),
                (1, "HURT", 1, "A hidden needle pricks {name}'s hand!"),
            ]),
        ],
    },
}


# --------------------------------------------------------------------------
# Stats and equipment
# --------------------------------------------------------------------------

def clamp_stat(key, value):
    low, high = STAT_RANGES[key]
    return max(low, min(high, value))


def effective_stats(base_stats, equipment):
    """Base stats plus the modifiers of every worn item, clamped."""
    stats = dict(base_stats)
    for item in equipment.values():
        if item:
            for key, change in item["modifiers"].items():
                stats[key] += change
    return {key: clamp_stat(key, value) for key, value in stats.items()}


def unmet_requirement(base_stats, equipment):
    """Return a worn item that is below its min_phys_str, or None.

    An item never counts toward its own requirement: it is checked against
    the base phys_str plus the modifiers of the *other* worn items.
    """
    worn = [item for item in equipment.values() if item]
    total = base_stats["phys_str"] + sum(
        item["modifiers"].get("phys_str", 0) for item in worn)
    for item in worn:
        without_itself = total - item["modifiers"].get("phys_str", 0)
        if without_itself < item["min_phys_str"]:
            return item
    return None


def make_item(name, item_id):
    """Build the wire form of an item from its template."""
    item_type, slot, mods, min_phys_str = ITEMS[name]
    return {"item_id": item_id, "name": name, "type": item_type,
            "slot": slot, "modifiers": dict(mods),
            "min_phys_str": min_phys_str}


def find_class(class_id):
    for game_class in CLASSES:
        if game_class["class_id"] == class_id:
            return game_class
    return None


def empty_equipment():
    return dict.fromkeys(SLOTS)


# --------------------------------------------------------------------------
# Combat
# --------------------------------------------------------------------------

def dodges(rng, defender_stats):
    """An ATTACK misses with a chance of 3% per point of agility."""
    return rng.random() < DODGE_PER_AGILITY * defender_stats["agility"]


def damage(kind, power, attacker_stats, defender_stats):
    """Damage of one hit: at least 1.

    ATTACK: power + phys_str // 2 - armor // 2.
    SPELL:  power + knowledge // 2 - will // 2.
    """
    if kind == "ATTACK":
        offence, defence = attacker_stats["phys_str"], defender_stats["armor"]
    else:
        offence, defence = attacker_stats["knowledge"], defender_stats["will"]
    return max(1, power + offence // 2 - defence // 2)


def backfires(rng, ability, caster_stats):
    """A spell cast below its min_knowledge backfires half of the time."""
    if caster_stats["knowledge"] >= ability["min_knowledge"]:
        return False
    return rng.random() < BACKFIRE_CHANCE


def backfire_damage(ability):
    """A backfiring spell does nothing else and hurts its caster."""
    return max(1, ability["mp_cost"])


def healing(power, caster_stats):
    """HP restored by a HEAL ability."""
    return power + caster_stats["knowledge"] // 2


def mp_restored(power, caster_stats):
    """MP restored by a RESTORE_MP ability."""
    return power + caster_stats["attunement"] // 2


def regeneration(stats):
    """(HP, MP) a player regains while walking to the next encounter."""
    return (max(1, stats["endurance"] // 2),
            max(1, stats["attunement"] // 2))


def spawn_enemies(names):
    """Fresh enemies at full HP, with ids e1, e2, ... for one encounter."""
    return [{"enemy_id": f"e{number}", "name": name,
             "hp": ENEMIES[name][0]["max_hp"], "stats": dict(ENEMIES[name][0])}
            for number, name in enumerate(names, start=1)]


def enemy_attack(name):
    """(kind, power) of the attack an enemy uses."""
    return ENEMIES[name][1:]


def enemy_target(rng, standing_roles):
    """An enemy attacks one random player who is above 0 HP."""
    return rng.choice(standing_roles)


# --------------------------------------------------------------------------
# Run generation, events and loot
# --------------------------------------------------------------------------

def generate_run(rng, final_floor=FINAL_FLOOR):
    """Lay out every floor of a run.

    Returns a list with one entry per floor.  Each entry has ``paths`` (the
    wire form shown to the players) and ``encounters``, which maps a
    path_id to ("COMBAT", [enemy names]) or ("EVENT", event_id).  The last
    floor has a single path that leads to the boss.
    """
    run = []
    for floor in range(1, final_floor):
        kinds = ["COMBAT", "EVENT", "UNKNOWN"][:PATHS_PER_FLOOR]
        rng.shuffle(kinds)
        labels = rng.sample(PATH_LABELS, len(kinds))
        paths, encounters = [], {}
        for path_id, (kind, label) in enumerate(zip(kinds, labels)):
            paths.append({"path_id": path_id, "label": label, "kind": kind})
            real = rng.choice(["COMBAT", "EVENT"]) if kind == "UNKNOWN" \
                else kind
            if real == "COMBAT":
                encounters[path_id] = ("COMBAT", list(rng.choice(
                    encounter_table(floor))))
            else:
                encounters[path_id] = ("EVENT", rng.choice(sorted(EVENTS)))
        run.append({"paths": paths, "encounters": encounters})
    run.append({
        "paths": [{"path_id": 0, "label": BOSS_PATH_LABEL,
                   "kind": "COMBAT"}],
        "encounters": {0: ("COMBAT", list(BOSS))},
    })
    return run


def encounter_table(floor):
    for deepest, groups in ENCOUNTERS:
        if deepest is None or floor <= deepest:
            return groups
    return ENCOUNTERS[-1][1]


def event_view(event_id):
    """The wire form of an event (blueprint section 3.2)."""
    event = EVENTS[event_id]
    return {"event_id": event_id, "title": event["title"],
            "text": event["text"],
            "options": [{"option_id": option_id, "label": label}
                        for option_id, label, _ in event["options"]]}


def event_result(rng, event_id, option_id):
    """Roll the result of an option: (effect, amount, log text)."""
    for candidate, _, results in EVENTS[event_id]["options"]:
        if candidate == option_id:
            weights = [weight for weight, _, _, _ in results]
            _, effect, amount, text = rng.choices(results, weights)[0]
            return effect, amount, text
    raise KeyError(option_id)


def roll_combat_loot(rng):
    """The item name a cleared combat drops, or None."""
    return roll_loot(rng) if rng.random() < LOOT_CHANCE else None


def roll_loot(rng):
    return rng.choice(LOOT)


def loot_recipient(rng):
    """Loot goes to a randomly chosen player (a coin flip)."""
    return rng.choice(["P1", "P2"])
