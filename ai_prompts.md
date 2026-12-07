# AI Prompting and Constraint Strategy

- **AI tool:** Claude Code (Anthropic), working inside the project folder.
- **Source of truth:** `sprint_1_protocol.md` (the protocol blueprint: wire format), `sprint_1_fsm.md` (server states and transitions) and `sprint_2_concurrency.md` (threads, lock, output queues). The AI may use no other format.
- **Goal:** every function that turns a message into bytes, or bytes into a message, matches the blueprint exactly. Generic socket boilerplate is not accepted.
- **Prompt set:** v2 (Sprint 5 added rule 12, prompt 8 and the reconnection vectors)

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
| Uses `send()` and loses part of a long message | Framing rule: only the writer thread calls `sendall` | C8 (the fake socket has only `sendall`) |
| Invents field names such as `type`, `data` or `player` | Envelope and Names rules | S1 to S3, D1 to D5, P8 to P10 |
| Pretty-prints JSON, or lets a raw newline into a message | Framing rule: compact JSON, one LF | S1 to S4 |
| Accepts `true` or `1.5` where an int is required | Types rule | P12, P13, P21 |
| Crashes the server on malformed input | Parsers never raise | P5 to P8, F9 |
| Trusts an identity sent by the client | Envelope rule: no `player_id`, identity comes from the socket | P3, L9 |
| Swallows every exception around sockets | Sockets rule: catch the named exceptions, then `OSError` | C2 to C4, C15 and the grep in section 6 |
| Leaves a socket open when something raises while a connection ends | Sockets rule: `finally` closes the connection even if reporting its end raises | C16 |
| Lets a connection that has already left speak again, or be seated twice | Concurrency rule 11: a departed connection is ignored | C13 |
| Calls `sendall`, `recv`, `join` or `on_disconnect` while holding `state_lock`, or takes the lock twice | Concurrency rule 11 | C13 and the checks in section 6 |
| Lets a stalled client freeze the other player, or lets two threads write to one socket | Concurrency rule 11: `send_to` only queues, one writer thread per connection | C8, C10 |
| Closes a connection before its last message (fatal `ERROR`, `GAME_OVER`) has been sent | Sockets rule: close through `close_connection` | C5, C11 |
| Gives the two players different timestamps or a different order for one update | Concurrency rule 11: one timestamp per critical section, `P1` before `P2` | C14 |
| Adds heartbeats, acknowledgements or extra message types | Forbidden list | D1, D2 |
| Lets the client compute damage or other results | Server authority rule | review checklist |
| Invents damage formulas or enemy behavior | Game-rules rule: only the rules in `sprint_1_fsm.md` section 8, kept in `rules.py` | review checklist |
| Changes the tests or the documents so the code passes | Working method, step 4 | review checklist |
| Deletes the game when a client drops, or lets the remaining player keep playing while the other is away | Reconnection rule 12 | L23, L24, T7 |
| Sends `DISCONNECT` on Ctrl+C, so an interrupted client looks like a player who quit | Reconnection rule 12 | K2 |
| Adds a timer thread or a `sleep` for the grace period | Concurrency rule 11 and reconnection rule 12 | C17 and the thread check in section 6 |

## 3. System prompt (`CLAUDE.md`)

Copy this block into `CLAUDE.md` in the repository root.

