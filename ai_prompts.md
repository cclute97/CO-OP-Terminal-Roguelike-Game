# AI Prompting and Constraint Strategy

- **AI tool:** Claude Code (Anthropic), working inside the project folder.
- **Source of truth:** `protocol_blueprint.md` (wire format) and `fsm_specification.md` (server states and transitions). The AI may use no other format.
- **Goal:** every function that turns a message into bytes, or bytes into a message, matches the blueprint exactly. Generic socket boilerplate is not accepted.
- **Prompt set:** v1

## 1. Approach

No prompt can force a model to behave. The prompts make a correct first attempt likely, and the tests make a wrong one visible. The strategy has five parts.

1. **The spec lives in the repo, not in the chat.** Prompts name the sections to read instead of paraphrasing them, so the AI works from the exact text.
2. **Standing rules go in `CLAUDE.md`.** Claude Code loads this file at the start of every session in the folder, so the rules apply to every task (section 3).
3. **One small prompt per function.** Each prompt names the files and sections to read, the exact interface, the rules that matter, the tests that must pass, and when to stop and ask (section 4).
4. **Tests come first and come from the blueprint.** The test vectors in section 5 are written down before any implementation. If a test fails, the code changes. Neither the tests nor the documents are edited to make code pass.
5. **Every run is reviewed and logged.** A checklist (section 6) is applied to each result, and each run is recorded (section 7).

Each task runs in a fresh session, so the AI starts with only `CLAUDE.md` and the files, and assumptions from an earlier task cannot leak into a later one.

## 2. Why each rule exists

Generic AI output for a socket game fails in predictable ways. Each rule in the system prompt blocks one of them, and a vector in section 5 catches it if the rule is ignored.

| Typical generic output | Rule that blocks it | Vector that catches it |
| --- | --- | --- |
| Treats one `recv()` as one message | Framing rule: buffer per connection, split on LF | F1, F3, F5 |
| Spins forever when `recv()` returns `b""` | Sockets rule: `b""` is EOF | F10, C9 |
| Uses `send()` and loses part of a long message | Framing rule: always `sendall` | C8 (the fake socket has no `send`) |
| Invents field names such as `type`, `data` or `player` | Envelope and Names rules | S1 to S3, D1 to D5, P8 to P10 |
| Pretty-prints JSON, or lets a raw newline into a message | Framing rule: compact JSON, one LF | S1 to S4 |
| Accepts `true` or `1.5` where an int is required | Types rule | P12, P13, P21 |
| Crashes the server on malformed input | Parsers never raise | P5 to P8, F9 |
| Trusts an identity sent by the client | Envelope rule: no `player_id`, identity comes from the socket | P3, L9 |
| Swallows every exception around sockets | Sockets rule: catch the named exceptions | C2 to C4 and the grep in section 6 |
| Adds heartbeats, acknowledgements or extra message types | Forbidden list | D1, D2 |
| Lets the client compute damage or other results | Server authority rule | review checklist |
| Invents damage formulas or enemy behavior | Unspecified-rules rule | review checklist |
| Changes the tests or the documents so the code passes | Working method, step 4 | review checklist |

## 3. System prompt (`CLAUDE.md`)

Copy this block into `CLAUDE.md` in the repository root.

