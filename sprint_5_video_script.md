# Sprint 5 video script

Target length: about 9 minutes 30 seconds (Part 1 about 4:45, Part 2 about 4:45). The limit is 10:00.
Lines in quote blocks are spoken. Everything else is what to show or type. Read it in your own voice (the assignment bans text-to-speech), and change any wording that doesn't sound like you.

## Before you record

- **Lab:** CC-Server has 192.168.20.100 (`ip addr show eth0`), and both clients have their leases. All three nodes are in `~/CO-OP-Terminal-Roguelike-Game`. Stop any server that is still running (Ctrl+C in its console), and type `clear` in all three consoles.
- **Link condition:** turn it off for Part 2. With 8% loss the Ctrl+C reset can get lost, as it did in your capture, and the rejoin then gets `SERVER_FULL` for up to a minute. Part 1 uses the capture you already have.
- **Open on the PC:** the CML canvas; Wireshark with `sprint_4_dns_lookup.pcap`; a second Wireshark with `sprint5_degraded_network.pcap`; `link_impairment_settings_capture.png`, `link_impairment_ping_output_capture.png`, `sprint_5_annotated_impairment.png` and `sprint_5_annotated_reconnect.png`.
- **OBS:** 1920x1080 at 30 fps. Record to MKV and use File > Remux Recordings to get the MP4, or record to MP4 directly.
- **Rehearse Part 2 once.** The server runs with `--seed 1`, so every run with the same accepted moves turns out the same. I ran these exact keystrokes twice and got identical results, and the narration below matches them. A typo or a rejected move doesn't change anything; only accepted moves count.

### Part 2 keystrokes, in order

| # | Where | Type |
| --- | --- | --- |
| 1 | CC-SERVER | `python3 server.py -p 8080 --seed 1` |
| 2 | CC-CLIENT1 | `python3 client.py -i server.clute.edu -p 8080 -n Alice` |
| 3 | CC-CLIENT2 | `python3 client.py -i server.clute.edu -p 8080 -n Bob` |
| 4 | Bob | `1` (Warrior) |
| 5 | Alice | `2` (Mage) |
| 6 | Alice | `inv`, then `equip 1`, then `equip 1` again |
| 7 | Bob | `1` (rejected: not his turn) |
| 8 | Alice | `3` (Collapsed tunnel, a Goblin) |
| 9 | Bob | `1 1` (Strike, Goblin 16/20) |
| 10 | Alice | **Ctrl+C** |
| 11 | CC-SERVER | (just show the log) |
| 12 | Bob | `1 1` (rejected: game paused) |
| 13 | Alice | Up arrow, Enter (same command, same name) |
| 14 | Alice | `1 1` (Firebolt, Goblin 10/20; the Goblin then hits Bob for 2) |
| 15 | Bob | `1 1` (Strike, Goblin 6/20) |
| 16 | Alice | `1 1` (Firebolt, Goblin defeated, floor 2) |
| 17 | Alice | `quit` |

---

## Part 1: Network explanation

### 1. Intro (0:00 to 0:20)

**Show:** the GitHub repository page.

> Hi, I'm Chris Clute, and this is my Sprint 5 walkthrough. My project is a two-player cooperative dungeon game that runs in the terminal over TCP. First I'll explain the network and my packet captures. Then I'll play the game and show a player dropping out and rejoining without losing anything.

### 2. Topology and node roles (0:20 to 1:30)

**Show:** the CML canvas. Point at each node as you name it.

> This is my lab in CML: one router, CC-R1, and three subnets. Client 1 is on 192.168.10.0/24, behind R1's Gi0/1 at 192.168.10.1. Client 2 is on 192.168.11.0/24, behind Gi0/2 at 192.168.11.1. The game server is on 192.168.20.0/24, behind Gi0/3 at 192.168.20.1. All three are directly connected to R1, so there's no routing protocol and no static routes. Gi0/0 goes to the CML external connector, with NAT, so the nodes can download Python and clone my repo. No game traffic uses it.
>
> R1 has three jobs. It's the default gateway for every subnet. It's the DHCP server for the two client subnets, with one pool each. And it's the DNS server, with a static entry that maps server.clute.edu to 192.168.20.100.
>
> CC-Server has that fixed address and runs the game server, which holds the only copy of the game state. CC-Client1 is Player 1, Alice, and CC-Client2 is Player 2, Bob.

