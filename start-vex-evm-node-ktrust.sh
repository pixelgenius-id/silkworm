#!/bin/bash
# evm-node instance kedua — kTrust test, data dir terpisah, engine port terpisah
cd /root/evm-node

./build/bin/evm-node \
  --plugin=blockchain_plugin \
  --ship-endpoint=127.0.0.1:8080 \
  --genesis-json=/root/evm-node/vex-evm-genesis-ktrust.json \
  --ship-core-account=vex.evm \
  --chain-data=/root/evm-node/data-vex-evm-ktrust \
  --engine-port=127.0.0.1:8083 \
  --ship-max-retry=1000000 \
  --ship-delay-second=2 \
  --verbosity=5 \
  --stdout=1 \
  --nocolor=1 \
  2>&1 | tee /root/evm-node/evm-node-ktrust.log
