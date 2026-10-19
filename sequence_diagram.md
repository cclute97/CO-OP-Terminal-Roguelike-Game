# Sequence Diagrams: Turn Synchronization, State Broadcast and Connection Lifecycle

- **Server model:** multi-threaded, one reader thread and one writer thread per connection plus one lock, `state_lock` (see `concurrency_design.md`).
- **Message names, validation steps and ERROR reasons:** `protocol_blueprint.md`. **Transition numbers:** `fsm_specification.md` section 4.

How to read the diagrams:

- `Reader thread` runs the blocking receive loop of one connection. `Game FSM and session` is the shared state and the transition handlers, and the label `state_lock` marks code that runs with the lock held. `Writer thread` sends one connection's queued messages with `sendall()`.
- In diagram 1, the writer threads are drawn explicitly. In diagrams 2 to 4, an arrow from `Game FSM and session` to a client means "queued in that connection's output queue inside the critical section, then sent by that connection's writer thread".
- The validation steps are the seven steps of blueprint section 5: steps 1 to 4 are schema checks, step 5 is state, step 6 is turn and step 7 is legality.

## 1. One `MOVE`: validation, mutation and broadcast

Alice (P1) is the active player and sends a `MOVE`. Every possible outcome is shown: four rejections (each answered to the sender only) and one accepted move that is broadcast to both clients.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client P1 (Alice, active)
    participant R1 as Reader thread P1
    participant G as Game FSM and session (state_lock)
    participant W1 as Writer thread P1
    participant W2 as Writer thread P2
    actor C2 as Client P2 (Bob, waiting)

    C1->>R1: MOVE line arrives as TCP bytes
    Note over R1: Blocking recv() returns<br/>read_lines cuts one complete line at LF
    R1->>R1: read_lines and parse_message, steps 1 to 4 (no lock held)
    alt Steps 1 to 4 fail
        R1->>W1: send_to ERROR MALFORMED for P1 only
        W1-->>C1: sendall ERROR (MALFORMED)
    else Schema is valid
        R1->>G: with state_lock: dispatch(P1, MOVE)
        Note over G: Steps 5 to 7, mutation and enqueue form one critical section
        alt Step 5 fails, MOVE not accepted in this state
            G->>W1: enqueue ERROR UNEXPECTED_MESSAGE
            W1-->>C1: ERROR (UNEXPECTED_MESSAGE)
        else Step 6 fails, sender is not active_player (transition 10)
            G->>W1: enqueue ERROR OUT_OF_TURN
            W1-->>C1: ERROR (OUT_OF_TURN)
        else Step 7 fails, illegal move (transition 11)
            G->>W1: enqueue ERROR INVALID_MOVE
            W1-->>C1: ERROR (INVALID_MOVE)
        else Valid MOVE (transition 12)
            Note over G: Apply the action, spend MP, roll server RNG<br/>Update HP, enemies, floor and round<br/>Pass the turn or run the enemy phase (transitions 13 to 19)
            Note over G: The FSM returns one STATE_UPDATE snapshot for both players<br/>dispatch queues it with one shared timestamp
            G->>W1: enqueue STATE_UPDATE
            G->>W2: enqueue the same STATE_UPDATE
            Note over G: The with block ends and the lock is released
            W1-->>C1: sendall STATE_UPDATE
            W2-->>C2: sendall STATE_UPDATE (identical bytes)
        end
    end
    Note over G: A rejected message never changes state<br/>The connection stays open
