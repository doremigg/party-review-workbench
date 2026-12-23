# -*- coding: utf-8 -*-
"""内容核查引擎。

依据《2026年度党支部工作手册自查对照表》逐条判定手册内容：
- auto  ：系统完全自动判定
- semi  ：系统给出依据，最终由组织员确认
- manual ：需组织员人工核对（默认“待确认”）

判定结果写入 content_checks（保留人工改判），最终结论用于告警中心与提醒邮件。
"""
import json
import re
from datetime import date

from db import get_conn, now_str

OK, BAD, PEND, NA = '符合', '不符合', '待确认', '不涉及'

# ---------------------------------------------------------------- 上下文
BASIC_FIELDS = [
    ('name', '党支部名称'), ('member_text', '党员人数'), ('founded', '成立时间'),
    ('superior', '上一级党组织'), ('field', '所属领域类别'), ('term_years', '本届任期'),
    ('election_date', '本届选举产生时间'), ('secretary', '本届党支部书记'),
    ('other_members', '其他委员'),
]

MEMBER_COLS = ['姓名', '性别', '民族', '出生日期', '入党日期', '是否按期转正', '学历', '是否建立党员档案']

# 对照表第三列列出的党员大会主要事项（用于覆盖度提示）
MEETING_ITEMS = [
    ('两优一先', '“两优一先”推荐提名'),
    ('正确政绩观', '正确政绩观学习教育启动'),
    ('增补党委委员', '增补党委委员候选人'),
    ('纪委委员', '纪委委员候选人'),
    ('换届', '换届选举'),
    ('劳动竞赛', '劳动竞赛示范集体 / 示范岗'),
]

# 对照表列出的集体学习内容清单（季度 + 关键词）
STUDY_ITEMS = [
    ('一季度', '《一步不停歇 半步不退让》自学', ['一步不停歇', '半步不退让']),
    ('一季度', '2025 年度第四次党员大课研讨', ['党员大课']),
    ('一季度', '两会精神', ['两会']),
    ('一季度', '天津大学 / 化工学院党委 2026 年工作要点', ['工作要点']),
    ('二季度', '第一次党员大课（4 月 14 日）', ['党员大课']),
    ('二季度', '树立和践行正确政绩观专题学习（两次）', ['正确政绩观']),
    ('二季度', '非党员师生专题培训后研讨', ['非党员']),
    ('二季度', '保密科普微纪录片《守护》', ['保密', '守护']),
    ('三季度', '建党 105 周年大会', ['105周年', '建党', '周年']),
    ('三季度', '实验室安全工作会议精神', ['实验室安全']),
    ('四季度', '统战部文件学习', ['统战']),
    ('四季度', '安全稳定工作会精神', ['安全稳定']),
    ('四季度', '二十届五中全会精神', ['二十届五中全会', '五中全会']),
    ('四季度', '纪念长征胜利 90 周年', ['长征']),
    ('四季度', '第二次 / 第三次党员大课', ['党员大课']),
]

INAPPROPRIATE_KW = ['电视剧', '暑期旅游', '旅游', '影视', '综艺', '娱乐']

FORM_MAP = {
    '支委会会议': '支委会', '支委会': '支委会', '党员大会': '党员大会',
    '党小组会': '党小组会', '党课': '党课', '集体学习': '集体学习',
    '组织生活会': '组织生活会', '主题实践': '主题实践', '主题党日': '主题实践',
}


def build_context(conn, branch_id, year):
    b = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    acts = [dict(r) for r in conn.execute(
        "SELECT * FROM activities WHERE branch_id=? AND year=? "
        "ORDER BY COALESCE(act_month,99), act_date, id", (branch_id, year)).fetchall()]
    sections = {}
    for r in conn.execute(
            "SELECT key, data FROM manual_sections WHERE branch_id=? AND year=?",
            (branch_id, year)).fetchall():
        try:
            sections[r['key']] = json.loads(r['data']) if r['data'] else None
        except ValueError:
            sections[r['key']] = None
    by_type = {}
    for a in acts:
        by_type.setdefault(a['type'], []).append(a)
    today = date.today()
    if year == today.year:
        # 本月、本季度尚未结束，不计入缺口
        upto = max(0, today.month - 1)
        done_q = (today.month - 1) // 3
    else:
        upto, done_q = 12, 4
    return {
        'branch': dict(b) if b else {},
        'year': year,
        'acts': acts,
        'dated': [a for a in acts if a['act_month']],
        'by_type': by_type,
        'sections': sections,
        'upto': upto,
        'done_q': done_q,
        'cur_month': today.month if year == today.year else 0,
    }


# ---------------------------------------------------------------- 小工具
def _text(a):
    return ' '.join(str(a.get(k) or '') for k in
                    ('topic', 'body', 'speaker', 'attendees', 'place'))


def _items(ctx, type_name):
    return [a for a in ctx['by_type'].get(type_name, []) if a['act_month']]


def _missing_months(items, upto):
    have = {a['act_month'] for a in items if a['act_month']}
    return [m for m in range(1, upto + 1) if m not in have]


def _join(seq, n=8):
    seq = [s for s in seq if s]
    if not seq:
        return ''
    return '、'.join(seq[:n]) + (' 等' if len(seq) > n else '')


def _col_index(headers, names):
    for i, h in enumerate(headers or []):
        if any(n in str(h) for n in names):
            return i
    return None


