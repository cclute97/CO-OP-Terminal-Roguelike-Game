# Application Protocol Blueprint

- **Game:** Two-player cooperative text roguelike. The server-side state machine is in `fsm_specification.md`.
- **Transport:** TCP, one connection per player.
- **Encoding:** UTF-8 JSON, one message per line (newline-delimited).
- **Authority:** The server is authoritative. Clients send choices. The server validates them, owns all game state and all randomness, and tells both clients the result.

This document defines the wire format: how messages are delimited on the TCP byte stream, the schema of every message type, how invalid messages are answered, and how connections end. State names such as `WAITING_FOR_PLAYERS` and `PLAYER_TURN` refer to the FSM. On the wire, players are identified by the role strings `"P1"` and `"P2"` (Player 1 and Player 2 in the FSM document). The first client to send a valid `CONNECT` is `"P1"`.

## 1. Message Summary

| Message | Direction | Accepted in (client messages) or sent when (server messages) | Purpose |
| --- | --- | --- | --- |
| `CONNECT` | Client -> Server | `WAITING_FOR_PLAYERS` | Join the game with an alias |
| `LOBBY_WAIT` | Server -> first client | After the first valid `CONNECT` | Confirm the seat and say the server is waiting for a second player |
| `GAME_START` | Server -> both clients | On entering `GAME_START` | Announce the game, assign roles, list the starting classes |
| `PICK_CLASS` | Client -> Server | `CLASS_SELECT` | Choose a starting class |
| `MOVE` | Client -> Server | `PLAYER_TURN` | Every gameplay action: choose a path, use an ability or an item, equip an item, choose an event option |
| `STATE_UPDATE` | Server -> both clients | After each accepted `PICK_CLASS`, each accepted `MOVE`, and each enemy turn | Full snapshot of the game |
| `ERROR` | Server -> one client | Whenever a message is rejected | Say why, to the sender only |
| `GAME_OVER` | Server -> every connected client | On entering `GAME_OVER` | Report `VICTORY`, `DEFEAT` or `ABORTED` |
| `DISCONNECT` | Client -> Server | Any state | Orderly departure |

Typical session (Note: Step 11 can lead to a combat action, or an event where you make a decision):

| Step | From -> To | Message | Server state afterwards |
| --- | --- | --- | --- |
| 1 | Alice -> Server | `CONNECT` | `WAITING_FOR_PLAYERS` |
| 2 | Server -> Alice | `LOBBY_WAIT` | `WAITING_FOR_PLAYERS` |
| 3 | Bob -> Server | `CONNECT` | `GAME_START` |
| 4 | Server -> Alice, Bob | `GAME_START` | `CLASS_SELECT` |
| 5 | Alice -> Server | `PICK_CLASS` | `CLASS_SELECT` |
| 6 | Server -> Alice, Bob | `STATE_UPDATE` (phase `CLASS_SELECT`) | `CLASS_SELECT` |
| 7 | Bob -> Server | `PICK_CLASS` | `PLAYER_TURN`, sub-state `PATH_SELECT`, Alice active |
| 8 | Server -> Alice, Bob | `STATE_UPDATE` (phase `PATH`) | |
| 9 | Alice -> Server | `MOVE` `EQUIP` (free action) | `PLAYER_TURN`, Alice still active |
| 10 | Server -> Alice, Bob | `STATE_UPDATE` | |
| 11 | Alice -> Server | `MOVE` `CHOOSE_PATH` | `PLAYER_TURN`, sub-state `COMBAT_ACTION`, round 1, Bob acts first |
| 12 | Server -> Alice, Bob | `STATE_UPDATE` (phase `COMBAT`) | |
| 13 | Bob -> Server | `MOVE` `USE_ABILITY` | `PLAYER_TURN`, Alice acts second |
| 14 | Server -> Alice, Bob | `STATE_UPDATE` | |
| 15 | Alice -> Server | `MOVE` `USE_ABILITY` | `ENEMY_TURN` (both players have acted) |
| 16 | Server -> Alice, Bob | `STATE_UPDATE` (`active_player` is null: the enemies are about to act) | |
| 17 | Server -> Alice, Bob | `STATE_UPDATE` after the enemies have acted | `PLAYER_TURN`, round 2, Bob acts first |
| ... | | Rounds repeat until the encounter ends, then floor by floor | |
| n | Server -> Alice, Bob | `STATE_UPDATE`, then `GAME_OVER` | `GAME_OVER`, then `CLEANUP` |
| n+1 | Server | Closes both sockets | `WAITING_FOR_PLAYERS` |

## 2. Framing

TCP delivers a continuous byte stream with no message boundaries. A single `recv()` can return part of a message, exactly one message, or several messages at once, so neither side may assume that one `send()` equals one `recv()`. Every message therefore carries an explicit end marker. This end marker will be a newline.

### 2.1 Framing rule

- A message is one JSON object, serialised compactly (no pretty-printing, no spaces after `:` or `,`), encoded as UTF-8, and terminated by a single LF byte (`0x0A`, written `\n` in this document). Senders never use CRLF.
- The LF is the only delimiter. JSON requires control characters inside strings to be escaped, so a newline inside a string is written as the two characters `\n` and a raw `0x0A` can never appear inside a message. In Python, `json.dumps(msg, separators=(",", ":"))` produces this form.
- Receivers split the stream on the byte `0x0A` only, then decode each line.
- Senders use `sendall()`, in the connection's writer thread (section 6.4), because `send()` may write only part of the data.
- There is no length field or other header. The message is exactly the bytes before the LF.
- A message is at most `MAX_LINE = 65536` bytes, not counting the LF.

Why newline-delimited JSON:

- It seems pretty simple to implement!

The trade-off is that payloads must be text and receivers need the `MAX_LINE` guard.

### 2.2 Receiver extraction logic

1. Keep one byte buffer per connection.
2. Call `recv()`. A return of 0 bytes means the peer closed the connection (EOF, see section 6). Stop reading.
3. Append the chunk to the buffer.
4. While the buffer contains an LF: cut everything before the first LF off as one line, discard the LF, and process the line (decode, parse, validate, see section 5).
5. Whatever remains contains no LF. It is the start of a message that has not fully arrived. Keep it for the next `recv()`.
6. If that remainder is longer than `MAX_LINE`, framing has failed (section 2.4).

