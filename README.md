# CS457 Project: Two-Player Cooperative Dungeon Game

A text roguelike for two players over TCP. Both players connect to one server, pick a class, and descend a dungeon together, taking turns. They win or lose as a party. Chris Clute, CS 457, Fall 2026.

## Run it

Python 3.10 or newer, standard library only. Start the server, then one client per player, each in its own terminal.

```bash
python3 server.py -p 8080
python3 client.py -i localhost -p 8080
python3 client.py -i localhost -p 8080
```

| Program | Arguments |
| --- | --- |
| `server.py` | `-p <port>` (required, 1024 to 65535). Listens on `0.0.0.0`. Optional: `--floors N`, `--seed N` |
| `client.py` | `-i <hostname or IP>` and `-p <port>` (both required). Optional: `-n <name>` |

Both accept `-h`. The client resolves the hostname with DNS (`socket.gethostbyname`). If the name cannot be resolved it prints a clear error and exits with status 1.

In the game, type `help` for the commands. A number chooses a class, a path, an ability or an event option.

## Files

| File | What it holds |
| --- | --- |
| `server.py` | Accept loop, one reader and one writer thread per connection, the single `state_lock`, output queues |
| `client.py` | Argument parsing, DNS resolution, the receive thread and the input loop |
| `protocol.py` | Newline-delimited JSON framing, serialization and message validation, shared by both sides |
| `fsm.py` | The server state machine: 23 numbered transitions, turn enforcement, snapshots |
| `rules.py` | Game content and formulas (classes, items, enemies, damage, events, loot) |
| `ui.py` | The client's screens and command parsing |
| `cli.py` | Port validation and usage text shared by both programs |
| `tests/` | 142 tests: the test vectors of `ai_prompts.md` and end-to-end checks over localhost |
| `execution_log.txt` | Console capture of one server and two clients playing a full game |

Design documents: `sow.md`, `protocol_blueprint.md`, `fsm_specification.md`, `concurrency_design.md`, `sequence_diagram.md`, `ai_prompts.md`.

## Test

```bash
python3 -m unittest discover -s tests
```
