# Beacon POS print bridge

A small program for the Raspberry Pi 4 at Beacon. It watches the Beacon
order Worker for new **POS** orders and prints them on the local network:

| Station | Printer | Default address | Prints |
|---|---|---|---|
| Front | Star TSP100III | `10.0.1.203:9100` | Customer receipt, with logo |
| Kitchen | Star SP742 | `10.0.1.202:9100` | Kitchen ticket, no prices |
| Bar | Star mC-Print3 | `10.0.1.120:9100` | Bar ticket, drink items only |

It does not change the POS, the Worker, or Square. Square POS and Square
Online stay the live systems; this only prints orders the custom POS sends
to the Worker.

## Safety rules built in

- **First startup prints nothing.** The first successful poll records every
  order already in the Worker as a baseline. Old orders and the #999 test
  order cannot print.
- **Only POS orders print.** An order must have `"source": "pos"`. Online
  orders from `/pay` have no source field and are ignored, so they cannot
  double-print here.
- **Order #999 never prints**, even if it somehow appears later.
- **Stale orders do not print.** A POS order first seen more than
  `max_order_age_minutes` (default 120) after it was placed is ignored.
- **No duplicate station prints.** Printed/pending state is saved in
  `/var/lib/beacon-print-bridge/state.json` after every station. If the
  kitchen printer is offline, only the kitchen ticket retries; the receipt
  and bar ticket do not print again.
- Retries back off from 15 seconds to at most 5 minutes, and stop when the
  order is too old to be useful.

One limit to know: raw TCP printing has no “paper came out” reply from the
printer. “Printed” in the log means the Pi successfully sent the bytes to
the printer. A printer that is out of paper or jammed can still lose a
ticket without the Pi knowing.

## What Vince does

### 1. Put the Pi together

1. Put the Pi in the case and connect the fan if the kit has one.
2. Put the memory card in the Pi.
3. Plug an **Ethernet cable** from the Pi into the Beacon router/switch.
   Ethernet is strongly preferred over Wi-Fi for this job.
4. Plug in the power supply last.
5. On first boot, finish the Raspberry Pi setup screens: country/language,
   password, Wi-Fi if asked, and updates if offered. Keep the username
   `pi` if it asks.

### 2. Turn on SSH (so files can be copied over)

On the Pi desktop:

1. Open **Preferences → Raspberry Pi Configuration**.
2. Open the **Interfaces** tab.
3. Turn **SSH** on.
4. Click **OK**.
5. Open **Terminal** and type `hostname -I`, then press Enter. The first
   number shown is the Pi's address, for example `10.0.1.87`.

### 3. Copy this folder to the Pi

From a Mac, Windows PowerShell, or Linux computer on the same network,
in the folder that contains `beacon-print-bridge`:

```bash
scp -r beacon-print-bridge pi@10.0.1.87:~/
```

Replace `10.0.1.87` with the address from step 2. Type the Pi password
when asked.

No computer handy? Copy the `beacon-print-bridge` folder to a USB stick,
plug it into the Pi, and copy the folder into the Pi's home folder.

### 4. Install

In Terminal on the Pi (or over SSH: `ssh pi@10.0.1.87`):

```bash
cd ~/beacon-print-bridge
sudo ./install.sh
```

The installer:

- copies the program to `/opt/beacon-print-bridge/`
- installs the config to `/etc/beacon-print-bridge/config.json`
  (an existing config is kept, never overwritten)
- creates the state folder `/var/lib/beacon-print-bridge/`
- installs and starts the `beacon-print-bridge` systemd service, set to
  start on every boot and restart itself if it crashes

The first start records existing orders as a baseline and prints nothing.
That is expected.

### 5. Test each printer

Check the printers answer (this sends no print data):

```bash
python3 /opt/beacon-print-bridge/bridge.py --check-printers
```

Then send one safe test page to each printer:

```bash
python3 /opt/beacon-print-bridge/bridge.py --test-print front
python3 /opt/beacon-print-bridge/bridge.py --test-print kitchen
python3 /opt/beacon-print-bridge/bridge.py --test-print bar
```

Or all three at once: `--test-print all`.