def _member_windows(ctx):
    """按党员表备注里的“转入 / 转出”时间，算出每名党员本年度应参加的月份集合。

    返回 {姓名: (月份集合, 备注原文)}；没有备注的按全年 1—12 月。
    """
    year = ctx['year']
    d = ctx['sections'].get('members') or {}
    headers = d.get('headers') or []
    name_i = _col_index(headers, ['姓名'])
    note_i = _col_index(headers, ['备注'])
    out = {}
    for r in d.get('rows') or []:
        if name_i is None or name_i >= len(r):
            continue
        name = (r[name_i] or '').strip()
        if not name:
            continue
        note = (r[note_i] if note_i is not None and note_i < len(r) else '') or ''
        start, end = 1, 12
        skip = False
        for m in re.finditer(r'(\d{4})\s*年\s*(\d{1,2})\s*月?\s*(转入|转出)', note):
            y, mo, kind = int(m.group(1)), int(m.group(2)), m.group(3)
            if kind == '转入' and y == year:
                start = max(start, mo)
            elif kind == '转出':
                if y < year:
                    skip = True
                elif y == year:
                    end = min(end, mo - 1)
        months = set() if skip else set(range(start, end + 1))
        out[name] = (months, note.strip())
    return out


def _parse_grades(text):
    """从“××、××被评为‘优秀’等次”这类表述里统计各等次人数。"""
    out = {}
    for m in re.finditer(r'被评为\s*[“"「](优秀|合格|基本合格|不合格)[”"」]\s*等次', text):
        lv = m.group(1)
        seg = text[max(0, m.start() - 160):m.start()]
        seg = re.split(r'[。；\n]|等次', seg)[-1]
        seg = re.sub(r'(最终|其中|经评议|评议结果|被评为|同志|等)', '', seg)
        names = [x for x in re.split(r'[、,，\s]+', seg)
                 if 2 <= len(x) <= 4 and re.match(r'^[一-龥]+$', x)]
        out[lv] = out.get(lv, 0) + len(names)
    return out


def _manual_realness(rule, ctx):
    return PEND, '需人工核对：手册记录内容是否客观、真实、准确反映党支部工作开展情况。'


def _manual_hint(rule, ctx):
    p = rule.get('params') or {}
    return PEND, p.get('hint') or '该条需人工核对。'


def _basic_complete(rule, ctx):
    d = ctx['sections'].get('basic_info')
    if not d:
        return BAD, '手册中未找到“党支部基本情况”内容。'
    miss = [label for key, label in BASIC_FIELDS if not str(d.get(key) or '').strip()]
    if miss:
        return BAD, '基本情况缺 %d 项：%s。' % (len(miss), '、'.join(miss))
    extra = []
    if not str(d.get('deputy_secretary') or '').strip():
        extra.append('副书记未填（如无副书记可忽略）')
    if not str(d.get('groups') or '').strip():
        extra.append('党小组划分未填（如未划分党小组可忽略）')
    detail = '9 项必填信息齐全'
    if extra:
        detail += '；' + '；'.join(extra)
    return OK, detail + '。'


def _work_points_text(ctx):
    d = ctx['sections'].get('work_points') or {}
    return (d.get('text') or '').strip()


def _work_points_timing(rule, ctx):
    text = _work_points_text(ctx)
    if not text:
        return BAD, '手册中未填写“党支部年度工作要点”。'
    hits = [a for a in ctx['dated']
            if a['type'] in ('支委会', '党员大会') and a['act_month'] <= 3
            and re.search(r'工作计划|工作要点|年度计划', _text(a))]
    if hits:
        a = hits[0]
        return OK, '年初已讨论年度工作计划：%s（%s）。' % (a['act_date'], a['type'])
    return PEND, ('工作要点已填写（%d 字），但未在 1—3 月的支委会 / 党员大会记录中'
                  '找到讨论“年度工作计划”的记录，请确认是否年初制定。' % len(text))


def _work_points_alignment(rule, ctx):
    text = _work_points_text(ctx)
    if not text:
        return BAD, '手册中未填写“党支部年度工作要点”。'
    p = rule.get('params') or {}
    upper = [k for k in p.get('upper', []) if k not in text]
    must = [k for k in p.get('must', []) if k not in text]
    hits = sum(1 for a in ctx['dated'] if '正确政绩观' in _text(a))
    parts = []
    if upper:
        parts.append('工作要点未提到：' + '、'.join(upper))
    if must:
        parts.append('工作要点未包含：' + '、'.join(must))
    if parts:
        detail = '；'.join(parts) + '。'
        if hits:
            detail += '活动记录中有 %d 条涉及“正确政绩观”，可据此补充工作要点。' % hits
        return BAD, detail
    return OK, ('工作要点已结合党中央、校党委、学院党委工作要点，并包含“树立和践行正确政绩观”'
                '学习教育；活动记录中相关记录 %d 条。' % hits)


def _work_points_backfill(rule, ctx):
    text = _work_points_text(ctx)
    if not text:
        return BAD, '手册中未填写“党支部年度工作要点”。'
    pats = [r'计划\s*\d{4}\s*年', r'计划\s*\d{1,2}\s*月\s*\d{1,2}\s*日',
            r'拟于\s*\d{1,2}\s*月', r'将于\s*\d{1,2}\s*月']
    found = []
    for p in pats:
        for m in re.finditer(p, text):
            s, e = max(0, m.start() - 12), min(len(text), m.end() + 18)
            found.append(text[s:e].replace('\n', ' '))
    if found:
        return BAD, ('疑似后补 / 预写式表述 %d 处，例如：“%s”。请人工核对。'
                     % (len(found), found[0]))
    return PEND, '未发现“计划某年某月某日……”这类后补表述，请人工核对计划与实际开展是否一致。'


