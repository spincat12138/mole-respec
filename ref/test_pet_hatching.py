import struct
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from pet_hatching import (
    HatchConfig,
    HatchRunner,
    LEVEL_5_EXPERIENCE,
    LEVEL_13_EXPERIENCE,
    egg_species_name,
    is_basis_target_reached,
)
from pet_prediction import find_pet_basis, predict_pet, round_display, scenario
from pet_respec import BASE_FIELDS, DERIVED_FIELDS
from protocol_backend import ProtocolBackend


def make_pet(pet_id, level=1, **fields):
    return dict(
        pet_id=pet_id, level=level, reincarnation_degree=0,
        nick=f"宠物{pet_id}", grow_value=100,
        physique=10, strength=10, endurance=10, quick=10, intelligence=10,
        hp_max=100, attack=40, defense=20, speed=30, mp_max=50,
        **fields,
    )


class HatchFake:
    def __init__(self, experience=1000000):
        self.bag = [make_pet(99, 60)]
        self.store = []
        self.experience = experience
        self.exp_reads = 0
        self.books = []
        self.opened = 0
        self.collisions = []
        self.allocations = []
        self.records = []
        self.egg_batches = []
        self.stored_items = []
        self.collision_reward_item_id = 310099
        self.bag_egg_quantities = {}
        self.fail_store = False
        self.reverse_reads = False
        self.bad_upgrade = False

    def load_pets(self):
        pets = self.bag[::-1] if self.reverse_reads and self.allocations else self.bag
        return [dict(pet) for pet in pets]

    def load_storage_pets(self):
        return [dict(pet) for pet in self.store]

    def move_pet_to_store(self, pet):
        if not self.fail_store:
            self.store.append(dict(pet))
            self.bag = [p for p in self.bag if p["pet_id"] != pet["pet_id"]]

    def load_exp_tree_experience(self):
        self.exp_reads += 1
        return self.experience

    def use_experience_books(self, count):
        self.books.append(count)
        self.experience += count * 99999

    def open_stored_pet_eggs(
        self, item_id, count, bag_quantity, store_quantity
    ):
        fetch_quantity = max(0, count - bag_quantity)
        if fetch_quantity > store_quantity:
            raise ValueError("精灵蛋数量不足")
        self.egg_batches.append((count, fetch_quantity))
        self.bag.extend(make_pet(i) for i in range(self.opened + 1, self.opened + count + 1))
        self.opened += count
        return (
            bag_quantity + fetch_quantity - count,
            store_quantity - fetch_quantity,
        )

    def add_hatch_experience(self, pet_id, experience):
        self.allocations.append((pet_id, experience))
        self.experience -= experience
        target_level = 5 if experience == LEVEL_5_EXPERIENCE else 13
        for pet in self.bag:
            if pet["pet_id"] == pet_id:
                pet["level"] = target_level - 1 if self.bad_upgrade else target_level
                if target_level == 13:
                    pet["attack"] = 80

    def collide_pets(self, first, second):
        self.collisions.append((first, second))
        self.store = [pet for pet in self.store if pet["pet_id"] not in (first, second)]
        item_id = self.collision_reward_item_id
        self.bag_egg_quantities[item_id] = (
            self.bag_egg_quantities.get(item_id, 0) + 1
        )

    def load_bag_egg_quantities(self):
        return dict(self.bag_egg_quantities)

    def store_item_in_warehouse(self, item_id, count):
        self.stored_items.append((item_id, count))
        self.bag_egg_quantities[item_id] -= count

    def record_hatch_result(self, pet):
        self.records.append(dict(pet))


