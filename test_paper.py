"""Offline checks for pump_paper. Run python3 -m unittest -v test_paper with aiohttp installed."""
import unittest
import asyncio
import struct
import base64
from unittest.mock import AsyncMock, MagicMock, patch
import pump_paper as p

def curve(s):
    t = 32000000000000000 // s
    return p.Curve(t, s * p.SOL, t - 200000000000000, (s - 30) * p.SOL)
c = curve(33)
raw = p.DISCRIMINATOR + struct.pack('<QQQQQ', c.tokens, c.sol, c.real_tokens, c.real_sol, 10 ** 15) + bytes(67)

def acc(raw):
    return dict(owner=p.PROGRAM, data=[base64.b64encode(raw).decode(), 'base64'])

def rpc(slot, values):
    session = MagicMock()
    resp = session.post.return_value.__aenter__.return_value
    resp.raise_for_status = MagicMock()
    resp.json = AsyncMock(return_value=dict(result=dict(context=dict(slot=slot), value=values)))
    return session

class Paper(unittest.TestCase):

    def setUp(self):
        self.b = p.Book()

    def test_no_entry(self):
        for invalid in (None, curve(31), p.Curve(1, 3 * p.SOL, 1, 3 * p.SOL)):
            self.assertFalse(self.b.enter('A', 0, invalid))
        self.assertFalse(self.b.seen)

    def test_decoding(self):
        self.assertEqual(p.decode(acc(raw)), c)
        for val in (None, [], {}, dict(acc(raw), owner='wrong'), acc(raw[:90]), acc(bytes(115)), dict(owner=p.PROGRAM, data=['*?', 'base64'])):
            self.assertIsNone(p.decode(val))
        for pos in (48, 81, 83, 114):
            self.assertIsNone(p.decode(acc(raw[:pos] + b'\x01' + raw[pos + 1:])))

    def test_cooldown_and_limit(self):
        self.assertTrue(self.b.enter('A', 0, c))
        self.assertFalse(self.b.enter('B', 0.4, c))
        self.assertTrue(self.b.enter('B', 0.5, c))
        self.assertTrue(self.b.enter('C', 1, c))
        self.assertFalse(self.b.enter('D', 2, c))

    def test_duplicates(self):
        self.b.enter('A', 0, c)
        self.assertFalse(self.b.enter('A', 2, c))
        self.b.update('A', 3, curve(55))
        self.assertFalse(self.b.enter('A', 4, c))

    def test_timeout_no_price(self):
        self.b.enter('A', 0, c)
        self.b.update('A', 301, None)
        self.assertEqual(self.b.open['A'].pending, 'timeout')
        self.b.update('A', 310, curve(30))
        self.assertIn('A', self.b.open)
        self.b.update('A', 320, c)
        self.assertFalse(self.b.open)
        self.assertLess(self.b.realized, 0)

    def test_fast_drop(self):
        self.b.enter('A', 0, curve(88))
        with patch('builtins.print') as out:
            self.b.update('A', 2, curve(32))
            self.assertIn('fast drop', out.call_args.args[0])

    def test_stop(self):
        self.b.enter('A', 0, curve(48))
        self.b.update('A', 2, c)
        self.assertLess(self.b.realized, 0)

    def test_cap(self):
        for i in range(p.MAX_BUYS):
            self.assertTrue(self.b.enter(i, i, c))
            self.b.update(i, i + 0.3, curve(52))
        self.assertFalse(self.b.enter('A', 40, c))

    def test_launch(self):
        m = 'A' * 44
        k = 'B' * 44
        self.assertEqual(p.launch(dict(txType='create', mint=m, bondingCurveKey=k)), (m, k))
        for x in (None, [], {}, dict(txType='buy', mint=m, bondingCurveKey=k), dict(txType='create', mint='bad', bondingCurveKey=k)):
            self.assertIsNone(p.launch(x))

    def test_stale(self):
        for slot, values in [(2, [acc(raw)]), (1, [acc(raw)]), (3, [])]:
            self.assertEqual(asyncio.run(p.snapshot(rpc(slot, values), {'A': 'B'}, 2)), (2, {}))

    def test_good_snapshot(self):
        session = rpc(3, [acc(raw), None])
        self.assertEqual(asyncio.run(p.snapshot(session, {'A': 'B', 'C': 'D'}, 2)), (3, {'A': c, 'C': None}))
        self.assertEqual(session.post.call_args.kwargs['json']['method'], 'getMultipleAccounts')

    def test_no_fake_profit(self):
        self.b.enter('A', 0, c)
        self.b.update('A', 2, None)
        self.b.update('A', 4, c)
        self.assertIn('A', self.b.open)
        self.assertEqual(self.b.realized, 0)

    def test_watch_offline(self):
        import aiohttp
        key, mint = ('A' * 44, 'B' * 44)

        class Feed:

            async def send_json(self, msg):
                assert msg == {'method': 'subscribeNewToken'}

            async def __aiter__(self):
                yield MagicMock(type=aiohttp.WSMsgType.TEXT, data=p.json.dumps(dict(txType='create', mint=mint, bondingCurveKey=key)))
                await asyncio.Event().wait()
        session = rpc(3, [acc(raw)])
        session.ws_connect.return_value.__aenter__.return_value = Feed()
        with patch.object(aiohttp, 'ClientSession') as factory, patch.object(p, 'INTERVAL', 0.02):
            factory.return_value.__aenter__.return_value = session
            asyncio.run(p.watch(self.b, 0.12))
        self.assertIn(mint, self.b.open)
        self.assertEqual(session.post.call_args.kwargs['json']['params'][0], [key])
if __name__ == '__main__':
    unittest.main(verbosity=2)