### 3. Packet flow (1:30 to 2:00)

**Show:** the canvas. Trace the path with the mouse: Client 1, R1, Server.

> Here's a packet from Client 1, at 192.168.10.2, to the server. The server is on another subnet, so Client 1 sends it to its default gateway, 192.168.10.1, on R1's Gi0/1. R1 sees that 192.168.20.0 is directly connected on Gi0/3 and forwards it out to 192.168.20.100. The reply takes the same path back: to the server's gateway, 192.168.20.1, through R1, and out Gi0/1 to the client. Client 2 works the same way through Gi0/2.

### 4. DNS capture (2:00 to 2:25)

**Show:** Wireshark with `sprint_4_dns_lookup.pcap`. Click frame 4, then frame 5.

> First, the client has to find the server. This is my Sprint 4 capture. In frame 4, Client 1 asks R1, at 192.168.10.1, for server.clute.edu over UDP port 53. In frame 5, R1 answers 192.168.20.100. So my clients connect by name, and no IP address is hard-coded. I didn't capture DHCP, but you can see its result: the client is using 192.168.10.2, the address R1 leased to it.

### 5. My protocol on the wire (2:25 to 3:05)

**Show:** Wireshark with `sprint5_degraded_network.pcap`. Type the filter `tcp.stream eq 0`, right-click a packet, then Follow > TCP Stream. Scroll slowly.

> This is my own protocol, on Alice's connection to port 8080. Every message is one line of compact JSON with three keys: msg_type, timestamp and payload. TCP doesn't keep message boundaries, so a newline ends every message, and the receiver splits the byte stream on newlines. Red is the client and blue is the server. Alice sends CONNECT with her name. The server answers LOBBY_WAIT, then GAME_START when Bob joins. Then come her PICK_CLASS and MOVE messages, each answered with a STATE_UPDATE, a full snapshot of the game. Here's an ERROR, OUT_OF_TURN, from when she tried to move on Bob's turn. At the end there's a STATE_RESUME and a GAME_OVER. That's nine of my ten message types in one connection.

### 6. The degraded link (3:05 to 4:45)

**Show:** `link_impairment_settings_capture.png`, then `link_impairment_ping_output_capture.png`.

> For Sprint 5, I put a link condition on the link between R1's Gi0/3 and the server, which all game traffic crosses: 150 milliseconds of latency, 20 milliseconds of jitter, and 8 percent packet loss. A ping from Client 1 now takes about 300 milliseconds, because CML adds the 150 in each direction, and one of the 20 pings was lost.

**Show:** the degraded capture in Wireshark. Type the filter `tcp.analysis.retransmission`, then `tcp.analysis.duplicate_ack`.

> I played the game over that link and captured it. Wireshark flags 12 retransmissions and 9 duplicate ACKs.

**Show:** `sprint_5_annotated_impairment.png`.

> But most of those are really reordering. Here the server sent three segments to Bob in the same millisecond; they all carry the same TCP timestamp. The jitter delivered them out of order, so Bob's TCP sent a duplicate ACK with a SACK block to report the gap, and the missing segment arrived right after. This one is a real retransmission. The server resent the same 132 bytes after a timeout of 0.876 seconds, and Alice's D-SACK shows she already had them. It was her ACK that got lost.

**Show:** `sprint_5_annotated_reconnect.png`.

> For delay, every handshake reply comes back about 150 milliseconds after the request, which matches the setting. This capture also has a lost packet that matters to my game. Bob pressed Ctrl+C, but the reset his client sent was lost. The server only found out when its TCP keep-alive, which checks a connection after 30 seconds of silence, got a reset back from Bob's machine. It held his seat for the 60-second grace period, and when he didn't come back, it ended the run as aborted. Now let me show that recovery live.

---

## Part 2: Gameplay demonstration

### 7. Start the server (4:45 to 5:05)

**Show:** CC-SERVER. Type `python3 server.py -p 8080 --seed 1`.

> For the live demo I turned the link condition off. On the server node, I start server.py on port 8080. The seed option makes the dungeon the same every time, so this demo is repeatable. The server is listening, and its state machine is waiting for players.