def _plan_exists(rule, ctx):
    d = ctx['sections'].get('plan') or {}
    rows = d.get('rows') or []
    if not rows:
        return BAD, '手册中未制定“三会一课”年度计划。'
    note = (d.get('note') or '').strip().strip('（） ')
    online = [a for a in ctx['dated'] if '线上' in (a.get('place') or '')]
    detail = '年度计划共 %d 条' % len(rows)
    if note:
        detail += '，%s' % note
    if online:
        return PEND, (detail + '；但有 %d 次活动记录标注“线上”（%s），'
                      '请确认是否有上级明确要求。'
                      % (len(online), _join(sorted({a['act_date'] for a in online}), 6)))
    return OK, detail + '。'


def _members_complete(rule, ctx):
    d = ctx['sections'].get('members')
    if not d:
        return BAD, '手册中未找到“党员基本情况”表。'
    headers = d.get('headers') or []
    rows = d.get('rows') or []
    idxs = [(i, headers[i]) for i in
            (_col_index(headers, [n]) for n in MEMBER_COLS)
            if i is not None]
    name_i = _col_index(headers, ['姓名'])
    bad = []
    for r in rows:
        if not any((c or '').strip() for c in r[1:2]):
            continue
        miss = [label for i, label in idxs
                if i < len(r) and not (r[i] or '').strip()]
        if miss:
            who = (r[name_i] if name_i is not None and name_i < len(r) else '') or '未填姓名'
            bad.append('%s（缺 %s）' % (who, '、'.join(miss)))
    parts = []
    if bad:
        parts.append('党员信息缺项 %d 人：%s' % (len(bad), '；'.join(bad[:5]) + (' 等' if len(bad) > 5 else '')))
    else:
        parts.append('%d 名党员信息齐全' % len(rows))
    app = ctx['sections'].get('applicants')
    if app is None:
        parts.append('手册缺少“入党申请人基本情况”表')
        return BAD, '；'.join(parts) + '。'
    parts.append('入党申请人表已填写（%d 人）' % len(app.get('rows') or []))
    return (BAD if bad else OK), '；'.join(parts) + '。'


def _dues_complete(rule, ctx):
    d = ctx['sections'].get('dues')
    if not d:
        return BAD, '手册中未找到“党员交纳党费情况”表。'
    headers = d.get('headers') or []
    rows = d.get('rows') or []
    if not rows:
        return BAD, '党费表中没有数据。'
    month_cols = [i for i, h in enumerate(headers) if re.match(r'^\s*\d{1,2}\s*月\s*$', str(h or ''))]
    if not month_cols:
        return PEND, '党费表未识别出 1—12 月列，请人工核对。'
    name_i = _col_index(headers, ['姓名'])
    upto = ctx['upto']
    if upto == 0:
        return PEND, '本年度刚开始，暂无需要核查的党费月份。'
    windows = _member_windows(ctx)
    lack, skipped = [], []
    for r in rows:
        if not any((c or '').strip() for c in r[1:2]):
            continue
        who = (r[name_i] if name_i is not None and name_i < len(r) else '') or '未填姓名'
        months, note = windows.get(who, (set(range(1, 13)), ''))
        need = {m for m in months if m <= upto}
        if not need:
            skipped.append('%s（%s）' % (who, note or '本年度不在册'))
            continue
        miss = []
        for i in month_cols:
            m = int(re.sub(r'\D', '', str(headers[i])))
            if m not in need:
                continue
            v = (r[i] if i < len(r) else '').strip()
            if not v or v in ('-', '—', '－', '√'):
                miss.append(str(headers[i]))
        if miss:
            tail = '，备注：%s' % note if note else ''
            lack.append('%s（缺 %s%s）' % (who, '、'.join(miss), tail))
    if lack:
        return BAD, ('共 %d 名党员存在未缴月份：%s。'
                     % (len(lack), '；'.join(lack[:6]) + (' 等' if len(lack) > 6 else '')))
    extra = ('；按备注已排除 %d 人（%s）' % (len(skipped), '、'.join(skipped[:4]))) if skipped else ''
    return OK, ('%d 名党员 1—%d 月党费均已记录%s；党费基数是否每年核算一次请人工核对。'
                % (len(rows) - len(skipped), upto, extra))


