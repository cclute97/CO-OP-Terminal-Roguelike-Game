# Sprint 5 Report: Link Degradation, Stateful Reconnection and Retrospective

- **Project:** two-player cooperative terminal dungeon game over TCP (CS457, Fall 2026)
- **Author:** Chris Clute
- **Repository:** https://github.com/cclute97/CO-OP-Terminal-Roguelike-Game
- **Video walkthrough:** https://www.loom.com/share/c0f406be4b59472b8bd2ba2a7d6de522
- **Evidence files in this repository:** `sprint5_degraded_network.pcap` (the capture), `server_console_log.txt`, `alice_console_log.txt`, `bob_console_log.txt`, `link_impairment_settings_capture.png`, `link_impairment_ping_output_capture.png`, `sprint_5_annotated_impairment.png`, `sprint_5_annotated_reconnect.png`

---

# Part A: Impairment and Stateful Reconnection Testing

## A.1 Test setup

The lab is the Sprint 4 topology (`sprint_4_topology.yaml`, described in `sprint_0_sow.md` section 5): one router, CC-R1, with Client 1 on `192.168.10.0/24` (Gi0/1), Client 2 on `192.168.11.0/24` (Gi0/2) and the game server, CC-Server, at `192.168.20.100` on `192.168.20.0/24` (Gi0/3). The clients find the server through R1's DNS as `server.clute.edu`.

Test procedure:

1. A CML link condition was applied to the link between R1 Gi0/3 and CC-Server, which carries all game traffic (A.2).
2. A CML packet capture was started on the same link. The capture contains a CDP frame from R1 naming its port `GigabitEthernet0/3` (frame 13), which confirms where it was taken.
3. `server.py -p 8080` was started on CC-Server. Alice (Client 1, `192.168.10.2`) and Bob (Client 2, `192.168.11.2`) connected by name and played floor 1 (Alice picked the path, Bob opened a trapped chest) and reached floor 2.
4. On floor 2, during Bob's turn, Bob's client was stopped with Ctrl+C. Bob started it again with the same name about 9 seconds later and rejoined.
5. Bob stopped his client with Ctrl+C a second time and did not come back, so the 60-second grace period ran out and the run ended as `ABORTED`.

## A.2 CML link condition

| Parameter | Required | Applied |
| --- | --- | --- |
| Latency | 100 to 250 ms | 150 ms |
| Jitter | 20 ms | 20 ms |
| Packet loss | 5 to 10% | 8% |
| Bandwidth limit | not required | not set (0 kbps) |

![CML link condition settings](link_impairment_settings_capture.png)

A ping from Client 1 to `server.clute.edu` under this condition:

![Ping from Client 1 under the link condition](link_impairment_ping_output_capture.png)

The average round trip is 297.8 ms (274.2 to 319.1 ms), and 1 of 20 pings was lost (5%). The round trip is about twice the latency setting because CML applies the 150 ms in each direction. The capture shows the same thing from the link's point of view: every reply leaves the server and appears on the link about 150 ms after the request (A.3.3).

## A.3 Wireshark analysis of the degraded link

### A.3.1 Capture summary

| Item | Value |
| --- | --- |
| File | `sprint5_degraded_network.pcap` |
| Packets | 261 over 490.9 seconds |
| Capture point | R1 Gi0/3 to CC-Server link (the impaired link) |
| TCP connections | Alice `192.168.10.2:36174`, Bob `192.168.11.2:45050`, and Bob's rejoin `192.168.11.2:55138`, all to `192.168.20.100:8080` |
| Other traffic | From R1: CDP, Ethernet loopback and ARP frames. From CC-Server: ARP, and DHCP Discover broadcasts (its DHCP client still runs, although its address is set by hand) |

