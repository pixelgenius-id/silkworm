#!/usr/bin/env python3
"""
Manually top up vex.resource's balance from vex.evm's own collected fee income, so
the automated auto_buy_ram.py has funds to spend on vex.evm's RAM. Deliberately
NOT automated/scheduled - requires the main wallet (BP keys) unlocked, run this
by hand when vex.resource is running low.

Note: vex.evm::statistics.gas_fee_income/ingress_bridge_fee_income are cumulative
lifetime counters and do NOT decrease on withdraw - the real currently-withdrawable
balance is the vex.evm entry in the vex.evm::balances table.

Usage: python3 fund_ramfund.py [amount_in_vex]
  With no argument, withdraws half of the currently available balance.
"""
import json
import subprocess
import sys

CLEOS = "cleos"
CHAIN_ACCOUNT = "vex.evm"
FUND_ACCOUNT = "vex.resource"


def run_cleos(args):
    return subprocess.run([CLEOS] + args, capture_output=True, text=True)


def get_available_balance():
    r = run_cleos(["get", "table", CHAIN_ACCOUNT, CHAIN_ACCOUNT, "balances",
                    "-L", CHAIN_ACCOUNT, "-l", "1"])
    if r.returncode != 0:
        raise RuntimeError(f"failed to read balances table: {r.stderr}")
    rows = json.loads(r.stdout)["rows"]
    if not rows or rows[0]["owner"] != CHAIN_ACCOUNT:
        raise RuntimeError(f"could not find balances entry for {CHAIN_ACCOUNT}")
    return float(rows[0]["balance"]["balance"].split()[0])


def main():
    available = get_available_balance()
    print(f"{CHAIN_ACCOUNT} available balance: {available:.4f} VEX")

    if len(sys.argv) > 1:
        amount = float(sys.argv[1])
    else:
        amount = round(available / 2, 4)

    if amount <= 0 or amount > available:
        print(f"ERROR: requested amount {amount:.4f} VEX invalid (available: {available:.4f} VEX)")
        sys.exit(1)

    quantity = f"{amount:.4f} VEX"
    print(f"withdrawing {quantity} from {CHAIN_ACCOUNT} to {FUND_ACCOUNT}...")

    r = run_cleos(["push", "action", CHAIN_ACCOUNT, "withdraw",
                   json.dumps({"owner": CHAIN_ACCOUNT, "quantity": quantity, "to": FUND_ACCOUNT}),
                   "-p", f"{CHAIN_ACCOUNT}@active"])
    print(r.stdout)
    print(r.stderr)
    if r.returncode != 0:
        print("FAILED")
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