The same loop handles both TCP effects. Coalescing (several messages in one chunk) makes step 4 repeat. Fragmentation (one message split across chunks) is handled by step 5 carrying the partial message over.

```python
import json
import time

MAX_LINE = 65536


class FramingError(Exception):
    pass


def read_lines(sock):
    """Yield each complete line (bytes, without the LF). Returns when the peer closes (EOF)."""
    buf = bytearray()
    while True:
        chunk = sock.recv(4096)
        if not chunk:                      # b"" means EOF: the peer closed its end
            return
        buf += chunk
        while (i := buf.find(b"\n")) != -1:
            line = bytes(buf[:i])
            del buf[:i + 1]
            if len(line) > MAX_LINE:
                raise FramingError("line too long")
            if line.strip():               # ignore empty lines
                yield line
        if len(buf) > MAX_LINE:
            raise FramingError("no newline within MAX_LINE bytes")


MESSAGE_TYPES = ("CONNECT", "LOBBY_WAIT", "GAME_START", "PICK_CLASS", "MOVE",
                 "STATE_UPDATE", "ERROR", "GAME_OVER", "DISCONNECT")


def encode(msg_type, payload, timestamp=None):
    if msg_type not in MESSAGE_TYPES or not isinstance(payload, dict):
        raise ValueError("bad message")
    msg = {"msg_type": msg_type,
           "timestamp": int(time.time()) if timestamp is None else timestamp,
           "payload": payload}
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
```

### 2.3 Wire examples

Bob's turn. He equips two items (free actions) and then casts Firebolt. The client writes three messages back to back. The logical stream, with each LF shown as `\n`:

```text
{"msg_type":"MOVE","timestamp":1727000100,"payload":{"action":"EQUIP","item_id":"i3"}}\n
{"msg_type":"MOVE","timestamp":1727000101,"payload":{"action":"EQUIP","item_id":"i4"}}\n
{"msg_type":"MOVE","timestamp":1727000102,"payload":{"action":"USE_ABILITY","ability_id":"firebolt","target_id":"e1"}}\n
```

The three lines are 86, 86 and 118 bytes, plus one LF each, so the stream is 293 bytes. The receiving server's `recv()` calls are free to split it anywhere. Here is one possible delivery:

```text
recv() #1 returned 127 bytes
  chunk:      {"msg_type":"MOVE","timestamp":1727000100,"payload":{"action":"EQUIP","item_id":"i3"}}\n{"msg_type":"MOVE","timestamp":172700010
  extracted:  message 1 (EQUIP i3), 86 bytes plus the LF
  leftover:   40 bytes, the start of message 2: {"msg_type":"MOVE","timestamp":172700010

recv() #2 returned 77 bytes
  chunk:      1,"payload":{"action":"EQUIP","item_id":"i4"}}\n{"msg_type":"MOVE","timestamp"
  buffer:     40 leftover bytes + 77 new bytes = 117 bytes
  extracted:  message 2 (EQUIP i4), 86 bytes plus the LF
  leftover:   30 bytes, the start of message 3: {"msg_type":"MOVE","timestamp"

recv() #3 returned 89 bytes
  chunk:      :1727000102,"payload":{"action":"USE_ABILITY","ability_id":"firebolt","target_id":"e1"}}\n
  buffer:     30 leftover bytes + 89 new bytes = 119 bytes
  extracted:  message 3 (USE_ABILITY firebolt on e1), 118 bytes plus the LF
  leftover:   0 bytes
```

This one delivery shows both effects. `recv()` #1 holds one whole message plus the start of another (coalescing). Message 2 and message 3 each arrive in two pieces (fragmentation). Message 3 is not processed until the LF in `recv()` #3 arrives. If all 293 bytes arrive in one `recv()`, step 4 simply runs three times. If they arrive one byte at a time, the buffer grows until each LF arrives. The messages that come out are identical in every case.

A `STATE_UPDATE` carries both players' stats and inventories, so it is the message most likely to exceed one TCP segment (about 1448 bytes of payload on Ethernet) and arrive in pieces.

### 2.4 Limits and malformed input

- **Too long:** if a line exceeds `MAX_LINE` bytes, or the buffer exceeds `MAX_LINE` with no LF in it, the server sends `ERROR` (`MALFORMED`, `fatal: true`) and closes the connection. It treats this as a disconnect.
- **Empty lines:** ignored. A whitespace-only line, such as Enter pressed in `telnet`, does nothing. A trailing `\r` is ordinary JSON whitespace and is accepted.
- **Bad content:** a complete line that is not valid UTF-8 or not valid JSON gets `ERROR` (`MALFORMED`, `fatal: false`). The stream stays in sync because the next LF re-establishes the boundary.
- **Truncated message:** if the peer closes while the buffer holds a partial line, the partial line is discarded.

## 3. Message Envelope and Common Types

### 3.1 Envelope

Every message has the same three top-level keys.

| Key | Type | Required | Description |
| --- | --- | --- | --- |
| `msg_type` | string | yes | One of the nine message names, upper case, exactly as in section 1 |
| `timestamp` | int | yes | Unix epoch seconds when the sender created the message. Informational, for logging; the server never rejects a message because of its timestamp |
| `payload` | object | yes | The fields for this `msg_type` (section 4). `{}` when a message has no fields |

Extra keys are ignored. There is no sender field: the server identifies the sender by the socket (the seat), so a client cannot impersonate the other player.

Samples in this document are sometimes pretty-printed for reading. On the wire every message is compact JSON on one line.

### 3.2 Common types

**Role:** the string `"P1"` or `"P2"`.

**Slot:** the string `"PRIMARY_WEAPON"`, `"SECONDARY_WEAPON"`, `"HEAD_ARMOR"`, `"BODY_ARMOR"`, `"HAND_ARMOR"`, `"UPPER_LEG_ARMOR"`, `"LOWER_LEG_ARMOR"`, `"AMULET"`, `"RIGHT_RING"`, or `"LEFT_RING"`.

**Stats:** an object with nine int keys, all always present. Min = 1, Max = 10, except `max_hp` and `max_mp`, which start at 10 and can scale up to 100.

