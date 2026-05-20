from __future__ import annotations

import unittest


class LegacyMvpTest(unittest.TestCase):
    @unittest.skip("旧的 MVP 测试已被新的分层测试替代")
    def test_legacy_placeholder(self) -> None:
        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()

