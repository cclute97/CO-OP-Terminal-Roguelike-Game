# Game State Machine (FSM) Specification

- **Game:** Two-player cooperative text roguelike. The players descend a dungeon together and win or lose together.
- **Scope:** Server-side game FSM. The server is authoritative: clients only send choices, and the server owns all game state and all randomness.
- **Transport:** TCP, one connection per player. Message names (`CONNECT`, `LOBBY_WAIT`, `GAME_START`, `PICK_CLASS`, `MOVE`, `STATE_UPDATE`, `ERROR`, `DISCONNECT`, `GAME_OVER`, `STATE_RESUME`) and their schemas are defined in `sprint_1_protocol.md`.
- **Lost connections:** a player who quits ends the run, but a lost connection pauses it and holds the seat for 60 seconds so the player can rejoin (state `PAUSED`, section 6.7).
- **Concurrency:** each connection has a reader thread and a writer thread, and every transition below runs as one critical section under a single game-state lock (`sprint_2_concurrency.md`). The FSM itself does no socket I/O: it decides which messages are sent and which connections are closed.

Viewing stats and inventory is client-side. Every `STATE_UPDATE` carries both players' stats and inventory, so a waiting player needs no request and no FSM transition to look at them.

## 1. State Diagram

```mermaid
stateDiagram-v2
    direction TB

    [*] --> INIT
    INIT --> WAITING_FOR_PLAYERS : server started and listening

    state lobby_check <<choice>>
    WAITING_FOR_PLAYERS --> lobby_check : CONNECT or disconnect
    lobby_check --> WAITING_FOR_PLAYERS : 1st CONNECT, assign Player 1, send LOBBY_WAIT
    lobby_check --> WAITING_FOR_PLAYERS : waiting client drops, free slot
    lobby_check --> GAME_START : 2nd CONNECT, two clients connected, assign Player 2

    state IN_GAME {
        state class_check <<choice>>
        state turn_check <<choice>>
        state move_check <<choice>>
        state outcome <<choice>>
        state enemy_outcome <<choice>>

        GAME_START --> CLASS_SELECT : GAME_START sent to both, roles assigned

        CLASS_SELECT --> class_check : PICK_CLASS received
        class_check --> CLASS_SELECT : invalid or duplicate pick, send ERROR
        class_check --> CLASS_SELECT : other player still choosing
        class_check --> PLAYER_TURN : both classes picked, Player 1 picks first path

        state PLAYER_TURN {
            state phase_check <<choice>>
            [*] --> phase_check
            phase_check --> PATH_SELECT : phase is PATH
            phase_check --> COMBAT_ACTION : phase is COMBAT
            phase_check --> EVENT_ACTION : phase is EVENT
        }

        PLAYER_TURN --> turn_check
        turn_check --> PLAYER_TURN : MOVE from non-active player, send ERROR
        turn_check --> move_check : MOVE from active player
        move_check --> PLAYER_TURN : invalid or illegal MOVE, send ERROR
        move_check --> EVALUATE_MOVE : valid MOVE

        EVALUATE_MOVE --> outcome : apply action, roll RNG, broadcast STATE_UPDATE
        outcome --> PLAYER_TURN : free action (EQUIP or UNEQUIP), same player keeps the turn
        outcome --> PLAYER_TURN : encounter continues, turn passes to other player
        outcome --> ENEMY_TURN : round over (a player at 0 HP is skipped), enemies take their turn
        outcome --> PLAYER_TURN : encounter cleared, downed player gets 1 HP, next floor, path picker alternates

        ENEMY_TURN --> enemy_outcome : enemies act, broadcast STATE_UPDATE
        enemy_outcome --> PLAYER_TURN : party survives, next round, first player above 0 HP acts
    }

    IN_GAME --> GAME_OVER : ABORTED, a player quits (DISCONNECT)
    IN_GAME --> PAUSED : connection lost, hold the seat for 60 s, tell the other player

    state rejoin_check <<choice>>
    PAUSED --> rejoin_check : CONNECT with the alias of a lost player, seat it, send STATE_RESUME
    rejoin_check --> PAUSED : the other player is still away
    rejoin_check --> IN_GAME : nobody away, back to the state that was paused
    PAUSED --> GAME_OVER : ABORTED, 60 s passed without a rejoin, or a player quits

    enemy_outcome --> GAME_OVER : DEFEAT, both players at 0 HP
    outcome --> GAME_OVER : VICTORY if boss defeated, DEFEAT if both players at 0 HP
    GAME_OVER --> CLEANUP : GAME_OVER sent to remaining clients
    CLEANUP --> WAITING_FOR_PLAYERS : sockets closed, run state reset
    CLEANUP --> [*] : server shutdown

    note right of IN_GAME
        In every state, a message that fails the schema (bad JSON or bad payload) gets ERROR malformed and changes nothing
        A third client connecting while two players are seated gets ERROR server full and is closed
    end note

    note right of PAUSED
        Nothing in the game state changes while paused
        PICK_CLASS and MOVE get ERROR unexpected message
        If the other player's connection is lost too, the run stays PAUSED
    end note
```