```markdown
# Project rules: CS457 cooperative dungeon game (Sprint 5)

You are implementing a two-player cooperative text roguelike over TCP in Python 3.12. Use the standard library only (including threading, queue and unittest). Tests are unittest classes, which pytest also collects.

## Source of truth
- sprint_1_protocol.md (the protocol blueprint) defines the wire format: framing, the ten message types and their fields, validation order, ERROR reasons, connection handling and rejoining.
- sprint_1_fsm.md defines the server states, the 28 transitions, the turn rules and the edge cases, including the pause and rejoin rules of section 6.7.
- sprint_2_concurrency.md defines the threads, the lock, the output queues and the critical sections.
- Read the sections a task names before writing any code. Never work from memory or from a summary of these files.
- If the documents disagree, or the task needs something they do not specify, stop and ask. Do not guess and do not improve the design.
- Never edit any of these documents. If you think one is wrong, say so in your reply.

## Rules you must follow
1. Framing. One message per line: compact JSON (json.dumps with separators=(",", ":") and the default ensure_ascii), UTF-8, ended by a single LF byte. Receivers keep a bytes buffer per connection and split on b"\n" only, before decoding. Only a connection's writer thread calls sendall on its socket, and it sends whole messages. MAX_LINE is 65536.
2. Envelope. Exactly the keys msg_type, timestamp (int) and payload (object). Extra keys are ignored on input and never produced on output. There is no sender or player_id field: identity comes from the socket.
3. Names. Use the exact strings from the documents for message types, MOVE actions, ERROR reasons, roles ("P1", "P2"), phases, slots, stat keys, ability kinds and targets, game outcomes, states and connection statuses. Never rename, abbreviate or add one.
4. Types. A JSON boolean is not an integer. A float is not an integer. Check every range and format the tables state (the alias pattern, the stat ranges).
5. Validation order. Follow the seven steps in blueprint section 5 in that order. The first failure wins and produces the ERROR reason the blueprint defines. A rejected message never changes game state. The connection stays open unless the error is fatal.
6. Parsers never raise on bad input. They return an error value that carries the ERROR reason.
7. Server authority. The server computes every result: damage, healing, HP and MP, effective stats, equipment checks, loot and enemy actions. Clients send choices only and render STATE_UPDATE snapshots.
8. Sockets. recv() returning b"" is EOF and ends the receive loop. Catch ConnectionResetError, ConnectionAbortedError, BrokenPipeError and TimeoutError by name where the cause matters, and OSError last for every other socket error, as in blueprint section 6.4. on_disconnect is idempotent. Every send goes through send_to, which only queues the message. Close a connection with close_connection, never with a bare sock.close(). Every accepted socket gets SO_KEEPALIVE (with the KEEPALIVE values in blueprint section 7) and TCP_NODELAY.
9. State machine. Implement the states and transitions exactly as sprint_1_fsm.md section 4 lists them. Each handler cites its transition number or numbers in a one-line docstring.
10. Game rules. Every formula, dice roll and piece of game content (damage, healing, regeneration, backfire, enemy behavior, events, loot, run generation, classes, items, enemies) is defined in sprint_1_fsm.md section 8 and lives in rules.py. fsm.py calls rules.py and never hard-codes a number. Do not add or change a rule in code: if the task needs one that section 8 does not define, stop and ask.
11. Concurrency. One accept thread, and per connection one reader thread (serve_client) and one writer thread (writer_loop). One lock, state_lock, guards all game state, the seats and the registry of unseated connections. Take it only with `with state_lock:`. Parse (blueprint steps 1 to 4) outside it. Validate (steps 5 to 7), apply and queue the results in one critical section, with one timestamp for every message queued in it and P1's copy before P2's. Inside the lock there is no recv, sendall, sleep, join, blocking queue put, or call to on_disconnect or any other function that takes the lock. The FSM code takes no lock and does no I/O: it returns the messages to send and the connections to close. A DISCONNECT message is handled inside the critical section by depart(), the logic that on_disconnect also uses. Anything a departed connection still sends is ignored. The accept thread also runs the grace check once per pass of its loop, in one critical section.
12. Reconnection. During a run, only a DISCONNECT message, or a departure with cause ERROR, ends the run. Every other departure is a lost connection: the run enters PAUSED, the seat is held for GRACE_PERIOD, and nothing in the game state changes until the player rejoins or the deadline passes (sprint_1_fsm.md section 6.7, transitions 24 to 28). A CONNECT with the alias of a disconnected player seats that player again, and every connected player gets STATE_RESUME. The FSM never addresses a message to a disconnected player and reads no clock: the time arrives in Departure and GraceCheck. No timer thread and no sleep. The client sends DISCONNECT only for the quit command; on Ctrl+C it resets the connection.

## Forbidden
- New or renamed message types, fields, enum values, states or ERROR reasons. No heartbeats, acknowledgements, version fields or chat.
- Treating one recv() as one message. Using str.splitlines(), text-mode readers or socket.makefile().
- pickle, eval, exec, or any serializer except json.
- A bare except, or except Exception, around socket code.
- Game logic in the client. Trusting any value from a client without validating it.
- Dependencies other than the standard library.
- Holding state_lock across any blocking call, taking it twice in one thread, calling sendall outside writer_loop, creating a second lock, or starting any thread other than the accept, reader and writer threads.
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

Read: ai_prompts.md section 5 (all vector tables), and sprint_1_protocol.md sections 2.2, 2.3, 3, 4, 5 and 6.4.

Create these files, with one unittest test method per vector, named after the vector ID (for example test_F7_exact_max_line):
- tests/test_protocol.py: vectors F1 to F10, S1 to S8, P1 to P26, Q1 to Q14 and D1 to D7, one test class per group
- tests/test_server.py: vectors C1 to C16

Rules:
- Import protocol.py (encode, read_lines, parse_message, Message, ProtocolError, FramingError, MESSAGE_TYPES, MOVE_ACTIONS, ERROR_REASONS, SLOTS, STAT_KEYS, MAX_LINE) and server.py (serve_client, send_to, writer_loop, close_connection, on_disconnect, fsm_disconnect, depart, fsm_handle, handle_line, dispatch, state_lock, CLOSE, MAX_OUTQ, CLOSE_GRACE). Do not create these modules.
- In lifecycle tests, replace server.handle_line and server.on_disconnect with recording stubs (unittest.mock.patch.object). For C6, replace server.fsm_disconnect instead and keep the real handle_line, dispatch, depart and on_disconnect. For C13 and C14, replace server.parse_message and server.fsm_handle with stubs and keep the real handle_line and dispatch.
- Use a FakeSocket: recv() returns the next chunk from a list, then b"" once, and the test fails if recv() is called again after that. The fake used for writer_loop has only sendall(). Use a small player object with sock, outq (a queue.Queue), cause, a kill() that counts its calls, and a writer stub with join() and is_alive().
- Use only the inputs and expected results in the tables. Do not add vectors of your own.
- Where a vector says "every sample in the blueprint", load the JSON code blocks from sprint_1_protocol.md when the test runs. Do not copy them.
- Skip section 5.6 (game-state vectors) for now.

Done when: `python -m unittest discover -s tests` collects every test and each one fails only because protocol.py or server.py does not exist. Reply with the vector IDs covered by each file.
Stop and ask if a vector is ambiguous.
```

### Prompt 2: serializer

