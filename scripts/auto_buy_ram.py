#!/usr/bin/env python3
"""
Automatically refills RAM (buyram) and CPU/NET (powerup) for BOTH `vex.resource`
(self-refill first so automation never stalls) and `vex.evm`, ONLY when free
headroom drops below critical thresholds — strictly needs-based (non-wasteful).

Design principles:
- RAM refills use fixed free-byte floors & targets (NOT unbounded cumulative
  percentages that over-buy tens of MB as total RAM grows).
- CPU/NET refills use decayed `current_used`, modest target headroom, and
  per-action VEX cost caps to prevent overspending during temporary spikes.
- Uses exact on-chain formulas from vexcore (Bancor + 0.5% fee for buyrambytes,
  and update_utilization + calc_powerup_fee for powerup).
- Spends ONLY vex.resource's own balance via vex.resource::{buyram,powerup},
  signed with the isolated `ramfund` wallet (`vex.resource@trigger`).
- When both accounts are healthy, performs read-only checks only (no tx, no wallet unlock).
"""
import datetime
import fcntl
import json
import math
import subprocess
import sys
import time

CLEOS = "cleos"
CONTRACT_ACCOUNT = "vex.resource"
EVM_ACCOUNT = "vex.evm"
MINER_ACCOUNT = "evmvexaminer"
SYSTEM_ACCOUNT = "vexcore"
WALLET_NAME = "ramfund_v2"
WALLET_PW_FILE = "/root/ramfund_v2_wallet_pw.txt"
LOG_FILE = "/root/evm-node/scripts/auto_buy_ram.log"
LOCK_FILE = "/tmp/auto_buy_ram.lock"
HEARTBEAT_FILE = "/tmp/auto_buy_ram.heartbeat"
HEARTBEAT_INTERVAL_SEC = 3600

POWERUP_FRAC = 10**15
UNIT_SCALE = 10_000  # 4 decimal places for VEX

