# -*- coding: utf-8 -*-
"""视图模型：把核查结果整理成页面直接可用的结构（网格、热力图、催办清单、指标）。"""
import datetime
from db import get_conn

UNIT_LABEL = {'month': '每月', 'quarter': '每季度', 'year': '每年', 'task': '党委任务'}
STATUS_CLASS = {'达标': 'green', '逾期': 'red', '进行中': 'amber',
                '未开始': 'gray', '不涉及': 'gray'}


def status_class(status):
    return STATUS_CLASS.get(status, 'gray')


def span_for(unit):
    return {'month': 1, 'quarter': 3, 'year': 12}.get(unit, 12)


def cell_text(status, count):
    if status == '达标':
        return f'{count}次' if count and count > 1 else '✓'
    if status == '逾期':
        return '缺'
    if status == '进行中':
        return '待办'
    if status == '不涉及':
        return '不涉及'
    return ''


def _rule_names(conn):
    names = {r['key']: dict(name=r['name'], unit=r['unit'], min_count=r['min_count'])
             for r in conn.execute("SELECT * FROM check_rules").fetchall()}
    for t in conn.execute("SELECT * FROM task_items").fetchall():
        names[f"task_{t['id']}"] = dict(name=t['title'], unit='task', min_count=1)
    return names


def build_grid(branch_id, year):
    """规定动作 × 月份 网格。返回 rows，每行含 cells（带 colspan）。"""
    conn = get_conn()
    rules = conn.execute(
        "SELECT * FROM check_rules WHERE enabled=1 ORDER BY sort").fetchall()
    checks = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? ORDER BY period_index, id",
        (branch_id, year)).fetchall()
    conn.close()

    by_key = {}
    for c in checks:
        by_key.setdefault(c['rule_key'], []).append(dict(c))

    rows = []
    for r in rules:
        items = by_key.get(r['key'], [])
        cells = []
        for it in items:
            unit = it['unit'] or r['unit']
            span = 12 if it['status'] == '不涉及' else span_for(unit)
            cells.append(dict(
                span=span,
                status=it['status'],
                cls=status_class(it['status']),
                text=cell_text(it['status'], it['count']),
                count=it['count'],
                period=it['period_label'],
                evidence=it['evidence'],
            ))
        freq = UNIT_LABEL.get(r['unit'], '')
        if r['min_count'] and r['min_count'] > 1:
            freq += f' {r["min_count"]} 次'
        else:
            freq += ' 1 次'
        rows.append(dict(
            key=r['key'], name=r['name'], unit=r['unit'], freq=freq,
            note=r['note'] or '', cells=cells,
            overdue=sum(1 for c in cells if c['status'] == '逾期'),
            passed=sum(1 for c in cells if c['status'] == '达标'),
        ))
    return rows


def task_rows(branch_id, year):
    """党委任务清单在该支部的落实情况。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT s.*, t.title, t.requirement, t.due_date, t.action_type, t.keyword, t.suggestion "
        "FROM self_checks s JOIN task_items t ON t.id = CAST(REPLACE(s.rule_key,'task_','') AS INTEGER) "
        "WHERE s.branch_id=? AND s.year=? AND s.rule_key LIKE 'task_%' ORDER BY t.due_date, t.id",
        (branch_id, year)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d['cls'] = status_class(d['status'])
        out.append(d)
    return out


def overdue_list(branch_id, year):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? AND status='逾期' "
        "ORDER BY unit='task', period_index, id", (branch_id, year)).fetchall()
    names = _rule_names(conn)
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        meta = names.get(d['rule_key'], {})
        d['name'] = meta.get('name', d['rule_key'])
        d['cls'] = status_class(d['status'])
        out.append(d)
    return out


def month_heatmap(year):
    """{branch_id: {month: 逾期项数}}，只统计按月考核的规定动作。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT branch_id, period_index, COUNT(*) c FROM self_checks "
        "WHERE year=? AND unit='month' AND status='逾期' GROUP BY branch_id, period_index",
        (year,)).fetchall()
    conn.close()
    data = {}
    for r in rows:
        m = (r['period_index'] or 0) + 1
        data.setdefault(r['branch_id'], {})[m] = r['c']
    return data


