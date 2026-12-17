#!/usr/bin/env python3
"""
Automatically tops up vex.resource from vex.evm's accumulated fee income
(vex.evm::balances[vex.evm]) via vex.resource::pullfee.

Security properties:
- Uses ONLY the isolated `ramfund` wallet (`vex.resource@trigger`).
- Never touches the main `default` wallet / BP keys.
- `vex.resource::pullfee` hardcodes `to = vex.resource` in on-chain WASM and
  authorizes via `vex.evm@autofund` (which trusts ONLY `vex.resource@vex.code`).
- Only withdraws when vex.resource's balance drops below MIN_BALANCE_VEX.
"""
import fcntl
import json
import os
import subprocess
import sys
import time

CLEOS = "cleos"
CONTRACT_ACCOUNT = "vex.resource"
CHAIN_ACCOUNT = "vex.evm"
WALLET_NAME = "ramfund_v2"
WALLET_PW_FILE = "/root/ramfund_v2_wallet_pw.txt"
LOG_FILE = "/root/evm-node/scripts/auto_fund_resource.log"
LOCK_FILE = "/tmp/auto_fund_resource.lock"

MIN_BALANCE_VEX = float(os.environ.get("MIN_BALANCE_VEX", 150.0))   # top up only if vex.resource < 150 VEX
TARGET_BALANCE_VEX = float(os.environ.get("TARGET_BALANCE_VEX", 300.0))  # refill up to 300 VEX
MAX_WITHDRAW_FRAC = 0.50    # never take > 50% of vex.evm fee pool in one run
MIN_WITHDRAW_VEX = 1.0      # avoid dust txs


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


def run_cleos(args):
    return subprocess.run([CLEOS] + args, capture_output=True, text=True)


def parse_asset(s):
    s = (s or "").strip()
    return float(s.split()[0]) if s else 0.0


def get_resource_balance():
    r = run_cleos(["get", "currency", "balance", "vex.token", CONTRACT_ACCOUNT, "VEX"])
    if r.returncode != 0:
        raise RuntimeError(f"failed to read {CONTRACT_ACCOUNT} balance: {r.stderr.strip()}")
    return parse_asset(r.stdout)


def get_evm_fee_balance():
    r = run_cleos([
        "get", "table", CHAIN_ACCOUNT, CHAIN_ACCOUNT, "balances",
        "-L", CHAIN_ACCOUNT, "-l", "1",
    ])
    if r.returncode != 0:
        raise RuntimeError(f"failed to read {CHAIN_ACCOUNT} balances table: {r.stderr.strip()}")
    rows = json.loads(r.stdout).get("rows", [])
    if not rows or rows[0]["owner"] != CHAIN_ACCOUNT:
        raise RuntimeError(f"could not find balances entry for {CHAIN_ACCOUNT}")
    return parse_asset(rows[0]["balance"]["balance"])


def ensure_wallet_unlocked():
    run_cleos(["wallet", "open", "--name", WALLET_NAME])
    with open(WALLET_PW_FILE) as f:
        pw = f.read().strip()
    r = run_cleos(["wallet", "unlock", "--name", WALLET_NAME, "--password", pw])
    if r.returncode != 0 and "Already unlocked" not in (r.stdout + r.stderr):
        raise RuntimeError(f"failed to unlock {WALLET_NAME} wallet: {r.stderr.strip()}")


def lock_wallet_quietly():
    run_cleos(["wallet", "lock", "--name", WALLET_NAME])


def main():
    lock_fd = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return

    unlocked = False
    try:
        res_bal = get_resource_balance()
        fee_bal = get_evm_fee_balance()
        log(f"check: {CONTRACT_ACCOUNT}={res_bal:.4f} VEX | {CHAIN_ACCOUNT} fee_pool={fee_bal:.4f} VEX")

        if res_bal >= MIN_BALANCE_VEX:
            log(f"above threshold ({MIN_BALANCE_VEX:.4f} VEX), nothing to do")
            return

        needed = TARGET_BALANCE_VEX - res_bal
        cap = fee_bal * MAX_WITHDRAW_FRAC
        amount = round(min(needed, cap), 4)

        if amount < MIN_WITHDRAW_VEX:
            log(f"computed pull amount ({amount:.4f} VEX) below minimum ({MIN_WITHDRAW_VEX:.4f} VEX), skipping")
            return

        quantity = f"{amount:.4f} VEX"
        ensure_wallet_unlocked()
        unlocked = True

        log(f"pulling {quantity} from {CHAIN_ACCOUNT} into {CONTRACT_ACCOUNT} via {CONTRACT_ACCOUNT}::pullfee")
        r = run_cleos([
            "push", "action", CONTRACT_ACCOUNT, "pullfee",
            json.dumps({"quantity": quantity}),
            "-p", f"{CONTRACT_ACCOUNT}@trigger",
        ])
        if r.returncode != 0:
            log(f"ERROR: pullfee failed: {r.stderr.strip()}")
            sys.exit(1)

        time.sleep(1.0)
        new_res_bal = get_resource_balance()
        new_fee_bal = get_evm_fee_balance()
        log(f"OK -> {CONTRACT_ACCOUNT}={new_res_bal:.4f} VEX | {CHAIN_ACCOUNT} fee_pool={new_fee_bal:.4f} VEX")
    finally:
        if unlocked:
            lock_wallet_quietly()
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {e}")
        sys.exit(1)
