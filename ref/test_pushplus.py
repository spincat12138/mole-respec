import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from gui import build_wash_notification_metadata
from gui_qt import (
    build_hatch_notification_metadata,
    build_pet_prediction_notification_lines,
)
from pushplus import send_pushplus


class FakeResponse:
    def __init__(self, status=200, body='{"code":200}'):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body


class PushPlusTests(unittest.TestCase):
    def test_shared_pet_prediction_notification_includes_basis_and_1099(self):
        pet = {"attr_point_applied": 12, "grow_value": 100}
        ten_turn = SimpleNamespace(
            efforts=(101, 102, 103, 104, 105),
            battle=(201, 202, 203, 204, 205),
        )
        candidate = SimpleNamespace(
            base=(10, 20, 30, 40, 50),
            base_wave=(1, -2, 0, 3, -4),
            scenarios=(None, None, ten_turn),
        )
        prediction = SimpleNamespace(
            candidates=(candidate,), candidate_count=2
        )
        basis = object()
        with mock.patch("gui_qt.find_pet_basis", return_value=basis) as find, mock.patch(
            "gui_qt.default_prediction_points", return_value=(1, 2, 3, 4, 2)
        ) as points, mock.patch(
            "gui_qt.predict_pet", return_value=prediction
        ) as predict:
            lines = build_pet_prediction_notification_lines(
                pet, "测试宠物", "active"
            )
        find.assert_called_once_with("测试宠物", "active")
        points.assert_called_once_with(pet, 12)
        predict.assert_called_once_with(
            pet, basis, (1, 2, 3, 4, 2), 100
        )
        self.assertIn("**0转基数：**", lines[0])
        self.assertIn("体力 10（+1）", lines[0])
        self.assertIn("共 2 套候选", lines[0])
        self.assertIn("**10转99级预测：**", lines[1])
        self.assertIn("基础五项：体力 101", lines[1])
        self.assertIn("战斗面板：生命 201", lines[1])

    def test_hatch_notification_metadata_covers_success_and_end_fields(self):
        started_at = datetime(2026, 11, 29, 8, 9, 10, 123000)
        stopped_at = datetime(2026, 11, 29, 8, 10, 11, 456000)
        self.assertEqual(
            build_hatch_notification_metadata(
                "测试精灵蛋",
                600,
                18,
                13,
                "已达到预期并保留达标宠物",
                started_at,
                stopped_at,
                server=11,
                remaining_experience=12345,
            ),
            (
                "**服务器：** 11服",
                "**精灵蛋：** 测试精灵蛋",
                "**比较等级：** 0转13级",
                "**开蛋进度：** 18/600",
                "**开始时间：** 2026-11-29 08:09:10.123",
                "**停止时间：** 2026-11-29 08:10:11.456",
                "**结果：** 已达到预期并保留达标宠物",
                "**剩余经验：** 12345",
            ),
        )

    def test_notification_metadata_uses_shared_template(self):
        started_at = datetime(2026, 11, 25, 8, 9, 10, 123000, timezone(timedelta(hours=8)))
        stopped_at = datetime(2026, 11, 25, 8, 10, 11, 456000, timezone(timedelta(hours=8)))
        self.assertEqual(
            build_wash_notification_metadata(
                "小蓝",
                "水蓝鼠",
                12,
                "大丸子",
                34,
                started_at,
                stopped_at,
                False,
            ),
            (
                "**宠物昵称：** 小蓝",
                "**宠物类型：** 水蓝鼠",
                "**洗宠次数：** 12次",
                "**剩余道具：** 大丸子 34个",
                "**开始时间：** 2026-11-25 08:09:10.123",
                "**停止时间：** 2026-11-25 08:10:11.456",
                "**结果：** 未达到预期目标",
            ),
        )

    def test_notification_times_make_repeated_results_unique(self):
        started_at = datetime(2026, 11, 25, 8, 9, 10, 123000)
        first = build_wash_notification_metadata(
            "小蓝", "水蓝鼠", 12, "大丸子", 34, started_at, started_at, True
        )
        second = build_wash_notification_metadata(
            "小蓝",
            "水蓝鼠",
            12,
            "大丸子",
            34,
            started_at + timedelta(milliseconds=1),
            started_at + timedelta(milliseconds=1),
            True,
        )
        self.assertNotEqual(first, second)

    @mock.patch("pushplus.http.client.HTTPSConnection")
    def test_send_pushplus_posts_markdown_payload(self, connection_class):
        connection = connection_class.return_value
        connection.getresponse.return_value = FakeResponse()

        send_pushplus(" token ", "标题", "正文")

        connection.request.assert_called_once()
        method, path, payload, headers = connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/send"))
        self.assertIsInstance(payload, bytes)
        self.assertEqual(json.loads(payload.decode("utf-8")), {
            "token": "token",
            "title": "标题",
            "content": "正文",
            "channel": "qq",
            "option": "",
            "template": "markdown",
        })
        self.assertEqual(headers, {"Content-Type": "application/json; charset=utf-8"})
        connection.close.assert_called_once()

    @mock.patch("pushplus.http.client.HTTPSConnection")
    def test_send_pushplus_raises_for_api_failure(self, connection_class):
        connection = connection_class.return_value
        connection.getresponse.return_value = FakeResponse(
            body='{"code":400,"msg":"bad token"}'
        )

        with self.assertRaisesRegex(ConnectionError, "推送失败"):
            send_pushplus("token", "标题", "正文")


if __name__ == "__main__":
    unittest.main()
