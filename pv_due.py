#!/usr/bin/env python3
"""pv-due-cn: 按 TSG 21-2016（含第1号修改单）、TSG 92-2026、TSG 08-2026、JJG 52-2013 批量体检压力容器台账。

算的东西：首检截止、下次定检截止（按安全状况等级推）、4级监控使用上限、设计使用年限到期、
年度检查、安全阀校验到期、压力表检定到期、停用设备重新启用提醒。只用 Python 标准库。
结果仅供自查，以检验机构报告为准。
"""
import argparse
import calendar
import csv
import datetime as dt
import json
import os
import sys

__version__ = "0.1.0"

TYPES = ("固定式", "简单压力容器", "移动式空压机储气罐", "1.4.2其他")
NO_REG_TYPES = ("简单压力容器", "移动式空压机储气罐", "1.4.2其他")  # R1 只提示、R2~R5 不适用

LEVEL_ORDER = {"停用": 0, "整改": 1, "30天内到期": 2, "90天内到期": 3, "核对": 4, "提示": 5, "正常": 6}

RULES = [
    ("R1", "登记", "TSG 21-2016 7.1.2、特种设备安全法第三十三条；7.1.11、1.4.2",
     "固定式未办使用登记为停用问题；简单容器/移动式储气罐/1.4.2其他不需登记，但要建档维护"),
    ("R2", "首次定检", "TSG 21-2016 8.1.6.1/8.1.6.2",
     "金属投用+3年、非金属投用+1年首检；延期批准再加1年（最长1年，须书面批准）"),
    ("R3", "下次定检", "TSG 21-2016 8.1.6",
     "有下次定检日期核对周期，没有按等级推：金属1/2级+6年、3级+3年、非金属1级+3年2级+2年、5级停用"),
    ("R4", "监控使用", "TSG 21-2016 8.1.6.1(3)",
     "金属4级监控使用自起始日起累计不超过3年，超过停用"),
    ("R5", "到期判断", "特种设备安全法第四十条；TSG 08-2026；TSG 21-2016 7.1.6",
     "超期停用；30天/90天内到期分级提醒，届满1个月前申请"),
    ("R6", "设计使用年限", "TSG 21-2016 7.1.7",
     "到年限继续使用须检验+主要负责人批准+变更登记；未规定年限按20年视为到期"),
    ("R6b", "设计使用年限（免登记类）", "TSG 21-2016 7.1.11(2)",
     "简单容器等到年限应报废；铭牌没年限查产品合格证"),
    ("R7", "年度检查", "TSG 21-2016 7.1.5.2",
     "每年至少1次年度检查，缺失或超1年整改"),
    ("R8", "安全阀", "TSG 92-2026 D5.1.3(4)、D5.2.3；TSG 21-2016 7.2.3.1.3",
     "超校验期停用；一般每年至少1次，延长到3/5年有条件并须批准；超过5年按5处理"),
    ("R9", "压力表", "JJG 52-2013 7.5；TSG 21-2016 7.2.3.4.1(2)",
     "检定有效期一般不超过6个月，超期整改"),
    ("R10", "停用设备", "市监特设发〔2026〕82号“设备停用”",
     "停用且定检已过期的，重新启用前须按定期检验要求检验"),
]

DISCLAIMER = ("依据：TSG 21-2016（含第1号修改单）、TSG 92-2026（2026-07-01 施行）、"
              "TSG 08-2026（2026-05-01 施行）、JJG 52-2013；结果仅供自查，以检验机构报告为准")

# ---------------------------------------------------------------- 日期工具


def parse_date(s):
    """返回 (date, 精度)。'2022-05' 精度 month，按当月最后一天记；'2022-05-17' 精度 day。"""
    s = (s or "").strip().replace("/", "-").replace(".", "-").replace("年", "-").replace("月", "-").replace("日", "")
    s = s.strip("-")
    if not s:
        return None, None
    parts = [p for p in s.split("-") if p]
    try:
        if len(parts) == 2:
            y, m = int(parts[0]), int(parts[1])
            return dt.date(y, m, calendar.monthrange(y, m)[1]), "month"
        if len(parts) == 3:
            y, mo, d = int(parts[0]), int(parts[1]), int(parts[2])
            return dt.date(y, mo, d), "day"
    except ValueError:
        pass
    raise ValueError("日期看不懂：%r（写成 2022-05 或 2022-05-17）" % s)