# Per-account lean, needs-based resource policies.
# Checked in order: vex.resource FIRST (self-preservation), then vex.evm.
ACCOUNT_POLICIES = [
    {
        "name": CONTRACT_ACCOUNT,
        # vex.resource has no tables; RAM stays flat during runtime.
        # Only keep a tiny safety buffer so it never wastes VEX on idle RAM.
        "ram_min_free_bytes": 2 * 1024,         # trigger if free < 2 KB
        "ram_target_free_bytes": 8 * 1024,      # refill to 8 KB free (~0.10 VEX)
        "ram_min_buy_bytes": 1024,
        "ram_max_buy_bytes": 16 * 1024,         # hard cap 16 KB per run
        "ram_max_cost_units": 5 * UNIT_SCALE,   # hard cap 5 VEX per run
        # vex.resource only pushes small actions (~1-3 ms CPU, ~200-300 B NET).
        "cpu_threshold_pct": 0.80,
        "cpu_min_free_us": 10_000,              # trigger if < 10 ms free
        "cpu_target_pct": 0.50,
        "cpu_target_min_free_us": 25_000,       # target >= 25 ms free
        "cpu_min_add_weight": 5_000,
        "net_threshold_pct": 0.80,
        "net_min_free_bytes": 2 * 1024,         # trigger if < 2 KB free
        "net_target_pct": 0.50,
        "net_target_min_free_bytes": 4 * 1024,  # target >= 4 KB free
        "net_min_add_weight": 2_000,
        "powerup_min_ratio": 0.25,
        "powerup_max_ratio": 2.0,
        "powerup_max_cost_units": 1 * UNIT_SCALE,  # hard cap 1 VEX per run
    },
    {
        "name": EVM_ACCOUNT,
        # vex.evm grows ~0.5-1 MB/day; checked every 1 minute.
        # Fixed free-byte buffer avoids percentage bloat as total RAM scales up.
        "ram_min_free_bytes": 512 * 1024,       # trigger if free < 512 KB
        "ram_target_free_bytes": 2 * 1024 * 1024,  # refill to 2 MB free (~1.5 MB / ~25 VEX)
        "ram_min_buy_bytes": 4 * 1024,
        "ram_max_buy_bytes": 2 * 1024 * 1024,   # hard cap 2 MB per run
        "ram_max_cost_units": 50 * UNIT_SCALE,  # hard cap 50 VEX per run
        # CPU/NET PowerUp only when genuinely tight, modest headroom.
        "cpu_threshold_pct": 0.80,
        "cpu_min_free_us": 50_000,              # trigger if < 50 ms free
        "cpu_target_pct": 0.60,
        "cpu_target_min_free_us": 100_000,      # target >= 100 ms free
        "cpu_min_add_weight": 10_000,
        "net_threshold_pct": 0.80,
        "net_min_free_bytes": 8 * 1024,         # trigger if < 8 KB free
        "net_target_pct": 0.60,
        "net_target_min_free_bytes": 16 * 1024, # target >= 16 KB free
        "net_min_add_weight": 5_000,
        "powerup_min_ratio": 0.20,
        "powerup_max_ratio": 2.0,
        "powerup_max_cost_units": 5 * UNIT_SCALE,  # hard cap 5 VEX per run
    },
    {
        "name": MINER_ACCOUNT,
        # evmvexaminer has no contract tables; keep a tiny RAM safety buffer.
        "ram_min_free_bytes": 2 * 1024,         # trigger if free < 2 KB
        "ram_target_free_bytes": 8 * 1024,      # refill to 8 KB free
        "ram_min_buy_bytes": 1024,
        "ram_max_buy_bytes": 16 * 1024,         # hard cap 16 KB per run
        "ram_max_cost_units": 5 * UNIT_SCALE,   # hard cap 5 VEX per run
        # CPU/NET PowerUp: same flow as vex.evm.
        "cpu_threshold_pct": 0.80,
        "cpu_min_free_us": 50_000,              # trigger if < 50 ms free
        "cpu_target_pct": 0.60,
        "cpu_target_min_free_us": 100_000,      # target >= 100 ms free
        "cpu_min_add_weight": 10_000,
        "net_threshold_pct": 0.80,
        "net_min_free_bytes": 8 * 1024,         # trigger if < 8 KB free
        "net_target_pct": 0.60,
        "net_target_min_free_bytes": 16 * 1024, # target >= 16 KB free
        "net_min_add_weight": 5_000,
        "powerup_min_ratio": 0.20,
        "powerup_max_ratio": 2.0,
        "powerup_max_cost_units": 5 * UNIT_SCALE,  # hard cap 5 VEX per run
    },
]


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


def run_cleos(args):
    return subprocess.run([CLEOS] + args, capture_output=True, text=True)


def get_table_row(code, scope, table):
    r = run_cleos(["get", "table", code, scope, table, "-l", "1"])
    if r.returncode != 0:
        raise RuntimeError(f"get table {code}/{scope}/{table} failed: {r.stderr.strip()}")
    rows = json.loads(r.stdout).get("rows", [])
    return rows[0] if rows else None


def get_account(name):
    r = run_cleos(["get", "account", name, "-j"])
    if r.returncode != 0:
        raise RuntimeError(f"get account {name} failed: {r.stderr.strip()}")
    return json.loads(r.stdout)


def parse_asset_units(s):
    """Parse '123.4567 VEX' -> integer 1234567 (0.0001 VEX units)."""
    s = (s or "").strip()
    if not s:
        return 0
    num = s.split()[0]
    if "." in num:
        whole, frac = num.split(".", 1)
        frac = (frac + "0000")[:4]
        return int(whole) * UNIT_SCALE + int(frac)
    return int(num) * UNIT_SCALE


def format_vex(units):
    return f"{units / UNIT_SCALE:.4f} VEX"


def get_contract_balance_units():
    r = run_cleos(["get", "currency", "balance", "vex.token", CONTRACT_ACCOUNT, "VEX"])
    if r.returncode != 0:
        raise RuntimeError(f"get balance failed: {r.stderr.strip()}")
    return parse_asset_units(r.stdout.strip())


def ensure_wallet_unlocked():
    run_cleos(["wallet", "open", "--name", WALLET_NAME])
    with open(WALLET_PW_FILE) as f:
        pw = f.read().strip()
    r = run_cleos(["wallet", "unlock", "--name", WALLET_NAME, "--password", pw])
    if r.returncode != 0 and "Already unlocked" not in (r.stdout + r.stderr):
        raise RuntimeError(f"failed to unlock {WALLET_NAME} wallet: {r.stderr.strip()}")


