import unittest

from ccc.token_display import compact, compact_chart, compact_with_exact, exact


class TokenDisplayTests(unittest.TestCase):
    def test_compact_examples(self):
        self.assertEqual(compact(None), "—")
        self.assertEqual(compact(1234), "1,234")
        self.assertEqual(compact(11991), "1.2万")
        self.assertEqual(compact(1_340_000), "134万")
        self.assertEqual(compact(5_110_000), "511万")
        self.assertEqual(compact(1_199_000_000), "11.99亿")
        self.assertEqual(compact(259_800_000), "2.6亿")

    def test_unit_boundaries_and_rounding_across_units(self):
        self.assertEqual(compact(9999), "9,999")
        self.assertEqual(compact(10_000), "1万")
        self.assertEqual(compact(99_999_999), "1亿")
        self.assertEqual(compact(100_000_000), "1亿")
        self.assertEqual(compact(10_000_000), "1000万")

    def test_trillion_boundary_and_exact_round_trip(self):
        self.assertEqual(compact(800_000_000_000), "8000亿")
        self.assertEqual(compact(1_000_000_000_000), "1万亿")
        self.assertEqual(compact_chart(1_234_567_891_234), "1.23万亿")
        self.assertEqual(compact(-1_234_567_891_234), "-1.23万亿")
        self.assertEqual(compact(999_999_999_999), "1万亿")
        self.assertEqual(compact_with_exact(9_007_199_254_740_993),
                         "9007.2万亿（9,007,199,254,740,993）")
        self.assertEqual(exact(9_007_199_254_740_993), "9,007,199,254,740,993")
        self.assertEqual(compact_with_exact(None), "—")
        self.assertEqual(compact_with_exact(2_345), "2,345")

    def test_rounding_keeps_up_to_two_decimal_places(self):
        self.assertEqual(compact(15_000), "1.5万")
        self.assertEqual(compact(12_345_678), "1234.57万")
        self.assertEqual(compact(120_000_000), "1.2亿")
        self.assertEqual(compact(10_001), "1万")

    def test_zero_small_fraction_and_negative_values(self):
        self.assertEqual(compact(0), "0")
        self.assertEqual(compact(0.25), "0.25")
        self.assertEqual(compact(-12_000), "-1.2万")

    def test_invalid_values(self):
        self.assertEqual(compact(True), "—")
        self.assertEqual(compact("invalid"), "—")
        self.assertEqual(compact(float("inf")), "—")


if __name__ == "__main__":
    unittest.main()
