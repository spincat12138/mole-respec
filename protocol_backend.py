"""Adapter between the GUI workflow and the protocol code in ref/moer.py."""

from __future__ import annotations

import hashlib
import importlib
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Mapping

from pet_respec import is_pet_washable


GIANT_ROCK_FRAGMENT_ID = 290011
EXPERIENCE_BOOK_ID = 350050
EXPERIENCE_PER_BOOK = 99999
MISC_ITEM_IDS = (GIANT_ROCK_FRAGMENT_ID, EXPERIENCE_BOOK_ID)
PET_NICKNAME_MAX_BYTES = 16
PET_SKILL_TRAINER_NPC_IDS = {1: 1201, 8: 1208}
PET_SKILL_TRAINING_LOCATION = (11206, 660, 399)
PET_SKILL_OPTIONS = (
    ("崩牙", 5103, 8),
    ("狂击", 5106, 8),
    ("破魂", 5501, 8),
    ("幻盾", 5703, 8),
    ("冥思", 6001, 8),
    ("追击", 5102, 8),
    ("护卫", 8501, 1),
    ("回击", 5704, 1),
    ("魔法防御", 5702, 1),
)
_PET_SKILL_LEVELS = {
    skill_id: level for _name, skill_id, level in PET_SKILL_OPTIONS
}


@dataclass(frozen=True)
class ExperienceMutation:
    consumed: int = 0
    added: int = 0
    books_used: int = 0

    def apply(self, current: int) -> int:
        if not isinstance(current, int) or isinstance(current, bool) or current < 0:
            raise ValueError("本地经验树经验必须是非负整数")
        updated = current + self.added - self.consumed
        if updated < 0:
            raise ValueError("本地经验树经验不足")
        return updated