def lock_wallet_quietly():
    run_cleos(["wallet", "lock", "--name", WALLET_NAME])


# ---- Exact vexcore::buyrambytes pricing ----

def buyrambytes_cost_units(ram_reserve, eos_reserve, num_bytes):
    """Exact match to vexcore::buyrambytes (exchange_state::get_bancor_input / 0.995)."""
    if num_bytes <= 0:
        return 0
    if num_bytes >= ram_reserve:
        return 10**18
    cost = int((eos_reserve * num_bytes) / (ram_reserve - num_bytes))
    cost_plus_fee = int(cost / 0.995)
    return max(cost_plus_fee, 1)


def max_bytes_for_budget(ram_reserve, eos_reserve, budget_units, upper_bytes):
    lo, hi = 0, min(upper_bytes, ram_reserve - 1)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if buyrambytes_cost_units(ram_reserve, eos_reserve, mid) <= budget_units:
            lo = mid
        else:
            hi = mid - 1
    return lo


# ---- Exact vexcore::powerup pricing ----

def parse_eos_time(ts_str):
    base = ts_str.split(".")[0]
    dt = datetime.datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(
        tzinfo=datetime.timezone.utc
    )
    return int(dt.timestamp())


def simulate_powerup_resource(res, now_sec):
    """Exact match to update_utilization() + update_weight() in vexcore/src/powerup.cpp."""
    weight = int(res["weight"])
    weight_ratio = int(res["weight_ratio"])
    assumed = int(res["assumed_stake_weight"])
    init_wr = int(res["initial_weight_ratio"])
    target_wr = int(res["target_weight_ratio"])
    init_ts = parse_eos_time(res["initial_timestamp"])
    target_ts = parse_eos_time(res["target_timestamp"])
    exponent = float(res["exponent"])
    decay_secs = int(res["decay_secs"])
    min_price = parse_asset_units(res["min_price"])
    max_price = parse_asset_units(res["max_price"])
    utilization = int(res["utilization"])
    adj_util = int(res["adjusted_utilization"])
    util_ts = parse_eos_time(res["utilization_timestamp"])

    if now_sec > util_ts:
        if utilization >= adj_util:
            adj_util = utilization
        else:
            diff = adj_util - utilization
            delta = int(diff * math.exp(-float(now_sec - util_ts) / float(decay_secs)))
            delta = max(0, min(delta, diff))
            adj_util = utilization + delta

    if now_sec >= target_ts or target_ts == init_ts:
        weight_ratio = target_wr
    else:
        weight_ratio = init_wr + ((target_wr - init_wr) * (now_sec - init_ts)) // (target_ts - init_ts)
    weight = (assumed * POWERUP_FRAC) // weight_ratio - assumed

    return {
        "weight": weight,
        "exponent": exponent,
        "min_price": min_price,
        "max_price": max_price,
        "utilization": utilization,
        "adjusted_utilization": adj_util,
    }


def calc_powerup_fee_units(state, util_increase):
    """Exact match to calc_powerup_fee() in vexcore/src/powerup.cpp."""
    if util_increase <= 0:
        return 0
    weight = state["weight"]
    min_price = state["min_price"]
    max_price = state["max_price"]
    exponent = state["exponent"]
    start_u_val = state["utilization"]
    end_u_val = start_u_val + util_increase
    adj_u_val = state["adjusted_utilization"]

    def price_fn(u_val):
        new_exp = exponent - 1.0
        if new_exp <= 0.0:
            return float(max_price)
        return float(min_price) + float(max_price - min_price) * ((float(u_val) / weight) ** new_exp)

    def price_integral_delta(s_val, e_val):
        coeff = float(max_price - min_price) / exponent
        s_u = float(s_val) / weight
        e_u = float(e_val) / weight
        return (
            min_price * e_u - min_price * s_u
            + coeff * (e_u ** exponent) - coeff * (s_u ** exponent)
        )

    fee = 0.0
    if start_u_val < adj_u_val:
        fee += price_fn(adj_u_val) * min(util_increase, adj_u_val - start_u_val) / weight
        start_u_val = adj_u_val

    if start_u_val < end_u_val:
        fee += price_integral_delta(start_u_val, end_u_val)

    return math.ceil(fee)