```markdown
# Project rules: CS457 cooperative dungeon game (Sprint 2)

You are implementing a two-player cooperative text roguelike over TCP in Python 3.12. Use the standard library and pytest only.

## Source of truth
- protocol_blueprint.md defines the wire format: framing, the nine message types and their fields, validation order, ERROR reasons and connection handling.
- fsm_specification.md defines the server states, the 23 transitions, the turn rules and the edge cases.
- Read the sections a task names before writing any code. Never work from memory or from a summary of these files.
- If the two documents disagree, or the task needs something they do not specify, stop and ask. Do not guess and do not improve the design.
- Never edit either document. If you think one is wrong, say so in your reply.

## Rules you must follow
1. Framing. One message per line: compact JSON (json.dumps with separators=(",", ":") and the default ensure_ascii), UTF-8, ended by a single LF byte. Receivers keep a bytes buffer per connection and split on b"\n" only, before decoding. Always send with sendall. MAX_LINE is 65536.
2. Envelope. Exactly the keys msg_type, timestamp (int) and payload (object). Extra keys are ignored on input and never produced on output. There is no sender or player_id field: identity comes from the socket.
3. Names. Use the exact strings from the documents for message types, MOVE actions, ERROR reasons, roles ("P1", "P2"), phases, slots, stat keys, ability kinds and targets, and game outcomes. Never rename, abbreviate or add one.
4. Types. A JSON boolean is not an integer. A float is not an integer. Check every range and format the tables state (the alias pattern, the stat ranges).
5. Validation order. Follow the seven steps in blueprint section 5 in that order. The first failure wins and produces the ERROR reason the blueprint defines. A rejected message never changes game state. The connection stays open unless the error is fatal.
6. Parsers never raise on bad input. They return an error value that carries the ERROR reason.
7. Server authority. The server computes every result: damage, healing, HP and MP, effective stats, equipment checks, loot and enemy actions. Clients send choices only and render STATE_UPDATE snapshots.
8. Sockets. recv() returning b"" is EOF and ends the receive loop. Catch ConnectionResetError, ConnectionAbortedError, BrokenPipeError and TimeoutError by name, as in blueprint section 6. on_disconnect is idempotent. Every send goes through send_to.
9. State machine. Implement the states and transitions exactly as fsm_specification.md section 4 lists them. Each handler cites its transition number or numbers in a one-line docstring.
10. Unspecified rules. Damage and healing formulas, regeneration, enemy behavior, and the contents of classes, items, abilities and enemies are not specified yet. Leave a clearly named function that raises NotImplementedError and tell me. Do not invent a rule.

## Forbidden
- New or renamed message types, fields, enum values, states or ERROR reasons. No heartbeats, acknowledgements, version fields or chat.
- Treating one recv() as one message. Using str.splitlines(), text-mode readers or socket.makefile().
- pickle, eval, exec, or any serializer except json.
- A bare except, or except Exception, around socket code.
- Game logic in the client. Trusting any value from a client without validating it.
- Dependencies other than the standard library and pytest.
- Generic socket boilerplate that is not tied to a section of the blueprint.

## How to work
1. Before coding, list the blueprint and FSM sections the task uses and restate the rules that apply, one line each.
2. Write the smallest code that meets the task. No unrequested features, no abstractions, no comments that restate the code.
3. Tests come only from the vectors in ai_prompts.md section 5 and the samples in the blueprint. Do not invent expected behavior.
4. Run the tests. If one fails, fix the code. Never change a test or a document to make it pass.
5. Finish with: the tests you ran and their results, any deviation or open question, and the sections you used.
```

## 4. Task prompts

Run the prompts in order, one per session. Every prompt follows the same pattern: the task, what to read first, the exact interface, the rules, the tests that must pass, and what to report. `CLAUDE.md` is already loaded, so the prompts do not repeat its rules except where one matters most for that function.

### Prompt 1: tests first

```text
Task: write the tests first. Do not write any implementation.

Read: ai_prompts.md section 5 (all vector tables), and protocol_blueprint.md sections 2.2, 2.3, 3, 4, 5 and 6.4.

Create these files, with one pytest test per vector, named after the vector ID (for example test_F7_exact_max_line):
- tests/test_framing.py: vectors F1 to F10
- tests/test_serialization.py: vectors S1 to S8
- tests/test_parsing.py: vectors P1 to P26 and Q1 to Q14
- tests/test_schema_drift.py: vectors D1 to D7
- tests/test_lifecycle.py: vectors C1 to C9

Rules:
- Import protocol.py (encode, read_lines, parse_message, Message, ProtocolError, FramingError, MESSAGE_TYPES, MOVE_ACTIONS, ERROR_REASONS, SLOTS, STAT_KEYS, MAX_LINE) and server.py (serve_client, send_to, on_disconnect, fsm_disconnect). Do not create these modules.
- In lifecycle tests, replace server.handle_line and server.on_disconnect with recording stubs (monkeypatch). For C6, replace server.fsm_disconnect instead and keep the real on_disconnect.
- Use a FakeSocket: recv() returns the next chunk from a list, then b"" once, and the test fails if recv() is called again after that. The fake used for send_to has only sendall().
- Use only the inputs and expected results in the tables. Do not add vectors of your own.
- Where a vector says "every sample in the blueprint", load the JSON code blocks from protocol_blueprint.md when the test runs. Do not copy them.
- Skip section 5.6 (game-state vectors) for now.

Done when: pytest collects every test and each one fails only because protocol.py or server.py does not exist. Reply with the vector IDs covered by each file.
Stop and ask if a vector is ambiguous.
```