def _training_hours(rule, ctx):
    d = ctx['sections'].get('training')
    if not d or not (d.get('rows') or []):
        return BAD, '手册中未找到党员集中学习培训记录。'
    p = rule.get('params') or {}
    need_c = p.get('committee', 56)
    need_m = p.get('member', 32)
    b = ctx['branch']
    committee = {x.strip() for x in
                 [b.get('secretary_name'), b.get('deputy_secretary'), b.get('org_member'),
                  b.get('propaganda_member'), b.get('discipline_member')] if x}
    headers = d.get('headers') or []
    name_i = _col_index(headers, ['姓名'])
    hour_i = _col_index(headers, ['学时'])
    if hour_i is None:
        hour_i = len(headers) - 1
    hours = {}
    for r in d['rows']:
        if name_i is None or name_i >= len(r):
            continue
        name = (r[name_i] or '').strip()
        if not name:
            continue
        v = (r[hour_i] if hour_i < len(r) else '') or ''
        try:
            h = float(re.sub(r'[^\d.]', '', str(v)) or 0)
        except ValueError:
            h = 0.0
        hours[name] = max(hours.get(name, 0.0), h)
    if not hours:
        return PEND, '培训表未识别出姓名 / 学时列，请人工核对。'
    windows = _member_windows(ctx)
    low, skipped = [], []
    for name, h in hours.items():
        months, note = windows.get(name, (set(range(1, 13)), ''))
        if not months:
            skipped.append(name)
            continue
        base = need_c if name in committee else need_m
        need = round(base * len(months) / 12.0, 1) if len(months) < 12 else base
        if h < need:
            tail = '，备注：%s' % note if note and len(months) < 12 else ''
            low.append('%s（%g/%g%s）' % (name, h, need, tail))
    if low:
        return BAD, ('学时未达标 %d 人：%s。'
                     % (len(low), '、'.join(low[:8]) + (' 等' if len(low) > 8 else '')))
    extra = '；按备注已排除 %d 人（%s）' % (len(skipped), '、'.join(skipped[:4])) if skipped else ''
    return OK, ('%d 人学时均达标（支委 ≥%d、党员 ≥%d，年内转入 / 转出的按在册月份折算）%s；'
                '两次党员大课是否全员参加请人工核对。'
                % (len(hours) - len(skipped), need_c, need_m, extra))


def _meeting_quarterly(rule, ctx):
    items = _items(ctx, '党员大会')
    if not items:
        return BAD, '手册中没有支部党员大会记录。'
    done_q = ctx['done_q']
    if done_q == 0:
        return PEND, '本年度第一个季度尚未结束，暂无需要核查的季度。'
    months = {a['act_month'] for a in items}
    miss = [q for q in range(done_q)
            if not any(m in months for m in range(q * 3 + 1, q * 3 + 4))]
    if miss:
        return BAD, '缺第 %s 季度党员大会。' % '、'.join(str(q + 1) for q in miss)
    return OK, '已过去的 %d 个季度均有党员大会记录（共 %d 次）。' % (done_q, len(items))


def _meeting_confusion(rule, ctx):
    items = _items(ctx, '党员大会')
    if not items:
        return BAD, '手册中没有支部党员大会记录。'
    flags = []
    for a in items:
        head = (a.get('topic') or '')[:30]
        if re.match(r'^\s*(集体学习|党课)', head):
            flags.append('%s（议题：%s）' % (a['act_date'], head[:26]))
    for a in ctx['dated']:
        if a['type'] in ('集体学习', '党课') and '党员大会' in _text(a):
            flags.append('%s %s记录中出现“党员大会”' % (a['act_date'], a['type']))
    if flags:
        return BAD, '疑似概念混淆 %d 处：%s。' % (len(flags), '；'.join(flags[:4]))
    text_all = ' '.join(_text(a) for a in items)
    miss = [label for kw, label in MEETING_ITEMS if kw not in text_all]
    if miss:
        return PEND, ('未发现概念混淆；但对照表列出的事项中未在党员大会记录里找到：%s'
                      '（可能记在其他记录中，请人工确认）。' % '、'.join(miss))
    return OK, '未发现概念混淆，对照表列出的主要事项均有对应记录。'


def _meeting_attendance(rule, ctx):
    items = _items(ctx, '党员大会')
    if not items:
        return BAD, '手册中没有支部党员大会记录。'
    bad, checked = [], 0
    for a in items:
        s, n = a.get('should_num'), a.get('actual_num')
        if s and n is not None:
            checked += 1
            if n * 2 < s:
                bad.append('%s（实到 %s / 应到 %s）' % (a['act_date'], n, s))
    if not checked:
        return PEND, '党员大会记录未填写应到 / 实到人数，无法判断出勤率。'
    if bad:
        return BAD, '出勤率未过半 %d 次：%s。' % (len(bad), '；'.join(bad))
    return OK, '%d 次党员大会出勤率均过半。' % checked


def _election_quorum(rule, ctx):
    items = _items(ctx, '党员大会')
    el = [a for a in items if re.search(r'换届|选举', _text(a))]
    if not el:
        return NA, '本年度未涉及换届，不涉及此项。'
    bad = []
    for a in el:
        s, n = a.get('should_num'), a.get('actual_num')
        if s and n is not None and n * 5 < s * 4:
            bad.append('%s（实到 %s / 应到 %s）' % (a['act_date'], n, s))
    if bad:
        return BAD, '换届 / 选举大会实到不足五分之四：%s。' % '；'.join(bad)
    return PEND, ('涉及换届 / 选举记录 %d 次（%s），实到比例达标；'
                  '差额比例与选举程序是否规范请人工核对。'
                  % (len(el), _join([a['act_date'] for a in el], 3)))


def _meeting_offline(rule, ctx):
    items = _items(ctx, '党员大会')
    if not items:
        return BAD, '手册中没有支部党员大会记录。'
    online = [a for a in items
              if '线上' in (a.get('place') or '') or '线上' in (a.get('topic') or '')]
    if not online:
        return OK, '党员大会均为线下召开。'
    allowed = [a for a in online if '2月4日' in (a.get('act_date') or '')]
    rest = [a for a in online if a not in allowed]
    if rest:
        return BAD, ('有 %d 次党员大会标注“线上”：%s；如确有上级明确要求，可改判为符合或不涉及。'
                     % (len(rest), _join([a['act_date'] for a in rest])))
    return PEND, ('仅 2 月 4 日党员大会为线上（对照表明确该次推荐提名工作可线上召开），'
                  '请确认是否还有其他线上召开情况。')