How to read it:

- Edge labels read `trigger, action`.
- Diamonds are decision points where the server classifies an incoming event or a result. They are not states.
- `IN_GAME` is a superstate containing `GAME_START`, `CLASS_SELECT`, `PLAYER_TURN`, `EVALUATE_MOVE` and `ENEMY_TURN`. The single `IN_GAME -> GAME_OVER` edge applies to every state inside it.
- `PLAYER_TURN` is a composite state. On entry the server picks the sub-state from the session variable `phase`. Every edge leaving `PLAYER_TURN` applies to whichever sub-state is active.
- `PATH_SELECT`, `COMBAT_ACTION` and `EVENT_ACTION` are server-side sub-states, not messages. They never appear on the wire. They decide which `MOVE` actions are legal right now, and clients learn which one is active from the `phase` field of `STATE_UPDATE`.
- `ENEMY_TURN` is a server-run state: no client input is accepted or needed. In combat the order is first player, second player, then the enemies (section 5).
- `PAUSED` sits outside `IN_GAME`: the run still exists, but no game message is accepted. It is entered from `CLASS_SELECT` or `PLAYER_TURN` (the transient states never wait for input, so a connection can only be lost in those two), and the edge `rejoin_check --> IN_GAME` returns to the state that was paused, stored in `resume_state`.

## 2. Session Variables