### Prompt 2: serializer

```text
Task: implement the serializer in protocol.py.

Read: protocol_blueprint.md sections 2.1 and 3.1.

Implement: encode(msg_type: str, payload: dict, timestamp: int | None = None) -> bytes

Rules:
- Build a dict with exactly the keys msg_type, timestamp, payload, in that order. timestamp defaults to int(time.time()). The optional argument exists so tests are deterministic.
- Serialize with json.dumps(msg, separators=(",", ":")) and the default ensure_ascii, encode as UTF-8, and append one b"\n". No other whitespace, no CRLF.
- Raise ValueError if msg_type is not one of the nine names in blueprint section 1, or if payload is not a dict. Do not validate the payload contents here.
- Define MESSAGE_TYPES in protocol.py as a tuple of those nine names.
- Do not add a sender or player_id field.

Tests that must pass: tests/test_serialization.py S1 to S7 (S8 needs prompts 4 and 5), and D1.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 3: framing and extraction

```text
Task: implement receiver framing in protocol.py.

Read: protocol_blueprint.md sections 2.2, 2.4 and 6.2. Section 2.2 has the reference loop; implement the same behavior.

Implement: MAX_LINE = 65536, class FramingError(Exception), and read_lines(sock), a generator that yields each complete line as bytes, without the LF.

Rules:
- Keep one bytes buffer per call. Read with sock.recv(4096). Split on the byte b"\n" only, before any decoding.
- recv() returning b"" is EOF: return. A partial line left in the buffer is discarded.
- Skip lines that are empty after strip(). Do not strip a trailing b"\r" from the line you yield.
- Raise FramingError if a complete line is longer than MAX_LINE, or if the buffer holds more than MAX_LINE bytes with no LF in it.
- Do not catch socket exceptions in this function. Let them propagate.
- Do not use str.splitlines(), text-mode readers or socket.makefile().

Tests that must pass: tests/test_framing.py F1 to F10, and D6.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 4: parser for messages the server receives

```text
Task: implement the parser for the messages a client sends to the server.

Read: protocol_blueprint.md sections 3.1, 3.2, 4.1, 4.4, 4.5, 4.9 and 5 (steps 2 to 4).

Implement in protocol.py:
- @dataclass(frozen=True) Message(msg_type: str, timestamp: int, payload: dict)
- @dataclass(frozen=True) ProtocolError(reason: str, detail: str, fatal: bool = False)
- parse_message(line: bytes) -> Message | ProtocolError
- the constants MOVE_ACTIONS, ERROR_REASONS, SLOTS and STAT_KEYS, copied exactly from the blueprint, and the alias pattern

Rules:
- Do steps 2 to 4 of section 5 only: valid UTF-8, valid JSON, envelope, then the payload schema for the msg_type. Do not look at game state.
- Success returns a Message. Any failure returns ProtocolError("MALFORMED", <short detail>) and never raises.
- Extra keys, in the envelope or in a payload, are ignored.
- Drive the payload checks from one table in the code (message type -> required keys, their types and constraints), so the code can be compared with the blueprint tables line by line.
- A JSON boolean is not an int and a float is not an int. msg_type is matched exactly, in upper case.
- Check what the tables state: alias is 1 to 16 characters from A-Z, a-z, 0-9 and _; action is one of the six MOVE actions, with the extra keys section 4.5 requires; an UNEQUIP slot is one of the ten slots.
- For this prompt, the messages the server sends (LOBBY_WAIT, GAME_START, STATE_UPDATE, ERROR, GAME_OVER) are accepted when they are JSON objects with a valid envelope. Prompt 5 adds their payload schemas.

Tests that must pass: tests/test_parsing.py P1 to P26, and D2 to D5 and D7.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 5: parser for messages the client receives

```text
Task: extend parse_message so it also validates the messages a client receives.

