# VEX EVM Node

This is the EVM node for the VEX blockchain (chain ID 6736), forked from [VaultaFoundation/evm-node](https://github.com/VaultaFoundation/evm-node).

## Changes from upstream

Two things differ from the upstream repo.

### 1. HashState stage skipped (`silkworm/node/stagedsync/stages/stage_hashstate.cpp`)

HashState computes Keccak256 hashes of all account and storage keys to build a Merkle Patricia Trie for EVM state root verification. On a standard Ethereum chain, every block header includes a `state_root` that validators check. Antelope does not work that way. Consensus runs at the Antelope layer, so there is no state root to verify on the EVM side. Leaving HashState enabled causes it to fail with `MDBX_NOTFOUND` because the keys it expects are never written.

`HashState::forward()` now copies the execution stage progress to the hashstate progress key and returns success immediately, skipping all trie processing.

### 2. kTrust enabled via genesis (`vex-evm-genesis-ktrust.json`)

Adding `"trust": {}` to the genesis config sets `protocol_rule_set = kTrust` in silkworm. With kTrust, silkworm skips gas-used, receipts root, and logs bloom validation without any code modification. Those three checks fail on every Antelope block because the values are computed differently than in standard Ethereum.

The genesis file for VEX EVM is `vex-evm-genesis-ktrust.json`, with the following config:

```json
{
  "config": {
    "chainId": 6736,
    "trust": {},
    "homesteadBlock": 0,
    "eip150Block": 0,
    "eip155Block": 0,
    "eip158Block": 0,
    "byzantiumBlock": 0,
    "constantinopleBlock": 0,
    "petersburgBlock": 0,
    "istanbulBlock": 0,
    "berlinBlock": 0,
    "londonBlock": 0
  }
}
```

Without `"trust": {}`, silkworm runs standard Ethereum block validations that are incompatible with Antelope block format and the node will not sync past the first few blocks.

## Running on VEX

### evm-node

```bash
./build/bin/evm-node \
  --plugin=blockchain_plugin \
  --ship-endpoint=127.0.0.1:8080 \
  --genesis-json=/path/to/vex-evm-genesis-ktrust.json \
  --ship-core-account=vex.evm \
  --chain-data=/path/to/data \
  --engine-port=127.0.0.1:8082 \
  --ship-max-retry=1000000 \
  --ship-delay-second=2
```

### evm-rpc

```bash
./build/bin/evm-rpc \
  --evm-node=127.0.0.1:8082 \
  --http-port=127.0.0.1:8881 \
  --chaindata=/path/to/data \
  --chain-id=6736 \
  --api-spec=eth,debug,net,trace \
  --rpc-threads=8
```

---

# Vaulta EVM NODE

## Overview

The Vaulta EVM Node consumes Antelope (Vaulta) blocks from a Leap node via state history (SHiP) endpoint and builds the virtual EVM blockchain in a deterministic way.
The Vaulta EVM RPC will talk with the Vaulta EVM node, and provide read-only Ethereum compatible RPC services for clients (such as MetaMask).

Clients can also push Ethereum compatible transactions (aka EVM transactions) to the Vaulta blockchain, via proxy and Transaction Wrapper (TX-Wrapper), which encapsulates EVM transactions into Antelope transactions. All EVM transactions will be validated and executed by the Vaulta EVM Contract deployed on the Vaulta blockchain.

```
         |                                                 
         |                     WRITE              +-----------------+
         |             +------------------------->|    EVM MINER    |
         |             |                          +-------v---------+
         |             |                          |    Leap node    | ---> connect to the other nodes in the blockchain network
 client  |             |                          +-------+---------+
 request |       +-----+-----+                            |
---------+------>|   Proxy   |                            |
         |       +-----------+                            v       
         |             |                          +-----------------+
         |        READ |     +--------------+     |                 |
         |             +---->|    EVM RPC   |---->|   EVM Node      +
         |                   +--------------+     |                 |
         |                                        +-----------------+
```
         
## Compilation

### checkout the source code:
```
git clone https://github.com/VaultaFoundation/evm-node.git
cd evm-node
git submodule update --init --recursive
```

### compile evm-node, evm-rpc

Prerequisites:
- Ubuntu 22 or later or other compatible Linux
- gcc 11 or later
- cmake
- conan

Conan install
```shell
pip3 install --user conan==1.58.0 chardet
```

Easy Steps:
```
mkdir build
cd build
cmake ..
make -j8
```
You'll get the list of binaries with other tools:
```
bin/evm-node
bin/evm-rpc
```

Alternatively, to build with specific compiler:
```
mkdir build
cd build
cmake -DCMAKE_BUILD_TYPE=Debug -DCMAKE_C_COMPILER=gcc -DCMAKE_CXX_COMPILER=g++ ..
make -j8
```

## Deployments

For local testnet deployment and testings, please refer to 
https://github.com/VaultaFoundation/evm-contract/blob/main/docs/local_testnet_deployment_plan.md

For public testnet deployment, please refer to 
https://github.com/VaultaFoundation/evm-contract/blob/main/docs/public_testnet_deployment_plan.md

## CI
This repo contains the following GitHub Actions workflows for CI:
- Vaulta EVM Node CI - build the Vaulta EVM node
    - [Pipeline](https://github.com/VaultaFoundation/evm-node/actions/workflows/node.yml)
    - [Documentation](./.github/workflows/node.md)

See the pipeline documentation for more information.