| Key | Type | Description |
| --- | --- | --- |
| `max_hp` | int | Maximum hit points | 
| `max_mp` | int | Maximum magicka points | 
| `phys_str` | int | Damage done with weapons. Certain weapons require a level of `phys_str` to equip (see `min_phys_str` on Item) |
| `knowledge` | int | More powerful spells require high knowledge level, or they could backfire |  
| `attunement` | int | Determines rate of magicka replenishment | 
| `endurance` | int | Determines rate of health replenishment |  
| `armor` | int | Physical Damage reduction | 
| `will` | int | Magical Damage reduction | 
| `agility` | int | Ability to dodge attacks |  

**Item**

| Key | Type | Description |
| --- | --- | --- |
| `item_id` | string | Unique within a run, assigned by the server (for example `"i3"`) |
| `name` | string | Display name |
| `type` | string | `"EQUIPMENT"` or `"CONSUMABLE"` |
| `slot` | Slot or null | The slot an equipment item fits; null for consumables |
| `modifiers` | object | Stat name -> int change, applied only while the item is worn. `{}` for consumables |
| `min_phys_str` | int | The `phys_str` a character needs to wear the item. It is checked against the character's base `phys_str` plus the `modifiers` of the other worn items, so a strength item can unlock a heavy weapon, but an item never counts toward its own requirement. Every worn item must always meet its requirement. 0 for no requirement, and always 0 for consumables |

**Ability** (an attack or a spell a character can use with `USE_ABILITY`)

| Key | Type | Description |
| --- | --- | --- |
| `ability_id` | string | Unique within the character's list (for example `"firebolt"`); the value a client sends in `USE_ABILITY` |
| `name` | string | Display name |
| `kind` | string | `"ATTACK"` or `"SPELL"` |
| `target` | string | What the player must aim it at: `"ENEMY"` (one living enemy), `"ALL_ENEMIES"` (no choice needed), `"PLAYER"` (either player, including the caster) or `"SELF"` (no choice needed) |
| `mp_cost` | int | Magicka points spent each time it is used. 0 for a free attack |
| `min_knowledge` | int | The `knowledge` the caster needs to use it safely. 0 for no requirement. Below it, the server may make the spell backfire |
| `description` | string | Display text |

**Character**

| Key | Type | Description |
| --- | --- | --- |
| `role` | Role | |
| `alias` | string | The alias from `CONNECT` |
| `class_id` | string or null | Null until the player has picked a class |
| `hp` | int or null | Current HP. Null until the run is initialised (both classes picked) |
| `mp` | int or null | Current magicka points. Null until the run is initialised |
| `base_stats` | Stats or null | The class's stats. Null until the run is initialised |
| `effective_stats` | Stats or null | `base_stats` plus the `modifiers` of every worn item, computed by the server and clamped to the allowed range of each stat. Null until the run is initialised |
| `equipment` | object | Always has the keys `"PRIMARY_WEAPON"`, `"SECONDARY_WEAPON"`, `"HEAD_ARMOR"`, `"BODY_ARMOR"`, `"HAND_ARMOR"`, `"UPPER_LEG_ARMOR"`, `"LOWER_LEG_ARMOR"`, `"AMULET"`, `"RIGHT_RING"` and `"LEFT_RING"`; each value is an Item or null |
| `inventory` | array of Item | Items the player carries but does not wear |
| `abilities` | array of Ability | The attacks and spells the player can use. `[]` until the run is initialised |

**Enemy**

| Key | Type | Description |
| --- | --- | --- |
| `enemy_id` | string | Unique within the encounter (for example `"e1"`) |
| `name` | string | Display name |
| `hp` | int | Current HP. The maximum is `stats.max_hp` |
| `stats` | Stats | Just like a player has stats, the enemy does too. |

**Path**

| Key | Type | Description |
| --- | --- | --- |
| `path_id` | int | Unique within the list; the value a client sends in `CHOOSE_PATH` |
| `label` | string | Display text |
| `kind` | string | A hint about what waits there: `"COMBAT"`, `"EVENT"` or `"UNKNOWN"` |

**Event**

| Key | Type | Description |
| --- | --- | --- |
| `event_id` | string | Identifies the event |
| `title` | string | Display title |
| `text` | string | Description shown to the players |
| `options` | array of objects | Each has `option_id` (string) and `label` (string) |

**Class** (used in `GAME_START`)

| Key | Type | Description |
| --- | --- | --- |
| `class_id` | string | The value a client sends in `PICK_CLASS` |
| `name` | string | Display name |
| `base_stats` | Stats | Starting stats |
| `starting_items` | array of string | Display names only. The real items, with ids, appear in `STATE_UPDATE` once the run starts |
| `abilities` | array of Ability | The class's attacks and spells, so players can see them before choosing |

Class, ability, item and enemy names and stat values in the samples are examples, not a fixed catalogue.

## 4. Message Definitions

### 4.1 `CONNECT`

- **Direction:** Client -> Server
- **Accepted in:** `WAITING_FOR_PLAYERS`
- **Purpose:** Join the game. The first valid `CONNECT` seats the client as `"P1"`, the second as `"P2"`.

| Payload key | Type | Required | Description |
| --- | --- | --- | --- |
| `alias` | string | yes | Display name, 1 to 16 characters from `A-Z`, `a-z`, `0-9` and `_` |

```json
{"msg_type":"CONNECT","timestamp":1727000000,"payload":{"alias":"Alice"}}
```

Responses:

- First valid `CONNECT`: `LOBBY_WAIT` to the sender.
- Second valid `CONNECT`: `GAME_START` to both clients.
- Payload that breaks the schema (missing or invalid `alias`): `ERROR` (`MALFORMED`). The client is not seated and may try again.
- `CONNECT` from a client that is already seated: `ERROR` (`UNEXPECTED_MESSAGE`).
- `CONNECT` from a third client while two players are seated: `ERROR` (`SERVER_FULL`, `fatal: true`), then the server closes that connection.

### 4.2 `LOBBY_WAIT`

- **Direction:** Server -> the first client only
- **Sent when:** Right after the first valid `CONNECT`
- **Purpose:** Confirm the seat and say the server is waiting for a second player. The second client never receives `LOBBY_WAIT`: it receives `GAME_START` instead.