def compute_powerup_frac_and_fee(res_state, needed_weight, budget_units, min_fee_units):
    """Return (frac, exact_fee_units) fitting within budget_units."""
    avail_market = res_state["weight"] - res_state["utilization"]
    if avail_market <= 0 or needed_weight <= 0:
        return 0, 0
    target_amount = min(needed_weight, avail_market)
    frac = math.ceil(target_amount * POWERUP_FRAC / res_state["weight"])
    frac = max(1, min(frac, POWERUP_FRAC))

    def eval_frac(f):
        amt = (f * res_state["weight"]) // POWERUP_FRAC
        if amt <= 0 or res_state["utilization"] + amt > res_state["weight"]:
            return None
        return calc_powerup_fee_units(res_state, amt)

    fee = eval_frac(frac)
    if fee is not None and fee <= budget_units:
        while fee == 0 and frac < POWERUP_FRAC:
            frac = min(POWERUP_FRAC, max(frac * 2, frac + 10**6))
            fee = eval_frac(frac)
            if fee is None or fee > budget_units:
                return 0, 0
        return (frac, fee) if (fee and fee <= budget_units) else (0, 0)

    # Binary search largest frac whose fee <= budget_units
    lo, hi = 0, frac
    while lo < hi:
        mid = (lo + hi + 1) // 2
        f_mid = eval_frac(mid)
        if f_mid is not None and f_mid <= budget_units:
            lo = mid
        else:
            hi = mid - 1
    if lo == 0:
        return 0, 0
    final_fee = eval_frac(lo)
    if not final_fee or final_fee > budget_units:
        return 0, 0
    return lo, final_fee


def maybe_refill_ram(acct, policy, unlocked_ref):
    target_name = policy["name"]
    quota = int(acct["ram_quota"])
    usage = int(acct["ram_usage"])
    free_bytes = quota - usage
    pct = usage / quota if quota > 0 else 1.0

    # Strictly free-byte driven: never buys RAM when plenty of free headroom exists.
    if free_bytes >= policy["ram_min_free_bytes"]:
        return False, f"ram={usage}/{quota} (free={free_bytes}B)"

    bytes_needed = min(
        policy["ram_target_free_bytes"] - free_bytes,
        policy["ram_max_buy_bytes"],
    )
    if bytes_needed <= 0:
        return False, f"ram={usage}/{quota} (free={free_bytes}B)"

    row = get_table_row(SYSTEM_ACCOUNT, SYSTEM_ACCOUNT, "rammarket")
    ram_reserve = int(row["base"]["balance"].split()[0])
    eos_reserve = parse_asset_units(row["quote"]["balance"])

    exact_cost = buyrambytes_cost_units(ram_reserve, eos_reserve, bytes_needed)
    available_units = get_contract_balance_units()
    # Respect BOTH contract balance (with 1% drift margin) AND per-run cost cap
    spendable_units = min(int(available_units * 0.99), policy["ram_max_cost_units"])

    log(
        f"[RAM:{target_name}] CRITICAL: {usage}/{quota} ({pct:.4%}, free={free_bytes}B < "
        f"{policy['ram_min_free_bytes']}B) | need {bytes_needed}B (~{format_vex(exact_cost)}) | "
        f"{CONTRACT_ACCOUNT} bal={format_vex(available_units)}"
    )

    if exact_cost <= spendable_units:
        bytes_to_buy = bytes_needed
    else:
        bytes_to_buy = max_bytes_for_budget(ram_reserve, eos_reserve, spendable_units, bytes_needed)
        log(f"[RAM:{target_name}] capped top-up within budget ({format_vex(spendable_units)}): {bytes_to_buy}B")

    if bytes_to_buy < policy["ram_min_buy_bytes"]:
        log(
            f"[RAM:{target_name}] SKIP: bytes_to_buy ({bytes_to_buy}) < min ({policy['ram_min_buy_bytes']}) - "
            f"{CONTRACT_ACCOUNT} needs top-up"
        )
        return True, "ram_skip"

    if not unlocked_ref[0]:
        ensure_wallet_unlocked()
        unlocked_ref[0] = True

    est_cost = buyrambytes_cost_units(ram_reserve, eos_reserve, bytes_to_buy)
    log(
        f"[RAM:{target_name}] buying {bytes_to_buy}B (~{format_vex(est_cost)}) "
        f"via {CONTRACT_ACCOUNT}::buyram"
    )
    r = run_cleos([
        "push", "action", CONTRACT_ACCOUNT, "buyram",
        json.dumps({"receiver": target_name, "bytes": bytes_to_buy}),
        "-p", f"{CONTRACT_ACCOUNT}@trigger",
    ])
    if r.returncode != 0:
        log(f"[RAM:{target_name}] ERROR: buyram failed: {r.stderr.strip()}")
        return True, "ram_err"

    time.sleep(1.0)
    acct2 = get_account(target_name)
    q2, u2 = int(acct2["ram_quota"]), int(acct2["ram_usage"])
    log(f"[RAM:{target_name}] OK -> new usage: {u2}/{q2} (free={q2-u2}B)")
    return True, f"ram_ok(free={q2-u2}B)"


