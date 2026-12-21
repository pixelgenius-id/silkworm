import pathlib
import sys

root = pathlib.Path(sys.argv[1])

edits = {
    "Cluster.py": [
        ('"eosio"', '"vexcore"'),
        ("eosio@active", "vexcore@active"),
        ("systemAccounts = ['eosio.bpay', 'eosio.msig', 'eosio.names', 'eosio.ram', 'eosio.ramfee', 'eosio.saving', 'eosio.stake', 'eosio.token', 'eosio.vpay', 'eosio.wrap']",
         "systemAccounts = ['vex.bpay', 'vex.msig', 'vex.names', 'vex.ram', 'vex.ramfee', 'vex.saving', 'vex.stake', 'vex.token', 'vex.vpay', 'vex.wrap', 'vex.rex', 'vex.fees', 'vex.powup', 'vex.reserv']"),
        ("eosioTokenAccount.name = 'eosio.token'", "eosioTokenAccount.name = 'vex.token'"),
    ],
    "queries.py": [
        ('getTableAccountBalance("eosio.token", scope)', 'getTableAccountBalance("vex.token", scope)'),
    ],
    "launcher.py": [
        ("node.producers.append('eosio')", "node.producers.append('vexcore')"),
        ("'EOS6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV'", "'VEX6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV'"),
    ],
    "transactions.py": [
        ('"eosio"', '"vexcore"'),
        ("eosio@active", "vexcore@active"),
    ],
}

for name, pairs in edits.items():
    path = root / name
    text = path.read_text()
    for old, new in pairs:
        count = text.count(old)
        if count == 0:
            sys.exit(f"{name}: '{old}' not found")
        text = text.replace(old, new)
        print(f"{name}: {old} -> {new} ({count})")
    path.write_text(text)

leftover = []
for path in sorted(root.glob("*.py")):
    for number, line in enumerate(path.read_text().splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if '"eosio"' in line or "eosio@" in line or "EOS6MRy" in line or "'eosio." in line or '("eosio.token"' in line:
            leftover.append(f"{path.name}:{number}: {stripped}")
if leftover:
    print("\n".join(leftover))
    sys.exit("system account references left in TestHarness")