| Payload key | Type | Description |
| --- | --- | --- |
| `role` | Role | Always `"P1"` |
| `players_connected` | int | Always 1 |
| `players_needed` | int | Always 2 |

```json
{"msg_type":"LOBBY_WAIT","timestamp":1727000000,"payload":{"role":"P1","players_connected":1,"players_needed":2}}
```

If the waiting client disconnects, the seat is freed silently and no message is sent.

### 4.3 `GAME_START`

- **Direction:** Server -> both clients, one copy each
- **Sent when:** The second valid `CONNECT` is accepted
- **Purpose:** Announce the game, tell each client its own role, and list the classes to choose from.

| Payload key | Type | Description |
| --- | --- | --- |
| `role` | Role | The recipient's own role. This is the only field that differs between the two copies, together with `partner_alias` |
| `partner_alias` | string | The other player's alias |
| `classes` | array of Class | Every class a player may pick. Same list for both clients |

The copy sent to Bob:

```json
{
  "msg_type": "GAME_START",
  "timestamp": 1727000003,
  "payload": {
    "role": "P2",
    "partner_alias": "Alice",
    "classes": [
      {
        "class_id": "WARRIOR",
        "name": "Warrior",
        "base_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 7, "knowledge": 2, "attunement": 2, "endurance": 6, "armor": 5, "will": 3, "agility": 4},
        "starting_items": ["Iron Sword", "Small Potion"],
        "abilities": [
          {"ability_id": "strike", "name": "Strike", "kind": "ATTACK", "target": "ENEMY", "mp_cost": 0, "min_knowledge": 0, "description": "A solid blow against one enemy."},
          {"ability_id": "cleave", "name": "Cleave", "kind": "ATTACK", "target": "ALL_ENEMIES", "mp_cost": 1, "min_knowledge": 0, "description": "Sweep your weapon through every enemy."}
        ]
      },
      {
        "class_id": "MAGE",
        "name": "Mage",
        "base_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 2, "knowledge": 8, "attunement": 7, "endurance": 3, "armor": 2, "will": 7, "agility": 5},
        "starting_items": ["Oak Staff", "Cloth Robe"],
        "abilities": [
          {"ability_id": "firebolt", "name": "Firebolt", "kind": "SPELL", "target": "ENEMY", "mp_cost": 3, "min_knowledge": 6, "description": "Hurl a bolt of fire at one enemy."},
          {"ability_id": "mend", "name": "Mend", "kind": "SPELL", "target": "PLAYER", "mp_cost": 2, "min_knowledge": 5, "description": "Restore health to one player."}
        ]
      }
    ]
  }
}
```

### 4.4 `PICK_CLASS`

- **Direction:** Client -> Server
- **Accepted in:** `CLASS_SELECT`. Either player may pick first, and each player picks once. It is not a `MOVE`, because it is not turn-gated.
- **Purpose:** Choose a starting class.

| Payload key | Type | Required | Description |
| --- | --- | --- | --- |
| `class_id` | string | yes | One of the `class_id` values from `GAME_START` |

```json
{"msg_type":"PICK_CLASS","timestamp":1727000010,"payload":{"class_id":"WARRIOR"}}
```

Responses:

- First accepted pick: `STATE_UPDATE` to both clients with phase `CLASS_SELECT`. The sender's `class_id` is now set.
- Second accepted pick: the server initialises both characters (HP, MP, stats and abilities from the class, starting items placed in `inventory`) and sends `STATE_UPDATE` with phase `PATH` instead, with Player 1 active.
- Unknown `class_id`, or a second pick from the same player: `ERROR` (`INVALID_MOVE`).

### 4.5 `MOVE`

- **Direction:** Client -> Server
- **Accepted in:** `PLAYER_TURN`, from the active player only
- **Purpose:** Every gameplay action. The `action` field says which one, and the allowed actions depend on `phase` (the `PLAYER_TURN` sub-state).

| Payload key | Type | Required | Description |
| --- | --- | --- | --- |
| `action` | string | yes | One of the actions in the table below |
| other keys | | depends on `action` | See the table below |

| `action` | Allowed in phase | Costs the turn | Extra keys | Rule |
| --- | --- | --- | --- | --- |
| `CHOOSE_PATH` | `PATH` | yes | `path_id` (int) | Must be a `path_id` from the current `paths` |
| `USE_ABILITY` | `COMBAT` | yes | `ability_id` (string), `target_id` (string, depends on the ability) | `ability_id` must be one of the sender's `abilities`, and the sender's `mp` must be at least its `mp_cost`. `target_id` is required when the ability's `target` is `"ENEMY"` (the `enemy_id` of a living enemy) or `"PLAYER"` (`"P1"` or `"P2"`), and ignored when it is `"ALL_ENEMIES"` or `"SELF"` |
| `USE_ITEM` | `COMBAT`, `EVENT` | yes | `item_id` (string) | Must be a `CONSUMABLE` in the sender's `inventory` |
| `EQUIP` | `PATH`, `COMBAT`, `EVENT` | no | `item_id` (string) | Must be an `EQUIPMENT` item in the sender's `inventory`. It moves to its slot, and any item already in that slot returns to `inventory`. Rejected if any worn item, including this one, would then be below its `min_phys_str` (see the Item type) |
| `UNEQUIP` | `PATH`, `COMBAT`, `EVENT` | no | `slot` (Slot) | The slot must hold an item. The item returns to `inventory`. Rejected if another worn item would then be below its `min_phys_str` |
| `CHOOSE_OPTION` | `EVENT` | yes | `option_id` (string) | Must be an `option_id` from the current `event.options` |

The `phase` values map to FSM sub-states as `PATH` to `PATH_SELECT`, `COMBAT` to `COMBAT_ACTION` and `EVENT` to `EVENT_ACTION`. A new attack or spell is data, not protocol: it is another entry in a class's `abilities` and needs no new action or message type.

One sample per action:

```text
{"msg_type":"MOVE","timestamp":1727000030,"payload":{"action":"CHOOSE_PATH","path_id":1}}
{"msg_type":"MOVE","timestamp":1727000102,"payload":{"action":"USE_ABILITY","ability_id":"firebolt","target_id":"e1"}}
{"msg_type":"MOVE","timestamp":1727000106,"payload":{"action":"USE_ABILITY","ability_id":"cleave"}}
{"msg_type":"MOVE","timestamp":1727000110,"payload":{"action":"USE_ITEM","item_id":"i2"}}
{"msg_type":"MOVE","timestamp":1727000100,"payload":{"action":"EQUIP","item_id":"i3"}}
{"msg_type":"MOVE","timestamp":1727000104,"payload":{"action":"UNEQUIP","slot":"PRIMARY_WEAPON"}}
{"msg_type":"MOVE","timestamp":1727000140,"payload":{"action":"CHOOSE_OPTION","option_id":"open"}}
```

Responses:

- Accepted: the server applies the move and sends `STATE_UPDATE` to both clients. Free actions (`EQUIP`, `UNEQUIP`) leave the same player active. Every other accepted move uses up the player's turn: in combat the turn passes to the second player of the round, or the enemies act if both players have already acted (see the turn rules in `fsm_specification.md`).
- Rejected: `ERROR` to the sender only. State is unchanged and the turn does not advance.

### 4.6 `STATE_UPDATE`

- **Direction:** Server -> both clients
- **Sent when:** After each accepted `PICK_CLASS`, after each accepted `MOVE` (including free actions), and after the enemies' turn. The last `STATE_UPDATE` of a run is followed by `GAME_OVER`.
- **Purpose:** A full snapshot, not a delta. Clients replace what they have with it and redraw. Both clients receive identical content.

| Payload key | Type | Description |
| --- | --- | --- |
| `phase` | string | `"CLASS_SELECT"`, `"PATH"`, `"COMBAT"` or `"EVENT"`. Mirrors the server state and tells the client which screen to show |
| `floor` | int | Current floor, starting at 1. It is 0 during `CLASS_SELECT` |
| `final_floor` | int | The depth of the boss floor. It is 0 until the run is generated, which happens when the second class is picked |
| `active_player` | Role or null | The only player whose `MOVE` the server accepts now. Null during `CLASS_SELECT` and while the enemies are about to act |
| `round` | int or null | Combat round number, starting at 1 for each combat. Null outside combat |
| `turn_order` | array of Role, or null | The two players in the order they act within a round (the enemies act after both). Fixed for the encounter; the player who did not choose the path acts first. Null outside combat |
| `players` | object | Keys `"P1"` and `"P2"`, each a Character |
| `paths` | array of Path or null | Not null only when `phase` is `"PATH"` |
| `enemies` | array of Enemy or null | Not null only when `phase` is `"COMBAT"` |
| `event` | Event or null | Not null only when `phase` is `"EVENT"` |
| `log` | array of string | What happened since the previous update, in order. `[]` if nothing |

Rules:

- All keys are always present. A value that does not apply is `null`.
- A client treats it as its own turn when `active_player` equals the `role` it received in `GAME_START`.
- A combat round is: `turn_order[0]` acts, `turn_order[1]` acts, then the enemies act. A player at 0 HP is down and is skipped, so `active_player` never names a down player. If enemies remain after the last player to act has moved, the server sends one `STATE_UPDATE` with `active_player` null (the enemies are about to act), then a second one once they have acted, which starts the next round.
- When a combat encounter is cleared, a down player's `hp` becomes 1. If both players are at 0 HP in the same combat, the run ends with `GAME_OVER` (`DEFEAT`).
- During combat, `enemies` lists every enemy in the encounter. An enemy at 0 HP is defeated: it stays in the list until the encounter ends, cannot be targeted and does not act. A player aims an `ENEMY` ability by sending the `enemy_id` of one living enemy as `target_id`.
- Both players' stats and inventories are always included, so a waiting player can inspect them locally with no request.
- During `CLASS_SELECT`, a player who has picked has `class_id` set. `hp`, `mp`, `base_stats` and `effective_stats` stay null, every `equipment` slot is null, and `inventory` and `abilities` are empty until both players have picked.

A `STATE_UPDATE` during combat, right after Bob (first in the round) cast Firebolt at the Goblin. It is now Alice's turn:

```json
{
  "msg_type": "STATE_UPDATE",
  "timestamp": 1727000103,
  "payload": {
    "phase": "COMBAT",
    "floor": 3,
    "final_floor": 10,
    "active_player": "P1",
    "round": 1,
    "turn_order": ["P2", "P1"],
    "players": {
      "P1": {
        "role": "P1",
        "alias": "Alice",
        "class_id": "WARRIOR",
        "hp": 8,
        "mp": 10,
        "base_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 7, "knowledge": 2, "attunement": 2, "endurance": 6, "armor": 5, "will": 3, "agility": 4},
        "effective_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 9, "knowledge": 2, "attunement": 2, "endurance": 6, "armor": 5, "will": 3, "agility": 4},
        "equipment": {
          "PRIMARY_WEAPON": {"item_id": "i1", "name": "Iron Sword", "type": "EQUIPMENT", "slot": "PRIMARY_WEAPON", "modifiers": {"phys_str": 2}, "min_phys_str": 5},
          "SECONDARY_WEAPON": null, "HEAD_ARMOR": null, "BODY_ARMOR": null, "HAND_ARMOR": null,
          "UPPER_LEG_ARMOR": null, "LOWER_LEG_ARMOR": null, "AMULET": null, "RIGHT_RING": null, "LEFT_RING": null
        },
        "inventory": [
          {"item_id": "i2", "name": "Small Potion", "type": "CONSUMABLE", "slot": null, "modifiers": {}, "min_phys_str": 0}
        ],
        "abilities": [
          {"ability_id": "strike", "name": "Strike", "kind": "ATTACK", "target": "ENEMY", "mp_cost": 0, "min_knowledge": 0, "description": "A solid blow against one enemy."},
          {"ability_id": "cleave", "name": "Cleave", "kind": "ATTACK", "target": "ALL_ENEMIES", "mp_cost": 1, "min_knowledge": 0, "description": "Sweep your weapon through every enemy."}
        ]
      },
      "P2": {
        "role": "P2",
        "alias": "Bob",
        "class_id": "MAGE",
        "hp": 10,
        "mp": 7,
        "base_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 2, "knowledge": 8, "attunement": 7, "endurance": 3, "armor": 2, "will": 7, "agility": 5},
        "effective_stats": {"max_hp": 10, "max_mp": 10, "phys_str": 2, "knowledge": 9, "attunement": 7, "endurance": 3, "armor": 2, "will": 8, "agility": 5},
        "equipment": {
          "PRIMARY_WEAPON": {"item_id": "i3", "name": "Oak Staff", "type": "EQUIPMENT", "slot": "PRIMARY_WEAPON", "modifiers": {"knowledge": 1}, "min_phys_str": 0},
          "SECONDARY_WEAPON": null, "HEAD_ARMOR": null,
          "BODY_ARMOR": {"item_id": "i4", "name": "Cloth Robe", "type": "EQUIPMENT", "slot": "BODY_ARMOR", "modifiers": {"will": 1}, "min_phys_str": 0},
          "HAND_ARMOR": null, "UPPER_LEG_ARMOR": null, "LOWER_LEG_ARMOR": null, "AMULET": null, "RIGHT_RING": null, "LEFT_RING": null
        },
        "inventory": [],
        "abilities": [
          {"ability_id": "firebolt", "name": "Firebolt", "kind": "SPELL", "target": "ENEMY", "mp_cost": 3, "min_knowledge": 6, "description": "Hurl a bolt of fire at one enemy."},
          {"ability_id": "mend", "name": "Mend", "kind": "SPELL", "target": "PLAYER", "mp_cost": 2, "min_knowledge": 5, "description": "Restore health to one player."}
        ]
      }
    },
    "paths": null,
    "enemies": [
      {"enemy_id": "e1", "name": "Goblin", "hp": 14, "stats": {"max_hp": 20, "max_mp": 10, "phys_str": 4, "knowledge": 1, "attunement": 1, "endurance": 2, "armor": 2, "will": 1, "agility": 3}},
      {"enemy_id": "e2", "name": "Cave Rat", "hp": 10, "stats": {"max_hp": 10, "max_mp": 10, "phys_str": 2, "knowledge": 1, "attunement": 1, "endurance": 1, "armor": 1, "will": 1, "agility": 6}}
    ],
    "event": null,
    "log": ["Bob casts Firebolt on Goblin for 6 damage."]
  }
}
```