class HatchingTests(unittest.TestCase):
    def run_hatch(self, backend, targets=(0, 90, 0, 0, 0), count=6, books=False, stop=lambda: False, callback=lambda p: None, mode="derived", growth=0, upgrade=True, bag_eggs=0, store_eggs=None, target_slots=None):
        if store_eggs is None:
            store_eggs = count
        if target_slots is None:
            target_slots = ((growth, *targets),)
        return HatchRunner(
            backend,
            egg_quantities={"bag": bag_eggs, "store": store_eggs},
        ).run(
            HatchConfig(
                310001,
                count,
                target_slots,
                books,
                mode,
                upgrade,
            ),
            stop,
            callback,
        )

    def test_only_hatched_pets_are_collided_and_original_pet_is_preserved(self):
        backend = HatchFake()
        result = self.run_hatch(backend)
        self.assertEqual(result.reason, "limit")
        self.assertEqual(backend.collisions, [(1, 2), (3, 4), (5, 6)])
        self.assertEqual([pet["pet_id"] for pet in backend.store], [99])
        self.assertEqual(backend.bag, [])
        self.assertEqual(backend.allocations, [(i, 28561) for i in range(1, 7)])
        self.assertTrue(all(p["level"] == 1 for p in backend.records))

    def test_level_thirteen_match_keeps_one_pet_and_cleans_up_the_rest(self):
        backend = HatchFake()
        progress = []
        result = self.run_hatch(backend, targets=(0, 80, 20, 30, 50), count=12, callback=progress.append)
        self.assertEqual(result.reason, "target")
        self.assertEqual(backend.opened, 6)
        self.assertEqual(result.reached_ids, (1,))
        self.assertEqual(backend.collisions, [(2, 3), (4, 5)])
        self.assertEqual([pet["pet_id"] for pet in backend.bag], [1])
        self.assertEqual({pet["pet_id"] for pet in backend.store}, {6, 99})
        self.assertEqual(progress[-1].level_one[0]["attack"], 40)
        self.assertEqual(progress[-1].level_thirteen[0]["attack"], 80)
        self.assertEqual(progress[-1].reached_ids, (1,))
        self.assertEqual(progress[-1].completed, 6)

    def test_defense_and_magic_are_upper_bounds(self):
        for targets in ((0, 0, 19, 0, 0), (0, 0, 0, 0, 49)):
            with self.subTest(targets=targets):
                backend = HatchFake()
                self.assertEqual(self.run_hatch(backend, targets=targets).reason, "limit")

    def test_base_endurance_and_intelligence_are_upper_bounds(self):
        backend = HatchFake()
        self.assertEqual(
            self.run_hatch(backend, targets=(10, 10, 9, 10, 10), mode="base").reason,
            "limit",
        )

    def test_growth_target_is_an_additional_lower_bound(self):
        backend = HatchFake()
        result = self.run_hatch(
            backend,
            targets=(0, 80, 20, 30, 50),
            count=1,
            growth=101,
        )
        self.assertEqual(result.reason, "limit")

        backend = HatchFake()
        result = self.run_hatch(
            backend,
            targets=(0, 80, 20, 30, 50),
            count=1,
            growth=100,
        )
        self.assertEqual(result.reason, "target")
        self.assertEqual([pet["pet_id"] for pet in backend.bag], [1])

    def test_second_candidate_can_match(self):
        backend = HatchFake()
        result = self.run_hatch(
            backend,
            count=1,
            target_slots=(
                (0, 0, 81, 0, 0, 0),
                (100, 0, 80, 20, 30, 50),
                None,
            ),
        )
        self.assertEqual(result.reason, "target")
        self.assertEqual(result.reached_ids, (1,))

    def test_third_base_candidate_can_match(self):
        backend = HatchFake()
        result = self.run_hatch(
            backend,
            count=1,
            mode="base",
            target_slots=(
                (0, 11, 0, 0, 0, 0),
                None,
                (100, 10, 10, 10, 10, 10),
            ),
        )
        self.assertEqual(result.reason, "target")

    def test_growth_and_five_fields_cannot_match_across_candidates(self):
        backend = HatchFake()
        result = self.run_hatch(
            backend,
            count=1,
            target_slots=(
                (100, 0, 81, 0, 0, 0),
                (101, 0, 80, 20, 30, 50),
                None,
            ),
        )
        self.assertEqual(result.reason, "limit")
        self.assertEqual(backend.collisions, [])

    def test_level_one_match_upgrades_only_collision_pets_to_level_five(self):
        backend = HatchFake(experience=6 * LEVEL_5_EXPERIENCE)
        progress = []
        runner = HatchRunner(
            backend, egg_quantities={"bag": 0, "store": 6}
        )
        result = runner.run(
            HatchConfig(
                310001,
                6,
                ((100, 0, 40, 20, 30, 50),),
                auto_books=False,
                mode="derived",
                auto_upgrade=False,
            ),
            lambda: False,
            progress.append,
        )
        self.assertEqual(result.reason, "target")
        self.assertEqual(result.remaining_experience, LEVEL_5_EXPERIENCE)
        self.assertEqual(backend.exp_reads, 1)
        self.assertEqual(backend.books, [])
        self.assertEqual(
            backend.allocations,
            [(pet_id, LEVEL_5_EXPERIENCE) for pet_id in range(2, 7)],
        )
        self.assertEqual(backend.collisions, [(2, 3), (4, 5)])
        self.assertEqual([pet["pet_id"] for pet in backend.bag], [1])
        self.assertEqual(backend.bag[0]["level"], 1)
        stored_by_id = {pet["pet_id"]: pet for pet in backend.store}
        self.assertEqual(stored_by_id[6]["level"], 5)
        self.assertEqual(progress[-1].comparison_level, 1)
        self.assertEqual(len(progress[-1].level_one), 6)
        self.assertEqual(progress[-1].level_thirteen, ())

    def test_level_one_miss_upgrades_full_batch_to_level_five_before_collision(self):
        backend = HatchFake(experience=3 * LEVEL_5_EXPERIENCE)
        result = self.run_hatch(
            backend,
            targets=(0, 41, 0, 0, 0),
            count=3,
            upgrade=False,
        )
        self.assertEqual(result.reason, "limit")
        self.assertEqual(
            backend.allocations,
            [(pet_id, LEVEL_5_EXPERIENCE) for pet_id in range(1, 4)],
        )
        self.assertEqual(backend.collisions, [(1, 2)])
        stored_by_id = {pet["pet_id"]: pet for pet in backend.store}
        self.assertEqual(stored_by_id[3]["level"], 5)

    def test_egg_species_names_support_regular_premium_and_aliases(self):
        self.assertEqual(egg_species_name("草莓蜂精灵蛋"), "草莓蜂")
        self.assertEqual(egg_species_name("草莓蜂精品蛋"), "草莓蜂")
        self.assertEqual(egg_species_name("白魅箱精灵蛋"), "白魅鬼脸箱")
        self.assertEqual(egg_species_name("卡西卡精灵蛋"), "王冠卡西卡")

    def test_exact_batch_experience_needs_no_books(self):
        backend = HatchFake(6 * LEVEL_13_EXPERIENCE)
        self.run_hatch(backend, books=True)
        self.assertEqual(backend.experience, 0)
        self.assertEqual(backend.books, [])

    def test_insufficient_experience_stops_before_opening(self):
        backend = HatchFake(171365)
        with self.assertRaisesRegex(ValueError, "经验树经验不足"):
            self.run_hatch(backend)
        self.assertEqual(backend.opened, 0)

    def test_experience_is_read_once_and_books_are_used_upfront(self):
        backend = HatchFake(0)
        result = self.run_hatch(backend, count=12, books=True)
        self.assertEqual(result.opened, 12)
        self.assertEqual(backend.exp_reads, 1)
        self.assertEqual(backend.books, [4])
        self.assertEqual(backend.experience, 4 * 99999 - 12 * 28561)
        self.assertEqual(result.remaining_experience, backend.experience)

    def test_final_odd_batch_keeps_extra_pet_in_storage(self):
        backend = HatchFake()
        result = self.run_hatch(backend, count=11)
        self.assertEqual(result.reason, "limit")
        self.assertEqual(result.opened, 11)
        self.assertEqual(
            backend.collisions,
            [(1, 2), (3, 4), (5, 6), (7, 8), (9, 10)],
        )
        self.assertEqual(
            {pet["pet_id"] for pet in backend.store},
            {11, 99},
        )
        self.assertEqual(backend.egg_batches, [(6, 6), (5, 5)])
        self.assertEqual(backend.stored_items, [(310099, 1)] * 5)
        self.assertEqual(result.remaining_bag_eggs, 0)
        self.assertEqual(result.remaining_store_eggs, 0)

    def test_each_batch_uses_bag_first_and_fetches_only_current_shortage(self):
        backend = HatchFake()
        result = self.run_hatch(
            backend,
            count=11,
            bag_eggs=8,
            store_eggs=10,
        )
        self.assertEqual(backend.egg_batches, [(6, 0), (5, 3)])
        self.assertEqual(backend.stored_items, [(310099, 1)] * 5)
        self.assertEqual(result.remaining_bag_eggs, 0)
        self.assertEqual(result.remaining_store_eggs, 7)

    def test_each_collision_stores_the_resulting_egg_in_warehouse(self):
        backend = HatchFake()
        result = self.run_hatch(backend, count=6)
        self.assertEqual(backend.collisions, [(1, 2), (3, 4), (5, 6)])
        self.assertEqual(backend.stored_items, [(310099, 1)] * 3)
        self.assertEqual(result.remaining_bag_eggs, 0)
        self.assertEqual(result.remaining_store_eggs, 0)
        self.assertEqual(backend.bag_egg_quantities[310099], 0)

    def test_selected_egg_count_only_increases_when_collision_returns_it(self):
        backend = HatchFake()
        backend.collision_reward_item_id = 310001
        result = self.run_hatch(backend, count=6)
        self.assertEqual(backend.stored_items, [(310001, 1)] * 3)
        self.assertEqual(result.remaining_store_eggs, 3)

    def test_single_pet_final_batch_is_stored_without_collision(self):
        backend = HatchFake()
        result = self.run_hatch(backend, count=1)
        self.assertEqual(result.opened, 1)
        self.assertEqual(backend.collisions, [])
        self.assertEqual(
            {pet["pet_id"] for pet in backend.store},
            {1, 99},
        )

    def test_failed_book_use_does_not_open_eggs(self):
        backend = HatchFake(0)
        def fail_books(_count):
            raise RuntimeError("经验书使用失败")
        backend.use_experience_books = fail_books
        with self.assertRaisesRegex(RuntimeError, "经验书使用失败"):
            self.run_hatch(backend, books=True)
        self.assertEqual(backend.opened, 0)

    def test_failed_preparation_never_opens_eggs(self):
        backend = HatchFake()
        backend.fail_store = True
        with self.assertRaisesRegex(RuntimeError, "未全部存入仓库"):
            self.run_hatch(backend)
        self.assertEqual(backend.opened, 0)

    def test_wrong_level_never_collides(self):
        backend = HatchFake()
        backend.bad_upgrade = True
        with self.assertRaisesRegex(RuntimeError, "未全部达到0转13级"):
            self.run_hatch(backend)
        self.assertEqual(backend.collisions, [])

    def test_card_pairing_uses_id_even_when_server_reorders_pets(self):
        backend = HatchFake()
        backend.reverse_reads = True
        progress = []
        self.run_hatch(backend, callback=progress.append)
        final = progress[-1]
        self.assertEqual([p["pet_id"] for p in final.level_one], [p["pet_id"] for p in final.level_thirteen])

    def test_stop_after_opening_keeps_pets_without_upgrade_or_collision(self):
        backend = HatchFake()
        result = self.run_hatch(backend, stop=lambda: backend.opened > 0)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(len(backend.bag), 6)
        self.assertEqual(backend.allocations, [])
        self.assertEqual(backend.collisions, [])

    def test_stop_between_collisions_prevents_more_consumption(self):
        backend = HatchFake()
        result = self.run_hatch(backend, stop=lambda: len(backend.collisions) > 0)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(backend.collisions, [(1, 2)])
        self.assertEqual({p["pet_id"] for p in backend.store}, {3, 4, 5, 6, 99})

    def test_changed_pet_ids_never_reach_collision(self):
        backend = HatchFake()
        real_load = backend.load_pets

        def changed_load():
            pets = real_load()
            if len(backend.allocations) == 6:
                pets[0]["pet_id"] = 900
            return pets

        backend.load_pets = changed_load
        with self.assertRaisesRegex(RuntimeError, "宠物ID不一致"):
            self.run_hatch(backend)
        self.assertEqual(backend.collisions, [])

    def test_extra_pet_after_hatching_stops_before_upgrading(self):
        backend = HatchFake()
        real_open = backend.open_stored_pet_eggs

        def extra_pet(item_id, count, bag_quantity, store_quantity):
            remaining = real_open(
                item_id, count, bag_quantity, store_quantity
            )
            backend.bag.append(make_pet(900))
            return remaining

        backend.open_stored_pet_eggs = extra_pet
        with self.assertRaisesRegex(RuntimeError, "不是本批预期的6只"):
            self.run_hatch(backend)
        self.assertEqual(backend.allocations, [])
        self.assertEqual(backend.collisions, [])

    def test_invalid_batch_count_and_empty_targets_never_mutate(self):
        backend = HatchFake()
        for count, targets in ((0, (1, 0, 0, 0, 0)), (6, (0, 0, 0, 0, 0))):
            with self.assertRaises(ValueError):
                self.run_hatch(backend, count=count, targets=targets)
        self.assertEqual(backend.bag[0]["pet_id"], 99)
        self.assertEqual(backend.store, [])

    def test_invalid_candidate_slots_are_rejected(self):
        invalid_slots = (
            (None, None, None),
            ((0, 0, 0, 0, 0, 0),),
            ((1, 2, 3),),
            ((-1, 0, 0, 0, 0, 0),),
            ((1, 0, 0, 0, 0, 0),) * 4,
        )
        for target_slots in invalid_slots:
            with self.subTest(target_slots=target_slots):
                config = HatchConfig(310001, 1, target_slots)
                with self.assertRaises(ValueError):
                    config.validate()


