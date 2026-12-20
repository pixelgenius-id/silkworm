#!/usr/bin/env python3
"""
Dynamic gas price for vex.evm based on recent EVM load (spam protection).

- Load metric: EVM tx/sec over the last WINDOW_BLOCKS blocks (EVM RPC, ~1 block/s).
- Price moves multiplicatively by STEP per run (max +/-12.5%), clamped to
  [FLOOR, CEIL] x initial price, with a COOLDOWN between changes.
- Signs ONLY with the isolated `gasbot` wallet (vex.evm@gasbot), whose permission is
  linked solely to vex.evm::setgasprices.
- DRY_RUN=1 (env) logs the decision without pushing a transaction.
"""
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request

CLEOS = "cleos"
EVM_ACCOUNT = "vex.evm"
WALLET_NAME = "gasbot_v2"
WALLET_PW_FILE = "/root/gasbot_v2_wallet_pw.txt"
EVM_RPC = "http://127.0.0.1:18881"
LOG_FILE = "/root/evm-node/scripts/auto_gas_price.log"
LOCK_FILE = "/tmp/auto_gas_price.lock"
STATE_FILE = "/tmp/auto_gas_price.state"

FLOOR_PRICE = 350_000_000_000       # 350 Gwei (standard price)
CEIL_PRICE = 3_500_000_000_000      # 3500 Gwei (10x standard)
STEP_UP = 1.125
STEP_DOWN = 1 / 1.125
WINDOW_BLOCKS = 120
HIGH_TPS = float(os.environ.get("HIGH_TPS", 2.0))   # raise price above this
LOW_TPS = float(os.environ.get("LOW_TPS", 0.5))     # lower price below this
COOLDOWN_SEC = 300
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {'[DRY] ' if DRY_RUN else ''}{msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


def run_cleos(args):
    return subprocess.run([CLEOS] + args, capture_output=True, text=True)


def rpc(method, params):
    req = urllib.request.Request(
        EVM_RPC,
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        {"content-type": "application/json"},
    )
    return json.load(urllib.request.urlopen(req, timeout=10))["result"]


def recent_tps():
    head = int(rpc("eth_blockNumber", []), 16)
    txs = 0
    for b in range(head - WINDOW_BLOCKS + 1, head + 1):
        txs += int(rpc("eth_getBlockTransactionCountByNumber", [hex(b)]), 16)
    t0 = int(rpc("eth_getBlockByNumber", [hex(head - WINDOW_BLOCKS), False])["timestamp"], 16)
    t1 = int(rpc("eth_getBlockByNumber", [hex(head), False])["timestamp"], 16)
    return txs / max(t1 - t0, 1), txs


def current_prices():
    r = run_cleos(["get", "table", EVM_ACCOUNT, EVM_ACCOUNT, "config", "-l", "1"])
    if r.returncode != 0:
        raise RuntimeError(f"read config failed: {r.stderr.strip()}")
    gp = json.loads(r.stdout)["rows"][0]["gas_prices"]
    return int(gp["overhead_price"]), int(gp["storage_price"])


def last_change():
    try:
        return float(open(STATE_FILE).read().strip())
    except Exception:
        return 0.0


def clamp(v):
    return max(FLOOR_PRICE, min(CEIL_PRICE, int(v)))


def main():
    lock_fd = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return

    tps, txs = recent_tps()
    overhead, storage = current_prices()

    if tps > HIGH_TPS:
        factor, why = STEP_UP, "high load"
    elif tps < LOW_TPS:
        factor, why = STEP_DOWN, "low load"
    else:
        return  # in the comfortable band: do nothing, stay quiet

    new_overhead, new_storage = clamp(overhead * factor), clamp(storage * factor)
    if (new_overhead, new_storage) == (overhead, storage):
        return  # already at the bound
    if time.time() - last_change() < COOLDOWN_SEC:
        return

    log(
        f"{why}: tps={tps:.2f} ({txs} tx/{WINDOW_BLOCKS} blocks) | "
        f"overhead {overhead}->{new_overhead} storage {storage}->{new_storage}"
    )
    if DRY_RUN:
        return

    unlocked = False
    try:
        run_cleos(["wallet", "open", "--name", WALLET_NAME])
        pw = open(WALLET_PW_FILE).read().strip()
        r = run_cleos(["wallet", "unlock", "--name", WALLET_NAME, "--password", pw])
        if r.returncode != 0 and "Already unlocked" not in (r.stdout + r.stderr):
            raise RuntimeError(f"unlock failed: {r.stderr.strip()}")
        unlocked = True
        r = run_cleos([
            "push", "action", EVM_ACCOUNT, "setgasprices",
            json.dumps({"prices": {"overhead_price": new_overhead, "storage_price": new_storage}}),
            "-p", f"{EVM_ACCOUNT}@gasbot",
        ])
        if r.returncode != 0:
            log(f"ERROR: setgasprices failed: {r.stderr.strip()[:500]}")
            sys.exit(1)
        with open(STATE_FILE, "w") as f:
            f.write(str(time.time()))
        log("OK setgasprices pushed")
    finally:
        if unlocked:
            run_cleos(["wallet", "lock", "--name", WALLET_NAME])
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {e}")
        sys.exit(1)
