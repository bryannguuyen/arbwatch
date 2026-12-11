# Running arbwatch 24/7 on a free server in California

Right now `run` lives on your Mac, so it stops when the Mac sleeps, restarts or leaves
Wi-Fi. A small always-on server keeps the scans, the live streams, shadow mode and the
pilot going all day. This is the free option checked in December 2026.

## The pick: Oracle Cloud "Always Free", San Jose region

- **Where:** Oracle has a region in San Jose, CA (`us-sanjose-1`). Pick **US West (San
  Jose)** as your *home region* when you sign up. Always Free machines only run in the
  home region and you can't change it later.
- **What you get free, forever:** an Arm (Ampere A1) machine with up to **2 CPUs and
  12 GB RAM** (Oracle halved this from 4/24 in mid-2026), 200 GB of disk, plus two tiny
  AMD machines. arbwatch needs well under 1 CPU and 1 GB, so one small Arm machine is
  plenty.
- **Catches:**
  - Sign-up asks for a card to prove you're a person. Always Free things are never
    billed. Stay on the free account (don't click "Upgrade to Pay As You Go") so nothing
    can ever cost money.
  - "Out of capacity" errors happen when making Arm machines in busy regions. Retry
    later, or use the free AMD micro machine (1/8 CPU, 1 GB), which is enough for arbwatch.
  - Oracle can reclaim Always Free machines that sit almost idle for a week. arbwatch
    polling every few seconds usually keeps it busy enough. If Oracle emails a warning,
    that's the reason.

Not picked:
- **Google Cloud free e2-micro:** only Oregon, Iowa or South Carolina, not California.
- **AWS:** the free tier is now time-limited credits, not free forever.
- **An old laptop or a Raspberry Pi at home:** also fine, and your home internet is
  already in California. It just isn't free if you have to buy one.

## The one rule: watching is fine from anywhere, betting stays on your home internet

- **Read-only work is fine on a server:** Odds API scans, the Kalshi and ProphetX live
  streams, ProphetX/Novig/Kalshi/Polymarket public prices, shadow mode, paper trading
  and the play-money pilot.
- **Placing real orders (later) stays on your Mac or your home internet.** Novig and
  ProphetX check that *you* are physically in a legal state, and Novig needs its app's
  location check every few days. Orders coming from a data-center address could break
  their terms or get the account flagged. Kalshi is federally regulated and has an API
  built for bots, so it's the first one to check if you ever want server-side orders.
  Read each app's API terms before moving any order placing to a server.
- The pilot's Novig PAPER orders are play money, but they still follow Novig's location
  rules. Keep `[pilot] novig_paper = false` on the server, or run the pilot on your Mac.

## Setup (about 30 minutes)

1. Sign up at oracle.com/cloud/free, home region **US West (San Jose)**.
2. Create an instance: image **Ubuntu 24.04**, shape **VM.Standard.A1.Flex** with 1 CPU /
   6 GB (or the AMD micro). Download the SSH key it offers.
3. From your Mac:
   ```
   ssh -i ~/Downloads/ssh-key.key ubuntu@<the server's public IP>
   ```
4. On the server:
   ```
   sudo apt update && sudo apt install -y python3 python3-venv
   curl -L -o main.tar.gz https://github.com/bryannguuyen/arbwatch/archive/refs/heads/main.tar.gz
   tar xzf main.tar.gz && mv arbwatch-main arbwatch && cd arbwatch
   python3 -m venv .venv
   ```
5. Copy your config and keys up from the Mac (never put them in git):
   ```
   scp -i ~/Downloads/ssh-key.key ~/arbwatch/config.toml ubuntu@<IP>:~/arbwatch/
   scp -i ~/Downloads/ssh-key.key -r ~/arbwatch/data/keys ubuntu@<IP>:~/arbwatch/data/
   ```
6. Check it: `.venv/bin/python -m arbwatch keys` and `.venv/bin/python -m arbwatch streams`.
7. Keep it running after you log out and after reboots (systemd):
   ```
   sudo tee /etc/systemd/system/arbwatch.service >/dev/null <<'EOF'
   [Unit]
   Description=arbwatch run
   After=network-online.target
   [Service]
   User=ubuntu
   WorkingDirectory=/home/ubuntu/arbwatch
   ExecStart=/home/ubuntu/arbwatch/.venv/bin/python -m arbwatch run
   Restart=always
   RestartSec=10
   [Install]
   WantedBy=multi-user.target
   EOF
   sudo systemctl enable --now arbwatch
   journalctl -u arbwatch -f     # watch the log; Ctrl+C to stop watching
   ```
8. **Dashboard:** don't open port 8765 to the internet. Look at it through SSH instead:
   ```
   ssh -i ~/Downloads/ssh-key.key -L 8765:localhost:8765 ubuntu@<IP>
   ```
   then open http://localhost:8765 on your Mac. (Run the dashboard as a second service
   the same way, with `dashboard` instead of `run`.) Tailscale's free plan is the easy
   way to reach it from your phone.

## Updating

```
cd ~ && curl -L -o main.tar.gz https://github.com/bryannguuyen/arbwatch/archive/refs/heads/main.tar.gz \
  && tar xzf main.tar.gz && rsync -a --exclude config.toml --exclude data --exclude .venv arbwatch-main/ ~/arbwatch/ \
  && sudo systemctl restart arbwatch
```

## Only one `run` at a time

Don't run `run` on the server and the Mac at the same moment: both would spend Odds API
credits and both would send the same phone alerts. Stop one (`sudo systemctl stop
arbwatch`, or Ctrl+C on the Mac) before starting the other.