class BasisHatchFake(HatchFake):
    def __init__(self, passing_ids=()):
        super().__init__()
        self.basis = find_pet_basis("巴布", "active")
        self.passing_ids = set(passing_ids)

    def update_panels(self):
        for pet in self.bag:
            pet_id = pet["pet_id"]
            if pet_id == 99:
                continue
            wave = (2, 2, -2, 0, -2) if pet_id in self.passing_ids else (0, 0, 0, 0, 0)
            base = tuple(value + change for value, change in zip(self.basis.base, wave))
            level = pet["level"]
            points = (0, level - 1, 0, 0, 0)
            panel = scenario(base, level, 0, points)
            pet.update(
                grow_value=round_display(self.basis.growth),
                attr_point_applied=level - 1,
                **dict(zip((key for key, _ in BASE_FIELDS), panel.efforts)),
                **dict(zip((key for key, _ in DERIVED_FIELDS), panel.battle)),
            )

    def open_stored_pet_eggs(self, *args):
        quantities = super().open_stored_pet_eggs(*args)
        self.update_panels()
        return quantities

    def add_hatch_experience(self, *args):
        super().add_hatch_experience(*args)
        self.update_panels()


class BasisComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.predictions = {}

    def setUp(self):
        predictor = mock.patch("pet_hatching.predict_pet", side_effect=self.predict_cached)
        predictor.start()
        self.addCleanup(predictor.stop)
        self.config = HatchConfig(
            310001, 12, ((1, 0, 0, 0, 0, 0),),
            compare_basis=True,
            basis_target_slots=((1, 1, -1, 0, -1), None, None),
        )

    def predict_cached(self, pet, basis, points, growth):
        # Batch fixtures repeat identical panels; solve each once with the real predictor.
        panel = tuple(sorted((key, value) for key, value in pet.items() if key not in ("pet_id", "nick")))
        key = (panel, basis, tuple(points), growth)
        if key not in self.predictions:
            self.predictions[key] = predict_pet(pet, basis, points, growth)
        return self.predictions[key]

    def run_hatch(self, backend, config=None, callback=lambda p: None):
        config = config or self.config
        return HatchRunner(
            backend, egg_quantities={"bag": 0, "store": config.count}, basis=backend.basis,
        ).run(config, lambda: False, callback)

    def test_signed_decimal_thresholds_zero_and_reverse_comparisons(self):
        target = ((1.5, 2.5, -1.5, 3.5, -2.5),)
        changes = (1.5, 2.5, -1.5, 3.5, -2.5)
        self.assertTrue(is_basis_target_reached(changes, target))
        for index in range(5):
            worse = list(changes)
            worse[index] += 0.1 if index in (2, 4) else -0.1
            with self.subTest(index=index):
                self.assertFalse(is_basis_target_reached(tuple(worse), target))
        self.assertTrue(is_basis_target_reached((-9, -9, 9, -9, 9), ((0, 0, 0, 0, 0),)))

    def test_alternative_groups_do_not_mix_conditions(self):
        groups = ((2, 0, 0, 0, -2), (0, 2, -2, 0, 0))
        self.assertFalse(is_basis_target_reached((2, 2, 0, 0, 0), groups))
        self.assertTrue(is_basis_target_reached((0, 2, -2, 0, 0), groups))

    def test_rejected_batch_is_collided_then_next_batch_succeeds(self):
        backend = BasisHatchFake(passing_ids=(7,))
        progress = []
        result = self.run_hatch(backend, callback=progress.append)
        self.assertEqual(result.reason, "target")
        self.assertEqual(result.opened, 12)
        self.assertEqual(result.reached_ids, (7,))
        self.assertEqual([pet["pet_id"] for pet in backend.bag], [7])
        self.assertEqual(backend.collisions, [(1, 2), (3, 4), (5, 6), (8, 9), (10, 11)])
        self.assertTrue(any("基数变化量未达标" in p.message for p in progress))
        self.assertEqual(progress[-1].kept_prediction.candidates[0].base_wave, (2, 2, -2, 0, -2))

    def test_later_pet_in_same_batch_can_succeed(self):
        backend = BasisHatchFake(passing_ids=(2,))
        result = self.run_hatch(backend)
        self.assertEqual(result.opened, 6)
        self.assertEqual(result.reached_ids, (2,))
        self.assertEqual([pet["pet_id"] for pet in backend.bag], [2])
        self.assertEqual(backend.collisions, [(1, 3), (4, 5)])

    def test_all_basis_misses_end_at_count_limit(self):
        backend = BasisHatchFake()
        result = self.run_hatch(backend)
        self.assertEqual(result.reason, "limit")
        self.assertEqual(result.opened, 12)
        self.assertEqual(len(backend.collisions), 6)

    def test_disabled_or_unselected_basis_does_not_predict(self):
        configs = (
            replace(self.config, compare_basis=False),
            replace(self.config, basis_target_slots=(None, None, None)),
        )
        for config in configs:
            with self.subTest(config=config), mock.patch("pet_hatching.predict_pet") as predict:
                result = self.run_hatch(BasisHatchFake(), config)
                self.assertEqual(result.reached_ids, (1,))
                predict.assert_not_called()

    def test_basis_is_not_checked_before_panel_matches(self):
        config = replace(self.config, target_slots=((999, 0, 0, 0, 0, 0),))
        with mock.patch("pet_hatching.predict_pet") as predict:
            result = self.run_hatch(BasisHatchFake(), config)
        self.assertEqual(result.reason, "limit")
        predict.assert_not_called()

    def test_level_one_and_third_basis_group_can_match(self):
        config = replace(
            self.config, auto_upgrade=False,
            target_slots=(None, None, (1, 0, 0, 0, 0, 0)),
            basis_target_slots=(None, None, (0, -9, 0, 0, 0)),
        )
        backend = BasisHatchFake()
        result = self.run_hatch(backend, config)
        self.assertEqual(result.reached_ids, (1,))
        self.assertEqual(backend.bag[0]["level"], 1)
        self.assertEqual(backend.allocations, [(i, LEVEL_5_EXPERIENCE) for i in range(2, 7)])

    def test_matching_second_attribute_uses_only_second_basis_group(self):
        config = replace(
            self.config, count=6,
            target_slots=((999, 0, 0, 0, 0, 0), (1, 0, 0, 0, 0, 0)),
            basis_target_slots=((0, -9, 0, 0, 0), (1, 1, -1, 0, -1)),
        )
        backend = BasisHatchFake()
        result = self.run_hatch(backend, config)
        self.assertEqual(result.reason, "limit")
        self.assertEqual(len(backend.collisions), 3)
        result = self.run_hatch(BasisHatchFake(passing_ids=(2,)), config)
        self.assertEqual(result.reached_ids, (2,))

    def test_matching_first_attribute_cannot_use_second_basis_group(self):
        config = replace(
            self.config, count=6,
            target_slots=((1, 0, 0, 0, 0, 0), (999, 0, 0, 0, 0, 0)),
            basis_target_slots=((1, 1, -1, 0, -1), (0, -9, 0, 0, 0)),
        )
        result = self.run_hatch(BasisHatchFake(), config)
        self.assertEqual(result.reason, "limit")

    def test_sparse_second_pair_preserves_its_number(self):
        config = replace(
            self.config, count=6,
            target_slots=(None, (1, 0, 0, 0, 0, 0), None),
            basis_target_slots=(None, (1, 1, -1, 0, -1), None),
        )
        self.assertEqual(self.run_hatch(BasisHatchFake(), config).reason, "limit")
        self.assertEqual(self.run_hatch(BasisHatchFake(passing_ids=(3,)), config).reached_ids, (3,))

    def test_multiple_attribute_matches_accept_any_complete_pair(self):
        config = replace(
            self.config, count=6,
            target_slots=((1, 0, 0, 0, 0, 0), (1, 0, 0, 0, 0, 0)),
            basis_target_slots=((9, 0, 0, 0, 0), (1, 1, -1, 0, -1)),
        )
        with mock.patch("pet_hatching.predict_pet", wraps=predict_pet) as predict:
            result = self.run_hatch(BasisHatchFake(passing_ids=(1,)), config)
        self.assertEqual(result.reached_ids, (1,))
        predict.assert_called_once()

    def test_unchecked_matching_basis_bypasses_other_pairs(self):
        configs = (
            replace(self.config,
                target_slots=((1, 0, 0, 0, 0, 0), (999, 0, 0, 0, 0, 0)),
                basis_target_slots=(None, (9, 0, 0, 0, 0))),
            replace(self.config,
                target_slots=((1, 0, 0, 0, 0, 0), (1, 0, 0, 0, 0, 0)),
                basis_target_slots=((9, 0, 0, 0, 0), None)),
        )
        for config in configs:
            with self.subTest(config=config), mock.patch("pet_hatching.predict_pet") as predict:
                self.assertEqual(self.run_hatch(BasisHatchFake(), config).reached_ids, (1,))
                predict.assert_not_called()

    def test_basis_without_corresponding_attribute_never_mutates(self):
        for targets in (((1, 0, 0, 0, 0, 0),), ((1, 0, 0, 0, 0, 0), None)):
            config = replace(self.config,
                target_slots=targets, basis_target_slots=(None, (1, 0, 0, 0, 0)))
            backend = BasisHatchFake()
            with self.subTest(targets=targets), self.assertRaisesRegex(ValueError, "必须先启用对应的属性候选 2"):
                self.run_hatch(backend, config)
            self.assertEqual(backend.bag[0]["pet_id"], 99)
            self.assertEqual(backend.opened, 0)
            self.assertEqual(backend.store, [])

    def test_only_highest_ranked_prediction_is_used(self):
        prediction = SimpleNamespace(candidates=(
            SimpleNamespace(base_wave=(0, 0, 0, 0, 0)),
            SimpleNamespace(base_wave=(2, 2, -2, 0, -2)),
        ))
        with mock.patch("pet_hatching.predict_pet", return_value=prediction):
            result = self.run_hatch(BasisHatchFake())
        self.assertEqual(result.reason, "limit")

    def test_prediction_failure_preserves_batch_without_colliding(self):
        backend = BasisHatchFake()
        with mock.patch("pet_hatching.predict_pet", side_effect=ValueError("无候选")):
            with self.assertRaisesRegex(ValueError, "基数预测失败.*无候选"):
                self.run_hatch(backend)
        self.assertEqual(backend.opened, 6)
        self.assertEqual([pet["pet_id"] for pet in backend.bag], list(range(1, 7)))
        self.assertEqual(backend.collisions, [])

    def test_missing_basis_is_rejected_before_mutation(self):
        backend = BasisHatchFake()
        runner = HatchRunner(backend, egg_quantities={"bag": 0, "store": 12})
        with self.assertRaisesRegex(ValueError, "原始基数"):
            runner.run(self.config, lambda: False, lambda p: None)
        self.assertEqual(backend.bag[0]["pet_id"], 99)
        self.assertEqual(backend.opened, 0)
        self.assertEqual(backend.store, [])

    def test_invalid_basis_targets_are_rejected_before_mutation(self):
        invalid_slots = (
            ((1, 2, 3),), ((float("nan"), 0, 0, 0, 0),),
            ((float("inf"), 0, 0, 0, 0),), (("1", 0, 0, 0, 0),),
            ((True, 0, 0, 0, 0),), ((1, 0, 0, 0, 0),) * 4,
        )
        for slots in invalid_slots:
            with self.subTest(slots=slots):
                backend = BasisHatchFake()
                with self.assertRaises(ValueError):
                    self.run_hatch(backend, replace(self.config, basis_target_slots=slots))
                self.assertEqual(backend.bag[0]["pet_id"], 99)
                self.assertEqual(backend.store, [])


class HatchingProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.moer = ProtocolBackend._load_moer()

    def response(self, command, payload=b"", error=0):
        packet = bytearray(self.moer._build_tmf_request([0, 0, 0, 1], command, payload))
        struct.pack_into(">I", packet, 14, error)
        return bytes(packet)

    def test_collision_packet_and_success_verification(self):
        sock = object()
        uid = [0, 0, 0, 1]
        with mock.patch.object(self.moer, "_send_tmf_request", return_value=self.response(1615)) as send, mock.patch.object(self.moer, "_get_pet_store", return_value={"pets": []}):
            self.moer._collide_pets(sock, uid, 7, 8)
        send.assert_called_once_with(sock, uid, 1615, struct.pack(">III", 7, 8, 0))

    def test_collision_error_is_not_retried(self):
        with mock.patch.object(self.moer, "_send_tmf_request", return_value=self.response(1615, error=9)) as send:
            with self.assertRaisesRegex(RuntimeError, "错误码9"):
                self.moer._collide_pets(object(), [0, 0, 0, 1], 7, 8)
        self.assertEqual(send.call_count, 1)

    def test_collision_requires_parents_to_disappear(self):
        with mock.patch.object(self.moer, "_send_tmf_request", return_value=self.response(1615)), mock.patch.object(self.moer, "_get_pet_store", return_value={"pets": [{"pet_id": 7}]}):
            with self.assertRaisesRegex(RuntimeError, "原宠物仍在仓库"):
                self.moer._collide_pets(object(), [0, 0, 0, 1], 7, 8)

    def test_total_egg_shortage_never_opens_eggs(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        with mock.patch.object(self.moer, "_send_pet_egg_packets") as open_eggs:
            with self.assertRaisesRegex(ValueError, "精灵蛋数量不足"):
                self.moer._open_stored_pet_eggs(
                    object(), [0, 0, 0, 1], item_id, 6, 0, 5
                )
        open_eggs.assert_not_called()

    def test_fetch_item_from_store_waits_for_success_response(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        sock, uid = object(), [0, 0, 0, 1]
        with mock.patch.object(
            self.moer,
            "_send_tmf_request",
            return_value=self.response(1123),
        ) as send:
            self.moer._fetch_item_from_store(sock, uid, item_id, 6)
        send.assert_called_once_with(
            sock,
            uid,
            1123,
            struct.pack(">III", 0, item_id, 6),
        )

    def test_fetch_item_rejects_nonzero_result_code(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        with mock.patch.object(
            self.moer,
            "_send_tmf_request",
            return_value=self.response(1123, error=200160),
        ):
            with self.assertRaisesRegex(RuntimeError, "错误码200160"):
                self.moer._fetch_item_from_store(
                    object(), [0, 0, 0, 1], item_id, 6
                )

    def test_fetch_item_error_stops_before_opening_eggs(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        sock, uid = object(), [0, 0, 0, 1]
        with mock.patch.object(
            self.moer,
            "_send_tmf_request",
            return_value=self.response(1123, error=9),
        ), mock.patch.object(
            self.moer, "_send_pet_egg_packets"
        ) as open_eggs:
            with self.assertRaisesRegex(RuntimeError, "错误码9"):
                self.moer._open_stored_pet_eggs(
                    sock, uid, item_id, 6, 0, 6
                )
        open_eggs.assert_not_called()

    def test_fetches_only_current_batch_shortage_without_inventory_reads(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        sock, uid = object(), [0, 0, 0, 1]
        with mock.patch.object(self.moer, "_get_prop_store_info") as load_store, mock.patch.object(self.moer, "_get_prop_bag_info") as load_bag, mock.patch.object(self.moer, "_fetch_item_from_store") as fetch, mock.patch.object(self.moer, "_send_pet_egg_packets") as open_eggs:
            remaining = self.moer._open_stored_pet_eggs(
                sock, uid, item_id, 5, 2, 10
            )
        fetch.assert_called_once_with(sock, uid, item_id, 3)
        open_eggs.assert_called_once_with(sock, uid, item_id, 5)
        load_bag.assert_not_called()
        load_store.assert_not_called()
        self.assertEqual(remaining, (0, 7))

    def test_bag_eggs_are_used_without_fetching_storage(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        sock, uid = object(), [0, 0, 0, 1]
        with mock.patch.object(self.moer, "_fetch_item_from_store") as fetch, mock.patch.object(self.moer, "_send_pet_egg_packets") as open_eggs:
            remaining = self.moer._open_stored_pet_eggs(
                sock, uid, item_id, 6, 8, 9
            )
        fetch.assert_not_called()
        open_eggs.assert_called_once_with(sock, uid, item_id, 6)
        self.assertEqual(remaining, (2, 9))

    def test_collision_egg_store_request_uses_direction_one(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        sock = object()
        uid = [0, 0, 0, 1]
        with mock.patch.object(
            self.moer,
            "_send_tmf_request",
            return_value=self.response(1123),
        ) as send:
            self.moer._store_item_in_warehouse(sock, uid, item_id, 1)
        send.assert_called_once_with(
            sock,
            uid,
            1123,
            struct.pack(">III", 1, item_id, 1),
        )

    def test_storage_move_rejects_other_result_codes(self):
        item_id = self.moer._PET_EGG_ITEMS[0][0]
        with mock.patch.object(
            self.moer,
            "_send_tmf_request",
            return_value=self.response(1123, error=9),
        ):
            with self.assertRaisesRegex(RuntimeError, "错误码9"):
                self.moer._store_item_in_warehouse(
                    object(), [0, 0, 0, 1], item_id, 1
                )

    def test_hatch_upgrade_auto_allocates_free_points(self):
        backend = ProtocolBackend()
        backend._game_socket = object()
        backend._uid_bytes = [0, 0, 0, 1]
        pet = dict(make_pet(7), pet_id_bytes=bytes([0, 0, 0, 7]))
        with mock.patch.object(self.moer, "_get_bag_pet_by_id", return_value=pet), mock.patch.object(self.moer, "_get_exp_tree_experience") as load_experience, mock.patch.object(self.moer, "_send_pet_experience") as send, mock.patch.object(self.moer, "_auto_allocate_pet_attr_points") as auto:
            backend.add_hatch_experience(7, 28561)
        load_experience.assert_not_called()
        send.assert_called_once_with(backend._game_socket, backend._uid_bytes, pet["pet_id_bytes"], 28561)
        auto.assert_called_once_with(
            backend._game_socket, backend._uid_bytes, pet["pet_id_bytes"]
        )


if __name__ == "__main__":
    unittest.main()