def maybe_refill_powerup(acct, policy, unlocked_ref):
    target_name = policy["name"]
    cpu_lim = acct["cpu_limit"]
    net_lim = acct["net_limit"]

    cpu_max = int(cpu_lim["max"])
    cpu_cur = int(cpu_lim.get("current_used", cpu_lim["used"]))
    cpu_avail = max(0, cpu_max - cpu_cur)
    cpu_pct = (cpu_cur / cpu_max) if cpu_max > 0 else 0.0

    net_max = int(net_lim["max"])
    net_cur = int(net_lim.get("current_used", net_lim["used"]))
    net_avail = max(0, net_max - net_cur)
    net_pct = (net_cur / net_max) if net_max > 0 else 0.0

    cpu_crit = cpu_max > 0 and (
        cpu_pct > policy["cpu_threshold_pct"] or cpu_avail < policy["cpu_min_free_us"]
    )
    net_crit = net_max > 0 and (
        net_pct > policy["net_threshold_pct"] or net_avail < policy["net_min_free_bytes"]
    )

    summary = f"cpu={cpu_cur}/{cpu_max} ({cpu_pct:.2%}), net={net_cur}/{net_max} ({net_pct:.2%})"
    if not cpu_crit and not net_crit:
        return False, summary

    pow_row = get_table_row(SYSTEM_ACCOUNT, "0", "powup.state")
    if not pow_row:
        log(f"[POWERUP:{target_name}] ERROR: powup.state table empty")
        return True, "powup_err"

    now_sec = parse_eos_time(acct["head_block_time"])
    powerup_days = int(pow_row["powerup_days"])
    min_fee_units = parse_asset_units(pow_row["min_powerup_fee"])
    cpu_res = simulate_powerup_resource(pow_row["cpu"], now_sec)
    net_res = simulate_powerup_resource(pow_row["net"], now_sec)

    available_units = get_contract_balance_units()
    # Respect BOTH balance (with 5% slippage margin) AND per-run powerup cost cap
    capped_units = min(available_units, policy["powerup_max_cost_units"])
    budget_units = int(capped_units / 1.05)

    cpu_weight = int(acct["cpu_weight"])
    net_weight = int(acct["net_weight"])

    cpu_needed_weight = 0
    if cpu_crit:
        desired_cpu_max = max(
            math.ceil(cpu_cur / policy["cpu_target_pct"]),
            cpu_cur + policy["cpu_target_min_free_us"],
        )
        ratio = (desired_cpu_max - cpu_max) / max(cpu_max, 1)
        ratio = max(policy["powerup_min_ratio"], min(ratio, policy["powerup_max_ratio"]))
        cpu_needed_weight = max(math.ceil(cpu_weight * ratio), policy["cpu_min_add_weight"])

    net_needed_weight = 0
    if net_crit:
        desired_net_max = max(
            math.ceil(net_cur / policy["net_target_pct"]),
            net_cur + policy["net_target_min_free_bytes"],
        )
        ratio = (desired_net_max - net_max) / max(net_max, 1)
        ratio = max(policy["powerup_min_ratio"], min(ratio, policy["powerup_max_ratio"]))
        net_needed_weight = max(math.ceil(net_weight * ratio), policy["net_min_add_weight"])

    log(
        f"[POWERUP:{target_name}] CRITICAL: {summary} | "
        f"add_weight cpu={cpu_needed_weight} net={net_needed_weight} | "
        f"{CONTRACT_ACCOUNT} bal={format_vex(available_units)}"
    )

    if capped_units < min_fee_units:
        log(
            f"[POWERUP:{target_name}] SKIP: budget {format_vex(capped_units)} "
            f"< min_powerup_fee {format_vex(min_fee_units)}"
        )
        return True, "powup_skip"

    cpu_frac, cpu_fee = (0, 0)
    net_frac, net_fee = (0, 0)
    rem_budget = budget_units

    if cpu_needed_weight > 0 and rem_budget > 0:
        cpu_frac, cpu_fee = compute_powerup_frac_and_fee(cpu_res, cpu_needed_weight, rem_budget, min_fee_units)
        rem_budget -= cpu_fee

    if net_needed_weight > 0 and rem_budget > 0:
        net_frac, net_fee = compute_powerup_frac_and_fee(net_res, net_needed_weight, rem_budget, min_fee_units)
        rem_budget -= net_fee

    total_fee = cpu_fee + net_fee
    if (cpu_frac == 0 and net_frac == 0) or total_fee < min_fee_units:
        log(f"[POWERUP:{target_name}] SKIP: computed fee ({format_vex(total_fee)}) below min or over cap")
        return True, "powup_skip"

    max_payment = min(capped_units, max(min_fee_units, math.ceil(total_fee * 1.05)))

    if not unlocked_ref[0]:
        ensure_wallet_unlocked()
        unlocked_ref[0] = True

    payload = {
        "receiver": target_name,
        "days": powerup_days,
        "net_frac": net_frac,
        "cpu_frac": cpu_frac,
        "max_payment": format_vex(max_payment),
    }
    log(
        f"[POWERUP:{target_name}] executing {CONTRACT_ACCOUNT}::powerup "
        f"est_fee={format_vex(total_fee)} payload={json.dumps(payload)}"
    )
    r = run_cleos([
        "push", "action", CONTRACT_ACCOUNT, "powerup",
        json.dumps(payload),
        "-p", f"{CONTRACT_ACCOUNT}@trigger",
    ])
    if r.returncode != 0:
        log(f"[POWERUP:{target_name}] ERROR: powerup failed: {r.stderr.strip()}")
        return True, "powup_err"

    time.sleep(1.0)
    acct2 = get_account(target_name)
    log(
        f"[POWERUP:{target_name}] OK -> new cpu_max={acct2['cpu_limit']['max']}us (weight={acct2['cpu_weight']}), "
        f"net_max={acct2['net_limit']['max']}B (weight={acct2['net_weight']})"
    )
    return True, "powup_ok"


