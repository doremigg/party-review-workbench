# -*- coding: utf-8 -*-
"""视图模型：把核查结果整理成页面直接可用的结构（网格、热力图、催办清单、指标）。"""
import datetime
import json
from db import get_conn
import req_checker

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


# ---------- 手册正文（党支部情况 / 活动记录 / 工作情况汇总） ----------
# （一）党支部情况
INFO_META = [
    ('basic_info', '党支部基本情况'),
    ('work_points', '党支部年度工作要点'),
    ('plan', '党支部“三会一课”年度计划'),
    ('members', '党员基本情况'),
    ('applicants', '入党申请人基本情况'),
    ('dues', '党员交纳党费情况'),
    ('training', '党员集中学习培训情况'),
]

# （二）党支部活动记录（按手册里的七类）
ACT_META = [
    ('党员大会', '支部党员大会'),
    ('支委会', '支部委员会会议'),
    ('党小组会', '党小组会'),
    ('党课', '党课'),
    ('集体学习', '集体学习讨论'),
    ('组织生活会', '组织生活会'),
    ('主题实践', '主题实践活动'),
]

# （三）党支部工作情况汇总
SUMMARY_META = [
    ('act_summary', '党支部活动情况'),
    ('open_affairs', '党支部党务公开情况'),
    ('year_summary', '党支部年度工作总结'),
]


