# -*- coding: utf-8 -*-
"""大红本 docx 解析器：抽取活动记录与党员花名册。"""
import re
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph


def _norm(s):
    return re.sub(r'\s+', '', s or '')


def _strip_ws(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def _cell(cell):
    return _strip_ws(cell.text)


def parse_chinese_date(s):
    s = _norm(s)
    y = m = d = None
    ym = re.search(r'(20\d{2})年', s)
    if ym:
        y = int(ym.group(1))
    mm = re.search(r'(\d{1,2})月', s)
    if mm:
        m = int(mm.group(1))
    dd = re.search(r'(\d{1,2})日', s)
    if dd:
        d = int(dd.group(1))
    return y, m, d


# 标题段落 → 活动类型
def _match_type(text):
    t = _norm(text)
    if t == '支部党员大会':
        return '党员大会'
    if t in ('支部委员会会议记录', '支部委员会会议'):
        return '支委会'
    if t in ('党小组会记录', '党小组会'):
        return '党小组会'
    if t in ('党课记录', '党课'):
        return '党课'
    if t in ('集体学习讨论记录', '集体学习讨论'):
        return '集体学习'
    if t == '组织生活会' or ('组织生活会' in t and '情况' in t and len(t) <= 12):
        return '组织生活会'
    if t in ('主题实践活动记录', '主题实践活动'):
        return '主题实践'
    return None


def _is_activity_table(tbl):
    if len(tbl.columns) != 6:
        return False
    try:
        first = _norm(tbl.rows[0].cells[0].text)
    except Exception:
        return False
    return first == '时间'


def _flat_cells(tbl):
    """按行遍历单元格，去重相邻重复（合并单元格），返回文本列表。"""
    flat = []
    for row in tbl.rows:
        prev = None
        for c in row.cells:
            t = _strip_ws(c.text)
            if t and t != prev:
                flat.append(t)
                prev = t
    return flat


def _get_after(flat, label, skip=1):
    """返回 label 之后第 skip 个非空且非标签的文本。"""
    label = _norm(label)
    for i, x in enumerate(flat):
        if _norm(x) == label:
            j = i + 1
            count = 0
            while j < len(flat) and count < 6:
                v = flat[j]
                if v and not _is_label(v):
                    count += 1
                    if count == skip:
                        return v
                j += 1
    return ''


_LABELS = {'时间', '地点', '主持人', '记录人', '主讲人', '主要内容', '主题内容',
           '参加人员', '请假人及原因', '列席人', '参加人数', '学习讨论：', '会议情况：',
           '应到', '实到'}


def _is_label(s):
    return _norm(s) in _LABELS


def parse_activity_table(tbl, atype, year_default):
    flat = _flat_cells(tbl)
    joined = '\n'.join(flat)

    date_raw = _get_after(flat, '时间')
    y, m, d = parse_chinese_date(date_raw)
    if y is None:
        y = year_default

    should_num = actual_num = None
    m1 = re.search(r'应到\s*(\d+)\s*人', joined)
    if m1:
        should_num = int(m1.group(1))
    m2 = re.search(r'实到\s*(\d+)\s*人', joined)
    if m2:
        actual_num = int(m2.group(1))

    topic = _get_after(flat, '主要内容') or _get_after(flat, '主题内容')
    speaker = _get_after(flat, '主讲人')
    host = _get_after(flat, '主持人')
    recorder = _get_after(flat, '记录人')
    place = _get_after(flat, '地点')
    attendees = _get_after(flat, '参加人员')
    leave = _get_after(flat, '请假人及原因')

    body = ''
    for marker in ('学习讨论：', '会议情况：', '讲课内容', '交流'):
        idx = None
        for i, x in enumerate(flat):
            if _norm(x).startswith(marker):
                idx = i
                break
        if idx is not None:
            body = '\n'.join(flat[idx:])
            break

    return {
        'type': atype,
        'act_date': date_raw,
        'act_year': y,
        'act_month': m,
        'place': place,
        'host': host,
        'recorder': recorder,
        'should_num': should_num,
        'actual_num': actual_num,
        'topic': topic,
        'speaker': speaker,
        'attendees': attendees,
        'leave_note': leave,
        'body': body[:2000],
    }


def parse_docx(path, year_default=None):
    doc = Document(path)
    body = doc.element.body
    activities = []
    members = []
    current_type = None
    seen_years = {}

    for child in body.iterchildren():
        tag = child.tag.split('}')[-1]
        if tag == 'p':
            p = Paragraph(child, doc)
            t = p.text.strip()
            ttype = _match_type(t)
            if ttype:
                current_type = ttype
            if _norm(t) == '党员基本情况':
                current_type = None
        elif tag == 'tbl':
            tbl = Table(child, doc)
            if _is_activity_table(tbl) and current_type:
                rec = parse_activity_table(tbl, current_type, year_default)
                # 只保留有有效日期（有月份或年份）的记录，跳过空白模板
                if rec['act_month'] is not None or rec['act_year'] is not None:
                    activities.append(rec)
                    if rec['act_year']:
                        seen_years[rec['act_year']] = seen_years.get(rec['act_year'], 0) + 1
            elif len(tbl.columns) == 12:
                # 党员基本情况表
                for row in tbl.rows[1:]:
                    cells = [_cell(c) for c in row.cells]
                    name = cells[1].strip() if len(cells) > 1 else ''
                    if name and name.isdigit() is False and name not in ('姓名',):
                        members.append(name)

    if year_default is None and seen_years:
        year_default = max(seen_years, key=seen_years.get)

    return {'activities': activities, 'members': members, 'year': year_default}
