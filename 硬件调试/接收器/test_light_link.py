import asyncio
import struct
import unittest

from view_pose import LightLink


class LightLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.writes = []
        self.is_connected = True
        self.drop_one = False
        self.link = LightLink(self, "control")

    async def write_gatt_char(self, characteristic, packet, response):
        self.assertEqual(characteristic, "control")
        self.assertTrue(response)
        op, version, number = struct.unpack("<cBI", packet)
        self.assertEqual(version, 1)
        self.writes.append((op, number))
        if op == b"H":
            if self.drop_one:
                self.drop_one = False
            else:
                asyncio.get_running_loop().call_soon(self.link.confirm, number, number+100)

    async def test_same_hit_is_rendered_once_and_next_session_can_restart(self):
        done = await asyncio.gather(self.link.hit("round1", 4), self.link.hit("round1", 4))
        self.assertEqual(done, [101, 101])
        self.assertEqual(await self.link.hit("round2", 1), 102)
        with self.assertRaises(ValueError):
            await self.link.hit("round1", 3)
        self.assertEqual(self.writes, [(b"H", 1), (b"H", 2)])

    async def test_missing_completion_retries_same_wire_id(self):
        self.drop_one = True
        self.assertEqual(await self.link.hit("round", 1), 101)
        self.assertEqual(self.writes, [(b"H", 1), (b"H", 1)])

    async def test_disconnected_link_cannot_play(self):
        self.is_connected = False
        with self.assertRaises(ConnectionError):
            await self.link.hit("round", 1)
        self.assertEqual(self.writes, [])