def load_sections(branch_id, year):
    """读取某支部某年度手册正文章节：{key: data}。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT key, data FROM manual_sections WHERE branch_id=? AND year=?",
        (branch_id, year)).fetchall()
    conn.close()
    out = {}
    for r in rows:
        try:
            out[r['key']] = json.loads(r['data']) if r['data'] else None
        except (ValueError, TypeError):
            out[r['key']] = None
    return out


def _section_value(key, d):
    """把某一章压成一句短摘要，显示在子标签上。"""
    if d is None:
        return None
    if key == 'basic_info':
        v = (d.get('member_text') or '').strip()
        if v:
            return v if len(v) <= 16 else '已填'
        return '已填' if any(d.get(k) for k in ('name', 'founded', 'superior',
                                                'secretary', 'other_members')) else None
    if key in ('work_points', 'year_summary'):
        n = len((d.get('text') or '').strip())
        return f'{n} 字' if n else None
    rows = d.get('rows') or []
    if key == 'plan':
        return f'{len(rows)} 条'
    if key in ('members', 'applicants', 'dues'):
        return f'{len(rows)} 人'
    if key in ('training', 'act_summary', 'open_affairs', 'criticism'):
        return f'{len(rows)} 条'
    return None


def _training_by_person(d):
    """培训记录按人汇总：姓名 / 记录数 / 累计学时。"""
    rows = d.get('rows') or []
    agg, order = {}, []
    for r in rows:
        name = (r[1] if len(r) > 1 else '').strip()
        if not name:
            continue
        if name not in agg:
            agg[name] = dict(name=name, times=0, hours='')
            order.append(name)
        agg[name]['times'] += 1
        hours = (r[-1] if r else '').strip()
        if hours:
            agg[name]['hours'] = hours
    return [agg[n] for n in order]


def _build_items(meta, sections, with_person=False):
    items = []
    for i, (key, title) in enumerate(meta, 1):
        d = sections.get(key)
        value = _section_value(key, d)
        item = dict(key=key, no=i, title=title, data=d, has=d is not None,
                    value=value, badge=value or ('未提取' if d is None else ''))
        if with_person and key == 'training' and d:
            item['by_person'] = _training_by_person(d)
        items.append(item)
    return items


def activity_categories(branch_id, year):
    """活动记录按手册七类分组；未填日期的空白模板单独计数。"""
    conn = get_conn()
    acts = conn.execute(
        "SELECT * FROM activities WHERE branch_id=? AND year=? "
        "ORDER BY COALESCE(act_month, 99), act_date, id", (branch_id, year)).fetchall()
    conn.close()
    by_type = {}
    for a in acts:
        by_type.setdefault(a['type'], []).append(dict(a))
    out = []
    for i, (atype, title) in enumerate(ACT_META, 1):
        items = by_type.get(atype, [])
        dated = [x for x in items if x['act_month']]
        blank = len(items) - len(dated)
        if dated:
            badge = f'{len(dated)} 次'
        elif blank:
            badge = '未填写'
        else:
            badge = '无记录'
        out.append(dict(key=atype, no=i, title=title, items=dated, blank=blank,
                        count=len(dated), has=bool(items), value=badge, badge=badge))
    return out


def manual_view(branch_id, year):
    """支部详情页三个手册标签所需的全部数据。"""
    sections = load_sections(branch_id, year)
    return dict(
        info=_build_items(INFO_META, sections, with_person=True),
        acts=activity_categories(branch_id, year),
        summary=_build_items(SUMMARY_META, sections),
        criticism=sections.get('criticism'),
    )


# ------------------------------------------------------------------ 内容核查
CC_LABEL = {'符合': '是', '不符合': '否', '待确认': '待确认', '不涉及': '不涉及'}
CC_CLASS = {'符合': 'green', '不符合': 'red', '待确认': 'amber', '不涉及': 'gray'}
CC_KEY = {'符合': 'ok', '不符合': 'bad', '待确认': 'pend', '不涉及': 'na'}
CC_MODE = {'auto': '自动判定', 'semi': '系统依据 + 人工确认', 'manual': '人工核对'}


def content_items(branch_id, year):
    """某支部全部内容核查条目（含规则原文、系统依据、人工改判）。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT r.id AS rule_id, r.group_name, r.tab, r.sub_key, r.short, r.title, "
        "r.auto_mode, r.suggestion, r.order_no, r.source, "
        "c.auto_status, c.auto_detail, c.manual_status, c.note, c.reviewer, c.updated_at "
        "FROM content_rules r LEFT JOIN content_checks c "
        "ON c.rule_id=r.id AND c.branch_id=? AND c.year=? "
        "WHERE r.enabled=1 ORDER BY r.order_no, r.id", (branch_id, year)).fetchall()
    conn.close()
    out = []
    for row in rows:
        d = dict(row)
        st = d['manual_status'] or d['auto_status'] or '待确认'
        d['status'] = st
        d['label'] = CC_LABEL.get(st, st)
        d['cls'] = CC_CLASS.get(st, 'gray')
        d['key'] = CC_KEY.get(st, 'pend')
        d['mode'] = CC_MODE.get(d['auto_mode'], d['auto_mode'] or '')
        d['judged'] = bool(d['manual_status'])
        d['detail'] = d['auto_detail'] or '尚未计算，请点击页面上的「重新核查」。'
        out.append(d)
    return out


def content_stats(items):
    s = {'ok': 0, 'bad': 0, 'pend': 0, 'na': 0, 'total': len(items)}
    for it in items:
        s[it['key']] = s.get(it['key'], 0) + 1
    return s


def content_groups(items):
    """按对照表“重点检查项目”分组（保持原顺序）。"""
    groups, index = [], {}
    for it in items:
        g = index.get(it['group_name'])
        if g is None:
            g = {'group_name': it['group_name'], 'tab': it['tab'], 'sub_key': it['sub_key'],
                 'items': [], 'ok': 0, 'bad': 0, 'pend': 0, 'na': 0, 'total': 0}
            index[it['group_name']] = g
            groups.append(g)
        g['items'].append(it)
        g['total'] += 1
        g[it['key']] = g.get(it['key'], 0) + 1
    return groups


def content_view(branch_id, year):
    items = content_items(branch_id, year)
    return {
        'all': items,          # 注意：不要用 items 作键名（与字典方法冲突）
        'groups': content_groups(items),
        'stats': content_stats(items),
        'tab_stats': {t: content_stats([i for i in items if i['tab'] == t])
                      for t in ('checks', 'info', 'acts', 'summary')},
    }


