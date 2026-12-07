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