Read: protocol_blueprint.md sections 3.2 (every common type), 4.2, 4.3, 4.6, 4.7 and 4.8.

Rules:
- Add payload schemas for LOBBY_WAIT, GAME_START, STATE_UPDATE, ERROR and GAME_OVER to the same table-driven structure from prompt 4. Define the common types (Stats, Item, Ability, Character, Enemy, Path, Event, Class) once and reuse them.
- Check every key, type, enum and range the tables state: the stat ranges (1 to 10, except max_hp and max_mp, which are 10 to 100), the ten equipment slot keys, the role strings, the phase values, and which fields may be null.
- Failures return ProtocolError("MALFORMED", ...) as before. Extra keys are still ignored.
- Check the schema only. Do not check relations between fields (for example that hp is at most max_hp).

Tests that must pass: tests/test_parsing.py Q1 to Q14, and S8 in tests/test_serialization.py. Everything from prompts 2 to 4 must still pass.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 6: connection lifecycle

```text
Task: implement the connection lifecycle in server.py.

Read: protocol_blueprint.md section 6 (all of it) and fsm_specification.md section 6.5.

Implement serve_client(sock, player), send_to(player, msg_type, payload) and on_disconnect(player, cause) as shown in blueprint section 6.4, with these additions:
- on_disconnect is idempotent. The first call for a player marks it disconnected and calls fsm_disconnect(player, cause), a stub you define that records the call. Later calls do nothing.
- Enable SO_KEEPALIVE on each accepted socket.
- No application heartbeat, and no short recv() timeout (blueprint section 6.3).

Rules:
- Catch ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError and FramingError by name, as the blueprint does. No bare except and no except Exception.
- Every send goes through send_to, which uses sendall and charges a failure to the recipient, not to the player whose message is being handled.
- recv() returning b"" ends the loop through read_lines. Do not add another recv() loop.
- sock.close() is called in a finally block.
- handle_line(player, line) is a stub for now; the game logic arrives in prompt 7. Keep its name so tests can replace it.

Tests that must pass: tests/test_lifecycle.py C1 to C9.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 7: game state machine

```text
Task: implement the server game state machine in fsm.py.

Read: all of fsm_specification.md, and protocol_blueprint.md sections 4, 5 and 7.

Rules:
- The states are exactly those in fsm_specification.md section 3. PLAYER_TURN has three sub-states, chosen by phase. The decision nodes of the diagram (lobby_check, class_check, turn_check, move_check, outcome, enemy_outcome, phase_check) are small pure functions.
- Implement every transition, 1 to 23, of section 4. Each handler has a one-line docstring that cites its transition number or numbers.
- Apply validation steps 5 to 7 of blueprint section 5 in that order, with the ERROR reasons defined there. A rejected message changes nothing.
- Handlers take (session, event) and return a list of (recipient, msg_type, payload) to send. They never touch sockets, so tests can build a session directly.
- All results are computed here, on the server. Use session.rng (a random.Random) for every random choice so tests can seed it.
- The damage and healing formulas, regeneration, enemy behavior, and the contents of classes, items, abilities and enemies are not specified. Create clearly named functions that raise NotImplementedError (for example compute_damage) and list them in your reply. Do not invent a rule.
- Connect the result to server.handle_line from prompt 6, using parse_message from protocol.py.

