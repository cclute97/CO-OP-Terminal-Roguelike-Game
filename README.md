# CS457 Project: Two-Player Cooperative Dungeon Game

A turn-based text roguelike for two players over TCP. Both players connect to one server, each picks a class (Warrior or Mage), and together they descend a dungeon. On each floor they choose between branching paths that lead to a combat or an event, and the final floor holds a boss. The players win or lose as a party. A player whose connection drops can rejoin within 60 seconds, and the game continues where it stopped.

Chris Clute, CS 457 Computer Networks, Fall 2026.

- **Final report (Sprint 5):** [`sprint_5_report.md`](sprint_5_report.md)
- **Video walkthrough:** https://www.loom.com/share/c0f406be4b59472b8bd2ba2a7d6de522

## How it works

- **Server authority.** The server holds the whole game and computes every result: damage, healing, loot and enemy actions. Clients send only choices and draw the snapshots the server sends back.
- **Protocol.** One JSON message per line over TCP, with ten message types (`CONNECT`, `LOBBY_WAIT`, `GAME_START`, `PICK_CLASS`, `MOVE`, `STATE_UPDATE`, `ERROR`, `GAME_OVER`, `DISCONNECT`, `STATE_RESUME`). The server validates every message and answers a bad one with an `ERROR` that names the reason. See `sprint_1_protocol.md`.
- **State machine.** The server's game logic is a state machine with 28 numbered transitions, including the pause and rejoin rules. See `sprint_1_fsm.md`.
- **Concurrency.** The server runs one accept thread, plus a reader thread and a writer thread for each connection. A single lock guards the game state, and each connection has its own output queue, so a slow client cannot delay the other player. See `sprint_2_concurrency.md`.

## Requirements

- Python 3.10 or newer (developed and tested with Python 3.12). Standard library only, nothing to install.
- For the CML deployment: the lab in `sprint_4_topology.yaml`, with R1 providing DHCP and DNS (`sprint_0_sow.md` section 5).

## Running it

### On one computer

Start the server, then one client per player, each in its own terminal:

```bash
python3 server.py -p 8080
python3 client.py -i localhost -p 8080 -n Alice
python3 client.py -i localhost -p 8080 -n Bob
```

The first client to connect becomes Player 1 and waits in the lobby. The game starts when the second client connects.

### In the CML lab

The server runs on `CC-Server` (`192.168.20.100`) and the clients on `CC-Client1` and `CC-Client2`.

**Network setup.** The clients get their address, default gateway and DNS server from R1 by DHCP. `CC-Server` is configured by hand. Its address and route must be set again whenever the node restarts:

```bash
sudo ip addr add 192.168.20.100/24 dev eth0
sudo ip route add default via 192.168.20.1
echo "nameserver 192.168.20.1" | sudo tee /etc/resolv.conf
```

**Getting the code onto a node.** R1's NAT and the external connector give the nodes access to the Internet, so each node installs Python and Git and clones this repository:

```bash
sudo apk update
sudo apk add python3 git
git clone https://github.com/cclute97/CO-OP-Terminal-Roguelike-Game.git
cd CO-OP-Terminal-Roguelike-Game
sync
```

`sync` writes the files to disk so they are still there after the lab is stopped. To update a node later, run `git pull` in the same folder.

**Running.** The clients find the server by its DNS name, which R1 resolves:

```bash
python3 server.py -p 8080                                  # on CC-Server
python3 client.py -i server.clute.edu -p 8080 -n Alice     # on CC-Client1
python3 client.py -i server.clute.edu -p 8080 -n Bob       # on CC-Client2
```

## Command-line options

| Program | Option | Meaning |
| --- | --- | --- |
| `server.py` | `-p`, `--port PORT` | TCP port to listen on, 1024 to 65535. Required. The server listens on `0.0.0.0` |
| `server.py` | `--floors N` | Depth of the boss floor, 1 to 20 (default 5) |
| `server.py` | `--seed N` | Make every run identical, for testing |
| `client.py` | `-i`, `--host HOST` | Server DNS hostname or IP address. Required |
| `client.py` | `-p`, `--port PORT` | Server TCP port, 1024 to 65535. Required |
| `client.py` | `-n`, `--name NAME` | Player name: 1 to 16 letters, digits or underscores. Asked for if omitted |

Both programs accept `-h` and print their usage on a bad command line. The client resolves the hostname with DNS. If the name cannot be resolved or the server cannot be reached, it prints the reason and exits with status 1.

## Playing

The screen shows both players' HP and MP, the enemies, and whose turn it is. Type `help` in the game for the full list of commands.

