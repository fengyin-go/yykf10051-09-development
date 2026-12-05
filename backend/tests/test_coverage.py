"""覆盖核算业务测试：按有效覆盖识别缺段、补测续接与评级签字。"""
from __future__ import annotations

import pytest

from app.services import SERVICES
from app.store import store


@pytest.fixture
def services():
    import app.services as services_module
    return services_module.SERVICES


@pytest.fixture
def k7(services):
    segment = services["segment"]
    segment.create_entry({
        "路段编号": "K7", "起点桩号": "K7+000", "终点桩号": "K7+400",
        "车道数量": 2, "负责人": "甲",
    })


def add(services, values):
    entry, missing = services["roughness"].create_entry(values)
    assert entry is not None, missing
    return entry


def confirm(services, entry, action="平整确认"):
    result, message = services["roughness"].run_action(entry["id"], action)
    assert result is not None, message
    return result


class TestCoverage:
    def test_overlap_counts_once_and_gap_is_reported(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        b = add(services, {
            "测量编号": "B", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+100", "终点桩号": "K7+300", "IRI值": "2.2",
        })
        confirm(services, a)
        confirm(services, b)
        report = services["roughness"].coverage("K7", "东行")
        # 200 + 200 米，重叠 100 米只算一次。
        assert report["有效覆盖长度"] == 300
        assert report["缺口长度"] == 100
        assert report["缺口区间"][0]["起点"] == "K7+300"
        assert report["缺口区间"][0]["终点"] == "K7+400"
        assert report["连续覆盖"] is False
        assert report["can_sign"] is False

    def test_directions_are_separate(self, services, k7):
        for name, start, end in (
            ("A", "K7+000", "K7+200"),
            ("B", "K7+100", "K7+300"),
        ):
            entry = add(services, {
                "测量编号": name, "路段编号": "K7", "方向": "东行",
                "起点桩号": start, "终点桩号": end, "IRI值": "2.1",
            })
            confirm(services, entry)
        west = add(services, {
            "测量编号": "W", "路段编号": "K7", "方向": "西行",
            "起点桩号": "K7+000", "终点桩号": "K7+300", "IRI值": "2.4",
        })
        confirm(services, west)
        # 西行登记相同缺口，东行缺口仍按自己的方向核算。
        assert services["roughness"].coverage("K7", "东行")["缺口长度"] == 100
        assert services["roughness"].coverage("K7", "西行")["缺口长度"] == 100
        assert services["roughness"].coverage("K7", "西行")["有效覆盖长度"] == 300

    def test_unconfirmed_readings_do_not_cover(self, services, k7):
        add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+400", "IRI值": "2.1",
        })
        report = services["roughness"].coverage("K7", "东行")
        assert report["有效覆盖长度"] == 0
        assert report["缺口长度"] == 400

    def test_withdraw_later_original_keeps_retest_evidence(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        b = add(services, {
            "测量编号": "B", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+100", "终点桩号": "K7+300", "IRI值": "2.2",
        })
        confirm(services, a)
        confirm(services, b)
        s1 = add(services, {
            "测量编号": "S1", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+300", "终点桩号": "K7+400", "IRI值": "2.4",
            "测量性质": "补测", "关联原测编号": "B",
        })
        confirm(services, s1, "补测确认")
        assert services["roughness"].coverage("K7", "东行")["有效覆盖长度"] == 400
        receipt = services["roughness"].receipt_for("K7", "东行")
        assert receipt["回执状态"] == "已生效"
        assert receipt["复测覆盖长度"] == 100

        services["roughness"].run_action(b["id"], "撤回记录")
        report = services["roughness"].coverage("K7", "东行")
        # 400 米里撤回 B 后剩 200 米（A）＋100 米（S1），中间 100 米缺口不能被误算完成。
        assert report["有效覆盖长度"] == 300
        assert report["缺口长度"] == 100
        assert report["缺口区间"][0]["起点"] == "K7+200"
        assert report["缺口区间"][0]["终点"] == "K7+300"
        # 回执不被删除，复测证明仍在，但标记待补齐。
        still = services["roughness"].receipt_for("K7", "东行")
        assert still["回执编号"] == receipt["回执编号"]
        assert still["复测覆盖长度"] == 100
        assert still["回执状态"] == "待补齐"
        assert still["签发记录"]
        # 撤回的原测可单独追溯。
        assert report["撤回测量"][0]["测量编号"] == "B"
        assert report["撤回测量"][0]["撤回前状态"] == "已确认"

    def test_plan_links_effective_and_supplement_and_keeps_gap_entry(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        confirm(services, a)
        plan = next(
            row for row in store.rows("roughness")
            if row.get("测量性质") == "测量计划"
        )
        assert "A" in plan["既有有效测段"]
        assert plan["覆盖状态"] == "缺段"
        assert plan["缺口原因"]
        assert plan["补测入口"]["建议起点桩号"] == "K7+200"

    def test_pending_review_lists_gap_and_entry(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        confirm(services, a)
        items, total = services["survey_review"].list_entries(size=100)
        assert total == 1
        item = items[0]
        assert item["缺口长度"] == 200
        assert item["缺口原因"]
        assert item["补测入口"]["建议起点桩号"] == "K7+200"
        assert item["可签字"] is False


class TestGradeSignoff:
    def test_grade_needs_receipt_and_full_coverage(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        b = add(services, {
            "测量编号": "B", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+100", "终点桩号": "K7+300", "IRI值": "2.2",
        })
        confirm(services, a)
        confirm(services, b)
        grade = services["grade"].create_entry({
            "评级编号": "G1", "路段编号": "K7", "方向": "东行",
            "评定等级": "A", "评定日期": "2026-12-05",
        })[0]
        result, message = services["grade"].run_action(grade["id"], "评级确认")
        assert result is None
        assert "缺口" in message or "连续覆盖" in message
        assert grade["待复核"] is True

        # 续派补测入口，但不改变评级结论。
        dispatched, note = services["grade"].run_action(grade["id"], "补测续派")
        assert dispatched is not None
        assert dispatched["补测入口"]["缺口区间"][0]["起点"] == "K7+300"

        # 也可退回旧计划重新确认。
        returned, _ = services["grade"].run_action(grade["id"], "退回旧计划")
        assert returned is not None
        assert returned["status"] == "草稿"

        s1 = add(services, {
            "测量编号": "S1", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+300", "终点桩号": "K7+400", "IRI值": "2.4",
            "测量性质": "补测", "关联原测编号": "B",
        })
        confirm(services, s1, "补测确认")
        signed, message = services["grade"].run_action(grade["id"], "评级确认")
        assert signed is not None, message
        assert signed["status"] == "已确认"
        assert signed["有效覆盖长度"] == 400
        assert signed["连续覆盖"] is True
        assert signed["补测回执编号"]

    def test_withdraw_middle_100_blocks_signoff_until_remaining_gap_filled(self, services, k7):
        a = add(services, {
            "测量编号": "A", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+000", "终点桩号": "K7+200", "IRI值": "2.1",
        })
        b = add(services, {
            "测量编号": "B", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+100", "终点桩号": "K7+300", "IRI值": "2.2",
        })
        confirm(services, a)
        confirm(services, b)
        s1 = add(services, {
            "测量编号": "S1", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+300", "终点桩号": "K7+400", "IRI值": "2.4",
            "测量性质": "补测", "关联原测编号": "B",
        })
        confirm(services, s1, "补测确认")

        services["roughness"].run_action(b["id"], "撤回记录")
        report = services["roughness"].coverage("K7", "东行")
        assert report["有效覆盖长度"] == 300
        assert report["缺口长度"] == 100

        grade = services["grade"].create_entry({
            "评级编号": "G1", "路段编号": "K7", "方向": "东行",
            "评定等级": "A", "评定日期": "2026-12-05",
        })[0]
        result, message = services["grade"].run_action(grade["id"], "评级确认")
        assert result is None
        assert "100" in message

        # 按本次办理续派剩余的 100 米缺口。
        leftover = add(services, {
            "测量编号": "S2", "路段编号": "K7", "方向": "东行",
            "起点桩号": "K7+200", "终点桩号": "K7+300", "IRI值": "2.5",
            "测量性质": "补测", "关联原测编号": "B",
        })
        confirm(services, leftover, "补测确认")
        assert services["roughness"].coverage("K7", "东行")["有效覆盖长度"] == 400
        signed, message = services["grade"].run_action(grade["id"], "评级确认")
        assert signed is not None, message
        assert signed["status"] == "已确认"


class TestChainage:
    def test_parse_and_merge(self):
        from app.services.chainage import format_chainage, merge_intervals, parse_chainage

        assert parse_chainage("K7+000") == (7000.0, "K")
        assert parse_chainage("7+100") == (7100.0, "")
        assert parse_chainage("K7+050.5") == (7050.5, "K")
        assert format_chainage(7400) == "K7+400"
        assert merge_intervals([(0, 200), (100, 300)]) == [(0, 300)]
        assert merge_intervals([(0, 200), (300, 400)]) == [(0, 200), (300, 400)]