def _monthly_check(ctx, type_name, label, rule_name=''):
    items = _items(ctx, type_name)
    if not items:
        return BAD, '手册中没有%s记录。' % label
    upto = ctx['upto']
    if upto == 0:
        return PEND, '本年度刚开始，暂无需要核查的月份。'
    miss = _missing_months(items, upto)
    if miss:
        return BAD, '缺 %d 个月：%s。' % (len(miss), '、'.join('%d月' % m for m in miss))
    return OK, '1—%d 月均有%s记录（共 %d 次）。' % (upto, label, len(items))


def _committee_monthly(rule, ctx):
    return _monthly_check(ctx, '支委会', '支委会会议')


def _group_monthly(rule, ctx):
    if not ctx['branch'].get('has_group'):
        return NA, '本支部未设党小组，不涉及此项。'
    return _monthly_check(ctx, '党小组会', '党小组会')


def _study_monthly(rule, ctx):
    return _monthly_check(ctx, '集体学习', '集体学习')


def _theme_monthly(rule, ctx):
    return _monthly_check(ctx, '主题实践', '主题实践（主题党日）')


def _record_completeness(rule, ctx):
    t = (rule.get('params') or {}).get('type') or '支委会'
    items = _items(ctx, t)
    if not items:
        return BAD, '手册中没有%s记录。' % t
    bad = []
    for a in items:
        probs = []
        if not (a.get('host') or '').strip():
            probs.append('缺主持人')
        if not (a.get('recorder') or '').strip():
            probs.append('缺记录人')
        if not (a.get('attendees') or '').strip():
            probs.append('缺参加人员')
        if not (a.get('place') or '').strip():
            probs.append('缺地点')
        if len((a.get('body') or '').strip()) < 80:
            probs.append('正文过短')
        if probs:
            bad.append('%s（%s）' % (a['act_date'], '、'.join(probs)))
    if bad:
        return BAD, ('%d 条记录要素不全：%s。'
                     % (len(bad), '；'.join(bad[:5]) + (' 等' if len(bad) > 5 else '')))
    return OK, '%d 条%s记录要素齐全（时间 / 地点 / 主持 / 记录 / 参加人员 / 正文）。' % (len(items), t)


def _plan_execution(rule, ctx):
    plan = (ctx['sections'].get('plan') or {}).get('rows') or []
    if not plan:
        return PEND, '手册中未制定年度计划，无法比对执行情况。'
    have = {}
    for a in ctx['dated']:
        have.setdefault(a['act_month'], set()).add(a['type'])
    miss, checked = [], 0
    for r in plan:
        m = re.match(r'\s*(\d{1,2})\s*月', str(r.get('month') or ''))
        if not m:
            continue
        month = int(m.group(1))
        if month > ctx['upto']:
            continue
        forms = [FORM_MAP.get(x.strip()) for x in re.split(r'[/、,，；;]', str(r.get('form') or ''))]
        for f in [x for x in forms if x]:
            checked += 1
            if f not in have.get(month, set()):
                miss.append('%d月%s' % (month, f))
    if miss:
        return BAD, ('年度计划中有 %d 项未在活动记录中体现：%s。'
                     % (len(miss), _join(miss, 12)))
    return OK, '年度计划中 1—%d 月的 %d 项安排均有对应活动记录。' % (ctx['upto'], checked)


def _party_class_topic(rule, ctx):
    items = _items(ctx, '党课')
    if not items:
        return BAD, '手册中没有党课记录。'
    hits = [a for a in items if a['act_month'] <= 6 and '正确政绩观' in _text(a)]
    if hits:
        a = hits[0]
        who = (a.get('speaker') or a.get('host') or '').strip()
        return OK, '6 月底前已开展正确政绩观专题党课：%s%s。' % (
            a['act_date'], '（主讲：%s）' % who if who else '')
    return BAD, ('未找到 6 月底前围绕“树立和践行正确政绩观”的专题党课记录（共 %d 次党课）。'
                 % len(items))


def _study_coverage(rule, ctx):
    items = _items(ctx, '集体学习')
    if not items:
        return BAD, '手册中没有集体学习记录。'
    text = ' '.join(_text(a) for a in items)
    miss = [label for _q, label, kws in STUDY_ITEMS if not any(k in text for k in kws)]
    upto = ctx['upto']
    shide = {a['act_month'] for a in items if '师德' in _text(a) and a['act_month'] <= upto}
    parts = []
    if miss:
        parts.append('缺 %d 项：%s' % (len(miss), _join(miss, 8)))
    if len(shide) < upto:
        parts.append('师德专题学习仅 %d 个月有记录（要求每月一次，1—%d 月应覆盖 %d 个月）'
                     % (len(shide), upto, upto))
    if parts:
        return BAD, '；'.join(parts) + '。'
    return OK, '对照表列出的学习内容均有对应记录，师德专题学习覆盖 %d 个月。' % len(shide)


def _study_inappropriate(rule, ctx):
    items = _items(ctx, '集体学习')
    if not items:
        return BAD, '手册中没有集体学习记录。'
    hits = []
    for a in items:
        t = _text(a)
        for k in INAPPROPRIATE_KW:
            if k in t:
                hits.append('%s（含“%s”）' % (a['act_date'], k))
                break
    if hits:
        return BAD, '疑似内容不规范 %d 条：%s。' % (len(hits), '；'.join(hits[:5]))
    return PEND, '未发现明显不规范内容（电视剧、暑期旅游等），请人工核对学习主题是否规范。'