| Command | What it does |
| --- | --- |
| `<number>` | Choose a class, a path, an ability or an event option |
| `<number> <target>` | Use an ability on that enemy (for a healing ability, `1` is Player 1 and `2` is Player 2) |
| `use <number>` | Use a consumable from your bag (costs your turn) |
| `equip <number>`, `unequip <number>` | Wear or take off an item (free actions that do not end your turn) |
| `inv`, `stats` | Show your bag and worn items, or both players' stats and abilities |
| `quit` | Leave the game. This ends the run for both players |
| Ctrl+C | Drop out without ending the run (see below) |

Player 1 picks the path on odd floors and Player 2 on even floors. In combat, the player who did not pick the path acts first, then the other player, then the enemies.

## Disconnects and rejoining

- **Quitting** (`quit`) ends the run at once. The other player sees `GAME OVER - RUN ABORTED`.
- **A lost connection** pauses the run instead: Ctrl+C, a closed terminal, a crash or a network failure. The server keeps the whole game state and holds the player's seat for 60 seconds. The other player's screen says the game is paused, and their moves are refused until the player is back.
- **To rejoin**, run the client again with the same name (`-n`) within 60 seconds. Both players get the saved game, and the player whose turn it was moves next.
- **If nobody rejoins in time**, the run ends as aborted, and the server waits for a new game. If both players lose their connection, each one rejoins the same way.

Known limits: the name is the only proof of identity, so anyone who knows a lost player's name can take their seat during those 60 seconds. If the network fails silently, the server may not notice the loss until TCP keepalive gives up, about a minute later. Until then, a rejoin attempt is refused as `SERVER_FULL` and has to be repeated.

## Tests

```bash
python3 -m unittest discover -s tests
```

163 tests, all passing. They cover the test vectors in `ai_prompts.md` section 5 (framing, serialization, message validation, the state machine, the connection lifecycle and the client's rejoin behavior), 60 random complete games, and end-to-end checks of the real server over localhost sockets: stalled clients, simultaneous moves, lost connections, rejoining and the grace period.

## Repository layout

| File | What it holds |
| --- | --- |
| `server.py` | Accept loop and grace check, one reader and one writer thread per connection, the single `state_lock`, output queues, the server log |
| `client.py` | Argument parsing, DNS resolution, the receive thread, the input loop, Ctrl+C handling |
| `protocol.py` | Newline-delimited JSON framing, serialization and message validation, shared by both sides |
| `fsm.py` | The server state machine: 28 numbered transitions, turn enforcement, pause and rejoin, snapshots |
| `rules.py` | Game content and formulas: classes, items, enemies, damage, events, loot |
| `ui.py` | The client's screens and command parsing |
| `cli.py` | Port validation and usage text shared by both programs |
| `tests/` | The test suite described above |
| `execution_log.txt` | Console capture of one server and two clients playing a full game (Sprint 3) |
| `sprint_0_sow.md` | Statement of Work: game scope, protocol overview, concurrency plan and the CML network design |
| `sprint_1_protocol.md` | Application protocol blueprint: framing, message schemas, validation order, error handling, rejoining |
| `sprint_1_fsm.md` | State machine specification: diagram, transitions, turn rules, edge cases and the game rules |
| `sprint_2_concurrency.md` | Server concurrency design: threads, lock, critical sections, hazards and the verification plan |
| `sequence_diagram.md` | Sequence diagrams for turns, broadcasts, disconnects and rejoining |
| `ai_prompts.md` | How Claude Code was used: the rules it followed, the task prompts, the test vectors and a log of each run |
| `CLAUDE.md` | The rules file Claude Code reads, generated from `ai_prompts.md` section 3 |
| `sprint_4_topology.yaml` | Exported CML lab: one router (R1) with its configuration, two clients, the server and the external connector |
| `sprint_4_dns_lookup.pcap` | Sprint 4 capture of Client 1's DNS lookup of `server.clute.edu` |
| `sprint_4_network_report.pdf` | Sprint 4 network verification report: topology, router outputs, ping and DNS lookup |
| `sprint_5_report.md` | Sprint 5 report: link impairment and reconnection tests (Part A), concurrency model, libraries and retrospective (Part B) |
| `sprint5_degraded_network.pcap` | Sprint 5 capture of a game played under CML link impairment (150 ms latency, 20 ms jitter, 8% loss), with a drop, a rejoin and an expired grace period |
| `sprint_5_annotated_impairment.png`, `sprint_5_annotated_reconnect.png` | Annotated screenshots of that capture, used in the report |
| `link_impairment_settings_capture.png`, `link_impairment_ping_output_capture.png` | The CML link condition settings, and a ping from Client 1 under that condition |
| `server_console_log.txt`, `alice_console_log.txt`, `bob_console_log.txt` | Console output of the server and both clients during the captured run |