def should_log_heartbeat():
    now = time.time()
    try:
        last = float(open(HEARTBEAT_FILE).read().strip())
    except Exception:
        last = 0.0
    if now - last >= HEARTBEAT_INTERVAL_SEC:
        with open(HEARTBEAT_FILE, "w") as f:
            f.write(str(now))
        return True
    return False


def main():
    lock_fd = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return

    unlocked_ref = [False]
    any_acted = False
    summaries = []
    try:
        for policy in ACCOUNT_POLICIES:
            name = policy["name"]
            acct = get_account(name)
            ram_acted, ram_summary = maybe_refill_ram(acct, policy, unlocked_ref)
            if ram_acted:
                any_acted = True
                acct = get_account(name)
            pow_acted, pow_summary = maybe_refill_powerup(acct, policy, unlocked_ref)
            if pow_acted:
                any_acted = True
            summaries.append(f"{name}[{ram_summary}; {pow_summary}]")

        if not any_acted and should_log_heartbeat():
            bal = get_contract_balance_units()
            log(f"[OK] healthy: {' | '.join(summaries)} | {CONTRACT_ACCOUNT} bal={format_vex(bal)}")
    finally:
        if unlocked_ref[0]:
            lock_wallet_quietly()
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {e}")
        sys.exit(1)
