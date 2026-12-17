#!/bin/bash
set -e

EVM_NODE_ROOT="/root/evm-node"
DATA_DIR="$EVM_NODE_ROOT/data-vex-evm"
GENESIS_JSON="$EVM_NODE_ROOT/vex-evm-genesis.json"

mkdir -p "$DATA_DIR"

echo "Starting Vexanium EVM Node..."
$EVM_NODE_ROOT/build/bin/evm-node \
  --plugin=blockchain_plugin \
  --ship-endpoint=127.0.0.1:8080 \
  --genesis-json=$GENESIS_JSON \
  --ship-core-account=vex.evm \
  --chain-data=$DATA_DIR \
  --engine-port=127.0.0.1:8082 \
  --ship-max-retry=1000000 \
  --ship-delay-second=2 \
  --verbosity=5 \
  --stdout=1 \
  --nocolor=1 \
  --log-file=$EVM_NODE_ROOT/evm-node.log &

EVM_NODE_PID=$!
echo $EVM_NODE_PID > $EVM_NODE_ROOT/evm-node.pid
echo "EVM Node PID: $EVM_NODE_PID"

sleep 3

echo "Starting Vexanium EVM RPC..."
$EVM_NODE_ROOT/build/bin/evm-rpc \
  --evm-node=127.0.0.1:8082 \
  --http-port=0.0.0.0:8881 \
  --chaindata=$DATA_DIR \
  --chain-id=6736 \
  --api-spec=eth,debug,net,trace \
  --verbosity=5 \
  --stdout=1 \
  --nocolor=1 \
  --log-file=$EVM_NODE_ROOT/evm-rpc.log &

EVM_RPC_PID=$!
echo $EVM_RPC_PID > $EVM_NODE_ROOT/evm-rpc.pid
echo "EVM RPC PID: $EVM_RPC_PID"

echo ""
echo "EVM Node  : ws://127.0.0.1:8080 (internal)"
echo "EVM RPC   : http://0.0.0.0:8881 (MetaMask endpoint)"
echo "Chain ID  : 6736"
echo ""
echo "Logs: tail -f $EVM_NODE_ROOT/evm-node.log"