| Variable | Meaning |
| --- | --- |
| `players` | Two seats (Player 1, Player 2): an opaque handle for the player's connection, alias, chosen class, connection status (`CONNECTED` or `TEMPORARILY_DISCONNECTED`) and, while disconnected, the deadline for rejoining. A disconnected player has no connection handle, but keeps everything else |
| `resume_state` | The state that `PAUSED` interrupted (`CLASS_SELECT` or `PLAYER_TURN`). It is restored once no player is disconnected. Null when the run is not paused |
| `phase` | `PATH`, `COMBAT` or `EVENT`; selects the `PLAYER_TURN` sub-state. `STATE_UPDATE` also reports `CLASS_SELECT` while the server is in that state |
| `active_player` | The only player whose `MOVE` is accepted right now. Null while the enemies act |
| `round` | Combat round number, starting at 1 for each combat encounter. Null outside combat |
| `turn_order` | The two players in the order they act within a round, fixed for the encounter. The player who did not choose the path acts first. A player at 0 HP stays in the order but is skipped. Null outside combat |
| `floor`, `final_floor` | Current depth and the depth of the boss floor. `final_floor` is 0 until the run is generated (transition 9) |
| `rng` | Server-side random generator (floor layout, enemy rolls, loot drops, and which player receives each drop) |
| Stats and items | For both players: current HP and MP, base stats, worn items by slot, carried items, effective stats (class base stats plus modifiers from worn items, clamped to each stat's range), and abilities. Also the current enemies, each with its own HP and stats. Broadcast in `STATE_UPDATE` |

## 3. States

| State | Purpose and entry actions | Accepts | Sends |
| --- | --- | --- | --- |
| `INIT` | Create the listening socket, bind, listen | nothing | nothing |
| `WAITING_FOR_PLAYERS` | Seat clients as they send a valid `CONNECT`. The first becomes Player 1, the second becomes Player 2 | `CONNECT`; a seated client disconnecting | `LOBBY_WAIT` to Player 1; `ERROR` for a malformed `CONNECT` |
| `IN_GAME` | Superstate for every state between the lobby and the end of the run | see sub-states | see sub-states |
| `GAME_START` | Transient. Roles are fixed | nothing | `GAME_START` to both clients, including role and the available classes |
| `CLASS_SELECT` | Each player picks a starting class, in either order, once each | `PICK_CLASS` from either player | `STATE_UPDATE` after each accepted pick; `ERROR` for an invalid or duplicate pick |
| `PLAYER_TURN` | Wait for the active player's `MOVE`. Sub-state chosen by `phase` | `MOVE` (only from `active_player`) | `ERROR` to a sender whose `MOVE` is rejected |
| `PATH_SELECT` | Sub-state of `PLAYER_TURN`. The path picker chooses one of the branching paths | `MOVE` with action `CHOOSE_PATH`, `EQUIP` or `UNEQUIP` | as `PLAYER_TURN` |
| `COMBAT_ACTION` | Sub-state of `PLAYER_TURN`. The active player takes a combat action | `MOVE` with `USE_ABILITY`, `USE_ITEM`, `EQUIP` or `UNEQUIP` | as `PLAYER_TURN` |
| `EVENT_ACTION` | Sub-state of `PLAYER_TURN`. The active player resolves a non-combat encounter | `MOVE` with `CHOOSE_OPTION`, `USE_ITEM`, `EQUIP` or `UNEQUIP` | as `PLAYER_TURN` |
| `EVALUATE_MOVE` | Transient. Apply the action. For a free action (`EQUIP` or `UNEQUIP`), update items, recompute effective stats and stop. Otherwise apply the action's effect using server RNG (damage to enemies, healing, and so on), spend any MP cost, then classify the result | nothing | `STATE_UPDATE` to both clients |
| `ENEMY_TURN` | Transient, no client input. Every living enemy acts in order, using server RNG and its own stats against the effective stats of the players who are above 0 HP. Then classify the result | nothing | `STATE_UPDATE` to both clients |
| `PAUSED` | The run is frozen because at least one player is `TEMPORARILY_DISCONNECTED`. Every session variable keeps its value (`resume_state` remembers the state that was paused). Each disconnected player must rejoin before their deadline, `GRACE_PERIOD` (60 s) after the server noticed the loss | `CONNECT` from a connection that is not seated, with the alias of a disconnected player; `DISCONNECT`; the server's grace check | `STATE_UPDATE` to the other player on entry; `STATE_RESUME` to every connected player when a player rejoins; `ERROR` (unexpected message) for `PICK_CLASS` and `MOVE`; `ERROR` (server full) for any other `CONNECT` |
| `GAME_OVER` | Transient. Report the outcome | nothing | `GAME_OVER` (`VICTORY`, `DEFEAT` or `ABORTED`) to every client still connected |
| `CLEANUP` | Ask every connected player's connection to close (each sends its queued messages first) and clear all session variables, including the data of a disconnected player | nothing | nothing |

The `MOVE` action names (`CHOOSE_PATH`, `USE_ABILITY`, `USE_ITEM`, `EQUIP`, `UNEQUIP` and `CHOOSE_OPTION`) are defined in `sprint_1_protocol.md`. `PICK_CLASS` is not a `MOVE` action: it is a message type of its own.

## 4. Transitions

| # | From | Event | Guard | Actions | To |
| --- | --- | --- | --- | --- | --- |
| 1 | (start) | Process starts | | | `INIT` |
| 2 | `INIT` | Listening socket is bound | | | `WAITING_FOR_PLAYERS` |
| 3 | `WAITING_FOR_PLAYERS` | `CONNECT` | Valid message, no player seated | Seat as Player 1; send `LOBBY_WAIT` | `WAITING_FOR_PLAYERS` |
| 4 | `WAITING_FOR_PLAYERS` | Seated client disconnects | | Free the seat | `WAITING_FOR_PLAYERS` |
| 5 | `WAITING_FOR_PLAYERS` | `CONNECT` | Valid message, Player 1 already seated | Seat as Player 2 | `GAME_START` |
| 6 | `GAME_START` | Roles fixed | | Send `GAME_START` to both | `CLASS_SELECT` |
| 7 | `CLASS_SELECT` | `PICK_CLASS` | Unknown class, or sender already picked | Send `ERROR` to sender | `CLASS_SELECT` |
| 8 | `CLASS_SELECT` | `PICK_CLASS` | Valid; other player has not picked | Record pick; `STATE_UPDATE` | `CLASS_SELECT` |
| 9 | `CLASS_SELECT` | `PICK_CLASS` | Valid; both players have now picked | Record pick; initialise both players' HP, MP, stats, abilities and starting items from their classes; generate the run with server RNG (this sets `final_floor`); `floor = 1`, `phase = PATH`, `active_player = Player 1`; `STATE_UPDATE` | `PLAYER_TURN` |
| 10 | `PLAYER_TURN` | `MOVE` | Sender is not `active_player` | Send `ERROR` (out of turn) to sender only; no state change | `PLAYER_TURN` |
| 11 | `PLAYER_TURN` | `MOVE` | Sender is `active_player`, but the action is invalid or illegal for the current `phase` | Send `ERROR` (invalid move) to sender; no state change | `PLAYER_TURN` |
| 12 | `PLAYER_TURN` | `MOVE` | Sender is `active_player` and the action is valid for the `phase` | | `EVALUATE_MOVE` |
| 13 | `EVALUATE_MOVE` | Action applied | Free action (`EQUIP` or `UNEQUIP`) | Update worn and carried items; recompute effective stats; `STATE_UPDATE`. `active_player`, `phase`, `round` and `turn_order` are unchanged | `PLAYER_TURN` |
| 14 | `EVALUATE_MOVE` | Action applied | Turn-consuming action; the encounter continues and the round is not over (in combat: the acting player was `turn_order[0]` and `turn_order[1]` is above 0 HP; outside combat: always) | `STATE_UPDATE`; `active_player` becomes the other player. If the move was `CHOOSE_PATH`, the chosen encounter starts and `phase` becomes `COMBAT` or `EVENT`. For combat also set `round = 1` and `turn_order` = [the player who did not choose the path, the path picker], so the non-picker acts first | `PLAYER_TURN` |
| 15 | `EVALUATE_MOVE` | Action applied | Combat, enemies remain, and no player is left to act this round (the acting player was `turn_order[1]`, or `turn_order[1]` is at 0 HP) | `STATE_UPDATE` with `active_player = null` (the enemies are about to act) | `ENEMY_TURN` |
| 16 | `EVALUATE_MOVE` | Action applied | Encounter cleared, floors remain | If the encounter was combat, any player at 0 HP is set to 1 HP. `floor += 1`; `phase = PATH`; `round` and `turn_order` cleared; `active_player` = path picker for the new floor (alternates); `STATE_UPDATE` | `PLAYER_TURN` |
| 17 | `EVALUATE_MOVE` | Action applied | Final-floor boss defeated, or both players at 0 HP after the move itself (for example a backfiring spell) | On a boss defeat, any player at 0 HP is set to 1 HP. `STATE_UPDATE`; outcome = `VICTORY` or `DEFEAT` | `GAME_OVER` |
| 18 | `ENEMY_TURN` | Enemies finished acting | Both players at 0 HP | `STATE_UPDATE`; outcome = `DEFEAT` | `GAME_OVER` |
| 19 | `ENEMY_TURN` | Enemies finished acting | At least one player above 0 HP | `round += 1`; `active_player` = the first player in `turn_order` who is above 0 HP; `STATE_UPDATE` | `PLAYER_TURN` |
| 20 | any state in `IN_GAME`, or `PAUSED` | A player quits: a `DISCONNECT` message, or a departure with cause `ERROR` (see 6.5) | Either player | Outcome = `ABORTED` | `GAME_OVER` |
| 21 | `GAME_OVER` | Outcome ready | | Send `GAME_OVER` to every connected player; send failures are ignored | `CLEANUP` |
| 22 | `CLEANUP` | Cleanup complete | | Every connected player's connection asked to close (queued messages are sent first), seats freed, session variables cleared, including the data of a disconnected player | `WAITING_FOR_PLAYERS` |
| 23 | `CLEANUP` | Server shutdown requested | | | (end) |
| 24 | `CLASS_SELECT` or `PLAYER_TURN` | A player's connection is lost: a departure with any cause except `DISCONNECT` and `ERROR` (see 6.5) | | Mark the player `TEMPORARILY_DISCONNECTED`, drop its connection handle, deadline = now + `GRACE_PERIOD`; `resume_state` = the current state; `STATE_UPDATE` to the other player, with the lost player's `connected` false and a log line. Nothing else changes | `PAUSED` |
| 25 | `PAUSED` | `CONNECT` from a connection that is not seated | The alias is the alias of a `TEMPORARILY_DISCONNECTED` player, and the other player is connected | Seat the connection in that role; mark the player `CONNECTED` and clear its deadline; `STATE_RESUME` to both players; clear `resume_state` | the state in `resume_state` |
| 26 | `PAUSED` | `CONNECT` from a connection that is not seated | The alias is the alias of a `TEMPORARILY_DISCONNECTED` player, and the other player is also disconnected | Seat the connection in that role (Player 1's seat first if both players have this alias); mark the player `CONNECTED` and clear its deadline; `STATE_RESUME` to that player | `PAUSED` |
| 27 | `PAUSED` | The connected player's connection is lost: a departure with any cause except `DISCONNECT` and `ERROR` | | Mark that player `TEMPORARILY_DISCONNECTED` with a deadline of its own, drop its connection handle; nothing is sent | `PAUSED` |
| 28 | `PAUSED` | Grace check (the server runs it about once per second) | A disconnected player's deadline has passed | Outcome = `ABORTED` | `GAME_OVER` |

## 5. Valid and Invalid Messages

| Sub-state | Who may send | Valid | Invalid (answered with `ERROR`) |
| --- | --- | --- | --- |
| `CLASS_SELECT` | Either player, once each (`PICK_CLASS` is not a `MOVE`) | `PICK_CLASS` with a known class | Unknown class; second pick from the same player; any other message type, including `MOVE` |
| `PATH_SELECT` | `active_player` (the path picker) | `CHOOSE_PATH` with a `path_id` that was offered; `EQUIP` or `UNEQUIP` (free) | A `path_id` that was not offered; a combat action |
| `COMBAT_ACTION` | `active_player` | `USE_ABILITY` with an ability the player has, enough MP and a valid target; `USE_ITEM`; `EQUIP` or `UNEQUIP` (free) | `CHOOSE_PATH`; an ability the player does not have; not enough MP; a missing or invalid target; an item the player does not own |
| `EVENT_ACTION` | `active_player` | `CHOOSE_OPTION` with an option offered by the current event; `USE_ITEM`; `EQUIP` or `UNEQUIP` (free) | A combat action; an option that was not offered |

While the run is `PAUSED`, none of these sub-states accepts anything: a `PICK_CLASS` or `MOVE` from the connected player gets `ERROR` (unexpected message) and changes nothing, whoever is `active_player` (section 6.7).

`EQUIP` is invalid if the item is not in the sender's carried items or does not fit the slot. `EQUIP` and `UNEQUIP` are also invalid if, afterwards, any worn item would need more `phys_str` than the character has (the item's `min_phys_str`, checked against the base `phys_str` plus the modifiers of the other worn items, so an item never counts toward its own requirement). `UNEQUIP` is also invalid if the slot is empty. `USE_ABILITY` is invalid if the ability is not in the sender's `abilities`, the sender has less MP than its `mp_cost`, or the target is missing or not allowed for the ability (an `ENEMY` ability needs a living enemy, a `PLAYER` ability needs `P1` or `P2`).

Turn rules:

- `EQUIP` and `UNEQUIP` are free actions. They do not pass the turn, so the active player can change equipment any number of times and then take a turn-consuming action. They are valid in every `PLAYER_TURN` sub-state, only for the active player, and only on that player's own items and slots (transition 13).
- Combat is played in rounds. In each round the first player acts, then the second player acts, then the enemies act (`ENEMY_TURN`, transitions 15, 18 and 19). The order of the two players is fixed for the encounter: the player who did not choose the path acts first. After the enemies have acted, a new round starts with the first player. A player's turn is any number of free actions followed by one turn-consuming `MOVE` (`USE_ABILITY` or `USE_ITEM`).
- A player at 0 HP in combat is down, and their turn is skipped. If the first player is down, the second player acts alone. If the second player is down, the enemies act right after the first player. Enemies do not target a down player.
- When a combat encounter is cleared, a down player is set to 1 HP (transitions 16 and 17). If both players are at 0 HP, the run ends as `DEFEAT` (transitions 17 and 18).
- If an encounter is cleared in the middle of a round, the round ends at once: nobody else acts and the enemy phase is skipped (transition 16).
- Outside combat (events), the turn passes to the other player after every turn-consuming `MOVE`. This includes the `CHOOSE_PATH` move that starts an encounter, so the player who did not pick the path acts first.
- When an encounter is resolved, the next path picker alternates by floor: Player 1 for odd floors, Player 2 for even floors.

## 6. Error Handling and Edge Cases

### 6.1 Out-of-turn `MOVE`

The server replies to the sender only with `ERROR` (reason: out of turn). The session state is unchanged, the active player's turn is unaffected, and the server keeps running its receive loop. This applies to every `MOVE`, including `EQUIP` and `UNEQUIP`: only the active player can change equipment. See transition 10.

### 6.2 Invalid, illegal or unexpected messages

A well-formed `MOVE` from the active player that is illegal in the current game state (action not allowed in the current phase, id not offered or not owned, ability not known or not affordable, missing or invalid target, item does not fit the slot, an equip or unequip that would leave a worn item below its `min_phys_str`, slot already empty for `UNEQUIP`) gets `ERROR` (reason: invalid move). A message type that the current state does not accept (for example `MOVE` during `CLASS_SELECT`, or `PICK_CLASS` during `PLAYER_TURN`) gets `ERROR` (reason: unexpected message). Validation happens before any state is changed, so a rejected message never has side effects. See transitions 7 and 11.

### 6.3 Unparseable message

A message that cannot be parsed against the framing or the schema (including missing, mistyped or out-of-range payload fields and unknown `action` values) gets `ERROR` (reason: malformed) and does not change state. If framing is lost and the byte stream cannot be re-synchronised, the server treats the connection as failed and handles it as a disconnect (6.5).

### 6.4 Extra client

While two players are seated, a `CONNECT` from a third client is answered with `ERROR` (reason: server full) and that connection is closed. A `CONNECT` from one of the two seated players gets `ERROR` (reason: unexpected message). Any message other than `CONNECT` or `DISCONNECT` from a connection that has not been seated also gets `ERROR` (reason: unexpected message), and that connection stays unseated. No state changes.

In `PAUSED`, a `CONNECT` from a connection that is not seated is a rejoin if its alias is the alias of a disconnected player (transitions 25 and 26). Any other `CONNECT` there, including one with the alias of the player who is still connected, gets `ERROR` (reason: server full) and that connection is closed: the free seat is reserved for the player who lost it.

### 6.5 Disconnects

Either player can leave at any time. The server detects it through one of these signals. The connection's reader thread or writer thread sees the signal and calls the idempotent `on_disconnect`, which runs the transition below under the game-state lock, so one departure causes one transition even if several signals arrive. The signal becomes the departure's cause, and during a run the cause decides between quitting and a lost connection:

| Signal | Meaning |
| --- | --- |
| `DISCONNECT` message | The player chose to quit (the `quit` command). Cause `DISCONNECT`. During a run this ends the run |
| Unexpected exception in the server's handler for that connection | Cause `ERROR`. The change being applied may be half done, so during a run this also ends the run |
| `recv()` returns 0 bytes (`b""`) | Peer closed its end (TCP FIN). This is EOF, not an exception, and must end the receive loop |
| `ConnectionResetError` | Peer reset the connection (TCP RST), for example the process was killed |
| `BrokenPipeError` / `ConnectionAbortedError` | A send was attempted on a connection whose peer is gone |
| `TimeoutError` | A configured socket timeout expired |
| Any other `OSError` | Another socket error, for example host or network unreachable |

Every signal other than the first two is a lost connection. That includes a client stopped with Ctrl+C, which resets its connection on purpose so that it counts as lost (blueprint section 6.3), a framing failure, a failed send and a full output queue.

Handling by state:

- **`WAITING_FOR_PLAYERS`:** the seat is freed and the server stays in the lobby (transition 4), whatever the cause.
- **Any state in `IN_GAME` (in practice `CLASS_SELECT` or `PLAYER_TURN`), player quits (cause `DISCONNECT` or `ERROR`):** the run ends as `ABORTED` (transition 20). The game is cooperative, so there is no winner and no forfeit win for the remaining player. `GAME_OVER` is sent to the remaining client, and if that send also fails the error is ignored. The server then moves to `CLEANUP`.
- **Any state in `IN_GAME`, connection lost (any other cause):** the run is paused and the seat is held for `GRACE_PERIOD` (transition 24, section 6.7).
- **`PAUSED`:** if the player who is still connected quits, the run ends as `ABORTED` (transition 20). If their connection is lost, both players are now disconnected and the run stays paused (transition 27). A late signal from a connection that was already lost is ignored, because that connection is already marked departed.
- **`GAME_OVER` or `CLEANUP`:** further disconnects are ignored, because `CLEANUP` closes both sockets anyway.

### 6.6 Post-game reset

`CLEANUP` clears `players` (including any disconnected player and its deadline), `phase`, `active_player`, `round`, `turn_order`, `floor`, `rng`, `resume_state` and all stats and item state, frees both seats, marks every connected player's connection departed and asks it to close, then returns to `WAITING_FOR_PLAYERS` (transition 22). Each connection sends its queued messages first, so the final `GAME_OVER` is not lost, and its socket is closed within `CLOSE_GRACE` seconds. A player who reconnects right away gets a new connection and is not affected by the old ones. Players reconnect with `CONNECT` to start another run. A shutdown request ends the FSM instead (transition 23).

### 6.7 Lost connection and rejoin

A lost connection during a run pauses the run instead of ending it, so a player whose client crashed, was stopped with Ctrl+C, or lost the network can start it again and carry on. The wire side is in blueprint section 6.5.

- **What is kept.** Everything. On entering `PAUSED` (transition 24) the server changes only the lost player's connection status, connection handle and deadline, and records `resume_state`. `phase`, `active_player`, `round`, `turn_order`, `floor`, `final_floor`, `rng`, both players' HP, MP, stats, equipment, inventory and abilities, the enemies, the event, the paths and the next item id all keep their values. While paused no `MOVE` is accepted, the enemies do not act, nothing regenerates and `rng` is not used.
- **Who is told.** The other player receives one `STATE_UPDATE` in which the lost player's `connected` is false and `log` says the game is paused for up to 60 seconds. The FSM never addresses a message to a disconnected player.
- **The deadline.** `GRACE_PERIOD` is 60 seconds, counted with a monotonic clock from the moment the server noticed the loss, which is when the departure reaches the FSM. The server runs a grace check about once per second (`sprint_2_concurrency.md` section 2). A check before every deadline, or in any state other than `PAUSED`, does nothing. When a deadline has passed, transition 28 ends the run as `ABORTED`, and the `GAME_OVER` message names the player who did not rejoin.
- **The rejoin.** A `CONNECT` from a connection that is not seated, whose alias equals (exactly, case included) the alias of a disconnected player, seats that connection in the disconnected player's role. Every connected player receives `STATE_RESUME`, whose `state` is the current snapshot with that player's `connected` true again and a log line saying who rejoined. If the other player is connected, the server returns to `resume_state` (transition 25). If the other player is disconnected as well, the run stays paused until they rejoin too (transitions 26, then 25).
- **The turn after a rejoin.** `active_player` never changed, so the player whose turn it was when the run paused moves next, even if that is the player who just rejoined. In `CLASS_SELECT`, a pick made before the loss is kept, and a player who had not picked yet picks after the rejoin.
- **Quitting while paused.** The connected player may quit with `DISCONNECT`, which ends the run at once (transition 20). The lost player cannot quit, because they have no connection; their deadline ends the run instead.
- **A rejoin that races the deadline.** The grace check and the `CONNECT` both run under the game-state lock, so one of them goes first. If the rejoin goes first, the deadline is cleared and the check finds nothing. If the check goes first, the run is over, and the `CONNECT` is handled as an ordinary first `CONNECT` in the new lobby (transition 3).
- **Identity.** The alias is the only proof of identity, as everywhere in this protocol. Anyone who knows a lost player's alias can take that seat during the grace period.

## 7. Assumptions

- Class selection is simultaneous: either player may pick first, and the run starts once both have picked.
- Player 1 picks the path for floor 1, and the picker alternates each floor.
- Within a combat round the order is fixed for the encounter, with the player who did not choose the path acting first. All living enemies act, in list order, after both players have acted.
- `EQUIP` and `UNEQUIP` are free actions that the active player can use in any `PLAYER_TURN` sub-state. `USE_ITEM` is not free.
- Loot from a chest or a kill goes to a randomly chosen player (a server-side coin flip using `rng`). It needs no message of its own: the new item appears in the recipient's carried items in the next `STATE_UPDATE`, and the recipient may be the player who is waiting.
- A player who quits (`DISCONNECT`) ends the run as `ABORTED`. A lost connection pauses the run for up to 60 seconds so the player can rejoin with the same alias (section 6.7). This was added in Sprint 5 (2026-12-07); before that, every disconnect ended the run.
- "Party defeated" means both players are at 0 HP in the same combat encounter, and "boss defeated" means the encounter on `final_floor` is cleared.
- HP and MP regenerate outside combat, at rates set by `endurance` and `attunement` (section 8.4).
- **Game rules.** The damage, healing and regeneration formulas, enemy behavior, backfire, the effects of consumables and event options, the game content and run generation were left open in Sprint 1. They were decided in Sprint 3 and are defined in section 8. Code must not use a rule that is not written there.
- `MOVE` action names and the `ERROR` reason codes are defined in `sprint_1_protocol.md`.

## 8. Game Rules

These rules were open in Sprint 1 and were decided in Sprint 3 (2026-11-15). They are implemented in `rules.py`, which `fsm.py` calls for every number and every dice roll, so a rule is changed by editing this section and `rules.py` together. "Stats" below always means effective stats (base stats plus worn items, clamped). `//` is integer division, and every random choice uses the session `rng`.

### 8.1 Content

| Class | Base stats (`max_hp`, `max_mp`, `phys_str`, `knowledge`, `attunement`, `endurance`, `armor`, `will`, `agility`) | Starting items |
| --- | --- | --- |
| `WARRIOR` | 10, 10, 7, 2, 2, 6, 5, 3, 4 | Iron Sword, Small Potion |
| `MAGE` | 10, 10, 2, 8, 7, 3, 2, 7, 5 | Oak Staff, Cloth Robe |

Both players may pick the same class. Item ids are `i1`, `i2`, ... in the order the items are created, starting with Player 1's starting items.

| Ability | Class | `kind` | `target` | `mp_cost` | `min_knowledge` | Effect | Power |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `strike` | Warrior | `ATTACK` | `ENEMY` | 0 | 0 | Damage | 2 |
| `cleave` | Warrior | `ATTACK` | `ALL_ENEMIES` | 1 | 0 | Damage to every living enemy | 1 |
| `firebolt` | Mage | `SPELL` | `ENEMY` | 3 | 6 | Damage | 2 |
| `mend` | Mage | `SPELL` | `PLAYER` | 2 | 5 | Heal the target player | 2 |
| `jab` | Mage | `ATTACK` | `ENEMY` | 0 | 0 | Damage | 1 |
| `focus` | Mage | `SPELL` | `SELF` | 0 | 0 | Restore the caster's MP | 2 |

Every class has an `ENEMY` ability that costs 0 MP, so the active player always has a legal turn-consuming move in combat and the game cannot lock up.

| Item | `type` | `slot` | `modifiers` | `min_phys_str` |
| --- | --- | --- | --- | --- |
| Iron Sword | `EQUIPMENT` | `PRIMARY_WEAPON` | `phys_str` +2 | 5 |
| Oak Staff | `EQUIPMENT` | `PRIMARY_WEAPON` | `knowledge` +1 | 0 |
| Cloth Robe | `EQUIPMENT` | `BODY_ARMOR` | `will` +1 | 0 |
| Wooden Shield | `EQUIPMENT` | `SECONDARY_WEAPON` | `armor` +1 | 3 |
| Leather Cap | `EQUIPMENT` | `HEAD_ARMOR` | `armor` +1 | 0 |
| Great Helm | `EQUIPMENT` | `HEAD_ARMOR` | `armor` +3, `knowledge` -3 | 6 |
| Chain Shirt | `EQUIPMENT` | `BODY_ARMOR` | `armor` +2 | 5 |
| Swift Boots | `EQUIPMENT` | `LOWER_LEG_ARMOR` | `agility` +2 | 0 |
| Amulet of Insight | `EQUIPMENT` | `AMULET` | `knowledge` +1 | 0 |
| Ring of Strength | `EQUIPMENT` | `RIGHT_RING` | `phys_str` +3 | 0 |
| Ring of Warding | `EQUIPMENT` | `LEFT_RING` | `will` +2 | 0 |
| Small Potion | `CONSUMABLE` | none | none | 0 |
| Mana Vial | `CONSUMABLE` | none | none | 0 |

| Enemy | Stats (same order as above) | Its attack | Power |
| --- | --- | --- | --- |
| Cave Rat | 10, 10, 2, 1, 1, 1, 1, 1, 6 | `ATTACK` | 2 |
| Goblin | 20, 10, 4, 1, 1, 2, 2, 1, 3 | `ATTACK` | 2 |
| Skeleton | 16, 10, 5, 1, 1, 2, 4, 2, 2 | `ATTACK` | 2 |
| Cultist | 14, 10, 2, 6, 3, 2, 1, 5, 3 | `SPELL` | 2 |
| Dungeon Warden (boss) | 45, 10, 7, 3, 2, 5, 4, 4, 2 | `ATTACK` | 3 |

Enemy ids are `e1`, `e2`, ... within one encounter. Every enemy stat stays inside the Stats ranges of the blueprint, so clients can validate each `STATE_UPDATE`.

### 8.2 Damage

- An `ATTACK` can be dodged: the defender dodges with a chance of 3% for each point of `agility`. A `SPELL` is never dodged.
- `ATTACK` damage is `max(1, power + attacker phys_str // 2 - defender armor // 2)`.
- `SPELL` damage is `max(1, power + attacker knowledge // 2 - defender will // 2)`. With the blueprint's sample values (Firebolt, `knowledge` 9, Goblin `will` 1) this gives the 6 damage shown there.
- HP never goes below 0. `cleave` rolls the dodge and the damage separately for each living enemy.

### 8.3 Backfire, healing and consumables

- Backfire: when the caster's effective `knowledge` is below a spell's `min_knowledge`, the spell backfires with a chance of 50%. The MP is spent, the spell has no other effect, and the caster loses `max(1, mp_cost)` HP. This can bring the caster to 0 HP (transition 17 covers the case where that leaves both players down).
- `mend` restores `power + caster knowledge // 2` HP to the target, up to the target's `max_hp`. It may target a player at 0 HP, who is then no longer down and acts again from their next place in the turn order.
- `focus` restores `power + caster attunement // 2` MP to the caster, up to `max_mp`.
- `USE_ITEM` affects the player who uses it: a Small Potion restores 5 HP and a Mana Vial restores 5 MP, up to the maximum. The item is consumed.
- Current HP and MP never exceed the effective maximum. They are lowered to it if an equipment change lowers the maximum.

### 8.4 Regeneration

Regeneration happens while the party walks to the next encounter: on every accepted `CHOOSE_PATH`, before the encounter starts, each player regains `max(1, endurance // 2)` HP and `max(1, attunement // 2)` MP, up to the maximum. There is no regeneration during an encounter. A player raised to 1 HP when a combat is cleared (transition 16) therefore shows exactly 1 HP in that `STATE_UPDATE` and regenerates on the next `CHOOSE_PATH`.

### 8.5 Enemy behavior

In `ENEMY_TURN` every living enemy acts once, in list order. It picks one player above 0 HP at random and uses its attack from the table in 8.1 with the formulas of 8.2. If no player is above 0 HP, the remaining enemies do not act.

### 8.6 Events

An event ends after one `CHOOSE_OPTION` (transition 16). `USE_ITEM` during an event passes the turn (transition 14) and the event stays open. An event never brings a player below 1 HP. Events appear only above the final floor.

| Event | Option | Result |
| --- | --- | --- |
| `chest` (A dusty chest) | `open` | 3 in 4: loot. 1 in 4: a trap, the chooser loses 2 HP |
| | `leave` | Nothing |
| `spring` (A clear spring) | `drink` | Both players regain 4 HP |
| | `rest` | Both players regain 4 MP |
| `shrine` (A forgotten shrine) | `pray` | 1 in 2: both players regain 10 HP. 1 in 2: nothing |
| | `search` | 1 in 2: loot. 1 in 2: the chooser loses 1 HP |

### 8.7 Loot

A cleared combat (except the boss) drops one item with a chance of 75%. A loot result from an event always gives one item. The item is drawn from the loot table (Small Potion 3 in 13, Mana Vial 2 in 13, and 1 in 13 each for Wooden Shield, Leather Cap, Great Helm, Chain Shirt, Swift Boots, Amulet of Insight, Ring of Strength and Ring of Warding) and goes to a randomly chosen player, as section 7 says.

### 8.8 Run generation

- `final_floor` is 5 by default. The server option `--floors N` (1 to 20) changes it, and `--seed N` makes every run identical for testing.
- The whole run is generated in transition 9. Every floor above the final one offers three paths with distinct labels: one `COMBAT`, one `EVENT` and one `UNKNOWN`, in random order. An `UNKNOWN` path is secretly a combat or an event (a coin flip).
- A combat path holds one enemy group chosen at random for its depth. Floor 1: a Cave Rat, a Goblin, or two Cave Rats. Floors 2 and 3: Goblin and Cave Rat, a Skeleton, or Cultist and Cave Rat. Deeper floors: Skeleton and Goblin, Cultist and Skeleton, or two Goblins and a Cave Rat. An event path holds one of the three events.
- The final floor has one path, to the Dungeon Warden.

### 8.9 The last update of a run

The final `STATE_UPDATE` of a run (transitions 17 and 18) has `active_player` null, because no further `MOVE` is accepted. It keeps phase `COMBAT` and the enemy list.