The keys that differ in the other phases (excerpts, the other keys are as above):

```json
{
  "phase": "PATH",
  "paths": [
    {"path_id": 0, "label": "Torch-lit corridor", "kind": "COMBAT"},
    {"path_id": 1, "label": "Flooded side passage", "kind": "EVENT"},
    {"path_id": 2, "label": "Unmarked stairwell", "kind": "UNKNOWN"}
  ]
}
```

```json
{
  "phase": "EVENT",
  "event": {
    "event_id": "chest_1",
    "title": "A dusty chest",
    "text": "A chest sits in the middle of the room. It is not locked.",
    "options": [
      {"option_id": "open", "label": "Open the chest"},
      {"option_id": "leave", "label": "Leave it alone"}
    ]
  }
}
```

While a player is down, the turn order skips them. Here Alice is first in the turn order but is at 0 HP, so Bob is active (excerpt, the other keys are as above):

```json
{
  "phase": "COMBAT",
  "round": 3,
  "turn_order": ["P1", "P2"],
  "active_player": "P2",
  "players": {"P1": {"hp": 0}}
}
```

Loot is assigned to a random player by the server. It needs no message of its own: the item appears in that player's `inventory` in the next `STATE_UPDATE`, together with a `log` line.

### 4.7 `ERROR`

- **Direction:** Server -> the client whose message was rejected (the other client is not told)
- **Sent when:** A message is rejected, at any point in the validation order of section 5
- **Purpose:** Say why, so the client can correct itself. A rejected message never changes game state, and the connection stays open unless `fatal` is true.

| Payload key | Type | Description |
| --- | --- | --- |
| `reason` | string | One of the reason codes in section 5 |
| `detail` | string | Human-readable explanation |
| `fatal` | bool | True if the server closes the connection after sending this message |

```json
{"msg_type":"ERROR","timestamp":1727000125,"payload":{"reason":"OUT_OF_TURN","detail":"It is Alice's turn.","fatal":false}}
```

### 4.8 `GAME_OVER`

- **Direction:** Server -> every client still connected
- **Sent when:** The run ends, after the final `STATE_UPDATE` (if any)
- **Purpose:** Report the outcome. The server then closes both sockets (state `CLEANUP`).

| Payload key | Type | Description |
| --- | --- | --- |
| `outcome` | string | `"VICTORY"` (the boss was defeated), `"DEFEAT"` (both players were at 0 HP in the same combat) or `"ABORTED"` (a player left mid-run) |
| `floor_reached` | int | The deepest floor the party reached. 0 if the run ended before it started |
| `final_floor` | int | The depth of the boss floor. It is 0 until the run is generated, which happens when the second class is picked |
| `message` | string | Human-readable summary |

```json
{"msg_type":"GAME_OVER","timestamp":1727000900,"payload":{"outcome":"VICTORY","floor_reached":10,"final_floor":10,"message":"The party defeated the dungeon boss."}}
```

```json
{"msg_type":"GAME_OVER","timestamp":1727000500,"payload":{"outcome":"ABORTED","floor_reached":4,"final_floor":10,"message":"Bob disconnected."}}
```

The game is cooperative, so a departure is not a forfeit win. The run simply ends as `ABORTED` and there is no winner.

### 4.9 `DISCONNECT`

- **Direction:** Client -> Server
- **Accepted in:** Any state
- **Purpose:** Tell the server the player is leaving on purpose. The payload is `{}`.

```json
{"msg_type":"DISCONNECT","timestamp":1727000600,"payload":{}}
```

The server sends no reply. In `WAITING_FOR_PLAYERS` the seat is freed. In any state of `IN_GAME` the run ends as `ABORTED` and the remaining player receives `GAME_OVER`. After sending it, the client closes its socket (section 6).

## 5. Validation Order and ERROR Reasons

The server checks every complete line in this order and stops at the first failure.

