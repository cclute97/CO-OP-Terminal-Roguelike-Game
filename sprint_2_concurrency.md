# Server Concurrency Design

- **Game:** Two-player cooperative text roguelike over TCP (see `sprint_1_protocol.md` and `sprint_1_fsm.md`).
- **Model chosen:** multi-threading (Option A). One reader thread and one writer thread per connection, one accept thread, and one lock that guards all game state.
- **Companion file:** `sequence_diagram.md` holds the Mermaid sequence diagrams that this document refers to.

## 1. Decision

The server accepts connections in its main thread and gives every connection two dedicated threads. The reader thread runs the blocking receive loop (`serve_client` and `read_lines`). The writer thread sends that connection's outgoing messages with `sendall()`. All game state lives in one `Session` object protected by one `threading.Lock`, called `state_lock`.

| Question | Threads (chosen) | Event loop with `selectors` (considered) |
| --- | --- | --- |
| Fit with the existing design | `read_lines`, `serve_client`, blocking sockets and `sendall()` stay, with one change to how `send_to` works (section 5) | Sending and receiving rules would have to be rewritten |
| Who protects shared state? | `state_lock`, with the rules in section 4 | Nothing: one thread touches the state |
| Stalled peer | Blocks only that connection's writer thread (section 5) | Needs output buffers and `EVENT_WRITE` handling |
| Server-driven `ENEMY_TURN` | Runs inline in the handler that ended the round, under the lock | Runs inline in the callback |

Why threads fit this project:

- The existing documents already assume them: the blocking `read_lines` loop, `serve_client(sock, player)`, `sendall()` in `send_to`, and the blueprint's note about "one thread broadcasting" while another player's socket is dead.
- Each client's code is a simple sequential loop, so there is no readiness bookkeeping to get wrong.
- The game state is small and every access is short, so a single coarse lock costs nothing noticeable with two players.

Costs we accept: every shared access needs the lock, a missed lock is a race, and a lock held across blocking I/O would stall everyone. Section 4 turns that last point into a rule.

## 2. Architecture