```text
Task: implement the serializer in protocol.py.

Read: sprint_1_protocol.md sections 2.1 and 3.1.

Implement: encode(msg_type: str, payload: dict, timestamp: int | None = None) -> bytes

Rules:
- Build a dict with exactly the keys msg_type, timestamp, payload, in that order. timestamp defaults to int(time.time()). The optional argument exists so tests are deterministic.
- Serialize with json.dumps(msg, separators=(",", ":")) and the default ensure_ascii, encode as UTF-8, and append one b"\n". No other whitespace, no CRLF.
- Raise ValueError if msg_type is not one of the ten names in blueprint section 1, or if payload is not a dict. Do not validate the payload contents here.
- Define MESSAGE_TYPES in protocol.py as a tuple of those ten names.
- Do not add a sender or player_id field.

Tests that must pass: tests/test_protocol.py S1 to S7 (S8 needs prompts 4 and 5), and D1.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 3: framing and extraction

```text
Task: implement receiver framing in protocol.py.

Read: sprint_1_protocol.md sections 2.2, 2.4 and 6.2. Section 2.2 has the reference loop; implement the same behavior.

Implement: MAX_LINE = 65536, class FramingError(Exception), and read_lines(sock), a generator that yields each complete line as bytes, without the LF.

Rules:
- Keep one bytes buffer per call. Read with sock.recv(4096). Split on the byte b"\n" only, before any decoding.
- recv() returning b"" is EOF: return. A partial line left in the buffer is discarded.
- Skip lines that are empty after strip(). Do not strip a trailing b"\r" from the line you yield.
- Raise FramingError if a complete line is longer than MAX_LINE, or if the buffer holds more than MAX_LINE bytes with no LF in it.
- Do not catch socket exceptions in this function. Let them propagate.
- Do not use str.splitlines(), text-mode readers or socket.makefile().

Tests that must pass: tests/test_protocol.py F1 to F10, and D6.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 4: parser for messages the server receives

```text
Task: implement the parser for the messages a client sends to the server.

Read: sprint_1_protocol.md sections 3.1, 3.2, 4.1, 4.4, 4.5, 4.9 and 5 (steps 2 to 4).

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

Tests that must pass: tests/test_protocol.py P1 to P26, and D2 to D5 and D7.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 5: parser for messages the client receives

```text
Task: extend parse_message so it also validates the messages a client receives.

Read: sprint_1_protocol.md sections 3.2 (every common type), 4.2, 4.3, 4.6, 4.7 and 4.8.

Rules:
- Add payload schemas for LOBBY_WAIT, GAME_START, STATE_UPDATE, ERROR and GAME_OVER to the same table-driven structure from prompt 4. Define the common types (Stats, Item, Ability, Character, Enemy, Path, Event, Class) once and reuse them.
- Check every key, type, enum and range the tables state: the stat ranges (1 to 10, except max_hp and max_mp, which are 10 to 100), the ten equipment slot keys, the role strings, the phase values, and which fields may be null.
- Failures return ProtocolError("MALFORMED", ...) as before. Extra keys are still ignored.
- Check the schema only. Do not check relations between fields (for example that hp is at most max_hp).

Tests that must pass: tests/test_protocol.py Q1 to Q14 and S8. Everything from prompts 2 to 4 must still pass.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 6: connection lifecycle

```text
Task: implement the connection lifecycle and the locking skeleton in server.py.

Read: sprint_2_concurrency.md sections 2 to 5 and 8, sprint_1_protocol.md sections 6 and 7, and sprint_1_fsm.md section 6.5.

Implement serve_client(sock, player), send_to(player, msg_type, payload, timestamp=None), writer_loop(player), close_connection(player) and on_disconnect(player, cause) as shown in blueprint section 6.4, plus these pieces from sprint_2_concurrency.md:
- A Conn class (sock, outq with maxsize=MAX_OUTQ, seat, departed, cause, the reader and writer threads, and kill(), which calls shutdown(SHUT_RDWR) and then close() and ignores OSError) and the accept loop with its limits: SO_KEEPALIVE with the KEEPALIVE values, TCP_NODELAY, UNSEATED_TIMEOUT until the player is seated, MAX_UNSEATED, and a 1 second accept timeout. An OSError from accept() never stops the loop.
- state_lock, a threading.Lock, a module-level session made by new_session(), and handle_line(player, line): parse_message outside the lock, then dispatch(player, message) inside `with state_lock:`. The line is dropped if the player is already departed.
- dispatch(player, message), which runs with the lock held. A DISCONNECT message calls depart(player, "DISCONNECT"). Any other message goes to fsm_handle(session, Event(player, message)). dispatch passes the result to apply_outcome, which takes one timestamp, first records the seat if the result says the sender was just seated (in the server's seat table, removing the sender from the registry of unseated connections and calling sock.settimeout(None)), then queues every message of the result with send_to using that timestamp in the order returned, and calls request_close for every connection in the result's close list. request_close marks the connection departed, frees its seat and registry entry and queues CLOSE.
- depart(player, cause), which runs with the lock held: if the player is not yet departed it marks it departed, calls fsm_disconnect(player, cause) and queues CLOSE for that connection. on_disconnect(player, cause) is `with state_lock:` followed by depart(player, cause), so it is idempotent.
- fsm_handle, new_session and fsm_disconnect(player, cause) are stubs until prompt 7. fsm_disconnect records the call and returns nothing.

Rules:
- Catch ConnectionResetError, ConnectionAbortedError, BrokenPipeError and TimeoutError by name where the cause matters, and OSError last for every other socket error, as the blueprint does. No bare except and no except Exception.
- Every send goes through send_to, which only queues (put_nowait). Only writer_loop calls sendall.
- Inside `with state_lock:` there is no recv, sendall, sleep, join, blocking queue put, or call to on_disconnect. Code that holds the lock never takes it again. A full queue is handled by kill(), as in the blueprint.
- recv() returning b"" ends the loop through read_lines. Do not add another recv() loop.
- serve_client's finally block calls on_disconnect once and then close_connection, and close_connection runs even if on_disconnect raises.
- No application heartbeat, and no recv() timeout on a seated player (blueprint section 6.3).
- Create no lock other than state_lock, and no thread other than the accept, reader and writer threads.

Tests that must pass: tests/test_server.py C1 to C16. C6, C13 and C14 use the stubs for fsm_handle and fsm_disconnect.
Done when: they pass. Reply with the tests run and the sections used.
```

