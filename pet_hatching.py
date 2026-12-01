"""Bounded, six-pet hatching batches with verified preparation and cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Callable, Mapping, Protocol

from pet_prediction import PetBasis, PetPrediction, default_prediction_points, predict_pet
from pet_respec import is_target_reached


BATCH_SIZE = 6
LEVEL_5_EXPERIENCE = 625
LEVEL_13_EXPERIENCE = 28561
EXPERIENCE_PER_BOOK = 99999
EGG_SPECIES_ALIASES = {
    "白魅箱": "白魅鬼脸箱",
    "黑魅箱": "黑魅鬼脸箱",
    "卡西卡": "王冠卡西卡",
    "奇奇帕": "假面奇奇帕",
}


def egg_species_name(egg_name: str) -> str:
    """Return the pet species represented by an egg item name."""
    for suffix in ("精灵蛋", "精品蛋"):
        if egg_name.endswith(suffix):
            name = egg_name[:-len(suffix)]
            return EGG_SPECIES_ALIASES.get(name, name)
    raise ValueError("所选物品不是精灵蛋或精品蛋")


@dataclass(frozen=True)
class HatchConfig:
    item_id: int
    count: int
    target_slots: tuple[tuple[int, ...] | None, ...]
    auto_books: bool = False
    mode: str = "derived"
    auto_upgrade: bool = True
    compare_basis: bool = False
    basis_target_slots: tuple[tuple[float, ...] | None, ...] = ()

    @property
    def target_groups(self) -> tuple[tuple[int, ...], ...]:
        return tuple(group for group in self.target_slots if group is not None)

    @property
    def basis_target_groups(self) -> tuple[tuple[float, ...], ...]:
        if not self.compare_basis:
            return ()
        return tuple(group for group in self.basis_target_slots if group is not None)

    def validate(self) -> None:
        if type(self.item_id) is not int or self.item_id <= 0:
            raise ValueError("请选择有效的蛋编号")
        if type(self.count) is not int or not 0 < self.count <= 2147483646:
            raise ValueError("开蛋数量必须是正整数")
        if self.mode not in ("base", "derived"):
            raise ValueError("请选择基础五项或战斗面板")
        if len(self.target_slots) > 3:
            raise ValueError("最多只能启用三组候选条件")
        if not self.target_groups:
            raise ValueError("至少选择一组候选条件")
        for index, group in enumerate(self.target_slots, start=1):
            if group is None:
                continue
            if len(group) != 6:
                raise ValueError(f"候选 {index} 必须包含成长和五项共6个数值")
            if any(type(value) is not int or value < 0 for value in group):
                raise ValueError(f"候选 {index} 的期望数值必须是非负整数")
            if not any(group):
                raise ValueError(f"候选 {index} 至少填写一个大于 0 的期望数值")
        if len(self.basis_target_slots) > 3:
            raise ValueError("最多只能启用三组基数候选条件")
        for index, group in enumerate(self.basis_target_slots if self.compare_basis else (), 1):
            if group is None:
                continue
            if index > len(self.target_slots) or self.target_slots[index - 1] is None:
                raise ValueError(f"基数候选 {index} 必须先启用对应的属性候选 {index}")
            if len(group) != 5:
                raise ValueError(f"基数候选 {index} 必须包含五项变化量")
            if any(type(value) not in (int, float) or not isfinite(value) for value in group):
                raise ValueError(f"基数候选 {index} 的变化量必须是有限数值")


def matching_hatch_target_indices(
    pet: Mapping[str, object], config: HatchConfig
) -> tuple[int, ...]:
    matched = []
    for index, group in enumerate(config.target_slots):
        if group is None:
            continue
        growth_target, *targets = group
        if growth_target and int(pet["grow_value"]) < growth_target:
            continue
        if is_target_reached(pet, 3, config.mode, tuple(targets)):
            matched.append(index)
    return tuple(matched)


def is_basis_target_reached(
    changes: tuple[float, ...], groups: tuple[tuple[float, ...], ...]
) -> bool:
    return any(
        all(
            target == 0 or (change <= target if index in (2, 4) else change >= target)
            for index, (change, target) in enumerate(zip(changes, group))
        )
        for group in groups
    )


@dataclass(frozen=True)
class HatchProgress:
    opened: int
    message: str
    level_one: tuple[Mapping[str, object], ...] = ()
    level_thirteen: tuple[Mapping[str, object], ...] = ()
    reached_ids: tuple[int, ...] = ()
    completed: int = 0
    comparison_level: int = 13
    kept_prediction: PetPrediction | None = None


@dataclass(frozen=True)
class HatchResult:
    reason: str
    opened: int
    reached_ids: tuple[int, ...] = ()
    remaining_experience: int | None = None
    remaining_bag_eggs: int = 0
    remaining_store_eggs: int = 0


class HatchBackend(Protocol):
    def load_pets(self) -> list[dict[str, object]]: ...
    def load_storage_pets(self) -> list[dict[str, object]]: ...
    def move_pet_to_store(self, pet: Mapping[str, object]) -> None: ...
    def load_exp_tree_experience(self) -> int: ...
    def use_experience_books(self, count: int) -> None: ...
    def open_stored_pet_eggs(
        self,
        item_id: int,
        count: int,
        bag_quantity: int,
        store_quantity: int,
    ) -> tuple[int, int]: ...
    def add_hatch_experience(self, pet_id: int, experience: int) -> None: ...
    def collide_pets(self, first_id: int, second_id: int) -> None: ...
    def load_bag_egg_quantities(self) -> dict[int, int]: ...
    def store_item_in_warehouse(self, item_id: int, count: int) -> None: ...
    def record_hatch_result(self, pet: Mapping[str, object]) -> None: ...


class HatchRunner:
    def __init__(
        self,
        backend: HatchBackend,
        remaining_experience: int | None = None,
        egg_quantities: Mapping[str, int] | None = None,
        *,
        basis: PetBasis | None = None,
    ) -> None:
        self.backend = backend
        self.basis = basis
        self.remaining_experience = remaining_experience
        quantities = egg_quantities or {}
        self.remaining_bag_eggs = quantities.get("bag", 0)
        self.remaining_store_eggs = quantities.get("store", 0)
        self.stored_egg_rewards: dict[int, int] = {}

    def _result(
        self,
        reason: str,
        opened: int,
        reached_ids: tuple[int, ...] = (),
    ) -> HatchResult:
        return HatchResult(
            reason,
            opened,
            reached_ids,
            self.remaining_experience,
            self.remaining_bag_eggs,
            self.remaining_store_eggs,
        )

    def run(
        self,
        config: HatchConfig,
        should_stop: Callable[[], bool],
        on_progress: Callable[[HatchProgress], None],
    ) -> HatchResult:
        config.validate()
        if config.basis_target_groups and self.basis is None:
            raise ValueError("启用基数比较时必须提供对应宠物和服务器的原始基数")
        self._validate_egg_inventory(config.count)
        opened = completed = 0
        one: tuple[Mapping[str, object], ...] = ()
        thirteen: tuple[Mapping[str, object], ...] = ()
        comparison_level = 13 if config.auto_upgrade else 1
        kept_prediction: PetPrediction | None = None

        def report(message: str, reached: tuple[int, ...] = ()) -> None:
            on_progress(
                HatchProgress(
                    opened,
                    message,
                    one,
                    thirteen,
                    reached,
                    completed,
                    comparison_level,
                    kept_prediction,
                )
            )

        if should_stop():
            return self._result("stopped", opened)
        report("准备：将背包宠物全部存入仓库")
        original = self.backend.load_pets()
        self._store_pets(original, should_stop)
        if should_stop():
            return self._result("stopped", opened)
        if self.backend.load_pets():
            raise RuntimeError("宠物未全部存入仓库，已停止开蛋")
        if original:
            stored_ids = {int(pet["pet_id"]) for pet in self.backend.load_storage_pets()}
            if not all(int(pet["pet_id"]) in stored_ids for pet in original):
                raise RuntimeError("仓库未确认收到原背包宠物，已停止开蛋")
        if config.auto_upgrade:
            report("读取经验树并按本次开蛋总数准备13级升级经验")
        else:
            report("读取经验树并按本次开蛋总数准备5级碰蛋经验")
        self._prepare_experience(config)

        while opened < config.count:
            if should_stop():
                return self._result("stopped", opened)
            one = thirteen = ()
            batch_size = min(BATCH_SIZE, config.count - opened)
            report(f"准备第 {opened // BATCH_SIZE + 1} 批（{batch_size}只）")
            if should_stop():
                return self._result("stopped", opened)
            if self.backend.load_pets():
                raise RuntimeError("背包出现非本批宠物，已停止开蛋")
            report(f"准备开启{batch_size}个蛋")
            (
                self.remaining_bag_eggs,
                self.remaining_store_eggs,
            ) = self.backend.open_stored_pet_eggs(
                config.item_id,
                batch_size,
                self.remaining_bag_eggs,
                self.remaining_store_eggs,
            )
            opened += batch_size
            report(f"{batch_size}个蛋已开启，正在读取1级数据")
            pets = self.backend.load_pets()
            one = self._validate_batch(pets, 1, expected_count=batch_size)
            for pet in one:
                self.backend.record_hatch_result(pet)
            report(f"已读取{batch_size}只宠物的1级数据")
            comparison_pets = one
            if config.auto_upgrade:
                upgraded = self._upgrade_pets(
                    one,
                    LEVEL_13_EXPERIENCE,
                    13,
                    should_stop,
                    report,
                )
                if upgraded is None:
                    return self._result("stopped", opened)
                thirteen = upgraded
                comparison_pets = thirteen
                report(f"已读取{batch_size}只宠物的13级数据")
            else:
                report(f"正在比较{batch_size}只宠物的1级数据")
            kept, kept_prediction = self._find_target(
                comparison_pets, config, should_stop, report
            )
            if should_stop():
                return self._result("stopped", opened)
            if kept is not None:
                kept_id = int(kept["pet_id"])
                remaining = tuple(
                    pet
                    for pet in comparison_pets
                    if int(pet["pet_id"]) != kept_id
                )
                collision_pets = remaining
                if not config.auto_upgrade:
                    upgraded = self._upgrade_pets(
                        remaining,
                        LEVEL_5_EXPERIENCE,
                        5,
                        lambda: False,
                        lambda message: report(message, (kept_id,)),
                    )
                    if upgraded is None:
                        raise RuntimeError("达标后的5级碰蛋准备被意外中断")
                    collision_pets = upgraded
                report(
                    f"开蛋成功，{kept['nick']}达到预期；正在处理其余宠物",
                    (kept_id,),
                )
                pair_count = self._store_and_collide(
                    collision_pets,
                    {kept_id},
                    config.item_id,
                    lambda: False,
                    lambda message: report(message, (kept_id,)),
                )
                completed = opened
                if not remaining:
                    cleanup = "没有其他宠物需要处理"
                elif len(remaining) % 2:
                    cleanup = (
                        f"其余宠物已完成{pair_count}次碰蛋，"
                        "多出的1只已放入仓库"
                    )
                else:
                    cleanup = f"其余宠物已完成{pair_count}次碰蛋"
                report(
                    f"开蛋成功，已保留{kept['nick']}；{cleanup}",
                    (kept_id,),
                )
                return self._result("target", opened, (kept_id,))
            report("整批未达标，将本批宠物存入仓库后两两碰蛋")
            if should_stop():
                return self._result("stopped", opened)
            collision_pets = comparison_pets
            if not config.auto_upgrade:
                upgraded = self._upgrade_pets(
                    comparison_pets,
                    LEVEL_5_EXPERIENCE,
                    5,
                    should_stop,
                    report,
                )
                if upgraded is None:
                    return self._result("stopped", opened)
                collision_pets = upgraded
            pair_count = self._store_and_collide(
                collision_pets, set(), config.item_id, should_stop, report
            )
            if pair_count is None:
                return self._result("stopped", opened)
            completed = opened
            if batch_size % 2:
                report(
                    f"本批{pair_count}次碰蛋已完成，"
                    "多出的1只宠物已保留在仓库"
                )
            else:
                report(f"本批{pair_count}次碰蛋已完成")
        return self._result("limit", opened)

    def _find_target(
        self,
        pets: tuple[Mapping[str, object], ...],
        config: HatchConfig,
        should_stop: Callable[[], bool],
        report: Callable[[str], None],
    ) -> tuple[Mapping[str, object] | None, PetPrediction | None]:
        for pet in pets:
            if should_stop():
                return None, None
            matched = matching_hatch_target_indices(pet, config)
            if not matched:
                continue
            if not config.compare_basis:
                return pet, None
            groups = tuple(
                config.basis_target_slots[index]
                if index < len(config.basis_target_slots) else None
                for index in matched
            )
            if any(group is None for group in groups):
                return pet, None
            assert self.basis is not None
            report(f"{pet['nick']}属性达标，正在比较基数变化量")
            try:
                points = default_prediction_points(pet, int(pet["attr_point_applied"]))
                prediction = predict_pet(pet, self.basis, points, int(pet["grow_value"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{pet['nick']}基数预测失败，已停止并保留当前宠物：{exc}") from exc
            if is_basis_target_reached(prediction.candidates[0].base_wave, groups):
                return pet, prediction
            report(f"{pet['nick']}基数变化量未达标，继续筛选本批宠物")
        return None, None

    def _validate_egg_inventory(self, required: int) -> None:
        quantities = (self.remaining_bag_eggs, self.remaining_store_eggs)
        if any(type(value) is not int or value < 0 for value in quantities):
            raise ValueError("本地精灵蛋数量无效，请刷新后重试")
        available = sum(quantities)
        if available < required:
            raise ValueError(
                f"精灵蛋数量不足：需要{required}，背包"
                f"{self.remaining_bag_eggs}，仓库{self.remaining_store_eggs}，"
                f"合计{available}"
            )

    def _prepare_experience(self, config: HatchConfig) -> None:
        experience_per_pet = (
            LEVEL_13_EXPERIENCE if config.auto_upgrade else LEVEL_5_EXPERIENCE
        )
        required = config.count * experience_per_pet
        available = self.backend.load_exp_tree_experience()
        self.remaining_experience = available
        if available >= required:
            return
        if not config.auto_books:
            raise ValueError(
                f"经验树经验不足：本次开蛋需要 {required}，"
                f"剩余 {available}；可勾选自动使用经验书"
            )
        book_count = (
            required - available + EXPERIENCE_PER_BOOK - 1
        ) // EXPERIENCE_PER_BOOK
        try:
            self.backend.use_experience_books(book_count)
        except Exception:
            self.remaining_experience = None
            raise
        self.remaining_experience += book_count * EXPERIENCE_PER_BOOK

    def _upgrade_pets(
        self,
        pets: tuple[Mapping[str, object], ...],
        experience: int,
        target_level: int,
        should_stop: Callable[[], bool],
        report: Callable[[str], None],
    ) -> tuple[Mapping[str, object], ...] | None:
        if not pets:
            return ()
        for pet in pets:
            if should_stop():
                return None
            if self.remaining_experience is None or self.remaining_experience < experience:
                raise RuntimeError("本地经验账本不足，已停止开蛋")
            report(f"正在将 {pet['nick']} 升至{target_level}级")
            try:
                self.backend.add_hatch_experience(int(pet["pet_id"]), experience)
            except Exception:
                self.remaining_experience = None
                raise
            self.remaining_experience -= experience
        refreshed = {
            int(pet["pet_id"]): pet for pet in self.backend.load_pets()
        }
        upgraded = []
        for pet in pets:
            pet_id = int(pet["pet_id"])
            current = refreshed.get(pet_id)
            if current is None:
                raise RuntimeError("升级前后宠物ID不一致，已停止")
            if (
                int(current["level"]) != target_level
                or int(current["reincarnation_degree"]) != 0
            ):
                raise RuntimeError(
                    f"本批宠物未全部达到0转{target_level}级，已停止"
                )
            upgraded.append(dict(current))
        return tuple(upgraded)

    def _store_and_collide(
        self,
        pets: tuple[Mapping[str, object], ...],
        expected_bag_ids: set[int],
        egg_item_id: int,
        should_stop: Callable[[], bool],
        report: Callable[[str], None],
    ) -> int | None:
        self._store_pets(pets, should_stop)
        if should_stop():
            return None
        bag_ids = {int(pet["pet_id"]) for pet in self.backend.load_pets()}
        if bag_ids != expected_bag_ids:
            raise RuntimeError("待处理宠物未全部存入仓库，已停止碰蛋")
        stored_ids = {
            int(pet["pet_id"]) for pet in self.backend.load_storage_pets()
        }
        if not all(int(pet["pet_id"]) in stored_ids for pet in pets):
            raise RuntimeError("仓库缺少待处理宠物，已停止碰蛋")
        pair_count = len(pets) // 2
        bag_egg_quantities = self.backend.load_bag_egg_quantities()
        for index in range(0, pair_count * 2, 2):
            if should_stop():
                return None
            report(f"正在进行第 {index // 2 + 1}/{pair_count} 次碰蛋")
            self.backend.collide_pets(
                int(pets[index]["pet_id"]),
                int(pets[index + 1]["pet_id"]),
            )
            updated_quantities = self.backend.load_bag_egg_quantities()
            rewards = {
                item_id: quantity - bag_egg_quantities.get(item_id, 0)
                for item_id, quantity in updated_quantities.items()
                if quantity > bag_egg_quantities.get(item_id, 0)
            }
            if not rewards:
                raise RuntimeError(
                    "碰蛋后未检测到新增精灵蛋，已停止，请刷新检查"
                )
            reward_count = 0
            for item_id, quantity in rewards.items():
                self.backend.store_item_in_warehouse(item_id, quantity)
                self.stored_egg_rewards[item_id] = (
                    self.stored_egg_rewards.get(item_id, 0) + quantity
                )
                if item_id == egg_item_id:
                    self.remaining_store_eggs += quantity
                reward_count += quantity
            report(
                f"第 {index // 2 + 1}/{pair_count} 次碰蛋完成，"
                f"获得的{reward_count}个蛋已存入仓库"
            )
        return pair_count

    def _store_pets(self, pets, should_stop: Callable[[], bool]) -> None:
        for pet in pets:
            if should_stop():
                return
            self.backend.move_pet_to_store(pet)

    @staticmethod
    def _validate_batch(
        pets,
        level: int,
        original=(),
        expected_count: int = BATCH_SIZE,
    ) -> tuple[Mapping[str, object], ...]:
        by_id = {int(pet["pet_id"]): pet for pet in pets}
        if len(pets) != expected_count or len(by_id) != expected_count:
            raise RuntimeError(
                f"背包宠物数量不是本批预期的{expected_count}只，"
                "已停止；请刷新检查"
            )
        if any(int(pet["level"]) != level or int(pet["reincarnation_degree"]) != 0 for pet in pets):
            raise RuntimeError(f"本批宠物未全部达到0转{level}级，已停止")
        if original:
            if set(by_id) != {int(pet["pet_id"]) for pet in original}:
                raise RuntimeError("升级前后宠物ID不一致，已停止")
            pets = [by_id[int(pet["pet_id"])] for pet in original]
        return tuple(dict(pet) for pet in pets)
