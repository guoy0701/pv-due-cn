import csv
import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pv_due as pd  # noqa: E402

D = dt.date(2026, 12, 11)
ROOT = os.path.join(os.path.dirname(__file__), "..")


def row(**kw):
    r = {k: "" for k in pd.COLUMNS}
    r.update(kw)
    return r


def levels(res_dict):
    return [d["级别"] for d in res_dict["发现"]]


class DateTest(unittest.TestCase):
    def test_month_precision_is_month_end(self):
        self.assertEqual(pd.parse_date("2022-05")[0], dt.date(2022, 5, 31))
        self.assertEqual(pd.parse_date("2022-02")[0], dt.date(2022, 2, 28))
        self.assertEqual(pd.parse_date("2024-02")[0], dt.date(2024, 2, 29))

    def test_add_years_leap(self):
        self.assertEqual(pd.add_years(dt.date(2024, 2, 29), 1), dt.date(2025, 2, 28))
        self.assertEqual(pd.add_years(dt.date(2020, 3, 10), 6), dt.date(2026, 3, 10))

    def test_add_months(self):
        self.assertEqual(pd.add_months(dt.date(2026, 9, 1), 6), dt.date(2027, 3, 1))
        self.assertEqual(pd.add_months(dt.date(2026, 9, 30), 1), dt.date(2026, 10, 30))


class R1RegisterTest(unittest.TestCase):
    def test_fixed_no_register_stops(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号=""), D)
        self.assertEqual(r["级别"], "停用")
        self.assertIn("R1", [d["规则"] for d in r["发现"]])
        self.assertTrue(any("固定式压力容器未办使用登记" in d["文字"] for d in r["发现"]))

    def test_simple_vessel_only_notice(self):
        r = pd.check_row(row(类型="简单压力容器", 编号="a", 投用日期="2024-02-15", 设计使用年限="20"), D)
        self.assertNotIn("停用", levels(r))
        self.assertTrue(any("不需要办使用登记" in d["文字"] for d in r["发现"]))


class R2FirstInspectionTest(unittest.TestCase):
    def test_metal_first_in_3_years(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号="x",
                             上次定检日期="", 首检延期批准=""), D)
        self.assertEqual(r["定检截止"], "2027-02-15")

    def test_nonmetal_first_in_1_year(self):
        r = pd.check_row(row(类型="固定式", 材质="非金属", 编号="a", 投用日期="2024-02-15",
                             使用登记证号="x"), D)
        self.assertEqual(r["定检截止"], "2025-02-15")
        self.assertEqual(r["级别"], "停用")  # 已超期

    def test_postponed_adds_one_year(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2023-06-01", 使用登记证号="x",
                             首检延期批准="是"), D)
        self.assertEqual(r["定检截止"], "2027-06-01")
        self.assertTrue(any("延期最长 1 年，须安全管理负责人书面批准" in d["文字"] for d in r["发现"]))


class R3NextInspectionTest(unittest.TestCase):
    def base(self, **kw):
        r = {"类型": "固定式", "编号": "a", "使用登记证号": "x", "投用日期": "2015-01-01"}
        r.update(kw)
        return pd.check_row(row(**r), D)

    def test_grade12_plus6(self):
        self.assertEqual(self.base(上次定检日期="2021-05-01", 安全状况等级="2")["定检截止"], "2027-05-01")
        self.assertEqual(self.base(上次定检日期="2021-05-01", 安全状况等级="1")["定检截止"], "2027-05-01")

    def test_grade3_plus3(self):
        r = self.base(上次定检日期="2024-05-01", 安全状况等级="3")
        self.assertEqual(r["定检截止"], "2027-05-01")
        self.assertTrue(any("按最短 3 年估" in d["文字"] for d in r["发现"]))

    def test_nonmetal_grades(self):
        self.assertEqual(self.base(材质="非金属", 上次定检日期="2023-05-01", 安全状况等级="1")["定检截止"], "2026-05-01")
        self.assertEqual(self.base(材质="非金属", 上次定检日期="2024-06-01", 安全状况等级="2")["定检截止"], "2026-06-01")

    def test_grade5_stops(self):
        r = self.base(上次定检日期="2024-05-01", 安全状况等级="5")
        self.assertEqual(r["级别"], "停用")
        self.assertTrue(any("5 级应对缺陷处理" in d["文字"] for d in r["发现"]))

    def test_grade_empty_guess_3_with_check(self):
        r = self.base(上次定检日期="2024-05-01", 安全状况等级="")
        self.assertEqual(r["定检截止"], "2027-05-01")
        self.assertIn("核对", levels(r))

    def test_report_date_over_general_period(self):
        r = self.base(上次定检日期="2021-01-01", 下次定检日期="2028-01-01", 安全状况等级="2")
        self.assertEqual(r["定检截止"], "2028-01-01")
        self.assertTrue(any("超出 8.1.6 一般周期" in d["文字"] for d in r["发现"]))

    def test_report_date_within_period_ok(self):
        r = self.base(上次定检日期="2023-03-10", 下次定检日期="2029-03-09", 安全状况等级="2")
        self.assertFalse(any("超出 8.1.6 一般周期" in d["文字"] for d in r["发现"]))


