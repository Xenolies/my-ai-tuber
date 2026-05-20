from __future__ import annotations

import unittest


class LegacySmokeTest(unittest.TestCase):
    @unittest.skip("旧示例测试已被最小 Demo 测试替代")
    def test_legacy_placeholder(self) -> None:
        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()

