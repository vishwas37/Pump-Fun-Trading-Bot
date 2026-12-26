"""Paper trading only. Python 3.10+.

python3 pump_paper.py                 # synthetic, offline, no dependencies
python3 pump_paper.py --watch 600     # optional, requires aiohttp, uses public endpoints

No wallet, private key, signing, transaction builder, or paid trade subscriptions.
Watch samples at most one launch per cycle plus all open positions. It trusts
PumpPortal's mint-to-curve mapping, checks the program and reads SOL curves
only. Unknown accounts, migrations and missing quotes do not produce fills.
External endpoints can rate-limit, require authentication or change schema.
Sessions are independent. Redirect stdout to a file to keep the paper log.

Model: integer constant-product estimates from each independent snapshot.
The hypothetical trade never changes subsequent snapshots. Costs below are
assumptions. Excludes rent, variable same-block fees, latency, execution
slippage, failed transaction fees and changes in fee schedules. No prediction.
References:
https://pumpportal.fun/data-api/real-time/
https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json
https://pump.fun/docs/fees
https://pumpportal.fun/fees/
"""
import argparse
import asyncio
import base64
import json
import re
import struct
import time
from dataclasses import dataclass

SOL = 1_000_000_000  # lamports
ORDER = 50_000_000
MIN_REAL_SOL = 2 * SOL
MAX_OPEN = 3
MAX_BUYS = 6                 # session cap, including closed trades
COOLDOWN = 0.5
TIMEOUT = 300
INTERVAL = 2
FEE_BPS = 125 + 50           # example bonding curve + Local API, per leg
FIXED_FEE = 1_000_000 + 5000 # priority + assumed base fee per leg
TAKE_PROFIT = 100
STOP_LOSS = -40
FAST_DROP = 80
PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
DISCRIMINATOR = bytes([23, 183, 248, 55, 96, 216, 172, 96])
ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
STREAM = "wss://pumpportal.fun/api/data"
RPC = "https://api.mainnet-beta.solana.com"


def fee(amount):
    return (amount * FEE_BPS + 9999) // 10000


@dataclass(frozen=True)
class Curve:
    tokens: int          # virtual reserves, raw units
    sol: int
    real_tokens: int
    real_sol: int

    def buy(self):
        return self.tokens * ORDER // (self.sol + ORDER)

    def sell(self, units):
        return self.sol * units // (self.tokens + units)


def decode(account):
    """Use only the verified SOL-paired BondingCurve prefix in Pump's IDL."""
    if not isinstance(account, dict) or account.get("owner") != PROGRAM:
        return None
    try:
        encoded, fmt = account["data"]
        if fmt != "base64" or not isinstance(encoded, str):
            return None
        raw = base64.b64decode(encoded, validate=True)
    except (KeyError, ValueError, TypeError):
        return None
    if len(raw) < 115 or raw[:8] != DISCRIMINATOR:
        return None
    # complete flag at 48. Skip Mayhem mode and non-default quote mints.
    if raw[48] or raw[81] or raw[83:115] != bytes(32):
        return None
    c = Curve(*struct.unpack_from("<QQQQ", raw, 8))
    if not (0 < c.real_tokens <= c.tokens and 0 <= c.real_sol <= c.sol and c.sol):
        return None
    return c


@dataclass
class Holding:
    start: float
    units: int
    cost: int
    previous: int
    pending: str = ""
    unavailable: bool = False


class Book:
    def __init__(self):
        self.open = {}
        self.seen = set()
        self.last_buy = float("-inf")
        self.realized = 0

    def can_buy(self, mint, now):
        return (mint not in self.seen and len(self.open) < MAX_OPEN
                and len(self.seen) < MAX_BUYS and now - self.last_buy >= COOLDOWN)

    def enter(self, mint, now, curve):
        if not self.can_buy(mint, now) or curve is None or curve.real_sol < MIN_REAL_SOL:
            return False
        units = curve.buy()
        if not 0 < units < curve.real_tokens:
            return False
        cost = ORDER + fee(ORDER) + FIXED_FEE
        self.open[mint] = Holding(now, units, cost, curve.sell(units))
        self.seen.add(mint)
        self.last_buy = now
        print(f"{now:6.1f}s  PAPER BUY   {mint}  cost {cost/SOL:.9f} SOL  raw tokens {units}", flush=True)
        return True

    def update(self, mint, now, curve):
        p = self.open[mint]
        if not p.pending and now - p.start >= TIMEOUT:
            p.pending = "timeout"
        gross = curve.sell(p.units) if curve else 0
        if not gross or gross > curve.real_sol:
            if not p.unavailable:
                print(f"{now:6.1f}s  HOLD        {mint}  no usable exit quote", flush=True)
            p.unavailable = True
            return
        p.unavailable = False
        pnl = gross - fee(gross) - FIXED_FEE - p.cost
        if not p.pending:
            if gross * 100 <= p.previous * (100 - FAST_DROP):
                p.pending = "fast drop"
            elif pnl * 100 <= STOP_LOSS * p.cost:
                p.pending = "stop loss"
            elif pnl * 100 >= TAKE_PROFIT * p.cost:
                p.pending = "take profit"
        p.previous = gross
        if p.pending:
            self.realized += pnl
            del self.open[mint]
            print(f"{now:6.1f}s  PAPER SELL  {mint}  {p.pending}  "
                  f"{pnl/SOL:+.9f} SOL ({100*pnl/p.cost:+.2f}%)", flush=True)

    def summary(self):
        print(f"Closed {len(self.seen)-len(self.open)} | simulated realized P&L "
              f"{self.realized/SOL:+.9f} SOL | still open {len(self.open)}")
        for mint, p in self.open.items():
            print(f"UNRESOLVED {mint}  cost {p.cost/SOL:.9f} SOL  {p.pending or 'open'}")
        if self.open:
            print("Realized P&L excludes unresolved positions. Monitoring has ended.")