class R4MonitorTest(unittest.TestCase):
    def test_monitor_3year_cap_overdue(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2019-01-01",
                             上次定检日期="2023-06-01", 安全状况等级="4", 监控使用起始="",
                             安全阀上次校验="2026-06-01", 压力表上次检定="2026-09-01",
                             上次年度检查="2026-05-01"), D)
        self.assertEqual(r["级别"], "停用")
        self.assertTrue(any("累计不超过3年" in d["文字"] for d in r["发现"]))

    def test_monitor_within_cap(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2019-01-01",
                             设计使用年限="30", 上次定检日期="2024-06-01", 安全状况等级="4",
                             监控使用起始="2024-07-01", 安全阀上次校验="2026-06-01",
                             压力表上次检定="2026-09-01", 上次年度检查="2026-05-01"), D)
        # 上限 = 监控起始+3年 = 2027-07-01，还没到
        self.assertEqual(r["定检截止"], "2027-07-01")
        self.assertEqual([d["级别"] for d in r["发现"] if d["规则"] == "R4"], ["提示"])
        self.assertNotIn("停用", [d["级别"] for d in r["发现"]])

    def test_monitor_cap_text_and_report_date_capped(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2019-01-01",
                             设计使用年限="30", 上次定检日期="2025-03-01", 安全状况等级="4",
                             下次定检日期="2029-03-01", 安全阀上次校验="2026-06-01",
                             压力表上次检定="2026-09-01", 上次年度检查="2026-05-01"), D)
        # 报告写 2029，但 4 级监控使用累计 3 年上限是 2028-03-01
        self.assertEqual(r["定检截止"], "2028-03-01")
        self.assertTrue(any("自2025-03-01起" in d["文字"] for d in r["发现"] if d["规则"] == "R4"))


class R5DueBandsTest(unittest.TestCase):
    def run_due(self, last):
        return pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2015-01-01",
                                上次定检日期=last, 安全状况等级="2", 上次年度检查="2026-05-01",
                                安全阀上次校验="2026-06-01", 压力表上次检定="2026-09-01"), D)

    def test_overdue(self):
        self.assertEqual(self.run_due("2020-01-01")["级别"], "停用")

    def test_within30(self):
        r = self.run_due("2020-12-20")   # +6y = 2026-12-20
        self.assertEqual(r["级别"], "30天内到期")
        self.assertTrue(any("届满 1 个月前" in d["文字"] for d in r["发现"]))

    def test_within90(self):
        r = self.run_due("2021-02-15")   # +6y = 2027-02-15
        self.assertEqual(r["级别"], "90天内到期")

    def test_no_issue_bands(self):
        r = self.run_due("2022-01-01")   # 定检 2028-01-01
        self.assertEqual([d["级别"] for d in r["发现"] if d["规则"] == "R5"], [])
        self.assertNotIn(r["级别"], ("停用", "整改", "30天内到期", "90天内到期"))


class R6LifeTest(unittest.TestCase):
    def test_default_20_years(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2005-04-01",
                             上次定检日期="2024-01-01", 安全状况等级="2", 下次定检日期="2030-01-01"), D)
        self.assertEqual(r["级别"], "停用")
        self.assertTrue(any("未规定年限按 20 年视为到期" in d["文字"] for d in r["发现"]))
        self.assertTrue(any("办理使用登记变更" in d["文字"] for d in r["发现"]))

    def test_changed_registration_no_stop(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2005-04-01",
                             上次定检日期="2024-01-01", 安全状况等级="2", 下次定检日期="2030-01-01",
                             达年限检验变更="是"), D)
        self.assertNotIn("停用", levels(r))

    def test_R6b_no_life_need_check(self):
        r = pd.check_row(row(类型="1.4.2其他", 编号="a", 投用日期="2018-06",
                             安全阀上次校验="2026-06-01", 压力表上次检定="2026-09-01",
                             上次年度检查="2026-05-01"), D)
        self.assertEqual(r["级别"], "核对")
        self.assertTrue(any("请查产品合格证" in d["文字"] for d in r["发现"]))

    def test_R6b_life_exceeded_scrap(self):
        r = pd.check_row(row(类型="简单压力容器", 编号="a", 投用日期="2015-01-01", 设计使用年限="10"), D)
        self.assertEqual(r["级别"], "停用")
        self.assertTrue(any("应当报废" in d["文字"] for d in r["发现"]))


