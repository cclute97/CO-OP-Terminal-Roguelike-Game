# CS 457 Project Statement of Work (SOW) & Protocol Specification Template

**Student Name:** Chris Clute  
**Date:** 2026-09-19  
**Course:** CS 457 - Computer Networks  
**Target Server Domain:** `server.clute.edu`  
**Last updated:** 2026-12-07  
**Specification files:** `sprint_1_protocol.md`, `sprint_1_fsm.md`, `ai_prompts.md`, `sprint_2_concurrency.md`, `sequence_diagram.md`  
**Source files (Sprint 3):** `server.py`, `client.py`, `protocol.py`, `fsm.py`, `rules.py`, `ui.py`, `cli.py`, `tests/`  

---

## 1. Game Selection & Scope (Sprint 0)

> Planning is going to be an iterative process through the sprints so you don't have to have all the details now. Focus on big overview concepts. You will be updating the SOW as we plan.
> You have a lot of freedom to choose a game. There are a couple caveats.  

> - It must run in the console. The lab nodes won't be able to handle extensive graphics.
> - It has to be self-contained. You can use a internet-connector to download you code, but because the architecture must run 5 nodes you won't be able to run 
> - You are encouraged to use python, but I'm not going to make it a strict requirement. The instructor and TA's ability to help with C or Rust, etc will be diminished in other languages.

### 1.1 Game Overview
- **Chosen Game:** Text based 2 player roguelike where you descend deeper into a dungeon, trying to reach the bottom 
- **Player Capacity:** 2 Players (Simulated via 2 CML Client nodes)
- **Game Summary:** Two players start at the surface and try to work their way down to the bottom of a dungeon. Turn based combat and basic rpg mechanics, each run will be different. You'll have branching paths to choose from, alternating who picks the path, and some kind of encounter on each floor, similar to slay the spire. 

### 1.2 Core Game Rules & Win/Draw Conditions
- **Turn Mechanics:** Turns will alternate between players. One player will have their turn to either choose the path or take an action during combat / a non-combat encounter. The other player will wait during this, but will be able to view stats/inventory. Combat is played in rounds: the player who did not choose the path acts first, then the other player, then the enemies act, and a player at 0 HP is skipped. The player who picks the path alternates by floor (Player 1 on odd floors, Player 2 on even floors). Equipping and unequipping items are free actions that do not end a turn. 
- **Victory Condition:** Players win the game if they make it to the final floor and successfully handle whatever dwells there... Players either win together or lose together. The run is lost if both players are at 0 HP in the same combat, and it ends as aborted, with no winner, if a player quits. A player whose connection drops can rejoin with the same alias within 60 seconds, and the run continues where it stopped; if they do not, the run ends as aborted. 
- **Draw/Tie Condition:** There is no draw/tie condition. It is both players winning, or both players losing. 
---

## 2. Application-Layer Messaging Protocol Blueprint (Sprint 1 Deliverable)

### 2.1 Message Transport & Serialization Format
- **Transport Protocol:** TCP, one connection per player.
- **Serialization Format:** JSON, UTF-8, written compactly (no pretty-printing). Every message is an object with the same envelope: `msg_type`, `timestamp` (Unix epoch seconds) and `payload`. A message has no player id: the server knows who sent it from the socket, so a client cannot pretend to be the other player.
- **Framing Mechanism:** Newline-delimited (`\n`) JSON, one message per line, at most 65536 bytes. Receivers keep a byte buffer per connection and split on the LF byte, because a single `recv()` can return part of a message or several messages. Senders always write whole messages with `sendall()` (section 3.1 says which thread does it).
- **Authoritative definition:** `sprint_1_protocol.md` defines the framing, every message schema, the validation order and the ERROR reasons.

### 2.2 Message Schema Definitions