### Prompt 7: game state machine

```text
Task: implement the server game state machine in fsm.py.

Read: all of sprint_1_fsm.md, sprint_1_protocol.md sections 4, 5 and 7, and sprint_2_concurrency.md section 4.

Rules:
- The states are exactly those in sprint_1_fsm.md section 3. PLAYER_TURN has three sub-states, chosen by phase. The decision nodes of the diagram (lobby_check, class_check, turn_check, move_check, outcome, enemy_outcome, phase_check) are small pure functions.
- Implement every transition, 1 to 23, of section 4 (prompt 8 adds 24 to 28). Each handler has a one-line docstring that cites its transition number or numbers.
- Apply validation steps 5 to 7 of blueprint section 5 in that order, with the ERROR reasons defined there. A rejected message changes nothing.
- fsm.py defines the dataclasses Event(sender, message), Departure(cause) and Result(messages, close, seated=None), the function handle(session, event) -> Result, and new_session(). messages is a list of (recipient, msg_type, payload). close is a list of recipients whose connections are closed once their queued messages are sent. seated is the role the sender was just seated as, or None. A recipient is "P1", "P2", or the sender's own handle for a client without a seat. An event is Event(sender, message), where message is a parsed Message or a Departure(cause). Handlers never touch sockets, locks or queues, so tests can build a session directly.
- All results are computed here, on the server. Use session.rng (a random.Random) for every random choice so tests can seed it.
- The game rules are in sprint_1_fsm.md section 8. Put the game content and one small function per formula or dice roll in rules.py, and have fsm.py call them. Do not add a rule that section 8 does not define.
- Connect the FSM to server.py from prompt 6: server.py imports handle as fsm_handle and new_session, and dispatch calls fsm_handle while holding state_lock and queues the Result. A DISCONNECT message never reaches the FSM: depart() turns it, like every other departure, into Event(sender, Departure(cause)) through fsm_disconnect (transitions 4, 20, 21 and 22). The FSM never takes the lock and never calls on_disconnect.

Tests: write tests/test_fsm.py from vectors L1 to L22 in ai_prompts.md section 5.6, one test per vector, and make them pass. Vectors L15 to L20 depend on dice rolls (dodge, enemy target, loot), so each test replaces those functions of rules.py with fixed answers.
Done when: they pass and nothing from earlier prompts fails. Reply with the tests run and the sections used.
Stop and ask if a vector or a transition is ambiguous.
```

### Prompt 8: stateful reconnection (Sprint 5)