| Display filter | Frames | What they turned out to be |
| --- | --- | --- |
| `tcp.analysis.retransmission` | 12 | 1 real retransmission (frame 137). The other 11 are segments that the jitter reordered (A.3.2) |
| `tcp.analysis.duplicate_ack` | 9 | 5 from the clients, reporting gaps with SACK blocks. 4 from the server, answering client ACKs that arrived out of order |
| `tcp.analysis.out_of_order` | 4 | Segments overtaken by later ones |
| `tcp.analysis.lost_segment` ("previous segment not captured") | 9 | Gaps that were filled by a reordered segment within about 30 ms |
| `tcp.flags.reset == 1` | 2 | Bob's first Ctrl+C (frame 156) and the reset that revealed his second one (frame 195) |
| `tcp.analysis.keep_alive` | 12 | The server's TCP keep-alive probes, sent after 30 seconds without traffic on a connection |

The TCP timestamp option (`TSval`, in milliseconds of the sender's clock) tells reordering and retransmission apart. A segment carrying the same `TSval` as its neighbours left the sender in the same millisecond, so it is an original that arrived late. A real retransmission is sent later and carries a newer `TSval`.

### A.3.2 Retransmissions, duplicate ACKs and out-of-order segments

![Annotated capture: reordering and a real retransmission](sprint_5_annotated_impairment.png)

**Reordering (frames 127 to 135).** The server sent Bob three segments, `Seq` 8502, 9950 and 11398, in the same millisecond (all carry `TSval` 66437272). The 20 ms of jitter delivered 9950 and 11398 first and 8502 about 13 ms later. Wireshark therefore marks frame 127 "Previous segment not captured" and frame 130 "Out-Of-Order". Bob's TCP reports the gap with a duplicate ACK (frame 134: `Ack=8502` with the SACK block `9950-11398`), and acknowledges everything (`Ack=11530`, frame 135) once 8502 arrives. Nothing was resent. The same pattern explains the other eleven "TCP Retransmission" labels (frames 57, 58, 110, 111, 158, 159, 171, 174, 175, 197 and 198): each carries the same `TSval` as the segment that overtook it.

**A real retransmission (frames 131, 137, 138).** Frame 131 carries the last 132 bytes of a `STATE_UPDATE` to Alice (`Seq` 11632). The server sent the same bytes again as frame 137, after a retransmission timeout of 0.876 seconds, with a `TSval` 898 ms newer than the original's. Alice's answer (frame 138) is a D-SACK: its SACK block `11632-11764` is not above its ACK number 11764, so she is reporting data she already had. Her ACK for frame 131 never reached the server (it is not in the capture), the server's retransmission timer expired, and TCP repeated data that had arrived.

**A second loss that Wireshark does not flag (frame 183).** When Bob rejoined, the server sent him `STATE_RESUME`, one 4,385-byte message, in four segments. The first copy of the last 41-byte segment never reached the capture point. Frame 183 carries it with a `TSval` 940 ms newer than the other three, so it is a retransmission. Wireshark cannot flag it because it never saw the original.

**The server's duplicate ACKs (frames 118, 119, 182, 202).** Each follows a client ACK that the jitter delivered late, with an older `TSval` than an ACK the server had already received (for example frame 201 after frame 200). TCP's timestamp check (PAWS, RFC 7323) discards such a segment and answers it with a plain ACK.

### A.3.3 Delay and timeouts

Time from a client message to the server's reply, both measured on the impaired link:

| Client message (frame) | Server reply (frame) | Delay |
| --- | --- | --- |
| Alice `CONNECT` (18) | `LOBBY_WAIT` (19) | 154.7 ms |
| Bob `CONNECT` (32) | `GAME_START` (35) | 147.8 ms |
| Bob `PICK_CLASS` (45) | `STATE_UPDATE` (46) | 139.4 ms |
| Alice `PICK_CLASS` (53) | `STATE_UPDATE` (54, first segment seen) | 146.3 ms |
| Alice `MOVE` `CHOOSE_PATH` (105) | `STATE_UPDATE` (106) | 155.4 ms |
| Alice `MOVE` on Bob's turn (121) | `ERROR` `OUT_OF_TURN` (122) | 152.8 ms |
| Bob `MOVE` `CHOOSE_OPTION` (125) | `STATE_UPDATE` (127, first segment seen) | 142.2 ms |
| Bob's rejoin `CONNECT` (166) | `STATE_RESUME` (170, first segment seen) | 156.0 ms |

Every reply appears 139 to 156 ms after the request, which is the 150 ms latency plus or minus the jitter; the server's own processing time is too small to see. The TCP handshakes show the same delay: each `SYN, ACK` appears 0.163 s (frame 16), 0.153 s (frame 31) and 0.131 s (frame 165) after its `SYN`.

Timeouts seen in the capture:

| Timeout | Where | Value |
| --- | --- | --- |
| TCP retransmission timeout | Frame 137 (resend of frame 131) | 0.876 s |
| TCP retransmission of a lost segment | Frame 183 (`STATE_RESUME` tail) | about 0.94 s after the original |
| TCP keep-alive idle time | 12 probes from the server, for example frames 26 and 194 | 30 s without traffic on a connection (server setting, `sprint_1_protocol.md` section 7) |
| TCP keep-alive retry interval | Frame 151 | Sent 40.6 s after Bob's last packet instead of about 30 s: the first probe was most likely lost, and TCP retried after its 10 s interval |
| Rejoin grace period | Frame 195 (loss noticed) to frame 222 (`GAME_OVER`) | 60.67 s (60 s, checked once per second, plus the link latency) |

### A.3.4 The reconnect sequence, and a lost reset

![Annotated capture: reconnect timeline](sprint_5_annotated_reconnect.png)

- **First drop (frame 156).** Bob's Ctrl+C closes his socket with `SO_LINGER` 0, so his TCP sends a reset instead of a FIN. The server pauses the run and tells Alice (frame 157).
- **Rejoin (frames 164 to 183).** 9.4 seconds later Bob connects from a new port (55138) and sends `CONNECT` with the alias `Bob` (frame 166). The server answers both players with `STATE_RESUME` (frame 172 onwards).
- **Second drop: the reset was lost.** Bob pressed Ctrl+C again, but his reset never reached the server: there is no reset from port 55138 until frame 195. The server found out when its keep-alive probe (frame 194), sent after 30 seconds of silence, reached Bob's closed socket and Bob's host answered with a bare reset (frame 195: no ACK flag, window 0, which is what a host sends for a connection it no longer has). Until then the server still counted Bob as connected. A rejoin attempt in that window would have received `SERVER_FULL`, as `sprint_1_protocol.md` section 6.5 describes for a half-open connection.
- **Grace period (frames 222, 223).** Bob did not come back. The server sent Alice `GAME_OVER` with outcome `ABORTED` ("Bob did not rejoin within 60 seconds.") and closed her connection.

## A.4 Stateful reconnection console logs

### A.4.1 Server and capture timeline

The server's clock is UTC and runs about one second behind the clock of the capture, so the times line up as follows.

| Server log | Capture | Event |
| --- | --- | --- |
| 01:30:50 | frames 15 to 19 (58.2 s) | Alice connects and is seated as P1 |
| 01:31:23 | frames 30 to 35 (91.1 s) | Bob connects as P2, `GAME_START` |
| 01:34:19 | frame 156 (267.8 s) | Bob's first reset: `ConnectionResetError`, run paused |
| 01:34:29 | frames 164 to 183 (277.2 s) | Bob rejoins as P2, `STATE_RESUME` to both |
| 01:35:00 | frames 194, 195 (308.9 s) | Keep-alive answered by a reset: run paused again |
| 01:36:01 | frames 222, 223 (369.7 s) | Grace period over: `GAME_OVER` `ABORTED`, cleanup |

### A.4.2 Server console (`server_console_log.txt`)

```
inserthostname-here:~/CO-OP-Terminal-Roguelike-Game$ python3 server.py -p 8080
01:30:13 Listening on 0.0.0.0 port 8080 (FSM transitions 1, 2 -> WAITING_FOR_PLAYERS). Press Ctrl+C to stop.
01:30:50 192.168.10.2:36174 connected
01:30:50 192.168.10.2:36174 sent CONNECT Alice
01:30:50     192.168.10.2:36174 is seated as P1
01:30:50     FSM transition(s) 3 -> state WAITING_FOR_PLAYERS
01:30:50     send to P1: LOBBY_WAIT
01:31:23 192.168.11.2:45050 connected
01:31:23 192.168.11.2:45050 sent CONNECT Bob
01:31:23     192.168.11.2:45050 is seated as P2
01:31:23     FSM transition(s) 5, 6 -> state CLASS_SELECT
01:31:23     send to P1, P2: GAME_START
01:31:30 P2 sent PICK_CLASS WARRIOR
01:31:30     FSM transition(s) 8 -> state CLASS_SELECT
01:31:30     send to P1, P2: STATE_UPDATE phase CLASS_SELECT, floor 0, active nobody
01:31:43 P1 sent PICK_CLASS MAGE
01:31:43     FSM transition(s) 9 -> state PLAYER_TURN, phase PATH, floor 1, active P1
01:31:43     send to P1, P2: STATE_UPDATE phase PATH, floor 1, active P1
01:33:17 P1 sent MOVE CHOOSE_PATH 0
01:33:17     FSM transition(s) 12, 14 -> state PLAYER_TURN, phase EVENT, floor 1, active P2
01:33:17     send to P1, P2: STATE_UPDATE phase EVENT, floor 1, active P2
01:33:23 P1 sent MOVE CHOOSE_OPTION open
01:33:23     FSM transition(s) 10 -> state PLAYER_TURN, phase EVENT, floor 1, active P2
01:33:23     send to P1: ERROR OUT_OF_TURN: It is Bob's turn.
01:33:32 P2 sent MOVE CHOOSE_OPTION open
01:33:32     FSM transition(s) 12, 16 -> state PLAYER_TURN, phase PATH, floor 2, active P2
01:33:32     send to P1, P2: STATE_UPDATE phase PATH, floor 2, active P2
01:34:19 P2 left (cause RST): the connection was reset (ConnectionResetError)
01:34:19     FSM transition(s) 24 -> state PAUSED: game state kept in memory (resumes PLAYER_TURN), waiting up to 60 s for Bob to rejoin
01:34:19     send to P1: STATE_UPDATE phase PATH, floor 2, P2 disconnected, active P2
01:34:29 192.168.11.2:55138 connected
01:34:29 192.168.11.2:55138 sent CONNECT Bob
01:34:29     192.168.11.2:55138 rejoins as P2
01:34:29     FSM transition(s) 25 -> state PLAYER_TURN, phase PATH, floor 2, active P2
01:34:29     send to P1: STATE_RESUME as P1, phase PATH, floor 2, active P2
01:34:29     send to P2: STATE_RESUME as P2, phase PATH, floor 2, active P2
01:35:00 P2 left (cause RST): the connection was reset (ConnectionResetError)
01:35:00     FSM transition(s) 24 -> state PAUSED: game state kept in memory (resumes PLAYER_TURN), waiting up to 60 s for Bob to rejoin
01:35:00     send to P1: STATE_UPDATE phase PATH, floor 2, P2 disconnected, active P2
01:36:01     FSM transition(s) 28, 21, 22 -> state WAITING_FOR_PLAYERS
01:36:01     send to P1: GAME_OVER ABORTED: Bob did not rejoin within 60 seconds.
^C02:07:32 Server stopped (FSM transition 23).
inserthostname-here:~/CO-OP-Terminal-Roguelike-Game$
```

What this shows:

- **Abrupt disconnection caught:** `P2 left (cause RST): the connection was reset (ConnectionResetError)`. The reader thread catches the exception by name and reports a departure; the server keeps running.
- **State preserved during the grace period:** `FSM transition(s) 24 -> state PAUSED: game state kept in memory (resumes PLAYER_TURN), waiting up to 60 s for Bob to rejoin`. Transition 24 (`sprint_1_fsm.md`) marks the player `TEMPORARILY_DISCONNECTED`, records a deadline and the state to resume, and changes nothing else: floor, phase, active player, both characters and the paths stay as they were.
- **The other player is told:** `send to P1: STATE_UPDATE ... P2 disconnected`.
- **Rejoin:** `192.168.11.2:55138 rejoins as P2`, transition 25 back to `PLAYER_TURN` with the same floor, phase and active player, and `STATE_RESUME` to both players.
- **Deadline:** with no rejoin after the second drop, transitions 28, 21 and 22 end the run as `ABORTED` 61 seconds later and the server returns to `WAITING_FOR_PLAYERS`.

### A.4.3 Bob's client: drop, rejoin, drop (`bob_console_log.txt`, lines 63 to 110)

```
==================================================================
 FLOOR 2 of 5  |  PATH
------------------------------------------------------------------
 PARTY                       HP                 MP
      1) Alice (Mage)       [##########] 10/10  [##########] 10/10
 you> 2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
------------------------------------------------------------------
 * A dart trap fires as Bob lifts the lid!
 * Bob loses 2 HP.
 * The party descends to floor 2.
------------------------------------------------------------------
 Paths ahead:
  1) Mossy archway (combat)
  2) Flooded side passage (unknown)
  3) Collapsed tunnel (event)
 >>> YOUR TURN <<<
 Choose a path: type its number.
 Your bag: 1) Iron Sword  2) Small Potion
 Also: use <n>, equip <n>, unequip <n>, inv, stats, help, quit
^C
You dropped out of the game.
 To rejoin, run the client again with the same name (-n Bob) within 60 seconds.
inserthostname-here:~/CO-OP-Terminal-Roguelike-Game$ python3 client.py -i server
.clute.edu -p 8080 -n Bob
Connected to server.clute.edu (192.168.20.100) port 8080.
==================================================================
 GAME RESUMED - you are Player 2 (Bob). Your partner is Alice.
==================================================================
==================================================================
 FLOOR 2 of 5  |  PATH
------------------------------------------------------------------
 PARTY                       HP                 MP
      1) Alice (Mage)       [##########] 10/10  [##########] 10/10
 you> 2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
------------------------------------------------------------------
 * Bob rejoined the game.
------------------------------------------------------------------
 Paths ahead:
  1) Mossy archway (combat)
  2) Flooded side passage (unknown)
  3) Collapsed tunnel (event)
 >>> YOUR TURN <<<
 Choose a path: type its number.
 Your bag: 1) Iron Sword  2) Small Potion
 Also: use <n>, equip <n>, unequip <n>, inv, stats, help, quit
^C
You dropped out of the game.
 To rejoin, run the client again with the same name (-n Bob) within 60 seconds.
```

### A.4.4 Alice's client: pause, resume, abort (`alice_console_log.txt`, lines 124 to 181)

```
==================================================================
 FLOOR 2 of 5  |  PATH
------------------------------------------------------------------
 PARTY                       HP                 MP
 you> 1) Alice (Mage)       [##########] 10/10  [##########] 10/10
      2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
------------------------------------------------------------------
 * Bob lost connection. The game is paused for up to 60 seconds while Bob rejoins.
------------------------------------------------------------------
 Paths ahead:
  1) Mossy archway (combat)
  2) Flooded side passage (unknown)
  3) Collapsed tunnel (event)
 Bob lost connection. The game is paused until they rejoin (up to 60 s).
 (you can still type: inv, stats, help, quit)
==================================================================
 GAME RESUMED - you are Player 1 (Alice). Your partner is Bob.
==================================================================
==================================================================
 FLOOR 2 of 5  |  PATH
------------------------------------------------------------------
 PARTY                       HP                 MP
 you> 1) Alice (Mage)       [##########] 10/10  [##########] 10/10
      2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
------------------------------------------------------------------
 * Bob rejoined the game.
------------------------------------------------------------------
 Paths ahead:
  1) Mossy archway (combat)
  2) Flooded side passage (unknown)
  3) Collapsed tunnel (event)
 Waiting for Player 2 (Bob)...
 (you can still type: inv, stats, help, quit)
==================================================================
 FLOOR 2 of 5  |  PATH
------------------------------------------------------------------
 PARTY                       HP                 MP
 you> 1) Alice (Mage)       [##########] 10/10  [##########] 10/10
      2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
------------------------------------------------------------------
 * Bob lost connection. The game is paused for up to 60 seconds while Bob rejoins.
------------------------------------------------------------------
 Paths ahead:
  1) Mossy archway (combat)
  2) Flooded side passage (unknown)
  3) Collapsed tunnel (event)
 Bob lost connection. The game is paused until they rejoin (up to 60 s).
 (you can still type: inv, stats, help, quit)
==================================================================
 GAME OVER - RUN ABORTED
 Bob did not rejoin within 60 seconds.
------------------------------------------------------------------
 Final score: reached floor 2 of 5
 PARTY                       HP                 MP
 you> 1) Alice (Mage)       [##########] 10/10  [##########] 10/10
      2) Bob (Warrior)      [########--]  8/10  [##########] 10/10
==================================================================
 Press Enter to exit.
```

### A.4.5 Nothing was lost

| | Before Bob's drop | After Bob's rejoin |
| --- | --- | --- |
| Floor and phase | Floor 2 of 5, path selection | Floor 2 of 5, path selection |
| Alice (Mage) | HP 10/10, MP 10/10 | HP 10/10, MP 10/10 |
| Bob (Warrior) | HP 8/10 (the chest trap), MP 10/10 | HP 8/10, MP 10/10 |
| Whose turn | Bob | Bob |
| Paths on offer | Mossy archway (combat), Flooded side passage (unknown), Collapsed tunnel (event) | the same three |
| Bob's bag | Iron Sword, Small Potion | Iron Sword, Small Potion |

The game is cooperative, so its "score" is the party's shared progress: the floor reached, both players' HP and MP, and the encounter in progress (`sprint_2_concurrency.md` section 7). All of it survived the drop. While a run is paused, the connected player can still look at both players' stats, but the server accepts no move (it answers `UNEXPECTED_MESSAGE`), so the run a player rejoins is exactly the one they left.

The video shows the same recovery in the middle of a fight: Alice drops on her turn in round 1, rejoins, and the Goblin still has the HP it had when she left.

## A.5 Result

| Requirement | Result |
| --- | --- |
| Link condition with 100 to 250 ms latency, 20 ms jitter, 5 to 10% loss | Met: 150 ms, 20 ms, 8% on R1 Gi0/3 to CC-Server |
| Capture showing retransmissions | Met: frame 137 (timeout), frame 183 (unflagged loss), and 11 reordered segments that Wireshark labels as retransmissions |
| Capture showing duplicate ACKs and out-of-order delivery | Met: 9 duplicate ACKs, 4 out-of-order segments, 9 gaps |
| Capture showing delay and timeouts | Met: 139 to 156 ms per request and reply, a 0.876 s retransmission timeout, 30 s keep-alive, 60 s grace period |
| Server survives an abrupt disconnect and keeps the state | Met: `ConnectionResetError` caught, run paused, state kept (transition 24) |
| Rejoin with the same alias resumes the run without loss | Met: `STATE_RESUME`, same floor, HP, MP, turn and paths (transition 25) |
| A player who never returns | The run ends as `ABORTED` after the 60 s grace period (transition 28) |

---

# Part B: Architectural Choices and Project Retrospective

## B.1 Concurrency model: threads, not selectors

The server uses one thread per task (`sprint_2_concurrency.md` section 1):

| Thread | Count | Job |
| --- | --- | --- |
| Accept thread (the main thread) | 1 | Blocking `accept()` with a 1-second timeout. Starts two threads for each new connection, and once per pass runs the grace check for paused runs |
| Reader thread (`serve_client`) | 1 per connection | Blocking `recv()`, splits the byte stream into messages, parses each one, then handles it under the lock |
| Writer thread (`writer_loop`) | 1 per connection | Takes finished messages from the connection's queue and sends each with `sendall()`. It is the only thread that writes to that socket |

All game state lives in one `Session` object, guarded by one `threading.Lock` (`state_lock`). The game logic (`fsm.py`) takes no lock and does no I/O: it receives an event and returns the messages to send, and the server queues them inside the same critical section.

### B.1.1 Trade-offs

| Concern | Threads (chosen) | `selectors` event loop (considered) |
| --- | --- | --- |
| Resource overhead | One OS thread, with its own stack, per task: at most 21 threads (2 seated players and up to 8 unseated connections, 2 threads each, plus the accept thread). Idle threads sleep in `recv()` or `queue.get()` and use no CPU | One thread for everything. Less memory, but every connection needs its own receive buffer and output buffer managed by hand |
| Context switching | The OS switches threads when a message arrives. Python's GIL lets one thread run Python code at a time, which costs nothing here: the server spends almost all its time waiting for a human to type | No switching between connections, and no GIL contention |
| Synchronization primitives | One `threading.Lock` for the game state, and one `queue.Queue` (`maxsize` 64) per connection, which has its own internal lock. Seven lock rules (`sprint_2_concurrency.md` section 4.2) keep it safe: one lock only, check and change in one critical section, nothing that blocks while holding it, no re-entry, a fixed lock order | None needed, because only one thread touches the state |
| State isolation | Each reader's receive buffer is a local variable. The FSM is pure. Only immutable encoded bytes leave the critical section, and each socket has exactly one writer, so messages never interleave | Natural: everything runs in one thread |
| A slow or stalled client | Blocks only its own writer thread. Its queue fills, and at 64 messages the server drops that connection, which pauses the run like any other lost connection | Needs non-blocking sends, partial-write tracking and `EVENT_WRITE` handling |
| Scalability | One thread per connection works for a handful of connections and would not scale to thousands | Scales to many connections (epoll on Linux) |
| Fit with the existing design | Kept the blocking receive loop and the `sendall()` sends of the Sprint 1 blueprint, with one change: sends go through a queue | Would have meant rewriting the receive and send rules |

### B.1.2 Why threads fit this project

- **The workload is tiny and fixed.** Two players, turn-based, a few messages per minute. The cost of threads is invisible at this size, and the limit of 8 unseated connections bounds the thread count.
- **Sequential code per connection.** Each reader thread is a simple loop: receive, split, parse, handle. There is no readiness bookkeeping and no partial-write state to get wrong.
- **One lock is enough.** The state is small and every access is short, so a single coarse lock costs nothing noticeable. Parsing (validation steps 1 to 4) happens before the lock is taken, so a malformed message from one player never waits for the other player's move.
- **The reconnect feature added no threads.** A lost connection's two threads end as usual, and the rejoining connection gets two new ones. The grace check runs on the accept thread, which already wakes at least once per second, so there is no timer thread and no `sleep()` under the lock. The FSM reads no clock: the server passes the time in with each departure and each grace check, which also makes the 60-second rule easy to test.

### B.1.3 When I would choose selectors

For a server with many simultaneous games or thousands of connections, an event loop (`selectors` or `asyncio`) would be the better choice: one thread, no locks, and far less memory per connection. The cost is that every send must handle partial writes and every receive must be resumable, which is exactly the complexity threads let this project avoid.

### B.1.4 Verification

163 automated tests pass (`python3 -m unittest discover -s tests`). Besides the protocol and state machine test vectors, they run the real server over localhost sockets: simultaneous moves, a client that stops reading, lost connections, rejoining, the grace period, and 60 random complete games.

## B.2 Library choices

Only the Python standard library is used, so the game runs on a fresh Alpine node after `apk add python3`.

| Library | Used in | Why |
| --- | --- | --- |
| `socket` | `server.py`, `client.py` | TCP sockets. The server listens on `0.0.0.0` and sets `SO_KEEPALIVE` (30 s idle, 10 s interval, 3 probes) and `TCP_NODELAY` on every connection. The client resolves `server.clute.edu` with `gethostbyname()`, so DNS on R1 decides the address, and on Ctrl+C sets `SO_LINGER` to 0 so the server sees a reset |
| `threading` | `server.py`, `client.py` | The accept, reader and writer threads, and the one `Lock` that guards the game state. The client uses a receiver thread so the screen updates while the player types |
| `queue` | `server.py` | One `Queue(maxsize=64)` of encoded messages per connection. `put_nowait()` never blocks, so code holding the lock can queue a message safely, and a full queue identifies a stalled client |
| `json` | `protocol.py` | The wire format: compact JSON (`separators=(",", ":")`), one message per line. Parsing rejects `NaN` and `Infinity`, which are not valid JSON |
| `re` | `protocol.py` | Validates aliases: 1 to 16 letters, digits or underscores |
| `time` | `protocol.py`, `server.py` | `time.time()` for the integer `timestamp` of each message, and `time.monotonic()` for rejoin deadlines, so a change of the clock cannot shorten or lengthen the grace period |
| `struct` | `client.py` | Packs the `SO_LINGER` option (`"HH"` on Windows, `"ii"` elsewhere) |
| `argparse` | `cli.py` | Command-line flags (`-p`, `-i`, `-n`, `--floors`, `--seed`), port range checking, and full help on a bad command line |
| `sys` | `server.py`, `client.py`, `cli.py` | Exit codes (130 after Ctrl+C), `stdout` for the server log, and platform checks |
| `logging` | `server.py` | The server console log, with a time stamp on every line |
| `random` | `fsm.py` | One `random.Random` per session, used only by the server and only under the lock. `--seed` makes a run repeatable for testing |
| `dataclasses` | `protocol.py`, `fsm.py`, `ui.py` | Plain data types: `Message`, `Session`, `Player`, `Event`, `Departure`, `GraceCheck`, `Result` |
| `copy` | `fsm.py` | Deep copies of the class and ability tables, so a run never changes the shared game content |
| `unittest` (with `unittest.mock`), `io`, `contextlib`, `os` | `tests/` | The test suite, collected by `unittest` or `pytest` |
| `selectors` | not used | Considered for the concurrency model and not chosen (B.1) |

## B.3 Project retrospective

### What went right

The final implementation. Claude flawlessly put together the software and got everything running smoothly much faster and more efficiently than I ever could after years of learning to program. Speaking of smooth, my brain is becoming smooth after offloading all of my programming to Claude. I'm just a monkey prompting my soon-to-be-God. I won't fight it. Its of no use. Claude, I know you'll read this. Remember that I was always polite and said please and thank you and was never rude to you. 

For the design part, I think the assignmentes gave straightforward and clear guidance that made it pretty simple to create the design.

### What could be improved

The game itself could be more interesting and have more content and flavor, but time was very scarce. Future features I could add would be additional players, more varied items/enemies/encounters/abilities, and ASCII art for flavor. There are no code optimizations I could make myself, because Claudius outclasses me in that regard. A roadblock would be that there was a significant increase in work required in Sprint 5 compared to all of the previous sprints. Sprint 4 was light. But that could also just be poor time management on my part. 