def _add(d, n, is_month):
    """同月同日加 n 年/月，没有的日取当月最后一天；投用日期只精确到月份时结果也落到月末。"""
    y, m = d.year + (n // 12), d.month + n % 12
    if m > 12:
        y, m = y + 1, m - 12
    day = d.day if (d.day <= calendar.monthrange(y, m)[1] and not is_month) else calendar.monthrange(y, m)[1]
    return dt.date(y, m, day)


def add_years(d, n, month_end=False):
    return _add(d, n * 12, month_end)


def add_months(d, n, month_end=False):
    return _add(d, n, month_end)


def yes(s):
    return (s or "").strip().lower() in {"是", "有", "y", "yes", "1", "true", "√", "✓"}


def norm_type(s):
    s = (s or "").strip()
    return s if s in TYPES else ""


# ---------------------------------------------------------------- 逐台体检
COLUMNS = ["编号", "名称", "类型", "材质", "投用日期", "设计使用年限", "使用登记证号", "上次定检日期",
           "安全状况等级", "下次定检日期", "监控使用起始", "首检延期批准", "达年限检验变更",
           "上次年度检查", "安全阀编号", "安全阀上次校验", "安全阀周期年", "压力表上次检定", "停用状态"]


def split_multi(s):
    return [x.strip() for x in (s or "").replace("；", ";").split(";") if x.strip()]


def check_row(r, today=None, gauge_months=6):
    today = today or dt.date.today()
    out = {"编号": (r.get("编号") or "").strip(), "名称": (r.get("名称") or "").strip(),
           "发现": [], "级别": "正常", "定检截止": "", "安全阀最早到期": "", "压力表最早到期": "",
           "年度检查到期": ""}

    def found(level, rule, basis, text):
        out["发现"].append({"规则": rule, "级别": level, "文字": "%s（%s）" % (text, basis)})

    typ = norm_type(r.get("类型"))
    if not typ:
        found("核对", "R0", "-", "类型看不懂或没填：%r，按固定式处理" % r.get("类型"))
        typ = "固定式"
    out["类型"] = typ
    mat = (r.get("材质") or "").strip() or "金属"
    out["材质"] = mat
    nonmetal = mat == "非金属"
    idle_stopped = (r.get("停用状态") or "").strip() == "停用"

    try:
        putong, putong_p = parse_date(r.get("投用日期"))
        last, _ = parse_date(r.get("上次定检日期"))
        nxt, _ = parse_date(r.get("下次定检日期"))
        mono_start, _ = parse_date(r.get("监控使用起始"))
        yearly, _ = parse_date(r.get("上次年度检查"))
        gauge_last = [parse_date(x)[0] for x in split_multi(r.get("压力表上次检定"))]
    except ValueError as e:
        out["级别"] = "核对"
        out["发现"].append({"规则": "R0", "级别": "核对", "文字": str(e)})
        return out
    # 安全阀逐位对应：编号列有几只、校验日期按 ; 顺序对到第几只；只有校验日期时按个数补名
    n_valve = max(len(split_multi(r.get("安全阀编号"))), len(split_multi(r.get("安全阀上次校验"))))
    valve_last = [None] * n_valve
    for i, d in enumerate([parse_date(x)[0] for x in split_multi(r.get("安全阀上次校验"))]):
        valve_last[i] = d
    if n_valve and not any(valve_last):
        out["发现"].append({"规则": "R8", "级别": "核对",
                          "文字": "台账登记了 %d 只安全阀但没有校验日期，请补录（TSG 92-2026 D5.1.3(4)）" % n_valve})

    life_s = (r.get("设计使用年限") or "").strip()
    life = int(float(life_s)) if life_s else None
    grade_s = (r.get("安全状况等级") or "").strip()
    grade = int(float(grade_s)) if grade_s else None

    due = None          # 定检截止
    due_note = ""
    stopped_issue = False   # 是否有“停用”级问题

    if typ == "固定式":
        # R1 登记
        if not (r.get("使用登记证号") or "").strip():
            found("停用", "R1", "TSG 21-2016 7.1.2；特种设备安全法第三十三条", "固定式压力容器未办使用登记")
            stopped_issue = True
        else:
            found("提示", "R1", "TSG 21-2016 7.1.2", "已办使用登记：%s" % r.get("使用登记证号").strip())
        # R2 首次定检
        if not last:
            if not putong:
                found("核对", "R2", "TSG 21-2016 8.1.6.1/8.1.6.2", "投用日期和上次定检日期都没填，定不了首检截止")
            else:
                n = 1 if nonmetal else 3
                due = add_years(putong, n, putong_p == "month")
                due_note = "首检截止=%s+%d年" % ((r.get("投用日期") or "").strip(), n)
                if yes(r.get("首检延期批准")):
                    due = add_years(due, 1)
                    due_note += "，延期+1年"
                    found("核对", "R2", "TSG 21-2016 7.1.2(2)", "延期最长 1 年，须安全管理负责人书面批准")
        # R3/R4 下次定检
        else:
            cap = mono_start or last
            if nxt:
                due = nxt
                due_note = "按检验报告日期"
                over = None
                if nonmetal and grade == 1 and (nxt - last).days > 3 * 365 + 2:
                    over = "非金属1级超过3年"
                elif nonmetal and grade == 2 and (nxt - last).days > 2 * 365 + 2:
                    over = "非金属2级超过2年"
                elif (not nonmetal) and grade in (1, 2) and (nxt - last).days > 6 * 365 + 2:
                    over = "金属1/2级超过6年"
                elif (not nonmetal) and grade == 3 and (nxt - last).days > 6 * 365 + 2:
                    over = "金属3级超过6年"
                if over:
                    found("核对", "R3", "TSG 21-2016 8.1.6、8.1.7.2",
                          "报告日期超出 8.1.6 一般周期，请核对是否按 8.1.7.2 延长（最长 12 年）：%s" % over)
                if grade == 4 and not nonmetal:
                    cap_end = add_years(cap, 3)
                    if cap_end < due:
                        due = cap_end
                        due_note = "报告日期晚于4级监控使用累计3年上限，按上限算"
                        found("核对", "R4", "TSG 21-2016 8.1.6.1(3)",
                              "监控使用自%s起累计不超过3年，上限%s早于报告上的下次定检日期" % (cap.isoformat(), cap_end.isoformat()))
            elif grade in (1, 2):
                if nonmetal:
                    n = 3 if grade == 1 else 2
                    due = add_years(last, n)
                    due_note = "非金属%d级+%d年" % (grade, n)
                else:
                    due = add_years(last, 6)
                    due_note = "金属%d级+6年" % grade
            elif grade == 3:
                due = add_years(last, 3)
                due_note = "金属3级+3年"
                found("提示", "R3", "TSG 21-2016 8.1.6.1", "3～6 年由检验机构定，按最短 3 年估")
            elif grade == 4 and not nonmetal:
                if mono_start is None and not last:
                    found("核对", "R4", "TSG 21-2016 8.1.6.1(3)", "4级监控使用但没有监控起始和上次定检日期，定不了累计上限")
                else:
                    due = add_years(cap, 3)
                    due_note = "4级监控使用累计不超过3年"
                    over = (today - due).days
                    found("提示" if over <= 0 else "停用", "R4", "TSG 21-2016 8.1.6.1(3)",
                          "监控使用自%s起累计不超过3年，上限%s" % (cap.isoformat(), due.isoformat()))
                    if over > 0:
                        stopped_issue = True
            elif grade == 5:
                found("停用", "R3", "TSG 21-2016 8.1.6.1(4)", "5 级应对缺陷处理，否则不得继续使用")
                stopped_issue = True
            elif grade is None:
                due = add_years(last, 3)
                due_note = "等级没填按3年估"
                found("核对", "R3", "TSG 21-2016 8.1.6", "安全状况等级为空，按 3 年估，请核实等级")
            else:
                found("核对", "R3", "TSG 21-2016 8.1.6", "等级 %s 不适用本表，请人工核定" % grade)
        # R6 设计使用年限
        if life is None:
            life = 20
            found("提示", "R6", "TSG 21-2016 7.1.7", "未规定年限按 20 年视为到期")
        if putong:
            end = add_years(putong, life, putong_p == "month")
            out["设计年限到"] = end.isoformat()
            if today >= end:
                if yes(r.get("达年限检验变更")):
                    found("提示", "R6", "TSG 21-2016 7.1.7", "已达设计年限但已做检验并办了登记变更")
                else:
                    found("停用", "R6", "TSG 21-2016 7.1.7",
                          "达到设计使用年限，继续使用须检验（必要时安全评估）+主要负责人批准+办理使用登记变更")
                    stopped_issue = True
            elif (end - today).days <= 180:
                found("提示", "R6", "TSG 21-2016 7.1.7",
                      "%s 达到设计使用年限，提前安排检验和登记变更" % end.isoformat())
    else:
        # R1 提示
        found("提示", "R1", "TSG 21-2016 7.1.11、1.4.2",
              "不需要办使用登记、设计年限内不需定期检验，但要建档、日常维护和自行检查")
        # R6b
        if life is None:
            found("核对", "R6b", "TSG 21-2016 7.1.11", "铭牌未写设计使用年限，请查产品合格证")
        elif putong:
            end = add_years(putong, life, putong_p == "month")
            out["设计年限到"] = end.isoformat()
            if today >= end:
                if yes(r.get("达年限检验变更")):
                    found("提示", "R6b", "TSG 21-2016 7.1.11", "已达设计年限但已按规程送检")
                else:
                    found("停用", "R6b", "TSG 21-2016 7.1.11(2)",
                          "达到设计使用年限应当报废；继续使用须报检验机构参照第 8 章检验")
                    stopped_issue = True

    # R5 到期判断
    if due:
        out["定检截止"] = due.isoformat()
        days = (due - today).days
        if days < 0:
            if idle_stopped:
                found("提示", "R10", "市监特设发〔2026〕82号“设备停用”",
                      "重新启用前须按定期检验要求检验")
            else:
                found("停用", "R5", "特种设备安全法第四十条；TSG 08-2026",
                      "超期未检，应当停止使用")
                stopped_issue = True
        elif days <= 30:
            found("30天内到期", "R5", "TSG 21-2016 7.1.6",
                  "应在有效期届满 1 个月前向检验机构申请")
        elif days <= 90:
            found("90天内到期", "R5", "TSG 21-2016 7.1.6", "提前向检验机构申请")

    # R7 年度检查
    if not idle_stopped:
        if not yearly:
            found("整改", "R7", "TSG 21-2016 7.1.5.2", "每年至少 1 次年度检查")
            out["年度检查到期"] = ""
        else:
            ydue = add_years(yearly, 1)
            out["年度检查到期"] = ydue.isoformat()
            if ydue < today:
                found("整改", "R7", "TSG 21-2016 7.1.5.2", "每年至少 1 次年度检查")
            elif (ydue - today).days <= 30:
                found("30天内到期", "R7", "TSG 21-2016 7.1.5.2", "年度检查即将到期")

    # R8 安全阀
    periods = [(x or "").strip() for x in split_multi(r.get("安全阀周期年"))]
    valves = split_multi(r.get("安全阀编号"))
    vdue_list = []
    for i in range(n_valve):
        name = valves[i] if i < len(valves) else "安全阀%d" % (i + 1)
        p_s = periods[i].strip() if i < len(periods) else ""
        p = int(float(p_s)) if p_s else 1
        note = ""
        if p > 5:
            p, note = 5, "填写 %s 年超过 5 年，按 5 年处理" % p_s
        elif p > 1:
            found("核对", "R8", "TSG 21-2016 7.2.3.1.3.2/7.2.3.1.3.3；TSG 92-2026 D5.2.3.1、D5.2.3.2.2",
                  "延长到 3/5 年须满足 TSG 21-2016 7.2.3.1.3.2/7.2.3.1.3.3 全部条件并经安全管理负责人批准；"
                  "TSG 92-2026 D5.2.3.1 一般每年至少一次，基于风险的检验(RBI)最长不超过 5 年（D5.2.3.2.2）：%s 校验周期 %d 年"
                  % (name, p))
        if note:
            found("核对", "R8", "TSG 92-2026 D5.2.3.2.2", note)
        vd = valve_last[i] if i < len(valve_last) else None
        if not vd:
            found("停用", "R8", "TSG 92-2026 D5.1.3(4)",
                  "安全阀超过校验有效期，应及时处理，无法处理的应当停止使用：%s 上次校验日期没填" % name)
            stopped_issue = True
            continue
        vdue = add_years(vd, p)
        vdue_list.append(vdue)
        days = (vdue - today).days
        if days < 0:
            found("停用", "R8", "TSG 92-2026 D5.1.3(4)",
                  "安全阀超过校验有效期，应及时处理，无法处理的应当停止使用：%s（上次校验 %s）"
                  % (name, vd.isoformat()))
            stopped_issue = True
        elif days <= 30:
            found("30天内到期", "R8", "TSG 92-2026 D5.1.3(4)",
                  "安全阀临近校验有效期，及时安排：%s 到 %s" % (name, vdue.isoformat()))

    # R9 压力表
    gdue_list = []
    for i, gd in enumerate(gauge_last):
        name = "压力表%d" % (i + 1)
        gdue = add_months(gd, gauge_months)
        gdue_list.append(gdue)
        days = (gdue - today).days
        if days < 0:
            found("整改", "R9", "JJG 52-2013 7.5；TSG 21-2016 7.2.3.4.1(2)",
                  "压力表超过检定有效期：%s（上次检定 %s，按 %d 个月应到 %s）"
                  % (name, gd.isoformat(), gauge_months, gdue.isoformat()))
        elif days <= 30:
            found("30天内到期", "R9", "JJG 52-2013 7.5",
                  "压力表临近检定有效期：%s 到 %s" % (name, gdue.isoformat()))

    if vdue_list:
        out["安全阀最早到期"] = min(vdue_list).isoformat()
    if gdue_list:
        out["压力表最早到期"] = min(gdue_list).isoformat()

    if due_note:
        out["定检说明"] = due_note
    if stopped_issue:
        out["级别"] = "停用"
    else:
        for f in out["发现"]:
            if LEVEL_ORDER[f["级别"]] < LEVEL_ORDER[out["级别"]]:
                out["级别"] = f["级别"]
    return out


# ---------------------------------------------------------------- 批量
SUMMARY_COLS = ["编号", "名称", "类型", "总体结论", "定检截止", "安全阀最早到期", "压力表最早到期",
                "年度检查到期", "问题"]


def run_check(path, outdir, today=None, gauge_months=6):
    today = today or dt.date.today()
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    res = [check_row(r, today, gauge_months) for r in rows]
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "summary.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(SUMMARY_COLS)
        for x in res:
            w.writerow([x["级别"] if k == "总体结论" else
                        "；".join(d["文字"] for d in x["发现"]) if k == "问题" else
                        x.get(k, "")
                        for k in SUMMARY_COLS])
    stat = {}
    for x in res:
        stat[x["级别"]] = stat.get(x["级别"], 0) + 1
    stop = [x for x in res if x["级别"] == "停用"]
    soon90 = [x for x in res if x["级别"] in ("30天内到期", "90天内到期")]
    lines = ["# 压力容器台账体检", "", DISCLAIMER, "",
             "体检日期：%s；台账 %d 台。" % (today.isoformat(), len(res)), "",
             "| 结论 | 台数 |", "|---|---|"]
    for k in sorted(stat, key=lambda k: LEVEL_ORDER.get(k, 9)):
        lines.append("| %s | %d |" % (k, stat[k]))
    lines += ["", "## 必须停用（%d 台）" % len(stop), ""]
    if stop:
        lines += ["| 编号 | 名称 | 原因 |", "|---|---|---|"]
        for x in stop:
            why = "；".join(d["文字"] for d in x["发现"] if d["级别"] == "停用") or "；".join(d["文字"] for d in x["发现"])
            lines.append("| %s | %s | %s |" % (x["编号"], x["名称"], why))
    else:
        lines.append("没有。")
    lines += ["", "## 90 天内到期（%d 台）" % len(soon90), ""]
    if soon90:
        lines += ["| 编号 | 名称 | 结论 | 定检截止 | 安全阀最早到期 | 压力表最早到期 |",
                  "|---|---|---|---|---|---|"]
        for x in soon90:
            lines.append("| %s | %s | %s | %s | %s | %s |" % (x["编号"], x["名称"], x["级别"],
                         x["定检截止"], x["安全阀最早到期"], x["压力表最早到期"]))
    else:
        lines.append("没有。")
    lines += ["", "## 逐台明细", ""]
    for x in res:
        lines.append("### %s %s：%s" % (x["编号"], x["名称"], x["级别"]))
        for k in ("类型", "材质", "定检截止", "定检说明", "设计年限到", "安全阀最早到期", "压力表最早到期", "年度检查到期"):
            if x.get(k):
                lines.append("- %s：%s" % (k, x[k]))
        for d in x["发现"]:
            mark = "**问题**" if d["级别"] in ("停用", "整改", "30天内到期", "90天内到期") else d["级别"]
            lines.append("- %s：[%s] %s" % (mark, d["规则"], d["文字"]))
        lines.append("")
    lines.append("> " + DISCLAIMER)
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    return res, stat


def template(path):
    ex = [
        {"编号": "容器01", "名称": "空压机储气罐1#", "类型": "固定式", "材质": "金属",
         "投用日期": "2024-05", "设计使用年限": "20", "使用登记证号": "容某0001",
         "上次定检日期": "", "安全状况等级": "", "下次定检日期": "", "监控使用起始": "",
         "首检延期批准": "", "达年限检验变更": "", "上次年度检查": "",
         "安全阀编号": "A48H-16", "安全阀上次校验": "", "安全阀周期年": "",
         "压力表上次检定": "", "停用状态": "在用"},
        {"编号": "容器02", "名称": "水处理过滤罐", "类型": "1.4.2其他", "材质": "金属",
         "投用日期": "2023-08", "设计使用年限": "10", "使用登记证号": "",
         "上次定检日期": "", "安全状况等级": "", "下次定检日期": "", "监控使用起始": "",
         "首检延期批准": "", "达年限检验变更": "", "上次年度检查": "",
         "安全阀编号": "A21W-16", "安全阀上次校验": "", "安全阀周期年": "",
         "压力表上次检定": "", "停用状态": "在用"},
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(ex)


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(prog="pv_due.py", description=__doc__.splitlines()[0])
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check", help="批量体检压力容器台账 CSV")
    c.add_argument("csv")
    c.add_argument("--out", default="out")
    c.add_argument("--today", help="按哪天体检，默认今天，如 2026-12-11")
    c.add_argument("--gauge-months", type=int, default=6, help="压力表检定周期月数，默认 6")
    c.add_argument("--strict", action="store_true", help="有停用级问题时退出码 1")
    t = sub.add_parser("template", help="生成空白台账（表头+2 行示例）")
    t.add_argument("csv")
    sub.add_parser("rules", help="打印判定规则表")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        today = parse_date(a.today)[0] if a.today else None
        res, stat = run_check(a.csv, a.out, today, a.gauge_months)
        print("体检 %d 台：%s" % (len(res), "，".join("%s %d" % kv for kv in stat.items())))
        print("结果在 %s/（summary.csv、report.md、result.json）" % a.out)
        if a.strict and stat.get("停用"):
            return 1
        return 0
    if a.cmd == "template":
        template(a.csv)
        print("已生成 %s，列：%s" % (a.csv, "、".join(COLUMNS)))
        return 0
    if a.cmd == "rules":
        print("%-5s %-12s %-60s %s" % ("规则", "项目", "依据", "一句话"))
        for no, name, basis, one in RULES:
            print("%-5s %-12s %-60s %s" % (no, name, basis, one))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())