Each page should say **BEACON PRINT BRIDGE / TEST PAGE** and the station
name. If a page comes out as garbage characters, that printer is probably
not set to Star Line Mode emulation — see “Printer notes” below. Do not
put the bridge into service until all three test pages read cleanly.

### 6. Check status and logs

```bash
systemctl status beacon-print-bridge --no-pager
journalctl -u beacon-print-bridge -f
```

Press `Ctrl+C` to stop watching the log. The service keeps running.

Useful log lines:

- `First startup: recorded N existing order(s) as baseline; printed nothing.`
- `Order pos-... (#101) sent to kitchen printer.`
- `... print failed ... retry in 15s.` — printer offline, wrong address,
  or unreachable. The ticket stays pending and retries by itself.

Restart it by hand if ever needed:

```bash
sudo systemctl restart beacon-print-bridge
```

## Changing a printer address

The bar printer is on DHCP, so its address can change. If it does, either
give it a fixed address in the router (best) or update the config:

```bash
sudo nano /etc/beacon-print-bridge/config.json
sudo systemctl restart beacon-print-bridge
```

Change only the `"host"` value for that station. In nano: arrow keys to
move, `Ctrl+O` then Enter to save, `Ctrl+X` to exit.

Config settings:

- `poll_seconds` — how often to ask the Worker for new orders (default 5)
- `max_order_age_minutes` — orders older than this never print (default 120)
- `retry_base_seconds` / `retry_max_seconds` — printer retry backoff
- `printers.front/kitchen/bar.host` and `.port` — printer addresses
- `worker_base_url` — the Beacon order Worker
- `state_path` — where print state is saved

## Printer notes (read before first live use)

The ticket bytes are Star Line Mode, ported from the Worker's existing
receipt/kitchen/bar builders, including the logo raster on the receipt.
That command set is shared across these Star models **when the printer is
set to Star Line Mode emulation**. Risks to verify with the test pages:

- **Front TSP100III:** no CloudPRNT, which is why this bridge exists. Raw
  port-9100 printing should work, but if its emulation is set to ESC/POS
  instead of Star Line Mode, alignment/bold/cut commands may print as
  garbage or be ignored. The test page is the check.
- **Kitchen SP742 (impact):** text, bold, double-size order number, and
  the cut/feed command are the parts to watch. If this unit has a tear bar
  instead of an autocutter, the “cut” command should just feed paper; if
  tickets do not advance far enough to tear off, say so and the feed can
  be lengthened. The kitchen ticket has no logo raster.
- **Bar mC-Print3:** the most standard of the three for this. Its DHCP
  address is the main risk — reserve/fix it in the router if possible.
- All three printers must stay on the same `10.0.1.x` network as the Pi.

## Dry run and tests (no printers touched)

Automated tests use fixtures and mock sockets only:

```bash
cd ~/beacon-print-bridge
python3 -m unittest -v test_bridge.py
```

To see ticket text without printing, use a throwaway state file. The
first run baselines the sample orders (prints nothing); edit
`sample-orders.json` to a fresh order ID and current `createdAt`, then run
again to see the three tickets as text:

```bash
python3 bridge.py --config config.example.json \
  --state /tmp/bridge-demo-state.json \
  --once --dry-run --fixture sample-orders.json
```

## Files

- `bridge.py` — the bridge (polling, state, retries, ticket builders,
  Star Line Mode encoding, CLI)
- `logo_bitmap.py` — Beacon logo bitmap copied from the Worker
- `config.example.json` — default config installed by `install.sh`
- `install.sh` — Raspberry Pi OS installer
- `beacon-print-bridge.service` — systemd unit (autostart + restart)
- `test_bridge.py` — automated tests (fixtures + mock sockets)
- `sample-orders.json` — sample POS + online orders for dry runs

## Known limits

- A POS order that reaches the Worker very late (for example, the iPad was
  offline and retries hours later) may be ignored as stale, or missed by
  the incremental poll window. This is deliberate: it prevents old tickets
  printing during a later service.
- Deleting the state file makes the next start a fresh baseline: existing
  orders are recorded and nothing prints. There is no “reprint order”
  button; use the test pages to prove a printer works.
- The bridge polls the Worker every few seconds. Each poll asks only for
  orders since shortly before the previous poll, so it stays light on the
  Worker's storage limits.