| Step | Check | On failure |
| --- | --- | --- |
| 1 | Framing: the line ends in an LF within `MAX_LINE` bytes | `MALFORMED` (fatal if the limit is exceeded) |
| 2 | The line is valid UTF-8 and valid JSON | `MALFORMED` |
| 3 | Envelope: a JSON object with a known `msg_type`, an int `timestamp` and an object `payload` | `MALFORMED` |
| 4 | Payload schema: the keys, types and ranges for that `msg_type` (section 4 tables, including `alias` format and the `action` values) | `MALFORMED` |
| 5 | State: the current FSM state accepts this `msg_type` | `UNEXPECTED_MESSAGE` |
| 6 | Turn: for `MOVE`, the sender is `active_player` | `OUT_OF_TURN` |
| 7 | Legality: the request is allowed by the current game state (action allowed in this `phase`, ids offered or owned, ability and MP rules, target rules, slot rules, class pick rules) | `INVALID_MOVE` |

A connection that has not been seated (it has not sent a valid `CONNECT` yet) is in no player state. The only `msg_type` values it may send are `CONNECT` and `DISCONNECT` (accepted in any state, section 4.9), and anything else fails step 5 with `UNEXPECTED_MESSAGE`. The one exception to step 5 is a `CONNECT` from a connection that has not been seated while both seats are taken: it is answered with `SERVER_FULL`.

Steps 1 to 4 can be done by a schema validator that knows nothing about the game. Steps 5 to 7 need the game state. In the FSM diagram, a note covers the schema failures of steps 1 to 4 in every state, step 6 is `turn_check` and step 7 is `move_check`, and `lobby_check` and `class_check` apply step 7 to `CONNECT` and `PICK_CLASS`.

| `reason` | Meaning | `fatal` |
| --- | --- | --- |
| `MALFORMED` | Fails steps 1 to 4: bad framing, bad JSON, bad envelope, or a payload that does not match the schema (including an unknown `action`) | false, except when `MAX_LINE` is exceeded |
| `UNEXPECTED_MESSAGE` | Valid message, wrong state: for example `MOVE` during `CLASS_SELECT`, `PICK_CLASS` during `PLAYER_TURN`, a second `CONNECT`, or any message other than `CONNECT` or `DISCONNECT` from a connection that has not been seated | false |
| `OUT_OF_TURN` | A `MOVE` from the player who is not `active_player`, including `EQUIP` and `UNEQUIP` | false |
| `INVALID_MOVE` | Fails step 7: for example `USE_ABILITY` during `PATH`, an `ability_id` the sender does not have, not enough `mp`, a missing or dead target, a `path_id` that was not offered, an item the sender does not own, an `EQUIP` or `UNEQUIP` that would leave a worn item below its `min_phys_str`, `UNEQUIP` on an empty slot, an unknown `class_id`, or a second `PICK_CLASS` from the same player | false |
| `SERVER_FULL` | A third client sent `CONNECT` while two players are seated | true |

## 6. Connection Termination and Socket Lifecycle

### 6.1 Graceful termination

1. The client sends a `DISCONNECT` message.
2. The client closes its sending side (`sock.shutdown(socket.SHUT_WR)`) and then closes the socket. TCP sends a FIN.
3. The server treats the `DISCONNECT` as a departure (section 4.9).
4. The server's `recv()` on that socket returns `b""` (EOF). The server closes its own end, which completes the TCP four-way close.

`DISCONNECT` is advisory. A client that closes its socket without sending it is handled in exactly the same way, through the EOF rule below.

### 6.2 The 0-byte EOF rule

When the peer closes cleanly, `recv()` does not raise an exception. It returns 0 bytes (`b""`). That is EOF: the peer will send no more data. Every receive loop must test for it, as `read_lines` does (`if not chunk: return`). A loop that does not will call `recv()` again and again, get `b""` every time, and spin at 100% CPU. When the loop ends because of EOF, the server runs its disconnect handling for that player.

### 6.3 Abrupt termination

A connection can also die without any FIN handshake. Every `recv()` and every send must therefore be able to fail.

| Cause | On the wire | What the code sees | Treated as |
| --- | --- | --- | --- |
| Player quits normally | `DISCONNECT` line, then FIN | A `DISCONNECT` message, then `recv()` returns `b""` | Departure |
| Client closes or exits without `DISCONNECT` | FIN | `recv()` returns `b""` | Departure |
| Client process killed, or the connection is reset | RST | `ConnectionResetError` from `recv()` or a send. On Windows it may be `ConnectionAbortedError` | Departure |
| Sending to a peer that already closed | The peer answers with RST | The first `sendall()` often succeeds. The next send or `recv()` raises `BrokenPipeError` or `ConnectionResetError` | Departure |
| Power loss, cable pulled, link down | Nothing | Nothing arrives, then eventually `TimeoutError` or an error once TCP gives up | Departure |
| Any other socket error, for example host or network unreachable | Possibly an ICMP error, or nothing | A plain `OSError` from `recv()` or a send | Departure |
| Line longer than `MAX_LINE` | | `FramingError` | Departure, after a fatal `ERROR` |

Dead-peer detection: enable `SO_KEEPALIVE` on every accepted socket, with the idle time, interval and probe count from section 7, so that a silently dead connection produces an error within about a minute instead of after the operating system default of about two hours. Do not set a short `recv()` timeout on a socket in `PLAYER_TURN`, because a human may take minutes to move. If a timeout is used, make it long and treat its `TimeoutError` as a departure. No application-level heartbeat message is defined.

### 6.4 Server receive loop and sends

Each connection has two threads: a reader thread that runs `serve_client` (blocking `recv()` through `read_lines`) and a writer thread that runs `writer_loop`. The threading model is in `concurrency_design.md`; this section is the reference code for the socket handling. The `player` argument is the connection object. It has `sock`, `outq` (a `queue.Queue` of encoded messages with `maxsize=MAX_OUTQ`), `cause` (normally `None`), `writer` (the writer thread) and a `kill()` method that calls `sock.shutdown(socket.SHUT_RDWR)` and then `sock.close()`, ignoring `OSError` from either (for example when the socket is already closed). Both calls are needed: a blocked `recv()` in another thread is woken by `shutdown` on Linux and by `close` on Windows. `kill()` does not block, takes no lock, and wakes both threads of that connection.