# ------------------------------------------------------------------ 党委要求核查
RQ_LABEL = {'已落实': '已落实', '时间不符': '时间不符', '未落实': '未落实',
            '待确认': '待确认', '未到期': '未到期', '不涉及': '不涉及'}
RQ_CLASS = {'已落实': 'green', '时间不符': 'amber', '未落实': 'red',
            '待确认': 'amber', '未到期': 'gray', '不涉及': 'gray'}


def _req_row(row, year):
    d = dict(row)
    st = d.get('manual_status') or d.get('auto_status') or '待确认'
    d['status'] = st
    d['label'] = RQ_LABEL.get(st, st)
    d['cls'] = RQ_CLASS.get(st, 'gray')
    d['key'] = req_checker.STATUS_KEY.get(st, 'pend')
    d['judged'] = bool(d.get('manual_status'))
    d['detail'] = d.get('auto_detail') or '尚未计算，请点击页面上的「重新核查」。'
    try:
        d['hits'] = json.loads(d.get('matched') or '[]')
    except (ValueError, TypeError):
        d['hits'] = []
    win_item = dict(d)
    win_item['win'] = req_checker._window(win_item, year)
    d['win_text'] = req_checker.window_text(win_item)
    kws = [k.strip() for k in (d.get('keywords') or '').split(',') if k.strip()]
    d['kw_list'] = kws
    # 展示时只留最长的说法，避免「正确政绩观 / 政绩观」这类嵌套重复
    d['kw_show'] = [k for k in kws if not any(k != o and k in o for o in kws)]
    return d


def req_items_view(branch_id, year):
    """某支部全部党委要求条目（含系统结论、命中记录、人工改判）。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT i.*, c.auto_status, c.auto_detail, c.matched, c.manual_status, c.note, "
        "c.reviewer, c.updated_at "
        "FROM req_items i LEFT JOIN req_checks c "
        "ON c.req_id=i.id AND c.branch_id=? AND c.year=? "
        "WHERE i.year=? AND i.enabled=1 ORDER BY COALESCE(i.quarter,9), i.seq, i.id",
        (branch_id, year, year)).fetchall()
    conn.close()
    return [_req_row(r, year) for r in rows]


def req_stats(items):
    s = {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0, 'total': len(items)}
    for it in items:
        s[it['key']] = s.get(it['key'], 0) + 1
    return s


def req_groups(items):
    """按季度分组。"""
    groups, index = [], {}
    for it in items:
        q = it.get('quarter')
        name = ('第%s季度' % '一二三四'[int(q) - 1]) if q else '未分季度'
        g = index.get(name)
        if g is None:
            g = {'name': name, 'quarter': q, 'all': [], 'ok': 0, 'late': 0, 'miss': 0,
                 'pend': 0, 'soon': 0, 'na': 0, 'total': 0}
            index[name] = g
            groups.append(g)
        g['all'].append(it)
        g['total'] += 1
        g[it['key']] = g.get(it['key'], 0) + 1
    return groups


def req_view(branch_id, year):
    items = req_items_view(branch_id, year)
    return {'all': items, 'groups': req_groups(items), 'stats': req_stats(items)}


def req_admin_items(year):
    """要点与任务页：每条要求 + 各支部落实情况统计。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM req_items WHERE year=? ORDER BY COALESCE(quarter,9), seq, id",
        (year,)).fetchall()
    conn.close()
    over = req_checker.items_overview(year)
    out = []
    for r in rows:
        d = _req_row(r, year)
        d['ov'] = over.get(d['id'], {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0,
                                     'na': 0, 'total': 0})
        out.append(d)
    return out


def req_summary_by_branch(year):
    return req_checker.summary_by_branch(year)