class R7YearlyTest(unittest.TestCase):
    def test_missing_yearly(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号="x",
                             安全阀上次校验="2026-06-01", 压力表上次检定="2026-09-01",
                             上次年度检查=""), D)
        self.assertEqual(r["级别"], "整改")

    def test_overdue_yearly(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号="x",
                             安全阀上次校验="2026-06-01", 压力表上次检定="2026-09-01",
                             上次年度检查="2025-05-01"), D)
        self.assertEqual(r["级别"], "整改")
        self.assertTrue(any("每年至少 1 次年度检查" in d["文字"] for d in r["发现"]))


class R8ValveTest(unittest.TestCase):
    def base(self, **kw):
        r = {"类型": "固定式", "编号": "a", "投用日期": "2024-02-15", "使用登记证号": "x",
             "上次年度检查": "2026-05-01"}
        r.update(kw)
        return pd.check_row(row(**r), D)

    def test_period3_triggers_check_notice(self):
        r = self.base(安全阀上次校验="2024-06-01", 安全阀周期年="3")
        self.assertTrue(any("RBI" in d["文字"] for d in r["发现"]))
        self.assertIn("核对", levels(r))

    def test_period_over5_clamped(self):
        r = self.base(安全阀上次校验="2022-01-01", 安全阀周期年="6")
        self.assertTrue(any("按 5 年处理" in d["文字"] for d in r["发现"]))
        self.assertEqual(r["安全阀最早到期"], "2027-01-01")

    def test_valve_overdue_stops(self):
        r = self.base(安全阀上次校验="2025-10-01")
        self.assertEqual(r["级别"], "停用")
        self.assertTrue(any("超过校验有效期" in d["文字"] for d in r["发现"]))


class R9GaugeTest(unittest.TestCase):
    def test_gauge_overdue(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号="x",
                             上次年度检查="2026-05-01", 压力表上次检定="2026-03-01"), D)
        self.assertEqual(r["级别"], "整改")
        self.assertTrue(any("超过检定有效期" in d["文字"] for d in r["发现"]))

    def test_gauge_ok(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 投用日期="2024-02-15", 使用登记证号="x",
                             上次年度检查="2026-05-01", 压力表上次检定="2026-09-01"), D)
        self.assertNotIn("整改", levels(r))


class R10StoppedTest(unittest.TestCase):
    def test_stopped_equipment_gets_notice(self):
        r = pd.check_row(row(类型="固定式", 编号="a", 使用登记证号="x", 投用日期="2018-01-01",
                             上次定检日期="2022-12-20", 安全状况等级="2", 下次定检日期="2025-01-01",
                             上次年度检查="2026-05-01", 压力表上次检定="2026-09-01",
                             停用状态="停用"), D)
        self.assertEqual(r["级别"], "提示")
        self.assertTrue(any("重新启用前须按定期检验要求检验" in d["文字"] for d in r["发现"]))


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        out = os.path.join(cls.tmp, "out")
        cls.res, cls.stat = pd.run_check(os.path.join(ROOT, "examples", "demo_vessels.csv"),
                                         out, dt.date(2026, 12, 11))
        with open(os.path.join(out, "summary.csv"), encoding="utf-8-sig", newline="") as f:
            cls.rows = list(csv.DictReader(f))
        assert os.path.exists(os.path.join(out, "report.md"))
        assert os.path.exists(os.path.join(out, "result.json"))

    def test_summary_levels(self):
        got = [(x["编号"], x["总体结论"]) for x in self.rows]
        # 第 2 台首检截止 2027-02-15，today=2026-12-11 时落在“90天内到期”档（无停用/整改问题）
        self.assertEqual(got, [("1", "停用"), ("2", "90天内到期"), ("3", "30天内到期"), ("4", "停用"),
                               ("5", "停用"), ("6", "提示"), ("7", "停用"), ("8", "核对"),
                               ("9", "停用"), ("10", "提示")])

    def test_first_two(self):
        self.assertEqual(self.res[0]["级别"], "停用")   # 安全阀超期
        # 第 2 台：首检 2027-02-15，按 today=2026-12-11 落在 90 天内到期一档；无停用/整改问题
        self.assertEqual(self.res[1]["定检截止"], "2027-02-15")
        self.assertNotIn(self.res[1]["级别"], ("停用", "整改"))


if __name__ == "__main__":
    unittest.main()