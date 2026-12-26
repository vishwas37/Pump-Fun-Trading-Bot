# Pump-Fun-Trading-Bot

**Paper trading on Solana** · Python 3.10+ · Offline demo · Read-only market data

What happens when a five-minute exit comes due and the market has no usable quote? This simulator keeps the position open, retries on the next snapshot and reports any unresolved holdings separately. Use it to study how fees, liquidity and timing affect a strategy for newly launched Pump.fun tokens.

> [!NOTE]
> All trades are simulated. The program has no wallet integration, signing code or order submission path. Never supply a private key.

## Run the offline demo

The demo uses only the Python standard library. It replays three synthetic scenarios in seconds.

```bash
git clone https://github.com/vishwas37/Pump-Fun-Trading-Bot.git
cd Pump-Fun-Trading-Bot
python3 pump_paper.py
```

These two lines from the demo show the timeout for token C. The first usable quote arrives two simulated seconds late.

```text
 302.0s  HOLD        C  no usable exit quote
 304.0s  PAPER SELL  C  timeout  -0.003908415 SOL (-7.53%)
```

The prices are invented. The example illustrates the exit logic and says nothing about expected returns.

## Watch launches for ten minutes

Install the optional dependency in a virtual environment. The same environment runs the tests.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 pump_paper.py --watch 600
```

The argument is a duration in seconds, from 1 to 86400. Press Ctrl+C to end the session early. To save a log, run `python3 pump_paper.py --watch 600 | tee session.log`.

1. PumpPortal supplies launch events over one WebSocket connection. The program samples at most one new candidate per cycle and can miss launches during bursts.
2. Solana's public RPC returns account snapshots for that candidate and open positions. The simulator checks the program owner, account format, quote asset and reserves. It trusts the feed's mapping between the mint and the curve.
3. The simulator estimates token quantities and sale proceeds using integer constant-product calculations. It skips stale snapshots and unsupported curves.
4. The closing summary separates realized results from unresolved positions. Session state lives in memory and resets on restart.

Watch mode uses public endpoints without credentials. The tests mock both services. Live availability is unverified. If the sample count stays at zero, check feed access and message format. RPC rate limits, missing accounts and migrations can leave positions unresolved.

## Strategy defaults

Edit the constants near the top of [pump_paper.py](pump_paper.py) to compare scenarios. The script stores SOL amounts in lamports, with one billion lamports per SOL.

| Setting | Default |
| --- | ---: |
| Order size before fees | 0.05 SOL |
| Minimum real SOL reserves at entry | 2 SOL |
| Open positions / total entries per session | 3 / 6 |
| Minimum interval between entries | 0.5 seconds |
| Pause between polling cycles | 2 seconds |
| Take profit / stop loss, after modelled fees | +100% / −40% |
| Sudden drop in gross exit value between usable quotes | 80% |
| Timeout before requesting an exit | 300 seconds |

The simulator enters each mint at most once per session. A sudden drop is a price signal. It cannot establish fraud, guarantee liquidity or cap a loss.

## Reading the results

The model charges **1.75% plus 0.001005 SOL per side** by default. On a 0.05 SOL buy that gives a simulated entry cost of 0.051880 SOL. The simulator deducts exit fees before comparing sale proceeds with that cost.

These rates are editable assumptions. Each snapshot is independent, so a simulated buy leaves the next observed pool unchanged. The model omits execution delays, extra slippage, rent, failed transaction costs and variable same-block fees. It handles active SOL bonding curves only and does not follow migrations to PumpSwap.

**Check unresolved holdings alongside realized P&L.** A positive result on closed trades can coexist with unpriced losses on open positions.

## Run the offline tests

```bash
python3 -m unittest -v test_paper
```

The [test suite](test_paper.py) covers duplicate entries, position limits, missing and stale quotes, curve decoding, timeouts, rapid drops and a mocked watch session. No live services or funds are required.

## Technical references

- [PumpPortal launch events](https://pumpportal.fun/data-api/real-time/) and [fee schedule](https://pumpportal.fun/fees/)
- [Pump program account layout](https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json) and [Pump.fun fees](https://pump.fun/docs/fees)
- [Solana getMultipleAccounts](https://solana.com/docs/rpc/http/getmultipleaccounts)