def _org_life_confusion(rule, ctx):
    items = _items(ctx, '组织生活会')
    if not items:
        return BAD, '手册中没有组织生活会记录；应体现 2026 年 3 月底前完成 2025 年度组织生活会。'
    early = [a for a in items if a['act_month'] <= 3]
    if not early:
        return BAD, ('有组织生活会记录 %d 次，但未见 2026 年 3 月底前完成 2025 年度'
                     '组织生活会的记录。' % len(items))
    a = early[0]
    t = _text(a)
    probs = []
    if '批评' not in t:
        probs.append('记录中未见批评与自我批评')
    if len((a.get('body') or '').strip()) < 120:
        probs.append('正文过短，疑似把日常组织生活记为专题组织生活会')
    if probs:
        return PEND, ('2025 年度组织生活会记录（%s）%s，请人工确认是否存在概念混淆。'
                      % (a['act_date'], '；'.join(probs)))
    return OK, '已体现 2025 年度组织生活会（%s），记录要素较完整。' % a['act_date']


def _org_life_attendance(rule, ctx):
    items = _items(ctx, '组织生活会')
    if not items:
        return BAD, '手册中没有组织生活会记录。'
    bad, checked = [], 0
    for a in items:
        s, n = a.get('should_num'), a.get('actual_num')
        if s and n is not None:
            checked += 1
            if n < s:
                bad.append('%s（实到 %s / 应到 %s）' % (a['act_date'], n, s))
    if not checked:
        return PEND, '组织生活会记录未填写应到 / 实到人数。'
    if bad:
        return BAD, ('未做到全员参加 %d 次：%s；确因故无法参加的需提供书面材料并现场宣读。'
                     % (len(bad), '；'.join(bad)))
    return OK, '组织生活会出勤率 100%。'


def _org_life_procedure(rule, ctx):
    items = _items(ctx, '组织生活会')
    if not items:
        return BAD, '手册中没有组织生活会记录。'
    text = ' '.join(_text(a) for a in items)
    crit = ctx['sections'].get('criticism') or {}
    if crit.get('rows'):
        text += ' ' + json.dumps(crit, ensure_ascii=False)
    need = [('会前', ['谈心谈话', '征求意见', '会前学习']),
            ('会上', ['宣誓', '查摆', '批评']),
            ('会后', ['整改'])]
    miss = [stage for stage, kws in need if not any(k in text for k in kws)]
    if miss:
        return BAD, '记录中未见%s环节内容。' % '、'.join(miss)
    return OK, '会前、会上、会后各环节均有记录体现。'


def _democratic_yearly(rule, ctx):
    items = _items(ctx, '组织生活会')
    hits = [a for a in items if '民主评议' in _text(a)]
    if not hits:
        return BAD, '未找到民主评议党员记录（应在 2026 年 3 月底前完成 2025 年度评议）。'
    early = [a for a in hits if a['act_month'] <= 3]
    if early:
        return OK, '已开展民主评议党员：%s。' % _join([a['act_date'] for a in early], 3)
    return PEND, ('有民主评议记录（%s），但不在 3 月底前，请确认 2025 年度评议是否按期完成。'
                  % _join([a['act_date'] for a in hits], 3))


def _democratic_procedure(rule, ctx):
    items = _items(ctx, '组织生活会')
    if not items:
        return BAD, '手册中没有组织生活会 / 民主评议记录。'
    text = ' '.join(_text(a) for a in items)
    crit = ctx['sections'].get('criticism') or {}
    if crit.get('rows'):
        text += ' 批评与自我批评附表 %d 人' % len(crit['rows'])
    need = [('个人自评', ['自评', '自我批评']),
            ('党员互评', ['互评', '其他党员对他的批评', '批评']),
            ('民主测评', ['民主测评', '测评表', '测评'])]
    miss = [label for label, kws in need if not any(k in text for k in kws)]
    if miss:
        return BAD, '记录中未见：%s。' % '、'.join(miss)
    return OK, '个人自评、党员互评、民主测评均有记录体现。'


def _review_grades(rule, ctx):
    """评定结果：四个等次是否齐全、优秀比例是否不超过三分之一。"""
    items = _items(ctx, '组织生活会')
    if not items:
        return BAD, '手册中没有组织生活会 / 民主评议记录。'
    text = ' '.join(_text(a) for a in items)
    grades = _parse_grades(text)
    total = sum(grades.values())
    if not total:
        return PEND, ('记录中未识别出“被评为××等次”的人员名单，'
                      '请核对是否按优秀、合格、基本合格、不合格四个等次提出评定意见、'
                      '优秀比例是否不超过三分之一。')
    good = grades.get('优秀', 0)
    ratio = good / total
    members = (ctx['sections'].get('members') or {}).get('rows') or []
    detail = '评定 %d 人%s：' % (total, '（手册党员 %d 名）' % len(members) if members else '') + '、'.join(
        '%s %d 人' % (lv, grades[lv]) for lv in ('优秀', '合格', '基本合格', '不合格') if grades.get(lv))
    if ratio > 1 / 3.0 + 0.005:
        return BAD, detail + '；优秀比例 %.0f%%，超过三分之一。' % (ratio * 100)
    missing = [lv for lv in ('优秀', '合格', '基本合格', '不合格') if not grades.get(lv)]
    if missing:
        return PEND, detail + '；未见 %s 等次人员，请确认是否按四个等次评定。' % '、'.join(missing)
    return OK, detail + '；四个等次齐全，优秀比例 %.0f%%（不超过三分之一）。' % (ratio * 100)