```

Narrative:

1. The bytes of Alice's `MOVE` reach her socket. Her reader thread, which has been blocked in `recv()`, wakes up and `read_lines` cuts out the complete line.
2. The thread parses the line (steps 1 to 4) without taking the lock, because that work touches no shared state. A failure here produces an `ERROR` for Alice only.
3. Otherwise the thread takes `state_lock` and the rest happens in one critical section: state, turn and legality checks (steps 5 to 7), then the mutation, then the broadcast. A failed check produces exactly one `ERROR` to the sender, and nothing changes. Bob is never told.
4. A valid `MOVE` is applied and the FSM returns one snapshot. `dispatch` queues it for both players with the same timestamp, Alice first and then Bob, before the lock is released. This is what the design means by synchronous: identical content, queued together, delivered in order on each connection.
5. The writer threads send the queued bytes outside the lock and in parallel. A slow reader on one side delays only its own writer.

## 2. Two `MOVE`s at the same moment

Alice is the active player and the turn passes to Bob after her move. Bob sends a `MOVE` at the same moment, before he has seen Alice's update. Both reader threads parse in parallel and then compete for `state_lock`. Which thread gets it first is not fixed, so both orders are shown. The state is consistent in both.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client P1 (Alice, active)
    participant R1 as Reader thread P1
    participant G as Game FSM and session (state_lock)
    participant R2 as Reader thread P2
    actor C2 as Client P2 (Bob, waiting)

    par Both MOVEs arrive at the same moment
        C1->>R1: MOVE
    and
        C2->>R2: MOVE sent early
    end
    Note over R1,R2: Each reader thread parses its own line in parallel<br/>Steps 1 to 4 need no lock
    Note over G: Both threads now want state_lock<br/>Only one can hold it at a time
    alt P2 thread gets state_lock first
        R2->>G: with state_lock: dispatch(P2, MOVE)
        Note over G: Step 6 fails, P2 is not active_player
        G-->>C2: ERROR (OUT_OF_TURN), sender only
        Note over G: Lock released
        R1->>G: with state_lock: dispatch(P1, MOVE)
        Note over G: P1 is active_player, move accepted<br/>Turn passes to P2
        G-->>C1: STATE_UPDATE
        G-->>C2: STATE_UPDATE
    else P1 thread gets state_lock first
        R1->>G: with state_lock: dispatch(P1, MOVE)
        Note over G: P1 is active_player, move accepted<br/>Turn passes to P2
        G-->>C1: STATE_UPDATE
        G-->>C2: STATE_UPDATE
        Note over G: Lock released
        R2->>G: with state_lock: dispatch(P2, MOVE)
        Note over G: Judged against the state left by the first MOVE<br/>P2 is now active_player, so a legal move is accepted
        G-->>C1: STATE_UPDATE
        G-->>C2: STATE_UPDATE
    end
    Note over G: Either way there is exactly one active_player at every moment<br/>No move was applied twice and no state was lost
```

Narrative:

- Safety does not depend on which thread wins. The turn check and the state change for one message are a single critical section, so the second thread always validates against the first one's result.
- Only the outcome for the waiting player differs: either an `ERROR` that costs nothing and can be ignored, or a normal move by a player whose turn has already started.
- In `CLASS_SELECT` the two `PICK_CLASS` messages do not depend on each other, so the order makes no difference there.

## 3. Combat round, enemy phase and shared progress

Combat with `turn_order` of Bob then Alice. After both players have acted, the server runs the enemy phase inside the critical section of Alice's `MOVE`. The shared progress fields (HP, enemy HP, `round`, `floor`) travel in every `STATE_UPDATE`.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client P1 (Alice)
    participant RD as Reader thread of the sender
    participant G as Game FSM and session (state_lock)
    actor C2 as Client P2 (Bob)

    Note over G: phase COMBAT, round 1, turn_order is P2 then P1<br/>active_player is P2
    C2->>RD: MOVE (USE_ABILITY)
    RD->>G: with state_lock: dispatch(P2, MOVE), validation passes
    Note over G: Apply damage with server RNG (transition 14)<br/>active_player becomes P1
    G-->>C1: STATE_UPDATE (active_player P1)
    G-->>C2: STATE_UPDATE (active_player P1)

    C1->>RD: MOVE (USE_ABILITY)
    RD->>G: with state_lock: dispatch(P1, MOVE), validation passes
    Note over G: P1 was the last player to act, enemies remain (transition 15)<br/>active_player becomes null
    G-->>C1: STATE_UPDATE (active_player null, enemies about to act)
    G-->>C2: STATE_UPDATE (active_player null, enemies about to act)
    Note over G: ENEMY_TURN runs inline, still inside the same critical section<br/>Each living enemy acts using server RNG<br/>Players at 0 HP are not targeted

    alt Both players at 0 HP (transition 18)
        G-->>C1: STATE_UPDATE
        G-->>C2: STATE_UPDATE
        G-->>C1: GAME_OVER (DEFEAT, floor_reached)
        G-->>C2: GAME_OVER (DEFEAT, floor_reached)
    else Party survives (transition 19)
        Note over G: round becomes 2<br/>active_player is the first player in turn_order above 0 HP
        G-->>C1: STATE_UPDATE (round 2, updated HP)
        G-->>C2: STATE_UPDATE (round 2, updated HP)
    end

    Note over G: Later, a move clears the encounter
    alt Encounter cleared, floors remain (transition 16)
        Note over G: Players at 0 HP are set to 1 HP<br/>floor increases by 1, phase becomes PATH<br/>The path picker alternates
        G-->>C1: STATE_UPDATE (floor + 1, paths)
        G-->>C2: STATE_UPDATE (floor + 1, paths)
    else Boss on final_floor defeated (transition 17)
        G-->>C1: STATE_UPDATE
        G-->>C2: STATE_UPDATE
        G-->>C1: GAME_OVER (VICTORY, floor_reached equals final_floor)
        G-->>C2: GAME_OVER (VICTORY, floor_reached equals final_floor)
        Note over G: Queue close requests, clear the session, mark both connections departed (transitions 21 and 22)
    end
