# -*- coding: utf-8 -*-
"""核查引擎：对照规定动作 + 党委任务清单，生成自查表与告警。

判定逻辑（相对“今天”）：
  达标   该周期已完成要求次数
  逾期   周期已结束但未完成
  进行中 当前周期内，尚未到截止
  未开始 未来周期
  不涉及 支部不设党小组等
"""
import datetime
import calendar
from db import get_conn


def _month_end(year, month):
    last = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, last)


def period_count(unit):
    return {'month': 12, 'quarter': 4, 'year': 1}.get(unit, 1)


def period_label(unit, index, year):
    if unit == 'month':
        return f'{year}年{index + 1}月'
    if unit == 'quarter':
        return f'{year}年第{index + 1}季度'
    return f'{year}年'


def period_range(unit, index, year):
    if unit == 'month':
        m = index + 1
        return datetime.date(year, m, 1), _month_end(year, m)
    if unit == 'quarter':
        m0 = index * 3 + 1
        return datetime.date(year, m0, 1), _month_end(year, m0 + 2)
    return datetime.date(year, 1, 1), datetime.date(year, 12, 31)


def month_in_period(month, unit, index):
    if month is None:
        return False
    if unit == 'month':
        return month == index + 1
    if unit == 'quarter':
        lo, hi = index * 3 + 1, index * 3 + 3
        return lo <= month <= hi
    return True


def _judge_status(count, min_count, unit, index, year, today):
    start, end = period_range(unit, index, year)
    if count >= min_count:
        return '达标', 'green'
    if today > end:
        return '逾期', 'red'
    if today >= start:
        return '进行中', 'orange'
    return '未开始', 'gray'


def _count_period(activities, unit, action_type, keyword=None, democratic=False):
    """按周期统计某动作的完成次数。democratic=True 时统计含‘民主评议’的组织生活会。"""
    counts = {}
    for a in activities:
        if a['act_month'] is None:
            continue
        if democratic:
            hit = a['type'] == '组织生活会' and (
                '民主评议' in (a['topic'] or '') or '民主评议' in (a['body'] or ''))
        else:
            hit = (a['type'] == action_type)
        if not hit:
            continue
        if keyword and keyword not in (a['topic'] or '') + (a['body'] or '') + (a['speaker'] or ''):
            continue
        for i in range(period_count(unit)):
            if month_in_period(a['act_month'], unit, i):
                counts[i] = counts.get(i, 0) + 1
    return counts


def clear_branch(conn, branch_id, year):
    """清空某支部某年度的解析结果与核查结果（删除文件时用）。"""
    conn.execute("DELETE FROM activities WHERE branch_id=? AND year=?", (branch_id, year))
    conn.execute("DELETE FROM self_checks WHERE branch_id=? AND year=?", (branch_id, year))
    conn.execute("DELETE FROM alerts WHERE branch_id=? AND year=?", (branch_id, year))


def compute_branch(branch_id, year, today=None):
    """计算某支部某年度的自查结果与告警，写入库，返回摘要。"""
    if today is None:
        today = datetime.date.today()
    conn = get_conn()
    branch = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    if branch is None:
        conn.close()
        return dict(branch_id=branch_id, total=0, passed=0, overdue=0, alerts=0)

    rules = conn.execute(
        "SELECT * FROM check_rules WHERE enabled=1 ORDER BY sort").fetchall()
    acts = conn.execute(
        "SELECT * FROM activities WHERE branch_id=? AND year=?", (branch_id, year)).fetchall()

    conn.execute("DELETE FROM self_checks WHERE branch_id=? AND year=?", (branch_id, year))
    conn.execute("DELETE FROM alerts WHERE branch_id=? AND year=?", (branch_id, year))

    rows = []        # 自查行
    alert_rows = []  # 告警行

    for rule in rules:
        key = rule['key']
        unit = rule['unit']
        min_count = rule['min_count']

        if key == 'party_group_meeting' and not branch['has_group']:
            rows.append(dict(rule_key=key, name=rule['name'], period_label=f'{year}年',
                             status='不涉及', count=0, evidence='支部未设党小组',
                             alert_level='gray', unit=unit, period_index=0))
            continue

        democratic = (key == 'democratic_review')
        counts = _count_period(acts, unit, rule['action_type'], democratic=democratic)
        for i in range(period_count(unit)):
            c = counts.get(i, 0)
            status, level = _judge_status(c, min_count, unit, i, year, today)
            label = period_label(unit, i, year)
            ev = f'已完成 {c} 次' if c else '尚未记录'
            rows.append(dict(rule_key=key, name=rule['name'], period_label=label,
                             status=status, count=c, evidence=ev, alert_level=level,
                             unit=unit, period_index=i))
            if status == '逾期':
                alert_rows.append(dict(rule_key=key, period_label=label, level='red',
                                       message=f"{rule['name']}（{label}）未按要求完成"))

    # 党委任务清单
    tasks = conn.execute(
        "SELECT * FROM task_items WHERE year=? AND (scope='all' OR scope LIKE ?)",
        (year, f'%{branch_id}%')).fetchall()
    for t in tasks:
        matched = [a for a in acts
                   if a['type'] == t['action_type'] and (
                       not t['keyword'] or t['keyword'] in
                       (a['topic'] or '') + (a['body'] or '') + (a['speaker'] or ''))]
        due = None
        if t['due_date']:
            try:
                due = datetime.date.fromisoformat(t['due_date'].strip())
            except ValueError:
                due = None
        if matched:
            status, level = '达标', 'green'
            ev = f'已落实（{matched[0]["act_date"]}）'
        elif due and today > due:
            status, level = '逾期', 'red'
            ev = f'截止 {t["due_date"]} 未落实'
        elif due:
            status, level = '进行中', 'orange'
            ev = f'截止 {t["due_date"]}，未落实'
        else:
            status, level = '未开始', 'gray'
            ev = '待落实'
        rows.append(dict(rule_key=f'task_{t["id"]}', name=t['title'],
                         period_label=f'{year}年', status=status, count=len(matched),
                         evidence=ev, alert_level=level, unit='task', period_index=0))
        if status == '逾期':
            alert_rows.append(dict(rule_key=f'task_{t["id"]}', period_label=f'{year}年',
                                   level='red', message=f"党委任务「{t['title']}」逾期未落实"))

    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    for r in rows:
        conn.execute(
            "INSERT INTO self_checks(branch_id, year, rule_key, period_label, status, count, "
            "evidence, alert_level, updated_at, unit, period_index) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (branch_id, year, r['rule_key'], r['period_label'], r['status'], r['count'],
             r['evidence'], r['alert_level'], now, r['unit'], r['period_index']))
    for a in alert_rows:
        conn.execute(
            "INSERT INTO alerts(branch_id, year, rule_key, period_label, level, message, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (branch_id, year, a['rule_key'], a['period_label'], a['level'], a['message'], now))
    conn.commit()

    total = len(rows)
    passed = sum(1 for r in rows if r['status'] == '达标')
    overdue = sum(1 for r in rows if r['status'] == '逾期')
    conn.close()
    return dict(branch_id=branch_id, total=total, passed=passed, overdue=overdue,
                alerts=len(alert_rows))


def compute_all(year, today=None, only_with_files=True):
    conn = get_conn()
    if only_with_files:
        branches = conn.execute(
            "SELECT DISTINCT branch_id AS id FROM manual_files WHERE year=?", (year,)).fetchall()
    else:
        branches = conn.execute("SELECT id FROM branches ORDER BY sort, id").fetchall()
    conn.close()
    return [compute_branch(b['id'], year, today) for b in branches]
