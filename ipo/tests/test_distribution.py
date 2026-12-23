import random

from django.test import SimpleTestCase

from ipo.services.allotment import distribute_lots


class DistributeLotsTests(SimpleTestCase):
    def test_undersubscribed_gets_full_demand(self):
        self.assertEqual(distribute_lots([1, 3, 2], 10, random.Random(1), min_lot_lottery=True), [1, 3, 2])

    def test_lottery_when_fewer_lots_than_applicants(self):
        alloc = distribute_lots([2] * 10, 4, random.Random(1), min_lot_lottery=True)
        self.assertEqual(sum(alloc), 4)
        self.assertEqual(sorted(set(alloc)), [0, 1])

    def test_min_lot_then_proportional(self):
        # 3 applicants, 7 lots: each gets 1, then 4 remaining lots split over demands [0, 4, 8] -> [0, 1, 2]+leftover.
        alloc = distribute_lots([1, 5, 9], 7, random.Random(1), min_lot_lottery=True)
        self.assertEqual(sum(alloc), 7)
        self.assertEqual(alloc[0], 1)
        self.assertGreaterEqual(alloc[2], alloc[1])

    def test_proportional_without_min_lot(self):
        alloc = distribute_lots([10, 30], 20, random.Random(1), min_lot_lottery=False)
        self.assertEqual(alloc, [5, 15])

    def test_same_seed_is_reproducible(self):
        demands = [random.Random(i).randint(1, 9) for i in range(200)]
        a = distribute_lots(demands, 150, random.Random(7), min_lot_lottery=True)
        b = distribute_lots(demands, 150, random.Random(7), min_lot_lottery=True)
        self.assertEqual(a, b)

    def test_invariants_hold_for_random_inputs(self):
        rng = random.Random(123)
        for _ in range(500):
            demands = [rng.randint(1, 50) for _ in range(rng.randint(1, 60))]
            available = rng.randint(0, sum(demands) + 20)
            for min_lot in (True, False):
                alloc = distribute_lots(demands, available, random.Random(rng.random()), min_lot_lottery=min_lot)
                self.assertEqual(sum(alloc), min(available, sum(demands)))
                self.assertTrue(all(0 <= a <= d for a, d in zip(alloc, demands)))