```text
Task: implement stateful reconnection in protocol.py, fsm.py, server.py, client.py and ui.py.

Read: sprint_1_protocol.md sections 3.2 (Character), 4.1, 4.6, 4.9, 4.10, 5, 6.1, 6.3, 6.4, 6.5 and 7; sprint_1_fsm.md sections 1 to 4, 6.4, 6.5 and 6.7; sprint_2_concurrency.md sections 2 to 5 and 8.

Implement:
- protocol.py: STATE_RESUME in MESSAGE_TYPES (after DISCONNECT) with its payload schema, where state is checked against the STATE_UPDATE schema; connected (bool) in the Character type; and GRACE_PERIOD = 60.
- fsm.py: the PAUSED state, resume_state, each player's connection status (CONNECTED or TEMPORARILY_DISCONNECTED) and rejoin deadline, Departure(cause, now), GraceCheck(now), and transitions 24 to 28. Transition 20 now applies only to the causes DISCONNECT and ERROR. Every snapshot carries connected for both players.
- server.py: check_grace() at the top of every pass of the accept loop (CS6), and fsm_disconnect passing time.monotonic() in Departure. A rejoin uses the existing seating path in apply_outcome.
- client.py and ui.py: accept STATE_RESUME as the first message after CONNECT; on Ctrl+C, reset the connection (SO_LINGER on with a zero timeout, then close) without sending DISCONNECT; send DISCONNECT only for quit; show that the game is paused when the partner's connected is false; tell the player how to rejoin when the connection is lost.

Rules:
- Nothing in the session changes while PAUSED. A PICK_CLASS or MOVE in PAUSED gets UNEXPECTED_MESSAGE.
- The FSM never addresses a message to a disconnected player and reads no clock.
- No new thread, timer or lock. The grace check is one `with state_lock:` block on the accept thread, and log lines are printed after it.
- GRACE_PERIOD is a module constant, so tests can shorten it.
- The linger structure is two C ints on Linux and macOS and two unsigned shorts on Windows (blueprint section 6.4).

Tests that must pass: D1, S8, Q1 and Q15 to Q17, L21 and L23 to L30, C17 and C18, K1 to K5, and the checks T2, T5 and T7 to T9 of sprint_2_concurrency.md section 9. Everything from prompts 1 to 7 must still pass, except where a vector above replaces it.
Done when: they pass. Reply with the tests run and the sections used.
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
| S8 | Every single-message JSON sample in the blueprint (20 of them), passed through `encode` and then `parse_message` | Each comes back as an equal `Message` |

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
| Q1 | None: every server-to-client sample in the blueprint (`LOBBY_WAIT`, `GAME_START`, `STATE_UPDATE`, `ERROR`, `GAME_OVER`, `STATE_RESUME`) | Each returns a `Message` |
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
| Q15 | Alice's `connected` is missing, and separately, Alice's `connected` is `1` | `MALFORMED` for each |
| Q16 | The `STATE_RESUME` sample has `state.phase` `"LOBBY"` (its `state` is checked like a `STATE_UPDATE` payload) | `MALFORMED` |
| Q17 | The `STATE_RESUME` sample has no `classes` | `MALFORMED` |

### 5.5 Schema drift: the code must match the blueprint

These tests read `sprint_1_protocol.md` when they run. If someone changes the blueprint or the code without the other, one of them fails.

| ID | Check |
| --- | --- |
| D1 | `MESSAGE_TYPES` equals the ten names in the table in section 1 |
| D2 | `MOVE_ACTIONS` equals the first column of the action table in section 4.5 (six names) |
| D3 | `ERROR_REASONS` equals the first column of the reason table in section 5 (five names) |
| D4 | `SLOTS` equals the ten names in the Slot line of section 3.2 |
| D5 | `STAT_KEYS` equals the first column of the Stats table in section 3.2 (nine names) |
| D6 | `MAX_LINE` equals the number in the constants table in section 7 (65536) |
| D7 | The Alias row of the constants table says 1 to 16 characters from `A-Z`, `a-z`, `0-9` and `_`, and the code accepts a 16-character alias of those characters and rejects a 17-character one |

### 5.6 Game state: the server FSM

Each vector gives a state, an event, and what must follow. They are checked in Sprint 3, in `tests/test_fsm.py` (prompt 7).

| ID | Given and when | Expected |
| --- | --- | --- |
| L1 | `WAITING_FOR_PLAYERS`, nobody seated. A valid `CONNECT` arrives | The client is seated as `P1`. `LOBBY_WAIT` goes to that client only |
| L2 | `P1` is seated. A second client sends a valid `CONNECT` | It is seated as `P2`. `GAME_START` goes to both, each copy with its own `role` and the other player's alias as `partner_alias`. The state becomes `CLASS_SELECT` |
| L3 | Two players are seated. A third client sends `CONNECT` | That client gets `ERROR` `SERVER_FULL` with `fatal` true and is closed. Game state is unchanged |
| L4 | `P1` is seated and waiting. The same client sends `CONNECT` again | `ERROR` `UNEXPECTED_MESSAGE` |
| L5 | `CLASS_SELECT`. Either player sends a `MOVE` | `ERROR` `UNEXPECTED_MESSAGE` |
| L6 | `CLASS_SELECT`. A player sends a second `PICK_CLASS`, or a `class_id` that was not offered | `ERROR` `INVALID_MOVE` for each |
| L7 | `CLASS_SELECT`. Both players have picked | One `STATE_UPDATE` to both: phase `PATH`, floor 1, `final_floor` greater than 0, `active_player` `P1`. Each character has `hp`, `mp`, stats, items and abilities from their class |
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
| L21 | Either player quits during `IN_GAME`: a departure with cause `DISCONNECT`, and separately one with cause `ERROR` | The remaining player gets `GAME_OVER` `ABORTED` at once. The server goes through `CLEANUP` back to `WAITING_FOR_PLAYERS` |
| L22 | A connection that has not been seated sends a `MOVE`, a `PICK_CLASS` or any other message except `CONNECT` and `DISCONNECT` | `ERROR` `UNEXPECTED_MESSAGE` to that connection only. It stays unseated and game state is unchanged |
| L23 | `PLAYER_TURN`, `P1` active. `P1` departs with cause `RST` (and separately with `EOF`) | The state becomes `PAUSED`. One `STATE_UPDATE` goes to `P2` only, in which `players.P1.connected` is false and every other field except `log` equals the previous `STATE_UPDATE`. Nothing goes to `P1`, there is no `GAME_OVER`, and the close list is empty |
| L24 | `PAUSED`, `P1` disconnected. `P2` sends a `MOVE` while `P2` is `active_player`, and separately a `PICK_CLASS` | `ERROR` `UNEXPECTED_MESSAGE` to `P2` only for each. Nothing changes |
| L25 | `PAUSED`, `P1` disconnected during `PLAYER_TURN`. A connection that has not been seated sends `CONNECT` with `P1`'s alias | `seated` is `P1`. `STATE_RESUME` goes to `P1`, then to `P2`, each with its own `role`, the other player's alias as `partner_alias`, the classes from `GAME_START`, and the same `state`, in which both players' `connected` is true. The state is `PLAYER_TURN` again, and `active_player`, `phase`, `floor`, `round`, `turn_order`, both players' HP, MP and items, and the enemies are the same as before the loss |
| L26 | `PAUSED`, `P1` disconnected. A connection that has not been seated sends `CONNECT` with an alias that is neither player's, and separately with `P2`'s alias | `ERROR` `SERVER_FULL` with `fatal` true to that connection, which is closed, for each. Still `PAUSED`, and nothing changes |
| L27 | `PAUSED`, `P1`'s connection lost at time `t`. A grace check at `t + GRACE_PERIOD - 1`, then one at `t + GRACE_PERIOD` | The first check does nothing. The second sends `GAME_OVER` `ABORTED` to `P2`, with a `message` that names `P1`'s alias, puts `P2` in the close list, and goes through `CLEANUP` back to `WAITING_FOR_PLAYERS` |
| L28 | `PAUSED`, `P1` disconnected. `P2`'s connection is lost too, then `P2` rejoins, then `P1` rejoins | After `P2`'s loss: still `PAUSED`, and nothing is sent. After `P2` rejoins: `STATE_RESUME` to `P2` only, with `P1`'s `connected` false, still `PAUSED`. After `P1` rejoins: `STATE_RESUME` to both, and the state that was paused is restored |
| L29 | `PAUSED`, `P1` disconnected. `P2` sends `DISCONNECT` (a departure with cause `DISCONNECT`). Then a new connection sends `CONNECT` with `P1`'s alias | The run ends as `ABORTED` and goes through `CLEANUP` back to `WAITING_FOR_PLAYERS`. The later `CONNECT` is seated as `P1` of a new lobby and gets `LOBBY_WAIT` |
| L30 | `CLASS_SELECT`, `P1` has picked. `P2`'s connection is lost, then `P2` rejoins, then `P2` picks a class | `STATE_RESUME` to both with phase `CLASS_SELECT` and `P1`'s `class_id` kept. The state is `CLASS_SELECT`, and `P2`'s pick then starts the run as in L7 |

### 5.7 Connection lifecycle

| ID | Given | Expected |
| --- | --- | --- |
| C1 | `recv()` returns M1, M2 and M3 (one chunk), then `b""` | `handle_line` is called three times with M1, M2, M3. `on_disconnect` is called once with cause `"EOF"`. `CLOSE` is queued and the socket is closed |
| C2 | `recv()` raises `ConnectionResetError` | `on_disconnect` is called with cause `"RST"`. `CLOSE` is queued and the socket is closed |
| C3 | `recv()` raises `BrokenPipeError` | `on_disconnect` is called with cause `"BROKEN_PIPE"` |
| C4 | `recv()` raises `TimeoutError` | `on_disconnect` is called with cause `"TIMEOUT"` |
| C5 | `recv()` returns 70000 bytes with no LF | One `ERROR` (`MALFORMED`, `fatal` true) is queued for that player, then `on_disconnect` is called with cause `"FRAMING"`. `CLOSE` is queued behind the `ERROR` and the socket is closed |
| C6 | A `DISCONNECT` message is handled, and then EOF arrives | `fsm_disconnect` is called exactly once, and `CLOSE` is queued for that connection |
| C7 | A message is queued for a player and `writer_loop` runs with a socket whose `sendall()` raises `BrokenPipeError`, and again with a plain `OSError` | `send_to` does not raise. `on_disconnect` is called for that recipient with cause `"SEND_FAILED"`, and `writer_loop` returns |
| C8 | `send_to` queues one message, then `CLOSE`, and `writer_loop` runs with an object that has only `sendall()` | Exactly one framed message is written (it ends in LF), and `on_disconnect` is not called |
| C9 | `recv()` returns `b""` straight away | `serve_client` returns without calling `recv()` again |
| C10 | A player's queue is full when `send_to` is called. Separately, `cause` is `"BACKPRESSURE"` and the reader sees EOF | `send_to` does not block or raise, sets `cause` to `"BACKPRESSURE"`, calls `kill()` once and does not call `on_disconnect`. The reader's `on_disconnect` then uses the cause `"BACKPRESSURE"` |
| C11 | `close_connection` on a player with a queued message, once with a writer that has finished and once with a writer that is still alive after `join` | `CLOSE` is queued behind the message, `join` is given `CLOSE_GRACE`, the socket is closed, and `kill()` is called only in the second case |
| C12 | `handle_line` raises an unexpected exception (not a socket error) | `on_disconnect` is called once with cause `"ERROR"`, `CLOSE` is queued, the socket is closed, and the exception propagates out of `serve_client` |
| C13 | A line is handled by the real `handle_line` | `parse_message` runs while `state_lock` is not held, and `fsm_handle` runs while it is held. The lock is released afterwards, even if `fsm_handle` raises. A line from a player already marked departed is dropped without calling `fsm_handle` |
| C14 | `fsm_handle` returns messages for `P1` and `P2` from one `dispatch` call, with `seated` set to `"P1"` | Every message is queued with the same timestamp, in the order returned, and `send_to` is called with the lock held. The sender's seat is recorded, it leaves the registry of unseated connections, and its socket timeout is set to `None` |
| C15 | `recv()` raises a plain `OSError` (for example host unreachable) | `on_disconnect` is called with cause `"OS_ERROR"`. `CLOSE` is queued and the socket is closed |
| C16 | `on_disconnect` raises while `serve_client` is ending the connection | `CLOSE` is still queued and the socket is still closed, and the exception propagates |
| C17 | `check_grace` runs | It takes `state_lock` with `with`, calls `fsm_handle` with `Event(None, GraceCheck(now))` where `now` is `time.monotonic()`, passes the result to `apply_outcome`, and prints its log lines only after the lock is released. The accept loop calls it on every pass, including a pass where `accept()` timed out |
| C18 | `P1`'s old connection is departed and a new connection has been seated as `P1` (a rejoin). The old connection then reports EOF | `fsm_disconnect` is not called again, and `seats["P1"]` is still the new connection |

### 5.8 Client: reconnection

| ID | Situation | Expected |
| --- | --- | --- |
| K1 | The first message after `CONNECT` is the `STATE_RESUME` sample of blueprint section 4.10 | The client takes `role`, `partner_alias` and `classes` from it and draws the screen for its `state`. No `LOBBY_WAIT` or `GAME_START` is needed first |
| K2 | Ctrl+C (`KeyboardInterrupt`) while the client waits for input | No `DISCONNECT` is sent. The socket gets `SO_LINGER` on with a zero timeout and is closed. The client prints that the player can rejoin by running it again with the same alias within 60 seconds |
| K3 | The player types `quit` | `DISCONNECT` is sent, then the sending side is shut down (blueprint section 6.1) |
| K4 | A `STATE_UPDATE` in which the partner's `connected` is false, while `active_player` is the client's own role | The status line says the partner lost connection and the game is paused. It does not say "YOUR TURN" |
| K5 | EOF or a socket error before `GAME_OVER` | The client prints that the connection was lost and that the player can rejoin by running it again with the same alias within 60 seconds, and exits |

## 6. Review checklist

Apply this to the result of every prompt before accepting it.

1. `python -m unittest discover -s tests` passes (`pytest` runs the same tests), and the AI changed no test or document on its own to make code pass. If the repository is under git, `git diff` on `tests/` and on the `.md` files shows only changes the student approved.
2. No banned construct. This command prints nothing:

   ```bash
   grep -nE "pickle|eval\(|exec\(|splitlines|makefile|except:|except Exception|\.send\(" *.py
   ```

3. Names match the documents. The drift tests (D1 to D7) pass, and every `msg_type` string in the code is one of the ten.
4. Every handler in `fsm.py` cites a transition number, and each transition from 1 to 28 is cited at least once.
5. No game rule was invented. Every formula and every piece of game content in `rules.py` matches `sprint_1_fsm.md` section 8, and `fsm.py` contains no numbers of its own.
6. The AI's reply lists the tests it ran, any deviation, any open question, and the sections it used. Each open question is answered by the student. If the answer changes the design, the document is updated first and the prompt is run again.
7. Sending and locking follow `sprint_2_concurrency.md`. These commands print what is described:

   ```bash
   grep -n "sendall" *.py                              # server.py: only inside writer_loop. client.py: only inside send_message
   grep -nE "state_lock\.(acquire|release)" *.py        # nothing: the lock is only used as `with state_lock:`
   grep -nE "threading\.(Lock|RLock|Thread)\(" *.py      # server.py: one Lock, and Thread only for the reader and writer threads (the accept loop is the main thread). client.py: one Lock for its screen and one receiver Thread
   ```

   Read every `with state_lock:` block. It must contain no `recv`, `sendall`, `sleep`, `join` or `.put(` (only `put_nowait`), and no call to `on_disconnect`.

## 7. Verification status and run log

**Checked so far.** The vectors were run against the reference code in the blueprint and against a small reference parser written from the blueprint tables. None of that code was produced by these prompts.

- F1 to F10, S1 to S7, C1 to C5, C7 to C12, C15 and C16: against `read_lines`, `encode`, `serve_client`, `send_to`, `writer_loop` and `close_connection` from blueprint sections 2.2 and 6.4. All pass.
- S8, P1 to P26 and Q1 to Q14: against a throwaway parser written from the tables in blueprint sections 3 and 4 (S8 also uses the blueprint's `encode`). S8 uses all 19 message samples in the blueprint. All pass.
- D1 to D7: the extraction logic works on the current blueprint (nine message types, six actions, five reasons, ten slots, nine stats, `MAX_LINE`, the alias rule).

**Sprint 3 (2026-11-15).** The code now exists and every vector runs against it: 142 tests in `tests/`, all passing on Windows 11 with Python 3.12 (`python -m unittest discover -s tests`).

- F1 to F10, S1 to S8, P1 to P26, Q1 to Q14 and D1 to D7: `tests/test_protocol.py`.
- L1 to L22: `tests/test_fsm.py`, plus a test that plays 60 random games and checks that every message the FSM returns passes `parse_message`, that an out-of-turn `MOVE` is always refused, and that every transition a complete game uses is taken (4, 7, 11, 20 and 23 have tests of their own). Another test checks that every transition from 1 to 23 is cited in a handler docstring.
- C1 to C16: `tests/test_server.py`, plus the checks T1 to T6 of `sprint_2_concurrency.md` section 9 over real localhost sockets.
- The Sprint 3 command-line and DNS requirements and the client screens: `tests/test_client.py`.
- The review checklist greps were run and are clean.

**How Sprint 3 was actually run.** The plan above is one prompt per fresh session. In practice the student asked Claude Code to complete Sprint 3 in one request, and the seven tasks were done in order in a single session on 2026-11-15, each with its tests. Three things differ from the plan, and the rows below record them: the tests are `unittest` classes in four files instead of `pytest` tests in six, because `pytest` is not installed on the development machine; the game rules that Sprint 1 left open were chosen by the AI as defaults, written into `sprint_1_fsm.md` section 8 first, and are the student's to change; and the design documents were corrected where the code showed a flaw.

**Sprint 5 (2026-12-07).** The assignment requires stateful reconnection: a client that drops mid-game must be able to rejoin without losing the game state. The design was written into the documents before any code. The student chose a 60-second grace period, a frozen run while a player is away, rejoining by alias, and that only the `quit` command ends a run while Ctrl+C or a crash pauses it. The documents gained the `STATE_RESUME` message, the `connected` field, `GRACE_PERIOD`, the `PAUSED` state, transitions 24 to 28, rule 12, prompt 8, and the vectors Q15 to Q17, L23 to L30, C17, C18 and K1 to K5; S8, D1, Q1 and L21 were reworded. Prompt 8 then implemented the design in the same session: 163 tests in `tests/`, all passing on Windows 11 with Python 3.12. The new vectors are in `tests/test_protocol.py` (Q15 to Q17), `tests/test_fsm.py` (`ReconnectTests`, L23 to L30), `tests/test_server.py` (C17, C18, and T7 to T9 with T2, T5 and T6 reworked for the pause) and `tests/test_client.py` (`RejoinTests`, K1 to K5). K2 and K3 run `client.main` against a one-connection test server on localhost, which sees the reset from Ctrl+C as `ConnectionResetError` and the `quit` command as `DISCONNECT` followed by EOF.

**Run log.** One row for each prompt, including what failed.

| Date | Prompt | Test result | Where the AI deviated from the blueprint | What changed in the prompt or in `CLAUDE.md` |
| --- | --- | --- | --- | --- |
| 2026-11-15 | 1 (tests first) | Tests for F, S, P, Q and D written before `protocol.py`; C and L tests written with their modules | None | `unittest` instead of `pytest` (not installed); four test files instead of six. Prompt 1 and `CLAUDE.md` updated |
| 2026-11-15 | 2 to 5 (protocol) | 67 of 67 on the first run | Added beyond the vectors: non-standard JSON constants (`NaN`, `Infinity`) and deeply nested input are rejected as `MALFORMED` instead of raising | None |
| 2026-11-15 | 7 (FSM and rules) | 34 of 35 on the first run. The one failure was a wrong expected value in a test written by the AI (not a vector), which was corrected | The rules of the old "Not yet specified" list were needed for a playable game. The AI chose defaults and wrote them into `sprint_1_fsm.md` section 8 before coding. Enemy attack power was raised once after a 300-game simulation showed a 97% win rate | Rule 10, prompt 7 and checklist item 5 now point to section 8 and `rules.py` instead of `NotImplementedError` |
| 2026-11-15 | 6 (lifecycle) | 23 of 24 on the first run. The failing test (T4) sent more unread messages than `MAX_OUTQ`, so the server correctly dropped the connection; the test was reduced to 25 moves | Two design flaws found: `apply_outcome` could not route a message to a sender it had not seated yet or to a seat that `CLEANUP` had cleared, and on Windows `shutdown()` does not wake a blocked `recv()` | `sprint_2_concurrency.md` section 2 and blueprint section 6.4 corrected (server seat table, `request_close`, `kill()` also closes). Prompt 6 updated |
| 2026-11-15 | Client and UI (not one of the seven prompts) | 16 client tests pass; a full game was played by two `client.py` processes against `server.py` on localhost (`execution_log.txt`) | The client keeps one lock and one receiver thread of its own, and calls `sendall` in `send_message` | Checklist item 7 now says what `client.py` may contain |
| 2026-12-07 | Reconnect design (before prompt 8) | No code yet. The drift test D1 and sample test S8 will fail until prompt 8 adds `STATE_RESUME` to the code | None: the design was written into the documents first. Four choices were the student's (grace period, frozen run, Ctrl+C behavior, rejoin by alias) | Rules 3, 11 and the new rule 12, prompt 8, and the vectors listed above. `CLAUDE.md` updated from section 3 |
| 2026-12-07 | 8 (stateful reconnection) | The existing suite first: 136 of 142. The six failures were the tests whose vectors the design had changed (L21, S8, the citation range, T2, T5, T6); they were rewritten from the new vectors, and the new vectors were added. Then one new test (T2) failed on a race in the test itself: the server prints its log lines just after releasing the lock, so the test now waits for the line. The first draft of the K tests had two broken string escapes (a syntax error), fixed before they ran. 163 of 163 after that | None in the protocol or the FSM. Added for the logs and the screen only: the server logs each departure cause in words (for example `P1 left (cause RST): the connection was reset (ConnectionResetError)`) and says when a connection rejoins a seat; the client's help lists Ctrl+C | None |
| 2026-12-07 | File renames (not a prompt) | 163 of 163 after the renames | None | For the final documentation package, `sow.md`, `protocol_blueprint.md`, `fsm_specification.md` and `concurrency_design.md` became `sprint_0_sow.md`, `sprint_1_protocol.md`, `sprint_1_fsm.md` and `sprint_2_concurrency.md`, and `sprint_4_topology.yaml` was copied in from Sprint 4. Every reference was updated, including the source-of-truth list in section 3 and `CLAUDE.md`, the prompts' reading lists, the code docstrings, and the test that reads the blueprint's samples. The contents of the documents did not change |