#### Message Types:
1. `CONNECT` (Client -> Server): Request to join the game with an alias. The first valid one becomes Player 1 (`P1`) and the second Player 2 (`P2`).
2. `LOBBY_WAIT` (Server -> first client): The seat is confirmed and the server is waiting for a second player.
3. `GAME_START` (Server -> both clients): Game initiated. Assigns each client its role (`P1` or `P2`) and lists the starting classes.
4. `PICK_CLASS` (Client -> Server): Choose a starting class. Either player may pick first, once each.
5. `MOVE` (Client -> Server): Every gameplay action, named by an `action` field: `CHOOSE_PATH`, `USE_ABILITY`, `USE_ITEM`, `EQUIP`, `UNEQUIP` or `CHOOSE_OPTION`. Accepted only from the active player.
6. `STATE_UPDATE` (Server -> both clients): A full snapshot of the game: phase, floor, active player, combat round and turn order, both players' stats, HP/MP, equipment, inventory and abilities, the paths, enemies or event on offer, and a log. Both clients receive identical content.
7. `ERROR` (Server -> one client): A rejected message, with a reason (`MALFORMED`, `UNEXPECTED_MESSAGE`, `OUT_OF_TURN`, `INVALID_MOVE` or `SERVER_FULL`) and whether the connection is closed afterwards. Only the sender is told.
8. `GAME_OVER` (Server -> every connected client): The outcome (`VICTORY`, `DEFEAT` or `ABORTED`) and the deepest floor reached.
9. `DISCONNECT` (Client -> Server): Orderly departure (the player quits). Ends a run in progress.
10. `STATE_RESUME` (Server -> every connected client): A player whose connection was lost has rejoined with the same alias. Carries each recipient's role, the partner's alias, the classes and a full snapshot, so the run continues exactly where it stopped (added in Sprint 5).

#### Example JSON Protocol Schema:
A `MOVE` (shown pretty-printed here; on the wire it is one compact line):
```json
{
  "msg_type": "MOVE",
  "timestamp": 1727000102,
  "payload": {
    "action": "USE_ABILITY",
    "ability_id": "firebolt",
    "target_id": "e1"
  }
}
```

---

### 2.3 Game State Machine (FSM) Design (Sprint 1 Deliverable)
- **State Transitions:** `INIT` -> `WAITING_FOR_PLAYERS` -> `GAME_START` -> `CLASS_SELECT` -> `PLAYER_TURN` -> `EVALUATE_MOVE` -> back to `PLAYER_TURN`, with an `ENEMY_TURN` after each combat round, until `GAME_OVER` -> `CLEANUP` -> `WAITING_FOR_PLAYERS`. `PLAYER_TURN` has three sub-states chosen by the current phase: `PATH_SELECT`, `COMBAT_ACTION` and `EVENT_ACTION`. A player who quits during a run sends the server to `GAME_OVER` with the outcome `ABORTED`. A lost connection instead sends it to `PAUSED`, which keeps the whole game state and holds the seat for 60 seconds so the player can rejoin (added in Sprint 5). There is no draw state, because the players win or lose together.
- **Authoritative definition:** `sprint_1_fsm.md` has the Mermaid state diagram, the 28 numbered transitions, the turn rules, the error handling and, in section 8, the game rules chosen in Sprint 3 (classes, abilities, items, enemies, damage, healing, regeneration, events, loot and run generation).

---

## 3. Game Behavior & Server Concurrency Architecture (Sprint 2 Deliverable)