def validate_pet_nickname(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("宠物昵称必须是字符串")
    nickname = name.strip()
    if not nickname:
        raise ValueError("宠物昵称不能为空")
    if any(not character.isprintable() for character in nickname):
        raise ValueError("宠物昵称不能包含控制字符")
    if len(nickname.encode("utf-8")) > PET_NICKNAME_MAX_BYTES:
        raise ValueError("宠物昵称不能超过16个UTF-8字节（中文通常最多5个字）")
    return nickname


class ProtocolBackend:
    def __init__(self) -> None:
        self._moer = self._load_moer()
        self._result_database_path = self._application_dir() / "pet_results.db"
        self._login_socket: socket.socket | None = None
        self._game_socket: socket.socket | None = None
        self._uid_bytes: list[int] | None = None
        self.server = 0
        self.uid = 0
        self.current_location: tuple[int, int, int, int] | None = None

    @staticmethod
    def _load_moer() -> ModuleType:
        ref_dir = Path(__file__).resolve().parent / "ref"
        if not ref_dir.exists():
            raise RuntimeError("缺少 ref 目录，无法加载协议实现")
        ref_path = str(ref_dir)
        if ref_path not in sys.path:
            sys.path.insert(0, ref_path)
        return importlib.import_module("moer")

    @staticmethod
    def _application_dir() -> Path:
        compiled = globals().get("__compiled__")
        if compiled is not None:
            containing_dir = getattr(compiled, "containing_dir", None)
            if containing_dir:
                return Path(containing_dir).resolve()
            return Path(sys.argv[0]).resolve().parent
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent

    @property
    def item_ids(self) -> tuple[int, ...]:
        return tuple(self._moer._XD_ITEM_IDS)

    @property
    def pet_egg_items(self) -> tuple[tuple[int, str], ...]:
        return tuple(self._moer._get_pet_egg_items())

    def pet_type_name(self, type_id: int) -> str:
        return self._moer._get_pet_name(type_id)

    def connect(self, uid: int, password: str, server: int) -> int:
        if self._game_socket is not None:
            raise RuntimeError("当前已有连接，请先断开")
        if uid <= 0:
            raise ValueError("米米号必须是正整数")
        if not password:
            raise ValueError("请输入密码")
        if server not in range(21):
            raise ValueError("服务器必须在 0 到 20 之间")

        # get_account() hashes the plain text once before login_taomi() hashes it again.
        account_password = hashlib.md5(password.encode("utf-8")).hexdigest()
        result = self._moer.login_taomi(
            uid,
            account_password,
            model=1,
            fwq=server,
            return_server=True,
            return_user_info=True,
        )
        if result is None:
            raise ConnectionError("登录失败，请检查账号、密码和服务器")
        login_socket, game_socket, uid_bytes, actual_server, user_info = result
        game_socket.settimeout(12)
        self._login_socket = login_socket
        self._game_socket = game_socket
        self._uid_bytes = uid_bytes
        self.server = actual_server
        self.uid = uid
        self.current_location = (
            int(user_info["map_id"]),
            int(user_info["map_type"]),
            int(user_info["pos_x"]),
            int(user_info["pos_y"]),
        )
        return actual_server

    def close(self) -> None:
        sockets = (self._game_socket, self._login_socket)
        self._game_socket = None
        self._login_socket = None
        self._uid_bytes = None
        self.server = 0
        self.uid = 0
        self.current_location = None
        for sock in sockets:
            if sock is None:
                continue
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def load_pets(self) -> list[dict[str, object]]:
        game_socket, uid_bytes = self._session()
        return self._moer._load_xd_pets(game_socket, uid_bytes)["pets"]

    def load_storage_pets(self) -> list[dict[str, object]]:
        game_socket, uid_bytes = self._session()
        return self._moer._get_pet_store(game_socket, uid_bytes)["pets"]

    def load_pet_info(self, pet_id: int) -> dict[str, object]:
        game_socket, uid_bytes = self._session()
        return self._moer._get_pet_info(game_socket, uid_bytes, int(pet_id))

    def move_pet_to_store(self, pet: Mapping[str, object]) -> None:
        game_socket, uid_bytes = self._session()
        self._moer._pet_back_store(game_socket, uid_bytes, pet)

    def move_pet_to_bag(self, pet: Mapping[str, object]) -> None:
        game_socket, uid_bytes = self._session()
        self._moer._pet_back_bag(game_socket, uid_bytes, pet)

    def release_pet(self, pet: Mapping[str, object]) -> None:
        game_socket, uid_bytes = self._session()
        self._moer._pet_release(game_socket, uid_bytes, pet)

    def change_pet_name(self, pet: Mapping[str, object], name: str) -> None:
        nickname = validate_pet_nickname(name)
        game_socket, uid_bytes = self._session()
        self._moer._pet_change_name(game_socket, uid_bytes, pet, nickname)

    def learn_pet_skills(
        self,
        pet_id: int,
        skill_ids: tuple[int, ...],
    ) -> tuple[dict[str, int], ...]:
        selected_ids = tuple(skill_ids)
        if not selected_ids:
            raise ValueError("请至少选择一个技能")
        if len(selected_ids) != len(set(selected_ids)):
            raise ValueError("不能重复选择同一个技能")
        unknown_ids = [
            skill_id for skill_id in selected_ids
            if skill_id not in _PET_SKILL_LEVELS
        ]
        if unknown_ids:
            raise ValueError(f"不支持的宠物技能ID：{unknown_ids[0]}")

        self._enter_map(*PET_SKILL_TRAINING_LOCATION)
        game_socket, uid_bytes = self._session()
        results = []
        for skill_id in selected_ids:
            skill_level = _PET_SKILL_LEVELS[skill_id]
            results.append(
                self._moer._learn_pet_skill(
                    game_socket,
                    uid_bytes,
                    int(pet_id),
                    skill_id,
                    skill_level,
                    PET_SKILL_TRAINER_NPC_IDS[skill_level],
                )
            )
        return tuple(results)

    def load_item_quantities(self) -> dict[int, int]:
        game_socket, uid_bytes = self._session()
        return self._moer._get_xd_item_quantities(game_socket, uid_bytes)

    def load_misc_item_quantities(self) -> dict[int, dict[str, int]]:
        game_socket, uid_bytes = self._session()
        bag_items, _ = self._moer._get_prop_bag_info(game_socket, uid_bytes)
        store_items, _ = self._moer._get_prop_store_info(game_socket, uid_bytes)
        tracked_ids = set(MISC_ITEM_IDS)
        tracked_ids.update(item_id for item_id, _name in self.pet_egg_items)
        quantities = {
            item_id: {"bag": 0, "store": 0}
            for item_id in tracked_ids
        }
        for location, items in (("bag", bag_items), ("store", store_items)):
            for item in items:
                item_id = int(item["item_id"])
                if item_id in quantities:
                    quantities[item_id][location] += int(item["quantity"])
        return quantities

    def exchange_big_pills(self, count: int) -> None:
        self._validate_positive_count(count)
        game_socket, uid_bytes = self._session()
        self._moer.exchangelb(game_socket, uid_bytes, 3, count)

    def use_experience_books(self, count: int) -> ExperienceMutation:
        self._validate_positive_count(count)
        game_socket, uid_bytes = self._session()
        self._moer.openbook(game_socket, uid_bytes, count)
        return ExperienceMutation(
            added=count * EXPERIENCE_PER_BOOK,
            books_used=count,
        )

    def load_exp_tree_experience(self) -> int:
        game_socket, uid_bytes = self._session()
        return int(self._moer._get_exp_tree_experience(game_socket, uid_bytes))

    def allocate_pet_experience(
        self,
        pet_id: int,
        experience: int,
        available_experience: int,
    ) -> ExperienceMutation:
        self._validate_positive_count(experience)
        game_socket, uid_bytes = self._session()
        self._moer._allocate_pet_experience(
            game_socket,
            uid_bytes,
            int(pet_id),
            experience,
            available_experience,
        )
        return ExperienceMutation(consumed=experience)

    def allocate_all_pet_experience(
        self,
        pet_id: int,
        available_experience: int,
    ) -> ExperienceMutation:
        game_socket, uid_bytes = self._session()
        consumed = int(
            self._moer._allocate_all_pet_experience(
                game_socket, uid_bytes, int(pet_id), available_experience
            )
        )
        return ExperienceMutation(consumed=consumed)

    def upgrade_pet_to_zero_99(
        self,
        pet_id: int,
        available_experience: int,
    ) -> ExperienceMutation:
        game_socket, uid_bytes = self._session()
        consumed = self._moer._upgrade_pet_to_zero_99(
            game_socket, uid_bytes, int(pet_id), available_experience
        )
        return ExperienceMutation(consumed=int(consumed))

    def upgrade_pet_to_ten_99(
        self,
        pet_id: int,
        available_experience: int,
    ) -> ExperienceMutation:
        game_socket, uid_bytes = self._session()
        consumed = self._moer._upgrade_pet_to_ten_99(
            game_socket, uid_bytes, int(pet_id), available_experience
        )
        return ExperienceMutation(consumed=int(consumed))

    def upgrade_pet_to_ten_99_with_books(
        self,
        pet_id: int,
        available_experience: int,
    ) -> ExperienceMutation:
        game_socket, uid_bytes = self._session()
        books_used, consumed = self._moer._upgrade_pet_to_ten_99_with_books(
            game_socket,
            uid_bytes,
            int(pet_id),
            available_experience,
        )
        return ExperienceMutation(
            consumed=int(consumed),
            added=int(books_used) * EXPERIENCE_PER_BOOK,
            books_used=int(books_used),
        )

    def open_pet_eggs(self, item_id: int, count: int) -> None:
        self._validate_positive_count(count)
        game_socket, uid_bytes = self._session()
        self._moer._open_pet_eggs(game_socket, uid_bytes, int(item_id), count)

    def teleport_to_map(self, map_id: int, x: int, y: int) -> None:
        self._enter_map(map_id, x, y)

    def open_stored_pet_eggs(
        self,
        item_id: int,
        count: int,
        bag_quantity: int,
        store_quantity: int,
    ) -> tuple[int, int]:
        game_socket, uid_bytes = self._session()
        return self._moer._open_stored_pet_eggs(
            game_socket,
            uid_bytes,
            item_id,
            count,
            bag_quantity,
            store_quantity,
        )

    def add_hatch_experience(self, pet_id: int, experience: int) -> None:
        self._validate_positive_count(experience)
        game_socket, uid_bytes = self._session()
        pet = self._moer._get_bag_pet_by_id(game_socket, uid_bytes, pet_id)
        if int(pet["level"]) != 1 or int(pet["reincarnation_degree"]) != 0:
            raise ValueError("开蛋升级只适用于0转1级宠物")
        self._moer._send_pet_experience(game_socket, uid_bytes, pet["pet_id_bytes"], experience)
        self._moer._auto_allocate_pet_attr_points(
            game_socket, uid_bytes, pet["pet_id_bytes"]
        )

    def collide_pets(self, first_id: int, second_id: int) -> None:
        game_socket, uid_bytes = self._session()
        self._moer._collide_pets(game_socket, uid_bytes, first_id, second_id)

    def load_bag_egg_quantities(self) -> dict[int, int]:
        game_socket, uid_bytes = self._session()
        return self._moer._get_bag_pet_egg_quantities(
            game_socket, uid_bytes
        )

    def store_item_in_warehouse(self, item_id: int, count: int) -> None:
        self._validate_positive_count(count)
        game_socket, uid_bytes = self._session()
        self._moer._store_item_in_warehouse(
            game_socket, uid_bytes, int(item_id), count
        )

    def record_hatch_result(self, pet: Mapping[str, object]) -> None:
        self._moer._record_pet_result(
            pet, "开蛋", self.uid, self.server,
            database_path=self._result_database_path,
        )

    def _enter_map(self, map_id: int, x: int, y: int) -> None:
        for value, label in ((map_id, "地图编号"), (x, "横坐标"), (y, "纵坐标")):
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value not in range(0x10000)
            ):
                raise ValueError(f"{label}必须是 0 到 65535 之间的整数")
        game_socket, uid_bytes = self._session()
        self._moer._enter_map(game_socket, uid_bytes, map_id, x, y)
        self.current_location = (map_id, 0, x, y)

    def reset_pet_attr_points(self, pet_id: int) -> dict[str, object]:
        game_socket, uid_bytes = self._session()
        return self._moer._reset_pet_attr_points(
            game_socket, uid_bytes, int(pet_id)
        )

    def allocate_pet_attr_points(
        self,
        pet_id: int,
        points: tuple[int, ...],
    ) -> dict[str, object]:
        game_socket, uid_bytes = self._session()
        return self._moer._allocate_pet_attr_points(
            game_socket, uid_bytes, int(pet_id), points
        )

    def wash_once(
        self,
        pet: Mapping[str, object],
        item_index: int,
        quantities: dict[int, int],
    ) -> None:
        if not is_pet_washable(pet):
            raise ValueError("只有0转宠物可以洗点")
        game_socket, uid_bytes = self._session()
        self._moer.eatwz(game_socket, uid_bytes, pet, item_index, quantities)

    def record_wash_result(
        self,
        pet: Mapping[str, object],
        item_index: int,
    ) -> None:
        if item_index not in range(len(self._moer._XD_ITEM_TYPES)):
            raise ValueError("未知洗点道具")
        self._moer._record_pet_result(
            pet,
            "洗宠",
            self.uid,
            self.server,
            self._moer._XD_ITEM_TYPES[item_index],
            database_path=self._result_database_path,
        )

    def _session(self) -> tuple[socket.socket, list[int]]:
        if self._game_socket is None or self._uid_bytes is None:
            raise RuntimeError("尚未连接游戏服务器")
        return self._game_socket, self._uid_bytes

    @staticmethod
    def _validate_positive_count(count: int) -> None:
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            raise ValueError("数量必须是正整数")