def _table_filled(rule, ctx):
    key = (rule.get('params') or {}).get('key')
    d = ctx['sections'].get(key)
    if d is None:
        return BAD, '手册中未找到该表。'
    if key == 'year_summary':
        t = (d.get('text') or '').strip()
        if not t:
            return BAD, '年度工作总结为空。'
        return OK, '年度工作总结已填写（%d 字）。' % len(t)
    rows = d.get('rows') or []
    if not rows:
        return BAD, '该表尚未填写。'
    if key == 'act_summary':
        n = len(ctx['dated'])
        return OK, ('已填写 %d 条；手册活动记录共 %d 条%s。'
                    % (len(rows), n, '（数量一致）' if n == len(rows) else '（数量不一致，请核对）'))
    return OK, '已填写 %d 条。' % len(rows)


CHECKERS = {
    'manual_realness': _manual_realness,
    'manual_hint': _manual_hint,
    'basic_complete': _basic_complete,
    'work_points_timing': _work_points_timing,
    'work_points_alignment': _work_points_alignment,
    'work_points_backfill': _work_points_backfill,
    'plan_exists': _plan_exists,
    'members_complete': _members_complete,
    'dues_complete': _dues_complete,
    'training_hours': _training_hours,
    'meeting_quarterly': _meeting_quarterly,
    'meeting_confusion': _meeting_confusion,
    'meeting_attendance': _meeting_attendance,
    'election_quorum': _election_quorum,
    'meeting_offline': _meeting_offline,
    'committee_monthly': _committee_monthly,
    'group_monthly': _group_monthly,
    'study_monthly': _study_monthly,
    'theme_monthly': _theme_monthly,
    'record_completeness': _record_completeness,
    'plan_execution': _plan_execution,
    'party_class_topic': _party_class_topic,
    'study_coverage': _study_coverage,
    'study_inappropriate': _study_inappropriate,
    'org_life_confusion': _org_life_confusion,
    'org_life_attendance': _org_life_attendance,
    'org_life_procedure': _org_life_procedure,
    'democratic_yearly': _democratic_yearly,
    'democratic_procedure': _democratic_procedure,
    'review_grades': _review_grades,
    'table_filled': _table_filled,
}


# ---------------------------------------------------------------- 规则与结果
def load_rules(conn, only_enabled=True):
    sql = "SELECT * FROM content_rules"
    if only_enabled:
        sql += " WHERE enabled=1"
    sql += " ORDER BY order_no, id"
    out = []
    for r in conn.execute(sql).fetchall():
        d = dict(r)
        try:
            d['params'] = json.loads(d['params'] or '{}')
        except ValueError:
            d['params'] = {}
        out.append(d)
    return out


def _final(row):
    return row['manual_status'] or row['auto_status'] or PEND


def sync_alerts(conn, branch_id, year):
    """按最终结论重建该支部的内容核查告警（只动 content_ 前缀的告警）。"""
    conn.execute("DELETE FROM alerts WHERE branch_id=? AND year=? AND rule_key LIKE 'content_%'",
                 (branch_id, year))
    rows = conn.execute(
        "SELECT c.rule_id, c.auto_status, c.auto_detail, c.manual_status, c.note, "
        "r.group_name, r.short, r.title "
        "FROM content_checks c JOIN content_rules r ON r.id=c.rule_id "
        "WHERE c.branch_id=? AND c.year=?", (branch_id, year)).fetchall()
    for r in rows:
        status = r['manual_status'] or r['auto_status'] or PEND
        if status != BAD:
            continue
        detail = (r['auto_detail'] or '').strip()
        note = (r['note'] or '').strip()
        msg = '【%s】%s：%s' % (r['group_name'], r['short'], detail[:80])
        if note:
            msg += '（改判备注：%s）' % note[:40]
        conn.execute(
            "INSERT INTO alerts(branch_id, year, rule_key, period_label, message, level, resolved, "
            "created_at) VALUES(?,?,?,?,?,?,0,?)",
            (branch_id, year, 'content_%d' % r['rule_id'], r['group_name'], msg, 'red',
             now_str()))


def compute_branch(branch_id, year, conn=None):
    """对单个支部跑一遍内容核查，返回统计。"""
    own = conn is None
    if own:
        conn = get_conn()
    try:
        rules = load_rules(conn)
        ctx = build_context(conn, branch_id, year)
        ts = now_str()
        for r in rules:
            fn = CHECKERS.get(r['checker'])
            if fn is None:
                status, detail = PEND, '该条暂不支持自动判定，请人工核对。'
            else:
                try:
                    status, detail = fn(r, ctx)
                except Exception as e:  # 单条出错不影响整体
                    status, detail = PEND, '自动判定出错（%s），请人工核对。' % e
            conn.execute(
                "INSERT INTO content_checks(branch_id, year, rule_id, auto_status, auto_detail, "
                "updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(branch_id, year, rule_id) DO UPDATE SET "
                "auto_status=excluded.auto_status, auto_detail=excluded.auto_detail, "
                "updated_at=excluded.updated_at",
                (branch_id, year, r['id'], status, detail, ts))
        sync_alerts(conn, branch_id, year)
        conn.commit()
        return branch_summary(conn, branch_id, year)
    finally:
        if own:
            conn.close()