| Component | Role |
| --- | --- |
| Accept thread (main) | Blocking `accept()` loop on the listening socket, with a 1 second timeout so Ctrl+C works on Windows. Creates a `Conn` per accepted socket and starts its two threads. Once per loop, so about once per second, it also runs the grace check for players whose connection was lost (`sprint_1_fsm.md` section 6.7) |
| Reader thread | One per connection. Runs `serve_client(sock, conn)`: `read_lines`, then `handle_line` for each complete line |
| Writer thread | One per connection. Takes finished messages from `conn.outq` and sends each with `sendall()` |
| `Conn` | The `player` argument of the blueprint listings. It has `sock`, `outq` (a `queue.Queue` with `maxsize=MAX_OUTQ`), `seat` (`None`, `"P1"` or `"P2"`), `departed`, `cause`, the two thread objects, and `kill()`, which calls `shutdown(SHUT_RDWR)` and then `close()` and ignores `OSError`. Both are needed to wake a blocked `recv()`: `shutdown` does it on Linux and `close` does it on Windows |
| `Session` | The FSM session variables from `sprint_1_fsm.md` section 2 (`players` with each player's connection status and rejoin deadline, `phase`, `active_player`, `round`, `turn_order`, `floor`, `final_floor`, `rng`, `resume_state`, stats, items, enemies). Each seat holds an opaque handle for its `Conn`, or none while that player is disconnected. It is plain data that the FSM code reads and writes |
| Seat table and registry | `seats` maps `"P1"` and `"P2"` to the `Conn` in that seat, and `unseated` is the set of connections that have not been seated. Both are kept by the server next to `Session`. The server needs its own seat table because `CLEANUP` clears the seats in `Session` before the final `GAME_OVER` is routed. A disconnected player has no entry in `seats`: the FSM keeps the player's data, and a rejoining connection gets the entry back |
| `state_lock` | A `threading.Lock` (not reentrant) that guards everything in `Session` and the registry |

Thread count: one accept thread plus two per connection. With at most 2 seated players and 8 unseated connections, that is at most 21 threads (10 connections times 2, plus the accept thread), all daemon threads. Connections that are still closing after a run keep their two threads for up to 2 seconds more. A lost connection's threads end as usual, and a rejoining player's new connection gets two new threads, so the reconnect feature adds no thread and no timer: the grace check runs on the accept thread.

The accept loop:

```python
def accept_loop(lsock):
    lsock.settimeout(1.0)                       # lets the loop notice shutdown and Ctrl+C, and run the grace check
    while running:
        check_grace()                           # transition 28 for any rejoin deadline that has passed
        try:
            sock, addr = lsock.accept()
        except TimeoutError:
            continue
        except OSError:                         # for example a client that reset before accept() returned
            time.sleep(0.1)                     # never spin, and never stop accepting
            continue
        conn = Conn(sock)
        with state_lock:
            too_many = unseated_count() >= MAX_UNSEATED
            if not too_many:
                register_unseated(conn)
        if too_many:
            sock.close()
            continue
        set_options(sock)                       # SO_KEEPALIVE with the KEEPALIVE values, and TCP_NODELAY
        sock.settimeout(UNSEATED_TIMEOUT)       # removed when the player is seated
        conn.writer = threading.Thread(target=writer_loop, args=(conn,), daemon=True)
        conn.reader = threading.Thread(target=serve_client, args=(conn.sock, conn), daemon=True)
        conn.writer.start()
        conn.reader.start()
```

The pipeline for one received line, run by that connection's reader thread. Everything marked "lock held" runs inside `with state_lock:`:

```python
def handle_line(player, line):
    result = parse_message(line)           # steps 2 to 4: pure, touches no shared state, no lock (step 1 was read_lines)
    if result.is_error:
        send_to(player, "ERROR", result.error_payload)
        return
    with state_lock:                       # steps 5 to 7, mutation and queuing are ONE critical section
        if not player.departed:            # a connection that has already left is ignored
            dispatch(player, result.message)
        lines = take_notes()               # the log lines written inside this critical section
    show(lines)                            # printed only after the lock is released


def dispatch(player, message):             # lock held
    if message.msg_type == "DISCONNECT":
        depart(player, "DISCONNECT")       # not on_disconnect: that would take the lock again
        return
    apply_outcome(fsm_handle(session, Event(player, message)), player)   # the FSM is pure: no sockets, no locks, no queues


def apply_outcome(outcome, sender):        # lock held
    now = int(time.time())                 # one timestamp for everything queued in this critical section
    if outcome.seated:                     # the sender's CONNECT was accepted
        sender.seat = outcome.seated       # recorded first, so the sender's own LOBBY_WAIT or GAME_START finds it
        seats[outcome.seated] = sender
        unregister_unseated(sender)
        sender.sock.settimeout(None)       # a seated player may take minutes to move
    for recipient, msg_type, payload in outcome.messages:    # in the order the FSM returned them
        send_to(conn_for(recipient, sender), msg_type, payload, now)   # put_nowait only
    for recipient in outcome.close:
        request_close(conn_for(recipient, sender))


def conn_for(recipient, sender):           # lock held
    if recipient in ("P1", "P2"):
        return seats[recipient]            # the server's seat table: role -> Conn
    return sender                          # a client without a seat (the SERVER_FULL case)


def request_close(conn):                   # lock held
    conn.departed = True                   # anything it still sends is ignored
    unregister_unseated(conn)
    if seats.get(conn.seat) is conn:
        del seats[conn.seat]               # the seat is free for the next run
    try:
        conn.outq.put_nowait(CLOSE)        # sent after everything already queued
    except queue.Full:
        conn.kill()


def fsm_disconnect(player, cause):         # lock held
    departure = Departure(cause, time.monotonic())                  # the FSM starts the rejoin deadline from this time
    apply_outcome(fsm_handle(session, Event(player, departure)), player)   # transitions 4, 20, 21, 22, 24, 27


def check_grace():                         # called by the accept thread, never with the lock held
    with state_lock:
        check = GraceCheck(time.monotonic())
        apply_outcome(fsm_handle(session, Event(None, check)), None)   # transitions 28, 21, 22, or nothing
        lines = take_notes()
    show(lines)


def depart(player, cause):                 # lock held
    if player.departed:
        return
    player.departed = True
    fsm_disconnect(player, cause)
    request_close(player)


def on_disconnect(player, cause):          # called from a reader or writer thread, never with the lock held
    with state_lock:
        depart(player, cause)
        lines = take_notes()
    show(lines)
```

`dispatch`, `apply_outcome` and `depart` also write log lines with `note()`, which only appends to a list that `state_lock` guards. The thread that took the lock collects them with `take_notes()` and prints them with `show()` after releasing it, so a slow or paused console can never hold the lock. Those calls are left out of the listing above, except where they show the order.

The FSM returns a result with three parts: `messages`, the `(recipient, msg_type, payload)` triples to send; `close`, the recipients whose connections are closed once their queued messages are sent; and `seated`, the role the sender was just seated as, or `None`. `conn_for` maps `"P1"` and `"P2"` to the `Conn` in the server's seat table, and any other recipient to the sender's own connection (the `SERVER_FULL` case). `request_close` is the one place where a connection is retired: it marks the connection departed, removes it from the seat table and the registry, and queues `CLOSE`. `STATE_UPDATE` messages for P1 and P2 carry the same payload, and because `apply_outcome` queues them with the same timestamp, the two encoded copies are byte-identical.

A `DISCONNECT` message is handled inside the critical section by `depart`, the same logic `on_disconnect` uses after taking the lock itself, so a departure runs the FSM exactly once however many signals arrive.

How a lost connection and a rejoin use this pipeline, with no new code path for sending or closing:

- **Loss.** The lost connection's reader or writer calls `on_disconnect` as before. `depart` marks it departed and calls `fsm_disconnect`. For a cause other than `DISCONNECT` and `ERROR` during a run, the FSM pauses the run (transition 24 or 27) and returns at most one `STATE_UPDATE`, for the other player, and an empty close list. `request_close` then retires the lost connection and deletes its entry from `seats`, while the FSM keeps the player's data in `Session`.
- **Rejoin.** The returning client is a new connection, accepted and registered as unseated like any other. Its `CONNECT` goes through `handle_line` and `dispatch` as usual. The FSM accepts it (transition 25 or 26) and returns `seated` set to the lost player's role, so `apply_outcome` puts the new `Conn` in `seats`, takes it out of the registry and removes its receive timeout before it queues `STATE_RESUME`, exactly as for a first `CONNECT`.
- **Late signals from the old connection.** The old connection may still report EOF or a failed send after the new one has been seated. It is already departed, so `depart` returns at once, and `request_close` deletes a seat only if `seats.get(conn.seat) is conn`, so the new connection's entry is never touched.
- **Deadline.** `check_grace` passes the current monotonic time to the FSM. If a deadline has passed, the FSM ends the run (transitions 28, 21 and 22) and `apply_outcome` queues `GAME_OVER` and the close request for the player who is still connected. There is no sender, so the FSM addresses every message by role.

## 3. Connection lifecycle

| Phase | What happens | FSM transitions |
| --- | --- | --- |
| 1. Startup | Create the listening socket, `bind`, `listen`, start the accept loop | 1, 2 |
| 2. Accept | `accept()` returns. If 8 unseated connections already exist, the new socket is closed. Otherwise a `Conn` is created with `SO_KEEPALIVE` (30 s idle, 10 s interval, 3 probes), `TCP_NODELAY` and a 30 second receive timeout, and its reader and writer threads start. The connection is **unseated**: a socket, not yet a player | |
| 3. Registration | The reader thread parses a `CONNECT`. Inside the lock, the first valid one seats the connection as `P1` (reply `LOBBY_WAIT`) and the second as `P2` (reply `GAME_START` to both). Seating removes the receive timeout. A `CONNECT` while both seats are taken gets `ERROR SERVER_FULL` (fatal), then the connection is closed after the error is flushed | 3, 5, 6 |
| 4. Servicing | `CLASS_SELECT`, then the game loop. Each reader thread sits in `recv()`. Each received line is parsed outside the lock, then validated, applied and broadcast inside it. The writer threads deliver the results | 7 to 19 |
| 5. Quit | A `DISCONNECT` message (the player typed `quit`), or an unexpected exception in a handler (cause `ERROR`). For a `DISCONNECT` message, `dispatch` calls `depart` while it already holds the lock; for `ERROR`, the reader's `finally` block calls `on_disconnect`. The transition queues `GAME_OVER` for the remaining client and a close request on both connections | 4, 20, 21 |
| 5a. Lost connection | EOF (`recv()` returns `b""`), `ConnectionResetError` (a client stopped with Ctrl+C resets its connection on purpose), `ConnectionAbortedError`, `BrokenPipeError`, `TimeoutError`, any other `OSError`, a framing error, or a send failure or full queue reported by the writer. The detecting thread calls the idempotent `on_disconnect`. In the lobby the seat is freed. During a run the FSM pauses it and queues one `STATE_UPDATE` for the other player; the lost connection is closed, and the other player's connection stays open | 4, 24, 27 |
| 5b. Rejoin | Within 60 seconds, the lost player starts the client again. Its new connection goes through phases 2 and 3, and its `CONNECT` with the same alias seats it in the old role. `STATE_RESUME` is queued for every connected player and the run continues from where it stopped | 25, 26 |
| 5c. Deadline | No rejoin within 60 seconds. The accept thread's grace check ends the run as `ABORTED` and queues `GAME_OVER` and a close request for the player who is still connected | 28, 21 |
| 6. Reset | Inside the same critical section, `Session` is cleared, the seats are freed and every connected player's connection is marked departed. The writers flush, shut down and close their sockets. The server is back in `WAITING_FOR_PLAYERS`, and the accept loop never stopped | 22 |

Closing order: a writer that receives the close request sends everything queued before it, then calls `kill()` (`shutdown(SHUT_RDWR)`, then `close()`) on the socket. That makes the reader's `recv()` return or fail, so the reader exits, and the reader's `finally` block calls `on_disconnect` (a no-op by then) and `close_connection` (section 5). Marking both connections departed at cleanup means the EOF caused by our own close is ignored, as `sprint_1_fsm.md` section 6.5 requires.

Ordering: cleanup resets the session, frees the seats and asks both connections to close, and the server is back in `WAITING_FOR_PLAYERS` at once. Each connection sends its queued messages first, and its socket is closed within `CLOSE_GRACE` (2 seconds). A client that reconnects right away gets a new connection and is not affected by the old ones. `sprint_1_fsm.md` section 6.6 describes the same order.

## 4. Thread safety and state isolation

### 4.1 Shared resources

| Resource | Written by | Read by | Protection |
| --- | --- | --- | --- |
| Session variables (`phase`, `active_player`, `round`, `turn_order`, `floor`, `final_floor`, `resume_state`) | FSM handlers | FSM handlers, the snapshot builder | `state_lock` |
| Each player's connection status and rejoin deadline | FSM handlers (transitions 24 to 27) | The grace check (transition 28), the snapshot builder (`connected`) | `state_lock`. The accept thread reads the deadlines only inside `check_grace`'s critical section |
| Player data: class, HP/MP, stats, equipment, inventory, abilities | FSM handlers | The snapshot builder | `state_lock` |
| Enemies and progress (`enemies[].hp`, `round`, `log`) | FSM handlers | The snapshot builder | `state_lock` |
| `rng` | FSM handlers | FSM handlers | `state_lock`. It is only used inside critical sections, so the order of random draws is a single, well-defined sequence |
| Seats in `Session`, the server's seat table (`seats`) and the registry of unseated connections | FSM handlers, accept thread, `apply_outcome` (seating and rejoining), `request_close` | Everything that sends or seats | `state_lock` |
| `Conn.departed` and `Conn.seat` | `depart`, `apply_outcome`, `request_close` | `handle_line`, `depart` | `state_lock` |
| `Conn.cause` | Any thread, by a single assignment of a string (`send_to`) | `serve_client` and `writer_loop` | None. This is the one shared variable outside the lock. A single assignment is atomic, and it only ever changes from `None` to `"BACKPRESSURE"`, so a stale read just yields the generic cause |
| `Conn.outq` | Any thread holding the lock (producers) | The connection's writer thread | `queue.Queue` has its own internal mutex. Producers use `put_nowait` |
| `Conn.sock` | Reader: `recv`. Writer: `sendall`. Any thread: `kill()` | | One reader and one writer per socket. Python allows `recv` and `sendall` from different threads, and `shutdown` and `close` are safe from any thread: a later call on the closed socket raises `OSError`, which both loops already handle |
| Receive buffer | Reader thread only | Reader thread only | A local variable of `read_lines`; never shared |
| Encoded messages | `dispatch`, under the lock | Writer threads | Immutable `bytes`. The two copies of a `STATE_UPDATE` are encoded from the same snapshot with the same timestamp, so they are identical |

### 4.2 Lock rules

- **L1. One lock.** `state_lock` is the only lock the program creates. Acquire it only with `with state_lock:`, so it is released on every path, including exceptions.
- **L2. Check and act together.** Turn check, legality check, mutation, snapshot and queuing all happen in one `with` block. The Python GIL does not make this safe by itself: a check followed by a change is two steps, and another thread can run between them.
- **L3. No blocking while locked.** Inside the lock: no `recv`, no `sendall`, no `sleep`, no `join`, no blocking `queue.put`. Sends use `send_to`, which only calls `put_nowait`.
- **L4. No re-entry.** `state_lock` is not reentrant. Code that already holds it never calls `on_disconnect` or anything else that takes it (a `DISCONNECT` message calls `depart`, which does not). Locked code that detects a dead peer only calls `shutdown` on that socket; the reader or writer thread of that connection then reports the departure from outside the lock.
- **L5. Lock order.** Lock order is `state_lock` first, then the queue's internal mutex (inside `put_nowait`). No code acquires them in the other order: the writer calls `get()` and `sendall()` without `state_lock`, and calls `on_disconnect` only after `sendall()` has failed. With one program-level lock and this fixed order, deadlock is not possible.
- **L6. Parse outside, validate inside.** Validation steps 1 to 4 (framing in `read_lines`, the rest in `parse_message`) need no shared state, so they run before the lock is taken. That keeps critical sections short and lets a malformed message from one player never wait for the other player's move.
- **L7. Publish, don't share.** The FSM builds a snapshot into a fresh dict, `dispatch` encodes it while the lock is held, and only the encoded bytes leave the critical section.

### 4.3 Critical sections

| # | Where | Acquire | Inside | Release |
| --- | --- | --- | --- | --- |
| CS1 | `CONNECT` handler | `with state_lock:` | Check state and seats, seat the connection, remove its timeout, queue `LOBBY_WAIT`, or queue `GAME_START` to both (transitions 3, 5, 6). In `PAUSED`, with the alias of a disconnected player: seat the connection in that role, remove its timeout and queue `STATE_RESUME` to every connected player (25, 26). On a third client, or any other `CONNECT` while paused: queue `SERVER_FULL` and a close request | End of the `with` block |
| CS2 | `PICK_CLASS` handler | `with state_lock:` | Steps 5 to 7, record the pick. If both are in: initialise both characters, generate the run with `rng`, set `floor = 1`, `phase = PATH`, `active_player = P1`, queue the snapshot to both (transitions 7 to 9) | End of the block |
| CS3 | `MOVE` handler | `with state_lock:` | Steps 5 to 7. If accepted: apply the action, classify the result, run `ENEMY_TURN` inline if the round ended, update progress, build one snapshot per update, queue it to P1 then P2 (transitions 10 to 19). On the final outcome: queue `GAME_OVER` and close requests, clear `Session` (17, 18, 21, 22) | End of the block |
| CS4 | `on_disconnect` (or `dispatch` for a `DISCONNECT` message) | `with state_lock:` | `depart`: if `departed`, return. Otherwise mark it, then run transition 4 (lobby), 20 (player quits: `ABORTED`, queue `GAME_OVER` to the remaining client, queue close requests, clear `Session`), or 24 or 27 (connection lost: pause, record the deadline, queue one `STATE_UPDATE` for the other player if connected), and queue a close request for the departing connection | End of the block |
| CS5 | Accept loop | `with state_lock:` | Count and register an unseated connection. It leaves the registry when it is seated (`apply_outcome`) or when it departs | End of the block |
| CS6 | Grace check, on the accept thread (`check_grace`) | `with state_lock:` | Pass the current monotonic time to the FSM. If the run is paused and a deadline has passed: `ABORTED`, queue `GAME_OVER` and a close request for the player who is still connected, clear `Session` (transitions 28, 21, 22). Otherwise nothing changes | End of the block |

`on_disconnect`, `depart` and the other functions that run with the lock held are shown in section 2.

### 4.4 Hazards and how the design handles them

| Hazard | What would go wrong | Handling |
| --- | --- | --- |
| Two `MOVE`s at the same moment | Both threads pass the turn check, then both mutate | L2: the check and the mutation are one critical section. The second thread then validates against the state the first one left |
| Torn snapshot | `STATE_UPDATE` built while another thread changes HP or `active_player` | L7: the snapshot is built under the lock |
| Interleaved bytes on a socket | Two threads call `sendall()` on the same socket and their messages are mixed | Only the connection's writer thread ever calls `sendall()` on it |
| Players see updates in different orders | Thread A queues update 1 then 2 for P1, thread B the reverse for P2 | Both queues are filled inside one critical section, so the order of updates is the order in which threads held the lock |
| Blocking I/O under the lock | A stalled peer freezes every thread that needs the lock | L3, and queues with writer threads (section 5) |
| Disconnect storms | One departure produces EOF, a failed send and a reset, each starting a transition | `on_disconnect` is idempotent under the lock (CS4) |
| Deadlock from re-entry | `send_to` hits a full queue, calls `on_disconnect`, which takes the held lock | L4: locked code only calls `kill()`; departures are reported from outside the lock |
| Lost final message | The reader closes the socket before the writer sent `GAME_OVER` or a fatal `ERROR` | `close_connection` waits (up to 2 s) for the writer after queuing a close request |
| A departed connection keeps talking | Its late `CONNECT` seats it again in the next lobby while its socket is being closed | `handle_line` drops every line from a departed connection, checked under the lock |
| Data arriving at a closing socket | The server's TCP stack answers with an RST, which can make a client lose a `GAME_OVER` it has not read yet | Clients send nothing after `GAME_OVER` or a fatal `ERROR` (blueprint section 6.4). A later hardening step is to half-close with `shutdown(SHUT_WR)` and keep reading until the peer closes |
| Random-number races | Two threads draw from `rng` and the sequence differs from run to run for no reason | `rng` is used only under the lock |
| Thread leaks | Threads left blocked on dead sockets | `kill()` wakes both threads of a connection on Linux and on Windows. All threads are daemon threads |
| A lost connection's late signals after the rejoin | The old connection reports EOF or a failed send after the new one took the seat, and the seat or the run is lost a second time | The old connection is departed, so `depart` ignores it, and `request_close` deletes a seat only if it still maps to that connection |
| A rejoin at the same moment as the deadline | The `CONNECT` seats the player while the grace check ends the run, leaving a seated player in a cleared session | Both run under `state_lock`. Whichever goes first wins, and the other sees its result: a cleared deadline, or a new lobby in which the `CONNECT` is an ordinary first `CONNECT` |
| Moves while the run is paused | The connected player keeps playing, so the run the lost player rejoins is not the one they left | In `PAUSED` the FSM accepts no `PICK_CLASS` or `MOVE` (step 5, `UNEXPECTED_MESSAGE`), and nothing else changes the session until the rejoin |
| A timer for the grace period | A timer thread or a `sleep` would break the thread rules or hold the lock | No timer: the accept thread's loop already wakes at least once per second and runs `check_grace` in a short critical section |

**Moves at the same moment.** If both players send a `MOVE` before either is processed, both reader threads parse in parallel and then compete for `state_lock`. Whichever acquires it first runs to completion, and the other validates against the result. The state is consistent either way, but which outcome the waiting player gets depends on the lock order. For example, with P1 active and the turn passing to P2 afterwards: if P2's thread wins the lock, its message gets `OUT_OF_TURN` and P1's is accepted. If P1's thread wins, P1's move is accepted, the turn passes, and P2's message is then judged as an ordinary move by the now-active player. `CLASS_SELECT` is order-independent: the two picks commute, and the run starts when the second one is accepted. See diagram 2 in `sequence_diagram.md`.

## 5. Sending, queues and back-pressure

Every message goes through `send_to`, a network failure never raises to its caller, and a failure is charged to the recipient. `send_to` only queues the message, and `sendall()` runs in the recipient's writer thread, so no thread ever blocks on a socket while holding the lock. The code below is the reference code from `sprint_1_protocol.md` section 6.4, repeated so that this document stands alone. The two copies are identical.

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

How a stalled client is handled:

1. Its writer thread blocks in `sendall()` because the kernel buffer is full. Nothing else is affected: the other player's writer, both reader threads and the lock are free.
2. Meanwhile, queued messages pile up in its `outq`. At `MAX_OUTQ` (64 messages, far more than a turn-based game produces) `send_to` marks the cause `BACKPRESSURE` and calls `kill()`.
3. That wakes the blocked writer with an error and the reader with EOF. One of them calls `on_disconnect` with the cause `BACKPRESSURE`. That is a lost connection, so the run pauses and the other player is told (transition 24). The stalled client can rejoin with a new connection within 60 seconds; otherwise the run ends as `ABORTED` and the other player gets `GAME_OVER`.

The queue is FIFO and holds whole encoded messages, so a message is either fully sent or the connection is dropped, and messages for one socket never interleave.

## 6. Turn enforcement and broadcast

- **Enforcement.** Every `MOVE` goes through the seven-step validation order. Step 6 (`active_player` check, FSM transition 10) and step 7 (legality, transition 11) reject a message with `ERROR` to the sender only, with no state change. Because the check and the mutation are one critical section (L2) and validation happens before mutation, a rejected or out-of-turn `MOVE` cannot corrupt the game state, whatever the other thread is doing.
- **Broadcast.** After an accepted `PICK_CLASS` or `MOVE`, and after the enemies act, the FSM returns one `STATE_UPDATE` snapshot for both players, and `dispatch` queues it for P1 and then P2 with the same timestamp inside the same critical section. No other thread can queue an update in between, so both clients get the same updates in the same order.
- **What "synchronous" means here.** TCP cannot deliver to two hosts at the same instant. What the design guarantees is that both clients receive byte-identical snapshots, in the same order, queued in one critical section, with per-connection ordering from TCP. A client that reads slowly receives its copy later but never out of order and never skipped. Since the next `MOVE` is only valid after the update that gave the player the turn, the late client cannot be ahead of the other.

The full flows are in `sequence_diagram.md`: accepted and rejected moves (diagram 1), simultaneous moves (diagram 2), round completion and progress (diagram 3), and the connection lifecycle (diagram 4).

## 7. Shared progress ("score") synchronization

The game is cooperative, so there are no per-player scores and no leaderboard. The score is the party's shared progress through the dungeon.

| Progress data | Where it lives | Where clients see it |
| --- | --- | --- |
| `floor` and `final_floor` | `Session` | `STATE_UPDATE.floor`, `final_floor` |
| Each player's HP and MP | `Session.players` | `STATE_UPDATE.players.P1/P2.hp`, `mp` |
| Enemy HP (encounter progress) and `round` | `Session` | `STATE_UPDATE.enemies[].hp`, `round` |
| What just happened | Built per update | `STATE_UPDATE.log` |
| Final result | Computed on entering `GAME_OVER` | `GAME_OVER.outcome` and `floor_reached` |

Storage: all progress lives in one in-memory `Session` object guarded by `state_lock`. It is not persisted, and it is cleared in `CLEANUP` (transition 22), so each run starts from nothing. A lost connection does not clear it: the session stays in memory, unchanged, while the run is paused, and a rejoining player receives all of it in `STATE_RESUME`.

Update and broadcast logic:

1. A handler changes the progress fields while applying a move or the enemies' actions (for example `floor += 1` when an encounter is cleared, transition 16). This happens inside the critical section.
2. The transition returns the `STATE_UPDATE` once, at its end, and `dispatch` queues it. The snapshot contains all progress fields, so a client never has to merge partial information.
3. When a combat round completes, the sequence is: the second player's `MOVE`, a `STATE_UPDATE` with `active_player` null (transition 15), the enemies act, and a second `STATE_UPDATE` with the new `round` and updated HP (transition 19). Both are queued inside the critical section of the `MOVE` that ended the round.
4. The run ends with a last `STATE_UPDATE` (if any) followed by `GAME_OVER` carrying `floor_reached`, which is the final shared score.

## 8. Limits and failure handling

| Case | Handling |
| --- | --- |
| Line longer than `MAX_LINE` (65536), or receive buffer larger with no LF | `ERROR MALFORMED` (fatal), then the connection is closed after the error is flushed |
| Per-connection queue full (`MAX_OUTQ` = 64 messages) | Connection shut down, cause `BACKPRESSURE`. During a run this is a lost connection: the run pauses for up to 60 seconds |
| Lost connection during a run (any cause except `DISCONNECT` and `ERROR`) | The run pauses and the seat is held for `GRACE_PERIOD` (60 s). The accept thread checks the deadline about once per second. A rejoin with the same alias continues the run; otherwise it ends as `ABORTED` |
| Unseated connection that sends nothing for 30 s | `TimeoutError` in the reader, treated as a departure with no FSM effect |
| More than 8 unseated connections at once | New ones are accepted and closed immediately, with no `ERROR`, because they never sent a `CONNECT` to answer. This only happens under abuse; a normal third player is handled by `SERVER_FULL` |
| Final message flush when closing | `close_connection` waits up to 2 s for the writer, then forces the close |
| Dead peer with no FIN or RST | `SO_KEEPALIVE` (30 s idle, 10 s interval, 3 probes) produces an error in about 60 s. No receive timeout is set on a seated socket, because a human may take minutes to move |
| `accept()` fails (for example a client reset before it was accepted) | The accept loop sleeps 0.1 s and goes on. It never stops accepting |
| Unexpected exception in a handler | Not caught: only socket errors (the named exceptions, then `OSError`) are handled. An uncaught exception ends that reader thread, and its `finally` block calls `on_disconnect(player, cause="ERROR")` and then `close_connection`, so the other player is told via `ABORTED` (blueprint section 6.4). The run is not paused, because the change that raised may be half applied |
| Ctrl+C or shutdown request | The accept loop's 1 s timeout sees the shutdown flag (transition 23); daemon threads end with the process |

## 9. Verification plan

These checks show that two clients are served concurrently without blocking the server.

| # | Scenario | Expected result |
| --- | --- | --- |
| T1 | Two scripted clients connect, pick classes and play a few turns | Both receive every `STATE_UPDATE`, identical in content |
| T2 | P2's client stops reading after the run starts while P1 repeatedly equips and unequips an item (free actions, each of which broadcasts a `STATE_UPDATE`) | P1 still gets replies immediately. P2's kernel buffer and then its queue fill up to `MAX_OUTQ`, P2's connection is dropped (cause `BACKPRESSURE`), and P1 receives a `STATE_UPDATE` in which P2's `connected` is false. When the grace period runs out, P1 receives `GAME_OVER` (`ABORTED`) |
| T3 | One client sends a message one byte at a time while the other plays normally | The normal client is never delayed, and the slow message is processed when its LF arrives |
| T4 | Both players send a `MOVE` at the same instant, repeated thousands of times | Exactly one `active_player` at every moment, no exception, and both clients' last `STATE_UPDATE` is identical |
| T5 | A peer is killed while a broadcast is queued | The surviving client gets a `STATE_UPDATE` in which the killed player's `connected` is false. When the grace period runs out, it gets `GAME_OVER` (`ABORTED`), and the server returns to `WAITING_FOR_PLAYERS` |
| T6 | Play ten full runs back to back | The thread count returns to its starting value after each run, so no threads leak |
| T7 | Mid-run, P1's connection is reset (the client closes with `SO_LINGER` on and a zero timeout). Within the grace period a new connection sends `CONNECT` with P1's alias | The server logs the lost connection with cause `RST`. P2 gets a `STATE_UPDATE` with P1's `connected` false, and a `MOVE` from P2 gets `ERROR` (`UNEXPECTED_MESSAGE`). After the rejoin both clients get `STATE_RESUME` with identical `state`, which matches the last snapshot before the loss except for `log`. The player who was active moves next and the run continues to its end |
| T8 | Mid-run, P1 sends `DISCONNECT` | P2 gets `GAME_OVER` (`ABORTED`) at once, with no grace period, and the server returns to `WAITING_FOR_PLAYERS` |
| T9 | Both players' connections are lost, then both rejoin, one after the other | The first to rejoin gets `STATE_RESUME` with the other player's `connected` still false, and its `MOVE` is refused. After the second rejoin both get `STATE_RESUME` and the run continues |

Sprint 3 status: T1 to T6 are automated in `tests/test_server.py` (`EndToEndTests`), which runs the real accept loop, threads, lock and queues over localhost sockets. T4 uses 25 simultaneous moves per player and T6 uses three runs, to keep the test suite fast. All six pass on Windows 11 with Python 3.12.

Sprint 5: T2, T5 and T7 to T9 cover the reconnect design. The tests shorten `GRACE_PERIOD` to a fraction of a second so they do not wait 60 seconds, and drive the grace check directly instead of waiting for the accept loop's next pass.

## 10. Relationship to the other documents

This design and the three other documents now describe one system. Where each rule lives:

| Rule | Where it is defined |
| --- | --- |
| Wire format, validation order, ERROR reasons, the `send_to`, `writer_loop`, `close_connection` and `serve_client` reference code, the server limits | `sprint_1_protocol.md` sections 2, 5, 6.4 and 7 |
| States, transitions, cleanup order, disconnect handling, the pause and rejoin rules, the FSM as a pure function that returns messages and connections to close | `sprint_1_fsm.md` sections 1, 4 and 6 (6.7 for rejoining) |
| The `STATE_RESUME` message, the `connected` field, `GRACE_PERIOD`, and which departures are a quit and which a lost connection | `sprint_1_protocol.md` sections 4.10, 6.3, 6.5 and 7 |
| Threads, the lock and its rules, critical sections, queues, back-pressure, progress sync, the grace check | This document |
| The rules the AI must follow (`CLAUDE.md` rules 11 and 12), prompts 6 to 8, vectors C1 to C18, L22 to L30 and K1 to K5, the lock and `sendall` checks in the review checklist | `ai_prompts.md` |

What the threaded design changed in the Sprint 1 documents, all of it already applied:

- `sprint_1_protocol.md`: `send_to` queues and a writer thread calls `sendall()`; `serve_client`'s `finally` block calls `on_disconnect` once and then `close_connection`; `send_to` takes an optional timestamp; the first player is the first client to send a valid `CONNECT`; `final_floor` is 0 until the run is generated; `serve_client` catches `OSError` last and closes the connection even if reporting its end raises; a connection that has not been seated gets `UNEXPECTED_MESSAGE` for anything except `CONNECT` and `DISCONNECT`; the server limits and the `on_disconnect` causes (`BACKPRESSURE`, `ERROR`) are listed in section 7.
- `sprint_1_fsm.md`: a concurrency note, the cleanup order, the unseated-connection rule, and which thread detects a disconnect.
- `ai_prompts.md`: the source-of-truth list, rules 1 and 8 and the new rule 11 in `CLAUDE.md`, the forbidden list, prompts 1, 6 and 7, vectors C1, C2, C5, C6 to C9 and L7 reworded and C10 to C16 and L22 added, and two new review checks. Vectors C1 to C5, C7 to C12, C15 and C16 were run against the reference code in blueprint section 6.4 (all pass).

What Sprint 3 changed in this document, after the code was written and tested:

- `apply_outcome` records the sender's seat before it queues messages, and the server keeps its own seat table. With the earlier order, the sender's own `LOBBY_WAIT` could not be routed, and after `CLEANUP` had cleared `Session` the final `GAME_OVER` had no seat to go to.
- `request_close` marks the connection departed and frees its seat and registry entry, so `sprint_1_fsm.md` section 6.6 ("marks both connections departed") has one place in the code.
- `kill()` also closes the socket, because on Windows `shutdown(SHUT_RDWR)` alone does not wake a `recv()` that is blocked in another thread.
- Log lines are collected under the lock and printed after it is released (rule L3).
- All vectors (F, S, P, Q, D, L and C) and the checks T1 to T6 now run against the real code and pass.

What Sprint 5 (2026-12-07) changed in this document, for stateful reconnection:

- A lost connection during a run pauses it instead of ending it (transitions 24 and 27), and only a `DISCONNECT` message or an unexpected handler exception ends the run at once (transition 20). The lifecycle table, CS4, the stalled-client steps and the limits table say so.
- The accept thread runs `check_grace` once per loop (CS6, transition 28), so the 60-second grace period needs no new thread, timer or lock.
- `Departure` carries the monotonic time at which the server noticed the loss, and a new FSM event, `GraceCheck`, carries the current monotonic time. The FSM still does no I/O and reads no clock.
- A rejoining player uses the ordinary seating path in `apply_outcome`. A disconnected player has no entry in `seats`, and `request_close`'s existing identity check keeps an old connection from freeing the seat of the new one.
- New hazards (late signals from the old connection, a rejoin racing the deadline, moves while paused, a timer) and checks T7 to T9. T2 and T5 now expect a pause before `ABORTED`.
- For the final documentation package, the documents were renamed: `concurrency_design.md` is now this file, `sprint_2_concurrency.md`; `protocol_blueprint.md` is `sprint_1_protocol.md`; `fsm_specification.md` is `sprint_1_fsm.md`; and `sow.md` is `sprint_0_sow.md`. The contents did not change.