### 3.1 Server Concurrency Strategy
- **Architecture Choice:** Multi-Threading (`threading.Thread`). One accept thread, and for each connection a reader thread (a blocking `recv()` loop) and a writer thread (sends that connection's queued messages with `sendall()`).
- **Synchronization Logic:** One `threading.Lock`, `state_lock`, guards all shared game state: the session variables, both players' data, the enemies, the seats and the registry of connections that have not been seated. A message is parsed outside the lock. Validation, the state change and the queuing of every resulting message then happen in one critical section (`with state_lock:`), so a check and the change it allows can never be separated by another thread. Inside the lock there is no blocking I/O (sending only queues the message), so a stalled client can block only its own writer thread, and no thread takes the lock twice. A connection failure is reported from outside the lock to an idempotent `on_disconnect`, and a `DISCONNECT` message is handled inside the critical section by the same departure logic. The 60-second rejoin deadline for a lost connection is checked by the accept thread about once per second, so it needs no extra thread or timer. The critical sections and the hazard analysis are in `sprint_2_concurrency.md`.

### 3.2 State & Score Synchronization Across Clients
- **Turn Enforcement:** The server identifies the sender by its socket (its seat), never by a field in the message. A `MOVE` from anyone but the active player gets `ERROR` `OUT_OF_TURN`, and an illegal `MOVE` from the active player gets `ERROR` `INVALID_MOVE`. A rejected message is answered to the sender only and changes nothing. An accepted move is applied, and the new `STATE_UPDATE` is broadcast with the new `active_player`.
- **Score & Board Synchronization:** The game is cooperative, so there is no leaderboard. The shared score is the party's progress: the floor, both players' HP and MP, the enemies' HP and the combat round. All of it is carried in every `STATE_UPDATE`. The server builds one snapshot per update and queues it for both players in the same critical section with the same timestamp, so both clients receive the same updates in the same order and never have to merge partial information. The final shared score is `floor_reached` in `GAME_OVER`. The sequence diagrams are in `sequence_diagram.md`.

---

## 4. Coding & AI Implementation Plan (Sprint 3)

- **Permitted AI Tools:** Claude Code (Anthropic), working inside the project folder.
- **AI Prompting & Constraint Strategy:** The specification files are the source of truth and live in the repository, so the AI works from the exact text. `ai_prompts.md` holds the `CLAUDE.md` system prompt with the rules the AI must follow (exact names, framing, validation order, server authority, no invented rules, and the threading and locking rules), seven small task prompts, and test vectors that are written before any code. Its run log records how Sprint 3 was actually carried out and where the plan changed. Code is accepted only when the tests pass and the review checklist is clean, and the tests and specification files are never edited to make code pass.
- **Implementation Risk Management:** Detail your plan to leverage past programming experience and manage time to ensure code completion on schedule.

---

## 5. CML Multi-Subnet Topology & Wireshark Deployment Plan (Sprint 4 & 5 Deliverable)

> For now you can use the topology below. We may update this when we get to defining subnets.

### 5.1 Subnet & Router Design
The lab has five nodes and one router, R1 (node `CC-R1` in CML), which connects all three subnets directly. Because every subnet is directly connected to R1, no routing protocol or static route between them is needed. The exported topology is `sprint_4_topology.yaml`.

- **Subnet A (Client 1):** `192.168.10.0/24` on R1 `Gi0/1` (`192.168.10.1`), node `CC-Client1`.
- **Subnet B (Client 2):** `192.168.11.0/24` on R1 `Gi0/2` (`192.168.11.1`), node `CC-Client2`.
- **Subnet C (Game Server):** `192.168.20.0/24` on R1 `Gi0/3` (`192.168.20.1`), node `CC-Server` at the fixed address `192.168.20.100`. That address is set on the node itself, because R1 has no DHCP pool for this subnet, together with the default gateway `192.168.20.1` and the DNS server `192.168.20.1`.
- **Uplink:** R1 `Gi0/0` connects to the CML external connector (`ext-conn-0`) and gets its address and default route by DHCP (`192.168.255.202`, via `192.168.255.1`, in Sprint 4). R1 translates the three lab subnets to that address (NAT overload, matched by access list 1), so the lab nodes can reach networks outside CML, for example to install Python and Git and to clone the project repository. The uplink carries no game traffic.

### 5.2 DHCP Pools & DNS Configuration
- **DHCP pool `CLIENT1_POOL` on R1:** Network `192.168.10.0/24`, with default gateway and DNS server `192.168.10.1`.
- **DHCP pool `CLIENT2_POOL` on R1:** Network `192.168.11.0/24`, with default gateway and DNS server `192.168.11.1`.
- **Excluded addresses:** R1's own address on each client subnet (`192.168.10.1`, `192.168.11.1`) is excluded from its pool, so leases start at `.2`. In Sprint 4, Client 1 leased `192.168.10.2` and Client 2 leased `192.168.11.2`.
- **DNS on R1:** R1 answers DNS queries (`ip dns server`) from a static host entry, `ip host server.clute.edu 192.168.20.100`. Each client asks R1's address on its own subnet. In the Sprint 4 capture, Client 1 asks `192.168.10.1` for the A record of `server.clute.edu` and gets `192.168.20.100`.

### 5.3 Deployment Strategy & Wireshark Trace Capture
- **CML Deployment Strategy:** Each node gets the code by cloning the project's Git repository through the uplink. `server.py` runs on `CC-Server` (`python3 server.py -p 8080`). `client.py` runs on `CC-Client1` and `CC-Client2` (`python3 client.py -i server.clute.edu -p 8080`). The clients find the server by its DNS name through R1, so no IP address is hard-coded.
- **Cisco Infrastructure Configuration:** R1 only: the interface addresses above, the two DHCP pools and their excluded addresses, `ip dns server` with the static host entry, and NAT overload from the three lab subnets (`ip nat inside` on `Gi0/1` to `Gi0/3`) out of `Gi0/0` (`ip nat outside`).
- **Wireshark Trace Capture (Sprint 4):** The DNS query and response for `server.clute.edu` (`sprint_4_dns_lookup.pcap`).
- **Link Impairment & Capture (Sprint 5):** The planned impairment is a CML link condition on the R1 `Gi0/3` <-> `CC-Server` link, which all game traffic crosses: latency of 100 to 250 ms, 20 ms of jitter and 5 to 10% packet loss. A capture on that link is taken while the game is played (`sprint_5_degraded_network.pcap`). It is annotated to show TCP retransmissions, duplicate ACKs and the added delay. Disconnecting and rejoining a client during the game shows that the run survives a lost connection. The values used and the results are in `sprint_5_report.md`.
