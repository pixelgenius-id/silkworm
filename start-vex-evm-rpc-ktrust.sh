#!/bin/bash
# evm-rpc instance kedua — port 18882, baca dari data-vex-evm-ktrust
cd /root/evm-node

./build/bin/evm-rpc \
  --evm-node=127.0.0.1:8083 \
  --http-port=127.0.0.1:18882 \
  --chaindata=/root/evm-node/data-vex-evm-ktrust \
  --chain-id=6736 \
  --api-spec=eth,debug,net,trace \
  --rpc-threads=8 \
  --verbosity=3 \
  --stdout=1 \
  --nocolor=1 \
  2>&1 | tee /root/evm-node/evm-rpc-ktrust.log