def compute_all(year, only_with_manual=True):
    """对所有已挂接手册的支部跑内容核查。"""
    conn = get_conn()
    ids = [r['branch_id'] for r in conn.execute(
        "SELECT DISTINCT branch_id FROM manual_files WHERE year=?", (year,)).fetchall()]
    conn.close()
    for bid in ids:
        compute_branch(bid, year)
    return ids


def judge(branch_id, year, rule_id, status, note, reviewer):
    """组织员人工改判：记录改判人与时间；status 为空表示清除人工改判。"""
    conn = get_conn()
    ts = now_str()
    row = conn.execute(
        "SELECT id FROM content_checks WHERE branch_id=? AND year=? AND rule_id=?",
        (branch_id, year, rule_id)).fetchone()
    if row:
        conn.execute(
            "UPDATE content_checks SET manual_status=?, note=?, reviewer=?, updated_at=? "
            "WHERE id=?",
            (status or None, note or None, reviewer if status else None, ts, row['id']))
    else:
        conn.execute(
            "INSERT INTO content_checks(branch_id, year, rule_id, auto_status, auto_detail, "
            "manual_status, note, reviewer, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (branch_id, year, rule_id, PEND, '', status or None, note or None,
             reviewer if status else None, ts))
    sync_alerts(conn, branch_id, year)
    conn.commit()
    conn.close()


def branch_summary(conn, branch_id, year):
    rows = conn.execute(
        "SELECT auto_status, manual_status FROM content_checks WHERE branch_id=? AND year=?",
        (branch_id, year)).fetchall()
    out = {'ok': 0, 'bad': 0, 'pend': 0, 'na': 0, 'total': len(rows)}
    for r in rows:
        st = r['manual_status'] or r['auto_status'] or PEND
        out[{'符合': 'ok', '不符合': 'bad', '待确认': 'pend', '不涉及': 'na'}.get(st, 'pend')] += 1
    return out


def summary_by_branch(year):
    """全院各支部内容核查统计：{branch_id: {...}}"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT branch_id, auto_status, manual_status FROM content_checks WHERE year=?",
        (year,)).fetchall()
    conn.close()
    out = {}
    for r in rows:
        d = out.setdefault(r['branch_id'], {'ok': 0, 'bad': 0, 'pend': 0, 'na': 0, 'total': 0})
        d['total'] += 1
        st = r['manual_status'] or r['auto_status'] or PEND
        d[{'符合': 'ok', '不符合': 'bad', '待确认': 'pend', '不涉及': 'na'}.get(st, 'pend')] += 1
    return out


def failing_items(branch_id, year):
    """返回最终结论为“不符合”的条目（含对照表原文与建议动作），用于提醒邮件。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT c.auto_detail, c.note, c.reviewer, r.group_name, r.short, r.title, r.suggestion "
        "FROM content_checks c JOIN content_rules r ON r.id=c.rule_id "
        "WHERE c.branch_id=? AND c.year=? AND COALESCE(c.manual_status, c.auto_status)=? "
        "ORDER BY r.order_no", (branch_id, year, BAD)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def pending_count(branch_id, year):
    conn = get_conn()
    n = conn.execute(
        "SELECT COUNT(*) c FROM content_checks WHERE branch_id=? AND year=? "
        "AND COALESCE(manual_status, auto_status)=?", (branch_id, year, PEND)).fetchone()['c']
    conn.close()
    return n


# ---------------------------------------------------------------- 规则维护
def import_rules_from_docx(path):
    """从《自查对照表》docx 更新 / 新增规则（按顺序对应，保留判定配置）。"""
    from docx import Document
    doc = Document(path)
    if not doc.tables:
        return 0, 0, '文件中没有找到表格。'
    tbl = doc.tables[0]
    items = []
    for row in tbl.rows:
        cells = [c.text for c in row.cells]
        g = re.sub(r'\s+', '', cells[0] or '')
        t = (cells[1] or '').strip()
        if not t or t == '具体要求' or g.startswith('支部名称'):
            continue
        items.append((g, t))
    if not items:
        return 0, 0, '未识别到对照表条目。'
    conn = get_conn()
    existing = [dict(r) for r in conn.execute(
        "SELECT * FROM content_rules ORDER BY order_no, id").fetchall()]
    updated = added = 0
    for i, (g, t) in enumerate(items):
        if i < len(existing):
            r = existing[i]
            conn.execute("UPDATE content_rules SET group_name=?, title=?, source=? WHERE id=?",
                         (g, t, '导入对照表', r['id']))
            updated += 1
        else:
            conn.execute(
                "INSERT INTO content_rules(group_name,tab,sub_key,short,title,auto_mode,checker,"
                "params,suggestion,order_no,enabled,source) VALUES(?,?,?,?,?,?,?,?,?,?,1,?)",
                (g, 'checks', '', t[:20], t, 'manual', 'manual_hint',
                 json.dumps({'hint': '请对照要求原文人工核对。'}, ensure_ascii=False), '',
                 len(existing) + added + 1, '导入对照表'))
            added += 1
    conn.commit()
    conn.close()
    return updated, added, ''


if __name__ == '__main__':
    import sys
    y = int(sys.argv[1]) if len(sys.argv) > 1 else date.today().year
    ids = compute_all(y)
    print('内容核查完成，支部数：', len(ids))