def kpis(year):
    conn = get_conn()
    branches = conn.execute("SELECT COUNT(*) c FROM branches").fetchone()['c']
    with_files = conn.execute(
        "SELECT COUNT(DISTINCT branch_id) c FROM manual_files WHERE year=?", (year,)).fetchone()['c']
    agg = conn.execute(
        "SELECT COUNT(*) total, "
        "COALESCE(SUM(CASE WHEN status='达标' THEN 1 ELSE 0 END),0) passed, "
        "COALESCE(SUM(CASE WHEN status='逾期' THEN 1 ELSE 0 END),0) overdue "
        "FROM self_checks WHERE year=?", (year,)).fetchone()
    alerts = conn.execute(
        "SELECT COUNT(*) c FROM alerts WHERE year=? AND resolved=0", (year,)).fetchone()['c']
    conn.close()
    total = agg['total'] or 0
    return dict(branches=branches, with_files=with_files, total=total,
                passed=agg['passed'], overdue=agg['overdue'], alerts=alerts,
                rate=round(agg['passed'] / total * 100) if total else None)


def branches_overview(year):
    conn = get_conn()
    branches = conn.execute(
        "SELECT * FROM branches ORDER BY COALESCE(sort, 999), id").fetchall()
    out = []
    for b in branches:
        s = conn.execute(
            "SELECT COUNT(*) c, "
            "COALESCE(SUM(CASE WHEN status='达标' THEN 1 ELSE 0 END),0) p, "
            "COALESCE(SUM(CASE WHEN status='逾期' THEN 1 ELSE 0 END),0) o, "
            "COALESCE(SUM(CASE WHEN status='进行中' THEN 1 ELSE 0 END),0) g "
            "FROM self_checks WHERE branch_id=? AND year=?", (b['id'], year)).fetchone()
        f = conn.execute(
            "SELECT COUNT(*) c, MAX(uploaded_at) last_at, MAX(member_count) members "
            "FROM manual_files WHERE branch_id=? AND year=?", (b['id'], year)).fetchone()
        alerts = conn.execute(
            "SELECT COUNT(*) c FROM alerts WHERE branch_id=? AND year=? AND resolved=0",
            (b['id'], year)).fetchone()['c']
        total = s['c'] or 0
        rate = round(s['p'] / total * 100) if total else None
        out.append(dict(
            branch=dict(b), total=total, passed=s['p'], overdue=s['o'], ongoing=s['g'],
            rate=rate, files=f['c'], last_at=f['last_at'], members=f['members'],
            alerts=alerts, checked=total > 0))
    conn.close()
    return out


def month_todo(year, today=None):
    """本月该盯的事项：已提交手册的支部里，本月/本季度/本年尚未完成的项。"""
    if today is None:
        today = datetime.date.today()
    if today.year != year:
        return []
    month_idx = today.month - 1
    quarter_idx = (today.month - 1) // 3
    conn = get_conn()
    rows = conn.execute(
        "SELECT s.*, b.name branch_name, b.secretary_name, b.secretary_email "
        "FROM self_checks s JOIN branches b ON b.id=s.branch_id "
        "WHERE s.year=? AND s.status IN ('逾期','进行中') AND ("
        "  (s.unit='month' AND s.period_index=?) OR"
        "  (s.unit='quarter' AND s.period_index=?) OR"
        "  (s.unit='year') OR (s.unit='task') ) "
        "AND EXISTS (SELECT 1 FROM manual_files f WHERE f.branch_id=s.branch_id AND f.year=s.year) "
        "ORDER BY b.sort, b.id, s.status='进行中', s.id",
        (year, month_idx, quarter_idx)).fetchall()
    names = _rule_names(conn)
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        meta = names.get(d['rule_key'], {})
        d['name'] = meta.get('name', d['rule_key'])
        d['cls'] = status_class(d['status'])
        out.append(d)
    return out


def activities_grouped(branch_id, year):
    """活动记录按月分组，便于时间线展示。"""
    conn = get_conn()
    acts = conn.execute(
        "SELECT * FROM activities WHERE branch_id=? AND year=? "
        "ORDER BY COALESCE(act_month, 99), act_date, id", (branch_id, year)).fetchall()
    conn.close()
    groups, order = {}, []
    for a in acts:
        a = dict(a)
        m = a['act_month'] or 0
        label = f'{a["act_year"] or year}年{m}月' if m else '日期未识别'
        if m not in groups:
            groups[m] = dict(label=label, items=[])
            order.append(m)
        groups[m]['items'].append(a)
    return [groups[m] for m in order]