def launch(event):
    if not isinstance(event, dict) or event.get("txType") != "create":
        return None
    mint, curve = event.get("mint"), event.get("bondingCurveKey")
    if all(isinstance(x, str) and ADDRESS.fullmatch(x) for x in (mint, curve)):
        return mint, curve
    return None


async def listen(session, queue):
    import aiohttp
    delay = 3
    while True:
        try:
            async with session.ws_connect(STREAM, heartbeat=20) as ws:
                await ws.send_json({"method": "subscribeNewToken"})
                async for message in ws:
                    if message.type != aiohttp.WSMsgType.TEXT:
                        continue
                    try:
                        event = json.loads(message.data)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("error"):
                        print("Subscription error. Check PumpPortal access requirements.")
                        break
                    item = launch(event)
                    if item:
                        delay = 3
                        if queue.full():
                            queue.get_nowait()
                        queue.put_nowait((time.monotonic(), *item))
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
            print("Launch stream unavailable:", type(exc).__name__)
        await asyncio.sleep(delay)
        delay = min(60, delay * 2)


async def snapshot(session, curves, last_slot):
    import aiohttp
    body = {"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
            "params": [list(curves.values()), {"encoding": "base64", "commitment": "confirmed"}]}
    try:
        async with session.post(RPC, json=body, allow_redirects=False) as r:
            r.raise_for_status()
            result = (await r.json())["result"]
        slot, values = result["context"]["slot"], result["value"]
        if (type(slot) is not int or slot <= last_slot or not isinstance(values, list)
                or len(values) != len(curves)):
            raise ValueError("stale or malformed snapshot")
        return slot, dict(zip(curves, map(decode, values)))
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as exc:
        print("No fresh RPC snapshot:", type(exc).__name__)
        return last_slot, {}


async def watch(book, seconds):
    try:
        import aiohttp
    except ImportError:
        raise SystemExit("Watch mode needs aiohttp. In your venv run python3 -m pip install aiohttp")
    start = time.monotonic()
    queue = asyncio.Queue(maxsize=1)
    active = {}
    slot = sampled = 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        listener = asyncio.create_task(listen(session, queue))
        try:
            while time.monotonic() - start < seconds:
                if listener.done():
                    listener.result()
                    break
                curves = dict(active)
                candidate = None
                if not queue.empty():
                    stamp, mint, key = queue.get_nowait()
                    now = time.monotonic()
                    sampled += 1
                    if now - stamp <= 3 and book.can_buy(mint, now-start) and key not in active.values():
                        candidate = mint
                        curves[mint] = key
                if curves:
                    slot, data = await snapshot(session, curves, slot)
                    now = time.monotonic() - start
                    for mint in list(active):
                        book.update(mint, now, data.get(mint))
                        if mint not in book.open:
                            del active[mint]
                    if (candidate and now < seconds and time.monotonic() - stamp <= 5
                            and book.enter(candidate, now, data.get(candidate))):
                        active[candidate] = curves[candidate]
                if len(book.seen) >= MAX_BUYS and not active:
                    break
                await asyncio.sleep(INTERVAL)
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            print("Sampled launch messages:", sampled)
            if not sampled:
                print("No usable launches. Check connectivity, feed access and event format.")


def demo(book):
    print("Synthetic scenarios. These numbers are invented for testing.")
    def market(sol):
        t = 32_000_000_000_000_000 // sol
        return Curve(t, sol * SOL, t - 200_000_000_000_000, (sol - 30) * SOL)
    book.enter("A", 0, market(33))
    book.enter("B", 1, market(48))
    book.enter("C", 2, market(33))
    book.update("A", 4, market(51))
    book.update("B", 5, market(35))
    book.update("C", 302, None)
    book.update("C", 304, market(33))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", type=int, metavar="SECONDS", help="use public data, simulate trades only")
    args = parser.parse_args()
    ledger = Book()
    if args.watch is None:
        demo(ledger)
    elif not 1 <= args.watch <= 86400:
        parser.error("Choose 1 to 86400 seconds.")
    else:
        print("READ ONLY | public launch events and Solana accounts | simulated fills only")
        try:
            asyncio.run(watch(ledger, args.watch))
        except KeyboardInterrupt:
            print("Watch interrupted.")
        finally:
            ledger.summary()
    if args.watch is None:
        ledger.summary()