Tests: write tests/test_fsm.py from vectors L1 to L21 in ai_prompts.md section 5.6, one test per vector, and make them pass. Vectors L15 to L20 need an unspecified rule (damage or enemy behavior), so each test injects a stub for it.
Done when: they pass and nothing from earlier prompts fails. Reply with the tests run, the functions that raise NotImplementedError, and the sections used.
Stop and ask if a vector or a transition is ambiguous.
```

## 5. Test vectors

The vectors are the only source of expected behavior for tests. IDs are stable, and tests are named after them. The three lines M1 to M3 are the wire example from blueprint section 2.3. They are 86, 86 and 118 bytes, plus one LF each, 293 bytes in all.

```text
M1 {"msg_type":"MOVE","timestamp":1727000100,"payload":{"action":"EQUIP","item_id":"i3"}}
M2 {"msg_type":"MOVE","timestamp":1727000101,"payload":{"action":"EQUIP","item_id":"i4"}}
M3 {"msg_type":"MOVE","timestamp":1727000102,"payload":{"action":"USE_ABILITY","ability_id":"firebolt","target_id":"e1"}}
```

### 5.1 Framing: `read_lines`

| ID | Delivery to `read_lines` | Expected |
| --- | --- | --- |
| F1 | M1, M2 and M3, each followed by LF, split into chunks of 127, 77 and 89 bytes, then EOF | Yields M1, M2, M3 in order, then ends |
| F2 | The same 293 bytes in one chunk, then EOF | The same three lines |
| F3 | The same 293 bytes, one byte per `recv()`, then EOF | The same three lines |
| F4 | Chunks `b"\n"`, `b"  \r\n"` and `b"\n"`, then EOF | Yields nothing |
| F5 | M1 and its LF, then the first 40 bytes of M2, then EOF | Yields M1 only, with no error |
| F6 | `b'{"a":1}\r\n'` | Yields `b'{"a":1}\r'` (the CR stays; JSON accepts it) |
| F7 | A line of exactly 65536 bytes plus LF, in chunks of 4096 | Yields that line |
| F8 | A line of 65537 bytes plus LF, in chunks of 4096 | Raises `FramingError` |
| F9 | 70000 bytes with no LF, in chunks of 4096 | Raises `FramingError` |
| F10 | M1 and its LF, then `b""`, on a fake that fails the test if `recv()` is called after `b""` | Yields M1, then returns |

### 5.2 Serialization: `encode`

| ID | Call | Expected |
| --- | --- | --- |
| S1 | `encode("PICK_CLASS", {"class_id": "WARRIOR"}, 1727000010)` | `b'{"msg_type":"PICK_CLASS","timestamp":1727000010,"payload":{"class_id":"WARRIOR"}}\n'` |
| S2 | `encode("MOVE", {"action": "EQUIP", "item_id": "i3"}, 1727000100)` | M1 followed by one LF |
| S3 | `encode("DISCONNECT", {}, 1727000600)` | `b'{"msg_type":"DISCONNECT","timestamp":1727000600,"payload":{}}\n'` |
| S4 | `encode("ERROR", {"reason": "MALFORMED", "detail": "a\nb é", "fatal": False}, 1727000125)` | Output is ASCII, contains exactly one LF (the last byte), and `json.loads` gives back the original `detail` |
| S5 | `encode("HELLO", {}, 1)` | Raises `ValueError` |
| S6 | `encode("MOVE", [], 1)` | Raises `ValueError` |
| S7 | `encode("CONNECT", {"alias": "Alice"})` | The `timestamp` in the output is an int within 5 seconds of `int(time.time())` |
| S8 | Every single-message JSON sample in the blueprint (19 of them), passed through `encode` and then `parse_message` | Each comes back as an equal `Message` |

### 5.3 Parsing messages the server receives: `parse_message`

Accepted: each of these returns a `Message`.

| ID | Line |
| --- | --- |
| P1 | `{"msg_type":"CONNECT","timestamp":1727000000,"payload":{"alias":"Alice"}}` |
| P2 | `{"msg_type":"MOVE","timestamp":1727000106,"payload":{"action":"USE_ABILITY","ability_id":"cleave"}}` (no `target_id`) |
| P3 | `{"msg_type":"CONNECT","timestamp":1,"payload":{"alias":"Alice","x":1},"player_id":"P2"}` (extra keys are ignored) |
| P4 | `{"msg_type":"DISCONNECT","timestamp":1,"payload":{}}` followed by a CR |

Rejected: each of these returns `ProtocolError(reason="MALFORMED", fatal=False)`.

| ID | Line | What is wrong |
| --- | --- | --- |
| P5 | `not json` | Not JSON |
| P6 | the two bytes `ff fe` | Not valid UTF-8 |
| P7 | `[1,2,3]` | JSON, but not an object |
| P8 | `{"msg_type":"CONNECT","timestamp":1}` | No `payload` |
| P9 | `{"msg_type":"HELLO","timestamp":1,"payload":{}}` | Unknown `msg_type` |
| P10 | `{"msg_type":"connect","timestamp":1,"payload":{"alias":"Alice"}}` | `msg_type` is not upper case |
| P11 | `{"msg_type":"CONNECT","timestamp":"1","payload":{"alias":"Alice"}}` | `timestamp` is a string |
| P12 | `{"msg_type":"CONNECT","timestamp":true,"payload":{"alias":"Alice"}}` | `timestamp` is a boolean |
| P13 | `{"msg_type":"CONNECT","timestamp":1.5,"payload":{"alias":"Alice"}}` | `timestamp` is a float |
| P14 | `{"msg_type":"CONNECT","timestamp":1,"payload":[]}` | `payload` is not an object |
| P15 | `{"msg_type":"CONNECT","timestamp":1,"payload":{"alias":"Al ice"}}` | `alias` contains a space |
| P16 | `{"msg_type":"CONNECT","timestamp":1,"payload":{"alias":"AAAAAAAAAAAAAAAAA"}}` | `alias` is 17 characters |
| P17 | `{"msg_type":"CONNECT","timestamp":1,"payload":{}}` | `alias` is missing |
| P18 | `{"msg_type":"PICK_CLASS","timestamp":1,"payload":{}}` | `class_id` is missing |
| P19 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"ATTACK","target_id":"e1"}}` | `ATTACK` is not an action |
| P20 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"CHOOSE_PATH","path_id":"1"}}` | `path_id` is a string |
| P21 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"CHOOSE_PATH","path_id":true}}` | `path_id` is a boolean |
| P22 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"USE_ABILITY"}}` | `ability_id` is missing |
| P23 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"USE_ABILITY","ability_id":"firebolt","target_id":3}}` | `target_id` is an int |
| P24 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"UNEQUIP","slot":"WEAPON"}}` | `WEAPON` is not a slot |
| P25 | `{"msg_type":"MOVE","timestamp":1,"payload":{"action":"EQUIP","item_id":5}}` | `item_id` is an int |
| P26 | `{"msg_type":"MOVE","timestamp":1,"payload":{}}` | `action` is missing |

### 5.4 Parsing messages the client receives

Take the combat `STATE_UPDATE` sample from blueprint section 4.6, apply exactly one change, and pass it to `parse_message`. Q1 is the exception.

| ID | Change | Expected |
| --- | --- | --- |
| Q1 | None: every server-to-client sample in the blueprint (`LOBBY_WAIT`, `GAME_START`, `STATE_UPDATE`, `ERROR`, `GAME_OVER`) | Each returns a `Message` |
| Q2 | `phase` is `"LOBBY"` | `MALFORMED` |
| Q3 | `active_player` is `"P3"` | `MALFORMED` |
| Q4 | `turn_order` has one entry | `MALFORMED` |
| Q5 | Alice's `equipment` has no `"AMULET"` key | `MALFORMED` |
| Q6 | Alice's base `phys_str` is 11 | `MALFORMED` |
| Q7 | Alice's base `max_hp` is 9 | `MALFORMED` |
| Q8 | Bob's base `max_mp` is 101 | `MALFORMED` |
| Q9 | Alice's potion has no `min_phys_str` | `MALFORMED` |
| Q10 | The first enemy has no `stats` | `MALFORMED` |
| Q11 | Alice's first ability has `target` `"EVERYONE"` | `MALFORMED` |
| Q12 | `players` has no `"P2"` | `MALFORMED` |
| Q13 | The `GAME_OVER` sample has `outcome` `"DRAW"` | `MALFORMED` |
| Q14 | The `ERROR` sample has `reason` `"TIMEOUT"` | `MALFORMED` |

### 5.5 Schema drift: the code must match the blueprint

These tests read `protocol_blueprint.md` when they run. If someone changes the blueprint or the code without the other, one of them fails.

| ID | Check |
| --- | --- |
| D1 | `MESSAGE_TYPES` equals the nine names in the table in section 1 |
| D2 | `MOVE_ACTIONS` equals the first column of the action table in section 4.5 (six names) |
| D3 | `ERROR_REASONS` equals the first column of the reason table in section 5 (five names) |
| D4 | `SLOTS` equals the ten names in the Slot line of section 3.2 |
| D5 | `STAT_KEYS` equals the first column of the Stats table in section 3.2 (nine names) |
| D6 | `MAX_LINE` equals the number in the constants table in section 7 (65536) |
| D7 | The Alias row of the constants table says 1 to 16 characters from `A-Z`, `a-z`, `0-9` and `_`, and the code accepts a 16-character alias of those characters and rejects a 17-character one |

### 5.6 Game state: the server FSM

Each vector gives a state, an event, and what must follow. They are checked in Sprint 2, in `tests/test_fsm.py` (prompt 7).

| ID | Given and when | Expected |
| --- | --- | --- |
| L1 | `WAITING_FOR_PLAYERS`, nobody seated. A valid `CONNECT` arrives | The client is seated as `P1`. `LOBBY_WAIT` goes to that client only |
| L2 | `P1` is seated. A second client sends a valid `CONNECT` | It is seated as `P2`. `GAME_START` goes to both, each copy with its own `role` and the other player's alias as `partner_alias`. The state becomes `CLASS_SELECT` |
| L3 | Two players are seated. A third client sends `CONNECT` | That client gets `ERROR` `SERVER_FULL` with `fatal` true and is closed. Game state is unchanged |
| L4 | `P1` is seated and waiting. The same client sends `CONNECT` again | `ERROR` `UNEXPECTED_MESSAGE` |
| L5 | `CLASS_SELECT`. Either player sends a `MOVE` | `ERROR` `UNEXPECTED_MESSAGE` |
| L6 | `CLASS_SELECT`. A player sends a second `PICK_CLASS`, or a `class_id` that was not offered | `ERROR` `INVALID_MOVE` for each |
| L7 | `CLASS_SELECT`. Both players have picked | One `STATE_UPDATE` to both: phase `PATH`, floor 1, `active_player` `P1`. Each character has `hp`, `mp`, stats, items and abilities from their class |
| L8 | `PLAYER_TURN`. A player sends `PICK_CLASS` | `ERROR` `UNEXPECTED_MESSAGE` |
| L9 | `PLAYER_TURN`, `P1` active. `P2` sends any `MOVE`, including `EQUIP` | `ERROR` `OUT_OF_TURN` to `P2` only. Nothing changes |
| L10 | Phase `PATH`. The active player sends `USE_ABILITY`, or `CHOOSE_PATH` with a `path_id` that was not offered | `ERROR` `INVALID_MOVE` for each |
| L11 | Phase `COMBAT`. The active player uses an ability they do not have, one that costs more MP than they have, an `ENEMY` ability with no `target_id`, or one aimed at a dead enemy | `ERROR` `INVALID_MOVE` for each |
| L12 | Phase `COMBAT`. The active player uses an `ALL_ENEMIES` ability and also sends a `target_id` | Accepted. The `target_id` is ignored |
| L13 | A character with base `phys_str` 2 tries to equip an item with `min_phys_str` 5. Then they wear a +3 `phys_str` ring and try again. Then they try to unequip the ring | The first `EQUIP` is `INVALID_MOVE`. The second is accepted. The `UNEQUIP` is `INVALID_MOVE` |
| L14 | A valid `EQUIP` or `UNEQUIP` by the active player | `STATE_UPDATE` to both. `active_player` and `phase` are unchanged |
| L15 | Combat, `turn_order` `["P2","P1"]`. `P2` acts, then `P1` acts | After `P2`: `STATE_UPDATE` with `active_player` `P1`. After `P1`: a `STATE_UPDATE` with `active_player` null, then a second one after the enemies act, with `round` plus 1 and `active_player` `P2` |
| L16 | Combat, `turn_order` `["P1","P2"]`, `P1` at 0 HP | At the start of the round `active_player` is `P2`. After `P2` acts, the enemies act. `P1` never gets a turn |
| L17 | Combat. Both players are at 0 HP after the enemy phase | `GAME_OVER` `DEFEAT` |
| L18 | Combat. The last enemy dies while one player is at 0 HP and the other is not | The down player's `hp` becomes 1. The phase becomes `PATH` and the floor increases |
| L19 | Combat. The first player of the round kills the last enemy | The second player and the enemy phase are skipped. Phase `PATH`, and `active_player` is the path picker for the new floor (`P1` on odd floors, `P2` on even floors) |
| L20 | Final floor. The last enemy dies | `GAME_OVER` `VICTORY` |
| L21 | Either player disconnects during `IN_GAME` | The remaining player gets `GAME_OVER` `ABORTED`. The server goes through `CLEANUP` back to `WAITING_FOR_PLAYERS` |

### 5.7 Connection lifecycle

| ID | Given | Expected |
| --- | --- | --- |
| C1 | `recv()` returns M1, M2 and M3 (one chunk), then `b""` | `handle_line` is called three times with M1, M2, M3. `on_disconnect` is called once with cause `"EOF"`. The socket is closed |
| C2 | `recv()` raises `ConnectionResetError` | `on_disconnect` is called with cause `"RST"`. The socket is closed |
| C3 | `recv()` raises `BrokenPipeError` | `on_disconnect` is called with cause `"BROKEN_PIPE"` |
| C4 | `recv()` raises `TimeoutError` | `on_disconnect` is called with cause `"TIMEOUT"` |
| C5 | `recv()` returns 70000 bytes with no LF | One `ERROR` (`MALFORMED`, `fatal` true) is sent to that player, then `on_disconnect` is called with cause `"FRAMING"`. The socket is closed |
| C6 | A `DISCONNECT` message is handled, and then EOF arrives | `fsm_disconnect` is called exactly once |
| C7 | `sendall()` raises `BrokenPipeError` while sending to a player | `send_to` does not raise. `on_disconnect` is called for that recipient with cause `"SEND_FAILED"` |
| C8 | `send_to` on an object that has only `sendall()` | Exactly one framed message is written (it ends in LF) |
| C9 | `recv()` returns `b""` straight away | `serve_client` returns without calling `recv()` again |

## 6. Review checklist

Apply this to the result of every prompt before accepting it.

1. `pytest` passes, and the AI changed no test or document after prompt 1. If the repository is under git, `git diff` on `tests/` and on the two `.md` files shows nothing the AI did on its own.
2. No banned construct. This command prints nothing:

   ```bash
   grep -nE "pickle|eval\(|exec\(|splitlines|makefile|except:|except Exception|\.send\(" *.py
   ```

3. Names match the documents. The drift tests (D1 to D7) pass, and every `msg_type` string in the code is one of the nine.
4. Every handler in `fsm.py` cites a transition number, and each transition from 1 to 23 is cited at least once.
5. No game rule was invented. Anything the documents leave open (damage, healing, regeneration, enemy behavior) is a function that raises `NotImplementedError`.
6. The AI's reply lists the tests it ran, any deviation, any open question, and the sections it used. Each open question is answered by the student. If the answer changes the design, the document is updated first and the prompt is run again.

## 7. Verification status and run log

**Checked so far.** The vectors were run against the reference code in the blueprint and against a small reference parser written from the blueprint tables. None of that code was produced by these prompts.

- F1 to F10, S1 to S7, C1 to C5 and C7 to C9: against `read_lines`, `encode`, `serve_client` and `send_to` from blueprint sections 2.2 and 6.4. All pass.
- S8, P1 to P26 and Q1 to Q14: against a throwaway parser written from the tables in blueprint sections 3 and 4 (S8 also uses the blueprint's `encode`). S8 uses all 19 message samples in the blueprint. All pass.
- D1 to D7: the extraction logic works on the current blueprint (nine message types, six actions, five reasons, ten slots, nine stats, `MAX_LINE`, the alias rule).

**Not checked yet.** C6 and the game-state vectors L1 to L21 need the Sprint 2 code. The prompts themselves have not been run: no Sprint 2 code has been generated.

**Run log.** Add one row for each prompt run in Sprint 2, including failed runs.

| Date | Prompt | Test result | Where the AI deviated from the blueprint | What changed in the prompt or in `CLAUDE.md` |
| --- | --- | --- | --- | --- |