```

Narrative:

- The two `STATE_UPDATE`s around the enemy phase (one with `active_player` null, one with the new round) are queued back to back in the critical section of the `MOVE` that ended the round. No timer or extra thread is needed, and the other player's thread cannot slip a move in between.
- The shared score is carried by the same snapshot every time: `floor`, `round`, both players' HP and MP, and the enemies' HP. A client never has to combine partial updates, and both clients see the same values.
- When the run ends, the final `STATE_UPDATE` is followed by `GAME_OVER`, whose `floor_reached` is the final shared score. The writers then flush, shut down and close the sockets.

## 4. Connection lifecycle: accept, seat, play, tear down

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice)
    actor C2 as Client 2 (Bob)
    actor C3 as Client 3 (extra)
    participant A as Accept thread (main)
    participant T as Reader and writer threads of the connection
    participant G as Game FSM and session (state_lock)

    Note over A: Startup: bind, listen<br/>accept() blocks, with a 1 s timeout so shutdown is noticed
    C1->>A: TCP connect
    Note over A: accept() returns, create the Conn<br/>SO_KEEPALIVE, TCP_NODELAY, 30 s receive timeout<br/>Start its reader and writer threads
    A->>T: threads started for Client 1
    C1->>T: CONNECT (alias Alice)
    T->>G: with state_lock: seat as P1 (transition 3)
    G-->>C1: LOBBY_WAIT
    Note over A: The accept loop keeps running for the next client

    C2->>A: TCP connect
    A->>T: threads started for Client 2
    C2->>T: CONNECT (alias Bob)
    T->>G: with state_lock: seat as P2, then GAME_START (transitions 5 and 6)
    G-->>C1: GAME_START (role P1)
    G-->>C2: GAME_START (role P2)

    C3->>A: TCP connect
    A->>T: threads started for Client 3
    C3->>T: CONNECT
    T->>G: with state_lock: both seats are taken
    G-->>C3: ERROR (SERVER_FULL, fatal)
    Note over T: A close request is queued behind the ERROR<br/>The writer flushes, shuts down the socket and the reader exits<br/>The two players are not affected

    Note over T,G: CLASS_SELECT and the game loop: each reader thread waits in recv()<br/>Diagrams 1 to 3 show what happens for each received line

    alt A player leaves or the connection fails
        C2-->>T: DISCONNECT, then FIN or RST
        Note over T: The DISCONNECT message is handled by dispatch<br/>A failure instead (EOF, ConnectionResetError, OSError) is reported by on_disconnect with no lock held
        T->>G: with state_lock: depart(P2), runs once (transition 20)
        Note over G: Outcome is ABORTED<br/>Queue GAME_OVER for P1 and close requests for both<br/>Clear the session (transitions 21 and 22)
        G-->>C1: GAME_OVER (ABORTED)
        Note over T: Writers flush, shut down and close their sockets<br/>Readers see EOF and exit, and the connections are already marked departed
    else Run ends normally
        G-->>C1: GAME_OVER (VICTORY or DEFEAT)
        G-->>C2: GAME_OVER (VICTORY or DEFEAT)
        Note over G: Queue close requests, clear the session<br/>Mark both connections departed (transitions 21 and 22)
        Note over T: Writers flush, shut down and close their sockets
    end
    Note over A,G: Back in WAITING_FOR_PLAYERS<br/>The accept thread never stopped
```

Narrative:

- Accepting a connection and seating a player are separate steps. An accepted socket is only a socket until a valid `CONNECT` arrives, so idle or misbehaving connections cannot take a seat, and an unseated connection that stays silent is dropped after 30 seconds.
- The accept thread never touches a client's data and never waits on one. Each connection's blocking calls happen in its own threads, so one silent or slow client cannot hold up the other.
- A departure can produce several signals (a `DISCONNECT` message, then EOF, then a failed send). The `DISCONNECT` message is handled by `dispatch`, which calls `depart` while it holds the lock, and every other signal calls `on_disconnect`. Both end in `depart`, whose `departed` check makes sure the FSM sees exactly one transition 20.
- `on_disconnect` is always called with no lock held, and locked code only queues messages and calls `depart`. That is what keeps the single lock from ever being taken twice by the same thread.