```python
import queue

MAX_OUTQ = 64                       # queued messages per connection
CLOSE_GRACE = 2.0                   # seconds a closing connection gets to flush its last message
CLOSE = object()                    # sentinel: send everything queued before it, then close


def serve_client(sock, player):     # runs in the connection's reader thread
    cause = "ERROR"                 # stays "ERROR" only if an unexpected exception escapes
    try:
        for line in read_lines(sock):
            handle_line(player, line)           # sections 4 and 5; may call send_to()
        cause = "EOF"                           # the loop ended because recv() returned b""
    except (ConnectionResetError, ConnectionAbortedError):
        cause = "RST"
    except BrokenPipeError:
        cause = "BROKEN_PIPE"
    except TimeoutError:
        cause = "TIMEOUT"
    except OSError:
        cause = "OS_ERROR"                      # any other socket error, for example host unreachable
    except FramingError:
        cause = "FRAMING"
        send_to(player, "ERROR", {"reason": "MALFORMED", "detail": "Message too long.", "fatal": True})
    finally:
        try:
            on_disconnect(player, player.cause or cause)
        finally:
            close_connection(player)


def send_to(player, msg_type, payload, timestamp=None):
    """Queue one message for the player. Never blocks. Network failures never raise."""
    try:
        player.outq.put_nowait(encode(msg_type, payload, timestamp))
    except queue.Full:
        player.cause = "BACKPRESSURE"
        player.kill()


def writer_loop(player):            # runs in the connection's writer thread
    while True:
        data = player.outq.get()
        if data is CLOSE:
            break
        try:
            player.sock.sendall(data)
        except OSError:             # includes ConnectionResetError, ConnectionAbortedError, BrokenPipeError and TimeoutError
            on_disconnect(player, cause=player.cause or "SEND_FAILED")
            break
    player.kill()


def close_connection(player):
    try:
        player.outq.put_nowait(CLOSE)
    except queue.Full:
        player.kill()
    player.writer.join(timeout=CLOSE_GRACE)     # let the last queued message go out
    if player.writer.is_alive():                # the writer is stuck sending to a stalled peer
        player.kill()
    player.sock.close()
```

Notes:

- Every send goes through `send_to`, which only queues the whole encoded line. The connection's writer thread is the only thread that calls `sendall()` on its socket, so messages never interleave and a stalled peer blocks only its own writer. `send_to` never blocks, so it is safe to call while the game-state lock is held.
- A send failure is charged to the recipient: the recipient's own writer thread sees it and reports `SEND_FAILED`. If one thread is broadcasting a `STATE_UPDATE` and the other player's socket is dead, it is the other player who is marked as disconnected, not the player whose message is being processed. A full queue sets `cause` to `BACKPRESSURE` and calls `kill()`. Whichever thread then notices the dead socket reports that cause.
- `on_disconnect` must be idempotent. One departure can produce several signals (a `DISCONNECT` message followed by EOF, or a failed send followed by a reset), and only the first may trigger the FSM transition (the "client disconnected" events in `fsm_specification.md`). It takes the game-state lock, so it must never be called by code that already holds that lock. A `DISCONNECT` message is handled while the lock is held, by the same departure logic without taking the lock again (`concurrency_design.md` section 2). Once a connection is marked departed, anything it still sends is ignored.
- `finally` reports the end of the connection exactly once per exit path and then closes it, even if reporting it raises. `close_connection` queues `CLOSE` behind any queued messages and gives the writer `CLOSE_GRACE` seconds to send them, so a fatal `ERROR` or the final `GAME_OVER` is not lost. The cause `"ERROR"` is reported only when an unexpected exception escapes the loop, and that exception then propagates.
- Clients need the same discipline. After `GAME_OVER` the server closes its sockets, so EOF is normal at that point. EOF or a socket exception before `GAME_OVER` means the connection was lost. After `GAME_OVER` or a fatal `ERROR`, a client sends nothing more and just closes its socket: data that reaches a server socket that is already closing makes the server's TCP stack answer with an RST, and on some operating systems an RST makes the client lose data it has not read yet.

## 7. Constants and Assumptions

| Name | Value |
| --- | --- |
| `MAX_LINE` | 65536 bytes per message, not counting the LF |
| `recv()` size | 4096 bytes (any size works) |
| Alias | 1 to 16 characters from `A-Z`, `a-z`, `0-9`, `_` |
| `MAX_OUTQ` | 64 queued messages per connection. Server limit, see `concurrency_design.md` |
| `CLOSE_GRACE` | 2 seconds for a closing connection to flush its last message |
| `KEEPALIVE` | On, idle 30 seconds, interval 10 seconds, 3 probes, where the operating system allows it. A dead peer is then detected in about 60 seconds |
| `UNSEATED_TIMEOUT` | 30 seconds for a new connection to send a valid `CONNECT`. Removed once the player is seated. A client typing by hand, for example in `telnet`, must send `CONNECT` within this time |
| `MAX_UNSEATED` | 8 connections that have not yet sent a valid `CONNECT`. Beyond that, new connections are closed without an `ERROR` |

- The port is a command-line argument and is not fixed by the protocol.
- There is no protocol version field.
- Class, ability, item, enemy and event names, the stat set, the equipment slots, and the `MOVE` action set are the current design and are expected to grow. Adding an action, stat, slot or ability changes only the tables in sections 3 and 4.
- The enemies' choices (whom they attack and with what) are made by the server. Clients see the result in `log` and in the updated HP.
- HP and MP regenerate outside combat. The regeneration rule, the damage and healing formulas, enemy behavior, events, loot, run generation and the current catalogue of classes, abilities, items and enemies are defined in `fsm_specification.md` section 8.
- Equipping an item into an occupied slot returns the old item to `inventory`.
- Starting items go to `inventory` when the run is initialised. They are not worn automatically.
- The `cause` passed to `on_disconnect` is for logging and never appears on the wire. The values are `EOF`, `DISCONNECT`, `RST`, `BROKEN_PIPE`, `TIMEOUT`, `OS_ERROR`, `FRAMING`, `SEND_FAILED`, `BACKPRESSURE` (a connection's output queue was full) and `ERROR` (a handler raised an unexpected exception).
- `TCP_NODELAY` is set on every socket, on the server and in the clients. Messages are small and each should go out at once, so waiting to combine them (Nagle's algorithm) would only add delay.