(If you left the link condition on, leave out the first sentence.)

### 8. Two clients connect (5:05 to 5:40)

**Show:** CC-CLIENT1, type the Alice command. Then CC-CLIENT2, type the Bob command. Then flip to CC-SERVER for a moment.

> On Client 1, I start the client with the server's name, server.clute.edu, and the name Alice. It resolves through R1 to 192.168.20.100 and connects, and Alice is Player 1, waiting for a partner. On Client 2, I do the same as Bob. The server log shows both connections seated and the game starting. Every connection gets its own reader and writer thread, and one lock protects the game state, so both players can type at the same time.

### 9. Classes and a free action (5:40 to 6:10)

**Show:** Bob types `1`. Alice types `2`, then `inv`, `equip 1`, `equip 1`.

> Bob picks Warrior and Alice picks Mage. Every choice goes to the server, and the server sends the new state to both players, so both screens update together. The bars are each player's HP and MP. It's Alice's turn to pick a path, but first she equips her staff and robe. Equipping is a free action, so it's still her turn.

### 10. Move validation (6:10 to 6:20)

**Show:** Bob types `1`.

> If Bob tries to move now, the server rejects it with OUT_OF_TURN, and nothing changes. The server checks every message.

### 11. Combat (6:20 to 6:45)

**Show:** Alice types `3`. Bob types `1 1`.

> Alice takes the Collapsed tunnel, and a Goblin with 20 HP blocks the way. The player who didn't pick the path goes first, so Bob strikes for 4 damage. The Goblin is at 16 on both screens, and now it's Alice's turn.

### 12. Drop out mid-fight (6:45 to 7:35)

**Show:** CC-CLIENT1, press Ctrl+C.

> Right in the middle of her turn, I kill Alice's client with Ctrl+C. The client resets the connection and tells her she has 60 seconds to rejoin.

**Show:** CC-SERVER. Point at the last three lines.

> The server caught the reset: P1 left, connection reset, ConnectionResetError. It didn't crash and it didn't delete the game. It moved to the PAUSED state, with the game state kept in memory, waiting up to 60 seconds for Alice. And it told Bob.

**Show:** CC-CLIENT2. Bob types `1 1`.

> Bob sees that Alice lost connection and the game is paused. If he tries to move, the server says the game is paused until Alice rejoins. Nothing moves while she's gone.

### 13. Rejoin (7:35 to 8:05)

**Show:** CC-CLIENT1, Up arrow, Enter. Then CC-CLIENT2, then CC-SERVER.

> Now Alice runs the same command with the same name. The server recognizes her name, puts the new connection in her old seat, and sends both players STATE_RESUME, the full game state. Both screens say game resumed. Still floor 1, round 1, the Goblin still at 16, and still Alice's turn.

### 14. Finish the fight (8:05 to 8:40)

**Show:** Alice `1 1`. Wait for the enemy turn. Bob `1 1`. Alice `1 1`.

> She casts Firebolt for 6. Both players have acted, so the server runs the enemy turn on its own, and the Goblin hits Bob for 2. In round 2, Bob strikes for 4, and Alice finishes it with another Firebolt. Bob gets a Ring of Warding, and the party goes down to floor 2, as if nothing happened.

### 15. Quit and wrap up (8:40 to 9:05)

**Show:** Alice types `quit`. Show Bob's GAME OVER screen, then the server log.

> One last difference. When Alice types quit, her client sends a DISCONNECT message, and that ends the run for both players. Bob gets game over, run aborted, with the final score, floor 2 of 5. A lost connection only pauses the game. Thanks for watching.

---

## If something goes differently

- **The rejoin says `SERVER_FULL`.** The server hasn't noticed the drop yet (most likely the link condition is still on). Wait 30 to 60 seconds and run the command again. Leave this out of the recording, or explain it: it's the half-open case from your capture.
- **The numbers don't match the script.** An accepted move was different (a different path or ability). Keep going and say what's on screen. Or restart: Ctrl+C the server, start it again with `--seed 1`, and redo the keystrokes from step 2.
- **You run long.** Shorten section 2 (topology) and section 5 (protocol) first. Don't cut the Ctrl+C, server log and rejoin parts; the rubric grades those.
